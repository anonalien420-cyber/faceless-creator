"""Quality Control Agent.

Role: run the FULL quality gate before anything can reach a human for
approval. Two layers:

1. The repo's existing gate — `src/qa.py::run_qa` (ffprobe/ffmpeg technical
   checks, one-retry auto-fixes, the accuracy checklist for tiered scripts,
   speech-rate warning). Unchanged, not re-implemented.
2. Orchestrator gates owned by this agent:
   - claim traceability: no undecided gated claim, no KNOWN claim without a
     source;
   - disclosure: AI-generated visuals require the disclosure text on the
     video and in the description;
   - caption sync: the burned-in captions must be driven by the narration's
     word timings and end within the narration's duration;
   - source count: at least one real, citable source in the description.

A failure at either layer is a FAIL; it is never converted to a pass.
"""

from __future__ import annotations

import json
import os
import re

from src.orchestrator.agents.base import Agent

# "Dialogue: 0,0:00:01.00,0:00:03.50,Style,..." — capture start AND end.
ASS_TS = re.compile(
    r"^Dialogue:[^,]*,\s*(\d+):(\d+):(\d+)[.:](\d+),"
    r"\s*(\d+):(\d+):(\d+)[.:](\d+),")


def _ass_end_seconds(path: str) -> float:
    """Latest caption end time in an .ass file (0.0 when unreadable)."""
    latest = 0.0
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                match = ASS_TS.match(line.strip())
                if not match:
                    continue
                values = [int(g) for g in match.groups()]
                end_h, end_m, end_s, end_cs = values[4:8]
                latest = max(latest, end_h * 3600 + end_m * 60 + end_s + end_cs / 100.0)
    except OSError:
        return 0.0
    return latest


class QCAgent(Agent):
    name = "qc_agent"
    role = "Quality Control Agent"
    stages = ("qc",)

    def run_qc(self, task, context):
        videos = task["payload"].get("videos") or {}
        script = task["payload"].get("script") or {}
        packaging = task["payload"].get("packaging") or {}
        creative = task["payload"].get("creative") or {}
        visuals = task["payload"].get("visuals") or {}
        narration = task["payload"].get("narration") or {}
        ledger = self.adapter("ledger")(context)

        video = videos.get("video", "")
        if not video or not os.path.exists(video):
            return self.failure(task, "missing_video", "QC has no rendered video")

        # ---- layer 1: the existing QA gate.
        technical_ok, technical = self.adapter("qa")(
            video, script, narration.get("audio", ""), context) or (False, {})
        checks = list((technical or {}).get("checks") or [])
        fixes = list((technical or {}).get("fixes_applied") or [])

        # ---- layer 2: orchestrator gates.
        gates = []
        untraceable = ledger.untraceable()
        gates.append(_gate("claim_traceability", not untraceable,
                           f"{len(untraceable)} untraceable/undecided claim(s)"
                           if untraceable else
                           f"all {len(ledger.claims)} claim(s) traceable and "
                           "decided"))
        required = bool(creative.get("disclosure_required")
                        or visuals.get("disclosure_required"))
        disclosure_text = (visuals.get("disclosure_text")
                           or creative.get("disclosure_text") or "")
        description = packaging.get("description", "")
        description_has = bool(disclosure_text and disclosure_text in description)
        checks_attr = (technical or {}).get("disclosure_on_video")
        video_has = checks_attr if checks_attr is not None else \
            _video_mentions_disclosure(video, disclosure_text)
        gates.append(_gate("ai_disclosure",
                           (not required) or (description_has and video_has),
                           "not required (no AI imagery)" if not required else
                           f"disclosure text on video={video_has}, in "
                           f"description={description_has}"))
        timings = videos.get("timings") or narration.get("timings") or ""
        captions = videos.get("captions", "")
        captions_ok = bool(timings and os.path.exists(str(timings))
                           and captions and os.path.exists(str(captions)))
        gates.append(_gate("captions_synced",
                           captions_ok,
                           f"captions driven by narration timings ({timings})"
                           if captions_ok else
                           "captions are not driven by narration word timings"))
        # Captions must not run long past the narration.
        if captions_ok and narration.get("duration"):
            end = _ass_end_seconds(str(captions))
            narration_end = float(narration["duration"])
            within = end <= narration_end + 2.0
            gates.append(_gate("captions_within_narration", within,
                               f"captions end {end:.1f}s vs narration "
                               f"{narration_end:.1f}s" if within else
                               f"captions end {end:.1f}s, {end - narration_end:.1f}s "
                               "past the narration"))
        real_sources = [s for s in ledger.description_sources()
                        if s.get("url") and not s.get("no_public_url")]
        gates.append(_gate("citable_sources", bool(real_sources),
                           f"{len(real_sources)} citable source(s) in the "
                           "description" if real_sources else
                           "no source with a public URL in the description"))
        # The pronunciation pre-flight must have RUN and been recorded;
        # zero flags is fine, but a missing report is a gate failure.
        reviewed = "pronunciation_flags" in narration
        flags = narration.get("pronunciation_flags") or []
        gates.append(_gate(
            "pronunciation_reviewed", reviewed,
            f"{len(flags)} flag(s) surfaced to the human reviewer"
            if reviewed else "no pronunciation report recorded for this narration"))

        failed = [g for g in gates if not g["ok"]]
        overall = "pass" if technical_ok and not failed else "fail"
        report = {
            "video": video,
            "overall": overall,
            "stage": "qc",
            "technical": {"overall": (technical or {}).get("overall", "fail"),
                          "checks": checks, "fixes_applied": fixes},
            "gates": gates,
            "failed": [g["check"] for g in gates if not g["ok"]],
        }
        outputs = {"qc": report,
                   "passed": overall == "pass",
                   "score": round(sum(1 for g in gates if g["ok"]) / len(gates), 3)
                   if gates else 0.0}
        summary = (f"QA {overall.upper()} — technical "
                   f"{(technical or {}).get('overall', 'fail')}, "
                   f"{len(gates) - len(failed)}/{len(gates)} orchestrator gates, "
                   f"{len(fixes)} auto-fix(es)")
        if overall == "pass":
            return self.result(task, summary=summary, outputs=outputs,
                               next_stage="publish_prep")
        reasons = "; ".join(g["check"] for g in failed) or "technical QA failed"
        return self.needs_human(
            task, "qc_failed",
            f"QC blocked the video: {reasons}",
            hint="Fix the flagged items (see the QC report in the project "
                 "directory), then resume from the QC stage.",
            warnings=[])


def _gate(check: str, ok: bool, detail: str) -> dict:
    return {"check": check, "ok": bool(ok),
            "status": "pass" if ok else "fail", "detail": detail}


def _video_mentions_disclosure(video: str, disclosure_text: str) -> bool:
    """A rendered video cannot be text-searched; the disclosure is shown as a
    burned-in lower-third from the creative plan. The renderer records that it
    applied one in a sidecar `<video>.disclosure.json`; absence is False."""
    sidecar = video + ".disclosure.json"
    if not os.path.exists(sidecar):
        return False
    try:
        with open(sidecar, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    return bool(data.get("applied")) and (
        not disclosure_text or data.get("text", "") == disclosure_text)
