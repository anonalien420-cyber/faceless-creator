"""Dashboard state builders: one truth for the web panel and the CLI view.

`build_state()` assembles everything the control panel shows — active
agents and their current assignments, research progress, evidence approval
status, script status, visual/render progress, QC results, failed tasks and
completed documentaries — from the same durable project files the
orchestrator writes. `render_text()` is the terminal equivalent, so the
system is usable with no browser and no extra dependency.
"""

from __future__ import annotations

from src.orchestrator import departments
from src.orchestrator.agents.base import agent_label
from src.orchestrator.contracts import STAGES
from src.orchestrator.project import ROOT, list_projects
from src.orchestrator.stages import STAGE_SPECS
from src.orchestrator.tasks import TaskStore


def _agent_rows(project) -> list[dict]:
    snapshot = project.snapshot()
    spec_owner_stages: dict[str, list[str]] = {}
    for stage_id, stage_spec in STAGE_SPECS.items():
        spec_owner_stages.setdefault(stage_spec.agent, []).append(stage_id)
    stage_rows = {row["id"]: row for row in snapshot["stages"]}
    rows = []
    seen = set()
    for stage in [s for s in STAGES if stage_rows[s].get("in_workflow", True)]:
        spec = STAGE_SPECS[stage]
        name = spec.agent
        if name == "master_orchestrator":
            continue
        # An agent with more than one stage (the Evidence Auditor's two review
        # passes) gets one row per pass, so a human can see which pass is open.
        key = (name, stage) if len(spec_owner_stages.get(name, ())) > 1 else name
        if key in seen:
            continue
        seen.add(key)
        row = stage_rows[stage]
        status = {"running": "working", "done": "done", "pending": "idle",
                  "needs_human": "blocked", "failed": "failed",
                  "skipped": "idle"}.get(row["status"], "idle")
        rows.append({
            "name": name,
            "label": (agent_label(name)
                      + (" (script review)" if stage == "script_review" else "")),
            "stage": stage,
            "stage_label": spec.label, "role": spec.description,
            "status": status, "assignment": row["summary"] if status == "working" else "",
            "last_summary": row["summary"], "attempts": row["attempts"],
        })
    rows.append({"name": "master_orchestrator",
                 "label": "Executive Orchestrator", "stage": "",
                 "stage_label": "Coordination",
                 "role": "Assigns stages, retries recoverable failures, holds "
                         "human gates, never fabricates completion.",
                 "status": ("working" if project.status == "running" else
                            "blocked" if project.status in ("awaiting_human", "paused")
                            else "done" if project.status in ("completed", "done")
                            else "idle"),
                 "assignment": project.status, "last_summary": "", "attempts": 0})
    return rows


def _department_rows(project) -> list[dict]:
    """Five departments with their staffed agents and live availability."""
    store = TaskStore(project.dir)
    staffed = departments.roster()
    availability = store.availability([row["name"] for row in staffed
                                       if row["registered"]])
    rows = []
    for key, dept in departments.DEPARTMENTS.items():
        members = []
        for member in staffed:
            if member["department"] != key:
                continue
            stage_rows = [t for t in store.all() if t.get("agent") == member["name"]]
            members.append({
                "name": member["name"], "label": member["label"],
                "lead": member["lead"], "registered": member["registered"],
                "reports_to": member["reports_to"],
                "availability": availability.get(member["name"], {}),
                "tasks": len(stage_rows),
                "completed": len([t for t in stage_rows
                                  if t.get("status") == "completed"]),
                "failed": len([t for t in stage_rows
                               if t.get("status") == "failed"]),
            })
        rows.append({"id": key, "label": dept["label"],
                     "purpose": dept["purpose"], "lead": dept["lead"],
                     "members": members})
    return rows


def _communication_history(project, limit: int = 40) -> list[dict]:
    """The agent message log, newest last, with sender and recipient."""
    out = []
    for message in project.bus.recent(limit=limit):
        payload = message.get("payload") or {}
        task = payload.get("task") if isinstance(payload.get("task"), dict) else {}
        out.append({
            "at": message.get("at") or message.get("at_utc") or "",
            "kind": message.get("kind", ""),
            "sender": message.get("agent", "orchestrator"),
            "recipient": (task.get("recipient") or payload.get("to")
                          or task.get("agent") or ""),
            "stage": message.get("stage", ""),
            "task_id": task.get("id") or payload.get("task_id", ""),
            "summary": (payload.get("summary") or payload.get("reason")
                        or payload.get("instructions") or payload.get("note")
                        or payload.get("event") or ""),
        })
    return out


def _task_view(project) -> dict:
    """Persistent task tracking: history, dependencies, load, failures."""
    store = TaskStore(project.dir)
    agents = sorted({t.get("agent", "") for t in store.all() if t.get("agent")})
    tasks = [{k: t.get(k) for k in ("id", "stage", "sender", "agent",
                                    "instructions", "expected_output",
                                    "priority", "status", "depends_on",
                                    "output_valid", "created_at",
                                    "updated_at")}
             for t in store.all()]
    return {
        "summary": store.summary(),
        "tasks": tasks,
        "dependencies": store.dependencies(),
        "availability": store.availability(agents),
        "blocked": [{"id": t["id"], "stage": t.get("stage", ""),
                     "agent": t.get("agent", ""),
                     "depends_on": t.get("depends_on") or []}
                    for t in store.blocked_tasks()],
        "failed": [{"id": t["id"], "stage": t.get("stage", ""),
                    "agent": t.get("agent", ""),
                    "summary": (t.get("result") or {}).get("summary", "")}
                   for t in store.failed()],
    }


def _ledger_view(project) -> dict:
    ledger = project.ledger()
    stats = ledger.stats()
    return {
        **stats,
        "claims": [{"id": c["id"], "tier": c["tier"], "status": c["status"],
                    "text": c["text"], "source": c.get("source")}
                   for c in ledger.claims],
        "markdown": ledger.render_markdown(),
    }


def build_state(project, *, all_projects: list | None = None,
                worker_alive: bool = False) -> dict:
    snapshot = project.snapshot()
    context = project.context()
    qc = context.get("qc") or {}
    state = dict(snapshot)
    state.update({
        "simulated": bool(context.get("simulated")) or _is_simulated(project),
        "agents": _agent_rows(project),
        "departments": _department_rows(project),
        "task_store": _task_view(project),
        "messages": _communication_history(project),
        "unassigned_agents": departments.unassigned_agents(),
        "human_approvals": _human_approvals(project),
        "ledger": {k: v for k, v in _ledger_view(project).items()
                   if k != "markdown"},
        "ledger_markdown": _ledger_view(project)["markdown"],
        "qc_passed": bool(qc.get("passed")),
        "qc_failed": (qc.get("qc") or {}).get("failed") or [],
        "selection": project.state.get("selection") or {},
        "shortlist": project.context().get("shortlist") or [],
        "seeds": project.context().get("seeds") or [],
        "research_report": (project.context().get("research_report") or {}).get(
            "stats") or {},
        "script": {
            "status": project.stage("script").get("status", "pending"),
            "word_count": (context.get("script") or {}).get("word_count", 0),
            "style": (context.get("script") or {}).get("style", ""),
            "scenes": len(context.get("scenes") or []),
        },
        "research": {
            "status": project.stage("research").get("status", "pending"),
            "facts": len(context.get("facts") or []),
            "sources": len(context.get("sources") or []),
            "provider": context.get("research_provider", ""),
        },
        "visuals": {
            "status": project.stage("visuals").get("status", "pending"),
            "assets": len((context.get("visuals") or {}).get("assets") or []),
            "disclosure_required": bool(
                (context.get("visuals") or {}).get("disclosure_required")),
        },
        "render": {
            "status": project.stage("edit_sound").get("status", "pending"),
            "video": (context.get("videos") or {}).get("video", ""),
        },
        "packaging": {
            "status": project.stage("packaging").get("status", "pending"),
            "title": (context.get("packaging") or {}).get("title", ""),
            "thumbnails": len((context.get("packaging") or {}).get("thumbnails") or []),
        },
        "publish": context.get("publish") or snapshot.get("publish"),
        "completed": [p for p in (all_projects if all_projects is not None
                                  else list_projects()) if p["status"] == "completed"],
    })
    return state


def _human_approvals(project) -> list[dict]:
    """Everything currently waiting on a person, in one list."""
    waiting = []
    for blocker in project.state.get("blockers") or []:
        waiting.append({"kind": "blocker", "stage": blocker.get("stage", ""),
                        "reason": blocker.get("reason", "")})
    for claim in project.ledger().open_gates():
        waiting.append({"kind": "claim", "stage": "evidence",
                        "reason": f"{claim['id']} [{claim['tier']}] "
                                  f"{claim['text'][:90]}"})
    selection = project.state.get("selection") or {}
    if (selection.get("mode") == "auto" and selection.get("topic")
            and not selection.get("confirmed")):
        waiting.append({"kind": "topic", "stage": "trend_scout",
                        "reason": f"confirm topic {selection.get('topic')!r}"})
    return waiting


def _is_simulated(project) -> bool:
    try:
        return bool(project.context().get("simulated"))
    except Exception:
        return False


def render_text(project, width: int = 78) -> str:
    """Plain-terminal control panel (no browser, no dependency)."""
    state = build_state(project)
    line = "─" * width
    out = [line, f"DEEP SCAN — {state['topic']}", line,
           f"status={state['status']}  progress={int(state['progress'] * 100)}%"
           f"  retries={state['retries']}"
           + ("   ⚠ SIMULATED (never publishable)" if state["simulated"] else ""), ""]
    out.append("STAGES")
    for index, row in enumerate(state["stages"], start=1):
        mark = {"done": "✓", "running": "▶", "pending": "·", "failed": "✗",
                "needs_human": "!", "skipped": "-", "cancelled": "x"}.get(
                    row["status"], "?")
        out.append(f" {mark} {index:2d}. {row['label']:<24} {row['status']:<11} "
                   f"{row['summary'][:34]}")
    out += ["", "AGENTS"]
    for agent in state["agents"]:
        out.append(f"  {agent['label']:<32} {agent['status']:<8} "
                   f"{agent['last_summary'][:30]}")
    out += ["", "DEPARTMENTS"]
    for dept in state["departments"]:
        staff = ", ".join(f"{m['label']}"
                          + ("" if m["registered"] else " (unregistered)")
                          for m in dept["members"]) or "—"
        out.append(f"  {dept['label']:<31} {staff[:44]}")
    if state["unassigned_agents"]:
        out.append("  unassigned: " + ", ".join(state["unassigned_agents"]))
    task_store = state["task_store"]["summary"]
    out += ["", "TASKS",
            f"  total={task_store['total']} active={task_store['active']}"
            f" completed={task_store['completed']} failed={task_store['failed']}"
            f" awaiting_dependency={task_store['awaiting_dependency']}"]
    for task in state["task_store"]["tasks"][-6:]:
        out.append(f"  {task['stage']:<14} {task['status']:<10} "
                   f"{task['sender'][:16]} -> {task['agent'][:18]:<18} "
                   f"{task['priority']}")
    if state["task_store"]["failed"]:
        out += ["", "RETURNED / FAILED TASKS"]
        for row in state["task_store"]["failed"][-4:]:
            out.append(f"  ✗ {row['stage']}: {row['summary'][:50]}")
    if state["messages"]:
        out += ["", "COLLABORATION (recent)"]
        for msg in state["messages"][-6:]:
            out.append(f"  {msg['kind']:<9} {msg['sender'][:16]:<16} -> "
                       f"{msg['recipient'][:18]:<18} {msg['summary'][:24]}")
    if state["human_approvals"]:
        out += ["", "HUMAN APPROVAL REQUIRED"]
        for item in state["human_approvals"]:
            out.append(f"  ! {item['stage']}: {item['reason'][:52]}")
    ledger = state["ledger"]
    out += ["", "EVIDENCE",
            f"  claims={ledger.get('total', 0)} KNOWN={ledger.get('by_tier', {}).get('KNOWN', 0)}"
            f" DEBATED={ledger.get('by_tier', {}).get('DEBATED', 0)}"
            f" UNKNOWN={ledger.get('by_tier', {}).get('UNKNOWN', 0)}"
            f" pending_approval={ledger.get('pending_approval', 0)}"
            f" untraceable={ledger.get('untraceable', 0)}"]
    pending = [c for c in ledger.get("claims", [])
               if c["status"] == "needs_review" and c["tier"] != "KNOWN"]
    for claim in pending:
        out.append(f"  ! {claim['id']} [{claim['tier']}] {claim['text'][:52]}")
    failures = [(row["label"], e) for row in state["stages"]
                for e in row.get("errors") or []]
    if failures:
        out += ["", "FAILED TASKS"]
        for label, error in failures[-6:]:
            message = error.get("message", str(error)) if isinstance(error, dict) else error
            out.append(f"  ✗ {label}: {message[:56]}")
    if state["completed"]:
        out += ["", "COMPLETED"]
        for done in state["completed"][:5]:
            out.append(f"  ✓ {done['topic'][:50]} ({done['id']})")
    out.append(line)
    return "\n".join(out)


def find_project(project_id: str = "", root: str = ROOT):
    """Resolve a project id, or the most recently updated one."""
    from src.orchestrator.project import Project
    if project_id:
        return Project.load(project_id, root=root)
    projects = list_projects(root)
    if not projects:
        raise FileNotFoundError(
            f"no orchestrator projects in {root!r} — start one with "
            "`faceless deepscan start --topic ...`")
    return Project.load(projects[0]["id"], root=root)
