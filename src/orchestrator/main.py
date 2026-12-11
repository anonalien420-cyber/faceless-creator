"""`faceless deepscan` — command surface for the master orchestrator.

Commands
    doctor                     capability + readiness report
    discover [--topic T|--pick N] [--search TERM ...] [--cycle N] [--report]
                               Phase 1: Trend Scout ranks topics (0-100), then
                               the Research Agent investigates the selection and
                               writes a sourced report. [--simulate] for offline.
    start --topic ...          start a production (real adapters by default)
          [--simulate]         run the labelled simulation harness instead
          [--auto-approve-claims]  approve only *labelled EXAMPLE* claims (sim only)
          [--stop-after STAGE] [--max-stages N]
    sim --topic ...            shorthand for start --simulate
    status [--project ID]      terminal control panel (and JSON with --json)
    resume | pause | cancel    durable control commands
    approve --claim ID [--decision approved] [--project ID] [--all]
    approve-production         the final human gate (never uploads)
    topics [--search TERM] [--cycle N]
                               Topic Hunter: run discovery cycles and/or search
                               the persistent topic database
    list                       all productions
    dashboard [--port 8787]    web control panel (0.0.0.0, stdlib only)
    tick                       advance every running production by one stage

Everything is $0: no paid service is required by any command.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from src.orchestrator.dashboard import find_project, render_text
from src.orchestrator.orchestrator import MasterOrchestrator, _Paused, default_adapters
from src.orchestrator.project import ROOT, Project, list_projects


def _adapters(project: Project, simulate: bool | None = None):
    if simulate is None:
        simulate = bool(project.context().get("simulated"))
    return default_adapters(project, simulate=simulate)


def _orchestrator(project_id: str = "", root: str = ROOT) -> MasterOrchestrator:
    project = find_project(project_id, root=root)
    return MasterOrchestrator(project, adapters=_adapters(project), root=root,
                              workflow=project.state.get("workflow", "documentary"))


def cmd_doctor(args) -> int:
    from src.orchestrator.adapters import RealAdapters
    project = None
    if args.project:
        project = find_project(args.project, root=args.root)
    else:
        projects = list_projects(args.root)
        if projects:
            project = Project.load(projects[0]["id"], root=args.root)
    adapters = RealAdapters(project=project)
    report = adapters.capability_report()
    print("Deep Scan orchestrator readiness\n")
    labels = {
        "ffmpeg": ("ffmpeg + ffprobe", True),
        "kokoro_locked_narrator": ("Kokoro bm_george (locked narrator)", True),
        "research_module": ("free research (Wikipedia/Wikidata)", True),
        "thumbnail_pillow": ("Pillow thumbnails", False),
        "yaml": ("PyYAML config", False),
        "edge_tts_optional": ("edge-tts (optional/free tier)", False),
    }
    missing_required = []
    for key, (label, required) in labels.items():
        ok = report.get(key)
        print(f"  [{'OK' if ok else '--'}] {label}"
              + ("" if ok else f" — {adapters.hints.get(key, '')}"))
        if required and not ok:
            missing_required.append(label)
    agents = build_agent_list()
    print("\nAgents registered:")
    for agent in agents:
        print(f"  · {agent['label']:<32} stages: {', '.join(agent['stages'])}")
    if missing_required:
        print("\nRequired for a REAL production: " + ", ".join(missing_required))
        print("Simulation (`faceless deepscan sim --topic ...`) works without "
              "them and is labelled as simulated.")
    return 0


def build_agent_list() -> list[dict]:
    from src.orchestrator.agents import SPECIALIZED_AGENTS
    rows = []
    for cls in SPECIALIZED_AGENTS:
        inst = cls()
        rows.append({"name": inst.name, "label": inst.role,
                     "stages": list(inst.stages)})
    rows.append({"name": "master_orchestrator", "label": "Executive Orchestrator",
                 "stages": ["intake", "publish_prep"]})
    return rows


def cmd_start(args) -> int:
    topic = (args.topic or "").strip()
    if not topic:
        print("error: --topic is required", file=sys.stderr)
        return 2
    simulate = bool(getattr(args, "simulate", False))
    config = {}
    try:
        from src.config import load_config
        config = load_config(getattr(args, "config", "config.yaml") or "config.yaml")
        config["_config_path"] = getattr(args, "config", "config.yaml") or "config.yaml"
        if args.format:
            config["sim_format"] = args.format
    except Exception as exc:  # noqa: BLE001 - config is optional for a dry start
        print(f"warning: could not load config ({exc}) — using defaults")
    workflow = getattr(args, "workflow", "") or "documentary"
    project = Project.create(topic, niche=args.niche, config=config,
                             root=args.root, project_id=args.project_id,
                             workflow=workflow)
    project.update_context(simulated=simulate)
    adapters = default_adapters(project, simulate=simulate)
    orchestrator = MasterOrchestrator(project, adapters=adapters, root=args.root,
                                      workflow=workflow)
    orchestrator.request_resume("cli start")
    print(f"Project {project.id} created "
          f"({'SIMULATED' if simulate else 'real'} adapters) → {project.dir}")
    if args.auto_approve_claims:
        if not simulate:
            print("error: --auto-approve-claims only works on simulated runs; "
                  "real evidence decisions are human-only.", file=sys.stderr)
            return 2
    snapshot = _advance(orchestrator, args, project, simulate=simulate,
                        auto_approve=args.auto_approve_claims)
    _print_status(project, snapshot)
    return 0 if snapshot.get("status") not in ("failed", "cancelled") else 1


def _load_config(args) -> dict:
    config = {}
    try:
        from src.config import load_config
        config = load_config(getattr(args, "config", "config.yaml") or "config.yaml")
        config["_config_path"] = getattr(args, "config", "config.yaml") or "config.yaml"
        if getattr(args, "format", ""):
            config["sim_format"] = args.format
    except Exception as exc:  # noqa: BLE001 - config is optional
        print(f"warning: could not load config ({exc}) — using defaults")
    if getattr(args, "simulate", False):
        config["research_providers"] = []  # offline: no external HTTP at all
    return config


def _selection(value: str) -> dict:
    """Parse `--pick` into a selection dict ('auto', '2' or 'direct')."""
    text = (value or "auto").strip()
    if text.isdigit():
        return {"mode": "manual", "rank": int(text)}
    if text.startswith("topic:"):
        return {"mode": "direct", "topic": text.split(":", 1)[1].strip()}
    return {"mode": "auto"}


def cmd_discover(args) -> int:
    """Phase 1: Trend Scout -> Research Agent, end to end.

    First run: `--topic`, `--pick N` (choose shortlist rank N) or nothing (the
    scout proposes; a human picks). Re-running with `--project` resumes where
    the run stopped, so a topic picked after a `needs_human` continues the same
    project instead of starting a new one.
    """
    topic = (args.topic or "").strip()
    simulate = bool(args.simulate)
    pick = _selection(args.pick)
    if pick["mode"] == "direct":
        topic = topic or pick.get("topic", "")
    config = _load_config(args)
    if args.manual:
        config["manual_candidates"] = [
            {"title": item, "topic": item, "source": "manual_search",
             "verified": True, "url": "", "niche": args.niche or "history"}
            for item in args.manual]
    if args.search:
        config["topic_hunter_search"] = list(args.search)
    if args.manual:
        # A manually supplied candidate is a human request: always evaluated.
        config["topic_hunter_search"] = list(
            config.get("topic_hunter_search") or []) + list(args.manual)
    adapters = None
    if args.project_id and os.path.exists(
            Project(args.project_id, root=args.root).state_path):
        project = Project.load(args.project_id, root=args.root)
        if topic and project.topic and project.topic != topic:
            print(f"error: project {project.id} already investigates "
                  f"{project.topic!r}; start a new project for a new topic",
                  file=sys.stderr)
            return 2
        print(f"Project {project.id} resumed (workflow {project.state.get('workflow')})"
              f" → {project.dir}")
    else:
        if pick["mode"] == "manual":
            candidates = config.get("manual_candidates") or []
            index = pick["rank"] - 1
            if index < 0 or index >= len(candidates):
                print(f"error: --pick {pick['rank']} is out of range "
                      f"(1..{len(candidates)})", file=sys.stderr)
                return 2
            topic = topic or candidates[index]["topic"]
        project = Project.create(topic, niche=args.niche, config=config,
                                 root=args.root, project_id=args.project_id,
                                 workflow="discovery")
        print(f"Project {project.id} created ({'SIMULATED' if simulate else 'real'} "
              f"adapters, workflow discovery) → {project.dir}")
    project.update_context(simulated=simulate)
    adapters = default_adapters(project, simulate=simulate)
    orchestrator = MasterOrchestrator(project, adapters=adapters, root=args.root,
                                      workflow=project.state.get("workflow",
                                                                 "discovery"))
    if topic:
        orchestrator.select_topic(topic)
    elif pick["mode"] == "manual":
        orchestrator.select_topic(pick["topic"])
        project.state["selection"] = dict(pick, reason=f"human picked rank "
                                         f"{pick['rank']}")
        project.save()
    orchestrator.request_resume("discovery run")
    cycles = max(1, int(args.cycle or 1))
    for _index in range(cycles):
        try:
            snapshot = orchestrator.start(stop_after=args.stop_after or None,
                                          max_stages=args.max_stages)
        except _Paused:
            snapshot = project.snapshot()
        project = Project.load(project.id, root=args.root)
        snapshot = orchestrator.finalize()
        if _index + 1 < cycles:
            # A later cycle is a NEW discovery cycle: re-open the Hunter stage,
            # but never re-run research/evidence (that work belongs to the
            # chosen topic and stays gated until a human decides).
            project.stage("trend_scout").update(
                {"status": "pending", "attempts": 0, "errors": [], "summary": ""})
            project.set_status("running")
            project.save()
        if snapshot.get("status") in ("failed", "cancelled"):
            break
    _print_discovery_footer(project, snapshot, orchestrator, args)
    return 1 if snapshot.get("status") in ("failed", "cancelled") else 0


def cmd_topics(args) -> int:
    """Run Topic Hunter cycles and/or search the persistent topic database."""
    from src.orchestrator.agents.topic_hunter.database import TopicDatabase
    root = args.root
    search = list(args.search or [])
    if not args.project and not search and not args.cycle:
        print("usage: faceless deepscan topics --search TERM [--project ID] "
              "[--cycle N]", file=sys.stderr)
        return 2
    project = None
    if args.project:
        project = Project.load(args.project, root=root)
    elif search:
        summaries = [s for s in list_projects(root) if s.get("workflow") == "discovery"]
        if summaries:
            project = Project.load(summaries[0]["id"], root=root)
    if project is None:
        topic = (args.topic or "").strip()
        config = _load_config(args)
        if args.search:
            config["topic_hunter_search"] = search
        project = Project.create(topic, niche=args.niche, config=config, root=root,
                                 project_id=args.project_id, workflow="discovery")
        print(f"Project {project.id} created for topic discovery → {project.dir}")
    db = TopicDatabase(os.path.join(project.dir, "topic_database.json"))
    if search:
        for term in search:
            hits = db.search(term, limit=10)
            print(f"\nmanual search {term!r}: {len(hits)} match(es)")
            for hit in hits:
                print(f"  · {hit['topic']} — score {hit['best_score']}, "
                      f"status {hit['status']}, seen {hit['times_seen']}×")
        if not args.cycle:
            print(f"\ndatabase: {db.stats()}")
            return 0
    cycles = max(1, int(args.cycle or 1))
    for index in range(cycles):
        adapters = default_adapters(project, simulate=bool(args.simulate))
        orchestrator = MasterOrchestrator(project, adapters=adapters, root=root,
                                          workflow="discovery")
        orchestrator.request_resume(f"topic cycle {index + 1}")
        try:
            orchestrator.start(stop_after="trend_scout")
        except _Paused:
            pass
        shortlist = project.context().get("shortlist") or []
        cycle = project.context().get("topic_hunter_cycle") or {}
        db = TopicDatabase(os.path.join(project.dir, "topic_database.json"))
        print(f"\ncycle {cycle.get('cycle', index + 1)}: "
              f"{cycle.get('candidates_evaluated', 0)} evaluated, "
              f"{cycle.get('returned', 0)} returned; database {db.stats()}")
        for rank, card in enumerate(shortlist[:10], start=1):
            print(f"  {rank:>2}. [{card.get('overall_score', 0):>5}] "
                  f"{(card.get('topic_name') or card.get('topic'))[:64]}")
        project = Project.load(project.id, root=root)
        project.stage("trend_scout").update(
            {"status": "pending", "attempts": 0, "errors": [], "summary": ""})
        project.save()
    orchestrator.finalize()
    db = TopicDatabase(os.path.join(project.dir, "topic_database.json"))
    print(f"\ndatabase: {db.stats()}")
    print(f"packet: {project.file('discovery.md')}")
    return 0


def _print_discovery_footer(project: Project, snapshot: dict,
                            orchestrator: MasterOrchestrator, args) -> None:
    print(render_text(project))
    print(f"\nstatus: {snapshot.get('status')}  project: {project.id}  "
          f"workflow: {snapshot.get('workflow')}")
    selection = snapshot.get("selection") or {}
    if selection.get("topic"):
        print(f"selected topic: {selection['topic']} "
              f"(mode: {selection.get('mode')}, reason: {selection.get('reason', '')})")
    else:
        print("selected topic: none yet — a human pick is required")
    packet = project.file("discovery.md")
    if os.path.exists(packet):
        print(f"packet: {packet}")
    report = project.file("research_report.md")
    if selection.get("topic") and os.path.exists(report):
        print(f"research report: {report}")
        if getattr(args, "report", False):
            print()
            with open(report, encoding="utf-8") as fh:
                print(fh.read())
    ledger = orchestrator._ledger()
    gates = ledger.open_gates() if ledger is not None else []
    if gates:
        print("\nClaims a human must decide (research workflow is gated, not blocked):")
        for claim in gates:
            print(f"  · [{claim['tier']}] {claim['text']}  ({claim['id']})")
        print(f"\nDecide with: faceless deepscan approve --project {project.id} "
              "--claim <id> --decision approved --resume")


def _advance(orchestrator: MasterOrchestrator, args, project: Project,
             *, simulate: bool, auto_approve: bool) -> dict:
    """Advance the production, auto-approving simulated EXAMPLE claims only."""
    stop_after = getattr(args, "stop_after", None) or None
    max_stages = getattr(args, "max_stages", None)
    while True:
        try:
            snapshot = orchestrator.start(stop_after=stop_after,
                                          max_stages=max_stages)
        except _Paused:
            snapshot = project.snapshot()
        if not auto_approve or snapshot.get("status") != "awaiting_human":
            return snapshot
        ledger = orchestrator._ledger()
        pending = [c for c in ledger.open_gates() if _is_example_claim(c)]
        if not pending:
            return snapshot
        orchestrator.approve_claims(
            [{"claim_id": c["id"], "decision": "approved",
              "note": "simulation: labelled EXAMPLE claim auto-approved"} for c in pending],
            by="simulation harness")
        orchestrator.request_resume("simulation auto-approve")
        project.set_status("running")
        project.save()
        if max_stages is not None:
            max_stages = None  # continue to completion after the gate clears
        continue


def _is_example_claim(claim: dict) -> bool:
    source = claim.get("source") or {}
    text = f"{source.get('title', '')} {source.get('url', '')}".lower()
    return "example" in text or "simulation" in text


def _print_status(project: Project, snapshot: dict) -> None:
    print()
    print(render_text(project))
    print(f"\nstatus: {snapshot.get('status')}  project: {project.id}")
    if snapshot.get("blockers"):
        print("\nBlockers needing a human:")
        for blocker in snapshot["blockers"]:
            print(f"  · [{blocker['stage']}] {blocker['reason']}")
        print("\nApprove with: faceless deepscan approve --project "
              f"{project.id} --all   (or --claim <id> --decision approve)")


def cmd_status(args) -> int:
    project = find_project(args.project, root=args.root)
    if args.json:
        from src.orchestrator.dashboard import build_state
        print(json.dumps(build_state(project, all_projects=list_projects(args.root)),
                         indent=2, default=str))
        return 0
    print(render_text(project))
    return 0


def cmd_control(args) -> int:
    orchestrator = _orchestrator(args.project, root=args.root)
    getattr(orchestrator, f"request_{args.command}")(f"cli {args.command}")
    if args.command == "resume":
        orchestrator.project.set_status("running")
        orchestrator.project.save()
        try:
            orchestrator.start()
        except _Paused:
            pass
    print(render_text(orchestrator.project))
    return 0


def cmd_approve(args) -> int:
    orchestrator = _orchestrator(args.project, root=args.root)
    ledger = orchestrator._ledger()
    if ledger is None:
        print("error: this project has no evidence ledger", file=sys.stderr)
        return 2
    targets = []
    if args.all:
        targets = [{"claim_id": c["id"], "decision": "approved",
                    "note": args.note or "approved via CLI"} for c in ledger.open_gates()]
        if orchestrator.topic_awaiting_approval():
            selection = orchestrator.confirm_topic(
                by="human (cli)", note=args.note or "topic approved via CLI")
            print(f"topic confirmed: {selection.get('topic')!r}")
        if not targets and not orchestrator.project.approvals():
            print("nothing awaiting approval")
            return 0
    elif args.claim:
        targets = [{"claim_id": args.claim, "decision": args.decision,
                    "note": args.note}]
    else:
        print("error: pass --claim <id> or --all", file=sys.stderr)
        return 2
    result = orchestrator.approve_claims(targets, by="human (cli)")
    print(f"decided {len(result['decided'])} claim(s); "
          f"{result['remaining']} still awaiting approval")
    project = orchestrator.project
    project.clear_blockers()
    if project.status in ("awaiting_human", "paused"):
        project.set_status("paused")
    project.save()
    if args.resume:
        orchestrator.request_resume("after approval")
        project.set_status("running")
        project.save()
        try:
            orchestrator.start()
        except _Paused:
            pass
    print(render_text(project))
    return 0


def cmd_approve_production(args) -> int:
    orchestrator = _orchestrator(args.project, root=args.root)
    try:
        record = orchestrator.human_approve_production(
            by="human (cli)", approve=not args.reject, note=args.note)
    except PermissionError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(record, indent=2))
    print("\nApproval recorded. This orchestrator does NOT upload. To publish, "
          "review the queue then use the existing path:\n"
          "  faceless upload --video <file> --title \"...\" --dry-run\n"
          "  (and only with UPLOAD_ENABLED=true + --upload after human sign-off)")
    return 0


def cmd_list(args) -> int:
    projects = list_projects(args.root)
    if args.json:
        print(json.dumps(projects, indent=2))
        return 0
    if not projects:
        print("no productions yet — `faceless deepscan start --topic ...`")
        return 0
    print(f"{'ID':<42} {'STATUS':<14} {'PROGRESS':>8}  TOPIC")
    for project in projects:
        print(f"{project['id']:<42} {project['status']:<14} "
              f"{int(project['progress'] * 100):>7}%  {project['topic'][:44]}")
    return 0


def cmd_dashboard(args) -> int:
    from src.orchestrator.server import DashboardServer
    server = DashboardServer(host=args.host, port=args.port, root=args.root,
                             with_worker=not args.no_worker)
    print(f"Serving the Deep Scan control panel on {server.host}:{server.port} "
          f"(root {args.root})")
    server.serve_forever()
    return 0


def cmd_tick(args) -> int:
    advanced = 0
    for summary in list_projects(args.root):
        if summary["status"] != "running":
            continue
        project = Project.load(summary["id"], root=args.root)
        orchestrator = MasterOrchestrator(project, adapters=_adapters(project),
                                          root=args.root)
        try:
            orchestrator.start(max_stages=args.max_stages)
            advanced += 1
        except _Paused:
            pass
        print(render_text(Project.load(summary["id"], root=args.root)))
    if not advanced:
        print("no running productions to advance")
    return 0

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="faceless deepscan",
        description="Deep Scan master orchestrator — multi-agent documentary "
                    "production. Nothing here uploads; publishing stays dry-run.")
    parser.add_argument("command", nargs="?",
                        choices=["doctor", "start", "sim", "discover", "topics",
                                 "status", "resume", "pause", "cancel", "approve",
                                 "approve-production", "list", "dashboard", "tick",
                                 "produce", "departments", "tasks", "revise",
                                 "rework", "feedback", "providers", "animate"],
                        help="orchestrator command")
    parser.add_argument("--project", default="", help="project id")
    parser.add_argument("--project-id", default="", help="explicit new project id")
    parser.add_argument("--topic", default="")
    parser.add_argument("--niche", default="")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--root", default=ROOT, help="project store root")
    parser.add_argument("--simulate", action="store_true",
                        help="use the labelled offline simulation harness")
    parser.add_argument("--auto-approve-claims", action="store_true",
                        help="simulation only: approve labelled EXAMPLE claims")
    parser.add_argument("--stop-after", default="", help="stop after this stage")
    parser.add_argument("--max-stages", type=int, default=None)
    parser.add_argument("--format", default="", choices=["", "short", "long"])
    parser.add_argument("--notes", default="",
                        help="revise: the Creative Director's notes")
    parser.add_argument("--findings", default="",
                        help="rework: the QC findings for the returned task")
    parser.add_argument("--stage", default="",
                        help="rework: the stage being returned")
    parser.add_argument("--metrics", default="",
                        help="feedback: JSON object of episode metrics")
    parser.add_argument("--run", action="store_true",
                        help="produce: actually start the pipeline (default is a "
                             "dry run that only shows the command)")
    parser.add_argument("--claim", default="")
    parser.add_argument("--decision", default="approved",
                        choices=["approved", "rejected", "needs_more_evidence"])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--note", default="")
    parser.add_argument("--resume", action="store_true",
                        help="resume the production after recording decisions")
    parser.add_argument("--reject", action="store_true",
                        help="reject the production at the final human gate")
    parser.add_argument("--workflow", default="", choices=["", "documentary"],
                        help="start: workflow to run (discovery has its own command)")
    parser.add_argument("--pick", default="auto",
                        help="discover: 'auto' (rank 1), a rank number, or "
                             "'topic:<text>'")
    parser.add_argument("--manual", action="append", default=[],
                        help="discover: supply a verified candidate topic "
                             "(repeatable); no live trend sources are invented")
    parser.add_argument("--cycle", type=int, default=0,
                        help="discover/topics: number of discovery cycles to run "
                             "(each cycle learns from the topic database)")
    parser.add_argument("--search", action="append", default=[],
                        help="discover/topics: manual topic search term "
                             "(repeatable)")
    parser.add_argument("--report", action="store_true",
                        help="discover: print the research report at the end")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--profile", default="documentary_animation",
                        help="animate: format profile (documentary_animation, "
                             "stickman_explainer, historical_storytelling, "
                             "educational_explainer, character_consistency)")
    parser.add_argument("--step", default="",
                        choices=["", "storyboard", "style_bible",
                                 "animation_assets", "animation_render",
                                 "visual_qa"],
                        help="animate: run a single step (default: all)")
    parser.add_argument("--approve", action="store_true",
                        help="animate: record the human acceptance of the "
                             "latest QA-passed animation run")
    parser.add_argument("--publish-prep", action="store_true",
                        help="animate: print the dry-run publish plan "
                             "(never uploads)")
    parser.add_argument("--capabilities", action="store_true",
                        help="animate: print the animation capability report")
    parser.add_argument("--narration-audio", default="",
                        help="animate: optional narration track to integrate")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--no-worker", action="store_true",
                        help="dashboard: do not auto-advance productions")
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0
    return HANDLERS[args.command](args)


def cmd_providers(args) -> int:
    """Show what each research provider can actually do RIGHT NOW.

    `disabled` and `needs_key` are honest states, not errors: the point is that
    a broken integration can never look like "no results found".
    """
    from src.orchestrator import providers
    report = providers.capability_report()
    width = max(len(name) for name in report) if report else 10
    for name in sorted(report):
        state = report[name]
        marker = {"ok": "[ok]      ", "needs_key": "[needs key]",
                  "disabled": "[disabled] "}.get(state["state"], "[?]       ")
        default = "default" if state["in_defaults"] else "not in defaults"
        line = f"{marker} {name:<{width}}  {default}"
        if state["reason"]:
            line += f"  — {state['reason']}"
        print(line)
    blocked = [n for n, s in report.items() if s["state"] != "ok"]
    print(f"\n{len(report)} provider(s); {len(blocked)} not fully usable: "
          f"{', '.join(sorted(blocked)) or 'none'}")
    return 0


def cmd_departments(args) -> int:
    from src.orchestrator import departments
    for key, dept in departments.DEPARTMENTS.items():
        print(f"{dept['label']}  (lead: {dept['lead']})")
        print(f"   {dept['purpose']}")
        for member in departments.roster():
            if member["department"] != key:
                continue
            mark = "lead" if member["lead"] else "    "
            print(f"   {mark} {member['label']:<30} reports to "
                  f"{member['reports_to']}")
        print()
    spare = departments.unassigned_agents()
    if spare:
        print("unassigned registered agents: " + ", ".join(spare))
    return 0


def cmd_tasks(args) -> int:
    orchestrator = _orchestrator(args.project, root=args.root)
    store = orchestrator.tasks()
    summary = store.summary()
    print(f"tasks: {summary['total']} total, {summary['active']} active, "
          f"{summary['completed']} completed, {summary['failed']} failed")
    print(f"awaiting a dependency: {summary['awaiting_dependency']}")
    for task in store.all():
        print(f"  {task['id']} {task['stage']:<14} {task['status']:<11} "
              f"{task['sender']} -> {task['agent']} "
              f"[{task['priority']}] deps={len(task.get('depends_on') or [])}")
    blocked = store.blocked_tasks()
    if blocked:
        print("\nblocked by a dependency:")
        for task in blocked:
            print(f"  {task['id']} {task['stage']} waits on "
                  f"{', '.join(task.get('depends_on') or [])}")
    return 0


def cmd_revise(args) -> int:
    from src.orchestrator import collaboration
    orchestrator = _orchestrator(args.project, root=args.root)
    try:
        task = collaboration.request_script_revision(
            orchestrator, args.notes, by="creative_director_agent")
    except collaboration.CollaborationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"revision queued: {task['id']} for the scriptwriter")
    print("resume the production to run it: faceless deepscan resume --project "
          f"{orchestrator.project.id}")
    return 0


def cmd_rework(args) -> int:
    from src.orchestrator import collaboration
    orchestrator = _orchestrator(args.project, root=args.root)
    try:
        task = collaboration.return_for_rework(
            orchestrator, args.stage, args.findings, by="qc_agent")
    except collaboration.CollaborationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"rework queued: {task['id']} for {task['agent']} ({task['stage']})")
    return 0


def cmd_feedback(args) -> int:
    import json as _json

    from src.orchestrator import collaboration
    try:
        metrics = _json.loads(args.metrics or "{}")
    except ValueError as exc:
        print(f"error: --metrics must be JSON ({exc})", file=sys.stderr)
        return 2
    orchestrator = _orchestrator(args.project, root=args.root)
    try:
        payload = collaboration.send_analytics_feedback(
            orchestrator, metrics, episode=args.topic)
    except collaboration.CollaborationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("analytics feedback recorded for the Topic Hunter: "
          f"{sorted(payload['metrics'])}")
    return 0


def cmd_produce(args) -> int:
    """Trigger and monitor the EXISTING pipeline (P4 — one production path)."""
    from src.orchestrator import production
    root = args.root or "."
    if args.run:
        record = production.trigger(root, config_path=args.config, dry_run=False)
        print(f"pipeline exited {record['returncode']}")
        if record.get("stderr_tail"):
            print(record["stderr_tail"][-800:])
    else:
        record = production.trigger(root, config_path=args.config)
        print("dry run — command that would run:")
        print("  " + " ".join(record["command"]))
        print(f"  (cwd {record['cwd']})")
    status = production.write_status(root)
    print(f"\nsteps recorded: {status['steps_run']} "
          f"(failed: {len(status['failed_steps'])})")
    print(f"videos on disk: {status['videos']}")
    print(f"retention: {'OK' if status['retention_ok'] else 'FAILED'}")
    for problem in status["retention_problems"]:
        print(f"  ! {problem}")
    print("status written to data/production_status.json")
    return 0 if status["retention_ok"] or not args.run else 1


def cmd_animate(args) -> int:
    """Run the additive Animation Department pipeline for one project.

    Offline by default: storyboard -> style bible -> assets -> render ->
    visual QA, all recorded in the shared TaskStore. A passing run lands in
    the existing human review queue; publishing stays a dry-run plan.
    """
    from src.animation.capabilities import capability_summary
    from src.animation.pipeline import (
        ANIMATION_STAGES,
        AnimationInputError,
        AnimationPipeline,
    )

    project = None
    try:
        project = find_project(args.project, root=args.root)
    except FileNotFoundError:
        if not args.capabilities:
            print("error: no project found — start one with "
                  "`faceless deepscan start --topic ...` first",
                  file=sys.stderr)
            return 2
    if args.capabilities:
        adapters = _adapters(project) if project is not None else None
        print(capability_summary(adapters))
        return 0
    if project is None:
        return 2

    adapters = _adapters(project)
    try:
        pipeline = AnimationPipeline(
            project, format_profile=args.profile,
            output_format=args.format or "", adapters=adapters,
            root=args.root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.approve:
        try:
            accepted = pipeline.approve(by="human",
                                        note=args.note or "cli approve")
        except AnimationInputError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"accepted: {accepted['run_dir']}")
        print(f"  video sha256 {accepted['video_sha256'][:16]}…")
        print("  upload remains disabled (UPLOAD_ENABLED unset); publish "
              "with `animate --publish-prep` to see the dry-run plan")
        return 0

    if args.publish_prep:
        plan = pipeline.publish_plan()
        print(json.dumps(plan, indent=2))
        return 0

    steps = (args.step,) if args.step else ANIMATION_STAGES
    try:
        report = pipeline.run(
            steps=steps,
            narration_audio=args.narration_audio or None)
    except AnimationInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"animation run: {report['run_dir']}")
    for stage, outputs in report["steps"].items():
        print(f"  {stage:<18} {outputs.get('summary', '')}")
    qa = report.get("qa")
    if qa:
        print(f"  QA: {qa['overall']} "
              f"({len(qa['checks']) - len(qa['failed'])}/{len(qa['checks'])} "
              "checks)")
        for warning in qa.get("warnings") or []:
            print(f"    warning [{warning['check']}]: {warning['detail']}")
        for failed in qa.get("failed") or []:
            print(f"    FAILED: {failed}")
    blockers = [b for b in (project.state.get("blockers") or [])
                if b.get("stage") == "visual_qa"]
    for blocker in blockers:
        print(f"  human review: {blocker.get('reason', '')[:120]}")
    if qa and qa["overall"] != "pass":
        return 1
    return 0


def _sim_args(args):
    args.simulate = True
    args.command = "start"
    return args


HANDLERS = {
    "doctor": cmd_doctor,
    "start": cmd_start,
    "sim": lambda a: cmd_start(_sim_args(a)),
    "discover": cmd_discover,
    "topics": cmd_topics,
    "status": cmd_status,
    "resume": cmd_control,
    "pause": cmd_control,
    "cancel": cmd_control,
    "approve": cmd_approve,
    "approve-production": cmd_approve_production,
    "list": cmd_list,
    "dashboard": cmd_dashboard,
    "tick": cmd_tick,
    "produce": cmd_produce,
    "departments": cmd_departments,
    "tasks": cmd_tasks,
    "revise": cmd_revise,
    "rework": cmd_rework,
    "feedback": cmd_feedback,
    "providers": cmd_providers,
    "animate": cmd_animate,
}


if __name__ == "__main__":
    raise SystemExit(main())
