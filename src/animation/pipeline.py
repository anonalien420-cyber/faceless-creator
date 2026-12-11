"""The Animation Pipeline: stages, TaskStore tasks, rework, human review.

Runs the Issue #22 workflow on top of the existing orchestrator plumbing,
without touching the core stage graph:

    storyboard -> style_bible -> animation_assets -> animation_render -> visual_qa
                                                                        |
                                     pass -> human review queue -> publish plan
                                     fail -> NEW rework task (dependency edge),
                                             accepted outputs untouched

Every stage task carries the ten contract fields plus ``depends_on`` and is
recorded in the project's own ``TaskStore`` — the same file the documentary
workflow writes, so the dashboard, availability and dependency views see
animation work alongside everything else. Tasks are addressed to the existing
``visual_agent`` (Video Production department): no new agent is registered.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from src.animation import assets as assets_mod
from src.animation import captions as captions_mod
from src.animation import qa as qa_mod
from src.animation.capabilities import capability_report
from src.animation.continuity import build_style_bible, load_style_bible, save_style_bible
from src.animation.formats import PROFILE_IDS, get_profile
from src.animation.render import finalize, probe, render_cut
from src.animation.schemas import validate_storyboard
from src.animation.storyboard import build_storyboard, scene_manifest
from src.orchestrator.contracts import (
    PRIORITIES,
    TASK_STATUSES,
    new_id,
    utc_now,
)
from src.orchestrator.tasks import TaskStore

#: Animation stage ids. Deliberately NOT added to contracts.STAGES — the core
#: documentary graph stays exactly as PR #21 defines it (tested).
ANIMATION_STAGES: tuple[str, ...] = (
    "storyboard",
    "style_bible",
    "animation_assets",
    "animation_render",
    "visual_qa",
)
STAGE_LABELS = {
    "storyboard": "Scene breakdown / storyboard",
    "style_bible": "Visual style bible",
    "animation_assets": "Animation asset generation",
    "animation_render": "Animation render",
    "visual_qa": "Visual & audio QA",
}
AGENT = "visual_agent"          # existing Video Production agent
SENDER = "master_orchestrator"
QA_SENDER = "animation_qa"
MUSIC_BED = os.path.join("assets", "music", "deep-scan-bed.ogg")


def make_animation_task(stage: str, project_id: str, *, instructions: str,
                        expected_output: str, depends_on: list[str] | None = None,
                        sender: str = SENDER, agent: str = AGENT,
                        priority: str = "normal", payload: dict | None = None,
                        status: str = "assigned") -> dict:
    """A TaskStore task mirroring ``contracts.make_task``'s ten fields.

    Same contract shape, validated against ``ANIMATION_STAGES`` instead of
    the documentary stage tuple (which must stay untouched).
    """
    if stage not in ANIMATION_STAGES:
        raise ValueError(
            f"unknown animation stage {stage!r}; expected one of "
            f"{ANIMATION_STAGES}")
    if priority not in PRIORITIES:
        raise ValueError(f"priority {priority!r} not in {PRIORITIES}")
    if status not in TASK_STATUSES:
        raise ValueError(f"task status {status!r} not in {TASK_STATUSES}")
    return {
        "id": new_id("anim"),
        "kind": "task",
        "stage": stage,
        "sender": sender,
        "agent": agent,
        "recipient": agent,
        "project_id": project_id,
        "instructions": str(instructions),
        "required_input": sorted(payload or {}),
        "expected_output": str(expected_output),
        "priority": priority,
        "status": status,
        "result": None,
        "depends_on": list(depends_on or []),
        "attempt": 1,
        "created_at": utc_now(),
        "payload": dict(payload or {}),
    }


def _write_json(path: str, payload) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp, path)
    return path


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _sha256(path: str) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


class AnimationInputError(RuntimeError):
    """The project has no approved script/evidence to animate."""


class AnimationPipeline:
    """Drives one project's animation run end to end (offline by default)."""

    def __init__(self, project, *, format_profile: str = "documentary_animation",
                 output_format: str = "", adapters=None, root: str = ""):
        if format_profile not in PROFILE_IDS:
            raise ValueError(
                f"unknown format profile {format_profile!r}; available: "
                f"{', '.join(PROFILE_IDS)}")
        self.project = project
        self.profile_id = format_profile
        self.adapters = adapters
        self.root = root or os.path.dirname(project.dir) or "."
        context = project.context()
        config = context.get("config") or project.state.get("config") or {}
        self.output_format = (output_format or config.get("sim_format")
                              or "short")
        self.config = config
        self.profile = get_profile(format_profile)

    # ------------------------------------------------------------- store
    def store(self) -> TaskStore:
        """Fresh store handle (same re-read pattern as the orchestrator)."""
        return TaskStore(self.project.dir)

    @property
    def animation_dir(self) -> str:
        return os.path.join(self.project.dir, "animation")

    def _new_run_dir(self) -> str:
        os.makedirs(self.animation_dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        index = 1
        while os.path.exists(os.path.join(self.animation_dir,
                                          f"run-{stamp}-{index:02d}")):
            index += 1
        path = os.path.join(self.animation_dir, f"run-{stamp}-{index:02d}")
        os.makedirs(path)
        return path

    def accepted(self) -> dict | None:
        return _read_json(os.path.join(self.animation_dir, "accepted.json"))

    # ----------------------------------------------------------- inputs
    def _require_approved_inputs(self) -> dict:
        """Consume only approved script/evidence — refuse otherwise."""
        context = self.project.context()
        script = context.get("script") or {}
        script_text = (script.get("text") or script.get("long_text") or "").strip()
        if not script_text:
            raise AnimationInputError(
                "no script in the project context — run the documentary "
                "pipeline through the script stage first (the animation "
                "workflow consumes approved artifacts, it does not write them)")
        ledger = self.project.ledger()
        open_gates = ledger.open_gates()
        if open_gates:
            raise AnimationInputError(
                f"{len(open_gates)} evidence claim(s) still await a human "
                "decision — approve/reject them before animating")
        claims = list(context.get("claims") or [])
        if not claims:
            claims = [{"id": c["id"], "text": c["text"], "tier": c["tier"]}
                      for c in ledger.claims]
        return {
            "script": script,
            "script_text": script_text,
            "scenes": list(context.get("scenes") or []),
            "claims": claims,
            "creative": context.get("creative") or {},
        }

    # ------------------------------------------------------- task runner
    def _run_step(self, stage: str, run_dir: str, fn, *,
                  depends_on: list[str], instructions: str,
                  expected_output: str, priority: str = "normal") -> dict:
        store = self.store()
        task = make_animation_task(
            stage, self.project.id, instructions=instructions,
            expected_output=expected_output, depends_on=depends_on,
            priority=priority,
            payload={"run_dir": run_dir, "profile": self.profile_id})
        store.record(task)
        store.start(task["id"])
        self.project.bus.task(agent="orchestrator", stage=stage,
                              payload={"task": task})
        try:
            outputs = fn()
        except Exception as exc:  # noqa: BLE001 - recorded, then re-raised
            failure = {"status": "failed", "stage": stage,
                       "summary": f"{STAGE_LABELS[stage]} failed: {exc}"}
            store.fail(task["id"], failure)
            self.project.bus.error(agent=AGENT, stage=stage,
                                   payload={"failed": True, "summary": str(exc)})
            raise
        valid = bool(outputs.pop("output_valid", True))
        summary = str(outputs.get("summary") or STAGE_LABELS[stage])
        result = {"status": "success" if valid else "failed",
                  "stage": stage, "agent": AGENT, "task_id": task["id"],
                  "outputs": outputs, "summary": summary}
        store.complete(task["id"], result, output_valid=valid)
        self.project.bus.result(agent=AGENT, stage=stage,
                                payload={"status": result["status"],
                                         "summary": summary})
        return {"task": task, "outputs": outputs, "valid": valid}

    # ------------------------------------------------------------- steps
    def step_storyboard(self, run_dir: str, inputs: dict) -> dict:
        storyboard = build_storyboard(
            episode_id=self.project.id, topic=self.project.topic,
            script_text=inputs["script_text"], scenes=inputs["scenes"],
            claims=inputs["claims"], creative=inputs["creative"],
            profile_id=self.profile_id, output_format=self.output_format,
            narration_mode="tts_unavailable",
            style_bible_path=os.path.join(run_dir, "style_bible.json"))
        path = _write_json(os.path.join(run_dir, "storyboard.json"), storyboard)
        manifest_path = _write_json(os.path.join(run_dir, "scene_manifest.json"),
                                    scene_manifest(storyboard))
        return {"summary": f"{len(storyboard['scenes'])} scene(s), "
                           f"{storyboard['target_duration_seconds']}s, "
                           f"profile {self.profile_id}",
                "storyboard": path, "scene_manifest": manifest_path,
                "storyboard_doc": storyboard}

    def step_style_bible(self, run_dir: str, storyboard: dict) -> dict:
        bible = build_style_bible(self.project.id, self.profile_id,
                                  brand=str(self.config.get("brand_name") or ""))
        path = save_style_bible(os.path.join(run_dir, "style_bible.json"), bible)
        storyboard["style_bible"] = {"path": path,
                                     "version": bible["bible_version"]}
        _write_json(os.path.join(run_dir, "storyboard.json"), storyboard)
        return {"summary": f"style bible v{bible['bible_version']} with "
                           f"{len(bible['characters'])} character(s)",
                "style_bible": path}

    def step_assets(self, run_dir: str, storyboard: dict) -> dict:
        imported_pool = [p for p in (self.config.get("visuals") or [])
                         if isinstance(p, str)]
        storyboard, records, warnings = assets_mod.generate_assets(
            storyboard, run_dir, profile=self.profile,
            imported_pool=imported_pool, adapters=self.adapters)
        _write_json(os.path.join(run_dir, "storyboard.json"), storyboard)
        kinds: dict[str, int] = {}
        for record in records:
            kinds[record["kind"]] = kinds.get(record["kind"], 0) + 1
        return {"summary": f"{len(records)} asset(s): "
                           + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items()))
                           + (f"; {len(warnings)} warning(s)" if warnings else ""),
                "assets": len(records), "warnings": warnings}

    def step_render(self, run_dir: str, storyboard: dict,
                    narration_audio: str | None = None,
                    music_path: str | None = None) -> dict:
        cut = render_cut(storyboard, run_dir)

        # Narration integration: real track when one is provided; otherwise
        # record the EXACT unavailability reason — never a fake voice.
        if narration_audio:
            captions_mod.integrate_narration(storyboard, narration_audio)
        else:
            tts_state = capability_report(self.adapters)["kokoro_narrator"]
            captions_mod.declare_no_narration(
                storyboard, tts_state["reason"] or
                "no narration synthesiser is reachable in this environment")

        bed = music_path
        if bed is None:
            # Prefer the repo-shipped bed: resolve it from this file so a
            # project root of data/orchestrator or episodes/ still finds it.
            repo_root = os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))))
            for candidate in (os.path.join(self.root, MUSIC_BED),
                              os.path.join(repo_root, MUSIC_BED)):
                if os.path.exists(candidate):
                    bed = candidate
                    break
        if bed:
            captions_mod.integrate_music(storyboard, bed)

        captions_mod.build_captions(storyboard, run_dir)
        video = finalize(storyboard, cut["concat"],
                         os.path.join(run_dir, "animation.mp4"),
                         workdir=run_dir,
                         narration_audio=(storyboard["narration"].get("audio")
                                          if storyboard["narration"].get("mode") == "tts"
                                          else None),
                         music_path=(storyboard.get("music") or {}).get("path"))
        info = probe(video)
        _write_json(os.path.join(run_dir, "storyboard.json"), storyboard)
        return {"summary": f"rendered {os.path.basename(video)} "
                           f"({info['duration']:.1f}s, "
                           f"{info['width']}x{info['height']}), "
                           f"narration mode "
                           f"{storyboard['narration']['mode']}",
                "video": video, "duration": info["duration"],
                "narration_mode": storyboard["narration"]["mode"]}

    def step_qa(self, run_dir: str, storyboard: dict, inputs: dict,
                bible_path: str) -> dict:
        bible = load_style_bible(bible_path)
        report = qa_mod.run_visual_qa(
            storyboard, run_dir=run_dir,
            script_text=inputs["script_text"], claims=inputs["claims"],
            bible=bible, require_video=True)
        report_path = qa_mod.write_qa_report(
            report, os.path.join(run_dir, "animation_qa.json"))
        _write_json(os.path.join(run_dir, "storyboard.json"), storyboard)
        return {"summary": f"QA {report['overall'].upper()} — "
                           f"{len(report['checks']) - len(report['failed'])}"
                           f"/{len(report['checks'])} checks"
                           + (f", {len(report['warnings'])} warning(s)"
                              if report["warnings"] else ""),
                "report": report_path, "overall": report["overall"],
                "qa_report": report,
                "output_valid": report["overall"] == "pass"}

    # ------------------------------------------------------------- run
    def run(self, *, steps: tuple[str, ...] = ANIMATION_STAGES,
            narration_audio: str | None = None,
            music_path: str | None = None) -> dict:
        unknown = [s for s in steps if s not in ANIMATION_STAGES]
        if unknown:
            raise ValueError(f"unknown step(s): {unknown}")
        inputs = self._require_approved_inputs()
        accepted = self.accepted()
        if "storyboard" in steps:
            # Every full run gets a fresh, versioned run directory: rework
            # can never overwrite an earlier (accepted or failed) cut.
            run_dir = self._new_run_dir()
        else:
            run_dir = self._latest_run()
            if run_dir is None:
                raise AnimationInputError(
                    "no previous animation run to resume; include the "
                    "storyboard step")
            if accepted and os.path.abspath(accepted.get("run_dir", "")) == \
                    os.path.abspath(run_dir):
                raise AnimationInputError(
                    "refusing to modify an accepted run; start a new run by "
                    "including the storyboard step")
        self.project.bus.note(agent=AGENT, payload={
            "event": "animation_run_started", "run_dir": run_dir,
            "profile": self.profile_id})
        report: dict = {"run_dir": run_dir, "profile": self.profile_id,
                        "steps": {}, "tasks": []}
        storyboard: dict | None = None
        previous: list[str] = []

        def do(stage: str, fn, *, instructions: str, expected_output: str,
               priority: str = "normal") -> dict:
            outcome = self._run_step(
                stage, run_dir, fn,
                depends_on=[previous[-1]] if previous else [],
                instructions=instructions, expected_output=expected_output,
                priority=priority)
            previous.append(outcome["task"]["id"])
            report["tasks"].append(outcome["task"]["id"])
            report["steps"][stage] = outcome["outputs"]
            return outcome

        if "storyboard" in steps:
            outcome = do("storyboard",
                         lambda: self.step_storyboard(run_dir, inputs),
                         instructions=STAGE_LABELS["storyboard"] + ": "
                                     "split the approved script into scenes with "
                                     "evidence ids and narration alignment",
                         expected_output="storyboard.json + scene_manifest.json")
            storyboard = outcome["outputs"]["storyboard_doc"]
        if storyboard is None:
            # Partial runs (e.g. only QA) resume from the persisted storyboard.
            storyboard = _read_json(os.path.join(run_dir, "storyboard.json"))
            if storyboard is None:
                raise AnimationInputError(
                    "no storyboard for this run; run the storyboard step first")
            validate_storyboard(storyboard)

        if "style_bible" in steps:
            do("style_bible",
               lambda: self.step_style_bible(run_dir, storyboard),
               instructions=STAGE_LABELS["style_bible"] + ": write the "
                           "reusable style/character manifest",
               expected_output="style_bible.json")
        bible_path = storyboard.get("style_bible", {}).get("path") or \
            os.path.join(run_dir, "style_bible.json")

        if "animation_assets" in steps:
            do("animation_assets",
               lambda: self.step_assets(run_dir, storyboard),
               instructions=STAGE_LABELS["animation_assets"] + ": generate "
                           "provenance-tracked scene assets",
               expected_output="assets/*.png + asset_registry.json")
        if "animation_render" in steps:
            do("animation_render",
               lambda: self.step_render(run_dir, storyboard,
                                        narration_audio=narration_audio,
                                        music_path=music_path),
               instructions=STAGE_LABELS["animation_render"] + ": render the "
                           "cut, integrate narration/music/captions",
               expected_output="animation.mp4 + captions.ass/.srt",
               priority="high")
        if "visual_qa" in steps:
            outcome = do(
                "visual_qa",
                lambda: self.step_qa(run_dir, storyboard, inputs, bible_path),
                instructions=STAGE_LABELS["visual_qa"] + ": run every visual "
                            "QA check; failure queues rework",
                expected_output="animation_qa.json",
                priority="high")
            self._settle_qa(run_dir, storyboard, outcome, inputs)
            report["qa"] = outcome["outputs"].get("qa_report")

        report["accepted"] = accepted or None
        report["capability_report"] = capability_report(self.adapters)
        _write_json(os.path.join(run_dir, "run_report.json"), report)
        return report

    def _settle_qa(self, run_dir: str, storyboard: dict, outcome: dict,
                   inputs: dict) -> None:
        """QA pass -> human review queue. QA fail -> rework task, no overwrite."""
        qa_report = outcome["outputs"].get("qa_report") or {}
        if qa_report.get("overall") == "pass":
            reason = ("animation cut passed visual QA and awaits human review: "
                      f"{run_dir}")
            self.project.add_blocker("visual_qa", reason)
            self.project.add_approval({
                "kind": "animation_review", "stage": "visual_qa",
                "by": "animation_qa", "run_dir": run_dir,
                "warnings": qa_report.get("warnings") or [],
                "at": utc_now()})
            self.project.bus.approval(agent=QA_SENDER, stage="visual_qa",
                                      payload={"run_dir": run_dir})
            self.project.save()
            return

        failed = qa_report.get("failed") or ["visual_qa"]
        findings = "; ".join(failed)
        store = self.store()
        qa_tasks = [t for t in store.all() if t.get("stage") == "visual_qa"
                    and t.get("status") == "completed"]
        previous_id = qa_tasks[-1]["id"] if qa_tasks else None
        rework = make_animation_task(
            "visual_qa", self.project.id,
            instructions=(f"Rework required by animation QA: {findings}. "
                          f"Findings: {json.dumps(qa_report.get('failed'))}"),
            expected_output="a new run directory with a passing QA report; "
                            "the failed run is preserved untouched",
            depends_on=[previous_id] if previous_id else [],
            sender=QA_SENDER, priority="urgent", status="queued",
            payload={"run_dir": run_dir, "findings": failed})
        store.record(rework)
        store.queue(rework["id"], "awaiting rework after failed visual QA")
        self.project.add_blocker(
            "visual_qa", f"animation QA failed ({findings}); rework task "
                         f"{rework['id']} queued — the failed run at "
                         f"{run_dir} is preserved")
        self.project.add_approval({
            "kind": "animation_rework", "stage": "visual_qa",
            "by": QA_SENDER, "run_dir": run_dir, "findings": failed,
            "task_id": rework["id"], "at": utc_now()})
        self.project.bus.status(agent=QA_SENDER, stage="visual_qa",
                                payload={"rework_task": rework["id"],
                                         "findings": failed})
        self.project.save()

    # ------------------------------------------------------- human gate
    def approve(self, *, by: str = "human", note: str = "") -> dict:
        """Record the mandatory human approval for the latest QA-passed run.

        Refuses unless the run actually passed QA. Writes ``accepted.json``
        with content hashes so accepted artifacts are provably immutable.
        """
        latest = self._latest_run()
        if latest is None:
            raise AnimationInputError("no animation run to approve")
        qa_report = _read_json(os.path.join(latest, "animation_qa.json")) or {}
        if qa_report.get("overall") != "pass":
            raise AnimationInputError(
                f"refusing to approve: QA status is "
                f"{qa_report.get('overall', 'missing')} (only a passing run "
                "can be accepted)")
        video = os.path.join(latest, "animation.mp4")
        storyboard_path = os.path.join(latest, "storyboard.json")
        if not os.path.exists(video) or not os.path.exists(storyboard_path):
            raise AnimationInputError("run is missing its cut or storyboard")
        accepted = {
            "kind": "deep_scan_animation_acceptance",
            "run_dir": latest,
            "video_sha256": _sha256(video),
            "storyboard_sha256": _sha256(storyboard_path),
            "qa_sha256": _sha256(os.path.join(latest, "animation_qa.json")),
            "approved_by": by,
            "note": note,
            "approved_at": utc_now(),
        }
        _write_json(os.path.join(self.animation_dir, "accepted.json"), accepted)
        self.project.clear_blockers("visual_qa")
        self.project.add_approval({
            "kind": "animation_accepted", "stage": "visual_qa", "by": by,
            "run_dir": latest, "note": note, "at": utc_now()})
        self.project.save()
        return accepted

    def _latest_run(self) -> str | None:
        if not os.path.isdir(self.animation_dir):
            return None
        runs = sorted(d for d in os.listdir(self.animation_dir)
                      if d.startswith("run-"))
        return os.path.join(self.animation_dir, runs[-1]) if runs else None

    # ------------------------------------------------------ publish prep
    def publish_plan(self) -> dict:
        """Reuse the EXISTING publish-prep contract: dry-run only.

        Proves the upload lock by calling the repository's own
        ``assert_upload_permitted`` — which refuses unless ``UPLOAD_ENABLED``
        is explicitly set AND the exact MP4 is human-approved. Nothing here
        uploads; the plan is data for a human.
        """
        from src import upload

        accepted = self.accepted()
        # The publish plan describes the ACCEPTED cut when one exists; the
        # latest run otherwise (a newer failed/unfinished run must not
        # hijack the plan for an accepted one).
        source_run = (accepted.get("run_dir") if accepted
                      else self._latest_run())
        video = os.path.join(source_run or "", "animation.mp4")
        storyboard = _read_json(
            os.path.join(source_run or "", "storyboard.json")) or {}
        illustrative = [s for s in storyboard.get("scenes") or []
                        if s.get("illustrative")]
        disclosure = ("Visuals include illustrative reconstructions, not "
                      "photographs.") if illustrative else ""
        claims = (self.project.context().get("claims") or [])
        sources = "; ".join(
            str((c.get("source") or {}).get("url") or "")
            for c in claims if isinstance(c, dict)) if claims else ""
        description = self.project.topic
        if disclosure:
            description += f"\n\n{disclosure}"
        if sources:
            description += f"\n\nSources: {sources}"

        plan = upload.plan(video, self.project.topic, description, "private")
        blockers = []
        if not accepted:
            blockers.append("no human acceptance recorded for any animation run")
        if not video or not os.path.exists(video):
            blockers.append("no rendered animation cut on disk")
        try:
            upload.assert_upload_permitted(video_path=video)
        except (Exception, SystemExit) as exc:
            # The lock raises SystemExit by design; capture its refusal text
            # as a blocker instead of letting it terminate the plan.
            blockers.append(str(exc))
        return {
            "mode": "dry_run",
            "public": False,
            "unlisted_default": True,
            "requires_human_approval": not bool(accepted),
            "ready_for_upload": not blockers,
            "plan": plan,
            "approval": {
                "accepted": accepted,
                "blockers": blockers,
                "disclosure": disclosure,
            },
        }


def latest_qa_report(project) -> dict | None:
    """Helper for the CLI: the newest QA report, if any."""
    animation_dir = os.path.join(project.dir, "animation")
    if not os.path.isdir(animation_dir):
        return None
    for run in sorted((d for d in os.listdir(animation_dir)
                       if d.startswith("run-")), reverse=True):
        report = _read_json(os.path.join(animation_dir, run,
                                         "animation_qa.json"))
        if report:
            return report
    return None
