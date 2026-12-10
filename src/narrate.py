"""Narrate scripts with the most human-sounding voice available, by tier.

Voice tiers (config: narrator_tier; the shipped config.yaml runs "local"):
- Tier 1, free — Edge TTS neural voices (en-US-ChristopherNeural /
  en-US-AriaNeural) with a configurable speaking rate and punctuation
  pacing (short beats at commas, longer ones at sentence ends). edge-tts
  does not accept custom SSML, so rate is set via its rate parameter, not
  markup. Needs no key. It is the closest free option to a human voice,
  but no AI voice is indistinguishable from a human — do not claim it is.
- Tier 2, free/local — Kokoro (open-weight, runs on CPU, $0): the
  channel's LOCKED NARRATOR since 2026-11-03 — voice "bm_george", a
  British male storyteller, at speed 0.9 — for every output, long-form
  and Shorts alike. This tier NEVER falls back: if Kokoro is not
  installed, the configured voice is not a Kokoro voice, or synthesis
  fails, the narration step FAILS loudly. A run that cannot produce the
  locked voice must not quietly ship Edge TTS (or any other voice) in
  its place — the wrong narrator shipping unnoticed is exactly what the
  lock forbids. Install: `pip install kokoro soundfile`; the GitHub
  Actions workflows install it with CPU-only torch and cache the
  hexgrad/Kokoro-82M model download (see .github/workflows/daily.yml).
  The voice actually used is recorded per clip in data/run_log.json and
  summarized per run in data/run_manifest.json (see run.py).
- Tier 3, optional paid — ElevenLabs (or PlayHT-style) when an API key
  is set (ELEVENLABS_API_KEY env var). Never required, never default.
  If tier "paid" is requested but no key is set, this FAILS loudly
  rather than silently downgrading — a paid tier was an explicit choice.

Why some voices sound more human (README expands on this):
neural synthesis (not concatenative/robotic TTS) + a natural speaking
rate + pacing (real pauses, not a flat stream). The "humanizing" pass
below adds punctuation pacing on top of the base voice, and the rate
parameter sets the overall speed.

Safety: after narration, the output file is checked — it must exist,
be non-trivial in size, and (when ffprobe is available) have a
duration > 0. Silence/empty audio fails loudly; a silent video must
never be shipped and called narrated.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

try:
    from src.config import load_config
except ImportError:
    from config import load_config


def slug(text):
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text or "script"


def humanize_text(text, pause_ms=350):
    """Return plain text with pacing punctuation for natural delivery.

    edge-tts does NOT accept custom SSML — it XML-escapes its input, so
    sending <speak>/<break> tags would make the voice read the tag words
    aloud. Prosody is therefore applied two ways that actually work:
    speaking rate via the engine's rate parameter (see narrate_edge), and
    pacing via punctuation — commas get a short beat, sentence ends a
    longer one. The number of pause dots scales with pause_ms.
    """
    beat = "." * max(1, min(6, int(pause_ms // 100)))
    plain = text.replace(", ", ", " + beat + " ")
    plain = re.sub(r"([.!?])\s+", r"\1 " + beat + " ", plain)
    return plain


def _check_audio(path, label):
    if not os.path.exists(path) or os.path.getsize(path) < 1000:
        print(f"ERROR: Narration for {label} is empty or missing ({path}). "
              "Refusing to ship silent audio.", file=sys.stderr)
        return False
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", path],
                capture_output=True, text=True, check=True)
            if float(out.stdout.strip()) <= 0:
                print(f"ERROR: Narration for {label} has zero duration.", file=sys.stderr)
                return False
        except Exception:
            pass  # size check already passed; duration check is best-effort
    return True


def _srt_to_timings(srt_path, timings_path):
    """Convert an edge-tts CLI SRT (sentence cues) into the timings sidecar
    format video.py understands. Used when the library path is unavailable."""
    import json
    cues = []
    try:
        with open(srt_path, encoding="utf-8") as fh:
            content = fh.read()
    except OSError:
        return
    blocks = re.split(r"\n\s*\n", content.strip())
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        time_line = next((ln for ln in lines if "-->" in ln), "")
        text_lines = [ln for ln in lines if "-->" not in ln and not ln.strip().isdigit()]
        if not time_line or not text_lines:
            continue
        try:
            start_s, end_s = time_line.split("-->")
            cues.append({"text": " ".join(text_lines).strip(),
                         "start": _srt_seconds(start_s), "end": _srt_seconds(end_s)})
        except ValueError:
            continue
    if cues:
        with open(timings_path, "w", encoding="utf-8") as fh:
            json.dump({"sentences": cues}, fh)


def _srt_seconds(value):
    value = value.strip().replace(",", ".")
    h, m, s = value.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def narrate_edge(text, voice, output, speed):
    """Edge TTS neural voice via the library, else the CLI.

    Pass plain (paced) text — never SSML — and apply the configured
    speaking rate through the rate parameter. The library path streams
    WordBoundary metadata and writes a <output>.timings.json sidecar so
    video.py can render accurate, word-highlighted captions. The CLI
    fallback writes SRT sentence cues and converts them to the same
    sidecar. The CLI writes audio with --write-media (--file is an INPUT
    flag, not an output flag).
    """
    rate = f"{int(round((speed - 1.0) * 100)):+d}%"
    timings_path = output + ".timings.json"
    try:
        import asyncio

        import edge_tts

        async def _run():
            communicate = edge_tts.Communicate(text, voice, rate=rate,
                                               boundary="WordBoundary")
            words = []
            with open(output, "wb") as audio:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        audio.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":
                        # Offsets/durations are 100-nanosecond ticks.
                        words.append({"text": chunk["text"],
                                      "start": chunk["offset"] / 1e7,
                                      "end": (chunk["offset"] + chunk["duration"]) / 1e7})
            return words

        words = asyncio.run(_run())
        if words:
            with open(timings_path, "w", encoding="utf-8") as fh:
                json.dump({"words": words}, fh)
        return f"edge-tts (rate {rate}, word timings)"
    except ImportError:
        pass
    except Exception as exc:
        print(f"WARNING: edge-tts library failed ({exc}); trying CLI.", file=sys.stderr)
    srt_path = output + ".srt"
    subprocess.run(
        ["edge-tts", "--voice", voice, "--text", text, "--rate", rate,
         "--write-media", output, "--write-subtitles", srt_path],
        check=True,
    )
    _srt_to_timings(srt_path, timings_path)
    return f"edge-tts CLI (rate {rate}, sentence timings)"


# Kokoro voice IDs follow <lang><gender>_<name>: lang a = American
# English, b = British English; gender f/m. The channel's locked narrator
# (2026-11-03) is "bm_george" — British male storyteller. Anything that
# does not match this shape is NOT a Kokoro voice, and the local tier
# refuses to silently substitute one (that is how a wrong voice ships).
KOKORO_VOICE_RE = re.compile(r"^[ab][fm]_")
# Open-weight model, free to download and run ($0 budget preserved).
KOKORO_REPO_ID = "hexgrad/Kokoro-82M"
# One pipeline per language code, reused across clips in the same process
# (loading the model takes seconds; do not pay it per script).
_KOKORO_PIPELINES = {}


def _kokoro_pipeline(lang_code):
    if lang_code not in _KOKORO_PIPELINES:
        from kokoro import KPipeline
        _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code,
                                                 repo_id=KOKORO_REPO_ID)
    return _KOKORO_PIPELINES[lang_code]


def narrate_kokoro(text, voice, output, speed):
    """Kokoro open-weight TTS (local, free) — the channel's locked narrator.

    FAILS LOUDLY: bm_george is the locked narrator, so this function
    refuses to substitute anything else. A voice that is not a Kokoro
    voice ID, a missing kokoro/soundfile install, or a synthesis failure
    all raise — failing the narration step — instead of quietly shipping
    Edge TTS or a different Kokoro voice.

    Kokoro yields per-chunk audio (24 kHz) plus predicted per-token
    durations; those become the <output>.timings.json sidecar (word +
    sentence cues) so karaoke captions keep working exactly as they did
    with Edge TTS word timings.
    """
    if not KOKORO_VOICE_RE.match(voice or ""):
        raise RuntimeError(
            f"narrator_tier='local' requires a Kokoro voice ID such as "
            f"bm_george or af_heart (<a|b><f|m>_<name>), got {voice!r}. "
            "Refusing to silently substitute a different voice — the locked "
            "narrator must ship. (Kokoro-82M ships English voices only; for "
            "another language set narrator_tier: \"free\" and an edge-tts voice.)")
    try:
        import soundfile as sf

        # Voice prefix selects the language pipeline: 'a' American English,
        # 'b' British English (bm_george is British — wrong lang_code would
        # phonemize with the wrong dictionary).
        pipeline = _kokoro_pipeline(voice[0])
    except ImportError as exc:
        raise RuntimeError(
            f"narrator_tier='local' but Kokoro cannot load ({exc}). Install "
            "it with `pip install kokoro soundfile` (GitHub Actions: see the "
            "Kokoro steps in .github/workflows/daily.yml + tests.yml). "
            "Refusing to fall back to Edge TTS — the locked narrator "
            "(bm_george) must ship, so this run fails instead.") from exc
    import numpy as np
    chunks, words, sentences = [], [], []
    offset = 0.0
    for result in pipeline(text, voice=voice, speed=speed):
        audio = result.audio
        if audio is None:
            continue
        pcm = np.asarray(audio.detach().cpu() if hasattr(audio, "detach") else audio,
                         dtype="float32")
        duration = len(pcm) / 24000.0
        sentences.append({"text": (result.graphemes or "").strip(),
                          "start": offset, "end": offset + duration})
        # Kokoro predicts per-token start/end (seconds within this chunk);
        # shift by the audio already emitted to get absolute word timings.
        for tok in result.tokens or []:
            start, end = getattr(tok, "start_ts", None), getattr(tok, "end_ts", None)
            if start is not None and end is not None and (tok.text or "").strip():
                words.append({"text": tok.text,
                              "start": offset + float(start),
                              "end": offset + float(end)})
        chunks.append(pcm)
        offset += duration
    if not chunks:
        raise RuntimeError(f"Kokoro produced no audio for {output!r} — "
                           "refusing to ship silence or fall back to another voice.")
    combined = np.concatenate(chunks)
    sf.write(output, combined, 24000)
    timings = {"sentences": sentences}
    if words:
        timings["words"] = words
    with open(output + ".timings.json", "w", encoding="utf-8") as fh:
        json.dump(timings, fh)
    return f"kokoro ({voice})"


def narrate_elevenlabs(text, voice, output):
    """ElevenLabs paid TTS. Requires ELEVENLABS_API_KEY; never default."""
    import urllib.request
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise RuntimeError(
            "narrator_tier='paid' but ELEVENLABS_API_KEY is not set. "
            "Set the key or switch narrator_tier back to 'free'.")
    voice_id = voice if re.match(r"^[A-Za-z0-9]{20}$", voice or "") else "21m00Tcm4TlvDq8ikWAM"
    body = json.dumps({
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75,
                           "style": 0.3, "use_speaker_boost": True},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        data=body, method="POST",
        headers={"xi-api-key": key, "Content-Type": "application/json",
                 "Accept": "audio/mpeg"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(output, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    return f"elevenlabs ({voice_id})"


def _use_external_narration(script, output, ext_dir):
    """Local final-render hook (NOT in PR #20): use narration generated outside the pipeline.

    Reads <ext_dir>/<format>-<rank:02d>.mp3 (+ .mp3.timings.json and .meta.json) written by
    /workspace/jfk-final/gen_narration.py (Chatterbox), checks that the script text it was
    generated from is the text being rendered, then copies audio + timings into the normal
    output path so music, captions, .srt, scene timing and QA run unchanged.
    There is NO fallback: a missing or stale file fails the narration step loudly.
    Returns None on success, 1 on failure.
    """
    import hashlib
    stem = f"{script.get('format') or 'long'}-{int(script['rank']):02d}"
    src = os.path.join(ext_dir, stem + ".mp3")
    meta_path = os.path.join(ext_dir, stem + ".meta.json")
    for need in (src, src + ".timings.json", meta_path):
        if not os.path.exists(need):
            print(f"ERROR: external narration missing: {need}", file=sys.stderr)
            return 1
    with open(meta_path, encoding="utf-8") as fh:
        meta = json.load(fh)
    want = hashlib.sha256(" ".join(script["text"].split()).encode("utf-8")).hexdigest()
    if meta.get("text_sha256") != want:
        print(f"ERROR: external narration {stem} was generated from different script text "
              "(text_sha256 mismatch). Re-run gen_narration.py.", file=sys.stderr)
        return 1
    shutil.copyfile(src, output)
    shutil.copyfile(src + ".timings.json", output + ".timings.json")
    if not _check_audio(output, script["topic"]):
        return 1
    detail = {"voice": meta.get("voice", "external"), "tier": "external",
              "used": meta.get("used", "external narration"),
              "speed": meta.get("speed", ""), "pause_ms": meta.get("pause_ms", "")}
    append_run_log(f"narrate:{script['topic']}", detail)
    _ci_annotation("notice", "narration (external)", f"{script['topic']} - {detail['used']}")
    print(f"Narrated -> {output} [{detail['used']}, tier=external]")
    return None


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
    except Exception as exc:
        print(f"WARNING: could not append to run log ({exc})", file=sys.stderr)


def _restore_caption_spellings(output, display_text, spoken_text, restore):
    """Rewrite timing tokens from spoken forms back to the written script."""
    if display_text == spoken_text:
        return
    path = output + ".timings.json"
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("words"):
            data["words"] = restore(data["words"], display_text, spoken_text)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
    except (OSError, ValueError) as exc:
        print(f"WARNING: could not restore caption spellings ({exc})", file=sys.stderr)


def _ci_annotation(level, title, message):
    """Emit a GitHub Actions workflow-command annotation (no-op outside
    CI) so the voice ACTUALLY used is verifiable straight from the run
    summary/API, without digging through raw logs. Channel lock: every
    clip's annotation must read kokoro (bm_george); a narration failure
    is annotated as an error — the locked narrator never ships silently
    replaced, and never fails silently either."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    text = str(message).replace("%", "%25").replace("\n", "%0A").replace("\r", "%0D")
    print(f"::{level} title={title}::{text}")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/scripts.json")
    parser.add_argument("--outdir", default="data/audio")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--voice", default="")
    parser.add_argument("--tier", default="")
    parser.add_argument("--speed", type=float, default=0.0)
    parser.add_argument("--pause-ms", type=int, default=0)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    try:
        from src.pronounce import apply_lexicon, load_lexicon, merge_lexicon, restore_display_words
    except ImportError:
        from pronounce import apply_lexicon, load_lexicon, merge_lexicon, restore_display_words
    base_lexicon = load_lexicon(config.get("pronunciation_lexicon") or "data/pronunciations.yaml")
    voice = args.voice or config.get("narrator_voice", "en-US-ChristopherNeural")
    # Multi-language: when the channel language is not English and no
    # explicit --voice was passed, use that language's free neural voice
    # (a configured voice already in the target language is kept).
    language = config.get("language", "en") or "en"
    if not args.voice and language.split("-")[0].lower() != "en":
        try:
            from src.localize import voice_for_language
        except ImportError:
            from localize import voice_for_language
        chosen = voice_for_language(language, config.get("narrator_voice", ""))
        if chosen != voice:
            print(f"Language '{language}': narrator voice -> {chosen}")
            voice = chosen
    tier = (args.tier or config.get("narrator_tier", "free") or "free").lower()
    speed = args.speed or float(config.get("narrator_speed", 1.0) or 1.0)
    pause_ms = args.pause_ms or int(config.get("narrator_pause_ms", 350) or 350)
    with open(args.input, encoding="utf-8") as fh:
        scripts = json.load(fh)
    os.makedirs(args.outdir, exist_ok=True)
    try:
        from src import cache
    except ImportError:
        import cache
    cache_enabled = bool(config.get("cache_enabled", True))
    for script in scripts:
        output = os.path.join(args.outdir, f"{script['rank']:02d}-{slug(script['topic'])}.mp3")
        ext_dir = os.environ.get("DEEP_SCAN_EXTERNAL_NARRATION_DIR", "").strip()
        if ext_dir:
            if _use_external_narration(script, output, ext_dir):
                return 1
            continue
        plain = humanize_text(script["text"], pause_ms=pause_ms)
        lexicon = merge_lexicon(base_lexicon, script.get("pronunciations") or {})
        spoken = apply_lexicon(plain, lexicon)
        # Cache: skip re-TTS when the script text + voice settings are
        # unchanged (the timings sidecar is cached alongside the audio).
        # The spoken form is part of the key so a lexicon edit re-narrates.
        key = cache.make_key(script["text"], spoken, voice, tier, speed, pause_ms)
        if cache_enabled and cache.is_cached("narration", key, output):
            print(f"Narrated -> {output} (cached, unchanged script/voice)")
            append_run_log(f"narrate:{script['topic']}",
                           {"voice": voice, "tier": tier, "used": "cached",
                            "speed": speed, "pause_ms": pause_ms})
            _ci_annotation("notice", "narration (cache hit)",
                           f"{script['topic']} — voice={voice} tier={tier} "
                           f"speed={speed} used=cached (same voice/tier key)")
            continue
        used = ""
        try:
            if tier == "paid":
                # Paid tier is explicit: no silent downgrade on missing key.
                used = narrate_elevenlabs(spoken, voice, output)
            elif tier == "local":
                # Locked-narrator guarantee (channel lock 2026-11-03:
                # Kokoro bm_george, speed 0.9): NO fallback. If Kokoro
                # cannot load or synthesize, narrate_kokoro raises and
                # this step fails loudly (exit 1) — Edge TTS or any other
                # voice never silently ships in place of the locked one.
                used = narrate_kokoro(spoken, voice, output, speed)
            else:  # free (default): Edge TTS neural voice + rate/pacing
                if shutil.which("edge-tts"):
                    used = narrate_edge(spoken, voice, output, speed)
                else:
                    try:
                        import edge_tts  # noqa: F401 — library path, no CLI needed
                        used = narrate_edge(spoken, voice, output, speed)
                    except ImportError:
                        print("WARNING: edge-tts not found; trying pyttsx3 fallback.", file=sys.stderr)
                        import pyttsx3
                        engine = pyttsx3.init()
                        engine.save_to_file(spoken, output)
                        engine.runAndWait()
                        used = "pyttsx3 (robotic fallback — install edge-tts for a natural voice)"
        except Exception as exc:
            print(f"ERROR: Narration failed for {script['topic']}: {exc}", file=sys.stderr)
            _ci_annotation("error", "narration FAILED — locked narrator not delivered",
                           f"{script['topic']} (tier={tier}, voice={voice}): {exc}")
            return 1
        _restore_caption_spellings(output, plain, spoken, restore_display_words)
        if not _check_audio(output, script["topic"]):
            _ci_annotation("error", "narration FAILED — audio check",
                           f"{script['topic']}: {output} is empty/silent")
            return 1
        detail = {"voice": voice, "tier": tier, "used": used,
                  "speed": speed, "pause_ms": pause_ms}
        if spoken != plain:
            detail["pronunciation_lexicon"] = config.get("pronunciation_lexicon") or "data/pronunciations.yaml"
        append_run_log(f"narrate:{script['topic']}", detail)
        _ci_annotation("notice", "narration",
                       f"{script['topic']} — voice={voice} tier={tier} "
                       f"speed={speed} used={used}")
        if cache_enabled:
            cache.mark_cached("narration", key, output)
        print(f"Narrated -> {output} [{used}, tier={tier}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
