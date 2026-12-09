"""Dashboard state builders: one truth for the web panel and the CLI view.

`build_state()` assembles everything the control panel shows — active
agents and their current assignments, research progress, evidence approval
status, script status, visual/render progress, QC results, failed tasks and
completed documentaries — from the same durable project files the
orchestrator writes. `render_text()` is the terminal equivalent, so the
system is usable with no browser and no extra dependency.
"""

from __future__ import annotations

from src.orchestrator.agents.base import agent_label
from src.orchestrator.contracts import STAGES
from src.orchestrator.project import ROOT, list_projects
from src.orchestrator.stages import STAGE_SPECS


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
