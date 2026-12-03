import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import run, script


class ScriptReviewGateTests(unittest.TestCase):
    def test_configured_review_gate_defaults_on_and_can_be_overridden(self):
        args = SimpleNamespace(review_scripts=False, skip_script_review=False)
        self.assertTrue(run.script_review_required(args, {"script_review_required": True}))
        args.skip_script_review = True
        self.assertFalse(run.script_review_required(args, {"script_review_required": True}))
        args.skip_script_review = False
        args.review_scripts = True
        self.assertTrue(run.script_review_required(args, {}))

    def test_reviewed_script_passes_pre_narration_validation(self):
        fact_data = [
            {"text": "The observatory opened in 1897.",
             "source": {"title": "Observatory history", "url": "https://example.org/history"}},
            {"text": "The original dome is still in use.",
             "source": {"title": "Engineering archive", "url": "https://example.org/archive"}},
        ]
        draft = script.build_narrative_script("the observatory", candidate_facts=fact_data)
        with tempfile.TemporaryDirectory() as temp:
            short_path = os.path.join(temp, "short.json")
            with open(short_path, "w", encoding="utf-8") as fh:
                json.dump([draft], fh)
            loaded = run.validate_reviewed_scripts({"short": short_path})
        self.assertEqual(loaded["short"][0]["style"], "narrative")

    def test_reviewed_script_with_missing_facts_is_rejected_before_narration(self):
        draft = script.build_narrative_script("a topic")
        with tempfile.TemporaryDirectory() as temp:
            short_path = os.path.join(temp, "short.json")
            with open(short_path, "w", encoding="utf-8") as fh:
                json.dump([draft], fh)
            with self.assertRaisesRegex(SystemExit, "failed checks"):
                run.validate_reviewed_scripts({"short": short_path})

    def test_review_state_requires_pending_status_and_expected_files(self):
        with tempfile.TemporaryDirectory() as temp:
            long_path = os.path.join(temp, "long.json")
            short_path = os.path.join(temp, "short.json")
            for path in (long_path, short_path):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump([], fh)
            state_path = os.path.join(temp, "pending.json")
            state = {"status": "pending", "niche": "science",
                     "files": {"long": long_path, "short": short_path}}
            with open(state_path, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            with patch.object(run, "SCRIPT_REVIEW_FILES",
                              {"long": long_path, "short": short_path}):
                self.assertEqual(run.load_script_review_state(state_path)["niche"], "science")
                state["status"] = "completed"
                with open(state_path, "w", encoding="utf-8") as fh:
                    json.dump(state, fh)
                with self.assertRaisesRegex(SystemExit, "does not contain a pending review"):
                    run.load_script_review_state(state_path)


if __name__ == "__main__":
    unittest.main()
