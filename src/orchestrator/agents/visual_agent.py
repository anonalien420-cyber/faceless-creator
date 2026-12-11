"""Visual & Animation Agent.

Role: turn each scene into (a) a visual prompt and (b) an actual asset.

Asset resolution order (money-free, and never a fake balance sheet):
1. Imported clip/image lists already in the project config
   (`stock_video_urls` / `stock_image_urls` / `visuals`) — the repo's
   existing stock route. Only entries that exist locally or are http(s)
   URLs count.
2. An AI/stock generator adapter, if one is bound. Nothing paid is
   required: the shipped adapters never include one.
3. The repo's own animated gradient fallback (what `src/video.py` already
   renders when no stock is available). This is a REAL asset, and it is
   reported as `generated_gradient` so the QC agent can require the
   disclosure line.

The agent reports exactly which scenes have imported footage and which fall
back, so nothing is ever described as "sourced footage" when it is not.
"""

from __future__ import annotations

import os

from src.orchestrator.agents.base import Agent
from src.orchestrator.agents.creative_director_agent import SHOTS

URL_PREFIXES = ("http://", "https://")


def _usable_visual(entry: str) -> bool:
    if not entry or not isinstance(entry, str):
        return False
    return entry.startswith(URL_PREFIXES) or os.path.exists(entry)


def build_prompt(scene: dict, plan: dict) -> str:
    """A deterministic, disclosure-safe visual prompt for one scene."""
    subject = plan.get("keywords") or ["archive"]
    style = {
        "establishing": "wide establishing shot, muted archival palette",
        "archive_detail": "macro detail of the physical record, soft side light",
        "map_or_diagram": "clean cartographic overlay, slow parallax",
        "interstitial": "abstract transitional texture, low motion",
        "evidence_card": "typographic evidence card on textured background",
        "closing": "slow pull-back, dawn light, unresolved horizon",
    }.get(plan.get("shot", ""), "cinematic documentary framing")
    return (f"{scene.get('title', 'scene')}: {', '.join(subject)} — {style}; "
            "vertical 9:16 safe areas, no text burned in, no logos")


class VisualAgent(Agent):
    name = "visual_agent"
    role = "Visual & Animation Agent"
    stages = ("visuals",)

    def run_visuals(self, task, context):
        scenes = task["payload"].get("scenes") or []
        creative = task["payload"].get("creative") or {}
        if not scenes:
            return self.failure(task, "no_scenes", "visuals need scenes")
        plans = {p["scene"]: p for p in creative.get("scene_plans") or []}
        config = (context.get("config") or {})
        candidates = ((config.get("visuals") or [])
                      + (config.get("stock_video_urls") or [])
                      + (config.get("stock_image_urls") or []))
        imported = [v for v in candidates if _usable_visual(v)]
        generator = getattr(self.adapters, "visual_asset", None)
        assets, warnings, synthetic = [], [], 0
        pool_index = 0
        for scene in scenes:
            index = scene.get("index", len(assets) + 1)
            plan = plans.get(index) or {"shot": SHOTS[index % len(SHOTS)],
                                        "keywords": [], "synthetic": False}
            prompt = build_prompt(scene, plan)
            asset = {"scene": index, "prompt": prompt, "kind": "",
                     "path": None, "source": ""}
            if plan.get("synthetic") and generator is not None:
                try:
                    produced = generator(prompt, scene, context) or {}
                except Exception as exc:  # noqa: BLE001 - degrade, disclose
                    warnings.append(f"scene {index}: generator failed ({exc}); "
                                    "using the gradient fallback")
                    produced = {}
                path = produced.get("path") if isinstance(produced, dict) else produced
                if path and os.path.exists(str(path)):
                    asset.update({"kind": "ai_generated", "path": str(path),
                                  "source": "ai generator (disclosed)"})
                    synthetic += 1
            if not asset["path"] and imported:
                asset.update({"kind": "imported", "path": imported[pool_index %
                                                                  len(imported)],
                              "source": "imported stock (project config)"})
                pool_index += 1
            if not asset["path"]:
                asset.update({"kind": "generated_gradient", "path": None,
                              "source": "built-in animated gradient fallback"})
            assets.append(asset)
        kinds = {a["kind"] for a in assets}
        disclosure_required = bool(creative.get("disclosure_required")
                                   or synthetic
                                   or "generated_gradient" in kinds
                                   or "ai_generated" in kinds)
        # The disclosure text must describe what was ACTUALLY used. AI
        # reconstructions and the motion-graphics fallback are different
        # claims, and neither may be described as archive footage.
        if synthetic or "ai_generated" in kinds:
            disclosure_text = (
                "Visuals include AI-generated imagery and reconstructions, not "
                "photographs, and are labelled as such where shown.")
        elif disclosure_required:
            disclosure_text = (
                "Visuals include motion graphics and stock footage; no footage "
                "of the events themselves is shown.")
        else:
            disclosure_text = ""
        outputs = {"visuals": {
            "assets": assets,
            "disclosure_required": disclosure_required,
            "disclosure_text": disclosure_text,
            "synthetic_count": synthetic,
            "imported_count": sum(1 for a in assets if a["kind"] == "imported"),
            "fallback_count": sum(1 for a in assets
                                  if a["kind"] == "generated_gradient"),
        }}
        summary = (f"{len(assets)} visual asset(s): "
                   f"{outputs['visuals']['imported_count']} imported, "
                   f"{synthetic} AI-generated, "
                   f"{outputs['visuals']['fallback_count']} gradient fallback"
                   + ("; disclosure required" if disclosure_required else ""))
        return self.result(task, summary=summary, outputs=outputs,
                           warnings=warnings, next_stage="narration")
