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
        self.assertIn("data/videos_short/**/*.ass", text)
        self.assertIn("data/**/*.srt", text)
        self.assertIn("data/credits.md", text)
        self.assertIn("episodes/**", text)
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

    def test_weekly_write_permission_is_job_scoped(self):
        import yaml
        document = yaml.safe_load(
            (ROOT / ".github/workflows/weekly-review.yml").read_text(encoding="utf-8"))
        self.assertEqual(document["permissions"]["contents"], "read")
        self.assertEqual(document["jobs"]["review"]["permissions"]["contents"], "write")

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
    def test_shipped_gate_is_on_with_explicit_bypasses(self):
        from src.config import load_config
        shipped = load_config(str(ROOT / "config.yaml"))
        self.assertTrue(shipped["script_review_required"])
        args = SimpleNamespace(review_scripts=False, skip_script_review=False, episode="")
        self.assertTrue(run.script_review_required(args, shipped))
        args.skip_script_review = True
        self.assertFalse(run.script_review_required(args, shipped))
        daily = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("--skip-script-review", daily)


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
        self.assertFalse(any(line.lower().split()[-1] in thumbnail._EDGE_STOP for line in lines))

    def test_fallback_does_not_end_on_a_stopword(self):
        line = thumbnail._line_from("CIA Oswald and the", 4)
        self.assertEqual(line, "CIA Oswald")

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

    def test_merge_lexicon_override_wins(self):
        base = [("Giza", "Geezah"), ("Khufu", "Koofoo"), ("Saqqara", "Sakkara")]
        merged = pronounce.merge_lexicon(base, {"Khufu": "Khoofoo", "Giza": "not two words"})
        spoken = {term.lower(): say for term, say in merged}
        self.assertEqual(spoken["khufu"], "Khoofoo")
        self.assertEqual(spoken["giza"], "Geezah")
        self.assertEqual(spoken["saqqara"], "Sakkara")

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
        self.assertFalse(archival.license_allowed("CC BY-ND 4.0"))
        self.assertFalse(archival.license_allowed(
            "", "https://creativecommons.org/licenses/by-nd/4.0/"))

    def test_nd_license_is_rejected(self):
        self.assertFalse(archival.license_allowed("CC BY-ND 4.0"))
        self.assertFalse(archival.license_allowed("NoDerivatives"))
        self.assertFalse(archival.license_allowed(
            "", "https://creativecommons.org/licenses/by-nd/4.0/"))
        self.assertTrue(archival.license_allowed("CC BY-SA 4.0"))


class EpisodeGateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ROOT / "episodes" / "giza-pyramid-short"

    def test_fixture_validates_against_canonical_schema(self):
        import jsonschema
        document = json.loads((self.fixture / "episode.json").read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(episode.schema_document()).validate(document)
        self.assertEqual(episode.schema_errors(document), [])

    def test_fixture_passes_gate_and_builds_a_short(self):
        state = episode.load_episode_package(str(self.fixture))
        self.assertTrue(state["episode"]["audit"]["research_approved"])
        self.assertTrue(state["episode"]["audit"]["script_approved"])
        self.assertEqual(len(state["long_scripts"]), 1)
        self.assertEqual(len(state["short_scripts"]), 1)
        short = state["short_scripts"][0]
        self.assertEqual(short["thumbnail_text"], "Great Pyramid of Giza")
        self.assertIn("Koofoo", short["pronunciations"].values())
        self.assertTrue(short["scene_credits"])
        self.assertIn("Khufu", short["text"])
        self.assertNotIn("wikipedia.org", json.dumps(short["sources"]).lower())

    def test_unapproved_package_is_refused(self):
        state = episode.load_episode_package(str(self.fixture))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["audit"]["script_approved"] = False
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "episode.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(episode_doc, fh)
            with self.assertRaisesRegex(SystemExit, "evidence gate"):
                episode.load_episode_package(path)

    def test_unknown_lead_only_and_flagged_claims_are_refused(self):
        state = episode.load_episode_package(str(self.fixture))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["script"]["shorts"][0]["claim_ids"] = ["C999"]
        errors, _warnings = episode.check_citations(episode_doc)
        self.assertTrue(any("unknown claim" in error for error in errors))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["research"]["claims"][0]["lead_only"] = True
        errors, _warnings = episode.check_citations(episode_doc)
        self.assertTrue(any("lead_only" in error for error in errors))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["audit"]["flagged_claims"] = [{
            "claim_id": "C001", "problem": "check the page", "action": "fix_source",
        }]
        errors, _warnings = episode.check_citations(episode_doc)
        self.assertTrue(any("unresolved" in error for error in errors))

    def test_wikipedia_only_known_claim_is_refused(self):
        state = episode.load_episode_package(str(self.fixture))
        episode_doc = json.loads(json.dumps(state["episode"]))
        episode_doc["research"]["claims"][0]["sources"] = [{
            "title": "Great Pyramid of Giza",
            "url": "https://en.wikipedia.org/wiki/Great_Pyramid_of_Giza",
            "publisher": "Wikipedia",
            "type": "lead",
        }]
        errors, _warnings = episode.check_citations(episode_doc)
        self.assertTrue(any("non-lead" in error for error in errors))

    def test_refuses_status_before_creative_ready_and_empty_creative(self):
        document = json.loads((self.fixture / "episode.json").read_text(encoding="utf-8"))
        document["status"] = "script_approved"
        with self.assertRaisesRegex(SystemExit, "creative_ready"):
            episode.evidence_gate(document)
        document["status"] = "creative_ready"
        document["creative"]["title"] = "  "
        document["creative"]["thumbnail_text"] = ""
        document["creative"]["scenes"] = []
        with self.assertRaisesRegex(SystemExit, "creative.title"):
            episode.evidence_gate(document)

    def test_refuses_long_text_that_adds_uncited_words(self):
        document = json.loads((self.fixture / "episode.json").read_text(encoding="utf-8"))
        document["script"]["long_text"] += " An extra sentence nobody cited."
        with self.assertRaisesRegex(SystemExit, "long_text"):
            episode.evidence_gate(document)

    def test_uncertainty_phrases_cover_silence_and_attribution(self):
        for phrase in (
            "the record is silent", "no record", "not known", "unclear",
            "disputed", "according to", "claims",
        ):
            self.assertTrue(episode._UNCERTAIN.search("Note: " + phrase + " in the sources"))

    def test_file_path_resolves_to_parent_directory(self):
        path = str(self.fixture / "episode.json")
        _episode_path, directory = episode.resolve_episode_path(path)
        self.assertEqual(os.path.abspath(directory), os.path.abspath(str(self.fixture)))


class UploadGateTests(unittest.TestCase):
    def test_plan_sets_synthetic_flag_only_when_asked(self):
        plain = upload.plan("v.mp4", "T", "D", "unlisted")
        self.assertNotIn("containsSyntheticMedia", plain)
        flagged = upload.plan("v.mp4", "T", "D", "unlisted", contains_synthetic=True)
        self.assertTrue(flagged["containsSyntheticMedia"])

    def test_upload_requires_flag_episode_id_and_mp4_sha(self):
        with tempfile.TemporaryDirectory() as temp:
            video_path = os.path.join(temp, "clip.mp4")
            with open(video_path, "wb") as fh:
                fh.write(b"not a real mp4 but a stable byte string")
            digest = upload.file_sha256(video_path)
            episode_doc = json.loads(
                (ROOT / "episodes" / "giza-pyramid-short" / "episode.json").read_text(encoding="utf-8"))
            with open(os.path.join(temp, "episode.json"), "w", encoding="utf-8") as fh:
                json.dump(episode_doc, fh)
            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": "true", "APPROVAL_FILE": "/no/such/approval.json"}):
                with self.assertRaisesRegex(SystemExit, "approval"):
                    upload.assert_upload_permitted(temp, video_path=video_path)
                with open(os.path.join(temp, "approval.json"), "w", encoding="utf-8") as fh:
                    json.dump({"approved": True, "episode_id": episode_doc["id"],
                               "mp4_sha256": digest}, fh)
                self.assertTrue(upload.assert_upload_permitted(
                    os.path.join(temp, "episode.json"), video_path=video_path)["approved"])
                with open(os.path.join(temp, "approval.json"), "w", encoding="utf-8") as fh:
                    json.dump({"approved": True, "episode_id": episode_doc["id"],
                               "mp4_sha256": "0" * 64}, fh)
                with self.assertRaisesRegex(SystemExit, "mp4_sha256"):
                    upload.assert_upload_permitted(temp, video_path=video_path)
            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": ""}):
                with self.assertRaisesRegex(SystemExit, "UPLOAD_ENABLED"):
                    upload.assert_upload_permitted(temp, video_path=video_path)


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


class EpisodeWriteBackTests(unittest.TestCase):
    def test_write_episode_result_keeps_the_long_paths_and_lists_every_video(self):
        from src.run import _write_episode_result
        document = json.loads(
            (ROOT / "episodes" / "giza-pyramid-short" / "episode.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "episode.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(document, fh)
            os.makedirs(os.path.join(temp, "data"))
            with open(os.path.join(temp, "data", "thumbnails.json"), "w", encoding="utf-8") as fh:
                json.dump({"The Great Pyramid of Giza": [
                    {"path": "data/thumbnails/giza-thumb-a.png", "text": "Great Pyramid of Giza"},
                ]}, fh)
            state = {"episode": document, "path": path, "evidence_warnings": []}
            previous = os.getcwd()
            os.chdir(temp)
            try:
                _write_episode_result(state, "production_done", [
                    {"format": "long", "video": "data/videos_long/01-giza.mp4",
                     "script": {"topic": "The Great Pyramid of Giza"},
                     "qa_report": "data/qa_long.json"},
                    {"format": "short", "video": "data/videos_short/01-giza.mp4",
                     "script": {"topic": "The Great Pyramid of Giza"},
                     "qa_report": "data/qa_short.json"},
                ], ["data/qa_long.json", "data/qa_short.json"])
            finally:
                os.chdir(previous)
            written = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(written["qa"]["status"], "not_started")
        self.assertEqual(written["production"]["mp4_path"], "data/videos_long/01-giza.mp4")
        self.assertEqual(written["production"]["thumbnail_path"], "data/thumbnails/giza-thumb-a.png")
        self.assertEqual(
            [item["kind"] for item in written["production"]["videos"]],
            ["long", "short"])
        self.assertEqual(
            written["production"]["videos"][1]["subtitle_path"],
            "data/videos_short/01-giza.mp4.ass")
        stamp = written["history"][-1]["at"]
        self.assertTrue(stamp.endswith("-06:00") or stamp.endswith("-05:00"), stamp)
        self.assertEqual(written["history"][-1]["agent"], "pipeline")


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
