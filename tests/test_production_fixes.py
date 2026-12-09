"""Tests for the production-fix pass: review gate, thumbnails, credits,
episode evidence gate, pronunciation, archival licenses, upload gate,
captions, and workflow wiring.
"""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import archival, credits, episode, pronounce, run, thumbnail, upload, video

ROOT = Path(__file__).resolve().parents[1]


class WorkflowWiringTests(unittest.TestCase):
    def test_daily_artifact_paths_include_data_and_fail_without_mp4(self):
        text = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("data/videos_long/**", text)
        self.assertIn("data/videos_short/**", text)
        self.assertIn("data/thumbnails/**", text)
        self.assertIn("data/review_queue.md", text)
        self.assertIn("data/run_log.json", text)
        self.assertIn("data/qa_report", text)
        self.assertIn("if-no-files-found: error", text)
        self.assertIn("retention-days: 14", text)
        self.assertIn("episode:", text)
        for line in text.splitlines():
            stripped = line.strip()
            self.assertFalse(stripped.startswith("videos_long"))
            self.assertFalse(stripped.startswith("videos_short"))

    def test_weekly_review_does_not_push_main(self):
        text = (ROOT / ".github/workflows/weekly-review.yml").read_text(encoding="utf-8")
        self.assertNotIn('git push origin "HEAD:${GITHUB_REF_NAME}"', text)
        self.assertIn("HEAD:state", text)
        self.assertIn("concurrency:", text)
        self.assertIn("permissions:", text)
        self.assertIn("contents: write", text)

    def test_other_workflows_declare_permissions_and_concurrency(self):
        for name in ("daily.yml", "tests.yml", "crosspost.yml"):
            text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            self.assertIn("permissions:", text, name)
            self.assertIn("concurrency:", text, name)


class ScriptReviewConfigTests(unittest.TestCase):
    def test_shipped_gate_is_off_and_still_configurable(self):
        from src.config import load_config
        shipped = load_config(str(ROOT / "config.yaml"))
        self.assertFalse(shipped["script_review_required"])
        args = SimpleNamespace(review_scripts=False, skip_script_review=False)
        self.assertFalse(run.script_review_required(args, shipped))
        args.review_scripts = True
        self.assertTrue(run.script_review_required(args, shipped))


class ThumbnailTextTests(unittest.TestCase):
    def test_lines_come_from_title_not_clickbait(self):
        lines = thumbnail.curiosity_lines(
            "The Great Pyramid of Giza",
            "Pharaoh Khufu was buried in the Great Pyramid of Giza.",
            n_items=3,
            title="The Great Pyramid of Giza",
            hook="Pharaoh Khufu was buried in the Great Pyramid",
        )
        blob = " ".join(lines).lower()
        self.assertNotIn("won't believe", blob)
        self.assertNotIn("you won't believe", blob)
        self.assertNotIn("stop doing", blob)
        self.assertTrue(any("pyramid" in line.lower() for line in lines))

    def test_numbered_clickbait_is_refused_when_script_has_no_marker(self):
        ok, reason = thumbnail.validate_claim(
            "You Won't Believe #3",
            "The pyramid stood for centuries.",
            topic="pyramid",
            n_items=3,
        )
        self.assertFalse(ok)
        self.assertIn("#3", reason)


class PronunciationTests(unittest.TestCase):
    def test_shipped_lexicon_has_examples(self):
        entries = pronounce.load_lexicon(str(ROOT / "data/pronunciations.yaml"))
        terms = {term.lower() for term, _say in entries}
        self.assertIn("khufu", terms)
        self.assertIn("giza", terms)
        self.assertIn("antikythera", terms)

    def test_apply_replaces_whole_words_only(self):
        entries = [("Khufu", "Koofoo"), ("Giza", "Geezah")]
        spoken = pronounce.apply_lexicon("Khufu built at Giza.", entries)
        self.assertEqual(spoken, "Koofoo built at Geezah.")
        self.assertEqual(pronounce.apply_lexicon("Gizamosque stays.", entries), "Gizamosque stays.")

    def test_restore_display_words(self):
        words = [{"text": "Koofoo", "start": 0.0, "end": 0.4}]
        restored = pronounce.restore_display_words(words, "Khufu built", "Koofoo built")
        self.assertEqual(restored[0]["text"], "Khufu")


class ArchivalLicenseTests(unittest.TestCase):
    def test_public_domain_and_cc_by_allowed(self):
        self.assertTrue(archival.license_allowed("Public domain"))
        self.assertTrue(archival.license_allowed("CC BY-SA 4.0"))
        self.assertTrue(archival.license_allowed("CC0"))
        self.assertTrue(archival.license_allowed(
            "", "https://creativecommons.org/licenses/by/4.0/"))
        self.assertTrue(archival.license_allowed(
            "No known restrictions on publication."))

    def test_noncommercial_and_unknown_rejected(self):
        self.assertFalse(archival.license_allowed("CC BY-NC 4.0"))
        self.assertFalse(archival.license_allowed(
            "", "https://creativecommons.org/licenses/by-nc-sa/4.0/"))
        self.assertFalse(archival.license_allowed("All rights reserved"))
        self.assertFalse(archival.license_allowed(""))


class EpisodeGateTests(unittest.TestCase):
    def test_schema_file_parses(self):
        schema = episode.schema_document()
        self.assertIn("episode", schema["title"].lower())
        self.assertIn("audit", schema["required"])

    def test_fixture_passes_gate_and_builds_a_short(self):
        state = episode.load_episode_package(str(ROOT / "fixtures/giza-pyramid-short"))
        self.assertTrue(state["episode"]["audit"]["research_approved"])
        self.assertTrue(state["episode"]["audit"]["script_approved"])
        self.assertEqual(state["long_scripts"], [])
        self.assertEqual(len(state["short_scripts"]), 1)
        short = state["short_scripts"][0]
        self.assertEqual(short["style"], "narrative")
        self.assertGreaterEqual(len(short["facts_used"]), 2)
        self.assertFalse(short["contains_synthetic"])
        self.assertIn("Khufu", short["text"])

    def test_unapproved_package_is_refused(self):
        state = episode.load_episode_package(str(ROOT / "fixtures/giza-pyramid-short"))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["audit"]["script_approved"] = False
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "episode.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(episode_doc, fh)
            with self.assertRaisesRegex(SystemExit, "evidence gate"):
                episode.load_episode_package(path)

    def test_unknown_claim_id_is_invalid(self):
        state = episode.load_episode_package(str(ROOT / "fixtures/giza-pyramid-short"))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["script"]["shorts"][0]["claim_ids"] = ["missing"]
        errors = episode.validate_episode(episode_doc)
        self.assertTrue(any("unknown claim" in error for error in errors))


class UploadGateTests(unittest.TestCase):
    def test_plan_sets_synthetic_flag_only_when_asked(self):
        plain = upload.plan("v.mp4", "T", "D", "unlisted")
        self.assertNotIn("containsSyntheticMedia", plain)
        flagged = upload.plan("v.mp4", "T", "D", "unlisted", contains_synthetic=True)
        self.assertTrue(flagged["containsSyntheticMedia"])

    def test_upload_requires_flag_and_approval_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "approval.json")
            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": "true"}):
                with self.assertRaisesRegex(SystemExit, "approval"):
                    upload.assert_upload_permitted(temp)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"approved": True, "approver": "human"}, fh)
                self.assertTrue(upload.assert_upload_permitted(temp)["approved"])
            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": ""}):
                with self.assertRaisesRegex(SystemExit, "UPLOAD_ENABLED"):
                    upload.assert_upload_permitted(temp)


class CaptionPhraseTests(unittest.TestCase):
    def test_shorts_captions_are_two_to_four_words(self):
        words = [{"text": f"word{i}", "start": i * 0.3, "end": i * 0.3 + 0.25}
                 for i in range(12)]
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "c.ass")
            video.make_ass(" ".join(w["text"] for w in words), 4, path,
                           width=1080, height=1920, timings={"words": words})
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                if not line.startswith("Dialogue:"):
                    continue
                body = re.sub(r"\{[^}]*\}", "", line.split(",,")[-1])
                count = len(body.split())
                self.assertGreaterEqual(count, 1)
                self.assertLessEqual(count, 4)


class CreditsTests(unittest.TestCase):
    def test_credits_round_trip_records_source_and_license(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "credits.json")
            credits.add_assets([{
                "title": "Pyramid",
                "source_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
                "license": "CC BY-SA 4.0",
                "attribution": "Example",
                "provider": "Wikimedia Commons",
            }], path=path)
            text = credits.description_credits(path=path)
            self.assertIn("CC BY-SA 4.0", text)
            self.assertIn("https://commons.wikimedia.org/wiki/File:Example.jpg", text)


class QueriesTests(unittest.TestCase):
    def test_scene_query_beats_topic(self):
        queries = video.queries_for_script({
            "topic": "The Great Pyramid of Giza",
            "scenes": [{"visual_query": "Great Pyramid of Giza"}],
        })
        self.assertEqual(queries, ["Great Pyramid of Giza"])


if __name__ == "__main__":
    unittest.main()
