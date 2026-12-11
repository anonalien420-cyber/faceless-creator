"""Creative Director.

Role: the narrative arc, per-scene direction, pacing, and — importantly for
this channel's accuracy policy — the imagery disclosure plan.

Disclosure is a decision that must exist BEFORE visuals are generated:
if any scene will use AI-generated historical imagery (or a stock
reconstruction), the video and description must say so. This agent writes
that plan; the Visual agent must follow it and the QC agent enforces it.
"""

from __future__ import annotations

from src.orchestrator.agents.base import Agent

# Tools that make synthetic imagery possible when present. Their absence is
# not an error — it just means the visuals stage carries no AI imagery, so
# nothing needs disclosing (the plan records that honestly).
SYNTHETIC_ADAPTERS = ("image_gen", "video_gen")

SHOTS = ("establishing", "archive_detail", "map_or_diagram", "interstitial",
         "evidence_card", "closing")


class CreativeDirectorAgent(Agent):
    name = "creative_director_agent"
    role = "Creative Director"
    stages = ("creative",)

    def run_creative(self, task, context):
        script = task["payload"].get("script") or {}
        scenes = task["payload"].get("scenes") or []
        if not scenes:
            return self.failure(task, "no_scenes",
                               "creative direction needs the script's scenes")
        config = context.get("config") or {}
        disclosure_config = config.get("orchestrator") or {}
        synthetic_available = [name for name in SYNTHETIC_ADAPTERS
                               if getattr(self.adapters, name, None) is not None]
        disclosures = []
        scene_plans = []
        for index, scene in enumerate(scenes):
            shot = SHOTS[index % len(SHOTS)]
            keywords = _keywords(scene.get("text", ""), scene.get("title", ""))
            will_synthesize = bool(synthetic_available) and bool(
                disclosure_config.get("ai_imagery", True)) and \
                shot in ("establishing", "archive_detail", "map_or_diagram")
            if will_synthesize:
                disclosures.append({
                    "scene": scene.get("index", index + 1),
                    "kind": "ai_generated_historical_imagery",
                    "disclosure_text": ("Some visuals are AI-generated "
                                        "reconstructions, not photographs."),
                })
            scene_plans.append({
                "scene": scene.get("index", index + 1),
                "title": scene.get("title", ""),
                "tier": scene.get("tier", "KNOWN"),
                "shot": shot,
                "keywords": keywords,
                "synthetic": will_synthesize,
                "duration_hint_seconds": (
                    max(8, min(45, len(scene.get("text", "").split()) // 3))
                    if scene.get("text") else 15),
            })
        fmt = script.get("format", "long")
        pacing = ("cut every 10s, caption-led, no dead air" if fmt == "short"
                  else "cut every 25s, chapter cards, crossfades on beats")
        disclosure_required = bool(disclosures)
        outputs = {
            "creative": {
                "arc": _arc(scene_plans),
                "pacing": pacing,
                "scene_plans": scene_plans,
                "disclosures": disclosures,
                "disclosure_required": disclosure_required,
                "disclosure_text": (disclosures[0]["disclosure_text"]
                                    if disclosures else ""),
                "synthetic_tools_available": synthetic_available,
            }
        }
        summary = (f"{len(scene_plans)} scene plan(s), pacing set, "
                   + ("AI imagery disclosure REQUIRED"
                      if disclosure_required else "no AI imagery planned"))
        return self.result(task, summary=summary, outputs=outputs,
                           next_stage="visuals")

    def review_script(self, script: dict, claims: list[dict]) -> dict:
        """Optional editorial pass: flag scenes with no evidence behind them.

        Returns per-scene flags; it never rewrites narration text (the
        scriptwriter owns the text) and never removes a claim.
        """
        flags = []
        for section in script.get("sections") or []:
            tier = section.get("tier", "KNOWN")
            if tier in ("DEBATED", "UNKNOWN"):
                flags.append({"scene": section.get("title", ""), "tier": tier,
                              "note": "verify the framing does not assert a "
                                      "settled answer"})
        return {"flags": flags, "claims": len(claims)}


def _keywords(text: str, title: str, limit: int = 3) -> list[str]:
    stop = set("""the and for with from into that this were was have has had been
being after before during about which their they there than then when where
what who also only more most less many much very over under between across
through around near both each other some such same first last early late new
old what does did will would could should can into its it's their there's""".split())
    words = []
    for word in (f"{title} {text}").lower().replace("—", " ").split():
        cleaned = "".join(ch for ch in word if ch.isalnum() or ch == "-")
        if len(cleaned) < 4 or cleaned in stop or cleaned.isdigit():
            continue
        if cleaned not in words:
            words.append(cleaned)
        if len(words) >= limit:
            break
    return words or ["history", "archive"]


def _arc(scene_plans: list[dict]) -> str:
    if not scene_plans:
        return ""
    if len(scene_plans) <= 3:
        return "hook -> evidence -> open question"
    return "cold open -> staged evidence -> counterpoint -> payoff -> open question"
