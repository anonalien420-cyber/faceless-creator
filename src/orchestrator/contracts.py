"""Structured agent contracts: tasks, results, errors, handoffs.

Every message exchanged between the master orchestrator and a specialized
agent is one of the small, validated dicts defined here. The point is that
a broken handoff fails LOUDLY at the boundary instead of silently producing
an empty script, a missing artefact, or fabricated progress.

Design rules (deliberately boring, stdlib-only, $0):
- These are plain dicts (JSON round-trippable), like the rest of the
  existing pipeline. No pydantic, no network.
- `validate_*` functions are pure and raise ContractError with a specific
  message. Agents call them before returning; the orchestrator calls them
  again before accepting a result (never trust the agent blindly).
- Nothing here invents work. A result either names real artefacts that
  exist (checked by the orchestrator) or an explicit error.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

# Stage identifiers, in production order. Kept as tuples so the order is
# explicit and the dashboard/test code shares ONE source of truth.
STAGES: tuple[str, ...] = (
    "intake",
    "trend_scout",
    "research",
    "research_report",
    "archive",
    "evidence",
    "timeline",
    "script",
    "script_review",
    "creative",
    "visuals",
    "narration",
    "edit_sound",
    "packaging",
    "qc",
    "publish_prep",
)

STAGE_LABELS: dict[str, str] = {
    "intake": "Topic intake",
    "trend_scout": "Topic discovery",
    "research": "Research",
    "research_report": "Research report",
    "archive": "Archive & sources",
    "evidence": "Evidence ledger",
    "timeline": "Timeline",
    "script": "Script",
    "script_review": "Script evidence review",
    "creative": "Creative direction",
    "visuals": "Visuals & animation",
    "narration": "Narration",
    "edit_sound": "Edit, sound & subtitles",
    "packaging": "Thumbnail & SEO",
    "qc": "Quality control",
    "publish_prep": "Approval & publish prep",
}

# Terminal outcomes a task may report.
RESULT_STATUSES = ("success", "needs_human", "failed", "skipped")

# Lifecycle a tracked task moves through (persisted in the task store).
TASK_STATUSES = ("queued", "assigned", "in_progress", "blocked",
                 "completed", "failed", "cancelled")
PRIORITIES = ("low", "normal", "high", "urgent")
# What a completed task can ask for next. `revision` and `rework` are the two
# collaboration edges the brief calls out (Creative Director asks for a script
# revision; QC returns a failed production task).
HANDOFF_OUTCOMES = ("accepted", "revision", "rework")

# Human approval decisions for a disputed/uncertain claim.
APPROVAL_DECISIONS = ("approved", "rejected", "needs_more_evidence")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class ContractError(ValueError):
    """A message between orchestrator and agent violated its contract."""


def _require_keys(data: Any, keys: tuple[str, ...], what: str) -> None:
    if not isinstance(data, dict):
        raise ContractError(f"{what} must be a dict, got {type(data).__name__}")
    missing = [k for k in keys if k not in data]
    if missing:
        raise ContractError(f"{what} missing required key(s): {', '.join(missing)}")


# ------------------------------------------------------------------ task
def make_task(stage: str, agent: str, project_id: str, *, payload: dict | None = None,
              attempt: int = 1, sender: str = "master_orchestrator",
              instructions: str = "", required_input: list | None = None,
              expected_output: str = "", priority: str = "normal",
              status: str = "assigned", depends_on: list | None = None) -> dict:
    """A structured task message from one agent to another.

    Every field the collaboration contract requires is present: task id,
    sender, recipient (`agent`), project id, instructions, required input,
    expected output format, priority, status and (once finished) the result.
    """
    if stage not in STAGES:
        raise ContractError(f"unknown stage {stage!r}; expected one of {STAGES}")
    if not agent:
        raise ContractError("a task needs a receiving agent")
    if priority not in PRIORITIES:
        raise ContractError(f"priority {priority!r} not in {PRIORITIES}")
    if status not in TASK_STATUSES:
        raise ContractError(f"task status {status!r} not in {TASK_STATUSES}")
    payload = dict(payload or {})
    if required_input is None:
        required_input = sorted(payload)
    return {
        "id": new_id("task"),
        "kind": "task",
        "stage": stage,
        "sender": sender,
        "agent": agent,            # the receiving agent
        "recipient": agent,
        "project_id": project_id,
        "instructions": str(instructions),
        "required_input": list(required_input),
        "expected_output": str(expected_output),
        "priority": priority,
        "status": status,
        "result": None,
        "depends_on": list(depends_on or []),
        "attempt": int(attempt),
        "created_at": utc_now(),
        "payload": payload,
    }


REQUIRED_TASK_FIELDS = ("id", "stage", "sender", "agent", "project_id",
                        "instructions", "required_input", "expected_output",
                        "priority", "status")


def validate_task(task: Any) -> dict:
    _require_keys(task, REQUIRED_TASK_FIELDS, "task")
    if task["stage"] not in STAGES:
        raise ContractError(f"task stage {task['stage']!r} is not a known stage")
    if not isinstance(task.get("payload"), dict):
        raise ContractError("task.payload must be a dict (structured handoff input)")
    if task["priority"] not in PRIORITIES:
        raise ContractError(f"task priority {task['priority']!r} not in {PRIORITIES}")
    if task["status"] not in TASK_STATUSES:
        raise ContractError(f"task status {task['status']!r} not in {TASK_STATUSES}")
    if not isinstance(task.get("required_input"), list):
        raise ContractError("task.required_input must be a list")
    if not isinstance(task.get("depends_on", []), list):
        raise ContractError("task.depends_on must be a list of task ids")
    if task["sender"] == task["agent"]:
        raise ContractError("a task cannot be addressed to its own sender")
    return task


# ---------------------------------------------------------------- result
def make_result(task: dict, status: str, *, summary: str = "",
                outputs: dict | None = None, errors: list | None = None,
                warnings: list | None = None, artifacts: list | None = None,
                next_stage: str | None = None) -> dict:
    """A structured answer from an agent. `outputs` is the handoff payload."""
    if status not in RESULT_STATUSES:
        raise ContractError(f"result status {status!r} not in {RESULT_STATUSES}")
    return {
        "task_id": task.get("id", ""),
        "stage": task.get("stage", ""),
        "agent": task.get("agent", ""),
        "project_id": task.get("project_id", ""),
        "attempt": int(task.get("attempt", 1)),
        "status": status,
        "summary": str(summary),
        "outputs": dict(outputs or {}),
        "errors": list(errors or []),
        "warnings": list(warnings or []),
        "artifacts": list(artifacts or []),
        "next_stage": next_stage,
        "finished_at": utc_now(),
    }


def validate_result(result: Any) -> dict:
    _require_keys(result, ("task_id", "stage", "agent", "status", "outputs"),
                  "result")
    if result["status"] not in RESULT_STATUSES:
        raise ContractError(f"result status {result['status']!r} not in {RESULT_STATUSES}")
    if not isinstance(result.get("outputs"), dict):
        raise ContractError("result.outputs must be a dict (structured handoff)")
    if not isinstance(result.get("errors"), list) or not isinstance(
            result.get("warnings"), list):
        raise ContractError("result.errors and result.warnings must be lists")
    if result["status"] == "success" and result.get("errors"):
        raise ContractError("a success result cannot carry errors; "
                            "use status 'failed' or 'needs_human'")
    if result["status"] == "failed" and not result.get("errors"):
        raise ContractError("a failed result must include at least one error "
                            "(never fabricate success, never fail silently)")
    return result


# ----------------------------------------------------------------- error
def make_error(code: str, message: str, *, recoverable: bool = False,
               stage: str = "", detail: str = "", hint: str = "") -> dict:
    """A structured error an agent reports to the orchestrator.

    `recoverable` is the ONLY thing that authorises an automatic retry —
    an agent must not mark a deterministic failure (missing evidence,
    blocked accuracy check) as recoverable.
    """
    if not code or not message:
        raise ContractError("error needs a code and a message")
    return {
        "code": str(code),
        "message": str(message),
        "recoverable": bool(recoverable),
        "stage": stage,
        "detail": detail,
        "hint": hint,
        "at": utc_now(),
    }


def validate_error(error: Any) -> dict:
    _require_keys(error, ("code", "message", "recoverable"), "error")
    return error


# --------------------------------------------------------------- context
def make_context(project_id: str, topic: str, niche: str = "",
                 config: dict | None = None) -> dict:
    """The project-scoped context every agent shares (serialisable)."""
    return {
        "project_id": project_id,
        "topic": topic,
        "niche": niche,
        "started_at": utc_now(),
        # Shared, project-specific facts every agent may read. Stages append
        # (never overwrite) so attribution survives the whole production.
        "facts": [],
        "sources": [],
        "claims": [],
        "script": {},
        "scenes": [],
        "assets": {},
        "decisions": [],
        "config": dict(config or {}),
    }
