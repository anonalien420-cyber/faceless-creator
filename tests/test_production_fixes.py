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
    def test_daily_renders_approved_explainer_queue_and_fails_without_mp4(self):
        text = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("episodes/queue.txt", text)
        self.assertIn("python -m src.explainer \"$DIR\" --check", text)
        self.assertIn("data/explainer/**/*.mp4", text)
        self.assertIn("data/explainer/**/*.srt", text)
        self.assertIn("data/explainer/**/description.md", text)
        self.assertIn("if-no-files-found: error", text)
        self.assertIn("retention-days: 14", text)
        self.assertIn("episode:", text)
        # Trend mode may only propose ideas; it must never render video.
        self.assertIn("--skip-video", text)
        self.assertNotIn("--upload", text)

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


class JfkRenderFixTests(unittest.TestCase):
    def test_progress_bar_uses_drawtext_time_not_drawbox_thickness(self):
        with tempfile.TemporaryDirectory() as temp:
            filt = video._progress_bar_filter(temp, 1280, 720, 90, "white", "DejaVuSans")
        self.assertIn("drawtext=", filt)
        self.assertIn("-text_w+w*t/", filt)
        self.assertNotIn("drawbox", filt)
        self.assertNotRegex(filt, r"w='[0-9]+\*t/")

    def test_quoted_thumbnail_claim_is_normalized(self):
        line = "'UNKNOWN QUANTITY'? 180 PAGES"
        ok, reason = thumbnail.validate_claim(
            line,
            "The file was an unknown quantity: 180 pages of notes.",
            topic="jfk files",
        )
        self.assertTrue(ok, reason)

    def test_thumbnail_names_include_format_and_record_drawn_text(self):
        line = "'UNKNOWN QUANTITY'? 180 PAGES"
        with tempfile.TemporaryDirectory() as temp:
            results = thumbnail.generate_variants(
                "jfk files",
                "The file was an unknown quantity: 180 pages of notes.",
                temp, "jfk-files", fmt="long", rank=2, custom_text=line,
            )
        names = [os.path.basename(item["path"]) for item in results]
        self.assertTrue(any(name.startswith("long-02-jfk-files-thumb-") for name in names))
        self.assertIn(line, [item["text"] for item in results])

    def test_lexicon_never_emits_an_all_caps_token(self):
        spoken = pronounce.apply_lexicon(
            "Oswald met Joe.",
            [("Oswald", "TUN-hime"), ("Joe", "joe-uh-NEE-deez")],
        )
        self.assertEqual(spoken, "tun-hime met joe-uh-nee-deez.")
        for token in re.findall(r"[A-Za-z']+", spoken):
            self.assertFalse(len(token) >= 2 and token.isupper(), token)
        kept = pronounce.apply_lexicon("Khufu at Giza.", [("Khufu", "Koofoo"), ("Giza", "Geezah")])
        self.assertEqual(kept, "Koofoo at Geezah.")

    def test_caption_tidy_drops_punctuation_only_cues(self):
        self.assertEqual(video.tidy_caption_line("."), "")
        self.assertEqual(video.tidy_caption_line("In 1967 , ."), "In 1967,")
        self.assertEqual(video.tidy_caption_line("Oswald ?"), "Oswald")
        self.assertEqual(video.tidy_caption_line("clean on screen."), "clean on screen.")
        words = [
            {"text": "In", "start": 0.0, "end": 0.2},
            {"text": "1967", "start": 0.2, "end": 0.5},
            {"text": ",", "start": 0.5, "end": 0.55},
            {"text": ".", "start": 0.55, "end": 0.6},
            {"text": "Oswald", "start": 0.7, "end": 1.1},
            {"text": "?", "start": 1.1, "end": 1.2},
        ]
        with tempfile.TemporaryDirectory() as temp:
            ass = os.path.join(temp, "cap.ass")
            video.make_ass("In 1967. Oswald", 2, ass, width=1920, height=1080,
                           timings={"words": words}, karaoke=False)
            body = Path(ass).read_text(encoding="utf-8")
            srt = Path(ass[:-4] + ".srt").read_text(encoding="utf-8")
        self.assertNotIn("Oswald?", body)
        self.assertNotIn("1967 ,", body)
        self.assertIn("Oswald", srt)
        self.assertTrue(srt.strip().splitlines()[0] == "1")

    def test_episode_skips_engagement_prompts_and_uses_verbatim_title(self):
        seen = {}

        def fake_ffmpeg(cmd):
            seen["cmd"] = cmd

        with tempfile.TemporaryDirectory() as temp:
            out = os.path.join(temp, "out.mp4")

            def keep_dir(prefix="tmp", dir=None):
                path = os.path.join(temp, "draw")
                os.makedirs(path, exist_ok=True)
                return path

            with mock.patch.object(video.tempfile, "mkdtemp", keep_dir), \
                 mock.patch.object(video.shutil, "rmtree"), \
                 mock.patch.object(video, "_run_ffmpeg", fake_ffmpeg), \
                 mock.patch.object(video, "_finish_render"), \
                 mock.patch.object(video, "_persist_credits"):
                video.build_video({
                    "episode_id": "jfk",
                    "topic": "the cia and jfk",
                    "title": "The CIA and the JFK Files",
                    "text": "A short documentary line about the files.",
                    "hook": "",
                }, os.path.join(temp, "missing.mp3"), out, duration=8, width=1280, height=720)
            title = Path(os.path.join(temp, "draw", "title.txt")).read_text(encoding="utf-8")
            names = os.listdir(os.path.join(temp, "draw"))
        self.assertEqual(" ".join(title.split()), "The CIA and the JFK Files")
        self.assertNotIn("Cia", title)
        self.assertFalse(any("prompt" in name for name in names))
        graph = " ".join(seen["cmd"])
        self.assertIn("-text_w+w*t/", graph)
        self.assertNotIn("drawbox=x=0:y=", graph)

    def test_scene_assets_are_used_and_missing_ones_fall_back(self):
        with tempfile.TemporaryDirectory() as temp:
            still = os.path.join(temp, "still.png")
            from PIL import Image
            Image.new("RGB", (1200, 800), (20, 40, 80)).save(still)
            previous = os.getcwd()
            os.chdir(temp)
            try:
                with mock.patch("src.archival.fetch_archival_stills", return_value=[{
                         "path": still, "type": "image", "title": "fallback still",
                         "source_url": "https://example.test/still", "license": "CC BY",
                     }]) as fetched:
                    # The function imports archival inside the call.
                    planned = video.resolve_episode_scenes({
                        "episode_id": "jfk",
                        "scenes": [
                            {"asset_type": "text_card", "narration": "A card about the files",
                             "visual_query": "card"},
                            {"asset_type": "stock", "source_url": still,
                             "narration": "The photograph", "license": "CC BY",
                             "visual_query": "photo"},
                            {"asset_type": "map", "source_url": os.path.join(temp, "gone.png"),
                             "narration": "A missing map", "visual_query": "Dallas map"},
                        ],
                    }, min_resolution=100)
                card = planned[0]["path"]
                if not os.path.isabs(card):
                    card = os.path.join(temp, card)
                self.assertTrue(os.path.exists(card))
            finally:
                os.chdir(previous)
        self.assertEqual(planned[0]["provider"], "text_card")
        self.assertEqual(planned[1]["path"], still)
        self.assertTrue(planned[2].get("fallback"))
        self.assertGreaterEqual(fetched.call_count, 1)

    def test_ai_chip_only_covers_generated_scenes(self):
        enable = video._ai_chip_enable({
            "scenes": [
                {"narration": "one two", "ai_generated": False},
                {"narration": "three four", "asset_type": "ai_image"},
            ],
        }, 10)
        self.assertIn("between(t,", enable)
        self.assertNotIn("between(t,0.00", enable)

    def test_failed_render_records_the_real_error(self):
        from src.run import _write_episode_result
        document = json.loads(
            (ROOT / "episodes" / "giza-pyramid-short" / "episode.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "episode.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(document, fh)
            state = {"episode": document, "path": path, "evidence_warnings": [
                "script.paragraphs[15] cites UNKNOWN claim C038 without uncertainty language.",
            ]}
            previous = os.getcwd()
            os.chdir(temp)
            try:
                _write_episode_result(
                    state, "production_failed", [], [],
                    error="ffmpeg failed (234): Position, size or thickness out of range")
            finally:
                os.chdir(previous)
            written = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertIn("thickness out of range", written["production"]["error"])
        self.assertNotEqual(written["production"]["error"], "pipeline failed")

    def test_qa_report_includes_evidence_warnings(self):
        payload = run.combined_qa_report(
            "2026-12-09T00:00:00Z", "history_mystery", [], [],
            ["script.paragraphs[15] cites UNKNOWN claim C038 without uncertainty language."],
        )
        self.assertIn("C038", payload["evidence_warnings"][0])

    def test_long_thumbnail_is_not_replaced_by_the_short(self):
        from src.run import _write_episode_result
        document = json.loads(
            (ROOT / "episodes" / "giza-pyramid-short" / "episode.json").read_text(encoding="utf-8"))
        topic = "The Great Pyramid of Giza"
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "episode.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(document, fh)
            os.makedirs(os.path.join(temp, "data"))
            with open(os.path.join(temp, "data", "thumbnails.json"), "w", encoding="utf-8") as fh:
                json.dump({
                    f"long|{topic}": [{"path": "data/thumbnails/long-01-giza-thumb-a.png"}],
                    f"short|{topic}": [{"path": "data/thumbnails/short-01-giza-thumb-a.png"}],
                    topic: [{"path": "data/thumbnails/short-01-giza-thumb-a.png"}],
                }, fh)
            state = {"episode": document, "path": path, "evidence_warnings": []}
            previous = os.getcwd()
            os.chdir(temp)
            try:
                _write_episode_result(state, "production_done", [
                    {"format": "long", "video": "data/videos_long/01-giza.mp4",
                     "script": {"topic": topic}},
                    {"format": "short", "video": "data/videos_short/01-giza.mp4",
                     "script": {"topic": topic}},
                ], [])
            finally:
                os.chdir(previous)
            written = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(
            written["production"]["thumbnail_path"],
            "data/thumbnails/long-01-giza-thumb-a.png")
        self.assertEqual(
            written["production"]["videos"][1]["thumbnail_path"],
            "data/thumbnails/short-01-giza-thumb-a.png")

    def test_credits_record_only_assets_used_in_the_file(self):
        with tempfile.TemporaryDirectory() as temp:
            out = os.path.join(temp, "v.mp4")
            Path(out).write_bytes(b"x")
            with mock.patch("src.credits.add_assets") as add, \
                 mock.patch("src.credits.mark_synthetic"):
                video._persist_credits(out, [{
                    "path": "used.png", "title": "Used still",
                    "source_url": "https://example.test/used",
                    "license": "CC BY", "type": "image",
                }], {"scene_credits": [{
                    "title": "Unused scene",
                    "source_url": "https://example.test/unused",
                    "license": "CC BY",
                }]})
            titles = [item["title"] for item in add.call_args.args[0]]
            sidecar = json.loads(Path(out + ".credits.json").read_text(encoding="utf-8"))
        self.assertEqual(titles, ["Used still"])
        self.assertEqual([item["title"] for item in sidecar["assets"]], ["Used still"])


class AutopostReadinessTests(unittest.TestCase):
    def test_workflows_pin_torch_below_2_16(self):
        for name in ("daily.yml", "tests.yml"):
            text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            self.assertIn("torch>=2.2,<2.16", text, name)
            self.assertNotIn("torch>=2.2,<3", text, name)

    def test_daily_artifact_upload_runs_only_on_success(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8"))
        steps = doc["jobs"]["build"]["steps"]
        upload_step = next(s for s in steps if s.get("name") == "Upload explainer outputs")
        self.assertIn("success()", upload_step["if"])
        self.assertNotIn("always()", upload_step["if"])

    def test_weekly_review_passes_yt_token_secret(self):
        import yaml
        doc = yaml.safe_load((ROOT / ".github/workflows/weekly-review.yml").read_text(encoding="utf-8"))
        steps = doc["jobs"]["review"]["steps"]
        review_step = next(s for s in steps if str(s.get("name", "")).startswith("Weekly review"))
        self.assertEqual(review_step.get("env", {}).get("YT_TOKEN"), "${{ secrets.YT_TOKEN }}")

    def test_config_has_no_duplicate_language_key(self):
        text = (ROOT / "config.yaml").read_text(encoding="utf-8")
        matches = re.findall(r"^language:\s*", text, flags=re.M)
        self.assertEqual(len(matches), 1)

    def test_auto_crosspost_normalizes_subreddit(self):
        from scripts.auto_crosspost import normalize_subreddit
        self.assertEqual(normalize_subreddit("r/UnsolvedMysteries"), "UnsolvedMysteries")
        self.assertEqual(normalize_subreddit("/r/AncientHistory/"), "AncientHistory")
        self.assertEqual(normalize_subreddit("R/history"), "history")
        self.assertEqual(normalize_subreddit("UnsolvedMysteries"), "UnsolvedMysteries")
        self.assertEqual(normalize_subreddit(""), "UnsolvedMysteries")

    def test_review_materializes_yt_token_without_client_secrets(self):
        from src import review
        with tempfile.TemporaryDirectory() as temp:
            prev = os.getcwd()
            os.chdir(temp)
            try:
                with mock.patch.dict(os.environ, {"YT_TOKEN": ""}, clear=False):
                    self.assertEqual(review.load_youtube_stats(), [])
                    self.assertFalse(os.path.exists("token.json"))
                fake_token = json.dumps({"placeholder": "test-token"})
                with mock.patch.dict(os.environ, {"YT_TOKEN": fake_token}, clear=False):
                    # Regardless of whether googleapiclient is installed, token.json
                    # must be materialized without requiring client_secrets.json and
                    # invalid credentials must fail soft to [].
                    self.assertEqual(review.load_youtube_stats(), [])
                    self.assertTrue(os.path.exists("token.json"))
                    self.assertEqual(Path("token.json").read_text(encoding="utf-8"), fake_token)
            finally:
                os.chdir(prev)


if __name__ == "__main__":
    unittest.main()
