"""The five initial Animation Department format profiles / skills.

Issue #22 lists five reusable formats. They are **profiles**, not agents:
each profile is a declarative bundle of scene vocabulary, camera language,
uncertainty handling and continuity requirements that the storyboard builder,
the renderer and visual QA all read. Nothing here can run on its own.

Profiles are data only — no network, no I/O — so they are trivially testable
and safe to import from anywhere.
"""

from __future__ import annotations

from typing import Any

#: The four production formats + the character-consistency skill, exactly as
#: the issue enumerates them.
PROFILE_IDS: tuple[str, ...] = (
    "documentary_animation",
    "stickman_explainer",
    "historical_storytelling",
    "educational_explainer",
    "character_consistency",
)

_COMMON_MOTION = ("static", "slow_zoom_in", "slow_zoom_out", "pan_left",
                  "pan_right", "rise")

_PROFILES: dict[str, dict[str, Any]] = {
    "documentary_animation": {
        "id": "documentary_animation",
        "label": "Documentary Animation",
        "kind": "format",
        "summary": "Evidence-led historical documentary scenes: every factual "
                   "visual traces to a ledger claim; reconstructions are "
                   "labelled on screen.",
        "scene_kinds": ("evidence_card", "reconstruction", "map", "timeline",
                        "archive_detail", "interstitial"),
        "shot_vocabulary": _COMMON_MOTION + ("push_in_on_evidence",),
        "uncertainty_style": {
            "label": "ILLUSTRATIVE RECONSTRUCTION — not a photograph",
            "when": "evidence.basis == reconstruction",
            "on_screen": True,
        },
        "palette": ("#101418", "#1f2a33", "#c9a227", "#e8e6df", "#5c748a"),
        "default_motion": "slow_zoom_in",
        "min_scenes": 3,
        "max_scene_seconds": 45.0,
        "requires_style_bible": True,
        "allows_characters": True,
        "asset_kinds": ("generated_local", "imported", "ai_generated"),
        "narration": "required_for_publish",
    },
    "stickman_explainer": {
        "id": "stickman_explainer",
        "label": "Stickman Explainer",
        "kind": "format",
        "summary": "Original stick-figure explainers for business/economics "
                   "and general topics. Original figures only — no "
                   "copyrighted characters.",
        "scene_kinds": ("diagram", "timeline", "character_beat", "interstitial"),
        "shot_vocabulary": _COMMON_MOTION + ("follow_action",),
        "uncertainty_style": {
            "label": "SIMPLIFIED ILLUSTRATION",
            "when": "any scene without ledger evidence",
            "on_screen": False,
        },
        "palette": ("#141414", "#f5f5f0", "#e63946", "#457b9d", "#2a9d8f"),
        "default_motion": "pan_right",
        "min_scenes": 3,
        "max_scene_seconds": 30.0,
        "requires_style_bible": True,
        "allows_characters": True,
        "asset_kinds": ("generated_local", "imported"),
        "narration": "required_for_publish",
    },
    "historical_storytelling": {
        "id": "historical_storytelling",
        "label": "Historical Storytelling",
        "kind": "format",
        "summary": "Period-aware visual reconstruction; uncertain details are "
                   "visibly treated as reconstructions, never as evidence.",
        "scene_kinds": ("reconstruction", "map", "archive_detail",
                        "evidence_card", "interstitial"),
        "shot_vocabulary": _COMMON_MOTION + ("period_pan",),
        "uncertainty_style": {
            "label": "RECONSTRUCTION — details may differ from the record",
            "when": "evidence.basis != documented",
            "on_screen": True,
        },
        "palette": ("#1a140e", "#3e2f23", "#d4a373", "#faedcd", "#6c584c"),
        "default_motion": "slow_zoom_out",
        "min_scenes": 3,
        "max_scene_seconds": 45.0,
        "requires_style_bible": True,
        "allows_characters": True,
        "asset_kinds": ("generated_local", "imported"),
        "narration": "required_for_publish",
    },
    "educational_explainer": {
        "id": "educational_explainer",
        "label": "Educational Explainer",
        "kind": "format",
        "summary": "Clear diagrams, timelines, maps and visual metaphors; "
                   "one idea per scene, captions carry the lesson.",
        "scene_kinds": ("diagram", "timeline", "map", "metaphor",
                        "interstitial"),
        "shot_vocabulary": _COMMON_MOTION + ("reveal_diagram",),
        "uncertainty_style": {
            "label": "SIMPLIFIED DIAGRAM",
            "when": "evidence.basis != documented",
            "on_screen": False,
        },
        "palette": ("#0d1b2a", "#1b263b", "#415a77", "#e0e1dd", "#ffb703"),
        "default_motion": "rise",
        "min_scenes": 3,
        "max_scene_seconds": 30.0,
        "requires_style_bible": True,
        "allows_characters": True,
        "asset_kinds": ("generated_local", "imported"),
        "narration": "required_for_publish",
    },
    "character_consistency": {
        "id": "character_consistency",
        "label": "Character Consistency",
        "kind": "skill",
        "summary": "Reusable character/style bible and continuity checks "
                   "across scenes; usable on its own for character-led "
                   "series and as the rule source for the other formats.",
        "scene_kinds": ("character_beat", "diagram", "interstitial"),
        "shot_vocabulary": _COMMON_MOTION,
        "uncertainty_style": {
            "label": "ILLUSTRATIVE",
            "when": "evidence.basis != documented",
            "on_screen": False,
        },
        "palette": ("#101010", "#f0f0f0", "#ffbe0b", "#fb5607", "#3a86ff"),
        "default_motion": "static",
        "min_scenes": 1,
        "max_scene_seconds": 45.0,
        "requires_style_bible": True,
        "allows_characters": True,
        "asset_kinds": ("generated_local", "imported"),
        "narration": "optional",
    },
}

REQUIRED_PROFILE_KEYS = (
    "id", "label", "kind", "summary", "scene_kinds", "shot_vocabulary",
    "uncertainty_style", "palette", "default_motion", "min_scenes",
    "max_scene_seconds", "requires_style_bible", "allows_characters",
    "asset_kinds", "narration",
)


class ProfileError(ValueError):
    """An unknown or malformed format profile was requested."""


def get_profile(profile_id: str) -> dict[str, Any]:
    """Return a copy of one profile; raise ``ProfileError`` if unknown."""
    profile = _PROFILES.get(profile_id)
    if profile is None:
        raise ProfileError(
            f"unknown format profile {profile_id!r}; available: "
            f"{', '.join(PROFILE_IDS)}")
    # Copy so callers cannot mutate the registry.
    return {
        **profile,
        "scene_kinds": tuple(profile["scene_kinds"]),
        "shot_vocabulary": tuple(profile["shot_vocabulary"]),
        "palette": tuple(profile["palette"]),
        "asset_kinds": tuple(profile["asset_kinds"]),
        "uncertainty_style": dict(profile["uncertainty_style"]),
    }


def all_profiles() -> dict[str, dict[str, Any]]:
    """Every profile keyed by id (copies)."""
    return {pid: get_profile(pid) for pid in PROFILE_IDS}


def validate_profile(profile_id: str) -> list[str]:
    """Structural problems with a registered profile (empty list = valid)."""
    try:
        profile = get_profile(profile_id)
    except ProfileError as exc:
        return [str(exc)]
    problems = []
    for key in REQUIRED_PROFILE_KEYS:
        if key not in profile:
            problems.append(f"profile {profile_id!r} missing {key!r}")
    if profile.get("kind") not in ("format", "skill"):
        problems.append(f"profile {profile_id!r} kind must be format|skill")
    if not profile.get("scene_kinds"):
        problems.append(f"profile {profile_id!r} has no scene_kinds")
    if not profile.get("shot_vocabulary"):
        problems.append(f"profile {profile_id!r} has no shot_vocabulary")
    return problems
