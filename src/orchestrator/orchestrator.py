"""The Master Orchestrator.

Coordinates the eleven specialized agents through the 13-stage documentary
production, and owns everything that is cross-agent:

- assignment: one task at a time, to the agent that owns the stage;
- structured handoff: a stage receives only what the previous stages
  produced (validated), and its result is validated again on receipt;
- error reporting: every failure lands in the project file, the bus and the
  dashboard; nothing is swallowed;
- retries: ONLY recoverable errors retry, with a bounded attempt count, and
  every retry is recorded (an agent cannot loop forever);
- human gates: disputed/uncertain claims and failed QC stop the run as
  `awaiting_human` with an explicit blocker — never auto-approved;
- pause / resume / cancel: durable, checked between stages and before every
  retry, so a long render can be stopped without corrupting state;
- no fabrication: a stage's success is re-checked (artefacts exist, gated
  claims decided), and the publish step can only ever build a DRY-RUN plan.

The orchestrator is import-safe and side-effect free until `start()`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from src.orchestrator import registry
from src.orchestrator.agents import build_agents
from src.orchestrator.contracts import ContractError, make_task, utc_now, validate_result
from src.orchestrator.project import Project
from src.orchestrator.stages import STAGE_SPECS
from src.orchestrator.tasks import TaskStore

CONTROL_FILE = "control.json"
MAX_ATTEMPTS = 3

# Stages that write narration/render/upload artefacts. A discovery workflow
# that reaches none of them can never mark a documentary "completed".
PRODUCTION_STAGES = ("narration", "edit_sound", "qc", "publish_prep")


class Cancelled(Exception):
    """Raised internally when a human cancels the production."""


class MasterOrchestrator:
    """Durable, resumable coordinator for one documentary production."""

    def __init__(self, project: Project, adapters=None, *, root: str = "",
                 workflow: str = "", agents: dict | None = None):
        self.project = project
        self.adapters = adapters
        self.root = root or os.path.dirname(project.dir) or "."
        self.agents = dict(agents) if agents is not None else build_agents(adapters=adapters)
        self.simulated = bool(getattr(adapters, "name", "") == "simulated")
        # The workflow is a named, ordered subset of registered stages. It is
        # persisted with the project so a resume cannot silently switch paths.
        self.workflow = (workflow or project.state.get("workflow") or "documentary")
        self.stages = registry.workflow(self.workflow).stages
        self._current_stage: str | None = None
        if not project.state.get("workflow"):
            project.state["workflow"] = self.workflow
            project.save()

    # ------------------------------------------------------------- factory
    @classmethod
    def create(cls, topic: str, *, niche: str = "", config: dict | None = None,
               adapters=None, root: str = "", project_id: str = "",
               workflow: str = "documentary",
               selection: dict | None = None) -> MasterOrchestrator:
        project = Project.create(topic, niche=niche, config=config,
                                 root=root or _default_root(),
                                 project_id=project_id, workflow=workflow)
        if selection:
            project.update_context(selection=selection)
        project.bus.note(agent="orchestrator", payload={
            "event": "project_created", "topic": topic, "niche": niche,
            "workflow": workflow,
            "simulated": bool(getattr(adapters, "name", "") == "simulated")})
        return cls(project, adapters=adapters, root=root, workflow=workflow)

    @classmethod
    def load(cls, project_id: str, adapters=None, *, root: str = "") -> MasterOrchestrator:
        project = Project.load(project_id, root=root or _default_root())
        return cls(project, adapters=adapters, root=root)

    # -------------------------------------------------------------- control
    @property
    def control_path(self) -> str:
        return self.project.file(CONTROL_FILE)

    def _control(self) -> dict:
        default = {"command": "run", "reason": "", "updated_at": ""}
        if os.path.exists(self.control_path):
            try:
                with open(self.control_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    return {**default, **data}
            except (OSError, ValueError):
                pass
        return default

    def _set_control(self, command: str, reason: str = "") -> None:
        tmp = self.control_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"command": command, "reason": reason,
                       "updated_at": utc_now()}, fh, indent=2)
        os.replace(tmp, self.control_path)
        self.project.bus.note(agent="orchestrator", payload={
            "control": command, "reason": reason})

    def request_pause(self, reason: str = "") -> None:
        self._set_control("pause", reason)
        self.project.bus.status(agent="orchestrator",
                                payload={"control": "pause", "reason": reason})

    def request_resume(self, reason: str = "") -> None:
        self._set_control("run", reason)
        self.project.bus.status(agent="orchestrator",
                                payload={"control": "resume", "reason": reason})

    def request_cancel(self, reason: str = "") -> None:
        self._set_control("cancel", reason)
        self.project.bus.status(agent="orchestrator",
                                payload={"control": "cancel", "reason": reason})

    def _checkpoint(self) -> None:
        """Honour pause/cancel between stages and retries."""
        command = self._control().get("command", "run")
        if command == "cancel":
            # Durable: the control file stays "cancel" until a human restarts
            # the production, so a later call can never silently continue.
            self.project.set_status("cancelled")
            self.project.event("cancelled", {"stage": self._current_stage})
            self.project.save()
            raise Cancelled(self._control().get("reason", ""))
        if command == "pause":
            self.project.set_status("paused")
            self.project.event("paused", {"stage": self._current_stage})
            self.project.save()
            raise _Paused(self._current_stage or "")

    # ---------------------------------------------------------------- start
    def start(self, *, max_stages: int | None = None,
              stop_after: str | None = None) -> dict:
        """Advance the production as far as possible, then return a snapshot.

        Idempotent and resumable: already-done stages are skipped, so calling
        start() again after a pause/approval continues where it stopped.
        """
        if self.project.status == "cancelled":
            return self.project.snapshot()
        if self._control().get("command") == "cancel":
            # A cancel request is sticky even if the status line was edited.
            self.project.set_status("cancelled")
            self.project.save()
            return self.project.snapshot()
        # A resume after a human topic pick must not be blocked by the stale
        # write of set_status("awaiting_human") from an earlier needs_human.
        self._sync_topic_context()
        if "research" not in self.stages or self._research_ready():
            self._unblock_topic_wait()
        self.project.set_status("running")
        self.project.save()
        executed = 0
        try:
            for stage in self.stages:
                if self.project.stage(stage).get("status") in ("done", "skipped"):
                    continue
                try:
                    self._checkpoint()
                except (Cancelled, _Paused):
                    # A human gate (or a pause/cancel) stops here; start() is
                    # resumable, it must never raise to its caller.
                    return self.project.snapshot()
                if self._gate_blocks(stage):
                    return self.project.snapshot()
                self._current_stage = stage
                outcome = self._run_stage(stage)
                executed += 1
                if outcome in ("paused", "awaiting_human", "failed", "cancelled"):
                    return self.project.snapshot()
                if stage == "trend_scout" and self._topic_needs_approval():
                    # A topic the Hunter PROPOSED is not a chosen one.
                    selection = self.project.state.get("selection") or {}
                    self._await_topic_approval(selection,
                                               selection.get("score", ""),
                                               selection.get("grade", ""))
                    return self.project.snapshot()
                if stop_after and stage == stop_after:
                    return self.project.snapshot()
                if max_stages is not None and executed >= max_stages:
                    return self.project.snapshot()
            # Every stage done.
            self._finish_project()
        finally:
            self._current_stage = None
        return self.project.snapshot()

    def _finish_project(self) -> None:
        if any(self.project.stage(s).get("status") == "failed" for s in self.stages):
            self.project.set_status("failed")
        elif self.project.stage("publish_prep").get("status") == "done":
            # Only the full documentary workflow can reach "completed".
            self.project.set_status("completed")
            self.project.bus.status(agent="orchestrator",
                                    payload={"event": "production_complete"})
        else:
            # A discovery/partial workflow finished cleanly. It says "done",
            # never "completed": no video exists and nothing was approved.
            self.project.set_status("done")
            self.project.bus.status(agent="orchestrator", payload={
                "event": "workflow_complete", "workflow": self.workflow,
                "produces_video": any(s in self.stages for s in PRODUCTION_STAGES)})
        self.project.save()

    # ------------------------------------------------------------- gating
    def _gate_blocks(self, stage: str) -> bool:
        """A stage that needs a human cannot run past an open blocker."""
        if stage == "research" and not self._research_ready():
            self._ask_for_topic()
            return True
        if stage == "research" and self._topic_needs_approval():
            selection = self.project.state.get("selection") or {}
            self._await_topic_approval(selection, selection.get("score", ""),
                                       selection.get("grade", ""))
            return True
        if stage == "research":
            self._unblock_topic_wait()
        blockers = [b for b in self.project.state.get("blockers", [])
                    if b["stage"] == stage]
        if blockers:
            self.project.set_status("awaiting_human")
            self.project.save()
            return True
        if stage in ("script", "script_review", "creative", "visuals",
                     "narration", "edit_sound", "packaging", "qc") \
                and self._ledger_blocks():
            blocker = {
                "stage": stage,
                "reason": "gated evidence claims await a human decision",
                "at": utc_now(),
                "claim_ids": [c["id"] for c in self._open_claims()],
            }
            if not any(b["stage"] == stage for b in self.project.state["blockers"]):
                self.project.add_blocker(stage, blocker["reason"],
                                         claim_ids=blocker["claim_ids"])
            self.project.set_status("awaiting_human")
            self.project.save()
            self.project.bus.approval(agent="orchestrator", stage=stage,
                                      payload=blocker)
            return True
        return False

    def _ledger(self):
        return self.adapters.ledger(self.project.context()) if self.adapters else None

    def _open_claims(self) -> list[dict]:
        ledger = self._ledger()
        return ledger.open_gates() if ledger else []

    def _ledger_blocks(self) -> bool:
        ledger = self._ledger()
        if ledger is None:
            return False
        return bool(ledger.untraceable())

    # ---------------------------------------------------------- run stage
    def _run_stage(self, stage: str) -> str:
        if stage == "intake":
            return self._run_intake()
        if stage == "publish_prep":
            return self._run_publish_prep()
        agent_name = self._agent_name_for(stage)
        agent = self.agents.get(agent_name)
        if agent is None:
            self.project.finish_stage(
                stage, "failed",
                errors=[{"code": "missing_agent",
                         "message": f"no agent bound for {stage}"}])
            self.project.set_status("failed")
            self.project.save()
            return "failed"
        payload = self._payload_for(stage)
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            attempt += 1
            self._checkpoint()
            # A revision/rework task queued by another agent is ADOPTED here
            # instead of creating a duplicate: that is how the Creative
            # Director's notes reach the writer without overwriting anything.
            adopted = self._adopt_queued(stage, attempt)
            if adopted is not None:
                task = adopted
            else:
                task = make_task(
                    stage, agent_name, self.project.id, payload=payload,
                    attempt=attempt,
                    instructions=self._instructions_for(stage),
                    expected_output=self._expected_output_for(stage),
                    priority=self._priority_for(stage),
                    depends_on=self._dependencies_for(stage))
                task = self._track(task)
            self.project.start_stage(stage, agent_name)
            self.project.save()
            self.project.bus.task(agent="orchestrator", stage=stage,
                                  payload={"task": task})
            try:
                result = agent.handle(task, self.project.context())
                validate_result(result)
            except ContractError as exc:
                result = {
                    "status": "failed", "stage": stage, "agent": agent_name,
                    "task_id": task["id"], "attempt": attempt,
                    "outputs": {}, "warnings": [], "artifacts": [],
                    "errors": [{"code": "contract", "message": str(exc),
                                "recoverable": False}],
                    "summary": f"contract violation: {exc}",
                }
            self.project.bus.result(agent=agent_name, stage=stage,
                                    payload={"status": result["status"],
                                             "summary": result.get("summary", ""),
                                             "outputs": _summarize(result.get("outputs") or {}),
                                             "errors": result.get("errors", [])})
            if result["status"] == "success":
                self._settle(task, result, valid=True)
                self._absorb(stage, result)
                self.project.finish_stage(stage, "done",
                                          summary=result.get("summary", ""))
                self.project.clear_blockers(stage)
                self.project.save()
                return "done"
            if result["status"] == "skipped":
                self._settle(task, result, valid=True)
                self.project.finish_stage(stage, "skipped",
                                          summary=result.get("summary", ""))
                self.project.save()
                return "skipped"
            if result["status"] == "needs_human":
                # The output was produced but is NOT valid until a human says
                # so; the task is recorded as blocked, never as completed.
                self._settle(task, result, valid=False, blocked=True)
                self._absorb_errors(stage, result)
                self.project.finish_stage(stage, "needs_human",
                                          summary=result.get("summary", ""),
                                          errors=result.get("errors", []))
                for error in result.get("errors", []):
                    self.project.add_blocker(stage, error.get("message", ""))
                self.project.set_status("awaiting_human")
                self.project.bus.approval(agent=agent_name, stage=stage,
                                          payload={"errors": result.get("errors", [])})
                self.project.save()
                return "awaiting_human"
            # failed: retry only recoverable errors.
            recoverable = any(e.get("recoverable") for e in result.get("errors", []))
            if recoverable and attempt < MAX_ATTEMPTS:
                self._settle(task, result, valid=False, retrying=True)
                self.project.state["retries"] = int(self.project.state.get("retries", 0)) + 1
                self.project.bus.error(agent=agent_name, stage=stage, payload={
                    "retrying": True, "attempt": attempt,
                    "errors": result.get("errors", [])})
                self.project.save()
                continue
            self._settle(task, result, valid=False, failed=True)
            self._absorb_errors(stage, result)
            self.project.finish_stage(stage, "failed",
                                      summary=result.get("summary", ""),
                                      errors=result.get("errors", []))
            self.project.set_status("failed")
            self.project.bus.error(agent=agent_name, stage=stage, payload={
                "failed": True, "errors": result.get("errors", [])})
            self.project.save()
            return "failed"
        return "failed"

    # ---------------------------------------------------- task collaboration
    def tasks(self) -> TaskStore:
        """The durable task store for this project (re-read on each access)."""
        store = TaskStore(self.project.dir)
        self._task_store = store
        return store

    def _adopt_queued(self, stage: str, attempt: int) -> dict | None:
        """Take over a queued collaboration task for `stage`, if one is ready."""
        store = self.tasks()
        for task in store.all():
            if (task.get("stage") == stage and task.get("status") in
                    ("queued", "blocked", "assigned")
                    and task.get("sender") != "master_orchestrator"
                    and store.ready(task)):
                store.start(task["id"])
                task = dict(task, attempt=int(attempt), status="in_progress")
                self.project.bus.status(
                    agent="orchestrator", stage=stage,
                    payload={"task_id": task["id"], "adopted": True,
                             "from": task.get("sender", "")})
                return task
        return None

    def _track(self, task: dict) -> dict:
        """Record an assignment before the agent sees it (history + routing)."""
        self.tasks().record(task)
        self.project.bus.status(agent="orchestrator", stage=task["stage"],
                                payload={"task_id": task["id"],
                                         "to": task["agent"],
                                         "status": "assigned",
                                         "priority": task["priority"]})
        return task

    def _settle(self, task: dict, result: dict, *, valid: bool,
                blocked: bool = False, retrying: bool = False,
                failed: bool = False) -> None:
        """Close (or hold) a tracked task with the agent's structured result."""
        store = self.tasks()
        try:
            if failed:
                store.fail(task["id"], result)
            elif blocked:
                if retrying:
                    store.start(task["id"])
                else:
                    store.block(task["id"], result.get("summary", "")
                                or "awaiting a human decision")
            elif retrying:
                store.start(task["id"])
            else:
                store.complete(task["id"], result, output_valid=valid)
        except (KeyError, PermissionError, ValueError):
            # Tracking must never take down a production; the bus already has
            # the task/result pair, which is the authoritative message log.
            pass

    def _dependencies_for(self, stage: str) -> list[str]:
        """Which earlier tasks this stage must wait for.

        The stage order is the dependency chain, so every stage depends on the
        last task of the stage before it. That is what makes "evidence approval
        precedes script production" structural. Two edges are explicit:
        `script_review` waits on the script, and `creative` waits on BOTH the
        script and its evidence review.
        """
        store = self.tasks()
        order = list(self.stages)
        if stage not in order:
            return []
        position = order.index(stage)
        earlier = order[:position]
        if stage == "creative" and "script_review" in earlier:
            earlier = ["script", "script_review"]
        elif earlier:
            earlier = [earlier[-1]]
        else:
            return []
        deps = []
        for name in earlier:
            rows = [t for t in store.all()
                    if t.get("stage") == name and t.get("status") == "completed"]
            if rows:
                deps.append(rows[-1]["id"])
        return deps

    def _instructions_for(self, stage: str) -> str:
        spec = STAGE_SPECS[stage]
        return f"{spec.label}: {spec.description}"

    def _expected_output_for(self, stage: str) -> str:
        spec = STAGE_SPECS[stage]
        produced = ", ".join(spec.produces) or "structured result"
        return f"{produced} (a validated result dict; handoff to " \
               f"{spec.hand_to or 'the human approval gate'})"

    def _priority_for(self, stage: str) -> str:
        """Human gates and the final QC are urgent; production work is normal."""
        return "high" if stage in ("evidence", "script_review", "qc",
                                   "publish_prep") else "normal"

    def _agent_name_for(self, stage: str) -> str:
        """Registry first (supports runtime-registered agents), spec second."""
        registered = registry.agent_for(stage)
        if registered is not None and registered.name in self.agents:
            return registered.name
        return STAGE_SPECS[stage].agent

    @staticmethod
    def _topic_offer(outputs: dict, selection: dict) -> dict:
        """When no topic is chosen, record what the human can pick from."""
        if selection.get("topic"):
            return {}
        shortlist = outputs.get("shortlist") or []
        if shortlist:
            top = shortlist[0]
            return {"mode": selection.get("mode") or "awaiting_pick",
                    "offer": top.get("topic_name") or top.get("topic", ""),
                    "offer_kind": "ranked",
                    "reason": "a human must pick a topic from the ranked shortlist "
                              "(the Topic Hunter never approves one)"}
        return {"mode": "awaiting_pick",
                "reason": "the Topic Hunter returned no candidates"}

    def _sync_topic_context(self) -> None:
        """Keep context.topic in step with the state topic (single truth)."""
        topic = self.project.state.get("topic") or ""
        if topic and not self.project.context().get("topic"):
            self.project.update_context(topic=topic)

    def _research_ready(self) -> bool:
        return bool(self.project.state.get("topic")
                    or self.project.context().get("topic"))

    def _unblock_topic_wait(self) -> None:
        """Drop the "no topic chosen" blocker once a topic exists."""
        waiters = [b for b in self.project.state.get("blockers") or []
                   if b.get("stage") == "research"
                   and "No topic has been chosen" in str(b.get("reason", ""))]
        if not waiters:
            return
        self.project.clear_blockers(stage="research")
        research = self.project.stage("research")
        if research.get("status") == "needs_human" and not research.get("errors"):
            research.update({"status": "pending", "summary": ""})
        elif research.get("status") == "needs_human":
            research.update({"status": "pending", "errors": [], "summary": ""})

    def _ask_for_topic(self) -> None:
        """One durable, deduplicated blocker asking a human to pick a topic."""
        shortlist = self.project.context().get("shortlist") or []
        seeds = self.project.context().get("seeds") or []
        selection = self.project.state.get("selection") or {}
        options = [f"{c.get('topic_name') or c.get('topic')} (rank {i + 1})"
                   for i, c in enumerate(shortlist)]
        options += [f"[seed direction] {s.get('topic')}" for s in seeds]
        if not options and selection.get("offer"):
            options = [f"[{selection.get('offer_kind', 'seed')}] "
                       f"{selection['offer']}"]
        message = ("No topic has been chosen. Pick one: "
                   + ("; ".join(options) if options else "no candidates found") +
                   f". Then: faceless deepscan discover --project {self.project.id} "
                   "--topic \"<text>\"  (or pass --topic / --pick on a new run).")
        if any(b.get("stage") == "research" and b.get("reason") == message
               for b in self.project.state.get("blockers") or []):
            self.project.set_status("awaiting_human")
            self.project.save()
            return
        self.project.add_blocker("research", message)
        state = dict(selection) if selection else {}
        state.update({"topic": "", "mode": "awaiting_pick",
                      "reason": "a human must choose a topic from the offer"})
        if shortlist:
            state["candidates"] = [
                {"rank": i + 1,
                 "topic": c.get("topic_name") or c.get("topic"),
                 "score": c.get("overall_score", c.get("score"))}
                for i, c in enumerate(shortlist)]
        self.project.state["selection"] = state
        self.project.update_context(selection=state)
        self.project.set_status("awaiting_human")
        self.project.save()

    def _topic_needs_approval(self) -> bool:
        """True only for a topic the Topic Hunter PROPOSED (never a direct one).

        Workflows without a Topic Hunter, and topics a human supplied, are not
        re-gated: there is nobody to ask.
        """
        selection = self.project.state.get("selection") or {}
        if selection.get("mode") != "auto" or not selection.get("topic"):
            return False
        if selection.get("confirmed"):
            return False
        return "trend_scout" in tuple(self.stages or ())

    def topic_awaiting_approval(self) -> bool:
        return self._topic_needs_approval()

    def _topic_confirmed(self) -> bool:
        selection = self.project.state.get("selection") or {}
        if not selection.get("topic"):
            return False
        if selection.get("mode") == "direct":
            return True  # the caller named it; a gate would be busywork
        return bool(selection.get("confirmed"))

    def confirm_topic(self, *, by: str = "human", note: str = "") -> dict:
        """Record that a human accepted the Topic Hunter's proposal.

        Clears the trend_scout blockers only; every later gate stands.
        """
        selection = dict(self.project.state.get("selection") or {})
        if not selection.get("topic"):
            raise ValueError("no topic has been proposed yet")
        selection.update(confirmed=True, confirmed_by=by,
                         confirmed_at=utc_now())
        if note:
            selection["confirmation_note"] = note
        self.project.state["selection"] = selection
        self.project.update_context(selection=selection)
        self.project.clear_blockers(stage="trend_scout")
        self.project.add_approval({"kind": "topic", "topic": selection["topic"],
                                   "by": by, "note": note, "at": utc_now()})
        self.project.bus.decision(agent=by, payload={
            "kind": "topic", "topic": selection["topic"], "decision": "approved"})
        if self.project.status == "awaiting_human":
            self.project.set_status("paused")
        self.project.save()
        return selection

    def _await_topic_approval(self, selection: dict, score, grade) -> None:
        """Hold a PROPOSED topic for human confirmation (direct topics skip)."""
        message = (f"Topic approval needed: the Topic Hunter proposes "
                   f"{selection.get('topic')!r}"
                   + (f" (score {score}/100, {grade})" if score != "" else "")
                   + " — confirm it before research, or pick another topic with "
                     "`discover --topic`. Use `deepscan approve --all`.")
        self.project.add_blocker("trend_scout", message)
        self.project.event("awaiting_topic_approval",
                           {"topic": selection.get("topic")})
        self.project.set_status("awaiting_human")
        self._set_control("pause", "topic approval needed")
        self.project.save()

    def _ask_for_human(self, stage: str, message: str) -> None:
        """One durable blocker for a human decision at `stage`.

        Sets a pause request, so the stage loop stops instead of running on to
        the next stage with an unconfirmed decision.
        """
        blockers = self.project.state.get("blockers") or []
        if not any(b.get("stage") == stage and b.get("reason") == message
                   for b in blockers):
            self.project.add_blocker(stage, message)
        self.project.set_status("awaiting_human")
        self._set_control("pause", f"human decision needed at {stage}")
        self.project.save()

    # ------------------------------------------------------ topic selection
    def select_topic(self, topic: str = "") -> dict:
        """Record which topic the production investigates, and how it was chosen.

        Three modes, all recorded so the report can say exactly why:
          direct  — a human named the topic (`--topic`)
          manual  — a specific topic from a supplied candidate list (`--pick N`)
          auto    — the Trend Scout's top-ranked verified/sourced candidate
        """
        topic = (topic or "").strip()
        state = self.project.state
        if topic:
            state["selection"] = {"topic": topic, "mode": "direct",
                                  "reason": "topic supplied by the caller"}
            # Intake may already have run (a blocked run paused before a human
            # picked), so record the topic on the project as well.
            self.project.set_topic(topic)
            self.project.update_context(selection=state["selection"], topic=topic)
        else:
            shortlist = (self.project.context().get("shortlist") or [])
            state["selection"] = {
                "topic": "", "mode": "auto",
                "reason": "the Trend Scout's ranked shortlist decides",
                "candidates": [{"rank": i + 1,
                                "topic": c.get("topic_name") or c.get("topic"),
                                "score": c.get("overall_score", c.get("score")),
                                "origin": c.get("origin")}
                               for i, c in enumerate(shortlist)]}
        self.project.save()
        return state["selection"]

    # ------------------------------------------------------ stage payloads
    def _infer_topic(self) -> str:
        """Resolve the topic before intake from the run's selection strategy.

        Returns "" when no topic has been chosen yet (discovery runs select one
        at the trend_scout stage). Never invents a placeholder topic.
        """
        selection = self.project.state.get("selection") or {}
        mode = selection.get("mode", "")
        if mode in ("direct", "manual"):
            return selection.get("topic") or self._candidate_at(
                selection.get("rank"))
        if mode == "auto":
            first = self._candidate_at(1)
            if first:
                self.project.state["selection"] = {
                    "topic": first, "mode": "auto", "rank": 1,
                    "reason": "top-ranked candidate at intake (rank 1)"}
                self.project.update_context(selection=self.project.state["selection"])
            return first
        # Seed directions are only used when the caller explicitly allows it.
        config = self.project.state.get("config") or {}
        if config.get("allow_seed") and self.project.state.get("seed_topic"):
            return self.project.state["seed_topic"]
        return ""

    def _candidate_at(self, rank) -> str:
        if not rank:
            return ""
        shortlist = self.project.context().get("shortlist") or []
        try:
            item = shortlist[int(rank) - 1]
        except (IndexError, TypeError, ValueError):
            return ""
        return item.get("topic_name") or item.get("topic", "")

    def _payload_for(self, stage: str) -> dict:
        """Structured handoff: only what the previous stages produced."""
        context = self.project.context()
        payload: dict = {}
        if stage == "trend_scout":
            payload = {"topics": (context.get("config") or {}).get(
                "manual_candidates") or []}
        elif stage == "research_report":
            payload = {"claims": context.get("claims") or [],
                       "timeline": context.get("timeline") or []}
        elif stage == "research":
            payload = {"topic": context.get("topic"), "niche": context.get("niche"),
                       "resources": (context.get("config") or {}).get("resources") or {}}
        elif stage == "archive":
            payload = {"facts": context.get("facts") or [],
                       "sources": context.get("sources") or []}
        elif stage == "evidence":
            payload = {"facts": context.get("facts") or [],
                       "archive": context.get("archive") or []}
        elif stage == "timeline":
            payload = {"claims": context.get("claims") or []}
        elif stage == "script":
            payload = {"claims": context.get("claims") or [],
                       "timeline": context.get("timeline") or []}
        elif stage == "script_review":
            # Pass 2 of the Evidence Auditor: the script plus the ledger it came
            # from, so every sentence can be traced back to an approved claim.
            payload = {"script": context.get("script") or {},
                       "claims": context.get("claims") or [],
                       "new_claims": (context.get("script") or {}).get(
                           "new_claims") or []}
        elif stage == "creative":
            payload = {"script": context.get("script") or {},
                       "scenes": context.get("scenes") or []}
        elif stage == "visuals":
            payload = {"scenes": context.get("scenes") or [],
                       "creative": context.get("creative") or {}}
        elif stage == "narration":
            payload = {"script": context.get("script") or {}}
        elif stage == "edit_sound":
            payload = {"narration": context.get("narration") or {},
                       "script": context.get("script") or {},
                       "visuals": context.get("visuals") or {},
                       "creative": context.get("creative") or {}}
        elif stage == "packaging":
            payload = {"videos": context.get("videos") or {},
                       "script": context.get("script") or {},
                       "disclosure_required": bool(
                           (context.get("visuals") or {}).get("disclosure_required")),
                       "disclosure_text": (context.get("visuals") or {}).get(
                           "disclosure_text", "")}
        elif stage == "qc":
            payload = {"videos": context.get("videos") or {},
                       "script": context.get("script") or {},
                       "packaging": context.get("packaging") or {},
                       "creative": context.get("creative") or {},
                       "visuals": context.get("visuals") or {},
                       "narration": context.get("narration") or {}}
        return payload

    def _absorb(self, stage: str, result: dict) -> None:
        """Merge a successful stage's outputs into the shared context."""
        outputs = result.get("outputs") or {}
        if stage == "trend_scout":
            self.project.merge_context_list(
                "shortlist", outputs.get("shortlist") or [],
                dedupe_key=lambda c: c.get("key") or c.get("topic_name")
                or c.get("topic"))
            self.project.update_context(
                seeds=outputs.get("seeds") or [],
                topic_hunter_cycle=outputs.get("cycle") or {},
                topic_hunter_db=outputs.get("database") or {},
                trend_sources=(outputs.get("source_status") or {}).get("sources") or {},
                trend_source_status=outputs.get("source_status") or {})
            selection = dict(outputs.get("selection")
                             or self.project.state.get("selection") or {})
            offer = self._topic_offer(outputs, selection)
            if not selection.get("topic"):
                selection.update(offer)
                self.project.state["selection"] = selection
                self.project.update_context(selection=selection)
            if selection.get("topic"):
                self.project.state["selection"] = selection
                self.project.update_context(selection=selection,
                                            topic=selection["topic"])
        elif stage == "research":
            self.project.merge_context_list(
                "facts", outputs.get("facts") or [],
                dedupe_key=lambda f: (f.get("text"), (f.get("source") or {}).get("url")))
            self.project.merge_context_list(
                "sources", outputs.get("sources") or [],
                dedupe_key=lambda s: ((s.get("title") if isinstance(s, dict) else s),
                                      (s.get("url") if isinstance(s, dict) else None)))
            self.project.update_context(
                research_provider=outputs.get("provider")
                or (outputs.get("provenance") or {}).get("wikipedia", {}).get("provider", ""),
                research_page=outputs.get("page_title", ""),
                research_sources=outputs.get("research_sources") or [],
                provenance=outputs.get("provenance") or {})
        elif stage == "research_report":
            report = outputs.get("research_report") or {}
            self.project.update_context(research_report=report)
            for key, name in (("report_path", "research_report"),
                              ("report_markdown", "research_report_md")):
                if outputs.get(key):
                    self.project.add_artifact(name, outputs[key])
        elif stage == "archive":
            self.project.update_context(archive=outputs.get("archive") or [])
        elif stage == "evidence":
            self.project.update_context(claims=outputs.get("claims") or [])
        elif stage == "timeline":
            self.project.update_context(timeline=outputs.get("timeline") or [],
                                        timeline_conflicts=outputs.get("conflicts") or [])
        elif stage == "script":
            self.project.update_context(script=outputs.get("script") or {},
                                        scenes=outputs.get("scenes") or [],
                                        claims=outputs.get("claims") or [])
        elif stage == "script_review":
            # The review may accept script-submitted claims: keep both the
            # review report and the refreshed ledger view in the context.
            self.project.update_context(
                script_review=outputs.get("script_review") or {})
            ledger = self._ledger()
            if ledger is not None:
                self.project.update_context(claims=[
                    {"id": c["id"], "text": c["text"], "tier": c["tier"],
                     "status": c["status"], "source": c.get("source")}
                    for c in ledger.claims])
        elif stage == "creative":
            self.project.update_context(creative=outputs.get("creative") or {})
        elif stage == "visuals":
            self.project.update_context(visuals=outputs.get("visuals") or {})
        elif stage == "narration":
            self.project.update_context(narration=outputs.get("narration") or {})
            for path in result.get("artifacts") or []:
                self.project.add_artifact("narration_audio", path)
        elif stage == "edit_sound":
            videos = outputs.get("videos") or {}
            self.project.update_context(videos=videos)
            if videos.get("video"):
                self.project.add_artifact("video", videos["video"])
        elif stage == "packaging":
            packaging = outputs.get("packaging") or {}
            self.project.update_context(packaging=packaging)
            for thumb in packaging.get("thumbnails") or []:
                if thumb.get("path"):
                    self.project.add_artifact(f"thumbnail_{thumb.get('variant', 'a')}",
                                              thumb["path"])
        elif stage == "qc":
            # Keep the full stage output: publish prep needs `passed`/`score`,
            # the dashboard needs the report itself.
            self.project.update_context(qc=outputs)
            self.project.add_artifact("qc_report",
                                      self.project.file("qa_report.json"))
        self.project.save()

    def _absorb_errors(self, stage: str, result: dict) -> None:
        for error in result.get("errors", []):
            self.project.bus.error(agent=result.get("agent", ""), stage=stage,
                                   payload={"error": error})

    # ------------------------------------------------------------- intake
    def _run_intake(self) -> str:
        self.project.start_stage("intake", "master_orchestrator")
        self.project.update_context(
            constraints=(self.project.context().get("config") or {}).get(
                "constraints") or {},
            simulated=self.simulated)
        chosen = self._infer_topic()
        if chosen and not self.project.topic:
            self.project.set_topic(chosen)
        if self.project.topic:
            summary = f"topic accepted: {self.project.topic!r}"
        else:
            summary = "discovery request: no topic yet — the Trend Scout proposes one"
        summary += " (SIMULATED production)" if self.simulated else ""
        self.project.finish_stage("intake", "done", summary=summary)
        self.project.bus.result(agent="orchestrator", stage="intake",
                                payload={"summary": summary})
        self.project.save()
        return "done"

    # -------------------------------------------------------- publish prep
    def _run_publish_prep(self) -> str:
        stage = "publish_prep"
        self.project.start_stage(stage, "master_orchestrator")
        context = self.project.context()
        ledger = self._ledger()
        qc = context.get("qc") or {}
        packaging = context.get("packaging") or {}
        videos = context.get("videos") or {}
        blockers = []
        if self.simulated:
            blockers.append("simulation run — never publishable")
        if not _qc_passed(qc):
            blockers.append("QC has not passed")
        if ledger is not None:
            untraceable = ledger.untraceable()
            if untraceable:
                blockers.append(f"{len(untraceable)} claim(s) need evidence/human decision")
        approval = {
            "stage": stage,
            "requires_human_approval": True,
            "blockers": blockers,
            "video": videos.get("video", ""),
            "title": packaging.get("title", ""),
            "thumbnails": [t.get("path") for t in packaging.get("thumbnails") or []
                           if t.get("path")],
            "qc": {"passed": _qc_passed(qc),
                   "score": qc.get("score", 0.0),
                   "failed": _qc_report(qc).get("failed", [])},
            "disclosure": {
                "required": bool((context.get("visuals") or {}).get("disclosure_required")),
                "text": (context.get("visuals") or {}).get("disclosure_text", ""),
            },
            "ready_for_human_approval": not blockers,
        }
        # Publish plan is ALWAYS a dry run here. Public publishing requires the
        # existing upload path with UPLOAD_ENABLED=true, run by the human.
        from src.upload import plan as upload_plan
        try:
            plan = upload_plan(
                videos.get("video", ""), packaging.get("title", ""),
                packaging.get("description", ""), "unlisted",
                category_id=str((context.get("config") or {}).get(
                    "youtube_category_id", "27")))
        except Exception:
            plan = {"video": videos.get("video", ""),
                    "title": packaging.get("title", ""),
                    "privacyStatus": "unlisted"}
        plan.update({"mode": "dry_run", "public": False,
                     "upload_enabled": bool(os.environ.get("UPLOAD_ENABLED") == "true"),
                     "requires_human_approval": True,
                     "unlisted_default": True})
        publish = {
            "mode": "dry_run", "public": False,
            "upload_enabled": os.environ.get("UPLOAD_ENABLED") == "true",
            "unlisted_default": True,
            # Publishing is locked behind a human no matter what the plan says.
            "requires_human_approval": True,
            "plan": plan, "approval": approval,
        }
        self.project.state["publish"] = {k: publish[k] for k in
                                         ("mode", "public", "upload_enabled",
                                          "unlisted_default")}
        self.project.update_context(publish=publish, approval=approval)
        self.project.finish_stage(stage, "done",
                                  summary=("approval package ready for a human"
                                           if not blockers else
                                           "approval package built with blockers: "
                                           + "; ".join(blockers)))
        self.project.bus.approval(agent="orchestrator", stage=stage,
                                  payload=approval)
        self.project.save()
        self._write_review_queue()
        return "done"

    def finalize(self) -> dict:
        """Write the end-of-run packet for ANY workflow, then return a snapshot.

        Documentary runs get the approval queue (already written by
        publish_prep). Discovery runs get a shortlist + research report packet
        and an explicit list of claims a human must still decide. Neither path
        can publish anything.
        """
        if "publish_prep" in self.stages:
            self._write_review_queue()
        else:
            self._write_discovery_packet()
        return self.project.snapshot()

    def _write_discovery_packet(self) -> None:
        context = self.project.context()
        selection = self.project.state.get("selection") or {}
        shortlist = context.get("shortlist") or []
        seeds = context.get("seeds") or []
        report = context.get("research_report") or {}
        ledger = self._ledger()
        gated = ledger.open_gates() if ledger is not None else []
        lines = [f"# Discovery packet — {self.project.topic or '(no topic yet)'}", "",
                 f"Workflow: **{self.workflow}** · status **{self.project.status}**",
                 "", "## Selected topic", ""]
        if selection.get("topic"):
            lines += [f"- **{selection['topic']}**",
                      f"- mode: {selection.get('mode', '')}",
                      f"- why: {selection.get('reason', '')}"]
        else:
            lines.append("- **none selected** — a human must pick from the shortlist")
        lines += ["", "## Ranked shortlist", ""]
        if shortlist:
            lines += ["| # | topic | score | audience | curiosity | research | "
                      "story | gap | timing | origin |",
                      "|---|-------|-------|----------|-----------|----------|"
                      "-------|-----|--------|--------|"]
            for index, item in enumerate(shortlist, start=1):
                parts = item.get("score_breakdown") or item.get("components") or {}

                def get(key, parts=parts):
                    value = parts.get(key) or {}
                    return value.get("subscore", value.get("score", ""))

                lines.append(
                    f"| {index} | {item.get('topic_name') or item.get('topic')} | "
                    f"{item.get('overall_score', item.get('score'))} | "
                    f"{get('audience_interest')} | {get('curiosity')} | "
                    f"{get('research_availability')} | {get('storytelling')} | "
                    f"{get('competition_gap')} | {get('timeliness')} | "
                    f"{item.get('origin')} |")
            lines += ["", "### Topic cards (top of the shortlist)", ""]
            for index, item in enumerate(shortlist, start=1):
                name = item.get("topic_name") or item.get("topic")
                lines += [f"**{index}. {name}** — {item.get('overall_score', '')}/100"
                          f" ({item.get('grade', '')})", ""]
                if item.get("documentary_premise"):
                    lines.append(f"- premise: {item['documentary_premise']}")
                if item.get("suggested_angle"):
                    lines.append(f"- angle: {item['suggested_angle']}")
                for title in item.get("potential_titles") or []:
                    lines.append(f"- title option: {title}")
                difficulty = item.get("research_difficulty") or {}
                if difficulty:
                    lines.append(f"- research difficulty: {difficulty.get('level')} "
                                 f"— {difficulty.get('reason')}")
                for flag in ("why_audiences_might_watch",):
                    for why in item.get(flag) or []:
                        lines.append(f"- why watch: {why}")
                lines.append("- documented facts:")
                for fact in (item.get("documented_facts") or [])[:4]:
                    lines.append(f"  - {fact.get('title')} ({fact.get('provider')}): "
                                 f"{fact.get('url')}")
                if not item.get("documented_facts"):
                    lines.append("  - none found by the free providers this cycle")
                if item.get("speculation"):
                    lines.append("- speculation (NOT evidence): "
                                 + "; ".join(item["speculation"]))
                limits = item.get("evidence_limitations") or []
                if limits:
                    lines.append(f"- evidence limitations: {len(limits)} noted "
                                 "(see the JSON card)")
                lines.append("")
            lines.append("")
        else:
            lines += ["_No candidates were available this cycle._", ""]
        if seeds:
            lines += ["## Seed directions (NOT trends, NOT evidence)", ""]
            lines += [f"- {seed['topic']} ({seed.get('label', '')})" for seed in seeds]
            lines.append("")
        if report:
            lines += ["## Research report", "",
                      f"- KNOWN: {len(report.get('known') or [])} · "
                      f"DEBATED: {len(report.get('debated') or [])} · "
                      f"UNKNOWN: {len(report.get('unknown') or [])} · "
                      f"citations: {len(report.get('citations') or [])}",
                      f"- report: `{self.project.file('research_report.md')}`",
                      f"- open questions: {len(report.get('open_questions') or [])}",
                      f"- conflicting accounts: "
                      f"{len(report.get('conflicting_accounts') or [])}", ""]
        if gated:
            lines += ["## Human decisions still needed", ""]
            for index, claim in enumerate(gated, start=1):
                claim["id"] = claim["id"]
                lines.append(f"{index}. `{claim['id']}` [{claim['tier']}] {claim['text']}")
            lines += ["", "```",
                      "faceless deepscan approve --project "
                      f"{self.project.id} --claim <id> --decision approved",
                      "```", ""]
        else:
            lines += ["## Human decisions still needed", "", "_none_", ""]
        lines += ["", "> This packet is discovery only: it contains no video and "
                      "nothing was published. Research reports prove sources are "
                      "attributed, not that they are true — verify before filming.", ""]
        path = self.project.file("discovery.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        self.project.add_artifact("discovery_packet", path)
        if ledger is not None:
            md = self.project.file("evidence_ledger.md")
            with open(md, "w", encoding="utf-8") as fh:
                fh.write(ledger.render_markdown())
            self.project.add_artifact("evidence_ledger", md)
        self.project.save()

    def _write_review_queue(self) -> None:
        context = self.project.context()
        ledger = self._ledger()
        packaging = context.get("packaging") or {}
        qc = context.get("qc") or {}
        videos = context.get("videos") or {}
        publish = context.get("publish") or {}
        approval = publish.get("approval") or {}
        lines = [
            f"# Human approval — {self.project.topic}",
            "",
            f"Project: `data/orchestrator/{self.project.id}/`",
            f"Status: **{self.project.status}**"
            + ("  ⚠ SIMULATED — never publish this run" if self.simulated else ""),
            "",
            "## Video & packaging",
            f"- Video: {videos.get('video', '')}",
            f"- Title: {packaging.get('title', '')}",
            f"- Thumbnails: {', '.join(approval.get('thumbnails') or []) or 'none'}",
            f"- QC: {'PASS' if qc.get('passed') else 'FAIL'} "
            f"(orchestrator gates {qc.get('score', 0)}); failed: "
            f"{(qc.get('qc') or {}).get('failed') or 'none'}",
            "",
            "## Evidence",
            f"- Ledger: `{self.project.ledger_path}`",
        ]
        if ledger is not None:
            stats = ledger.stats()
            lines += [f"- Claims: {stats['total']} (KNOWN {stats['by_tier']['KNOWN']}, "
                      f"DEBATED {stats['by_tier']['DEBATED']}, UNKNOWN "
                      f"{stats['by_tier']['UNKNOWN']})",
                      f"- Pending human decisions: {stats['pending_approval']}",
                      f"- Untraceable: {stats['untraceable']}"]
            for claim in ledger.claims:
                src = claim.get("source") or {}
                decision = claim.get("decision") or {}
                lines.append(f"  - `{claim['id']}` [{claim['tier']}/{claim['status']}] "
                             f"{claim['text'][:140]} — source: "
                             f"{src.get('url') or src.get('title') or 'NONE'}"
                             + (f" · human: {decision.get('decision')}"
                                if decision else ""))
        narration = context.get("narration") or {}
        flags = narration.get("pronunciation_flags") or []
        lines += ["", "## Narration & disclosure",
                  f"- Voice: {narration.get('voice', '')} via {narration.get('engine', '')}",
                  f"- Transcript: {narration.get('transcript', '')}",
                  f"- Pronunciation flags: "
                  f"{', '.join(f['term'] for f in flags) or 'none'}",
                  f"- Disclosure: {approval.get('disclosure', {}).get('text') or 'not required'}",
                  ""]
        if approval.get("blockers"):
            lines += ["## Blockers", ""] + [f"- {b}" for b in approval["blockers"]] + [""]
        lines += [
            "## Publishing",
            "- This orchestrator NEVER uploads. The plan below is a DRY RUN.",
            "- To publish, a human reviews this file, then runs the existing path:",
            "  `faceless upload --video <file> --title \"...\" --dry-run` first,",
            "  and only with `UPLOAD_ENABLED=true` (unlisted default) after approval.",
            "",
            "```json", json.dumps(publish.get("plan") or {}, indent=2), "```",
        ]
        path = self.project.file("review_queue.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        self.project.add_artifact("review_queue", path)
        ledger_md = self.project.file("evidence_ledger.md")
        if ledger is not None:
            with open(ledger_md, "w", encoding="utf-8") as fh:
                fh.write(ledger.render_markdown())
            self.project.add_artifact("evidence_ledger", ledger_md)
        self.project.save()

    # --------------------------------------------------------- approvals
    def approve_claims(self, decisions: list[dict], *, by: str = "human") -> dict:
        """Record human decisions on gated claims and clear the blockers.

        `decisions`: [{"claim_id": "clm-0002", "decision": "approved", "note": ""}]
        Returns {decided: [...], remaining: n}.
        """
        ledger = self._ledger()
        if ledger is None:
            raise RuntimeError("no evidence ledger for this project")
        decided = []
        for item in decisions:
            claim_id = item.get("claim_id") or item.get("id")
            decision = item.get("decision", "approved")
            claim = ledger.decide(claim_id, decision, by=by,
                                  note=item.get("note", ""))
            decided.append({"claim_id": claim["id"], "decision": decision,
                            "status": claim["status"]})
            self.project.bus.decision(agent=by, payload={
                "claim_id": claim["id"], "decision": decision,
                "note": item.get("note", "")})
        ledger.save()
        remaining = len(ledger.open_gates())
        if remaining == 0:
            self.project.clear_blockers()
            self.project.update_context(claims=[
                {"id": c["id"], "text": c["text"], "tier": c["tier"],
                 "status": c["status"], "source": c.get("source")}
                for c in ledger.claims])
            if self.project.status == "awaiting_human":
                self.project.set_status("paused")
        elif any(item.get("decision") == "approved" for item in decisions):
            # Some gates remain, but a decision was recorded: let the stage
            # that was holding on those claims re-run with the new decisions.
            self.project.clear_blockers()
        self.project.add_approval({"by": by, "decisions": decided,
                                   "remaining": remaining, "at": utc_now()})
        self.project.save()
        return {"decided": decided, "remaining": remaining}

    def human_approve_production(self, *, by: str = "human", approve: bool = True,
                                  note: str = "") -> dict:
        """The final human gate: mark the package approved (or rejected).

        Approval NEVER uploads and never flips privacy. It records that a
        human reviewed the artefacts; a simulation run is refused outright.
        """
        if self.simulated and approve:
            raise PermissionError(
                "a simulated production can never be approved for publishing")
        ledger = self._ledger()
        if ledger is not None and ledger.untraceable() and approve:
            raise PermissionError(
                "cannot approve: claims still lack evidence or a human decision")
        record = {"by": by, "approve": bool(approve), "note": note,
                  "at": utc_now(), "uploads_anything": False}
        self.project.add_approval(record)
        self.project.bus.decision(agent=by, payload=record)
        if approve:
            self.project.set_status("completed")
        else:
            self.project.set_status("failed")
            self.project.add_blocker("publish_prep", f"human rejected: {note}")
        self.project.save()
        return record


class _Paused(Exception):
    def __init__(self, stage: str):
        super().__init__(f"paused at {stage}")
        self.stage = stage


def run_until_human(orchestrator: MasterOrchestrator) -> dict:
    """Helper: start, catching the internal pause signal."""
    try:
        return orchestrator.start()
    except _Paused:
        return orchestrator.project.snapshot()


def _qc_passed(qc: dict) -> bool:
    """Accept both the stage-output shape and the bare report shape."""
    if not isinstance(qc, dict):
        return False
    if isinstance(qc.get("passed"), bool):
        return qc["passed"]
    return (qc.get("qc") or {}).get("overall") == "pass"


def _qc_report(qc: dict) -> dict:
    if not isinstance(qc, dict):
        return {}
    return qc.get("qc") if isinstance(qc.get("qc"), dict) else qc


def _summarize(outputs: dict, limit: int = 800) -> dict:
    """A compact, JSON-safe view of a stage's outputs for the bus/dashboard."""
    summary = {}
    for key, value in outputs.items():
        text = json.dumps(value, default=str) if not isinstance(value, str) else value
        summary[key] = text[:limit]
    return summary


def _default_root() -> str:
    return os.environ.get("DEEPSCAN_ROOT", "data/orchestrator")


def default_adapters(project: Project, *, simulate: bool = False):
    """Pick the adapter bundle. Simulation must be requested explicitly."""
    if simulate:
        from src.orchestrator.sim_adapters import SimulatedAdapters
        return SimulatedAdapters(project=project)
    from src.orchestrator.adapters import RealAdapters
    return RealAdapters(project=project)


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
