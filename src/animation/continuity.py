"""Style / character bible manifests and cross-scene continuity checks.

The bible is an explicit, versioned, reusable JSON manifest written once per
project (or per series) and referenced by every storyboard
(``style_bible.path``). Continuity QA reads the SAME manifest — a scene that
uses an undeclared character or a foreign style profile fails loudly instead
of drifting.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from src.animation.formats import ProfileError, get_profile

BIBLE_KIND = "deep_scan_style_bible"
BIBLE_VERSION = 1

#: Repo-shipped default font (present on the CI images and documented in
#: setup docs); the renderer falls back to drawtext's default if missing.
DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_style_bible(episode_id: str, profile_id: str, *,
                      characters: list[dict] | None = None,
                      brand: str = "", palette_override: tuple | None = None,
                      font: str = DEFAULT_FONT) -> dict:
    """Build the reusable style/character bible for one project or series.

    ``characters`` entries need at least ``id`` and ``name``; everything else
    is free-form description the renderer/QA treat as the constant appearance
    contract for that character.
    """
    profile = get_profile(profile_id)  # raises ProfileError on a bad id
    registry = []
    seen: set[str] = set()
    for entry in characters or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            raise ValueError("each character needs an 'id'")
        if entry["id"] in seen:
            raise ValueError(f"duplicate character id {entry['id']!r}")
        seen.add(entry["id"])
        registry.append({
            "id": str(entry["id"]),
            "name": str(entry.get("name") or entry["id"]),
            "description": str(entry.get("description") or ""),
            "constants": dict(entry.get("constants") or {}),
        })
    return {
        "kind": BIBLE_KIND,
        "bible_version": BIBLE_VERSION,
        "episode_id": episode_id,
        "format_profile": profile_id,
        "created_at": _now(),
        "brand": brand,
        "palette": list(palette_override or profile["palette"]),
        "font": font if os.path.exists(font) else "",
        "motion_default": profile["default_motion"],
        "camera_vocabulary": list(profile["shot_vocabulary"]),
        "uncertainty_label": profile["uncertainty_style"]["label"],
        "characters": registry,
        "rules": {
            "scene_style_profile_must_match": True,
            "characters_must_be_registered": True,
            "camera_moves_must_be_in_vocabulary": True,
            "original_artwork_only": True,
            "no_copyrighted_characters": True,
        },
    }


def save_style_bible(path: str, bible: dict) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(bible, fh, indent=2)
    os.replace(tmp, path)
    return path


def load_style_bible(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        bible = json.load(fh)
    if not isinstance(bible, dict) or bible.get("kind") != BIBLE_KIND:
        raise ValueError(f"{path} is not a style bible ({BIBLE_KIND})")
    if bible.get("bible_version") != BIBLE_VERSION:
        raise ValueError(
            f"style bible version {bible.get('bible_version')!r} unsupported; "
            f"expected {BIBLE_VERSION}")
    return bible


def check_continuity(storyboard: dict, bible: dict | None) -> list[dict]:
    """Continuity findings: one dict per check ({check, ok, detail})."""
    findings: list[dict] = []

    def add(check: str, ok: bool, detail: str) -> None:
        findings.append({"check": check, "ok": bool(ok), "detail": detail})

    if bible is None:
        add("style_bible_present", False,
            "no style bible was provided; continuity cannot be checked")
        return findings

    add("style_bible_present", True,
        f"bible v{bible.get('bible_version')} for episode "
        f"{bible.get('episode_id')!r}")
    add("style_bible_profile",
        bible.get("format_profile") == storyboard.get("format_profile"),
        f"bible profile {bible.get('format_profile')!r} vs storyboard "
        f"{storyboard.get('format_profile')!r}")

    try:
        profile = get_profile(storyboard.get("format_profile", ""))
    except ProfileError as exc:
        add("format_profile_known", False, str(exc))
        profile = None
    else:
        add("format_profile_known", True, profile["label"])

    registered = {c.get("id") for c in bible.get("characters") or []}
    scenes = storyboard.get("scenes") or []
    style_mismatches = [s.get("scene_id") for s in scenes
                        if s.get("style_profile") != bible.get("format_profile")]
    add("scene_style_profiles", not style_mismatches,
        f"all {len(scenes)} scene(s) match the bible profile"
        if not style_mismatches else
        f"scene(s) with a foreign style profile: {style_mismatches}")

    undeclared: list[str] = []
    camera_moves: set[str] = set()
    for scene in scenes:
        visual = scene.get("visual") or {}
        for character in visual.get("characters") or []:
            if character not in registered:
                undeclared.append(f"{scene.get('scene_id')}:{character}")
        camera_moves.add(visual.get("camera", ""))
    add("characters_registered", not undeclared,
        f"all characters registered ({sorted(registered) or 'none'})"
        if not undeclared else
        f"undeclared character reference(s): {undeclared}")

    if profile is not None:
        vocabulary = set(profile["shot_vocabulary"])
        off_vocabulary = sorted(m for m in camera_moves
                                if m and m not in vocabulary)
        add("camera_vocabulary", not off_vocabulary,
            f"camera moves within {profile['label']} vocabulary"
            if not off_vocabulary else
            f"camera move(s) outside the vocabulary: {off_vocabulary}")

    palette = bible.get("palette") or []
    add("palette_defined", bool(palette) and all(
        isinstance(c, str) and c.startswith("#") and len(c) in (4, 7)
        for c in palette),
        f"{len(palette)} palette colour(s)")

    add("original_artwork_rule",
        bool((bible.get("rules") or {}).get("original_artwork_only")),
        "bible forbids copyrighted characters and copied creator artwork")
    return findings
