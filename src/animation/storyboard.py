"""Build a versioned storyboard from an APPROVED script + evidence ledger.

Rules (Issue #22):
- The script segment of every scene is a **verbatim slice of the approved
  script** — the builder never writes new narration or facts.
- Every factual sentence is matched to ledger claims; a scene whose evidence
  is documented carries those claim ids, a scene resting on uncertain claims
  is marked ``illustrative`` with the profile's on-screen reconstruction
  label, and a scene with no matched claims is classified ``framing`` (which
  visual QA re-checks for hidden factual assertions).
- Durations come from the Creative Director's hints when present, otherwise
  from a words-per-second estimate — clamped by the format profile.
"""

from __future__ import annotations

from datetime import datetime, timezone

from src.animation.continuity import build_style_bible
from src.animation.formats import get_profile
from src.animation.schemas import KIND, SCHEMA_VERSION, validate_storyboard
from src.orchestrator.agents.evidence_agent import has_concrete_assertion
from src.orchestrator.agents.scriptwriter_agent import fact_in_sentence, sentences

WORDS_PER_SECOND = 2.6
MIN_SCENE_SECONDS = 2.5
CAPTION_CHUNK = 3  # words per caption cue

#: Creative Director shot names -> kind names used by the profiles.
SHOT_TO_KIND = {
    "establishing": "reconstruction",
    "archive_detail": "archive_detail",
    "map_or_diagram": "map",
    "interstitial": "interstitial",
    "evidence_card": "evidence_card",
    "closing": "interstitial",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _estimate_seconds(text: str, profile: dict) -> float:
    words = len((text or "").split())
    seconds = words / WORDS_PER_SECOND
    return round(max(MIN_SCENE_SECONDS,
                     min(float(profile["max_scene_seconds"]), seconds)), 2)


def _split_scenes(script_text: str, scenes: list[dict]) -> list[dict]:
    """Normalise the script's scenes; fall back to sentence chunking."""
    normalised = []
    for position, scene in enumerate(scenes or [], start=1):
        text = str(scene.get("text") or "").strip()
        if not text:
            continue
        normalised.append({
            "index": int(scene.get("index") or position),
            "title": str(scene.get("title") or f"Scene {position}"),
            "text": text,
        })
    if normalised:
        return normalised
    # No scene split in the script: group sentences into a handful of scenes
    # (~5 scenes target, 1-3 sentences each) so even a short script satisfies
    # the profile's minimum scene count without inventing any text.
    lines = sentences(script_text)
    group_size = max(1, -(-len(lines) // 5))  # ceil(n / 5)
    for start in range(0, len(lines), group_size):
        chunk = " ".join(lines[start:start + group_size])
        normalised.append({
            "index": len(normalised) + 1,
            "title": f"Scene {len(normalised) + 1}",
            "text": chunk,
        })
    return normalised


def match_claims(segment: str, claims: list[dict]) -> list[dict]:
    """Ledger claims whose text appears verbatim in the segment."""
    matched = []
    for claim in claims:
        claim_id = str(claim.get("id") or "")
        text = str(claim.get("text") or "")
        if not claim_id or not text:
            continue
        if any(fact_in_sentence(text, sentence) for sentence in sentences(segment)):
            matched.append(claim)
    return matched


def _caption_cues(text: str, start: float, end: float) -> list[dict]:
    words = [w for w in (text or "").split() if w]
    if not words:
        return []
    chunks = [" ".join(words[i:i + CAPTION_CHUNK])
              for i in range(0, len(words), CAPTION_CHUNK)]
    span = max(0.0, end - start)
    per = span / len(chunks)
    return [{
        "start": round(start + i * per, 3),
        "end": round(start + (i + 1) * per, 3),
        "text": chunk,
    } for i, chunk in enumerate(chunks)]


def build_storyboard(*, episode_id: str, topic: str, script_text: str,
                     scenes: list[dict] | None = None,
                     claims: list[dict] | None = None,
                     creative: dict | None = None,
                     profile_id: str = "documentary_animation",
                     output_format: str = "short",
                     narration_mode: str = "tts_unavailable",
                     narration_audio: str | None = None,
                     style_bible_path: str = "",
                     characters: list[dict] | None = None,
                     fps: int = 30) -> dict:
    """Return a validated storyboard document (see ``schemas.py``)."""
    profile = get_profile(profile_id)
    if output_format not in ("short", "long"):
        raise ValueError(f"output_format must be short|long, got {output_format!r}")
    script_text = (script_text or "").strip()
    if not script_text:
        raise ValueError("build_storyboard needs the approved script text")

    claims = list(claims or [])
    plans = {int(p.get("scene", 0)): p for p in
             ((creative or {}).get("scene_plans") or []) if p.get("scene")}
    source_scenes = _split_scenes(script_text, scenes)

    if style_bible_path == "":
        style_bible_path = f"animation/{episode_id}.style_bible.json"
    bible = build_style_bible(episode_id, profile_id,
                              characters=characters)

    width, height = ((1080, 1920) if output_format == "short"
                     else (1920, 1080))
    camera_cycle = list(profile["shot_vocabulary"])
    storyboard_scenes: list[dict] = []
    cursor = 0.0

    for position, source in enumerate(source_scenes, start=1):
        segment = source["text"]
        plan = plans.get(position) or plans.get(source["index"]) or {}
        duration = _estimate_seconds(segment, profile)
        hint = plan.get("duration_hint_seconds")
        if isinstance(hint, (int, float)) and hint > 0:
            duration = round(max(MIN_SCENE_SECONDS,
                                 min(float(profile["max_scene_seconds"]),
                                     float(hint))), 2)

        matched = match_claims(segment, claims)
        tiers = {str(c.get("tier") or "KNOWN") for c in matched}
        concrete = has_concrete_assertion(segment)
        shot = str(plan.get("shot") or "")
        kind = SHOT_TO_KIND.get(shot) or profile["scene_kinds"][0]
        if kind not in profile["scene_kinds"]:
            kind = profile["scene_kinds"][0]
        if matched and tiers <= {"KNOWN"}:
            basis = "documented"
        elif matched:
            # DEBATED/UNKNOWN evidence: the visual must be visibly a
            # reconstruction, never presented as documented evidence.
            basis = "reconstruction"
        else:
            basis = "framing"
        # A drawn reconstruction is illustrative even when the narration
        # behind it is fully documented — a rendering of the past is not a
        # photograph of it. Profiles that show an on-screen label get one.
        illustrative = basis == "reconstruction" or kind == "reconstruction"
        label = (profile["uncertainty_style"]["label"]
                 if illustrative and profile["uncertainty_style"]["on_screen"]
                 else "")

        keywords = list(plan.get("keywords") or [])
        description = (f"{kind} scene '{source['title']}': "
                       + (", ".join(keywords) if keywords else segment[:120]))
        camera = camera_cycle[(position - 1) % len(camera_cycle)]

        start, end = cursor, round(cursor + duration, 3)
        cursor = end
        storyboard_scenes.append({
            "scene_id": f"scene-{position:03d}",
            "index": position,
            "title": source["title"],
            "script_segment": segment,
            "duration_seconds": duration,
            "narration": {"text": segment, "start": start, "end": end},
            "visual": {
                "description": description,
                "kind": kind,
                "camera": camera,
                "motion": profile["default_motion"],
                "characters": [str(c) for c in (plan.get("characters") or [])],
            },
            "assets": [],
            "style_profile": profile_id,
            "evidence": {
                "claim_ids": [str(c.get("id")) for c in matched],
                "basis": basis,
                "matched_tiers": sorted(tiers),
                "asserts_facts": bool(concrete),
            },
            "illustrative": illustrative,
            "uncertainty_label": label,
            "captions": {"cues": _caption_cues(segment, start, end)},
            "qa_status": "pending",
        })

    if len(storyboard_scenes) < profile["min_scenes"]:
        raise ValueError(
            f"profile {profile_id!r} needs at least "
            f"{profile['min_scenes']} scene(s), got {len(storyboard_scenes)}")

    storyboard = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "episode_id": episode_id,
        "topic": topic,
        "format_profile": profile_id,
        "style_bible": {"path": style_bible_path,
                        "version": bible["bible_version"]},
        "created_at": _now(),
        "narration": {
            "mode": narration_mode,
            "audio": narration_audio,
            "timings": None,
            "duration": None,
        },
        "output": {"width": width, "height": height, "fps": fps,
                   "format": output_format},
        "target_duration_seconds": round(cursor, 3),
        "scenes": storyboard_scenes,
        "qa_status": "pending",
        "qa_report": None,
    }
    return validate_storyboard(storyboard)


def scene_manifest(storyboard: dict) -> dict:
    """Compact scene manifest (ids, timing, evidence, asset/qa status)."""
    validate_storyboard(storyboard)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "deep_scan_scene_manifest",
        "episode_id": storyboard["episode_id"],
        "format_profile": storyboard["format_profile"],
        "target_duration_seconds": storyboard["target_duration_seconds"],
        "scenes": [{
            "scene_id": s["scene_id"],
            "index": s["index"],
            "duration_seconds": s["duration_seconds"],
            "narration_start": s["narration"]["start"],
            "narration_end": s["narration"]["end"],
            "visual_kind": s["visual"]["kind"],
            "assets": [a["asset_id"] for a in s["assets"]],
            "evidence": s["evidence"],
            "illustrative": s["illustrative"],
            "qa_status": s["qa_status"],
        } for s in storyboard["scenes"]],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


__all__ = [
    "build_storyboard", "scene_manifest", "match_claims",
    "WORDS_PER_SECOND", "CAPTION_CHUNK",
]
