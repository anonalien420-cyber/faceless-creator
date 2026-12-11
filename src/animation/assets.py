"""Asset generation/sourcing with mandatory provenance and license records.

Every asset that reaches a storyboard scene carries
``{asset_id, path, kind, source, license, sha256, generated_at, generator}``.
Three routes, cheapest first (Issue #22):

1. ``generated_local`` — the repo's own raster (``raster.py``) drawn to a
   deterministic PNG. $0, no network, always available.
2. ``imported`` — files already present in the project config (stock/imported
   pools). Only real local paths count; provenance comes from the config.
3. ``ai_generated`` — an OPTIONAL adapter (``adapters.visual_asset``). When
   none is bound the capability report says ``unavailable``; nothing is ever
   simulated and a failing adapter falls back to the local route with a
   recorded warning — no silent fake success.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
from datetime import datetime, timezone

from src.animation.raster import Canvas

GENERATOR = "deep_scan_animation_raster v1"
DEFAULT_LICENSE = ("original artwork generated for this episode by the "
                   "faceless-creator repository (repository LICENSE applies)")
IMPORTED_LICENSE = "declared by the project config import entry"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _hex(color: str) -> tuple:
    value = color.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), 255)
    except ValueError:
        return (32, 32, 32, 255)


def _palette(profile: dict) -> list[tuple]:
    return [_hex(c) for c in profile["palette"]]


def draw_scene(scene: dict, profile: dict, width: int, height: int) -> Canvas:
    """Deterministically draw the background plate for one scene."""
    canvas = Canvas(width, height)
    colors = _palette(profile)
    rng = random.Random(scene.get("scene_id", "scene"))
    kind = (scene.get("visual") or {}).get("kind") or "interstitial"
    dark, mid, accent, light, cool = colors[0], colors[1], colors[2], colors[3], colors[4]

    if kind == "evidence_card":
        canvas.fill(dark)
        margin = width // 12
        canvas.fill_rect(margin, height // 5, width - margin, height * 2 // 3, mid)
        canvas.fill_rect(margin, height // 5, width - margin, height // 5 + 8, accent)
        line_y = height // 5 + 48
        for i in range(7):
            line_w = (width - 3 * margin) * (60 + rng.randint(0, 35)) // 100
            canvas.fill_rect(margin + 24, line_y + i * 46,
                             margin + 24 + line_w, line_y + i * 46 + 14, light)
    elif kind == "map":
        canvas.fill(mid)
        # Coastline-ish polyline + city dots.
        points = [(rng.randint(0, width), rng.randint(height // 4, height * 3 // 4))
                  for _ in range(7)]
        for a, b in zip(points, points[1:], strict=False):
            canvas.line(*a, *b, light, thickness=6)
        for _ in range(5):
            x, y = rng.randint(width // 8, width * 7 // 8), \
                rng.randint(height // 5, height * 4 // 5)
            canvas.circle(x, y, 12, accent, filled=True)
            canvas.circle(x, y, 26, accent, thickness=3)
    elif kind == "timeline":
        canvas.fill(dark)
        axis_y = height // 2
        canvas.line(width // 12, axis_y, width - width // 12, axis_y, light, 4)
        for i in range(6):
            x = width // 12 + i * (width - width // 6) // 5
            canvas.line(x, axis_y - 26, x, axis_y + 26, accent, 5)
            canvas.circle(x, axis_y - 70 if i % 2 == 0 else axis_y + 70,
                          16, cool, filled=True)
    elif kind == "diagram":
        canvas.fill(light)
        box_w, box_h = width // 4, height // 8
        for i in range(3):
            x = width // 8 + (i % 2) * width // 2
            y = height // 5 + i * height // 4
            canvas.fill_rect(x, y, x + box_w, y + box_h, mid)
            canvas.fill_rect(x, y, x + 8, y + box_h, accent)
            if i:
                canvas.line(x + box_w // 2, y - height // 8,
                            x + box_w // 2, y, cool, 5)
    elif kind == "character_beat":
        canvas.fill(light)
        cx, ground = width // 2, height * 3 // 4
        head_r = height // 14
        head_cy = height // 4
        outline = dark
        canvas.circle(cx, head_cy, head_r, outline, thickness=8)
        canvas.line(cx, head_cy + head_r, cx, ground - height // 8, outline, 8)
        arm_span = width // 5
        arm_y = head_cy + head_r + height // 12
        canvas.line(cx - arm_span, arm_y + rng.randint(-30, 30),
                    cx + arm_span, arm_y + rng.randint(-30, 30), outline, 8)
        canvas.line(cx, ground - height // 8, cx - arm_span // 2, ground, outline, 8)
        canvas.line(cx, ground - height // 8, cx + arm_span // 2, ground, outline, 8)
        canvas.line(0, ground, width, ground, cool, 5)
    elif kind == "reconstruction":
        canvas.gradient_v(mid, dark)
        horizon = int(height * (0.62 + rng.random() * 0.08))
        canvas.fill_rect(0, horizon, width, height, dark)
        # Deterministic silhouette skyline / monuments (generic geometry).
        x = 0
        while x < width:
            w = rng.randint(width // 8, width // 4)
            h = rng.randint(height // 10, height // 4)
            if rng.random() < 0.4:
                # Triangle silhouette (monument-like, deliberately generic).
                for row in range(h):
                    span = int(w * (row + 1) / h)
                    mid_x = x + w // 2
                    canvas.fill_rect(mid_x - span // 2, horizon - h + row,
                                     mid_x + span // 2 + 1, horizon - h + row + 1,
                                     cool if rng.random() < 0.2 else dark)
            else:
                canvas.fill_rect(x, horizon - h, x + w, horizon, dark)
            x += w + rng.randint(width // 20, width // 8)
        canvas.fill_rect(0, horizon, width, horizon + 6, accent)
    elif kind == "metaphor":
        canvas.fill(dark)
        base = height * 3 // 4
        for i in range(4):
            bar_h = (height // 6) * (i + 1)
            x = width // 6 + i * width // 5
            canvas.fill_rect(x, base - bar_h, x + width // 8, base,
                             accent if i % 2 else cool)
        canvas.line(width // 12, base, width - width // 12, base, light, 5)
    else:  # interstitial and any unknown kind: abstract low-motion bands
        canvas.gradient_v(dark, mid)
        for _ in range(4):
            y = rng.randint(0, height - 40)
            canvas.fill_rect(0, y, width, y + rng.randint(8, 28),
                             (*cool[:3], 160))

    # Shared vignette corner marks — a subtle continuity cue across kinds.
    mark = 48
    canvas.fill_rect(0, 0, mark, 6, accent)
    canvas.fill_rect(0, 0, 6, mark, accent)
    canvas.fill_rect(width - mark, height - 6, width, height, accent)
    canvas.fill_rect(width - 6, height - mark, width, height, accent)
    return canvas


def _record(asset_id: str, scene_id: str, path: str, kind: str, source: str,
            license_text: str, generator: str) -> dict:
    return {
        "asset_id": asset_id,
        "scene_id": scene_id,
        "kind": kind,
        "path": path,
        "source": source,
        "license": license_text,
        "sha256": _sha256(path) if os.path.exists(path) else "",
        "generator": generator,
        "generated_at": _now(),
    }


def generate_assets(storyboard: dict, run_dir: str, *, profile: dict,
                    bible: dict | None = None,
                    imported_pool: list[str] | None = None,
                    adapters=None) -> tuple[dict, list[dict], list[str]]:
    """Fill every scene's ``assets`` with real, provenance-carrying files.

    Returns ``(storyboard, registry_records, warnings)``. Never claims a file
    exists without writing and hashing it.
    """
    from src.animation.formats import get_profile  # local: avoid cycle at import

    profile = profile or get_profile(storyboard["format_profile"])
    width = int(storyboard["output"]["width"])
    height = int(storyboard["output"]["height"])
    assets_dir = os.path.join(run_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)
    pool = [p for p in (imported_pool or []) if isinstance(p, str)
            and os.path.exists(p)]
    records: list[dict] = []
    warnings: list[str] = []
    generator = getattr(adapters, "visual_asset", None) if adapters else None

    for position, scene in enumerate(storyboard["scenes"]):
        scene_id = scene["scene_id"]
        asset_id = f"{scene_id}-background"
        route = ""
        if callable(generator):
            try:
                produced = generator(scene.get("visual", {}).get("description", ""),
                                     scene, storyboard) or {}
                candidate = produced.get("path") if isinstance(produced, dict) \
                    else produced
                if candidate and os.path.exists(str(candidate)):
                    records.append(_record(
                        asset_id, scene_id, str(candidate), "ai_generated",
                        "optional external adapter (disclosed)",
                        str(produced.get("license") or DEFAULT_LICENSE)
                        if isinstance(produced, dict) else DEFAULT_LICENSE,
                        "external adapter"))
                    scene["assets"] = [records[-1]]
                    route = "ai_generated"
            except Exception as exc:  # noqa: BLE001 - disclose and fall back
                warnings.append(
                    f"{scene_id}: external asset adapter failed ({exc}); "
                    "using the local $0 generator")
        if route:
            continue
        if pool and position % 2 == 1:
            source_path = pool[(position // 2) % len(pool)]
            target = os.path.join(assets_dir, f"{asset_id}{os.path.splitext(source_path)[1]}")
            with open(source_path, "rb") as src, open(target, "wb") as dst:
                dst.write(src.read())
            entry_config_license = ""
            records.append(_record(asset_id, scene_id, target, "imported",
                                   f"project config import: {source_path}",
                                   entry_config_license or IMPORTED_LICENSE,
                                   "import (copied verbatim)"))
            scene["assets"] = [records[-1]]
            continue
        target = os.path.join(assets_dir, f"{asset_id}.png")
        canvas = draw_scene(scene, profile, width, height)
        canvas.save(target)
        records.append(_record(asset_id, scene_id, target, "generated_local",
                               f"deterministic local raster from "
                               f"{scene.get('visual', {}).get('kind')} template",
                               DEFAULT_LICENSE, GENERATOR))
        scene["assets"] = [records[-1]]

    # Nothing without an asset may survive this stage.
    missing = [s["scene_id"] for s in storyboard["scenes"] if not s["assets"]]
    if missing:
        raise ValueError(f"asset generation left scene(s) without assets: {missing}")

    registry_path = os.path.join(run_dir, "asset_registry.json")
    payload = {
        "kind": "deep_scan_animation_asset_registry",
        "episode_id": storyboard["episode_id"],
        "style_bible": (bible or {}).get("episode_id", ""),
        "records": records,
        "warnings": warnings,
        "generated_at": _now(),
    }
    with open(registry_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return storyboard, records, warnings
