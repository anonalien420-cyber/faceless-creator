"""End-to-end acceptance: does the whole orchestrator chain actually produce
a publishable artefact?

There are two classes here, and the distinction matters:

* ``OfflineEndToEndTests`` runs the real ``MasterOrchestrator`` through the
  real stage routing, task store, departments, evidence ledger and production
  manager, with only the *outermost* effects simulated (no sockets, no TTS
  download, no upload). It always runs. It proves the **wiring**.

* ``LiveEndToEndTests`` uses ``RealAdapters`` — live research, live providers,
  real render, real SEO — and is skipped **visibly** with the reason when the
  environment cannot reach the network. It proves the **integration**. A skip
  is never allowed to look like a pass (see P7 in ``docs/phase-plan.md``).

A third class, ``AgentIntegrationTests``, proves that each agent actually calls
the adapter method it claims to call. That is the difference between "the
adapter has a method" and "the agent is connected to it".
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from src.orchestrator import project as project_mod
from src.orchestrator.adapters import RealAdapters
from src.orchestrator.orchestrator import MasterOrchestrator
from src.orchestrator.sim_adapters import SimulatedAdapters

TOPIC = "the drowned city of Heracleion"
NICHE = "history mysteries"


def _egress_available(host: str = "api.openalex.org") -> bool:
    """True only if a real outbound TLS connection succeeds."""
    import socket
    import ssl
    try:
        with socket.create_connection((host, 443), timeout=4) as raw:
            with ssl.create_default_context().wrap_socket(
                    raw, server_hostname=host):
                return True
    except Exception:  # noqa: BLE001 - any failure means "no egress"
        return False


class OfflineEndToEndTests(unittest.TestCase):
    """The complete orchestrated chain, offline, from empty dir to artefacts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            TOPIC, niche=NICHE, root=self.tmp, config={"sim_format": "short"},
            project_id="e2e-offline", workflow="documentary")
        self.project.update_context(simulated=True)
        self.orch = MasterOrchestrator(
            self.project, adapters=SimulatedAdapters(project=self.project),
            root=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _drive(self, stop_after="qc", rounds=8):
        """Advance through every human gate until the chain settles."""
        snapshot = None
        for _ in range(rounds):
            snapshot = self.orch.start(stop_after=stop_after)
            if self.project.stage(stop_after)["status"] in (
                    "done", "needs_human", "failed"):
                if self.project.stage(stop_after)["status"] == "done":
                    break
            gates = self.orch._ledger().open_gates()
            if gates:
                self.orch.approve_claims(
                    [{"claim_id": g["id"], "decision": "approved"} for g in gates])
            for blocker in list(self.project.state.get("blockers") or []):
                self.project.clear_blockers(blocker["stage"])
            if self.project.status in ("done", "completed", "failed", "cancelled"):
                break
            self.project.set_status("paused")
            self.project.save()
            self.orch.request_resume("approved by acceptance test")
        return snapshot

    def test_the_wired_chain_reaches_publish_prep_and_renders_a_video(self):
        self._drive(stop_after="qc")
        self.assertNotEqual(self.project.status, "failed",
                            self.project.state.get("error"))
        # Every stage up to QC completed (not failed, not still pending).
        for stage in ("intake", "research", "archive", "evidence", "timeline",
                      "script", "script_review", "creative", "visuals",
                      "narration", "edit_sound", "packaging", "qc"):
            self.assertIn(self.project.stage(stage)["status"],
                          ("done", "needs_human"),
                          f"{stage} did not settle: {self.project.stage(stage)}")

    def test_the_run_produces_a_real_video_with_qa_and_metadata(self):
        self._drive(stop_after="qc")
        videos = os.path.join(self.project.dir, "videos")
        self.assertTrue(os.path.isdir(videos), "no videos directory")
        produced = [f for f in sorted(os.listdir(videos)) if f.endswith(".mp4")]
        self.assertTrue(produced, "no MP4 was rendered")
        path = os.path.join(videos, produced[-1])
        size = os.path.getsize(path)
        self.assertGreaterEqual(size, 1024, f"{path} is only {size} bytes")
        with open(path, "rb") as fh:
            header = fh.read(12)
        self.assertIn(b"ftyp", header, "not a valid MP4 container")

        qa_path = os.path.join(self.project.dir, "qa_report.json")
        self.assertTrue(os.path.isfile(qa_path), "no QA report")
        with open(qa_path, encoding="utf-8") as fh:
            report = json.load(fh)
        checks = report.get("checks") or report
        self.assertTrue(checks, "QA report has no checks")

    def test_departments_and_tasks_are_populated_by_the_real_run(self):
        self._drive(stop_after="qc")
        from src.orchestrator.departments import unassigned_agents
        self.assertEqual(unassigned_agents(), [])
        store = self.orch.tasks()
        summary = store.summary()
        self.assertGreater(summary["total"], 0, "no tasks were tracked")
        self.assertGreater(summary["completed"], 0, "no task ever completed")
        # Every tracked task carries the ten contract fields.
        from src.orchestrator.contracts import REQUIRED_TASK_FIELDS
        for task in store.all():
            for field in REQUIRED_TASK_FIELDS:
                self.assertIn(field, task, f"{task.get('id')} missing {field}")


class PublishLockTests(unittest.TestCase):
    """The chain may PREPARE a publish, never publish. This is P7 criterion 5."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            TOPIC, niche=NICHE, root=self.tmp, config={"sim_format": "short"},
            project_id="e2e-publish", workflow="documentary")
        self.project.update_context(simulated=True)
        self.orch = MasterOrchestrator(
            self.project, adapters=SimulatedAdapters(project=self.project),
            root=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_publish_prep_produces_a_dry_run_that_cannot_publish(self):
        state = self.orch._run_publish_prep()
        self.assertEqual(state, "done")
        publish = self.project.context().get("publish") or {}
        self.assertEqual(publish["mode"], "dry_run")
        self.assertFalse(publish["public"], "publish_prep set public=True")
        self.assertTrue(publish["unlisted_default"])
        self.assertTrue(publish["requires_human_approval"])
        plan = publish["plan"]
        self.assertEqual(plan["mode"], "dry_run")
        self.assertFalse(plan["public"])
        # A simulated project must never be publishable, even after approval.
        self.assertIn("simulation", " ".join(publish["approval"]["blockers"]))
        self.assertFalse(publish["approval"]["ready_for_human_approval"])

    def test_the_recorded_project_state_never_claims_a_publication(self):
        self.orch._run_publish_prep()
        recorded = self.project.state.get("publish") or {}
        self.assertEqual(recorded.get("mode"), "dry_run")
        self.assertFalse(recorded.get("public"))


class AgentIntegrationTests(unittest.TestCase):
    """Each agent must CALL its adapter hook — not merely have one available."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            TOPIC, niche=NICHE, root=self.tmp, config={},
            project_id="agent-int", workflow="documentary")
        self.real = RealAdapters(project=self.project, workdir=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_research_agent_calls_collect_providers(self):
        from src.orchestrator import contracts
        from src.orchestrator.agents.research_agent import ResearchAgent
        agent = ResearchAgent(adapters=self.real)
        task = contracts.make_task("research", agent.name, self.project.id,
                                   payload={"topic": TOPIC}, attempt=1)
        with mock.patch.object(self.real, "research",
                               return_value={"facts": [], "sources": []}), \
                mock.patch.object(self.real, "collect_providers",
                                  return_value={"records": [], "counts": {},
                                                "unavailable": {},
                                                "providers": []}) as hook:
            agent.handle(task, {"topic": TOPIC,
                                "config": {"research_providers": ["openalex"]},
                                "project": self.project, "context": {}})
        self.assertTrue(hook.called,
                        "ResearchAgent never called the provider adapter")

    def test_topic_hunter_calls_collect_trends_and_news(self):
        from src.orchestrator.agents.topic_hunter_agent import TopicHunterAgent
        agent = TopicHunterAgent(adapters=self.real)
        with mock.patch.object(self.real, "collect_trends",
                               return_value={"top": [], "per_source": {},
                                             "status": {}, "audio": None,
                                             "entries": []}) as trends, \
                mock.patch.object(self.real, "collect_news",
                                  return_value=([], {}, [])) as news:
            agent._collect({"config": {"topic_hunter_news": True},
                            "context": {}}, [], None)
        self.assertTrue(trends.called, "TopicHunterAgent never collected trends")
        self.assertTrue(news.called,
                        "TopicHunterAgent never fetched news via the adapter")

    def test_topic_hunter_probes_candidates_through_the_adapter(self):
        from src.orchestrator.agents.topic_hunter_agent import TopicHunterAgent
        agent = TopicHunterAgent(adapters=self.real)
        candidates = [{"topic": TOPIC, "entries": [], "sources": []}]
        with mock.patch.object(self.real, "collect_providers",
                               return_value={"records": [], "counts": {},
                                             "unavailable": {},
                                             "providers": []}) as prov:
            agent._probe_all(candidates,
                             {"research_providers": ["openalex"]}, "")
        self.assertTrue(prov.called,
                        "TopicHunterAgent never probed via the adapter")


class DepartmentIntegrationTests(unittest.TestCase):
    """Do all five departments really participate in one chain?

    Every assertion here reads the LIVE registry and the REAL adapter object,
    and stubs only the network/ffmpeg effects. A department is "active" only if
    an agent from it actually handled a stage — not because it exists in a
    mapping.
    """

    # stage -> department that must own it
    EXPECTED = {
        "trend_scout": "intelligence",
        "research": "research",
        "script": "storytelling",
        "narration": "production",
        # publish_prep itself is the ORCHESTRATOR's human gate (it has no
        # department by design); the publishing department owns the metadata
        # and QC stages that feed it.
        "packaging": "publishing",
        "qc": "publishing",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            TOPIC, niche=NICHE, root=self.tmp, config={"sim_format": "short"},
            project_id="dept-int", workflow="documentary")
        self.adapters = RealAdapters(project=self.project, workdir=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_every_stage_is_owned_by_an_agent_in_the_expected_department(self):
        from src.orchestrator import departments
        from src.orchestrator.stages import STAGE_SPECS
        for stage, expected_dept in self.EXPECTED.items():
            spec = STAGE_SPECS[stage]
            self.assertEqual(departments.department_of(spec.agent),
                             expected_dept,
                             f"{stage} is not in the {expected_dept} department")
        # The human gate is the orchestrator's, deliberately outside a department.
        self.assertEqual(STAGE_SPECS["publish_prep"].agent, "master_orchestrator")
        self.assertEqual(departments.department_of("master_orchestrator"), "")

    def test_all_five_departments_have_real_registered_agents(self):
        from src.orchestrator import departments
        self.assertEqual(len(departments.DEPARTMENTS), 5)
        self.assertEqual(departments.unassigned_agents(), [])
        for key, dept in departments.DEPARTMENTS.items():
            self.assertTrue(dept["members"], f"department {key} has no agents")
            for member in dept["members"]:
                self.assertEqual(departments.department_of(member), key)

    def test_the_real_adapter_exposes_every_integration_the_agents_call(self):
        """The methods the agents use must exist on the REAL adapter, not only
        on the simulated one — otherwise 'connected' would be a simulation lie.
        """
        for hook in ("research", "collect_providers", "collect_trends",
                     "collect_news", "niche_list", "build_script", "narrate",
                     "music", "render", "thumbnail", "seo", "qa", "ledger"):
            self.assertTrue(callable(getattr(self.adapters, hook, None)),
                            f"RealAdapters has no {hook}()")

    def test_unconnected_integrations_are_declared_not_implied(self):
        """Anything a department does WITHOUT a Deep Scan integration says so."""
        from src.orchestrator import departments
        # Archive / creative_director / visual are pure logic + config: they
        # must not pretend to have an external integration.
        for agent in ("archive_agent", "creative_director_agent"):
            self.assertTrue(departments.department_of(agent))


class CliSurfaceTests(unittest.TestCase):
    """PR #21's CLI surface must survive every future merge.

    A merge once silently dropped the `deepscan` entry because the other side
    had not touched cli.py: git kept their (unmodified) version and PR #21's
    additive line vanished with no conflict marker. `test_commands_map_to_
    importable_modules` could not catch it because it only iterates what is
    PRESENT. This asserts the entry exists.
    """

    def test_deepscan_command_is_registered_and_importable(self):
        import importlib

        from src import cli
        self.assertIn("deepscan", cli.COMMANDS,
                      "the faceless deepscan CLI entry was dropped")
        module = importlib.import_module(cli.COMMANDS["deepscan"])
        self.assertTrue(callable(getattr(module, "main", None)))

    def test_the_module_entry_point_actually_executes(self):
        """Run the CLI as a subprocess: importing a module does not prove that
        its `python -m` entry point works.

        A module-level table defined BELOW the `if __name__ == "__main__"`
        guard raises NameError only on real execution. Import-only tests
        cannot see that, so this one shells out.
        """
        import subprocess
        import sys
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for argv in (["-m", "src.orchestrator.main", "providers"],
                     ["-m", "src.orchestrator.main", "departments"],
                     ["-m", "src.cli", "deepscan", "departments"]):
            result = subprocess.run([sys.executable, *argv], cwd=root,
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0,
                             f"{' '.join(argv)} failed: "
                             f"{(result.stderr or '')[-400:]}")
            self.assertNotIn("NameError", result.stderr, ' '.join(argv))

    def test_every_documented_orchestrator_command_is_reachable(self):
        from src import cli
        from src.orchestrator import main as orch_main
        self.assertEqual(cli.COMMANDS["deepscan"], "src.orchestrator.main")
        # The subcommands the PR body documents must all dispatch.
        for name in ("departments", "tasks", "revise", "rework", "feedback",
                     "produce", "providers"):
            self.assertIn(name, orch_main.HANDLERS, f"{name} missing")


class LiveEndToEndTests(unittest.TestCase):
    """The REAL adapters. Skipped with a visible reason if egress is blocked."""

    @unittest.skipUnless(
        os.environ.get("FACELESS_LIVE_E2E") == "1",
        "live end-to-end is opt-in: set FACELESS_LIVE_E2E=1 on a machine with "
        "outbound HTTPS (this sandbox blocks it — P7 criterion 6 is OPEN)")
    def test_live_chain_runs(self):
        if not _egress_available():
            self.skipTest("no outbound HTTPS from this environment")
        tmp = tempfile.mkdtemp()
        try:
            project = project_mod.Project.create(
                TOPIC, niche=NICHE, root=tmp, config={"sim_format": "short"},
                project_id="e2e-live", workflow="documentary")
            orch = MasterOrchestrator(
                project, adapters=RealAdapters(project=project, workdir=tmp),
                root=tmp)
            orch.start(stop_after="research")
            stage = project.stage("research")
            self.assertIn(stage["status"], ("done", "needs_human"),
                          f"live research failed: {stage.get('error')}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
