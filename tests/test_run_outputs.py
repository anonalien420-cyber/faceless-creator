"""Tests for run-output retention (src/run_outputs.py).

The bug this prevents: a green workflow that uploads `videos_long/**` while the
pipeline writes `data/videos_long/` — so no MP4 ever reaches the artifact. These
tests pin the real output layout, the CI path list, and a hard failure when a
promised output is missing.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import run_outputs


def _touch(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 2048


class RunOutputsTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _complete_run(self):
        _touch(os.path.join(self.root, "data/videos_long/01-a.mp4"), MP4)
        _touch(os.path.join(self.root, "data/videos_short/02-b.mp4"), MP4)
        _touch(os.path.join(self.root, "data/videos_short/03-c.mp4"), MP4)
        _touch(os.path.join(self.root, "data/thumbnails/01-a_a.jpg"), b"jpg")
        _touch(os.path.join(self.root, "data/seo.json"), b"{}")
        _touch(os.path.join(self.root, "data/review_queue.md"), b"# queue")

    def test_manifest_records_the_real_pipeline_layout(self):
        self._complete_run()
        manifest = run_outputs.build_manifest(self.root)
        self.assertEqual(len(manifest["categories"]["long_videos"]), 1)
        self.assertEqual(len(manifest["categories"]["short_videos"]), 2)
        self.assertEqual(len(manifest["categories"]["thumbnails"]), 1)
        long_file = manifest["categories"]["long_videos"][0]
        self.assertEqual(long_file["bytes"], len(MP4))
        self.assertEqual(len(long_file["sha256"]), 64)
        self.assertIn("data/videos_long", long_file["path"])

    def test_categories_are_disjoint(self):
        # data/videos is the legacy dir video.py defaults to; it must not be
        # counted twice as both a long and a short.
        _touch(os.path.join(self.root, "data/videos/01-x.mp4"), MP4)
        manifest = run_outputs.build_manifest(self.root)
        paths = [f["path"] for items in manifest["categories"].values() for f in items]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(manifest["categories"]["long_videos"]), 1)
        self.assertEqual(manifest["categories"]["short_videos"], [])

    def test_artifact_paths_cover_every_output_directory(self):
        paths = run_outputs.artifact_paths()
        joined = "\n".join(paths)
        for directory in ("data/videos_long", "data/videos_short",
                          "data/thumbnails"):
            self.assertIn(directory, joined)
        for name in ("data/seo.json", "data/review_queue.md",
                     "data/run_outputs_manifest.json"):
            self.assertIn(name, paths)
        # The old, broken globs must never come back.
        self.assertNotIn("videos_long/", [p.rstrip("/") for p in paths])

    def test_missing_required_names_what_a_successful_run_forgot(self):
        _touch(os.path.join(self.root, "data/seo.json"), b"{}")
        missing = run_outputs.missing_required(self.root)
        self.assertIn("long_video", missing)
        self.assertIn("short_video", missing)
        self.assertIn("review_queue", missing)
        self.assertNotIn("seo_metadata", missing)

    def test_verify_passes_on_a_complete_run(self):
        self._complete_run()
        result = run_outputs.verify_retention(self.root)
        self.assertTrue(result["ok"], result["problems"])
        self.assertTrue(os.path.exists(
            os.path.join(self.root, "data/run_outputs_manifest.json")))

    def test_verify_fails_when_the_videos_were_not_retained(self):
        _touch(os.path.join(self.root, "data/seo.json"), b"{}")
        _touch(os.path.join(self.root, "data/review_queue.md"), b"# q")
        result = run_outputs.verify_retention(self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("long_video" in p for p in result["problems"]))
        self.assertTrue(any("short_video" in p for p in result["problems"]))

    def test_verify_rejects_truncated_or_fake_mp4s(self):
        _touch(os.path.join(self.root, "data/videos_long/01-a.mp4"), b"not a video")
        _touch(os.path.join(self.root, "data/videos_short/02-b.mp4"), MP4)
        _touch(os.path.join(self.root, "data/seo.json"), b"{}")
        _touch(os.path.join(self.root, "data/review_queue.md"), b"# q")
        result = run_outputs.verify_retention(self.root)
        self.assertFalse(result["ok"])
        self.assertTrue(any("not an MP4" in p or "suspiciously small" in p
                            for p in result["problems"]))

    def test_manifest_is_valid_json_on_disk(self):
        self._complete_run()
        run_outputs.write_manifest(self.root)
        path = os.path.join(self.root, "data/run_outputs_manifest.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertGreaterEqual(data["total_files"], 6)
        self.assertIn("generated_at", data)


if __name__ == "__main__":
    unittest.main()
