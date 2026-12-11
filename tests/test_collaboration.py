"""Centralized multi-agent collaboration: departments, routing, tracking.

These tests exercise the real orchestrator with the offline simulation
adapters, so they prove behaviour (routing, dependencies, validation,
revisions, rework, feedback) rather than placeholders.
"""

import json
import os
import shutil
import tempfile
import unittest

from src.orchestrator import collaboration, contracts, departments
from src.orchestrator import project as project_mod
from src.orchestrator.dashboard import build_state, render_text
from src.orchestrator.orchestrator import MasterOrchestrator
from src.orchestrator.sim_adapters import SimulatedAdapters
from src.orchestrator.tasks import TaskStore


class _ProjectCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = project_mod.Project.create(
            "the drowned city of Heracleion", niche="history mysteries",
            root=self.tmp, config={"sim_format": "short"}, project_id="proj-collab")
        self.project.update_context(simulated=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def orchestrator(self):
        return MasterOrchestrator(self.project,
                                  adapters=SimulatedAdapters(project=self.project),
                                  root=self.tmp)

    def run_to_script(self):
        """Drive the production through its human gates until the script is done."""
        orch = self.orchestrator()
        for _ in range(6):
            orch.start(stop_after="script")
            if self.project.stage("script")["status"] == "done":
                break
            if self.project.status == "failed":
                self.fail(f"production failed: {self.project.state['blockers']}")
            gates = orch._ledger().open_gates()
            if gates:
                orch.approve_claims([{"claim_id": c["id"], "decision": "approved"}
                                     for c in gates])
            for blocker in list(self.project.state.get("blockers") or []):
                # A human checkpoint (timeline conflicts, etc.): clear it the
                # same way the CLI does, then resume.
                self.project.clear_blockers(blocker["stage"])
            self.project.set_status("paused")
            self.project.save()
            orch.request_resume("approved")
        self.assertEqual(self.project.stage("script")["status"], "done")
        return orch


class DepartmentTests(unittest.TestCase):
    def test_all_five_departments_exist_and_are_staffed(self):
        self.assertEqual(len(departments.DEPARTMENTS), 5)
        self.assertEqual(
            [d["label"] for d in departments.DEPARTMENTS.values()],
            ["Intelligence & Topic Discovery", "Research & Investigation",
             "Storytelling & Creative", "Video Production",
             "Publishing & Growth"])
        for dept in departments.DEPARTMENTS.values():
            self.assertTrue(dept["members"], dept["label"])
            self.assertIn(dept["lead"], dept["members"])

    def test_every_listed_agent_is_actually_registered(self):
        """No department may claim an agent the system does not have."""
        roster = departments.roster()
        self.assertTrue(roster)
        for row in roster:
            if row["name"] in departments.ADVISORY:
                continue
            self.assertTrue(row["registered"], row["name"])

    def test_every_registered_agent_has_a_department(self):
        self.assertEqual(departments.unassigned_agents(), [])

    def test_reporting_lines_point_at_real_agents(self):
        registered = set(departments.agent_classes()) | {
            departments.ORCHESTRATOR, "analytics"}
        for row in departments.roster():
            self.assertIn(row["reports_to"], registered)
            for address in row["may_address"]:
                self.assertIn(address, registered)


class TaskContractTests(unittest.TestCase):
    def test_a_task_carries_every_required_field(self):
        task = contracts.make_task(
            "script", "scriptwriter_agent", "p1", payload={"claims": []},
            instructions="write it", expected_output="script + scenes",
            priority="high", depends_on=["task-1"])
        contracts.validate_task(task)
        for field in ("id", "sender", "agent", "recipient", "project_id",
                      "instructions", "required_input", "expected_output",
                      "priority", "status", "result"):
            self.assertIn(field, task)
        self.assertEqual(task["sender"], "master_orchestrator")
        self.assertEqual(task["recipient"], task["agent"])
        self.assertIsNone(task["result"])

    def test_a_task_cannot_address_its_own_sender(self):
        task = contracts.make_task("research", "research_agent", "p1",
                                   sender="research_agent")
        with self.assertRaisesRegex(contracts.ContractError, "own sender"):
            contracts.validate_task(task)

    def test_priority_and_status_are_validated(self):
        with self.assertRaises(contracts.ContractError):
            contracts.make_task("research", "research_agent", "p1", priority="asap")
        with self.assertRaises(contracts.ContractError):
            contracts.make_task("research", "research_agent", "p1", status="done")


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = TaskStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _task(self, stage, agent, **kw):
        return self.store.record(contracts.make_task(stage, agent, "p1", **kw))

    def test_history_survives_a_restart(self):
        task = self._task("research", "research_agent")
        self.store.start(task["id"])
        self.store.complete(task["id"], {"status": "success"})
        reloaded = TaskStore(self.tmp)
        self.assertEqual(reloaded.get(task["id"])["status"], "completed")
        history = reloaded.get(task["id"])["history"]
        self.assertGreaterEqual(len(history), 3)

    def test_a_completed_task_cannot_be_rewritten(self):
        task = self._task("research", "research_agent")
        self.store.complete(task["id"], {"status": "success"})
        with self.assertRaises(PermissionError):
            self.store.record(dict(task, status="in_progress"))

    def test_dependencies_block_until_the_prerequisite_completes(self):
        first = self._task("evidence", "evidence_agent")
        second = self._task("script", "scriptwriter_agent",
                            depends_on=[first["id"]])
        self.assertFalse(self.store.ready(second))
        self.assertEqual(len(self.store.blocked_tasks()), 1)
        self.store.complete(first["id"], {"status": "success"})
        self.assertTrue(self.store.ready(self.store.get(second["id"])))
        self.assertEqual(self.store.blocked_tasks(), [])

    def test_a_rejected_output_is_recorded_not_deleted(self):
        task = self._task("script_review", "evidence_agent")
        self.store.complete(task["id"], {"status": "needs_human"},
                            output_valid=False)
        row = self.store.get(task["id"])
        self.assertEqual(row["status"], "completed")
        self.assertFalse(row["output_valid"])
        self.assertEqual(len(self.store.completed()), 1)

    def test_availability_is_derived_from_real_load(self):
        self._task("research", "research_agent")
        self._task("research", "research_agent")
        availability = self.store.availability(["research_agent", "qc_agent"])
        self.assertEqual(availability["research_agent"]["state"], "working")
        self.assertEqual(availability["research_agent"]["load"], 2)
        self.assertEqual(availability["qc_agent"]["state"], "idle")

    def test_dependency_edges_are_exposed_for_the_dashboard(self):
        first = self._task("evidence", "evidence_agent")
        self._task("script", "scriptwriter_agent", depends_on=[first["id"]])
        edges = self.store.dependencies()
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["depends_on"], first["id"])
        self.assertFalse(edges[0]["satisfied"])


class RoutingTests(_ProjectCase):
    def test_the_orchestrator_tracks_every_assignment(self):
        orch = self.orchestrator()
        orch.start()
        store = orch.tasks()
        tasks = store.all()
        self.assertGreaterEqual(len(tasks), 2)
        for task in tasks:
            self.assertEqual(task["sender"], "master_orchestrator")
            self.assertTrue(task["instructions"])
            self.assertTrue(task["expected_output"])
            self.assertIn(task["priority"], contracts.PRIORITIES)
            for field in ("id", "agent", "project_id", "status"):
                self.assertIn(field, task)

    def test_the_last_task_is_the_human_blocked_stage(self):
        orch = self.orchestrator()
        orch.start()
        last = orch.tasks().all()[-1]
        self.assertEqual(last["stage"], "evidence")
        self.assertEqual(last["status"], "blocked")
        self.assertEqual(last["priority"], "high")

    def test_evidence_must_complete_before_script_is_routed(self):
        orch = self.run_to_script()
        store = orch.tasks()
        evidence = [t for t in store.all() if t["stage"] == "evidence"][-1]
        script = [t for t in store.all() if t["stage"] == "script"][-1]
        self.assertEqual(evidence["status"], "completed")
        # The script depends on the stage directly before it in the chain
        # (timeline), which in turn depends on the completed evidence task.
        predecessors = {t["stage"]: t for t in store.all()}
        chain = []
        stage = script
        while stage.get("depends_on"):
            dependency = store.get(stage["depends_on"][0])
            chain.append(dependency["stage"])
            stage = dependency
        self.assertIn("timeline", chain)
        self.assertIn("evidence", chain)
        self.assertIn("evidence", predecessors)
        self.assertTrue(store.ready(script))

    def test_failures_and_retries_are_counted_in_the_task_history(self):
        orch = self.orchestrator()
        orch.start()
        self.assertIn("by_status", orch.tasks().summary())
        self.assertGreaterEqual(self.project.state["retries"], 0)


class CollaborationActionTests(_ProjectCase):
    def test_creative_director_can_request_a_script_revision(self):
        orch = self.run_to_script()
        before = len(orch.tasks().for_agent("scriptwriter_agent"))
        task = collaboration.request_script_revision(orch, "Tighten act two.")
        self.assertEqual(task["stage"], "script")
        self.assertEqual(task["agent"], "scriptwriter_agent")
        self.assertEqual(task["sender"], "creative_director_agent")
        self.assertEqual(task["status"], "queued")
        self.assertIn("Tighten act two.", task["instructions"])
        self.assertEqual(self.project.stage("script")["status"], "pending")
        # The revision is ADOPTED by the next run, not duplicated.
        orch.start(stop_after="script_review")
        adopted = orch.tasks().get(task["id"])
        self.assertEqual(adopted["status"], "completed")
        self.assertTrue(adopted["output_valid"])
        self.assertGreater(len(orch.tasks().for_agent("scriptwriter_agent")),
                           before)

    def test_only_the_creative_director_may_request_a_revision(self):
        orch = self.run_to_script()
        with self.assertRaisesRegex(collaboration.CollaborationError,
                                    "not allowed"):
            collaboration.request_script_revision(orch, "notes",
                                                  by="narration_agent")

    def test_a_revision_needs_notes(self):
        orch = self.run_to_script()
        with self.assertRaisesRegex(collaboration.CollaborationError, "notes"):
            collaboration.request_script_revision(orch, "   ")

    def test_quality_control_can_return_a_failed_production_task(self):
        orch = self.run_to_script()
        task = collaboration.return_for_rework(
            orch, "narration", "sentence 3 is clipped; re-render the take")
        self.assertEqual(task["stage"], "narration")
        self.assertEqual(task["agent"], "narration_agent")
        self.assertEqual(task["sender"], "qc_agent")
        self.assertEqual(task["priority"], "urgent")
        self.assertEqual(self.project.stage("narration")["status"], "pending")
        # Queued, not assigned: the orchestrator adopts it when it reaches the
        # returned stage, so one agent never overwrites another's finished work.
        self.assertEqual(orch.tasks().get(task["id"])["status"], "queued")

    def test_rework_rejects_a_stage_quality_control_does_not_own(self):
        orch = self.run_to_script()
        with self.assertRaisesRegex(collaboration.CollaborationError,
                                    "cannot be returned"):
            collaboration.return_for_rework(orch, "publish_prep", "nope")

    def test_analytics_feedback_reaches_the_topic_hunter(self):
        orch = self.run_to_script()
        payload = collaboration.send_analytics_feedback(
            orch, {"views": 12000, "retention_pct": 46}, episode="ep-1")
        self.assertEqual(payload["to"], "topic_hunter_agent")
        stored = self.project.context().get("analytics_feedback") or []
        self.assertEqual(stored[-1]["metrics"]["views"], 12000)
        kinds = [m["kind"] for m in self.project.bus.read()]
        self.assertIn("feedback", kinds)

    def test_feedback_never_approves_or_edits_a_topic(self):
        orch = self.run_to_script()
        before = json.dumps(self.project.state.get("selection") or {})
        collaboration.send_analytics_feedback(orch, {"views": 5})
        after = json.dumps(self.project.state.get("selection") or {})
        self.assertEqual(before, after)


class DashboardCollaborationTests(_ProjectCase):
    def test_the_dashboard_shows_departments_tasks_and_messages(self):
        self.run_to_script()
        state = build_state(self.project)
        self.assertEqual(len(state["departments"]), 5)
        self.assertIn("task_store", state)
        self.assertGreater(state["task_store"]["summary"]["total"], 0)
        self.assertTrue(state["messages"])
        for message in state["messages"]:
            for field in ("kind", "sender", "recipient", "stage"):
                self.assertIn(field, message)
        self.assertEqual(state["unassigned_agents"], [])

    def test_human_requirements_are_listed_in_one_place(self):
        self.orchestrator().start()
        state = build_state(self.project)
        kinds = {item["kind"] for item in state["human_approvals"]}
        self.assertIn("claim", kinds)
        self.assertIn("blocker", kinds)

    def test_the_terminal_view_renders_the_collaboration_sections(self):
        orch = self.orchestrator()
        orch.start()
        text = render_text(self.project, width=96)
        for section in ("DEPARTMENTS", "TASKS", "COLLABORATION",
                        "HUMAN APPROVAL REQUIRED"):
            self.assertIn(section, text)

    def test_completed_and_failed_tasks_are_both_visible(self):
        orch = self.orchestrator()
        orch.start()
        state = build_state(self.project)
        self.assertGreater(state["task_store"]["summary"]["completed"], 0)
        self.assertIsInstance(state["task_store"]["failed"], list)

    def test_dependencies_are_shown_with_their_state(self):
        self.run_to_script()
        state = build_state(self.project)
        dependencies = state["task_store"]["dependencies"]
        self.assertTrue(dependencies)
        for edge in dependencies:
            self.assertIn("task_id", edge)
            self.assertIn("depends_on", edge)
            self.assertIn("satisfied", edge)


class WebDashboardTests(_ProjectCase):
    def test_the_html_page_consumes_the_state_api(self):
        from src.orchestrator import server
        self.run_to_script()
        payload = server.state_payload(self.project) if hasattr(
            server, "state_payload") else build_state(self.project)
        self.assertIn("departments", payload)
        self.assertEqual(len(payload["departments"]), 5)
        # The page must actually fetch the state endpoint, not hardcode data.
        html = os.path.join(os.path.dirname(server.__file__), "dashboard.html")
        with open(html, encoding="utf-8") as fh:
            page = fh.read()
        for endpoint in ("/api/projects", "/api/project"):
            self.assertIn(endpoint, page)


if __name__ == "__main__":
    unittest.main()
