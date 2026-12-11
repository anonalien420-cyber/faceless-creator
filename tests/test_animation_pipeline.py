"""Animation Department — assets, QA rejections, TaskStore rework, locks.

Covers Issue #22 acceptance criteria 4-6:

* QA rejects missing scenes/assets, broken narration alignment, untraceable
  factual visuals and invalid output (each with a named check);
* revisions/rework are tracked through the existing TaskStore and accepted
  outputs stay immutable;
* the human approval gate and the upload lock hold for animation artifacts;
* the pipeline is hermetic (zero network) and attributes its work to the
  existing ``visual_agent`` in the Video Production department.

Pure-Python tests run everywhere; the real-render tests are gated on
ffmpeg + ffprobe with the repository's usual visible skip.
"""

from __future__ import annotations

import copy
import glob
import hashlib
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
import wave
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.animation import qa as qa_mod  # noqa: E402
from src.animation.assets import generate_assets  # noqa: E402
from src.animation.captions import (  # noqa: E402
    NarrationError,
    build_captions,
    declare_no_narration,
    integrate_music,
    integrate_narration,
)
from src.animation.continuity import (  # noqa: E402
    build_style_bible,
    save_style_bible,
)
from src.animation.formats import get_profile  # noqa: E402
from src.animation.pipeline import (  # noqa: E402
    AGENT,
    ANIMATION_STAGES,
    AnimationInputError,
    AnimationPipeline,
    make_animation_task,
)
from src.animation.render import is_valid_mp4, render_scene  # noqa: E402
from src.animation.schemas import validate_storyboard  # noqa: E402
from src.animation.storyboard import build_storyboard  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
requires_ffmpeg = unittest.skipUnless(
    HAS_FFMPEG, "ffmpeg + ffprobe required for the real render tests")

SCRIPT = (
    "The Wadi al-Jarf papyri record crews transporting limestone to the "
    "pyramid of Khufu at Giza. "
    "UNESCO lists the pyramid fields from Giza to Dahshur as a World "
    "Heritage site. "
    "Ramps and sledges appear in modern reconstructions of the work. "
    "Crews worked with remarkable precision under organized conditions. "
    "The plateau draws visitors from every corner of the world today. "
    "The surviving record keeps the conversation going. "
    "Curiosity keeps researchers returning to the plateau."
)
CLAIMS = [
    {"id": "C001",
     "text": ("The Wadi al-Jarf papyri record crews transporting limestone "
              "to the pyramid of Khufu at Giza."),
     "tier": "KNOWN"},
    {"id": "C002",
     "text": ("UNESCO lists the pyramid fields from Giza to Dahshur as a "
              "World Heritage site."),
     "tier": "KNOWN"},
]


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def build_fixture_storyboard(tmp: str, *, script_text: str = SCRIPT,
                             claims: list | None = None) -> tuple[dict, str]:
    """Storyboard + populated run dir (assets + captions), no video."""
    run_dir = os.path.join(tmp, "run")
    os.makedirs(run_dir, exist_ok=True)
    storyboard = build_storyboard(
        episode_id="qa-fixture", topic="QA fixture",
        script_text=script_text, claims=claims if claims is not None else CLAIMS,
        profile_id="documentary_animation", output_format="short",
        style_bible_path=os.path.join(run_dir, "style_bible.json"))
    bible = build_style_bible("qa-fixture", "documentary_animation")
    save_style_bible(storyboard["style_bible"]["path"], bible)
    storyboard, _records, _warnings = generate_assets(
        storyboard, run_dir, profile=get_profile("documentary_animation"))
    build_captions(storyboard, run_dir)
    return storyboard, run_dir


def run_qa(storyboard: dict, run_dir: str, *, script_text: str = SCRIPT,
           claims: list | None = None, require_video: bool = False) -> dict:
    bible = build_style_bible("qa-fixture", "documentary_animation")
    return qa_mod.run_visual_qa(
        storyboard, run_dir=run_dir, script_text=script_text,
        claims=claims if claims is not None else CLAIMS, bible=bible,
        require_video=require_video)


def make_project(tmp: str, project_id: str, *, fast: bool = True):
    from src.animation.sample import build_sample_project
    return build_sample_project(root=tmp, project_id=project_id, fast=fast)


class AssetProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_every_asset_carries_provenance_and_a_matching_hash(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        registry_path = os.path.join(run_dir, "asset_registry.json")
        self.assertTrue(os.path.exists(registry_path))
        with open(registry_path, encoding="utf-8") as fh:
            registry = json.load(fh)
        self.assertEqual(registry["kind"],
                         "deep_scan_animation_asset_registry")
        for record in registry["records"]:
            with self.subTest(asset=record["asset_id"]):
                self.assertTrue(os.path.exists(record["path"]))
                self.assertTrue(record["license"])
                self.assertTrue(record["source"])
                self.assertTrue(record["sha256"])
                self.assertEqual(_sha256(record["path"]), record["sha256"])
        for scene in storyboard["scenes"]:
            self.assertTrue(scene["assets"])

    def test_missing_asset_file_is_rejected_by_qa(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        victim = storyboard["scenes"][0]["assets"][0]["path"]
        os.remove(victim)
        report = run_qa(storyboard, run_dir)
        self.assertEqual(report["overall"], "fail")
        self.assertIn("missing_assets", report["failed"])
        detail = next(c for c in report["checks"]
                      if c["check"] == "missing_assets")
        self.assertIn("missing", detail["detail"])


class QaRejectionTests(unittest.TestCase):
    """Criterion 4: QA rejects every named failure mode."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_clean_fixture_passes(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        report = run_qa(storyboard, run_dir)
        self.assertEqual(report["overall"], "pass",
                         [c for c in report["checks"] if not c["ok"]])

    def test_missing_scene_coverage_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        report = run_qa(storyboard, run_dir,
                        script_text=SCRIPT + " A brand new sentence appears.")
        self.assertEqual(report["overall"], "fail")
        self.assertIn("scene_coverage", report["failed"])

    def test_segment_not_from_the_script_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["scenes"][2]["script_segment"] = "Totally invented text."
        report = run_qa(storyboard, run_dir)
        self.assertEqual(report["overall"], "fail")
        self.assertIn("script_scene_alignment", report["failed"])

    def test_untraceable_factual_visual_is_rejected(self):
        script = (
            "The Wadi al-Jarf papyri record crews transporting limestone "
            "to the pyramid of Khufu at Giza. "
            "UNESCO lists the pyramid fields from Giza to Dahshur as a "
            "World Heritage site. "
            "The pyramid was built in 2560 BCE by a single workforce. "
            "Curiosity keeps researchers returning to the plateau. "
            "The surviving record keeps the conversation going. "
            "Ramps appear in modern reconstructions of the work. "
            "Crews worked under organized conditions on the plateau. "
        )
        storyboard, run_dir = build_fixture_storyboard(
            self.tmp, script_text=script, claims=CLAIMS)
        report = run_qa(storyboard, run_dir, script_text=script)
        self.assertEqual(report["overall"], "fail")
        self.assertIn("factual_traceability", report["failed"])
        detail = next(c for c in report["checks"]
                      if c["check"] == "factual_traceability")
        self.assertIn("untraceable", detail["detail"])

    def test_unknown_claim_id_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["scenes"][0]["evidence"]["claim_ids"] = ["C999"]
        report = run_qa(storyboard, run_dir)
        self.assertIn("factual_traceability", report["failed"])

    def test_reconstruction_without_label_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        scene = storyboard["scenes"][1]
        scene["evidence"]["basis"] = "reconstruction"
        scene["illustrative"] = True
        scene["uncertainty_label"] = ""
        report = run_qa(storyboard, run_dir)
        self.assertIn("factual_traceability", report["failed"])

    def test_narration_past_the_timeline_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["scenes"][-1]["narration"]["end"] = \
            storyboard["target_duration_seconds"] + 30
        report = run_qa(storyboard, run_dir)
        self.assertEqual(report["overall"], "fail")
        self.assertIn("narration_alignment", report["failed"])

    def test_narration_text_diverging_from_script_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["scenes"][0]["narration"]["text"] = "Rewritten narration."
        report = run_qa(storyboard, run_dir)
        self.assertIn("narration_alignment", report["failed"])

    def test_tts_mode_without_audio_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["narration"] = {"mode": "tts", "audio": "/no/such.wav",
                                   "timings": None, "duration": 35.0}
        report = run_qa(storyboard, run_dir)
        self.assertIn("audio", report["failed"])

    def test_tts_unavailable_is_an_honest_warning_not_a_silent_pass(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        declare_no_narration(storyboard, "kokoro weights unreachable offline")
        report = run_qa(storyboard, run_dir)
        self.assertEqual(report["overall"], "pass")
        self.assertEqual(report["narration_mode"], "tts_unavailable")
        warning = next(w for w in report["warnings"]
                       if w["check"] == "audio")
        self.assertIn("kokoro weights unreachable offline", warning["detail"])

    def test_missing_video_output_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        report = run_qa(storyboard, run_dir, require_video=True)
        self.assertEqual(report["overall"], "fail")
        self.assertIn("video_output", report["failed"])

    def test_invalid_video_output_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        fake = os.path.join(run_dir, "animation.mp4")
        with open(fake, "wb") as fh:
            fh.write(b"not an mp4, just padding " * 64)
        self.assertFalse(is_valid_mp4(fake))
        report = run_qa(storyboard, run_dir, require_video=True)
        self.assertIn("video_output", report["failed"])

    def test_timeline_sum_mismatch_is_rejected(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        storyboard["target_duration_seconds"] += 5
        report = run_qa(storyboard, run_dir)
        self.assertIn("duration", report["failed"])

    def test_schema_violations_fail_before_qa_runs(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        del storyboard["scenes"][0]["visual"]
        from src.animation.schemas import StoryboardError
        with self.assertRaises(StoryboardError):
            run_qa(storyboard, run_dir)


class NarrationIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _write_wav(path: str, seconds: float) -> str:
        with wave.open(path, "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(8000)
            fh.writeframes(b"\x00\x00" * int(8000 * seconds))
        return path

    def test_missing_audio_file_is_refused(self):
        storyboard, _ = build_fixture_storyboard(self.tmp)
        with self.assertRaises(NarrationError):
            integrate_narration(storyboard, os.path.join(self.tmp, "none.wav"))

    @requires_ffmpeg
    def test_audio_binds_and_rescales_the_scene_timeline(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        planned = storyboard["target_duration_seconds"]
        # A plausible narration length for this script (~72% of planned).
        audio = self._write_wav(os.path.join(self.tmp, "narr.wav"),
                                planned * 0.72)
        integrate_narration(storyboard, audio)
        self.assertEqual(storyboard["narration"]["mode"], "tts")
        last = storyboard["scenes"][-1]["narration"]["end"]
        self.assertAlmostEqual(last, planned * 0.72, delta=1.0)
        self.assertLess(last, planned)
        # The re-scaled timeline must still validate against the schema.
        validate_storyboard(storyboard)

    @requires_ffmpeg
    def test_narration_far_longer_than_the_timeline_is_refused(self):
        storyboard, _ = build_fixture_storyboard(self.tmp)
        audio = self._write_wav(os.path.join(self.tmp, "long.wav"), 120.0)
        with self.assertRaises(NarrationError):
            integrate_narration(storyboard, audio)

    @requires_ffmpeg
    def test_captions_and_music_attach_and_are_written(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        bed = os.path.join(ROOT, "assets", "music", "deep-scan-bed.ogg")
        integrate_music(storyboard, bed)
        self.assertTrue(os.path.exists(storyboard["music"]["path"]))
        written = build_captions(storyboard, run_dir)
        for key in ("ass", "srt"):
            self.assertTrue(os.path.exists(written[key]))
            self.assertGreater(os.path.getsize(written[key]), 32)
        report = run_qa(storyboard, run_dir)
        self.assertIn("captions", [c["check"] for c in report["checks"]])


class TaskStoreAndReworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = make_project(self.tmp, "anim-taskstore-test")
        self.pipeline = AnimationPipeline(self.project, adapters=None,
                                          root=self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tasks_carry_the_ten_contract_fields_and_dependencies(self):
        report = self.pipeline.run(
            steps=("storyboard", "style_bible", "animation_assets"))
        from src.orchestrator.contracts import REQUIRED_TASK_FIELDS
        store = self.pipeline.store()
        tasks = [t for t in store.all() if t["stage"] in ANIMATION_STAGES]
        self.assertEqual(len(tasks), 3)
        for task in tasks:
            for field in REQUIRED_TASK_FIELDS:
                self.assertIn(field, task, f"{task['id']} missing {field}")
            self.assertEqual(task["agent"], AGENT)
        # Each step waits on the previous one: the dependency chain is real.
        self.assertEqual(tasks[1]["depends_on"], [tasks[0]["id"]])
        self.assertEqual(tasks[2]["depends_on"], [tasks[1]["id"]])
        self.assertTrue(all(store.ready(t) for t in tasks))
        self.assertEqual(report["steps"]["storyboard"]["storyboard"],
                         os.path.join(report["run_dir"], "storyboard.json"))

    def test_animation_tasks_attribute_to_the_production_department(self):
        from src.orchestrator.departments import department_of
        task = make_animation_task(
            "storyboard", "p", instructions="i", expected_output="o")
        self.assertEqual(task["agent"], "visual_agent")
        self.assertEqual(department_of(task["agent"]), "production")

    def test_bad_stage_and_priority_are_refused(self):
        with self.assertRaises(ValueError):
            make_animation_task("qc", "p", instructions="i",
                                expected_output="o")
        with self.assertRaises(ValueError):
            make_animation_task("storyboard", "p", instructions="i",
                                expected_output="o", priority="asap")

    # A run without the render step must fail QA (no video) — that is the
    # offline-reproducible rework path.
    NO_RENDER = ("storyboard", "style_bible", "animation_assets", "visual_qa")

    def test_failed_visual_qa_queues_rework_and_preserves_the_run(self):
        report = self.pipeline.run(steps=self.NO_RENDER)
        run_dir = report["run_dir"]
        qa = report["qa"]
        self.assertEqual(qa["overall"], "fail")
        self.assertIn("video_output", qa["failed"])

        store = self.pipeline.store()
        qa_tasks = [t for t in store.all() if t["stage"] == "visual_qa"]
        self.assertEqual(len(qa_tasks), 2)
        failed_task, rework_task = qa_tasks
        self.assertEqual(failed_task["status"], "completed")
        self.assertFalse(failed_task.get("output_valid"),
                         "a rejected QA output must be recorded as invalid")
        self.assertEqual(rework_task["status"], "queued")
        self.assertEqual(rework_task["sender"], "animation_qa")
        self.assertEqual(rework_task["depends_on"], [failed_task["id"]])
        self.assertIn("video_output", rework_task["instructions"])
        self.assertEqual(store.blocked_tasks(), [])  # queued != blocked

        blockers = [b for b in self.project.state.get("blockers") or []
                    if b["stage"] == "visual_qa"]
        self.assertTrue(blockers)
        self.assertIn("preserved", blockers[0]["reason"])

        # The failed run stays on disk byte-for-byte.
        before = {p: _sha256(p) for p in
                  glob.glob(os.path.join(run_dir, "**"), recursive=True)
                  if os.path.isfile(p)}
        self.assertGreaterEqual(len(before), 4)
        # A subsequent (rework) run writes a NEW directory...
        second = self.pipeline.run(steps=self.NO_RENDER)
        self.assertNotEqual(second["run_dir"], run_dir)
        # ...and the failed run's files are untouched.
        after = {p: _sha256(p) for p in before}
        self.assertEqual(before, after)

    def test_partial_run_refuses_to_modify_an_accepted_run(self):
        # Simulate an acceptance record pointing at the latest run, then
        # prove the pipeline refuses to resume into it.
        report = self.pipeline.run(steps=("storyboard", "style_bible"))
        accepted_path = os.path.join(self.project.dir, "animation",
                                     "accepted.json")
        os.makedirs(os.path.dirname(accepted_path), exist_ok=True)
        with open(accepted_path, "w", encoding="utf-8") as fh:
            json.dump({"run_dir": report["run_dir"],
                       "video_sha256": "x", "storyboard_sha256": "y",
                       "approved_by": "test"}, fh)
        with self.assertRaises(AnimationInputError):
            self.pipeline.run(steps=("style_bible",))


class ApprovalAndUploadLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_qa_failure_cannot_be_approved(self):
        project = make_project(self.tmp, "anim-approval-test")
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)
        pipeline.run(steps=("storyboard", "style_bible", "animation_assets",
                            "visual_qa"))  # no render -> QA fails
        with self.assertRaises(AnimationInputError) as caught:
            pipeline.approve()
        self.assertIn("refusing to approve", str(caught.exception))
        self.assertIsNone(pipeline.accepted())

    def test_publish_plan_is_dry_run_and_blocked_without_approval(self):
        project = make_project(self.tmp, "anim-publish-test")
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)
        pipeline.run(steps=("storyboard", "style_bible"))
        plan = pipeline.publish_plan()
        self.assertEqual(plan["mode"], "dry_run")
        self.assertFalse(plan["public"])
        self.assertTrue(plan["requires_human_approval"])
        self.assertFalse(plan["ready_for_upload"])
        reasons = " ".join(plan["approval"]["blockers"])
        self.assertIn("no human acceptance", reasons)
        self.assertIn("UPLOAD_ENABLED", reasons)

    def test_publish_plan_never_calls_the_uploader(self):
        project = make_project(self.tmp, "anim-no-upload-test")
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)
        pipeline.run(steps=("storyboard", "style_bible"))
        with mock.patch("src.upload.upload",
                        side_effect=AssertionError("upload called!")):
            plan = pipeline.publish_plan()
        self.assertFalse(plan["ready_for_upload"])

    def test_upload_lock_refuses_the_animation_artifact_by_default(self):
        from src import upload
        fake_video = os.path.join(self.tmp, "animation.mp4")
        with open(fake_video, "wb") as fh:
            fh.write(b"\x00" * 2048)
        previous = os.environ.pop("UPLOAD_ENABLED", None)
        try:
            with self.assertRaises(SystemExit) as caught:
                upload.assert_upload_permitted(video_path=fake_video)
            self.assertIn("UPLOAD_ENABLED", str(caught.exception))
        finally:
            if previous is not None:
                os.environ["UPLOAD_ENABLED"] = previous

    def test_review_queue_surfaces_in_the_consolidated_approval_list(self):
        project = make_project(self.tmp, "anim-review-test")
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)
        pipeline.run(steps=("storyboard", "style_bible", "animation_assets",
                            "visual_qa"))  # fails QA -> blocker + approval
        from src.orchestrator.dashboard import _human_approvals
        waiting = _human_approvals(project)
        animation_entries = [w for w in waiting
                             if w["stage"] == "visual_qa"]
        self.assertTrue(animation_entries)
        self.assertIn("rework", animation_entries[0]["reason"])


class HermeticityTests(unittest.TestCase):
    """The animation baseline makes ZERO network calls (criterion 6)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_storyboard_assets_and_qa_run_with_the_socket_disabled(self):
        project = make_project(self.tmp, "anim-hermetic-test")
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)

        def _no_socket(*_args, **_kwargs):
            raise AssertionError("animation pipeline opened a socket")

        with mock.patch.object(socket, "socket", side_effect=_no_socket), \
                mock.patch.object(socket, "create_connection",
                                  side_effect=_no_socket):
            report = pipeline.run(
                steps=("storyboard", "style_bible", "animation_assets",
                       "visual_qa"))
        self.assertTrue(report["steps"]["storyboard"]["summary"])
        self.assertEqual(report["qa"]["overall"], "fail")  # no video rendered
        self.assertIn("video_output", report["qa"]["failed"])

    def test_capability_report_is_honest_about_missing_pieces(self):
        from src.animation.capabilities import capability_report
        report = capability_report(None)
        self.assertEqual(report["network_required"]["state"], "ok")
        self.assertEqual(report["paid_services"]["state"], "ok")
        self.assertEqual(report["external_image_api"]["state"], "unavailable")
        self.assertIn("kokoro", report["kokoro_narrator"]["reason"])


class CliSurfaceTests(unittest.TestCase):
    def test_animate_command_is_registered_and_importable(self):
        from src.orchestrator import main as orch_main
        self.assertIn("animate", orch_main.HANDLERS)
        from src import cli
        self.assertEqual(cli.COMMANDS["deepscan"], "src.orchestrator.main")

    def test_animate_capabilities_runs_as_a_subprocess(self):
        import subprocess
        result = subprocess.run(
            [sys.executable, "-m", "src.orchestrator.main", "animate",
             "--capabilities"],
            cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        self.assertIn("ANIMATION CAPABILITIES", result.stdout)
        self.assertIn("network", result.stdout)


class CommittedSampleArtifactsTests(unittest.TestCase):
    """The committed sample episode must be real and validated (criterion 2)."""

    SAMPLE = os.path.join(ROOT, "episodes", "sample-animation-great-pyramid")

    def _latest_run(self) -> str:
        runs = sorted(glob.glob(os.path.join(self.SAMPLE, "animation",
                                             "run-*")))
        self.assertTrue(runs, "no committed sample run directory")
        return runs[-1]

    def test_committed_storyboard_and_manifest_validate(self):
        if not os.path.isdir(self.SAMPLE):
            self.skipTest("committed sample not present")
        run_dir = self._latest_run()
        with open(os.path.join(run_dir, "storyboard.json"),
                  encoding="utf-8") as fh:
            storyboard = json.load(fh)
        validate_storyboard(storyboard)
        with open(os.path.join(run_dir, "scene_manifest.json"),
                  encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(len(manifest["scenes"]), len(storyboard["scenes"]))
        self.assertEqual(storyboard["episode_id"],
                         "sample-animation-great-pyramid")

    def test_committed_sample_qa_report_passed_with_honest_warnings(self):
        if not os.path.isdir(self.SAMPLE):
            self.skipTest("committed sample not present")
        run_dir = self._latest_run()
        with open(os.path.join(run_dir, "animation_qa.json"),
                  encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertEqual(report["overall"], "pass",
                         report.get("failed"))
        self.assertEqual(report["narration_mode"], "tts_unavailable")
        self.assertTrue(report["warnings"],
                        "the missing-narration blocker must be reported")

    @requires_ffmpeg
    def test_committed_sample_cut_is_a_real_mp4(self):
        if not os.path.isdir(self.SAMPLE):
            self.skipTest("committed sample not present")
        video = os.path.join(self._latest_run(), "animation.mp4")
        self.assertTrue(is_valid_mp4(video))
        from src.animation.render import probe
        info = probe(video)
        self.assertEqual((info["width"], info["height"]), (1080, 1920))
        self.assertGreater(info["duration"], 5.0)
        self.assertTrue(info["has_audio"])


@requires_ffmpeg
class FullRenderTests(unittest.TestCase):
    """Criterion 3: a complete sample animation renders on the local path."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_pipeline_renders_and_passes_qa_then_human_gate(self):
        project = make_project(self.tmp, "anim-full-render", fast=True)
        pipeline = AnimationPipeline(project, adapters=None, root=self.tmp)
        report = pipeline.run()
        run_dir = report["run_dir"]

        video = os.path.join(run_dir, "animation.mp4")
        self.assertTrue(is_valid_mp4(video))
        from src.animation.render import probe
        info = probe(video)
        self.assertEqual((info["width"], info["height"]), (1080, 1920))
        target = report["steps"]["animation_render"]["duration"]
        self.assertAlmostEqual(info["duration"], target, delta=1.5)
        self.assertTrue(info["has_audio"])

        qa = report["qa"]
        self.assertEqual(qa["overall"], "pass",
                         [c for c in qa["checks"] if not c["ok"]])
        with open(os.path.join(run_dir, "storyboard.json"),
                  encoding="utf-8") as fh:
            storyboard = json.load(fh)
        self.assertEqual(storyboard["qa_status"], "passed")
        self.assertTrue(all(s["qa_status"] == "passed"
                            for s in storyboard["scenes"]))

        # Human gate: QA pass enqueues review; approval is a separate act.
        blockers = [b for b in project.state.get("blockers")
                    if b["stage"] == "visual_qa"]
        self.assertTrue(blockers, "QA pass must enqueue human review")
        accepted = pipeline.approve(by="human", note="test acceptance")
        self.assertTrue(os.path.exists(os.path.join(
            project.dir, "animation", "accepted.json")))
        self.assertEqual(accepted["approved_by"], "human")
        self.assertIsNone(next((b for b in project.state.get("blockers")
                                if b["stage"] == "visual_qa"), None))

        # Even accepted, upload stays locked without UPLOAD_ENABLED=true.
        plan = pipeline.publish_plan()
        self.assertFalse(plan["ready_for_upload"])
        self.assertTrue(any("UPLOAD_ENABLED" in b
                            for b in plan["approval"]["blockers"]))

        # Accepted artifacts are immutable: a rework run starts a new dir.
        before = _sha256(video)
        second = pipeline.run(steps=("storyboard", "style_bible",
                                     "animation_assets"))
        self.assertNotEqual(second["run_dir"], run_dir)
        self.assertEqual(_sha256(video), before)

    def test_render_scene_fails_loudly_without_an_asset(self):
        storyboard, run_dir = build_fixture_storyboard(self.tmp)
        scene = copy.deepcopy(storyboard["scenes"][0])
        scene["assets"] = []
        from src.animation.render import RenderError
        with self.assertRaises(RenderError) as caught:
            render_scene(scene, storyboard,
                         os.path.join(run_dir, "x.mp4"), workdir=run_dir)
        self.assertIn("no assets", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
