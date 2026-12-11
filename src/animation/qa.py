"""Visual / storyboard QA for animation cuts.

Ten named checks (Issue #22's acceptance list, one for one):

1.  ``scene_coverage``          — every script sentence is covered by a scene
2.  ``script_scene_alignment``  — scene segments are verbatim script slices
3.  ``missing_assets``          — every scene asset exists and hashes match
4.  ``continuity``              — style bible / character continuity
5.  ``duration``                — timeline adds up, within profile limits
6.  ``narration_alignment``     — narration segments are coherent and in range
7.  ``captions``                — ASS/SRT exist, in range, non-empty
8.  ``audio``                   — narration/music reality check (never faked)
9.  ``factual_traceability``    — every visual traces to the ledger, or is
                                  visibly labelled illustrative / pure framing
10. ``video_output``            — the rendered MP4 is real and correct

A failed check means QA status ``failed``: the pipeline records a rework
task and never overwrites an accepted cut. Warnings (e.g. ``tts_unavailable``)
are reported with their exact reason and never silent.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone

from src.animation.continuity import check_continuity
from src.animation.formats import get_profile
from src.animation.render import RenderError, is_valid_mp4, probe
from src.animation.schemas import validate_storyboard
from src.animation.storyboard import match_claims
from src.orchestrator.agents.evidence_agent import has_concrete_assertion
from src.orchestrator.agents.scriptwriter_agent import sentences

SILENCE_BELOW_DB = -50.0  # mean_volume at or below this counts as silence


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _finding(check: str, ok: bool, detail: str, *,
             severity: str = "error") -> dict:
    return {"check": check, "ok": bool(ok), "severity": severity,
            "detail": detail}


def check_scene_coverage(storyboard: dict, script_text: str) -> dict:
    script_sentences = [s for s in sentences(script_text) if s]
    covered = " ".join(_norm(s["script_segment"]) for s in storyboard["scenes"])
    missing = [s for s in script_sentences if _norm(s) not in covered]
    return _finding(
        "scene_coverage", not missing,
        f"all {len(script_sentences)} script sentence(s) covered"
        if not missing else
        f"{len(missing)} script sentence(s) in no scene: "
        + "; ".join(m[:70] for m in missing[:3]))


def check_script_alignment(storyboard: dict, script_text: str) -> dict:
    whole = _norm(script_text)
    misaligned = []
    for scene in storyboard["scenes"]:
        segment = _norm(scene["script_segment"])
        if not segment or segment not in whole:
            misaligned.append(scene["scene_id"])
    return _finding(
        "script_scene_alignment", not misaligned,
        f"all {len(storyboard['scenes'])} scene segment(s) are verbatim "
        "script slices"
        if not misaligned else
        f"scene(s) whose segment is not in the approved script: {misaligned}")


def check_assets(storyboard: dict) -> dict:
    import hashlib
    problems = []
    for scene in storyboard["scenes"]:
        assets = scene.get("assets") or []
        if not assets:
            problems.append(f"{scene['scene_id']}: no assets")
            continue
        for asset in assets:
            path = asset.get("path", "")
            if not path or not os.path.exists(path):
                problems.append(f"{scene['scene_id']}: asset missing ({path})")
                continue
            if os.path.getsize(path) < 64:
                problems.append(f"{scene['scene_id']}: asset file is empty")
                continue
            expected = asset.get("sha256", "")
            if expected:
                digest = hashlib.sha256()
                with open(path, "rb") as fh:
                    for block in iter(lambda: fh.read(65536), b""):
                        digest.update(block)
                if digest.hexdigest() != expected:
                    problems.append(
                        f"{scene['scene_id']}: asset hash mismatch for {path}")
    return _finding(
        "missing_assets", not problems,
        f"all assets present and hashed across "
        f"{len(storyboard['scenes'])} scene(s)"
        if not problems else "; ".join(problems[:4]))


def check_duration(storyboard: dict) -> dict:
    profile = get_profile(storyboard["format_profile"])
    problems = []
    total = 0.0
    for scene in storyboard["scenes"]:
        duration = float(scene["duration_seconds"])
        if duration <= 0:
            problems.append(f"{scene['scene_id']}: non-positive duration")
        if duration > float(profile["max_scene_seconds"]) + 1e-6:
            problems.append(
                f"{scene['scene_id']}: {duration}s exceeds the profile max "
                f"{profile['max_scene_seconds']}s")
        total += duration
    target = float(storyboard["target_duration_seconds"])
    if abs(total - target) > 0.05:
        problems.append(
            f"scene durations sum to {total:.2f}s but the timeline says "
            f"{target:.2f}s")
    return _finding(
        "duration", not problems,
        f"timeline consistent at {target:.1f}s across "
        f"{len(storyboard['scenes'])} scene(s)"
        if not problems else "; ".join(problems[:4]))


def check_narration_alignment(storyboard: dict) -> dict:
    """Narration segments must be coherent, in-range and match the script."""
    problems = []
    target = float(storyboard["target_duration_seconds"])
    previous_end = -1e-9
    for scene in storyboard["scenes"]:
        narration = scene["narration"]
        start, end = float(narration["start"]), float(narration["end"])
        if start < -1e-6:
            problems.append(f"{scene['scene_id']}: negative start {start}")
        if end <= start:
            problems.append(
                f"{scene['scene_id']}: end {end} not after start {start}")
        if start < previous_end - 1e-6:
            problems.append(
                f"{scene['scene_id']}: overlaps the previous narration "
                f"segment ({start} < {previous_end})")
        previous_end = max(previous_end, end)
        if end > target + 0.05:
            problems.append(
                f"{scene['scene_id']}: narration ends at {end}s, past the "
                f"{target}s timeline")
        if _norm(narration["text"]) != _norm(scene["script_segment"]):
            problems.append(
                f"{scene['scene_id']}: narration text diverges from its "
                "script segment")
    mode = (storyboard.get("narration") or {}).get("mode")
    if mode == "tts":
        audio_duration = float((storyboard.get("narration") or {}).get("duration") or 0)
        if audio_duration and previous_end > audio_duration + 3.0:
            problems.append(
                f"scene timeline ({previous_end:.1f}s) overruns the narration "
                f"audio ({audio_duration:.1f}s)")
    return _finding(
        "narration_alignment", not problems,
        f"narration segments coherent through {previous_end:.1f}s "
        f"(mode={mode})"
        if not problems else "; ".join(problems[:4]))


def check_captions(storyboard: dict) -> dict:
    captions = storyboard.get("captions") or {}
    problems = []
    for key in ("ass", "srt"):
        path = captions.get(key)
        if not path or not os.path.exists(path):
            problems.append(f"{key} file missing ({path or 'not built'})")
        elif os.path.getsize(path) < 32:
            problems.append(f"{key} file is empty")
    target = float(storyboard["target_duration_seconds"])
    scene_cues = [cue for scene in storyboard["scenes"]
                  for cue in scene["captions"]["cues"]]
    if not scene_cues:
        problems.append("no caption cues in any scene")
    else:
        last_end = max(float(c["end"]) for c in scene_cues)
        if last_end > target + 1.0:
            problems.append(
                f"captions run to {last_end:.1f}s past the {target}s timeline")
        if any(not str(c.get("text", "")).strip() for c in scene_cues):
            problems.append("empty caption cue text")
    if os.path.exists(str(captions.get("srt") or "")):
        with open(captions["srt"], encoding="utf-8") as fh:
            if "-->" not in fh.read():
                problems.append("SRT contains no cues")
    return _finding(
        "captions", not problems,
        f"{len(scene_cues)} caption cue(s) in ASS+SRT, within the timeline"
        if not problems else "; ".join(problems[:4]))


def _mean_volume(path: str) -> float | None:
    completed = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", path, "-af", "volumedetect",
         "-f", "null", "-"],
        capture_output=True, text=True, check=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?) dB",
                      completed.stderr or "")
    if not match:
        return None
    return float(match.group(1))


def check_audio(storyboard: dict) -> dict:
    narration = storyboard.get("narration") or {}
    mode = narration.get("mode")
    target = float(storyboard["target_duration_seconds"])
    if mode == "tts":
        audio = narration.get("audio")
        if not audio or not os.path.exists(audio):
            return _finding("audio", False,
                            "narration mode is 'tts' but no audio file exists")
        try:
            duration = probe(audio)["duration"]
        except RenderError as exc:
            return _finding("audio", False, f"narration audio unreadable: {exc}")
        if abs(duration - target) > 3.0:
            return _finding(
                "audio", False,
                f"narration audio ({duration:.1f}s) drifts from the "
                f"timeline ({target:.1f}s) by more than 3s")
        mean = _mean_volume(audio)
        if mean is not None and mean <= SILENCE_BELOW_DB:
            return _finding(
                "audio", False,
                f"narration audio is silent (mean_volume {mean} dB)")
        return _finding("audio", True,
                        f"narration track present ({duration:.1f}s, "
                        f"mean_volume {mean if mean is not None else 'n/a'} dB)")
    if mode == "fixture":
        return _finding(
            "audio", True,
            "fixture audio track (explicitly labelled test harness, never "
            "presented as narration)", severity="warning")
    # tts_unavailable: honest warning with the exact reason, not a fake pass.
    reason = narration.get("reason") or (
        "no narration synthesiser is reachable in this environment")
    return _finding("audio", True,
                    f"no narration track (mode=tts_unavailable): {reason}",
                    severity="warning")


def check_traceability(storyboard: dict, claims: list[dict]) -> dict:
    by_id = {str(c.get("id")): c for c in claims}
    profile = get_profile(storyboard["format_profile"])
    problems = []
    for scene in storyboard["scenes"]:
        evidence = scene["evidence"]
        segment = scene["script_segment"]
        claim_ids = evidence["claim_ids"]
        basis = evidence["basis"]
        if basis == "documented":
            if not claim_ids:
                problems.append(
                    f"{scene['scene_id']}: presented as documented with no "
                    "evidence claim ids")
            for claim_id in claim_ids:
                claim = by_id.get(claim_id)
                if claim is None:
                    problems.append(
                        f"{scene['scene_id']}: unknown claim id {claim_id!r}")
                elif str(claim.get("tier", "KNOWN")) != "KNOWN":
                    problems.append(
                        f"{scene['scene_id']}: {claim_id} is tier "
                        f"{claim.get('tier')} — not documented evidence")
        elif basis == "reconstruction":
            if not scene.get("illustrative"):
                problems.append(
                    f"{scene['scene_id']}: reconstruction not marked "
                    "illustrative")
            if not (scene.get("uncertainty_label") or "").strip():
                problems.append(
                    f"{scene['scene_id']}: reconstruction carries no "
                    "on-screen uncertainty label")
        elif basis == "framing":
            if has_concrete_assertion(segment):
                # A factual-sounding visual with zero ledger backing is
                # exactly the "untraceable factual visual" QA must reject.
                problems.append(
                    f"{scene['scene_id']}: framing scene contains factual "
                    "assertions with no ledger claim (untraceable)")
        # Sentence-level re-check for every factual sentence.
        for sentence in sentences(segment):
            if not has_concrete_assertion(sentence):
                continue
            if not match_claims(sentence, claims):
                problems.append(
                    f"{scene['scene_id']}: sentence with no ledger claim: "
                    f"{sentence[:70]!r}")
        label = scene.get("uncertainty_label") or ""
        if scene.get("illustrative") and profile["uncertainty_style"]["on_screen"] \
                and not label.strip():
            problems.append(
                f"{scene['scene_id']}: illustrative scene carries no on-screen "
                "uncertainty label")
        if scene.get("illustrative") and label \
                and label != profile["uncertainty_style"]["label"]:
            problems.append(
                f"{scene['scene_id']}: uncertainty label differs from the "
                "profile contract")
    # de-duplicate while preserving order
    seen, unique = set(), []
    for problem in problems:
        if problem not in seen:
            seen.add(problem)
            unique.append(problem)
    return _finding(
        "factual_traceability", not unique,
        f"every factual visual traces to the ledger across "
        f"{len(storyboard['scenes'])} scene(s)"
        if not unique else "; ".join(unique[:4]))


def check_video_output(storyboard: dict, run_dir: str) -> dict:
    video = os.path.join(run_dir, "animation.mp4")
    if not os.path.exists(video):
        return _finding("video_output", False, f"no rendered cut at {video}")
    if not is_valid_mp4(video):
        return _finding("video_output", False,
                        f"{video} is not a valid MP4 (missing ftyp/too small)")
    try:
        info = probe(video)
    except RenderError as exc:
        return _finding("video_output", False, f"probe failed: {exc}")
    target = float(storyboard["target_duration_seconds"])
    tolerance = max(1.0, target * 0.08)
    if abs(info["duration"] - target) > tolerance:
        return _finding(
            "video_output", False,
            f"rendered duration {info['duration']:.2f}s vs timeline "
            f"{target:.2f}s (tolerance {tolerance:.2f}s)")
    expected_w = int(storyboard["output"]["width"])
    expected_h = int(storyboard["output"]["height"])
    if (info["width"], info["height"]) != (expected_w, expected_h):
        return _finding(
            "video_output", False,
            f"rendered {info['width']}x{info['height']} but the storyboard "
            f"specifies {expected_w}x{expected_h}")
    return _finding(
        "video_output", True,
        f"valid MP4 {info['width']}x{info['height']} at "
        f"{info['duration']:.2f}s with audio track: {info['has_audio']}")


def run_visual_qa(storyboard: dict, *, run_dir: str, script_text: str,
                  claims: list[dict] | None = None,
                  bible: dict | None = None,
                  require_video: bool = True) -> dict:
    """Run every check, stamp QA status, and return the report.

    The report is JSON-able and is written by the pipeline next to the cut.
    ``overall`` is ``fail`` if ANY error-severity check fails; warnings never
    mask a failure and are always listed with their reason.
    """
    validate_storyboard(storyboard)
    claims = list(claims or [])
    checks = [
        check_scene_coverage(storyboard, script_text),
        check_script_alignment(storyboard, script_text),
        check_assets(storyboard),
        check_duration(storyboard),
        check_narration_alignment(storyboard),
        check_captions(storyboard),
        check_audio(storyboard),
        check_traceability(storyboard, claims),
    ]
    if require_video:
        checks.append(check_video_output(storyboard, run_dir))
    continuity = check_continuity(storyboard, bible)
    checks.extend(_finding(f"continuity:{f['check']}", f["ok"], f["detail"])
                  for f in continuity)

    failed = [c["check"] for c in checks if not c["ok"]]
    warnings = [c for c in checks if c["ok"] and c["severity"] == "warning"]
    overall = "pass" if not failed else "fail"
    # The report speaks "pass"/"fail"; the schema's qa_status enum speaks
    # "passed"/"failed" — stamp the document with the schema vocabulary.
    stamp = "passed" if overall == "pass" else "failed"
    storyboard["qa_status"] = stamp
    storyboard["qa_report"] = os.path.join(run_dir, "animation_qa.json")
    for scene in storyboard["scenes"]:
        scene["qa_status"] = stamp
    report = {
        "kind": "deep_scan_animation_qa",
        "episode_id": storyboard["episode_id"],
        "overall": overall,
        "checks": checks,
        "failed": failed,
        "warnings": [{"check": w["check"], "detail": w["detail"]}
                     for w in warnings],
        "narration_mode": (storyboard.get("narration") or {}).get("mode"),
        "video": os.path.join(run_dir, "animation.mp4")
        if require_video else None,
        "generated_at": _now(),
    }
    return report


def write_qa_report(report: dict, path: str) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return path
