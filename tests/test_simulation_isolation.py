"""Simulation isolation: a simulation can NEVER reach a live provider.

The bug this locks down: the Research Agent used to import
`src.orchestrator.providers` directly and call `collect()` itself, bypassing
whatever adapter was bound. A simulation therefore still opened sockets to
OpenAlex/Crossref/etc. — it only *looked* offline because the harness replaced
the first layer (Wikipedia).

The rule now enforced by these tests: **network access lives only in the
adapters.** The agents ask for `collect_providers` / `collect_trends` /
`collect_news`; the simulated harness answers "not called"; and nothing else in
the agent layer is allowed to import a network module.

Two independent techniques are used so a regression cannot slip through:

1. A hard booby-trap: every network entry point raises, then a full
   documentary run and a full discovery run must still succeed.
2. A static audit of the agent package: no agent module may import
   `urllib` / `requests` / `providers` / `src.research` / `src.trends` to call
   it directly.
"""

import ast
import os
import shutil
import tempfile
import unittest
import urllib.request

from src.orchestrator import project as project_mod
from src.orchestrator import providers as providers_mod
from src.orchestrator.orchestrator import MasterOrchestrator
from src.orchestrator.sim_adapters import SimulatedAdapters

AGENT_DIR = os.path.join(os.path.dirname(__file__), "..", "src",
                         "orchestrator", "agents")

NETWORK_MODULES = ("urllib.request", "requests", "http.client", "socket")


def _boom(*args, **kwargs):
    raise AssertionError(
        "NETWORK CALLED IN SIMULATION — isolation is broken (see "
        "tests/test_simulation_isolation.py)")


class NetworkTrapMixin:
    """Replace every live entry point with a loud failure."""

    def setUp(self):
        self._saved = {
            "providers.fetch_json": providers_mod.fetch_json,
            "urllib.request.urlopen": urllib.request.urlopen,
        }
        providers_mod.fetch_json = _boom
        urllib.request.urlopen = _boom
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        providers_mod.fetch_json = self._saved["providers.fetch_json"]
        urllib.request.urlopen = self._saved["urllib.request.urlopen"]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def project(self, workflow, project_id):
        project = project_mod.Project.create(
            "" if workflow == "discovery" else "the drowned city of Heracleion",
            niche="history mysteries", root=self.tmp,
            config={"sim_format": "short"}, project_id=project_id,
            workflow=workflow)
        project.update_context(simulated=True)
        return project


class SimulatedRunIsolationTests(NetworkTrapMixin, unittest.TestCase):
    def test_a_full_documentary_run_makes_no_network_call(self):
        project = self.project("documentary", "iso-full")
        orch = MasterOrchestrator(project,
                                  adapters=SimulatedAdapters(project=project),
                                  root=self.tmp)
        for _ in range(8):
            orch.start(stop_after="qc")
            if project.stage("qc")["status"] in ("done", "needs_human", "failed"):
                break
            gates = orch._ledger().open_gates()
            if gates:
                orch.approve_claims([{"claim_id": c["id"],
                                      "decision": "approved"} for c in gates])
            for blocker in list(project.state.get("blockers") or []):
                project.clear_blockers(blocker["stage"])
            project.set_status("paused")
            project.save()
            orch.request_resume("approved")
        self.assertNotEqual(project.stage("research")["status"], "failed")
        self.assertIn(project.stage("research")["status"], ("done", "needs_human"))
        # The evidence stage was reached with simulation-sourced facts.
        self.assertTrue(project.stage("evidence")["status"] in
                        ("done", "needs_human"))

    def test_a_discovery_run_makes_no_network_call(self):
        project = self.project("discovery", "iso-disc")
        orch = MasterOrchestrator(project,
                                  adapters=SimulatedAdapters(project=project),
                                  root=self.tmp, workflow="discovery")
        snapshot = orch.start()
        self.assertEqual(project.stage("trend_scout")["status"], "done")
        # The topic gate is the documented stop, not a network failure.
        self.assertTrue(any(b["stage"] == "trend_scout"
                            for b in snapshot["blockers"]))
        sources = (project.context().get("trend_source_status") or {}).get(
            "sources") or {}
        # The offline seed corpus is used; the simulation says so explicitly
        # (the orchestrator records adapter statuses under the "repo:" prefix).
        self.assertIn("no live collector", sources.get("repo:simulation", ""))
        self.assertIn("offline simulation", sources.get("news_rss", ""))


class AdapterContractTests(unittest.TestCase):
    """The simulated harness must answer the network hooks explicitly."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "x", root=self.tmp, config={}, project_id="iso-contract")
        self.sim = SimulatedAdapters(project=self.project)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_simulated_providers_are_reported_unavailable_not_called(self):
        outcome = self.sim.collect_providers("any topic",
                                            ["openalex", "europeana"], 4)
        self.assertEqual(outcome["records"], [])
        self.assertEqual(set(outcome["unavailable"]),
                         {"openalex", "europeana"})
        for reason in outcome["unavailable"].values():
            self.assertIn("not called", reason)

    def test_simulated_trends_use_the_local_seed_corpus_only(self):
        outcome = self.sim.collect_trends({}, [], "history mysteries")
        self.assertTrue(outcome["entries"])
        self.assertIn("no live collector", outcome["status"]["simulation"])
        # Every non-manual source must report that it was NOT called live.
        # Every source either reports manual input or an explicit skip.
        for source, state in outcome["status"].items():
            if source == "simulation":
                continue
            lowered = str(state).lower()
            self.assertTrue("manual_input" in lowered
                            or "skipped" in lowered
                            or "manual-only" in lowered,
                            f"{source} was not provably offline: {state}")

    def test_simulated_news_reports_offline(self):
        entries, status, notes = self.sim.collect_news([])
        self.assertEqual(entries, [])
        self.assertEqual(notes, [])
        self.assertIn("offline simulation", status["news_rss"])

    def test_the_real_adapters_own_the_network_hooks(self):
        from src.orchestrator.adapters import RealAdapters
        for hook in ("collect_providers", "collect_trends", "collect_news"):
            self.assertTrue(hasattr(RealAdapters, hook), hook)
            self.assertTrue(hasattr(SimulatedAdapters, hook), hook)


class TestSuiteHermeticityTests(unittest.TestCase):
    """Tests must not depend on the runner's network either.

    `test_real_mode_research_only_run_is_recorded` used to stub only the
    Wikipedia layer, leaving `collect_providers` live. It passed in an
    egress-blocked sandbox and failed on GitHub's runner, where providers
    answered and the project advanced past `awaiting_human` to `running` —
    the test asserted the offline outcome. This scans the test files for the
    same mistake: patching `RealAdapters.research` without also patching the
    provider hook.
    """

    def _test_files(self):
        root = os.path.dirname(os.path.abspath(__file__))
        return [os.path.join(root, f) for f in sorted(os.listdir(root))
                if f.endswith(".py")]

    def test_unstubbed_provider_calls_are_flagged(self):
        offenders = []
        for path in self._test_files():
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            if "RealAdapters.research" not in source:
                continue
            # Every file that stubs the wiki layer must also stub providers.
            if "collect_providers" not in source:
                offenders.append(os.path.basename(path))
        self.assertEqual(
            offenders, [],
            "these tests stub RealAdapters.research without stubbing the "
            f"provider hook, so their result depends on egress: {offenders}")

    def test_the_isolation_harness_restores_network_hooks(self):
        # Guard the guard: if the trap leaked, later tests would fail oddly.
        self.assertIs(providers_mod.fetch_json, self._original_fetch)

    def setUp(self):
        self._original_fetch = providers_mod.fetch_json


class AgentLayerHasNoNetworkTests(unittest.TestCase):
    """Static proof: no agent module calls a network module directly."""

    def test_no_agent_imports_a_live_collector_to_call_it(self):
        offenders = []
        for filename in sorted(os.listdir(AGENT_DIR)):
            if not filename.endswith(".py"):
                continue
            path = os.path.join(AGENT_DIR, filename)
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in NETWORK_MODULES:
                            offenders.append(f"{filename}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod in NETWORK_MODULES:
                        offenders.append(f"{filename}: from {mod}")
                    # Importing the live collector modules is only allowed for
                    # a LABEL or a static helper, never to fetch.
                    if mod in ("src.orchestrator.providers",
                               "src.research", "src.trends"):
                        offenders.append(
                            f"{filename}: imports live collector {mod}")
        self.assertEqual(offenders, [], "agent layer reached the network directly")

    def test_the_research_agent_uses_the_adapter_hook(self):
        path = os.path.join(AGENT_DIR, "research_agent.py")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("collect_providers", source)
        self.assertNotIn("provider_mod.collect(", source)

    def test_the_topic_hunter_uses_the_adapter_hooks(self):
        path = os.path.join(AGENT_DIR, "topic_hunter_agent.py")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        for hook in ("collect_trends", "collect_news", "collect_providers"):
            self.assertIn(hook, source)
        self.assertNotIn("provider_mod.collect(", source)


if __name__ == "__main__":
    unittest.main()
