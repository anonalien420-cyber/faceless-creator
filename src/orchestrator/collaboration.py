"""Structured collaboration: revisions, rework and analytics feedback.

Three edges the workflow brief requires that are *not* stage order:

1. **Creative Director requests a script revision.** A finished script is
   never reopened (that would let one agent overwrite another's work). Instead
   a NEW task is created for the scriptwriter, depending on the old one, whose
   instructions carry the creative notes. When it completes, the creative
   stage is re-armed so the director sees the revised script.
2. **Quality Control returns a failed production task.** QC names the stage
   that failed (script, narration, edit_sound, packaging...). The named
   stage is reset to pending and a rework task is queued for its owner with
   the QC findings. Nothing is silently re-rendered: a human sees the rework
   task in the history.
3. **Analytics sends performance feedback to the Topic Hunter.** Metrics from
   an existing episode become a `feedback` message on the bus and are stored
   with the Topic Hunter's context so its next cycle can weigh them. This is a
   message, not a hidden scoring change.

Every action writes a task/message AND a project event, so the dashboard can
show the full communication history without reading anyone's memory.
"""

from __future__ import annotations

from src.orchestrator.contracts import make_task, utc_now
from src.orchestrator.stages import STAGE_SPECS

REVISABLE_STAGES = ("script", "creative", "visuals", "narration", "edit_sound",
                    "packaging", "timeline", "research")


class CollaborationError(ValueError):
    """A collaboration request that would break the routing rules."""


def _store(orchestrator):
    return orchestrator.tasks()


def _last_task(store, stage: str) -> dict | None:
    rows = [t for t in store.all() if t.get("stage") == stage]
    return rows[-1] if rows else None


def _queue(orch, *, stage: str, agent: str, sender: str, instructions: str,
           expected_output: str, payload: dict | None = None,
           priority: str = "high", depends_on: list | None = None) -> dict:
    task = make_task(stage, agent, orch.project.id, payload=payload or {},
                     sender=sender, instructions=instructions,
                     expected_output=expected_output, priority=priority,
                     status="queued", depends_on=depends_on or [])
    store = _store(orch)
    store.record(task)
    # Stays queued until the orchestrator adopts it for its stage; a queued
    # task is not yet work in progress, so it is distinct from `blocked`
    # (waiting on a dependency) or `assigned` (just handed over).
    # A collaboration task is never "assigned" until the orchestrator adopts
    # it for its stage, whether or not it has a prerequisite.
    store.queue(task["id"], "waiting to be adopted for its stage")
    orch.project.bus.append("handoff", agent=sender, stage=stage, payload={
        "task_id": task["id"], "to": agent, "kind": "revision",
        "instructions": instructions[:500]})
    orch.project.event("collaboration_task", {
        "task_id": task["id"], "stage": stage, "to": agent, "from": sender})
    orch.project.save()
    return task


def request_script_revision(orch, notes: str, *, by: str = "creative_director_agent",
                            priority: str = "high") -> dict:
    """Creative Director -> Scriptwriter: revise the script, do not overwrite it."""
    notes = (notes or "").strip()
    if not notes:
        raise CollaborationError("a revision request needs notes for the writer")
    store = _store(orch)
    script_task = _last_task(store, "script")
    if script_task is None:
        raise CollaborationError("no script has been written yet")
    if by not in ("creative_director_agent", "master_orchestrator", "human"):
        # Only the Creative Director (or the coordinator / a human) may ask.
        raise CollaborationError(f"{by} is not allowed to request script revisions")
    task = _queue(
        orch, stage="script", agent="scriptwriter_agent", sender=by,
        instructions=("Revise the documentary script per the Creative "
                      f"Director's notes: {notes}"),
        expected_output="script + scenes (a validated result dict) handed to "
                        "script_review",
        payload={"revision_notes": notes,
                 "previous_script_task": script_task["id"]},
        priority=priority, depends_on=[script_task["id"]])
    # Re-arm the script stage so the adopted task actually runs, and the
    # creative stage so the director reviews the NEW draft, not a stale one.
    orch.project.reset_stage("script", reason=(
        f"script revision requested by {by}"))
    for later in ("script_review", "creative"):
        if orch.project.stage(later).get("status") in ("done", "needs_human"):
            orch.project.reset_stage(later, reason="script revision upstream")
    orch.project.add_approval({"kind": "revision_request", "by": by,
                               "stage": "script", "notes": notes,
                               "task_id": task["id"], "at": utc_now()})
    orch.project.save()
    return task


def return_for_rework(orch, stage: str, findings: str,
                      *, by: str = "qc_agent", priority: str = "urgent") -> dict:
    """Quality Control -> the owner of a failed stage."""
    findings = (findings or "").strip()
    if not findings:
        raise CollaborationError("a rework request needs the QC findings")
    if stage not in REVISABLE_STAGES:
        raise CollaborationError(
            f"{stage!r} cannot be returned for rework; pick one of "
            f"{', '.join(REVISABLE_STAGES)}")
    if by != "qc_agent" and by != "master_orchestrator":
        raise CollaborationError(f"{by} is not allowed to return a production task")
    spec = STAGE_SPECS[stage]
    store = _store(orch)
    previous = _last_task(store, stage)
    task = _queue(
        orch, stage=stage, agent=spec.agent, sender=by,
        instructions=(f"Rework required by Quality Control: {findings}"),
        expected_output=f"{', '.join(spec.produces) or 'structured result'} "
                        f"handed to {spec.hand_to or 'the human approval gate'}",
        payload={"qc_findings": findings,
                 "previous_task": previous["id"] if previous else ""},
        priority=priority,
        depends_on=[previous["id"]] if previous else [])
    orch.project.reset_stage(stage, reason=f"QC rework: {findings[:120]}")
    orch.project.add_approval({"kind": "rework_request", "by": by,
                               "stage": stage, "findings": findings,
                               "task_id": task["id"], "at": utc_now()})
    orch.project.save()
    return task


def send_analytics_feedback(orch, metrics: dict, *, by: str = "analytics",
                            episode: str = "") -> dict:
    """Analytics -> Topic Hunter: how the published episode performed.

    Stored for the next discovery cycle and broadcast on the bus. It NEVER
    auto-approves a topic and never edits an existing score.
    """
    if not isinstance(metrics, dict) or not metrics:
        raise CollaborationError("analytics feedback needs at least one metric")
    payload = {"from": by, "to": "topic_hunter_agent",
               "episode": episode, "metrics": metrics, "at": utc_now()}
    orch.project.bus.append("feedback", agent=by, stage="trend_scout",
                            payload=payload)
    history = list(orch.project.context().get("analytics_feedback") or [])
    history.append(payload)
    orch.project.update_context(analytics_feedback=history[-50:])
    orch.project.event("analytics_feedback", payload)
    orch.project.save()
    return payload


def pending_collaboration(orchestrator) -> list[dict]:
    """Queued revision/rework tasks that a human may want to see."""
    store = _store(orchestrator)
    return [t for t in store.all()
            if t.get("sender") != "master_orchestrator"
            and t.get("status") in ("queued", "blocked", "assigned")]
