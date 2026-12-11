"""Persistent task tracking: routing state, dependencies, history, outputs.

Every task the Executive Orchestrator assigns is recorded here, before and
after the agent runs, so:

- the complete task history survives restarts (a JSON file per project),
- agent availability comes from REAL data (queued/assigned work), not a guess,
- dependencies are explicit: a task is not ready until the tasks it needs are
  completed, which is how "Evidence Auditor must approve before the script is
  written" is enforced structurally as well as by stage order,
- a rejected output is visible as such (`output_valid=False`) instead of being
  quietly dropped,
- `revision` / `rework` handoffs create a NEW task whose dependency is the old
  one, so nothing loops back into a finished task.

The store is plain JSON (stdlib only, atomic writes) like the rest of the
orchestrator, and it is safe to read while a run is in progress.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

STORE_FILE = "task_store.json"
TERMINAL = ("completed", "failed", "cancelled")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: str, payload: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp, path)


class TaskStore:
    """Append-mostly task record for one project."""

    def __init__(self, project_dir: str):
        self.path = os.path.join(project_dir, STORE_FILE)
        self._tasks: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        tasks = (data.get("tasks") if isinstance(data, dict) else data) or {}
        self._tasks = {str(k): v for k, v in tasks.items()
                       if isinstance(v, dict) and "id" in v}

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        _atomic_write(self.path, {"tasks": self._tasks, "updated_at": _now()})

    # ------------------------------------------------------------ write
    def record(self, task: dict) -> dict:
        """Insert (or refresh) a task. Never lets an agent rewrite history."""
        task_id = str(task.get("id", ""))
        if not task_id:
            raise ValueError("a task without an id cannot be tracked")
        existing = self._tasks.get(task_id)
        if existing and existing.get("status") in TERMINAL:
            raise PermissionError(
                f"task {task_id} is already {existing['status']} and cannot "
                "be rewritten; raise a new task instead")
        entry = dict(task)
        entry.setdefault("status", "assigned")
        entry.setdefault("depends_on", [])
        entry.setdefault("history", [])
        entry["history"] = (list(existing.get("history", []))
                            if existing else []) + [{
                                "at": _now(),
                                "event": "recorded",
                                "status": entry["status"],
                            }]
        entry["updated_at"] = _now()
        self._tasks[task_id] = entry
        self.save()
        return entry

    def _transition(self, task_id: str, status: str, **fields) -> dict:
        task = self._tasks.get(task_id)
        if not task:
            raise KeyError(f"unknown task {task_id}")
        task.update(fields)
        task["status"] = status
        task["updated_at"] = _now()
        task.setdefault("history", []).append(
            {"at": _now(), "event": status,
             "note": fields.get("note", "")})
        self.save()
        return task

    def start(self, task_id: str) -> dict:
        return self._transition(task_id, "in_progress")

    def queue(self, task_id: str, note: str = "") -> dict:
        """Hold a task until the orchestrator adopts it (not yet assigned)."""
        return self._transition(task_id, "queued", note=note)

    def block(self, task_id: str, reason: str) -> dict:
        return self._transition(task_id, "blocked", note=reason)

    def complete(self, task_id: str, result: dict, *,
                 output_valid: bool = True) -> dict:
        """Record a finished task: its result AND whether the output validated.

        A structurally valid but rejected output (an unsupported claim, a
        failed QC check) is completed-with-`output_valid=False`, never deleted.
        """
        if not isinstance(result, dict):
            raise ValueError("result must be a dict")
        return self._transition(task_id, "completed", result=result,
                                output_valid=bool(output_valid))

    def fail(self, task_id: str, result: dict) -> dict:
        return self._transition(task_id, "failed", result=result,
                                output_valid=False)

    # ------------------------------------------------------------- read
    def all(self) -> list[dict]:
        return sorted(self._tasks.values(), key=lambda t: t.get("created_at", ""))

    def get(self, task_id: str) -> dict | None:
        return self._tasks.get(task_id)

    def for_agent(self, agent: str, *, active_only: bool = False) -> list[dict]:
        rows = [t for t in self.all() if t.get("agent") == agent]
        if active_only:
            rows = [t for t in rows if t.get("status") not in TERMINAL]
        return rows

    def active(self) -> list[dict]:
        return [t for t in self.all() if t.get("status") not in TERMINAL]

    def completed(self) -> list[dict]:
        return [t for t in self.all() if t.get("status") == "completed"]

    def failed(self) -> list[dict]:
        return [t for t in self.all() if t.get("status") == "failed"]

    # ------------------------------------------------------- dependencies
    def ready(self, task: dict) -> bool:
        """A task may start only when every dependency has completed."""
        for dep in task.get("depends_on") or []:
            dependency = self._tasks.get(dep)
            if dependency is None or dependency.get("status") != "completed":
                return False
        return True

    def blocked_tasks(self) -> list[dict]:
        return [t for t in self.active()
                if t.get("depends_on") and not self.ready(t)]

    # ------------------------------------------------------- availability
    def availability(self, agents) -> dict:
        """Live per-agent load derived from the store (idle/working/blocked)."""
        report = {}
        for name in agents:
            active = self.for_agent(name, active_only=True)
            blocked = [t for t in active if t.get("status") == "blocked"]
            working = [t for t in active if t.get("status") in ("assigned",
                                                                "in_progress")]
            if blocked:
                state, load = "blocked", len(active)
            elif working:
                state, load = "working", len(working)
            else:
                state, load = "idle", 0
            report[name] = {
                "state": state,
                "load": load,
                "active_task_ids": [t["id"] for t in active],
                "completed": len([t for t in self.for_agent(name)
                                  if t.get("status") == "completed"]),
                "failed": len([t for t in self.for_agent(name)
                               if t.get("status") == "failed"]),
            }
        return report

    def dependencies(self) -> list[dict]:
        """The dependency graph as edges (task -> task it waits on)."""
        edges = []
        for task in self.all():
            for dep in task.get("depends_on") or []:
                edges.append({"task_id": task["id"], "depends_on": dep,
                              "agent": task.get("agent", ""),
                              "stage": task.get("stage", ""),
                              "satisfied": self.ready(task)})
        return edges

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for task in self.all():
            counts[task.get("status", "?")] = counts.get(task.get("status", "?"), 0) + 1
        return {"total": len(self._tasks), "by_status": counts,
                "active": len(self.active()),
                "completed": len(self.completed()),
                "failed": len(self.failed()),
                "awaiting_dependency": len(self.blocked_tasks())}
