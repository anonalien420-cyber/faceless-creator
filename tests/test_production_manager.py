"""P4: the Production Manager triggers and monitors the EXISTING pipeline.

There is no second renderer: these tests prove the manager shells out to
`python -m src.run` (the same command CI uses), refuses to start unless asked,
and reports an honest status from artefacts the pipeline already writes.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from src.orchestrator import production

MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 4096


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as fh:
        fh.write(data)


class TriggerTests(unittest.TestCase):
    def test_dry_run_refuses_to_start_anything(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(production.subprocess, "run") as run:
                record = production.trigger(tmp)
            run.assert_not_called()
            self.assertFalse(record["started"])
            self.assertTrue(record["dry_run"])
            self.assertEqual(record["command"][1:3], ["-m", "src.run"])

    def test_a_real_trigger_shells_out_to_the_repo_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = mock.Mock(returncode=0, stdout="ok", stderr="")
            with mock.patch.object(production.subprocess, "run",
                                   return_value=done) as run:
                record = production.trigger(tmp, dry_run=False)
            command = run.call_args[0][0]
            self.assertEqual(command[1:3], ["-m", "src.run"])
            self.assertEqual(run.call_args[1]["cwd"], tmp)
            self.assertTrue(record["started"])
            self.assertEqual(record["returncode"], 0)
            self.assertIn("status", record)

    def test_the_manager_never_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = production.write_status(tmp)
            self.assertFalse(status["publishes_anything"])


class MonitorTests(unittest.TestCase):
    def test_status_reads_the_pipelines_own_run_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "data", "run_log.json"), json.dumps(
                {"steps": [{"name": "narrate", "status": "ok"},
                           {"name": "video", "status": "failed",
                            "detail": "ffmpeg exited 1"}]}))
            status = production.pipeline_status(tmp)
            self.assertEqual(status["steps"]["video"], "failed")
            self.assertEqual(len(status["failed_steps"]), 1)
            self.assertFalse(status["completed"])

    def test_a_bare_list_run_log_is_still_understood(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "data", "run_log.json"), json.dumps(
                [{"name": "qa", "status": "ok"}]))
            self.assertEqual(production.step_statuses(
                production.read_run_log(tmp)), {"qa": "ok"})

    def test_an_empty_step_log_is_not_a_completed_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "data", "run_log.json"), "[]")
            status = production.pipeline_status(tmp)
            self.assertEqual(status["steps"], {})
            self.assertFalse(status["completed"])

    def test_missing_or_corrupt_logs_do_not_crash_monitoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "data", "run_log.json"), "{not json")
            status = production.pipeline_status(tmp)
            self.assertEqual(status["steps"], {})
            self.assertFalse(status["completed"])

    def test_completed_requires_real_videos_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "data", "run_log.json"), json.dumps(
                {"steps": [{"name": "video", "status": "ok"}]}))
            # A log claiming success is not enough.
            self.assertFalse(production.pipeline_status(tmp)["completed"])
            for rel in ("data/videos/01.mp4", "data/videos_short/01.mp4",
                        "data/seo.json", "data/review_queue.md"):
                _write(os.path.join(tmp, rel),
                       MP4 if rel.endswith(".mp4") else "{}")
            status = production.pipeline_status(tmp)
            self.assertTrue(status["retention_ok"], status["retention_problems"])
            self.assertEqual(status["videos"], 2)


if __name__ == "__main__":
    unittest.main()
