"""Select and mix a music bed that MATCHES what's trending — in style only.

How it works (see also README.md):
1. trends.py builds a "trending audio profile" from the top 5 videos:
   most common genre + median tempo (BPM) + dominant mood. That profile
   comes only from audio fields a source or manual input actually
   reported (trending_audio / audio_genre / audio_tempo_bpm / audio_mood).
   Nothing is claimed trending without a source entry.
2. This module scores every track in config `music_library` against that
   profile (genre match, mood match, tempo closeness) and picks the best
   match. It then mixes that track under the narration at low volume.

COPYRIGHT RULE — read this before changing anything:
- Do NOT download or use the actual trending songs from TikTok/YouTube.
  They are almost always copyrighted, and using them draws Content ID
  claims, takedowns, and channel strikes. The match here is
  style/tempo/mood-ALIKENESS using a royalty-free track only.
- Every track in `music_library` must be royalty-free (Mixkit/Pixabay
  free tracks, or your own recordings) or a track you hold a licence
  for. If you do hold a licence for a specific track, put it in
  `licensed_track` with a `license_note` — that track is used as-is
  and the licence note is logged, but it is never presented as
  royalty-free.
- If a real (non-example) library is configured but no track matches
  the wanted genre/tempo/mood, this FAILS with a clear message naming
  the wanted profile, rather than silently using an unrelated track.
  A silent wrong track is worse than no track: it breaks the video's
  feel and can still be a rights problem if the fallback is unlicensed.
- If no library is configured at all (only EXAMPLE placeholder entries),
  narration ships without a music bed and a warning is printed — the
  same safe behaviour as before.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request

try:
    from src.config import load_config
except ImportError:
    from config import load_config


def load_profile(args, config):
    """Trending audio profile from --profile, --top5, or {} (unknown)."""
    if args.profile:
        if os.path.exists(args.profile):
            with open(args.profile, encoding="utf-8") as fh:
                data = json.load(fh)
            return data.get("trending_audio_profile", data)
        return json.loads(args.profile)
    if args.top5 and os.path.exists(args.top5):
        with open(args.top5, encoding="utf-8") as fh:
            data = json.load(fh)
        return data.get("trending_audio_profile", {}) or {}
    return {}


def score_track(track, profile):
    """Score a library track against the trending profile.

    Genre match = 3, mood match = 2, tempo closeness = up to 2
    (full marks within 5 BPM, fading to 0 at 45 BPM away).
    A track only *qualifies* if it matches genre or mood, or if the
    profile is empty (no audio signal reported at all).
    """
    wanted_genre = (profile.get("genre") or "").lower()
    wanted_mood = (profile.get("mood") or "").lower()
    wanted_tempo = profile.get("tempo_bpm_median")
    genre = (track.get("genre") or "").lower()
    mood = (track.get("mood") or "").lower()
    score = 0.0
    reasons = []
    genre_match = bool(wanted_genre and genre == wanted_genre)
    mood_match = bool(wanted_mood and mood == wanted_mood)
    if genre_match:
        score += 3
        reasons.append(f"genre {genre} matches trending {wanted_genre}")
    if mood_match:
        score += 2
        reasons.append(f"mood {mood} matches trending {wanted_mood}")
    tempo = track.get("tempo_bpm")
    if isinstance(wanted_tempo, (int, float)) and isinstance(tempo, (int, float)):
        diff = abs(tempo - wanted_tempo)
        tempo_score = max(0.0, 2.0 - max(0.0, diff - 5) / 20.0)
        score += tempo_score
        reasons.append(f"tempo {tempo} BPM vs trending median {wanted_tempo} BPM (diff {diff:.0f})")
    qualifies = (not wanted_genre and not wanted_mood) or genre_match or mood_match
    return score, qualifies, reasons


def available_library(config):
    """Library tracks that are real and reachable; EXAMPLE placeholders skipped.

    Entries marked example: true, or with neither an existing local file
    nor an http(s) URL, are placeholders, not usable tracks.
    """
    out = []
    for track in config.get("music_library") or []:
        if not isinstance(track, dict):
            continue
        if track.get("example"):
            continue
        path = track.get("file") or track.get("url") or ""
        if path.startswith("http"):
            out.append(track)
        elif path and os.path.exists(path):
            out.append(track)
        else:
            print(f"WARNING: Skipping music library entry with missing file: {path}",
                  file=sys.stderr)
    return out


def select_track(config, profile):
    """Return (track_or_None, log_dict). Raises nothing; caller decides."""
    library = available_library(config)
    if not library:
        return None, {"reason": "no usable (non-example) music library configured"}
    scored = []
    for track in library:
        score, qualifies, reasons = score_track(track, profile)
        if qualifies:
            scored.append((score, track, reasons))
    if not scored:
        return None, {
            "reason": "no_match",
            "wanted": profile,
            "library_tried": [
                {"genre": t.get("genre"), "tempo_bpm": t.get("tempo_bpm"),
                 "mood": t.get("mood")} for t in library],
        }
    scored.sort(key=lambda item: item[0], reverse=True)
    score, track, reasons = scored[0]
    return track, {"score": round(score, 2), "reasons": reasons,
                   "track": {k: track.get(k) for k in ("file", "url", "genre", "tempo_bpm", "mood", "license")}}


def _download_music(url):
    """Download a track with a timeout and a URL-keyed filename so two
    different tracks never overwrite each other's cached file."""
    import hashlib
    os.makedirs("data", exist_ok=True)
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    dest = os.path.join("data", f"music_bed_{digest}.mp3")
    if not os.path.exists(dest):
        req = urllib.request.Request(url, headers={"User-Agent": "faceless-creator/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    return dest


def ambient_bed(config):
    """Optional CC0 bed used only when the trending library has no real track.

    A bundled file wins. A URL is downloaded when set. Missing files are
    skipped so the mix still ships narration-only.
    """
    bed = config.get("ambient_bed") or {}
    if not isinstance(bed, dict):
        return None
    path = bed.get("file") or ""
    if path and os.path.exists(path):
        return bed
    url = bed.get("url") or ""
    if isinstance(url, str) and url.startswith("http"):
        try:
            return {**bed, "file": _download_music(url)}
        except Exception as exc:
            print(f"WARNING: ambient bed download failed ({exc})", file=sys.stderr)
    return None


def _record_bed_credit(bed, path):
    try:
        from src.credits import add_assets
    except ImportError:
        from credits import add_assets
    add_assets([{
        "title": bed.get("title") or "Documentary bed",
        "file": path,
        "source_url": bed.get("source_url") or bed.get("source") or path,
        "license": bed.get("license") or "",
        "attribution": bed.get("attribution") or "",
        "provider": "bundled CC0",
        "kind": "music",
    }])


def ensure_track_file(track):
    path = track.get("file") or track.get("url") or ""
    if path.startswith("http"):
        return _download_music(path)
    return path


def legacy_music_file(config, music_arg):
    """Old single-file config (music_file / music_urls), kept as fallback
    only when no music_library is configured."""
    if music_arg and os.path.exists(music_arg):
        return music_arg
    if music_arg and music_arg.startswith("http"):
        return _download_music(music_arg)
    local = config.get("music_file", "")
    if local and os.path.exists(local):
        return local
    for url in config.get("music_urls", []):
        if url.startswith("http"):
            return _download_music(url)
    return ""


def append_run_log(step, detail):
    try:
        path = "data/run_log.json"
        log = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                log = json.load(fh)
        log.setdefault("steps", []).append({"step": step, "detail": detail})
        os.makedirs("data", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(log, fh, indent=2)
    except Exception as exc:  # logging must never break the mix itself
        print(f"WARNING: could not append to run log ({exc})", file=sys.stderr)


def _carry_timings(narration, output):
    """Copy the caption-timings sidecar alongside the mixed audio so
    video.py can render word-synced captions from the final track."""
    src = narration + ".timings.json"
    if os.path.exists(src):
        shutil.copyfile(src, output + ".timings.json")


def _narration_duration(path):
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True)
        return float(out.stdout.strip())
    except (ValueError, subprocess.SubprocessError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--narration", required=True)
    parser.add_argument("--music", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--music-volume", type=float, default=0.0,
                        help="Music bed level (0 = use config music_volume, default 0.15).")
    parser.add_argument("--top5", default="data/top5.json")
    parser.add_argument("--profile", default="")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    profile = load_profile(args, config)
    # Weekly-review override (safe bound): if the last review found a
    # winning music profile, it overrides the trending profile for the
    # match, and the override is logged below.
    review_profile = {}
    if config.get("review_music_genre"):
        review_profile["genre"] = config["review_music_genre"]
    if config.get("review_music_tempo_bpm"):
        review_profile["tempo_bpm_median"] = config["review_music_tempo_bpm"]
    if config.get("review_music_mood"):
        review_profile["mood"] = config["review_music_mood"]
    if review_profile:
        profile = {**profile, **review_profile,
                   "review_override": review_profile}
        print(f"Music profile overridden by weekly review: {review_profile}")
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    # Licensed track (user holds a licence) wins outright, with its note logged.
    licensed = config.get("licensed_track", "")
    if licensed and os.path.exists(licensed):
        music = licensed
        match_log = {"licensed_track": licensed,
                     "license_note": config.get("license_note", ""),
                     "note": "Licensed track used as-is; NOT claimed royalty-free."}
        print(f"Licensed track: {licensed} ({config.get('license_note', '')})")
    elif args.music:
        music = legacy_music_file(config, args.music)
        match_log = {"explicit_music_arg": args.music}
    else:
        track, match_log = select_track(config, profile)
        if track is None and match_log.get("reason") == "no_match":
            wanted = match_log.get("wanted", {})
            print(
                "ERROR: No royalty-free track in music_library matches the "
                f"trending audio profile (genre={wanted.get('genre') or 'unknown'}, "
                f"tempo={wanted.get('tempo_bpm_median') or 'unknown'} BPM, "
                f"mood={wanted.get('mood') or 'unknown'}). "
                "Add a matching royalty-free track to music_library in "
                "config.yaml instead of using an unrelated track — and "
                "never substitute the actual trending copyrighted song.",
                file=sys.stderr,
            )
            return 1
        if track is None:
            bed = ambient_bed(config)
            if bed:
                music = bed["file"]
                match_log = {
                    "ambient_bed": bed.get("file"),
                    "license": bed.get("license", ""),
                    "source": bed.get("source", ""),
                    "attribution": bed.get("attribution", ""),
                    "note": "Optional CC0 bed under narration. Not a trending-song substitute.",
                }
                _record_bed_credit(bed, music)
                print(f"Ambient bed: {music} ({bed.get('license', 'license unset')})")
            else:
                music = legacy_music_file(config, "")
                match_log = {"reason": "no usable library; legacy fallback used"}
        else:
            music = ensure_track_file(track)
            match_log["trending_profile"] = profile
            print(f"Music match: trending profile {profile} -> "
                  f"{track.get('file') or track.get('url')} "
                  f"(score {match_log.get('score')}; {'; '.join(match_log.get('reasons', []))})")
    append_run_log("music", match_log)

    _carry_timings(args.narration, args.output)
    loud_i = config.get("loudness_i", -14)
    loud_tp = config.get("loudness_tp", -1.5)
    loudnorm = f"loudnorm=I={loud_i}:TP={loud_tp}:LRA=11"

    if not music:
        print(
            "WARNING: No royalty-free music file found — shipping narration "
            "without a music bed. Add a matching track to music_library in "
            "config.yaml to enable trending-style music.",
            file=sys.stderr,
        )
        # Still master the narration to the target loudness so every video
        # is consistent even without a bed.
        if shutil.which("ffmpeg"):
            subprocess.run(
                ["ffmpeg", "-y", "-i", args.narration, "-af", loudnorm,
                 "-c:a", "libmp3lame", args.output],
                check=True,
            )
        else:
            shutil.copyfile(args.narration, args.output)
        return 0
    if not shutil.which("ffmpeg"):
        print("ERROR: ffmpeg is required to mix music.", file=sys.stderr)
        return 1
    vol = args.music_volume or float(config.get("music_volume", 0.15))
    dur = _narration_duration(args.narration)
    fade_out = f",afade=t=out:st={max(0.0, dur - 0.5):.2f}:d=0.5" if dur else ""
    # Music: set level + fade in/out, then DUCK under the narration via
    # sidechaincompress (music dips whenever the voice is present), mix with
    # normalize=0 (keeps the voice at full level), and master to the target
    # integrated loudness / true peak so every video sounds produced.
    filt = (
        f"[1:a]volume={vol},afade=t=in:st=0:d=0.5{fade_out}[music];"
        "[music][0:a]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=300[ducked];"
        "[0:a][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mixed];"
        f"[mixed]{loudnorm}[out]"
    )
    music_input = (["-stream_loop", "-1", "-i", music]
                   if match_log.get("ambient_bed") else ["-i", music])
    subprocess.run(
        ["ffmpeg", "-y", "-i", args.narration, *music_input,
         "-filter_complex", filt, "-map", "[out]", "-c:a", "libmp3lame", args.output],
        check=True,
    )
    print(f"Mixed -> {args.output} (music at {vol}, ducked, mastered to {loud_i} LUFS)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
