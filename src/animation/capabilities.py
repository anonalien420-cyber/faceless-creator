"""Honest capability report for the Animation Department.

Same vocabulary as ``providers.capability_report``: every capability is
``ok``, ``needs_*`` or ``unavailable`` **with a reason** — a missing
integration can never look like a successful zero, and nothing here
pretends a paid or unreachable service exists.
"""

from __future__ import annotations

import importlib.util
import os
import shutil

#: Repo-shipped font used for burned-in animation text (drawtext).
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _state(ok: bool, reason: str = "", *, needs: str = "") -> dict:
    if ok:
        return {"state": "ok", "reason": ""}
    return {"state": f"needs_{needs}" if needs else "unavailable",
            "reason": reason}


def font_path() -> str:
    for candidate in FONT_CANDIDATES:
        if os.path.exists(candidate):
            return candidate
    return ""


def capability_report(adapters=None) -> dict:
    """What this environment can actually do for animation, right now."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    kokoro = importlib.util.find_spec("kokoro") is not None
    soundfile = importlib.util.find_spec("soundfile") is not None
    external = getattr(adapters, "visual_asset", None) if adapters else None

    report = {
        "ffmpeg": _state(bool(ffmpeg),
                         "ffmpeg not found on PATH — install the free system "
                         "package; the local renderer cannot run without it",
                         needs="ffmpeg"),
        "ffprobe": _state(bool(ffprobe),
                          "ffprobe not found on PATH — probe/QA checks that "
                          "need it are skipped with a visible reason",
                          needs="ffprobe"),
        "local_renderer": _state(bool(ffmpeg),
                                 "no-cost local rendering needs ffmpeg",
                                 needs="ffmpeg"),
        "font": _state(bool(font_path()),
                       "no TTF font found for burned-in titles/labels"),
        "raster_assets": _state(True,
                                "stdlib PNG raster always available"),
        "kokoro_narrator": _state(bool(kokoro and soundfile),
                                  "kokoro + soundfile not installed and the "
                                  "model weights are unreachable offline; "
                                  "narration.mode stays 'tts_unavailable' "
                                  "and QA reports it as a warning",
                                  needs="kokoro"),
        "external_image_api": _state(bool(callable(external)),
                                     "no external image/video adapter is bound "
                                     "(optional; the local $0 path is used)"),
        "network_required": {"state": "ok",
                             "reason": "the baseline animation path makes "
                                       "zero network calls"},
        "paid_services": {"state": "ok",
                          "reason": "none required; no paid dependency is "
                                    "installed or called"},
    }
    return report


def capability_summary(adapters=None) -> str:
    report = capability_report(adapters)
    lines = ["ANIMATION CAPABILITIES"]
    for name in sorted(report):
        entry = report[name]
        marker = {"ok": "[ok]      ", "unavailable": "[unavail. ]"}.get(
            entry["state"], "[needs    ]")
        line = f"  {marker} {name}"
        if entry["reason"]:
            line += f"  — {entry['reason']}"
        lines.append(line)
    blocked = [n for n, s in report.items() if s["state"] != "ok"]
    lines.append(f"{len(report)} capability(ies); "
                 f"{len(blocked)} not fully usable: "
                 f"{', '.join(sorted(blocked)) or 'none'}")
    return "\n".join(lines)
