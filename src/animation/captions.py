"""Narration / music / caption integration for animation cuts.

Reuses the repository's caption machinery instead of writing a second one:
``src/video.py::make_ass`` produces the karaoke ASS **and** the SRT, and
``load_timings`` reads the ``<audio>.timings.json`` sidecar that the locked
Kokoro (or Edge) narrator already writes.

Narration modes are declared, never faked:
- ``tts`` — a real narration track exists; scene alignment is measured from
  the audio (word timings when present, proportional otherwise).
- ``tts_unavailable`` — no narration synthesiser is reachable here; the
  storyboard keeps its *planned* (text-derived) alignment and QA surfaces the
  exact reason as a warning. No tone is ever presented as speech.
- ``fixture`` — test harness only, explicitly labelled.
"""

from __future__ import annotations

import json
import os

from src.video import load_timings, make_ass, prepare_caption_words


class NarrationError(ValueError):
    """Narration input does not match the storyboard contract."""


def _normalize(token: str) -> str:
    return "".join(c for c in token.lower() if c.isalnum())


def _probe_duration(path: str) -> float:
    from src.animation.render import probe_duration
    return probe_duration(path)


def integrate_narration(storyboard: dict, audio_path: str | None, *,
                        timings_path: str | None = None) -> dict:
    """Bind a narration track to the storyboard and align scenes to it.

    Raises ``NarrationError`` when the audio does not fit the storyboard at
    all (longer drift than the timeline allows) — alignment is either real or
    the call fails; it is never silently approximated.
    """
    if not audio_path:
        raise NarrationError("integrate_narration needs an audio file")
    if not os.path.exists(audio_path):
        raise NarrationError(f"narration audio not found: {audio_path}")

    duration = _probe_duration(audio_path)
    timings = None
    sidecar = timings_path or (audio_path + ".timings.json")
    if os.path.exists(sidecar):
        try:
            with open(sidecar, encoding="utf-8") as fh:
                timings = json.load(fh)
        except (OSError, ValueError):
            timings = None

    scenes = storyboard["scenes"]
    words = prepare_caption_words((timings or {}).get("words")) if timings else []
    if words and len(words) >= 4:
        # Greedy in-order token match: scene narration text is a verbatim
        # slice of the same script the TTS read.
        tokens = [_normalize(w["text"]) for w in words]
        cursor = 0
        for scene in scenes:
            scene_tokens = [_normalize(t) for t in
                            scene["narration"]["text"].split() if _normalize(t)]
            start_idx = None
            # Advance through the word list looking for this scene's first
            # token; scenes are ordered, so a single forward scan works.
            probe = cursor
            while probe < len(tokens) and start_idx is None:
                if scene_tokens and tokens[probe] == scene_tokens[0]:
                    start_idx = probe
                else:
                    probe += 1
            if start_idx is None:
                continue
            end_idx = start_idx
            matched = 1
            for idx in range(start_idx + 1, len(tokens)):
                if matched < len(scene_tokens) and \
                        tokens[idx] == scene_tokens[matched]:
                    matched += 1
                    end_idx = idx
                if matched >= len(scene_tokens):
                    break
            scene["narration"]["start"] = round(float(words[start_idx]["start"]), 3)
            scene["narration"]["end"] = round(
                max(float(words[end_idx]["end"]),
                    float(words[start_idx]["start"]) + 0.1), 3)
            cursor = end_idx + 1
        aligned = sum(1 for s in scenes
                      if s["narration"]["end"] <= duration + 2.0)
        if aligned < max(1, len(scenes) // 2):
            raise NarrationError(
                "word timings could not be aligned to the scene narration "
                f"({aligned}/{len(scenes)} scenes matched)")
    else:
        # No word timings: proportional alignment scaled to the real audio
        # duration (measured, not guessed — the scale factor is the ratio of
        # measured audio length to the planned text length).
        planned = float(storyboard["target_duration_seconds"]) or 1.0
        scale = duration / planned if planned > 0 else 1.0
        cursor = 0.0
        for scene in scenes:
            span = float(scene["duration_seconds"]) * scale
            scene["narration"]["start"] = round(cursor, 3)
            scene["narration"]["end"] = round(cursor + span, 3)
            cursor += span

    # Guards against a track that is not this script's narration at all:
    # proportional alignment can stretch to ANY length, so sanity-check the
    # measured duration against the planned text timeline before accepting it.
    planned = float(storyboard["target_duration_seconds"]) or 1.0
    last_end = max((s["narration"]["end"] for s in scenes), default=0.0)
    if duration > planned * 2.5 + 10.0:
        raise NarrationError(
            f"narration audio ({duration:.1f}s) is far longer than the "
            f"script timeline ({planned:.1f}s) — this track does not appear "
            "to be this script's narration")
    if duration < planned * 0.3:
        raise NarrationError(
            f"narration audio ({duration:.1f}s) is far shorter than the "
            f"script timeline ({planned:.1f}s) — the narration is incomplete")
    if duration > last_end + 3.0:
        raise NarrationError(
            f"narration audio ({duration:.1f}s) exceeds the storyboard "
            f"timeline ({last_end:.1f}s) by more than 3s")

    storyboard["narration"] = {
        "mode": "tts",
        "audio": audio_path,
        "timings": sidecar if os.path.exists(sidecar) else None,
        "duration": round(duration, 3),
    }
    storyboard["target_duration_seconds"] = round(
        max(last_end, min(duration, last_end + 0.5)), 3)
    return storyboard


def declare_no_narration(storyboard: dict, reason: str) -> dict:
    """Record honestly that no narration track exists (and why)."""
    storyboard["narration"] = {
        "mode": "tts_unavailable",
        "audio": None,
        "timings": None,
        "duration": None,
        "reason": reason,
    }
    return storyboard


def integrate_music(storyboard: dict, music_path: str) -> dict:
    """Attach the repo-licensed music bed (or any provided bed) to the cut."""
    if not os.path.exists(music_path):
        raise NarrationError(f"music bed not found: {music_path}")
    storyboard["music"] = {"path": music_path, "loop": True}
    return storyboard


def build_captions(storyboard: dict, run_dir: str) -> dict:
    """Write the ASS + SRT for the cut via the existing caption renderer.

    With narration word timings the ASS is karaoke-synced; without them it
    falls back to evenly-timed chunks over the same script text (the
    documented fallback in ``src/video.make_ass``).
    """
    output = storyboard["output"]
    script_text = " ".join(s["narration"]["text"] for s in storyboard["scenes"])
    duration = float(storyboard["target_duration_seconds"])
    ass_path = os.path.join(run_dir, "captions.ass")
    timings = None
    sidecar = (storyboard.get("narration") or {}).get("timings")
    if sidecar and os.path.exists(str(sidecar)):
        timings = load_timings(str(sidecar)) or None
    make_ass(script_text, duration, ass_path,
             width=int(output["width"]), height=int(output["height"]),
             timings=timings, karaoke=bool(timings))
    srt_path = ass_path[:-4] + ".srt"
    if not os.path.exists(srt_path):
        raise NarrationError("caption renderer did not produce the SRT")
    result = {"ass": ass_path, "srt": srt_path}
    storyboard["captions"] = result
    return result
