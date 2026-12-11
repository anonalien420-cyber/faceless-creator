"""Versioned storyboard / scene schema and its validator.

The storyboard is the contract between the script (approved evidence), the
style bible, the asset registry, the renderer and visual QA. It is a plain
JSON document validated by stdlib code with loud, specific errors — the same
philosophy as ``orchestrator.contracts``: a broken handoff fails at the
boundary, never silently downstream.

``schemas/storyboard.schema.json`` mirrors this validator for external tools
(JSON Schema draft 2020-12); the tests assert both accept/reject the same
fixtures. Keep the two in sync.
"""

from __future__ import annotations

import re
from typing import Any

#: Bump on breaking changes; validators refuse unknown versions outright.
SCHEMA_VERSION = "1.0.0"
SUPPORTED_VERSIONS = ("1.0.0",)
KIND = "deep_scan_storyboard"

SCENE_ID_RE = re.compile(r"^scene-\d{3,}$")
QA_STATUSES = ("pending", "passed", "failed")
NARRATION_MODES = ("tts", "tts_unavailable", "fixture")
EVIDENCE_BASES = ("documented", "reconstruction", "framing")

TOP_REQUIRED = (
    "schema_version", "kind", "episode_id", "topic", "format_profile",
    "style_bible", "narration", "output", "scenes", "qa_status",
)
SCENE_REQUIRED = (
    "scene_id", "index", "script_segment", "duration_seconds", "narration",
    "visual", "assets", "style_profile", "evidence", "illustrative",
    "captions", "qa_status",
)
VISUAL_REQUIRED = ("description", "kind", "camera", "motion")
EVIDENCE_REQUIRED = ("claim_ids", "basis")
NARRATION_SCENE_REQUIRED = ("text", "start", "end")
NARRATION_DOC_REQUIRED = ("mode",)
OUTPUT_REQUIRED = ("width", "height", "fps", "format")


class StoryboardError(ValueError):
    """The storyboard document violated the versioned schema."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__(
            "storyboard invalid:\n  - " + "\n  - ".join(self.problems))


def _require_keys(data: Any, keys: tuple[str, ...], where: str,
                  problems: list[str]) -> None:
    if not isinstance(data, dict):
        problems.append(f"{where} must be an object, got {type(data).__name__}")
        return
    missing = [k for k in keys if k not in data]
    if missing:
        problems.append(f"{where} missing required key(s): {', '.join(missing)}")


def _check_positive_number(value: Any, where: str, problems: list[str]) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) \
            or value <= 0:
        problems.append(f"{where} must be a positive number, got {value!r}")


def validate_storyboard(doc: Any) -> dict:
    """Validate a storyboard document; raise ``StoryboardError`` with every
    problem found, else return the document."""
    problems: list[str] = []
    _require_keys(doc, TOP_REQUIRED, "storyboard", problems)
    if problems:
        raise StoryboardError(problems)

    version = doc["schema_version"]
    if not isinstance(version, str) or version not in SUPPORTED_VERSIONS:
        problems.append(
            f"schema_version {version!r} unsupported; expected one of "
            f"{SUPPORTED_VERSIONS}")
    if doc["kind"] != KIND:
        problems.append(f"kind must be {KIND!r}, got {doc['kind']!r}")
    for key in ("episode_id", "topic", "format_profile"):
        if not isinstance(doc[key], str) or not doc[key].strip():
            problems.append(f"{key} must be a non-empty string")
    if doc["qa_status"] not in QA_STATUSES:
        problems.append(f"qa_status {doc['qa_status']!r} not in {QA_STATUSES}")

    bible = doc["style_bible"]
    if not isinstance(bible, dict) or "path" not in bible:
        problems.append("style_bible must be an object with a 'path' key")

    narration = doc["narration"]
    if not isinstance(narration, dict):
        problems.append("narration must be an object")
    else:
        _require_keys(narration, NARRATION_DOC_REQUIRED, "narration", problems)
        if "mode" in narration and narration["mode"] not in NARRATION_MODES:
            problems.append(
                f"narration.mode {narration['mode']!r} not in {NARRATION_MODES}")

    output = doc["output"]
    if not isinstance(output, dict):
        problems.append("output must be an object")
    else:
        _require_keys(output, OUTPUT_REQUIRED, "output", problems)
        for key in ("width", "height", "fps"):
            if key in output:
                _check_positive_number(output[key], f"output.{key}", problems)
        if "format" in output and output["format"] not in ("short", "long"):
            problems.append(
                f"output.format {output['format']!r} must be 'short' or 'long'")

    scenes = doc["scenes"]
    if not isinstance(scenes, list) or not scenes:
        problems.append("scenes must be a non-empty array")
        scenes = []

    seen_ids: set[str] = set()
    for position, scene in enumerate(scenes, start=1):
        where = f"scenes[{position - 1}]"
        _require_keys(scene, SCENE_REQUIRED, where, problems)
        if not isinstance(scene, dict):
            continue
        scene_id = scene.get("scene_id")
        if not isinstance(scene_id, str) or not SCENE_ID_RE.match(scene_id):
            problems.append(
                f"{where}.scene_id {scene_id!r} must match {SCENE_ID_RE.pattern}")
        elif scene_id in seen_ids:
            problems.append(f"duplicate scene_id {scene_id!r}")
        else:
            seen_ids.add(scene_id)
        if scene.get("index") != position:
            problems.append(
                f"{where}.index is {scene.get('index')!r}, must equal its "
                f"1-based position ({position})")
        segment = scene.get("script_segment")
        if not isinstance(segment, str) or not segment.strip():
            problems.append(f"{where}.script_segment must be a non-empty string")
        _check_positive_number(scene.get("duration_seconds"),
                               f"{where}.duration_seconds", problems)
        if scene.get("qa_status") not in QA_STATUSES:
            problems.append(
                f"{where}.qa_status {scene.get('qa_status')!r} not in {QA_STATUSES}")
        if not isinstance(scene.get("illustrative"), bool):
            problems.append(f"{where}.illustrative must be a boolean")

        scene_narration = scene.get("narration")
        _require_keys(scene_narration, NARRATION_SCENE_REQUIRED,
                      f"{where}.narration", problems)
        if isinstance(scene_narration, dict):
            start, end = scene_narration.get("start"), scene_narration.get("end")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                if end <= start:
                    problems.append(
                        f"{where}.narration end ({end}) must be after start ({start})")
            else:
                problems.append(
                    f"{where}.narration start/end must be numbers")
            if not isinstance(scene_narration.get("text"), str) \
                    or not scene_narration["text"].strip():
                problems.append(f"{where}.narration.text must be a non-empty string")

        visual = scene.get("visual")
        _require_keys(visual, VISUAL_REQUIRED, f"{where}.visual", problems)
        if isinstance(visual, dict):
            for key in ("description", "kind", "camera", "motion"):
                if key in visual and (not isinstance(visual[key], str)
                                      or not visual[key].strip()):
                    problems.append(f"{where}.visual.{key} must be a non-empty string")
            characters = visual.get("characters", [])
            if not isinstance(characters, list) or not all(
                    isinstance(c, str) for c in characters):
                problems.append(
                    f"{where}.visual.characters must be a list of strings")

        evidence = scene.get("evidence")
        _require_keys(evidence, EVIDENCE_REQUIRED, f"{where}.evidence", problems)
        if isinstance(evidence, dict):
            claim_ids = evidence.get("claim_ids")
            if not isinstance(claim_ids, list) or not all(
                    isinstance(c, str) and c for c in claim_ids):
                problems.append(
                    f"{where}.evidence.claim_ids must be a list of non-empty strings")
            if evidence.get("basis") not in EVIDENCE_BASES:
                problems.append(
                    f"{where}.evidence.basis {evidence.get('basis')!r} not in "
                    f"{EVIDENCE_BASES}")

        assets = scene.get("assets")
        if not isinstance(assets, list):
            problems.append(f"{where}.assets must be an array")
        else:
            for position_b, asset in enumerate(assets):
                if not isinstance(asset, dict):
                    problems.append(f"{where}.assets[{position_b}] must be an object")
                    continue
                for key in ("asset_id", "path", "kind", "source", "license"):
                    if not isinstance(asset.get(key), str) or not asset[key]:
                        problems.append(
                            f"{where}.assets[{position_b}].{key} must be a "
                            "non-empty string (provenance is mandatory)")

        captions = scene.get("captions")
        if not isinstance(captions, dict) or "cues" not in captions:
            problems.append(f"{where}.captions must be an object with 'cues'")
        else:
            for position_c, cue in enumerate(captions["cues"]):
                if not isinstance(cue, dict) \
                        or not isinstance(cue.get("text"), str) \
                        or not isinstance(cue.get("start"), (int, float)) \
                        or not isinstance(cue.get("end"), (int, float)) \
                        or cue["end"] <= cue["start"]:
                    problems.append(
                        f"{where}.captions.cues[{position_c}] must be "
                        "{start, end, text} with end > start")

    # Cross-scene: narration segments must not overlap and must stay ordered.
    previous_end = 0.0
    for position, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue
        narration = scene.get("narration") or {}
        start, end = narration.get("start"), narration.get("end")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        if start < previous_end - 1e-9:
            problems.append(
                f"scenes[{position}].narration starts at {start} before the "
                f"previous scene ends ({previous_end})")
        previous_end = max(previous_end, float(end))

    if problems:
        raise StoryboardError(problems)
    return doc
