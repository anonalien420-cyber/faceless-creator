"""Durable production project state.

One directory per documentary production:
`data/orchestrator/<project_id>/` containing

    project.json      status of every stage, blockers, approvals, artifacts
    bus.jsonl         append-only agent messages (see bus.py)
    ledger.json       claim-level evidence ledger (see ledger.py)
    context.json      shared project context (topic, facts, sources, script)
    transcripts/      per-clip narration text + pronunciation report
    *.md              review queue, ledger render (human-facing)

All writes are atomic (tmp + os.replace) so the dashboard can poll while a
production is running without ever reading a half-written file.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from src.orchestrator.bus import MessageBus
from src.orchestrator.contracts import STAGE_LABELS, STAGES, make_context
from src.orchestrator.ledger import EvidenceLedger

ROOT = "data/orchestrator"

# Project-level statuses (distinct from per-stage statuses).
PROJECT_STATUSES = ("queued", "running", "paused", "awaiting_human",
                    "completed", "done", "failed", "cancelled")

# Per-stage statuses.
STAGE_STATUSES = ("pending", "running", "done", "needs_human", "failed",
                  "skipped", "cancelled")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(text: str, limit: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:limit].strip("-") or "documentary")


def _atomic_write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2)
    os.replace(tmp, path)


class Project:
    """Filesystem-backed production state for one documentary."""

    def __init__(self, project_id: str, root: str = ROOT):
        self.id = project_id
        self.dir = os.path.join(root, project_id)
        os.makedirs(self.dir, exist_ok=True)
        self.bus = MessageBus(os.path.join(self.dir, "bus.jsonl"))
        self._state = self._load_state()

    # ------------------------------------------------------- paths/files
    @property
    def state_path(self) -> str:
        return os.path.join(self.dir, "project.json")

    @property
    def ledger_path(self) -> str:
        return os.path.join(self.dir, "ledger.json")

    @property
    def context_path(self) -> str:
        return os.path.join(self.dir, "context.json")

    def file(self, name: str) -> str:
        return os.path.join(self.dir, name)

    # ------------------------------------------------------------ create
    @classmethod
    def create(cls, topic: str, *, niche: str = "", config: dict | None = None,
               root: str = ROOT, project_id: str = "",
               workflow: str = "documentary") -> Project:
        topic = (topic or "").strip()
        # A discovery workflow may start with NO topic: finding one is the job.
        # Every documentary workflow still requires one.
        discovery = bool({"trend_scout", "research_report"} & set(
            __import__("src.orchestrator.registry", fromlist=["x"])
            .workflow(workflow).stages))
        if not topic and not discovery:
            raise ValueError("a documentary needs a topic")
        pid = project_id or _new_project_id(topic or "discovery")
        project = cls(pid, root=root)
        if project._state.get("topic") and project._state["topic"] != topic:
            raise ValueError(f"project {pid} already exists for a different topic")
        state = project._state
        state.update({
            "id": pid,
            "topic": topic,
            "niche": niche,
            "workflow": state.get("workflow") or workflow,
            "status": "queued",
            "created_at": state.get("created_at") or utc_now(),
            "updated_at": utc_now(),
            "stages": state.get("stages") or {
                stage: {"status": "pending", "attempts": 0, "agent": "",
                        "summary": "", "errors": []}
                for stage in STAGES
            },
            "artifacts": state.get("artifacts") or {},
            "approvals": state.get("approvals") or [],
            "blockers": state.get("blockers") or [],
            "retries": state.get("retries") or 0,
            "events": state.get("events") or [],
            "publish": state.get("publish") or {"mode": "dry_run",
                                                "public": False,
                                                "upload_enabled": False,
                                                "unlisted_default": True},
            "config": config or state.get("config") or {},
        })
        context_path = project.context_path
        if not os.path.exists(context_path):
            _atomic_write_json(context_path,
                               make_context(pid, topic, niche, config or {}))
        project.save()
        return project

    # ------------------------------------------------------------ load
    def _load_state(self) -> dict:
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
        return {}

    @classmethod
    def load(cls, project_id: str, root: str = ROOT) -> Project:
        project = cls(project_id, root=root)
        if not project._state.get("id"):
            raise FileNotFoundError(f"no orchestrator project {project_id!r} in {root}")
        return project

    @classmethod
    def exists(cls, project_id: str, root: str = ROOT) -> bool:
        return os.path.exists(os.path.join(root, project_id, "project.json"))

    def save(self) -> None:
        self._state["updated_at"] = utc_now()
        _atomic_write_json(self.state_path, self._state)

    # --------------------------------------------------------- accessors
    @property
    def topic(self) -> str:
        return self._state.get("topic", "")

    @property
    def niche(self) -> str:
        return self._state.get("niche", "")

    @property
    def status(self) -> str:
        return self._state.get("status", "queued")

    @property
    def state(self) -> dict:
        return self._state

    def stage(self, stage: str) -> dict:
        return self._state["stages"][stage]

    def set_status(self, status: str) -> None:
        if status not in PROJECT_STATUSES:
            raise ValueError(f"unknown project status {status!r}")
        self._state["status"] = status
        self.event("status", {"value": status})

    def event(self, kind: str, payload: dict | None = None) -> None:
        self._state.setdefault("events", []).append(
            {"kind": kind, "at": utc_now(), "payload": payload or {}})

    # ------------------------------------------------------ stage updates
    def start_stage(self, stage: str, agent: str) -> None:
        record = self.stage(stage)
        record.update({"status": "running", "agent": agent,
                       "started_at": utc_now(), "summary": "", "errors": []})
        record["attempts"] = int(record.get("attempts", 0)) + 1
        self.event("stage_started", {"stage": stage, "agent": agent,
                                     "attempt": record["attempts"]})

    def reset_stage(self, stage: str, reason: str = "") -> None:
        """Re-arm a finished stage for a revision/rework task.

        Deliberately explicit and RECORDED: an agent never silently rewrites
        another agent's work, so a reset always leaves an event behind and
        clears that stage's blockers only.
        """
        record = self.stage(stage)
        previous = record.get("status")
        record.update({"status": "pending", "summary": "", "errors": [],
                       "rerun_reason": reason, "finished_at": ""})
        self.clear_blockers(stage)
        self.event("stage_reset", {"stage": stage, "from": previous,
                                   "reason": reason})
        self.save()

    def finish_stage(self, stage: str, status: str, summary: str = "",
                     errors: list | None = None) -> None:
        if status not in STAGE_STATUSES:
            raise ValueError(f"unknown stage status {status!r}")
        record = self.stage(stage)
        record.update({"status": status, "summary": summary,
                       "finished_at": utc_now()})
        if status in ("done", "skipped"):
            # A recovered stage is not a failed stage: its old errors stay in
            # the append-only event log, not on the stage row.
            record["errors"] = []
        elif errors:
            record.setdefault("errors", []).extend(errors)
        self.event("stage_finished", {"stage": stage, "status": status,
                                      "summary": summary})

    def add_blocker(self, stage: str, reason: str, *, claim_ids: list | None = None) -> None:
        blocker = {"stage": stage, "reason": reason, "at": utc_now(),
                   "claim_ids": list(claim_ids or [])}
        self._state.setdefault("blockers", []).append(blocker)
        self.event("blocker", blocker)

    def clear_blockers(self, stage: str | None = None) -> None:
        if stage is None:
            cleared = self._state.get("blockers", [])
            self._state["blockers"] = []
        else:
            kept = [b for b in self._state.get("blockers", []) if b["stage"] != stage]
            cleared = [b for b in self._state.get("blockers", []) if b["stage"] == stage]
            self._state["blockers"] = kept
        if cleared:
            self.event("blockers_cleared", {"count": len(cleared)})

    def add_artifact(self, name: str, path: str) -> None:
        self._state.setdefault("artifacts", {})[name] = path
        self.event("artifact", {"name": name, "path": path})

    def artifact(self, name: str) -> str:
        return self._state.get("artifacts", {}).get(name, "")

    def add_approval(self, approval: dict) -> None:
        self._state.setdefault("approvals", []).append(approval)
        self.event("approval", approval)

    def approvals(self) -> list[dict]:
        return list(self._state.get("approvals", []))

    # ------------------------------------------------------------ ledger
    def ledger(self) -> EvidenceLedger:
        return EvidenceLedger(self.ledger_path)

    def save_ledger(self, ledger: EvidenceLedger) -> None:
        ledger.save()

    # ----------------------------------------------------------- context
    def context(self) -> dict:
        if os.path.exists(self.context_path):
            try:
                with open(self.context_path, encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                pass
        return make_context(self.id, self.topic, self.niche,
                            self._state.get("config") or {})

    def set_topic(self, topic: str) -> None:
        """Set the topic once (selection/--pick), keeping context in step."""
        topic = (topic or "").strip()
        if not topic:
            return
        self._state["topic"] = topic
        self.update_context(topic=topic)
        self.save()

    def update_context(self, **changes) -> dict:
        context = self.context()
        for key, value in changes.items():
            context[key] = value
        _atomic_write_json(self.context_path, context)
        return context

    def merge_context_list(self, key: str, items: list, *, dedupe_key=None) -> dict:
        """Append to a context list, de-duplicating when requested.

        Attribution survives: items are never replaced by later stages,
        only appended, so a source used by research is still visible after
        the script stage.
        """
        context = self.context()
        current = list(context.get(key) or [])
        seen = set()
        if dedupe_key:
            seen = {dedupe_key(item) for item in current}
        for item in items:
            marker = dedupe_key(item) if dedupe_key else None
            if dedupe_key and marker in seen:
                continue
            if dedupe_key:
                seen.add(marker)
            current.append(item)
        context[key] = current
        _atomic_write_json(self.context_path, context)
        return context

    # --------------------------------------------------------- rendering
    @property
    def progress(self) -> float:
        """Share of THIS workflow's stages finished (not all 15 known stages)."""
        stages = self._state.get("stages", {})
        if not stages:
            return 0.0
        try:
            from src.orchestrator import registry
            names = registry.workflow(self._state.get("workflow", "documentary")).stages
        except Exception:  # noqa: BLE001
            names = tuple(stages)
        scoped = [stages[name] for name in names if name in stages] or list(stages.values())
        done = sum(1 for s in scoped if s.get("status") in ("done", "skipped"))
        return round(done / len(scoped), 3)

    def snapshot(self) -> dict:
        """Everything the dashboard needs, in one JSON-able dict."""
        state = self._state
        stage_rows = []
        workflow = state.get("workflow", "documentary")
        try:
            from src.orchestrator import registry
            workflow_stages = set(registry.workflow(workflow).stages)
        except Exception:  # noqa: BLE001 - a broken registry must not break status
            workflow_stages = set(STAGES)
        for stage in STAGES:
            record = state["stages"].get(stage, {})
            in_workflow = stage in workflow_stages
            stage_rows.append({
                "id": stage,
                "label": STAGE_LABELS.get(stage, stage),
                "in_workflow": in_workflow,
                "status": record.get("status", "pending") if in_workflow
                else "not_in_workflow",
                "agent": record.get("agent", ""),
                "attempts": record.get("attempts", 0),
                "summary": record.get("summary", ""),
                "started_at": record.get("started_at", ""),
                "finished_at": record.get("finished_at", ""),
                "errors": record.get("errors", []),
            })
        ledger_stats = {}
        try:
            ledger_stats = EvidenceLedger(self.ledger_path).stats()
        except Exception:
            ledger_stats = {}
        publish = state.get("publish") or {}
        return {
            "id": self.id,
            "topic": self.topic,
            "niche": self.niche,
            "workflow": state.get("workflow", "documentary"),
            "selection": state.get("selection") or {},
            "status": self.status,
            "progress": self.progress,
            "created_at": state.get("created_at", ""),
            "updated_at": state.get("updated_at", ""),
            "stages": stage_rows,
            "retries": state.get("retries", 0),
            "blockers": state.get("blockers", []),
            "approvals": state.get("approvals", []),
            "artifacts": state.get("artifacts", {}),
            "ledger": ledger_stats,
            "publish": {"mode": publish.get("mode", "dry_run"),
                        "public": bool(publish.get("public")),
                        "upload_enabled": bool(publish.get("upload_enabled")),
                        "unlisted_default": True},
            "errors": [{"stage": stage, "message": e.get("message", ""),
                        "code": e.get("code", ""), "recoverable": e.get("recoverable")}
                       for stage in STAGES
                       for e in state["stages"].get(stage, {}).get("errors", [])][-10:],
        }


def _new_project_id(topic: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{slugify(topic)}"


def list_projects(root: str = ROOT) -> list[dict]:
    """Summaries of every production on disk, newest first."""
    if not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name, "project.json")
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            continue
        stages = state.get("stages", {})
        try:
            from src.orchestrator import registry
            names = registry.workflow(state.get("workflow", "documentary")).stages
        except Exception:  # noqa: BLE001
            names = tuple(stages)
        scoped = [stages[n] for n in names if n in stages] or list(stages.values())
        done = sum(1 for s in scoped if s.get("status") in ("done", "skipped"))
        out.append({
            "id": state.get("id", name),
            "topic": state.get("topic", ""),
            "niche": state.get("niche", ""),
            "workflow": state.get("workflow", "documentary"),
            "status": state.get("status", "queued"),
            "created_at": state.get("created_at", ""),
            "updated_at": state.get("updated_at", ""),
            "progress": round(done / len(scoped), 3) if scoped else 0.0,
        })
    return sorted(out, key=lambda p: p.get("updated_at", ""), reverse=True)


def active_projects(root: str = ROOT) -> list[dict]:
    return [p for p in list_projects(root)
            if p["status"] in ("running", "paused", "awaiting_human")]
