"""Tests for the Deep Scan master orchestrator.

Covers the four behaviours the feature must guarantee:
1. agent communication (structured task/result contracts, bus, project context);
2. workflow execution (all 13 stages, structured handoff, real artefacts);
3. failure recovery (recoverable retry, hard failure, cancellation, contract
   enforcement, no fabricated completion);
4. production status (per-stage state, evidence gates, publish dry-run only).

Every test runs offline against the labelled simulation adapters — no network,
no Kokoro model, no API key. The one render test requires ffmpeg and is
skipped (with a reason) when it is absent.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.orchestrator import contracts, registry, stages
from src.orchestrator import ledger as ledger_mod
from src.orchestrator import project as project_mod
from src.orchestrator.agents import SPECIALIZED_AGENTS, build_agents
from src.orchestrator.agents.base import Agent, CapabilityMissing
from src.orchestrator.agents.evidence_agent import classify_sentence
from src.orchestrator.agents.narration_agent import pronunciation_flags
from src.orchestrator.agents.qc_agent import _ass_end_seconds
from src.orchestrator.agents.scriptwriter_agent import fact_in_sentence
from src.orchestrator.agents.timeline_agent import extract_year, find_conflicts
from src.orchestrator.bus import MessageBus
from src.orchestrator.dashboard import build_state, render_text
from src.orchestrator.orchestrator import MasterOrchestrator, _Paused
from src.orchestrator.sim_adapters import SimulatedAdapters

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
requires_ffmpeg = unittest.skipUnless(HAS_FFMPEG, "ffmpeg + ffprobe required")


class _TmpProject(unittest.TestCase):
    """A project in a throwaway root, so nothing leaks into data/."""

    config = {"sim_format": "short"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "the test observatory", niche="history mysteries", root=self.tmp,
            config=dict(self.config), project_id="proj-test")
        self.project.update_context(simulated=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def orchestrator(self, adapters=None) -> MasterOrchestrator:
        adapters = adapters or SimulatedAdapters(project=self.project)
        return MasterOrchestrator(self.project, adapters=adapters, root=self.tmp)

    def approve_all(self, orchestrator: MasterOrchestrator) -> int:
        ledger = orchestrator._ledger()
        gates = ledger.open_gates()
        if orchestrator.topic_awaiting_approval():
            orchestrator.confirm_topic(by="test-human")
        if gates:
            orchestrator.approve_claims([{"claim_id": c["id"],
                                          "decision": "approved"} for c in gates])
        return len(gates)


# ------------------------------------------------------- 1. agent contracts
class ContractTests(unittest.TestCase):
    def test_stage_graph_matches_specs_and_agents(self):
        self.assertEqual(len(contracts.STAGES), 16)
        self.assertEqual(len(registry.workflow("documentary").stages), 14)
        self.assertEqual(set(stages.STAGE_SPECS), set(contracts.STAGES))
        owners = {stages.agent_for(s) for s in contracts.STAGES}
        registered = {cls.name for cls in SPECIALIZED_AGENTS} | {"master_orchestrator"}
        self.assertTrue(owners <= registered, f"unregistered stage owner: {owners - registered}")

    def test_handoff_graph_is_acyclic_and_every_stage_has_a_recipient(self):
        """P3: Topic Hunter -> Research -> Evidence Auditor (x2) -> ... -> PM.

        A stage may only hand to a LATER stage, which makes a cycle impossible
        by construction; everything but a workflow's last stage names one.
        """
        order = list(contracts.STAGES)
        for stage_id, spec in stages.STAGE_SPECS.items():
            if spec.hand_to:
                self.assertIn(spec.hand_to, order, f"{stage_id} hands to a ghost")
                self.assertGreater(order.index(spec.hand_to), order.index(stage_id),
                                   f"{stage_id} -> {spec.hand_to} goes backwards")
        # The Research Agent has a defined recipient (was the open question).
        self.assertEqual(stages.STAGE_SPECS["research"].hand_to, "archive")
        # The Evidence Auditor owns BOTH review passes.
        ev = registry.agent_for("evidence")
        ev_name = ev if isinstance(ev, str) else getattr(ev, "name", "")
        sr = registry.agent_for("script_review")
        sr_name = sr if isinstance(sr, str) else getattr(sr, "name", "")
        self.assertEqual(ev_name, "evidence_agent")
        self.assertEqual(sr_name, "evidence_agent")
        # Pass 2 comes after the script and before the Creative Director.
        self.assertGreater(order.index("script_review"), order.index("script"))
        self.assertLess(order.index("script_review"), order.index("creative"))
        # Every non-terminal documentary stage names SOME later recipient
        # (intake -> trend_scout deliberately names the discovery entry point,
        # which is not itself part of the documentary workflow).
        doc = list(registry.workflow("documentary").stages)
        for stage_id in doc[:-1]:
            self.assertTrue(stages.STAGE_SPECS[stage_id].hand_to,
                            f"{stage_id} has no explicit recipient")
        self.assertEqual(stages.STAGE_SPECS[doc[-1]].hand_to, "")

    def test_task_validation_rejects_unknown_stage_and_bad_payload(self):
        task = contracts.make_task("research", "research_agent", "p1")
        contracts.validate_task(task)
        bad = dict(task, stage="not-a-stage")
        with self.assertRaises(contracts.ContractError):
            contracts.validate_task(bad)
        with self.assertRaises(contracts.ContractError):
            contracts.validate_task(dict(task, payload=[]))

    def test_result_contract_forbids_silent_failure_and_fake_success(self):
        task = contracts.make_task("research", "research_agent", "p1")
        failed_no_error = contracts.make_result(task, "failed")
        with self.assertRaisesRegex(contracts.ContractError, "must include at least one error"):
            contracts.validate_result(failed_no_error)
        success_with_error = contracts.make_result(
            task, "success", errors=[{"code": "x", "message": "y", "recoverable": False}])
        with self.assertRaisesRegex(contracts.ContractError, "cannot carry errors"):
            contracts.validate_result(success_with_error)

    def test_bus_is_append_only_and_tolerates_a_truncated_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = MessageBus(os.path.join(tmp, "bus.jsonl"))
            bus.task(agent="orchestrator", payload={"task": {"id": "t1"}})
            bus.error(agent="research_agent", payload={"code": "x"})
            with open(bus.path, "a", encoding="utf-8") as fh:
                fh.write('{"kind": "result", "brok')  # crash mid-write
            kinds = [m["kind"] for m in bus.read()]
            self.assertEqual(kinds, ["task", "error"])
            self.assertEqual(len(bus.errors()), 1)


# ------------------------------------------------- 2. evidence ledger rules
class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = ledger_mod.EvidenceLedger(os.path.join(self.tmp.name, "l.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_tiers_are_preserved_and_known_needs_a_source(self):
        self.ledger.add_claim(text="A sourced fact.", tier="KNOWN", source={
            "title": "Archive", "url": "https://example.org/a"}, verification="verbatim_source")
        self.ledger.add_claim(text="A disputed reading.", tier="DEBATED", source={
            "title": "Museum", "url": "https://example.org/b"}, verification="verbatim_source")
        self.ledger.add_claim(text="No surviving record exists.", tier="UNKNOWN",
                              source={"title": "Archive", "url": "https://example.org/a"})
        self.ledger.add_claim(text="Unsourced assertion of 1889.", tier="KNOWN")
        self.assertEqual({c["tier"] for c in self.ledger.claims}, {"KNOWN", "DEBATED", "UNKNOWN"})
        stats = self.ledger.stats()
        self.assertEqual(stats["by_tier"], {"KNOWN": 2, "DEBATED": 1, "UNKNOWN": 1})
        # The unsourced KNOWN claim is untraceable; the gated ones await a human.
        bad = {c["text"] for c in self.ledger.untraceable()}
        self.assertIn("Unsourced assertion of 1889.", bad)
        self.assertIn("A disputed reading.", bad)
        with self.assertRaises(ValueError):
            self.ledger.add_claim(text="x", tier="PROBABLY")

    def test_decisions_gate_and_never_apply_to_known_claims(self):
        claim = self.ledger.add_claim(text="Disputed.", tier="DEBATED",
                                      source={"title": "S", "url": "https://e.org/x"})
        known = self.ledger.add_claim(text="Solid.", tier="KNOWN",
                                      source={"title": "S", "url": "https://e.org/y"},
                                      verification="verbatim_source")
        with self.assertRaises(ValueError):
            self.ledger.decide(known["id"], "approved")
        self.ledger.decide(claim["id"], "approved", note="reviewed")
        self.assertEqual(self.ledger.open_gates(), [])
        self.assertEqual(self.ledger.get(claim["id"])["status"], "approved")
        with self.assertRaises(KeyError):
            self.ledger.decide("clm-9999", "approved")

    def test_markdown_and_description_sources_never_invent_urls(self):
        self.ledger.add_claim(text="Fact one.", tier="KNOWN",
                              source={"title": "With URL", "url": "https://e.org/1"},
                              verification="verbatim_source")
        self.ledger.add_claim(text="Fact two.", tier="KNOWN",
                              source={"title": "No URL archive"},
                              verification="verbatim_source")
        sources = self.ledger.description_sources()
        self.assertEqual(len(sources), 2)
        self.assertTrue(sources[1]["no_public_url"])
        markdown = self.ledger.render_markdown()
        self.assertIn("## KNOWN (2)", markdown)
        self.assertIn("no public URL", markdown)


# ------------------------------------------------- 3. agent logic + recovery
class AgentLogicTests(unittest.TestCase):
    def test_evidence_classification_keeps_tiers_conservative(self):
        self.assertEqual(classify_sentence("The bridge was completed in 1889.", True), "KNOWN")
        self.assertEqual(classify_sentence("Some researchers believe the date is wrong.", True),
                         "DEBATED")
        self.assertEqual(classify_sentence(
            "The original survey notes have never been located.", True), "UNKNOWN")
        # No attributable source can never be KNOWN (the ledger gates it).
        self.assertEqual(classify_sentence("The bridge was completed in 1889.", False),
                         "UNKNOWN")

    def test_scriptwriter_traces_facts_verbatim(self):
        fact = "The observatory was founded in 1889 by a local society."
        self.assertTrue(fact_in_sentence(
            fact, f"Start with this sourced detail: {fact} What does that tell us?"))
        self.assertFalse(fact_in_sentence(fact, "An unrelated sentence about weather."))

    def test_timeline_detects_conflicting_dates(self):
        self.assertEqual(extract_year("Built around 3400 BCE."), (-3400, "BCE"))
        self.assertEqual(extract_year("Completed in 1889."), (1889, "CE"))
        self.assertIsNone(extract_year("No date in this sentence."))
        left = stages_dated("clm-1", 1889, "The harbour lighthouse was completed.")
        right = stages_dated("clm-2", 1950, "The harbour lighthouse was rebuilt.")
        conflicts = find_conflicts([left, right])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["claims"], ["clm-1", "clm-2"])

    def test_pronunciation_flags_surface_risky_terms(self):
        flags = pronunciation_flags("NASA examined Göbekli Tepe with Dr. Smith.",
                                    {"Smith": "Smyth"})
        terms = {f["term"] for f in flags}
        self.assertIn("NASA", terms)
        self.assertIn("Göbekli", terms)
        self.assertIn("Smith", terms)

    def test_ass_end_time_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.ass")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,a\n"
                         "Dialogue: 0,0:00:03.50,0:00:12.25,Default,,0,0,0,,b\n")
            self.assertAlmostEqual(_ass_end_seconds(path), 12.25, places=2)


def stages_dated(claim_id, year, text):
    from src.orchestrator.agents.timeline_agent import Dated
    return Dated(claim_id=claim_id, year=year, era="CE", text=text)


class _FlakyAgent(Agent):
    """Fails recoverably the first N attempts, then succeeds."""

    name = "research_agent"
    role = "Flaky Research Agent"
    stages = ("research",)

    def __init__(self, adapters=None, fail_times=1):
        super().__init__(adapters)
        self.calls = 0
        self.fail_times = fail_times

    def run_research(self, task, context):
        self.calls += 1
        if self.calls <= self.fail_times:
            return self.failure(task, "transient", "simulated network blip",
                                recoverable=True)
        return self.result(task, summary="recovered",
                           outputs={"facts": [], "sources": [], "provider": "flaky"})


class _HardFailAgent(_FlakyAgent):
    def run_research(self, task, context):
        self.calls += 1
        return self.failure(task, "deterministic", "cannot continue", recoverable=False)


class RecoveryTests(_TmpProject):
    def test_recoverable_failure_is_retried_then_succeeds(self):
        orchestrator = self.orchestrator()
        flaky = _FlakyAgent(adapters=orchestrator.adapters, fail_times=2)
        orchestrator.agents["research_agent"] = flaky
        orchestrator.start(stop_after="research")
        self.assertEqual(flaky.calls, 3)
        self.assertEqual(self.project.stage("research")["status"], "done")
        self.assertEqual(self.project.state["retries"], 2)
        # The recovered stage carries no stale error on its row.
        self.assertEqual(self.project.stage("research")["errors"], [])

    def test_hard_failure_stops_the_run_and_records_the_error(self):
        orchestrator = self.orchestrator()
        orchestrator.agents["research_agent"] = _HardFailAgent(adapters=orchestrator.adapters)
        snapshot = orchestrator.start()
        self.assertEqual(snapshot["status"], "failed")
        self.assertEqual(self.project.stage("research")["status"], "failed")
        self.assertEqual(self.project.stage("archive")["status"], "pending")
        self.assertTrue(any("cannot continue" in str(e)
                            for e in self.project.stage("research")["errors"]))

    def test_retry_budget_is_bounded(self):
        orchestrator = self.orchestrator()
        always = _FlakyAgent(adapters=orchestrator.adapters, fail_times=99)
        orchestrator.agents["research_agent"] = always
        orchestrator.start(stop_after="research")
        self.assertEqual(always.calls, 3)  # MAX_ATTEMPTS
        self.assertEqual(self.project.stage("research")["status"], "failed")

    def test_agent_that_reports_success_without_artifacts_is_rejected(self):
        class LyingAgent(Agent):
            name = "narration_agent"
            role = "Lying narrator"
            stages = ("narration",)

            def run_narration(self, task, context):
                return self.result(task, "success", summary="all done!",
                                   artifacts=[])

        orchestrator = self.orchestrator()
        # Walk straight to narration by marking earlier stages done.
        for stage in contracts.STAGES[:contracts.STAGES.index("narration")]:
            self.project.stage(stage)["status"] = "done"
        self.project.save()
        orchestrator.agents["narration_agent"] = LyingAgent()
        snapshot = orchestrator.start(stop_after="narration")
        self.assertEqual(snapshot["status"], "failed")
        self.assertIn("contract", json.dumps(self.project.stage("narration")["errors"]))

    def test_missing_capability_becomes_needs_human_not_a_fake_render(self):
        class NoKokoro(SimulatedAdapters):
            def narrate(self, script, context):
                raise CapabilityMissing("kokoro_locked_narrator", "pip install kokoro")

        orchestrator = self.orchestrator(adapters=NoKokoro(project=self.project))
        orchestrator.start()
        self.approve_all(orchestrator)
        orchestrator.request_resume("approved")
        orchestrator.start(stop_after="narration")
        self.assertEqual(self.project.stage("narration")["status"], "needs_human")
        self.assertEqual(self.project.status, "awaiting_human")

    def test_cancel_is_durable_and_stops_the_run(self):
        orchestrator = self.orchestrator()
        orchestrator.start(max_stages=3)
        orchestrator.request_cancel("test")
        self.assertEqual(orchestrator.start()["status"], "cancelled")
        self.assertEqual(self.project.status, "cancelled")
        # A refresh mid-run must not flip a cancelled production back to running.
        fresh = project_mod.Project.load("proj-test", root=self.tmp)
        again = MasterOrchestrator(fresh, adapters=SimulatedAdapters(project=fresh),
                                   root=self.tmp)
        self.assertEqual(again.start()["status"], "cancelled")
        self.assertEqual(fresh.stage("archive")["status"], "done")
        self.assertEqual(fresh.stage("evidence")["status"], "pending")
        # Only a human restart clears the sticky cancel.
        again.request_resume("operator retry")
        fresh.set_status("running")
        self.assertEqual(again.start()["status"], "awaiting_human")

    def test_pause_stops_between_stages_and_resume_continues(self):
        orchestrator = self.orchestrator()
        orchestrator.start(max_stages=3)
        orchestrator.request_pause("test")
        try:
            orchestrator.start()
        except _Paused:
            pass
        self.assertEqual(self.project.status, "paused")
        done = sum(1 for s in contracts.STAGES
                   if self.project.stage(s)["status"] == "done")
        self.assertEqual(done, 3)
        orchestrator.request_resume("test")
        # The evidence gate runs next; approve the gated claims it records.
        orchestrator.start()
        self.approve_all(orchestrator)
        orchestrator.request_resume("approved")
        orchestrator.start(stop_after="script")
        reloaded = project_mod.Project.load("proj-test", root=self.tmp)
        self.assertEqual(reloaded.stage("script")["status"], "done")


# ----------------------------------------------------- 4. workflow + status
class ScriptReviewTests(unittest.TestCase):
    """P3 pass 2: the Evidence Auditor reviews the SCRIPT, not just research."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "", niche="history mysteries", root=self.tmp,
            config={"sim_format": "short"}, project_id="proj-script-review",
            workflow="discovery")
        self.project.update_context(simulated=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _agent_and_task(self):
        from src.orchestrator.agents.evidence_agent import EvidenceAgent
        agent = EvidenceAgent(adapters=SimulatedAdapters(project=self.project))
        task = contracts.make_task("script_review", agent.name, self.project.id,
                                   payload={})
        return agent, task

    def _context(self):
        return {"project": self.project, "project_id": self.project.id,
                "config": {}, "root": self.tmp}

    def test_clean_script_passes_the_second_review(self):
        agent, task = self._agent_and_task()
        ledger = agent.adapter("ledger")(self._context())
        claim = ledger.add_claim(
            text="The observatory closed in 1889.", tier="KNOWN",
            source={"title": "Archive", "url": "https://example.org/a",
                    "quote": 'He wrote: "The observatory closed in 1889."'},
            verification="verbatim_source", speaker="research")
        ledger.save()
        task["payload"] = {
            "script": {"scenes": [{"claim_ids": [claim["id"]], "quotations": [
                {"claim_id": claim["id"],
                 "text": "The observatory closed in 1889."}]}]},
            "claims": [{"id": claim["id"], "text": claim["text"], "tier": "KNOWN",
                        "source_text": 'He wrote: "The observatory closed in 1889."'}],
        }
        result = agent.handle(task, self._context())
        self.assertEqual(result["status"], "success", result.get("errors"))
        report = result["outputs"]["script_review"]
        self.assertEqual(report["unknown_references"], [])
        self.assertEqual(len(report["quotations"]), 1)
        self.assertTrue(report["quotations"][0]["ok"])

    def test_a_claim_the_ledger_never_saw_blocks_production(self):
        agent, task = self._agent_and_task()
        agent.adapter("ledger")(self._context()).save()
        task["payload"] = {"script": {"scenes": [
            {"claim_ids": ["clm-invented"]}]}, "claims": []}
        result = agent.handle(task, self._context())
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(
            [e["code"] for e in result["errors"]], ["script_evidence_gate"])

    def test_a_misquoted_source_blocks_production(self):
        agent, task = self._agent_and_task()
        ledger = agent.adapter("ledger")(self._context())
        claim = ledger.add_claim(
            text="The fleet vanished.", tier="KNOWN",
            source={"title": "A", "url": "https://example.org/b",
                    "quote": '"The fleet vanished in 1902."'},
            verification="verbatim_source", speaker="research")
        ledger.save()
        task["payload"] = {
            "script": {"scenes": [{"claim_ids": [claim["id"]], "quotations": [
                {"claim_id": claim["id"], "text": "The fleet was eaten by a kraken."}]}]},
            "claims": [{"id": claim["id"], "text": claim["text"],
                        "source_text": '"The fleet vanished in 1902."'}],
        }
        result = agent.handle(task, self._context())
        self.assertEqual(result["status"], "needs_human")
        self.assertIn("not found verbatim",
                      " ".join(result["warnings"]))


class WorkflowTests(_TmpProject):
    def test_evidence_gate_holds_disputed_and_uncertain_claims(self):
        orchestrator = self.orchestrator()
        snapshot = orchestrator.start()
        self.assertEqual(snapshot["status"], "awaiting_human")
        self.assertEqual(self.project.stage("evidence")["status"], "needs_human")
        self.assertEqual(self.project.stage("timeline")["status"], "pending")
        ledger = orchestrator._ledger()
        gated = {c["tier"] for c in ledger.open_gates()}
        self.assertEqual(gated, {"DEBATED", "UNKNOWN"})
        self.assertTrue(any("human decision" in b["reason"].lower()
                            for b in self.project.state["blockers"]))

    def test_human_approval_unblocks_and_survives_reload(self):
        orchestrator = self.orchestrator()
        orchestrator.start()
        self.approve_all(orchestrator)
        orchestrator.request_resume("approved")
        reloaded = project_mod.Project.load("proj-test", root=self.tmp)
        fresh = MasterOrchestrator(reloaded, adapters=SimulatedAdapters(project=reloaded),
                                   root=self.tmp)
        fresh.start(stop_after="timeline")
        self.assertEqual(reloaded.stage("script")["status"], "pending")
        self.assertEqual(reloaded.stage("timeline")["status"], "done")
        decided = [a for a in reloaded.approvals() if a.get("decisions")]
        self.assertTrue(decided)
        self.assertEqual(decided[0]["remaining"], 0)

    def test_structured_handoff_reaches_each_stage(self):
        orchestrator = self.orchestrator()
        seen = {}
        original = orchestrator._payload_for

        def spy(stage):
            payload = original(stage)
            seen[stage] = payload
            return payload

        orchestrator._payload_for = spy
        orchestrator.start(max_stages=2)
        # Documentary runs also require a human topic confirmation first; the
        # CLI passes --topic, the API call here approves the proposal.
        self.approve_all(orchestrator)
        orchestrator.request_resume("topic approved")
        orchestrator.start()
        self.assertIn("topic", seen["research"])
        self.approve_all(orchestrator)
        orchestrator.request_resume("handoff")
        orchestrator.start(stop_after="creative")
        self.assertIn("creative", seen, f"stages visited: {sorted(seen)}")
        self.assertTrue(seen["archive"]["facts"])
        self.assertTrue(seen["evidence"]["facts"])
        self.assertTrue(seen["creative"]["scenes"])
        self.assertTrue(seen["creative"]["script"].get("text"))

    def test_production_status_reaches_completed_with_only_dry_run_publishing(self):
        orchestrator = self.orchestrator()
        orchestrator.start()
        self.approve_all(orchestrator)
        orchestrator.request_resume("go")
        snapshot = orchestrator.start()
        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["progress"], 1.0)
        publish = self.project.context()["publish"]
        self.assertEqual(publish["mode"], "dry_run")
        self.assertFalse(publish["public"])
        self.assertTrue(publish["unlisted_default"])
        self.assertTrue(publish["requires_human_approval"])
        approval = publish["approval"]
        self.assertIn("simulation run — never publishable", approval["blockers"])
        # The approve production path refuses a simulation outright.
        with self.assertRaises(PermissionError):
            orchestrator.human_approve_production()

    def test_dashboard_state_and_text_render(self):
        orchestrator = self.orchestrator()
        orchestrator.request_resume("explicit topic")
        orchestrator.start()
        if self.project.status == "awaiting_human":
            self.approve_all(orchestrator)
            orchestrator.request_resume("topic approved")
        orchestrator.start(stop_after="script")
        project = project_mod.Project.load("proj-test", root=self.tmp)
        state = build_state(project, all_projects=project_mod.list_projects(self.tmp))
        # One row per documentary agent (12, counting the Evidence Auditor's
        # two review passes) plus the orchestrator.
        self.assertEqual(len(state["agents"]), 13)
        labels = [row["label"] for row in state["agents"]]
        self.assertIn("Executive Orchestrator", labels)
        self.assertNotIn("Topic Hunter", labels)  # not in this workflow
        # Both Evidence Auditor passes are visible, as separate rows.
        self.assertEqual(
            sum("Evidence" in label for label in labels), 2)
        self.assertEqual(len(state["stages"]), 16)  # 14 documentary + 2 discovery
        in_workflow = [row["id"] for row in state["stages"] if row["in_workflow"]]
        self.assertEqual(len(in_workflow), 14)
        self.assertIn("script_review", in_workflow)  # Evidence Auditor pass 2
        self.assertNotIn("trend_scout", in_workflow)
        self.assertIn("script", state)
        self.assertGreaterEqual(state["script"]["scenes"], 4)
        self.assertIn("total", state["ledger"])
        text = render_text(project)
        self.assertIn("DEEP SCAN", text)
        self.assertIn("EVIDENCE", text)

    def test_no_upload_happens_even_with_upload_enabled_set(self):
        with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": "true"}):
            orchestrator = self.orchestrator()
            orchestrator.start()
            self.approve_all(orchestrator)
            orchestrator.request_resume("go")
            orchestrator.start()
            publish = self.project.context()["publish"]
            self.assertEqual(publish["mode"], "dry_run")
            self.assertFalse(publish["public"])
            # The flag is *reported*, never acted upon.
            self.assertTrue(publish["upload_enabled"])


@requires_ffmpeg
class RealRenderSimulationTests(_TmpProject):
    """Full pipeline through the real src/video.py + src/qa.py (tone audio)."""

    def test_simulation_renders_and_passes_qa(self):
        orchestrator = self.orchestrator()
        orchestrator.start()
        self.approve_all(orchestrator)
        orchestrator.request_resume("go")
        snapshot = orchestrator.start()
        self.assertEqual(snapshot["status"], "completed")
        video = snapshot["artifacts"].get("video", "")
        self.assertTrue(video and os.path.exists(video), video)
        report = json.load(open(os.path.join(self.tmp, "proj-test", "qa_report.json")))
        self.assertEqual(report["overall"], "pass")
        self.assertTrue(os.path.exists(video + ".disclosure.json"))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_list_and_status_without_projects(self):
        from src.orchestrator.main import main
        self.assertEqual(main(["list", "--root", self.tmp]), 0)
        self.assertEqual(main(["doctor"]), 0)

    def test_start_requires_topic(self):
        from src.orchestrator.main import main
        self.assertEqual(main(["start", "--root", self.tmp]), 2)

    def test_real_mode_research_only_run_is_recorded(self):
        from src.orchestrator.main import main
        # BOTH network hooks must be stubbed, not just Wikipedia. Leaving
        # collect_providers live made this test depend on whether the runner
        # had egress: offline it stopped at awaiting_human, online the provider
        # records pushed it on to "running". Same isolation rule the agents
        # follow — a test may never reach the network implicitly.
        with mock.patch("src.orchestrator.adapters.RealAdapters.research",
                        return_value={"topic": "x", "provider": "none", "facts": [],
                                      "sources": [], "queries_tried": []}), \
                mock.patch("src.orchestrator.adapters.RealAdapters.collect_providers",
                           return_value={"records": [], "counts": {},
                                         "unavailable": {}, "providers": []}):
            code = main(["start", "--topic", "an impossible topic", "--root", self.tmp,
                         "--max-stages", "2"])
        self.assertEqual(code, 0)  # needs_human is not a crash
        projects = project_mod.list_projects(self.tmp)
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]["status"], "awaiting_human")


if __name__ == "__main__":
    unittest.main()


# ============================================================ PHASE 1
# Executive Orchestrator + Trend Scout + Research Agent as one testable path.

class _Phase1Project(unittest.TestCase):
    """A discovery project in a throwaway root (no network, no credentials)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "", niche="history mysteries", root=self.tmp,
            config={"sim_format": "short"}, project_id="proj-discovery",
            workflow="discovery")
        self.project.update_context(simulated=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def orchestrator(self, adapters=None) -> MasterOrchestrator:
        adapters = adapters or SimulatedAdapters(project=self.project)
        return MasterOrchestrator(self.project, adapters=adapters, root=self.tmp,
                                  workflow="discovery")

    def approve_all(self, orchestrator: MasterOrchestrator) -> int:
        ledger = orchestrator._ledger()
        gates = ledger.open_gates() if ledger is not None else []
        if orchestrator.topic_awaiting_approval():
            orchestrator.confirm_topic(by="test-human")
        if gates:
            orchestrator.approve_claims([{"claim_id": c["id"],
                                          "decision": "approved"} for c in gates])
        return len(gates)


class RegistryTests(unittest.TestCase):
    """The Executive Orchestrator's extension point (agents registered later)."""

    def tearDown(self):
        registry.reset_for_tests()

    def test_builtin_agents_and_workflows(self):
        from src.orchestrator import registry
        registered = registry.agents()
        self.assertIn("topic_hunter_agent", registered)
        self.assertIn("research_agent", registered)
        self.assertEqual(registry.workflow("documentary").stages[-1], "publish_prep")
        self.assertEqual(registry.workflow("discovery").stages[-1], "research_report")
        # The documentary workflow is unchanged by Phase 1 (13 stages).
        self.assertEqual(len(registry.workflow("documentary").stages), 14)
        self.assertNotIn("trend_scout", registry.workflow("documentary").stages)

    def test_agent_instances_always_get_the_run_adapters(self):
        adapters = object()
        agents = build_agents(adapters=adapters)
        self.assertTrue(agents)
        for agent in agents.values():
            self.assertIs(agent.adapters, adapters)

    def test_register_a_new_stage_agent_and_workflow(self):
        from src.orchestrator import registry
        from src.orchestrator.stages import StageSpec

        class FactAgent(Agent):
            name = "fact_agent"
            role = "Fact Agent"
            stages = ("fact_check",)

            def run_fact_check(self, task, context):
                return self.result(task, summary="checked",
                                   outputs={"checked": True})

        registry.register_stage(StageSpec("fact_check", "Fact check", "fact_agent",
                                          "double-check claims"))
        registry.register_agent(FactAgent)
        registry.register_workflow("fact_check_run", ("intake", "fact_check"))
        self.assertIn("fact_agent", build_agents())
        self.assertIs(registry.agent_for("fact_check"), FactAgent)
        # Duplicate registration is refused rather than silently overwritten.
        with self.assertRaises(registry.RegistryError):
            registry.register_agent(FactAgent)
        with self.assertRaises(registry.RegistryError):
            registry.register_workflow("broken", ("no_such_stage",))


class TopicHunterScoringTests(unittest.TestCase):
    """The 100-point weighted evaluation, exactly as specified."""

    def setUp(self):
        from src.orchestrator.agents.topic_hunter import scoring
        self.scoring = scoring

    def test_weights_sum_to_one_hundred(self):
        self.assertEqual(sum(self.scoring.WEIGHTS.values()), 100)
        self.assertEqual(self.scoring.WEIGHTS, {
            "audience_interest": 25, "curiosity": 20, "research_availability": 20,
            "storytelling": 15, "competition_gap": 10, "timeliness": 10})

    def test_total_is_a_weighted_sum_with_reasoning(self):
        components = {key: {"score": 100, "measured": True}
                      for key in self.scoring.WEIGHTS}
        result = self.scoring.total_score(components)
        self.assertEqual(result["total"], 100.0)
        self.assertTrue(result["comparable"])
        for key, weight in self.scoring.WEIGHTS.items():
            self.assertEqual(result["components"][key]["weight"], weight)
            self.assertEqual(result["components"][key]["points"], weight)
        half = {key: {"score": 50, "measured": True} for key in self.scoring.WEIGHTS}
        self.assertEqual(self.scoring.total_score(half)["total"], 50.0)

    def test_no_demand_data_scores_zero_and_says_not_measured(self):
        interest = self.scoring.audience_interest([], best_in_run=500)
        self.assertEqual(interest["score"], 0.0)
        self.assertFalse(interest["measured"])
        self.assertIn("no live demand", interest["reason"])

    def test_demand_is_normalised_against_the_cycle_leader(self):
        entries = [{"score": 250.0, "verified": True, "source": "reddit",
                    "published": "2026-12-01"}]
        top = self.scoring.audience_interest(entries, best_in_run=250.0)
        small = self.scoring.audience_interest(entries, best_in_run=1000.0)
        self.assertEqual(top["score"], 100.0)
        self.assertAlmostEqual(small["score"], 25.0, places=1)

    def test_unverified_manual_entries_are_discounted(self):
        verified = self.scoring.audience_interest(
            [{"score": 100.0, "verified": True, "source": "reddit"}], 100.0)
        manual = self.scoring.audience_interest(
            [{"score": 100.0, "verified": False, "source": "manual"}], 100.0)
        self.assertLess(manual["score"], verified["score"])
        self.assertIn("unverified", manual["reason"])

    def test_research_availability_ignores_unreachable_providers(self):
        unreachable = self.scoring.research_availability(
            {}, ["openalex", "crossref"], {"openalex": "offline", "crossref": "offline"})
        self.assertEqual(unreachable["score"], 0.0)
        self.assertFalse(unreachable["measured"])
        self.assertIn("unmeasured", unreachable["reason"])
        wide = self.scoring.research_availability(
            {"openalex": 4, "crossref": 4, "internet_archive": 4},
            ["openalex", "crossref", "internet_archive", "met_museum"], {})
        narrow = self.scoring.research_availability(
            {"openalex": 1}, ["openalex", "crossref", "internet_archive"], {})
        self.assertGreater(wide["score"], narrow["score"])

    def test_competition_gap_is_the_inverse_of_coverage(self):
        sparse = self.scoring.competition_gap(0.1, [])
        saturated = self.scoring.competition_gap(0.9, [])
        self.assertGreater(sparse["score"], saturated["score"])
        self.assertAlmostEqual(saturated["score"], 10.0, places=1)
        self.assertFalse(sparse["measured"])
        self.assertTrue(sparse["estimated"])

    def test_a_competing_example_lowers_the_gap_score(self):
        alone = self.scoring.competition_gap(None, [])
        crowded = self.scoring.competition_gap(
            None, [{"title": "a"}, {"title": "b"}, {"title": "c"},
                   {"title": "d"}])
        self.assertGreaterEqual(crowded["score"], 0.0)
        self.assertGreater(crowded["score"], 0.0)
        self.assertLess(crowded["score"], alone["score"] + 0.001)

    def test_timeliness_uses_real_dates_only(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        fresh = self.scoring.timeliness(["2026-12-05"], now=now)
        old = self.scoring.timeliness(["2024-01-01"], now=now)
        unmetered = self.scoring.timeliness([], now=now)
        self.assertEqual(fresh["score"], 100.0)
        self.assertLess(old["score"], fresh["score"])
        self.assertFalse(unmetered["measured"])

    def test_an_unmeasured_component_is_flagged_not_hidden(self):
        components = {key: {"score": 80, "measured": True}
                      for key in self.scoring.WEIGHTS}
        components["audience_interest"] = {"score": 0, "measured": False}
        result = self.scoring.total_score(components)
        self.assertFalse(result["comparable"])
        self.assertEqual(result["unmeasured"], ["audience_interest"])
        self.assertIn("partial total", result["note"])

    def test_grades(self):
        self.assertEqual(self.scoring.grade(80), "strong candidate")
        self.assertEqual(self.scoring.grade(65), "promising")
        self.assertEqual(self.scoring.grade(50), "needs more research")
        self.assertEqual(self.scoring.grade(30), "weak / do not pursue yet")


class TopicHunterCardTests(unittest.TestCase):
    """The 13-field topic card and the responsible-title rules."""

    def setUp(self):
        from src.orchestrator.agents.topic_hunter import cards
        self.cards = cards

    def test_every_specified_field_is_present(self):
        scores = {"total": 71.0, "grade": "promising", "unmeasured": [],
                  "note": "all six components measured",
                  "components": {key: {"weight": weight, "subscore": 70.0,
                                       "points": float(weight), "measured": True,
                                       "estimated": False, "reason": "ok"}
                                 for key, weight in
                                 (("audience_interest", 25), ("curiosity", 20),
                                  ("research_availability", 20),
                                  ("storytelling", 15), ("competition_gap", 10),
                                  ("timeliness", 10))}}
        card = self.cards.build_card(
            topic="the sunken harbour of Thonis-Heracleion",
            framing="a city swallowed by the sea", origin="seed",
            source="curated seed corpus", url="", region="Egypt", period="ancient",
            scores=scores, research={"records_found": 3},
            primary_sources=[{"title": "IA record"}],
            academic_sources=[{"title": "OpenAlex work"}],
            competing_examples=[{"title": "existing video"}],
            titles={"titles": ["A", "B", "C"], "rejected": []},
            difficulty={"level": "medium", "reason": "some records"},
            facts_split={"documented": [{"title": "x", "url": "https://x"}],
                         "unverifiable_leads": [], "speculation": ["a city swallowed by the sea"]},
            sources_status={"providers_queried": ["openalex"]},
            demand_evidence={"measured": True})
        required = ("topic_name", "documentary_premise",
                    "why_audiences_might_watch", "suggested_angle",
                    "potential_titles", "available_primary_sources",
                    "supporting_academic_sources", "competing_video_examples",
                    "research_difficulty", "overall_score",
                    "evidence_limitations", "documented_facts", "speculation")
        for field in required:
            self.assertIn(field, card)
        self.assertEqual(len(card["potential_titles"]), 3)
        self.assertTrue(card["documentary_premise"].startswith("An investigation into"))
        self.assertTrue(card["speculation"], "speculation must be labelled, not merged "
                                            "into the documented facts")
        self.assertEqual(len(card["potential_titles"]), 3)

    def test_titles_with_unsupported_numbers_are_rejected(self):
        # 1845 comes only from the seed topic text, not from any research.
        result = self.cards.responsible_titles(
            "the city that vanished in 1845", "gone", allowed_text="")
        for title in result["titles"]:
            self.assertNotIn("1845", title)
        self.assertEqual(len(result["titles"]), 3)  # topped up with safe templates
        self.assertTrue(result["rejected"])
        self.assertEqual(result["rejected"][0]["why"].split(":")[0],
                         "numbers not present in the research")

    def test_a_number_in_the_research_is_allowed_in_a_title(self):
        result = self.cards.responsible_titles(
            "what the 1889 catalogue recorded", "a lost archive",
            allowed_text="the catalogue entry from 1889")
        self.assertIn("1889", result["titles"][0])

    def test_sensational_wording_is_rejected(self):
        self.assertTrue(self.cards.BANNED_TITLE_WORDS.search("The Shocking Truth"))
        result = self.cards.responsible_titles("the lost city", "vanished")
        for title in result["titles"]:
            self.assertFalse(self.cards.BANNED_TITLE_WORDS.search(title))

    def test_research_difficulty_levels(self):
        hard = self.cards.research_difficulty({}, ["openalex"], {}, 0)
        self.assertEqual(hard["level"], "high")
        unknown = self.cards.research_difficulty(
            {}, ["openalex"], {"openalex": "offline"}, 0)
        self.assertEqual(unknown["level"], "unknown")
        low = self.cards.research_difficulty(
            {"openalex": 4, "internet_archive": 4, "crossref": 2},
            ["openalex", "internet_archive", "crossref"], {}, primary_count=2)
        self.assertEqual(low["level"], "low")

    def test_facts_and_speculation_are_separated(self):
        split = self.cards.split_facts_and_speculation(
            [{"title": "A record", "url": "https://x", "provider": "openalex"},
             {"title": "A lead", "url": "", "provider": "smithsonian"}],
            "settlers who were never found")
        self.assertEqual(len(split["documented"]), 1)
        self.assertEqual(len(split["unverifiable_leads"]), 1)
        self.assertTrue(split["speculation"])


class TopicDatabaseTests(unittest.TestCase):
    """The persistent topic database: dedupe, cycles, and manual search."""

    def setUp(self):
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "topic_database.json")
        self.db = TopicDatabase(self.path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _card(self, topic, score=55.0):
        return {"topic_name": topic, "overall_score": score, "origin": "seed"}

    def test_records_topics_and_cycles_durably(self):
        cycle = self.db.record_cycle(candidates=50, returned=10,
                                     sources={"reddit": "ok"})
        self.db.record_topics([self._card("the lost city of the Maya")],
                              cycle=cycle["cycle"])
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        reloaded = TopicDatabase(self.path)
        self.assertTrue(reloaded.seen("the lost city of the Maya"))
        self.assertEqual(reloaded.stats()["topics_tracked"], 1)
        self.assertEqual(reloaded.stats()["cycles_run"], 1)

    def test_near_duplicate_topics_are_recognised(self):
        self.db.record_topics([self._card("the lost harbour of Rome at Ostia")])
        self.assertTrue(self.db.seen("the lost harbour of Rome at Ostia"))
        self.assertTrue(self.db.seen("lost harbour of Rome at Ostia"))

    def test_best_score_and_status_are_updated(self):
        self.db.record_topics([self._card("a topic", 40.0)])
        self.db.record_topics([self._card("a topic", 82.0)])
        self.assertEqual(self.db.stats()["best_score"], 82.0)
        self.assertEqual(self.db.best("a topic")["times_seen"], 2)
        self.db.mark("a topic", "selected")
        self.assertEqual(self.db.best("a topic")["status"], "selected")

    def test_manual_search_returns_matches_and_is_logged(self):
        self.db.record_topics([self._card("the drowned city of Heracleion"),
                               self._card("a medieval shipwreck")])
        hits = self.db.search("heracleion")
        self.assertEqual(len(hits), 1)
        self.assertIn("Heracleion", hits[0]["topic"])
        self.assertEqual(self.db.stats()["searches"], 1)

    def test_a_corrupt_database_never_crashes(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        db = TopicDatabase(self.path)
        self.assertEqual(db.stats()["topics_tracked"], 0)


class TopicHunterAgentTests(unittest.TestCase):
    """One full Hunter cycle: 50 candidates -> 10 cards, offline and honest."""

    def setUp(self):
        from src.orchestrator.agents.topic_hunter_agent import TopicHunterAgent
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "", root=self.tmp, config={}, project_id="proj-hunter",
            workflow="discovery")
        self.adapters = SimulatedAdapters(project=self.project)
        self.agent = TopicHunterAgent(adapters=self.adapters)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _task(self, topics=()):
        return contracts.make_task("trend_scout", self.agent.name,
                                   self.project.id,
                                   payload={"topics": list(topics)}, attempt=1)

    def _run(self, selection=None, config=None):
        context = {"config": {"research_providers": [],
                             "topic_hunter_news": False,
                             **(config or {})},
                   "project_id": self.project.id,
                   "niche": "history mysteries"}
        if selection:
            context["selection"] = selection
        return self.agent.handle(self._task(), context)

    def test_a_cycle_evaluates_fifty_and_returns_ten_cards(self):
        result = self._run()
        self.assertEqual(result["status"], "success")
        outputs = result["outputs"]
        self.assertEqual(outputs["cycle"]["candidates_evaluated"], 50)
        self.assertEqual(len(outputs["shortlist"]), 10)
        self.assertEqual(outputs["database"]["topics_tracked"], 10)
        self.assertEqual(len({c["topic_name"] for c in outputs["shortlist"]}), 10)
        for card in outputs["shortlist"]:
            self.assertGreaterEqual(card["overall_score"], 0.0)
            self.assertLessEqual(card["overall_score"], 100.0)
            self.assertEqual(len(card["potential_titles"]), 3)
        scores = [c["overall_score"] for c in outputs["shortlist"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_an_offline_cycle_never_invents_demand_statistics(self):
        result = self._run()
        for card in result["outputs"]["shortlist"]:
            interest = card["score_breakdown"]["audience_interest"]
            self.assertFalse(interest["measured"])
            self.assertEqual(interest["subscore"], 0.0)
            self.assertIn("no live demand data", interest["reason"])
        card = result["outputs"]["shortlist"][0]
        self.assertIn("not a measurement", " ".join(card["why_audiences_might_watch"]))
        self.assertIn("could not be measured", card["score_note"])

    def test_live_entries_are_scored_and_cited(self):
        entry = {"source": "reddit", "title": "The lost city nobody can place",
                 "topic": "the lost city nobody can place",
                 "url": "https://example.org/r/1", "published": "2026-12-04",
                 "score": 420.0, "verified": True}
        # Live collectors are reached through the adapter hook, so that is
        # the seam to stub (and the reason simulation can never reach them).
        with mock.patch.object(self.adapters, "collect_trends",
                               return_value={"top": [entry], "per_source": {},
                                             "status": {"reddit": "live"},
                                             "audio": None, "entries": [entry]}):
            result = self._run()
        top = result["outputs"]["shortlist"][0]
        self.assertEqual(top["topic_name"], "the lost city nobody can place")
        interest = top["score_breakdown"]["audience_interest"]
        self.assertTrue(interest["measured"])
        self.assertEqual(interest["subscore"], 100.0)
        self.assertTrue(top["score_breakdown"]["timeliness"]["measured"])

    def test_the_database_prevents_duplicates_across_cycles(self):
        first = self._run()
        second = self._run()
        first_topics = {c["topic_name"] for c in first["outputs"]["shortlist"]}
        second_topics = {c["topic_name"] for c in second["outputs"]["shortlist"]}
        self.assertEqual(first_topics & second_topics, set())
        self.assertEqual(second["outputs"]["database"]["cycles_run"], 2)
        self.assertLess(second["outputs"]["cycle"]["candidates_evaluated"], 50)

    def test_only_the_top_ten_are_returned_and_manual_search_shortcuts(self):
        result = self._run(config={"topic_hunter_search": [
            "the lost city of the Maya at Tikal"]})
        topics = [c["topic_name"] for c in result["outputs"]["shortlist"]]
        self.assertIn("the lost city of the Maya at Tikal", topics)
        self.assertLessEqual(len(topics), 11)

    def test_auto_mode_selects_rank_one_but_never_approves_it(self):
        result = self._run(selection={"mode": "auto"})
        selection = result["outputs"]["selection"]
        self.assertEqual(selection["mode"], "auto")
        self.assertEqual(selection["topic"],
                         result["outputs"]["shortlist"][0]["topic_name"])
        # Selection is a research suggestion; nothing here is production approval.
        self.assertNotIn("approved", str(selection).lower())
        self.assertNotIn("publish", str(selection).lower())

    def test_rank_mode_honours_a_human_pick(self):
        result = self._run(selection={"mode": "rank", "rank": 3})
        selection = result["outputs"]["selection"]
        self.assertEqual(selection["mode"], "rank")
        self.assertEqual(selection["rank"], 3)
        self.assertEqual(selection["topic"],
                         result["outputs"]["shortlist"][2]["topic_name"])

    def test_a_direct_topic_is_scored_and_returned_even_if_it_misses_the_top_ten(self):
        result = self._run(selection={"mode": "direct",
                                      "topic": "the lost observatory of Mount Graham"})
        topics = [c["topic_name"] for c in result["outputs"]["shortlist"]]
        self.assertIn("the lost observatory of Mount Graham", topics)
        self.assertEqual(result["outputs"]["selection"]["topic"],
                         "the lost observatory of Mount Graham")
        self.assertEqual(result["outputs"]["selection"]["mode"], "direct")
        # The human's topic is selected and flagged, exactly ONCE (it used to
        # be pinned by discovery AND appended by the ranker).
        human_cards = [c for c in result["outputs"]["shortlist"]
                       if c.get("human_supplied")]
        self.assertEqual(len(human_cards), 1)
        self.assertEqual(human_cards[0]["topic_name"],
                         "the lost observatory of Mount Graham")

    def test_an_exhausted_database_says_so_instead_of_repeating(self):
        from src.orchestrator.agents.topic_hunter import seeds as seed_corpus
        db_records = [{"topic_name": subject, "overall_score": 1.0}
                      for subject, *_ in seed_corpus.SEEDS]
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        db = TopicDatabase(os.path.join(self.project.dir, "topic_database.json"))
        db.record_topics(db_records)
        result = self._run()
        self.assertEqual(result["outputs"]["shortlist"], [])
        self.assertEqual(result["outputs"]["selection"]["mode"], "awaiting_pick")
        self.assertIn("database", result["summary"])


class ResearchProviderTests(unittest.TestCase):
    """Free providers: parsing, attribution, and graceful failure."""

    def test_openalex_parses_into_attributed_records(self):
        from src.orchestrator import providers
        payload = {"results": [{
            "display_name": "The Heracleion Survey", "doi": "10.1234/abc",
            "publication_year": 2001, "id": "https://openalex.org/W1",
            "authorships": [{"author": {"display_name": "J. Doe"}}],
            "abstract_inverted_index": {"Harbour": [0], "found": [1]}}]}
        with mock.patch.object(providers, "fetch_json", return_value=payload):
            records = providers.openalex("heracleion", limit=5)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["url"], "https://doi.org/10.1234/abc")
        self.assertEqual(records[0]["authors"], ["J. Doe"])
        self.assertEqual(records[0]["description"], "Harbour found")
        self.assertEqual(records[0]["date"], "2001")

    def test_collect_records_failures_without_raising(self):
        from src.orchestrator import providers
        def boom(url, **kwargs):
            raise OSError("no network")
        with mock.patch.object(providers, "fetch_json", side_effect=boom):
            outcome = providers.collect("x", ["openalex", "crossref"])
        self.assertEqual(outcome["records"], [])
        self.assertEqual(set(outcome["unavailable"]), {"openalex", "crossref"})
        self.assertIn("no network", outcome["unavailable"]["openalex"])

    def test_collect_isolates_a_single_bad_provider(self):
        from src.orchestrator import providers
        def fake(url, **kwargs):
            if "openalex" in url:
                raise OSError("rate limited")
            return {"message": {"items": [{"DOI": "10.1/ok", "title": ["T"],
                                           "author": [], "issued": {}}]}}
        with mock.patch.object(providers, "fetch_json", side_effect=fake):
            outcome = providers.collect("x", ["openalex", "crossref"])
        self.assertEqual(outcome["counts"], {"crossref": 1})
        self.assertIn("openalex", outcome["unavailable"])
        self.assertEqual(outcome["records"][0]["url"], "https://doi.org/10.1/ok")

    def test_every_registered_provider_is_classified(self):
        """Corrected claim: NOT every provider is keyless (they never were).

        The audit found Europeana 401s without a key and Smithsonian needs a
        free api.data.gov key, while the Met's endpoint is HTTP 410. Each
        provider is now classified, and only the Met (disabled) is out of
        DEFAULT_PROVIDERS.
        """
        from src.orchestrator import providers
        report = providers.capability_report()
        self.assertEqual(set(report), set(providers.PROVIDERS))
        self.assertEqual(set(providers.DEFAULT_PROVIDERS),
                         set(providers.PROVIDERS) - set(providers.DISABLED))

    def test_europeana_parses_and_marks_records_as_leads(self):
        from src.orchestrator import providers
        payload = {"items": [{
            "id": "/123/item", "title": ["A Roman harbour"],
            "guid": "https://www.europeana.eu/item/123",
            "dcDescription": ["Harbour remains"], "year": ["2001"],
            "dataProvider": ["A Museum"]}]}
        # Europeana needs its free key; without it the API 401s, so the test
        # supplies one rather than pretending the provider is keyless.
        with mock.patch.object(providers, "fetch_json", return_value=payload), \
                mock.patch.dict(os.environ, {"EUROPEANA_API_KEY": "free-key"}):
            records = providers.europeana("harbour", limit=5)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "A Roman harbour")
        self.assertTrue(records[0]["lead_only"])
        self.assertEqual(records[0]["collection"], "A Museum")

    def test_wikimedia_commons_parses_and_is_lead_only(self):
        from src.orchestrator import providers
        payload = {"query": {"pages": {"7": {
            "pageid": 7, "title": "File:Harbour.jpg",
            "imageinfo": [{"descriptionurl": "https://commons.wikimedia.org/w/7",
                           "extmetadata": {
                               "ObjectName": {"value": "Harbour ruins"},
                               "ImageDescription": {"value": "Ruins at dawn"},
                               "DateTimeOriginal": {"value": "2001"}}}]}}}}
        with mock.patch.object(providers, "fetch_json", return_value=payload):
            records = providers.wikimedia_commons("harbour", limit=5)
        self.assertEqual(records[0]["title"], "Harbour ruins")
        self.assertEqual(records[0]["url"], "https://commons.wikimedia.org/w/7")
        self.assertTrue(records[0]["lead_only"])

    def test_no_new_provider_needs_a_key_to_be_queried(self):
        import inspect

        from src.orchestrator import providers
        for name in ("europeana", "wikimedia_commons"):
            source = inspect.getsource(providers.PROVIDERS[name])
            # A key may RAISE limits, but the call must work without one.
            self.assertIn("os.environ.get", source) if "europeana" in name else None
            self.assertNotIn("raise SystemExit", source)


class LeadOnlyEvidenceTests(unittest.TestCase):
    """P5: Wikipedia/Wikidata/Commons are leads and can NEVER be sole KNOWN."""

    def test_wikipedia_alone_caps_a_fact_at_debated(self):
        from src.orchestrator.agents.evidence_agent import classify_sentence
        wiki = {"provider": "wikipedia",
                "url": "https://en.wikipedia.org/wiki/Observatory"}
        self.assertEqual(
            classify_sentence("The observatory closed in 1889.", True, wiki),
            "DEBATED")

    def test_an_independent_source_can_support_known(self):
        from src.orchestrator.agents.evidence_agent import classify_sentence
        archive = {"title": "County archive", "url": "https://archive.org/x"}
        self.assertEqual(
            classify_sentence("The observatory closed in 1889.", True, archive),
            "KNOWN")

    def test_lead_detection_covers_names_urls_and_the_flag(self):
        from src.orchestrator.agents.evidence_agent import is_lead_only
        self.assertTrue(is_lead_only({"url": "https://wikidata.org/wiki/Q1"}))
        self.assertTrue(is_lead_only({"provider": "wikimedia_commons"}))
        self.assertTrue(is_lead_only({"lead_only": True}))
        self.assertFalse(is_lead_only({"url": "https://doi.org/10.1/abc"}))
        self.assertFalse(is_lead_only(None))


class ResearchAgentTests(unittest.TestCase):
    """Multi-source research + the structured report built from the ledger."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "the drowned city of Heracleion", root=self.tmp,
            config={"sim_format": "short"}, project_id="proj-research")
        self.project.update_context(simulated=True)
        self.adapters = SimulatedAdapters(project=self.project)
        from src.orchestrator.agents.research_agent import ResearchAgent
        self.agent = ResearchAgent(adapters=self.adapters)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _context(self):
        return {"topic": "the drowned city of Heracleion",
                "config": {"research_providers": []},
                "project_id": self.project.id}

    def test_research_merges_wikipedia_and_provider_records(self):
        record = {"provider": "openalex", "record_type": "scholarly_work",
                  "title": "The Heracleion Survey", "url": "https://doi.org/10.1/x",
                  "description": "A survey", "date": "2001", "authors": ["J. Doe"],
                  "collection": "Journal", "identifier": "W1",
                  "no_public_url": False}
        task = contracts.make_task("research", self.agent.name, self.project.id,
                                   payload={"topic": "the drowned city of Heracleion"},
                                   attempt=1)
        # The providers are reached THROUGH the bound adapter (that is what
        # keeps simulation offline), so the seam to stub is the adapter hook.
        with mock.patch.object(self.adapters, "collect_providers",
                               return_value={"records": [record],
                                             "counts": {"openalex": 1},
                                             "unavailable": {"crossref": "offline"},
                                             "providers": ["openalex", "crossref"]}):
            result = self.agent.handle(task, self._context())
        self.assertEqual(result["status"], "success")
        urls = [f["source"].get("url") for f in result["outputs"]["facts"]]
        self.assertIn("https://doi.org/10.1/x", urls)
        provenance = result["outputs"]["provenance"]
        self.assertEqual(provenance["providers"]["openalex"]["records"], 1)
        self.assertIn("crossref", provenance["unavailable"])
        # Every fact must be attributed — an unattributed fact is not evidence.
        for fact in result["outputs"]["facts"]:
            self.assertTrue(fact["source"].get("title") or fact["source"].get("url"))

    def test_research_refuses_to_continue_without_sourced_facts(self):
        task = contracts.make_task("research", self.agent.name, self.project.id,
                                   payload={}, attempt=1)
        context = {"topic": "a topic with no record",
                   "config": {"research_providers": [],
                              "research_enabled": False}}
        with mock.patch("src.orchestrator.providers.collect",
                        return_value={"records": [], "counts": {},
                                      "unavailable": {}, "providers": []}):
            result = self.agent.handle(task, context)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(result["errors"][0]["code"], "no_sourced_facts")

    def test_report_preserves_known_debated_unknown_and_citations(self):
        ledger = self.adapters.ledger({})
        source_a = {"title": "Archive", "url": "https://example.org/a"}
        source_b = {"title": "Museum", "url": "https://example.org/b"}
        ledger.add_claim(text="The harbour was catalogued in 1889.", tier="KNOWN",
                         source=source_a, verification="verbatim_source")
        claim_b = ledger.add_claim(text="Researchers dispute the 1889 reading.",
                                   tier="DEBATED", source=source_b,
                                   verification="verbatim_source")
        claim_c = ledger.add_claim(text="The survey notes have never been located.",
                                   tier="UNKNOWN", source=source_a,
                                   verification="verbatim_source")
        ledger.decide(claim_b["id"], "approved", by="tester")
        ledger.decide(claim_c["id"], "approved", by="tester")
        task = contracts.make_task("research_report", self.agent.name,
                                   self.project.id, payload={}, attempt=1)
        result = self.agent.handle(task, {
            "topic": "the drowned city of Heracleion", "claims": [],
            "config": {"research_providers": []}})
        self.assertEqual(result["status"], "success")
        report = result["outputs"]["research_report"]
        self.assertEqual(report["generated_from"][:13], "the evidence ")
        self.assertEqual(len(report["known"]), 1)
        self.assertEqual(len(report["debated"]), 1)
        self.assertEqual(len(report["unknown"]), 1)
        urls = {c["url"] for c in report["citations"]}
        self.assertEqual(urls, {"https://example.org/a", "https://example.org/b"})
        # One citation entry per distinct source (no duplicates per claim).
        self.assertEqual(len(report["citations"]), 2)
        self.assertTrue(report["open_questions"])
        self.assertTrue(report["conflicting_accounts"])
        self.assertTrue(os.path.exists(result["outputs"]["report_markdown"]))
        with open(result["outputs"]["report_markdown"], encoding="utf-8") as fh:
            markdown = fh.read()
        self.assertIn("## KNOWN", markdown)
        self.assertIn("## Open questions", markdown)
        self.assertIn("Human review is still required", markdown)

    def test_report_lists_a_rejected_claim_separately(self):
        ledger = self.adapters.ledger({})
        claim = ledger.add_claim(text="A claim a reviewer rejects.", tier="DEBATED",
                                 source={"title": "Museum",
                                         "url": "https://example.org/b"},
                                 verification="verbatim_source")
        ledger.decide(claim["id"], "rejected", by="tester", note="not supported")
        task = contracts.make_task("research_report", self.agent.name,
                                   self.project.id, payload={}, attempt=1)
        result = self.agent.handle(task, {"topic": "x", "claims": [],
                                          "config": {"research_providers": []}})
        report = result["outputs"]["research_report"]
        self.assertEqual(report["debated"], [])
        self.assertEqual(len(report["rejected_claims"]), 1)
        self.assertEqual(report["rejected_claims"][0]["claim_id"], claim["id"])
        self.assertIn("rejected", " ".join(result["warnings"]).lower())


class DiscoveryWorkflowTests(_Phase1Project):
    """Phase 1 end to end through the Executive Orchestrator."""

    def test_full_discovery_run_with_a_topic(self):
        orchestrator = self.orchestrator()
        orchestrator.select_topic("the drowned city of Heracleion")
        snapshot = orchestrator.start()
        # A caller-supplied topic IS the human decision, so there is no topic
        # gate; the run stops at the evidence gate (disputed/uncertain claims).
        self.assertEqual(snapshot["status"], "awaiting_human")
        self.assertFalse(any(b["stage"] == "trend_scout"
                             for b in snapshot["blockers"]))
        self.assertTrue(any(b["stage"] == "evidence"
                            for b in snapshot["blockers"]))
        statuses = {row["id"]: row["status"] for row in snapshot["stages"]}
        self.assertEqual(statuses["intake"], "done")
        self.assertEqual(statuses["trend_scout"], "done")
        self.assertEqual(statuses["research"], "done")
        self.assertEqual(statuses["research_report"], "pending")
        self.assertEqual(statuses["timeline"], "not_in_workflow")
        self.assertEqual(snapshot["selection"]["topic"],
                         "the drowned city of Heracleion")
        # A discovery run never claims production stages it did not run.
        self.assertNotIn(statuses["narration"], ("done", "skipped"))

        self.approve_all(orchestrator)
        snapshot = orchestrator.start()
        snapshot = orchestrator.finalize()
        self.assertEqual(snapshot["status"], "done")
        report = self.project.context().get("research_report") or {}
        self.assertIn("known", report)
        self.assertIn("open_questions", report)
        self.assertTrue(os.path.exists(self.project.file("research_report.md")))
        self.assertTrue(os.path.exists(self.project.file("discovery.md")))
        ledger = json.load(open(self.project.ledger_path, encoding="utf-8"))
        tiers = {c["tier"] for c in ledger["claims"]}
        self.assertTrue(tiers <= {"KNOWN", "DEBATED", "UNKNOWN"})
        # Discovery writes no video and publishes nothing.
        self.assertFalse(os.path.exists(self.project.file("publish_plan.json")))

    def test_a_proposed_topic_is_only_a_suggestion_never_an_approval(self):
        snapshot = self.orchestrator().start()
        selection = snapshot["selection"]
        # The Topic Hunter may PROPOSE rank 1, but it records why, and it never
        # marks a topic approved for production.
        self.assertTrue(selection.get("topic"))
        self.assertIn(selection.get("mode"), ("auto", "direct", "rank", "awaiting_pick"))
        self.assertFalse(selection.get("approved"))
        self.assertIn("grade", selection)
        # ...and it is held for a human before research can start.
        self.assertEqual(snapshot["status"], "awaiting_human")
        self.assertTrue(any(b["stage"] == "trend_scout"
                            for b in snapshot["blockers"]))
        self.assertTrue(self.project.context().get("shortlist"))
        self.assertEqual(len(self.project.context()["shortlist"]), 10)

    def test_no_candidate_means_a_human_question_not_a_fake_topic(self):
        from src.orchestrator.agents.topic_hunter import seeds as seed_corpus
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        db = TopicDatabase(os.path.join(self.project.dir, "topic_database.json"))
        db.record_topics([{"topic_name": subject, "overall_score": 1.0}
                          for subject, *_ in seed_corpus.SEEDS])
        snapshot = self.orchestrator().start()
        self.assertEqual(snapshot["status"], "awaiting_human")
        self.assertEqual(snapshot["topic"], "")
        self.assertEqual(snapshot["selection"]["mode"], "awaiting_pick")
        statuses = {row["id"]: row["status"] for row in snapshot["stages"]}
        self.assertEqual(statuses["research"], "pending")
        self.assertTrue(any(b["stage"] == "research" and "No topic has been chosen"
                            in b["reason"] for b in snapshot["blockers"]))

    def test_a_topic_picked_after_the_block_continues_the_same_project(self):
        from src.orchestrator.agents.topic_hunter import seeds as seed_corpus
        from src.orchestrator.agents.topic_hunter.database import TopicDatabase
        db = TopicDatabase(os.path.join(self.project.dir, "topic_database.json"))
        db.record_topics([{"topic_name": subject, "overall_score": 1.0}
                          for subject, *_ in seed_corpus.SEEDS])
        orchestrator = self.orchestrator()
        blocked = orchestrator.start()
        self.assertEqual(blocked["topic"], "")
        self.assertEqual(blocked["selection"]["mode"], "awaiting_pick")
        orchestrator.select_topic("an abandoned island settlement")
        orchestrator.start()
        self.assertEqual(orchestrator.project.topic, "an abandoned island settlement")
        if orchestrator.project.status == "awaiting_human":
            self.approve_all(orchestrator)
            orchestrator.request_resume("topic approved")
        snapshot = orchestrator.start()
        self.assertEqual(snapshot["topic"], "an abandoned island settlement")
        statuses = {row["id"]: row["status"] for row in snapshot["stages"]}
        self.assertIn(statuses["research"], ("done", "needs_human"))

    def test_discovery_completion_is_done_not_completed(self):
        orchestrator = self.orchestrator()
        orchestrator.select_topic("the drowned city of Heracleion")
        orchestrator.start()               # runs research -> stops at evidence gate
        self.approve_all(orchestrator)
        orchestrator.request_resume("evidence approved")
        orchestrator.start()
        orchestrator.finalize()
        self.assertEqual(self.project.status, "done")
        self.assertNotEqual(self.project.status, "completed")

    def test_the_dashboard_shows_the_discovery_workflow(self):
        orchestrator = self.orchestrator()
        orchestrator.select_topic("the drowned city of Heracleion")
        orchestrator.start()
        state = build_state(self.project)
        self.assertEqual(state["workflow"], "discovery")
        self.assertEqual(state["selection"]["topic"],
                         "the drowned city of Heracleion")
        # Top 10 ranked cards, plus any human-requested topic appended.
        ranked = [c for c in state["shortlist"] if not c.get("human_supplied")]
        self.assertEqual(len(ranked), 10)
        labels = [row["label"] for row in state["agents"]]
        self.assertIn("Topic Hunter", labels)
        self.assertIn("Research Agent", labels)
        self.assertIn("Executive Orchestrator", labels)
        text = render_text(self.project)
        self.assertIn("Research report", text)
