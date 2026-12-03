"""Locked-narrator tests: every shipped narration is Kokoro bm_george.

The channel's narrator (user choice, 2026-11-03) is Kokoro "bm_george" —
a British male storyteller voice at speed 0.9, open-weight and free ($0
preserved). These tests guard that lock end to end:

1. config.yaml ships narrator_tier "local" + narrator_voice "bm_george"
   at speed 0.9, for all narration (long-form and Shorts share the same
   narrate entry point).
2. The local tier FAILS LOUDLY when Kokoro cannot load or the configured
   voice is not a Kokoro voice — never a silent Edge TTS fallback, so a
   wrong voice can never ship unnoticed.
3. The run manifest records the voice/engine actually used, per run and
   per video, so every run is verifiable after the fact.
4. Where Kokoro is installed (GitHub Actions installs it in daily.yml
   and tests.yml, mirroring the daily environment, with the
   hexgrad/Kokoro-82M download cached), a REAL render proves it: the
   daily workflow's exact narration entry point (`python -m src.narrate`
   with the shipped config.yaml) synthesizes with bm_george, and ffmpeg
   renders a video around that Kokoro narration.

Pure-Python tests run everywhere; real-synthesis tests skip when
kokoro + soundfile are not installed and render assertions skip without
ffmpeg (same convention as the other test modules).
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import config, narrate
from src import run as pipeline

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SHIPPED_CONFIG = os.path.join(REPO_ROOT, "config.yaml")

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
requires_ffmpeg = unittest.skipUnless(HAS_FFMPEG, "ffmpeg + ffprobe required")

HAS_KOKORO = all(importlib.util.find_spec(m) is not None
                 for m in ("kokoro", "soundfile"))
requires_kokoro = unittest.skipUnless(
    HAS_KOKORO, "kokoro + soundfile required for real synthesis "
                "(pip install kokoro soundfile; installed in CI)")


def _run(cmd, timeout=600):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {(result.stderr or '')[-800:]}")
    return result


def _ffprobe_duration(path):
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", path])
    return float(out.stdout.strip())


class _TmpCwd(unittest.TestCase):
    """Run each test in its own cwd so data/ writes never leak."""

    def setUp(self):
        self._old = os.getcwd()
        self._tmp = tempfile.mkdtemp()
        os.chdir(self._tmp)
        os.makedirs("data", exist_ok=True)

    def tearDown(self):
        os.chdir(self._old)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _write_scripts(self, text="A mystery worth telling properly.",
                       topic="The locked narrator test"):
        path = os.path.join(self._tmp, "scripts.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([{"rank": 1, "topic": topic, "text": text}], fh)
        return path

    def _narrate_entries(self):
        if not os.path.exists("data/run_log.json"):
            return []
        with open("data/run_log.json", encoding="utf-8") as fh:
            steps = json.load(fh).get("steps", [])
        return [s["detail"] for s in steps
                if str(s.get("step", "")).startswith("narrate:")
                and isinstance(s.get("detail"), dict)]


# ------------------------------------------------------- the shipped config
class ShippedConfigLockTests(unittest.TestCase):
    def test_config_ships_local_tier_bm_george_at_0_9(self):
        cfg = config.load_config(SHIPPED_CONFIG)
        self.assertEqual(cfg["narrator_tier"], "local")
        self.assertEqual(cfg["narrator_voice"], "bm_george")
        self.assertAlmostEqual(float(cfg["narrator_speed"]), 0.9)
        self.assertEqual(config.validate_config(cfg), [])

    def test_locked_voice_is_a_british_male_kokoro_id(self):
        cfg = config.load_config(SHIPPED_CONFIG)
        voice = cfg["narrator_voice"]
        self.assertRegex(voice, narrate.KOKORO_VOICE_RE)
        self.assertTrue(voice.startswith("bm_"), "b = British, m = male")
        # The channel language stays English, so narrate's multi-language
        # override never replaces the locked voice with an edge-tts one.
        self.assertEqual(str(cfg.get("language", "en")).split("-")[0].lower(), "en")

    def test_kokoro_voice_pattern_rejects_edge_voices(self):
        self.assertTrue(narrate.KOKORO_VOICE_RE.match("bm_george"))
        self.assertTrue(narrate.KOKORO_VOICE_RE.match("af_heart"))
        self.assertIsNone(narrate.KOKORO_VOICE_RE.match("en-US-ChristopherNeural"))
        self.assertIsNone(narrate.KOKORO_VOICE_RE.match(""))


# ------------------------------------------------- never a silent fallback
class LocalTierFailsLoudlyTests(_TmpCwd):
    """tier=local must FAIL — never quietly ship Edge TTS or another voice."""

    def _run_main(self, config_path, scripts):
        """narrate.main with narrate_edge booby-trapped: any fallback call
        is recorded, so 'no Edge fallback' is asserted, not assumed."""
        edge_calls = []

        def _no_edge_fallback(*args, **kwargs):
            edge_calls.append((args, kwargs))
            raise AssertionError("narrate_edge must not run for tier=local")

        outdir = os.path.join(self._tmp, "audio")
        err = io.StringIO()
        with mock.patch.object(narrate, "narrate_edge", _no_edge_fallback), \
                contextlib.redirect_stderr(err):
            rc = narrate.main(["--input", scripts, "--outdir", outdir,
                               "--config", config_path])
        return rc, outdir, edge_calls, err.getvalue()

    def test_missing_kokoro_fails_the_step_instead_of_using_edge(self):
        scripts = self._write_scripts()
        # Simulate a runner where Kokoro is not installed/importable.
        with mock.patch.dict(sys.modules, {"kokoro": None}):
            rc, outdir, edge_calls, err = self._run_main(SHIPPED_CONFIG, scripts)
        self.assertEqual(rc, 1, "narration must fail loudly without Kokoro")
        self.assertEqual(edge_calls, [], "never a silent Edge TTS fallback")
        self.assertFalse(os.path.exists(os.path.join(outdir, "01-the-locked-narrator-test.mp3")),
                         "no audio may ship when the locked narrator cannot load")
        self.assertIn("Kokoro", err)
        self.assertIn("bm_george", err)
        self.assertEqual(self._narrate_entries(), [],
                         "a failed narration must not be logged as narrated")

    def test_non_kokoro_voice_fails_instead_of_substituting(self):
        cfg_path = os.path.join(self._tmp, "config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write('narrator_tier: "local"\n'
                     'narrator_voice: "en-US-ChristopherNeural"\n'
                     'narrator_speed: 1.0\n')
        scripts = self._write_scripts()
        rc, outdir, edge_calls, err = self._run_main(cfg_path, scripts)
        self.assertEqual(rc, 1)
        self.assertEqual(edge_calls, [])
        self.assertFalse(os.path.exists(os.path.join(outdir, "01-the-locked-narrator-test.mp3")))
        self.assertIn("Kokoro voice ID", err,
                      "the error must say a Kokoro voice is required")


# --------------------------------------------- manifest records the voice
class ManifestNarrationTests(_TmpCwd):
    def _manifest(self, steps, outputs):
        log = {"started_at": "2026-11-03T12:00:00+00:00",
               "finished_at": "2026-11-03T12:30:00+00:00",
               "status": "ok",
               "metrics": {"render_seconds": {"short": 42.0}},
               "steps": steps}
        args = argparse.Namespace(upload=False, in_process=False)
        pipeline._write_manifest(log, outputs, "history mysteries", args)
        with open("data/run_manifest.json", encoding="utf-8") as fh:
            return json.load(fh)

    def test_manifest_records_voice_and_engine_actually_used(self):
        steps = [
            # run.py's own narrate:<fmt> step (string detail) must be ignored;
            # only narrate.py's per-clip dict entries count.
            {"step": "narrate:short", "status": "ok", "detail": "Narrated -> ..."},
            {"step": "narrate:Lost city of gold",
             "detail": {"voice": "bm_george", "tier": "local",
                        "used": "kokoro (bm_george)", "speed": 0.9, "pause_ms": 350}},
            {"step": "narrate:The second mystery",
             "detail": {"voice": "bm_george", "tier": "local",
                        "used": "cached", "speed": 0.9, "pause_ms": 350}},
        ]
        outputs = [
            {"script": {"topic": "Lost city of gold"}, "format": "short",
             "video": "data/videos_short/01-lost-city-of-gold.mp4",
             "narration": "data/audio_mixed_short/01-lost-city-of-gold.mp3",
             "qa_report": "data/qa_report_short_01.json"},
            {"script": {"topic": "The second mystery"}, "format": "short",
             "video": "data/videos_short/02-the-second-mystery.mp4",
             "narration": "data/audio_mixed_short/02-the-second-mystery.mp3",
             "qa_report": "data/qa_report_short_02.json"},
        ]
        manifest = self._manifest(steps, outputs)
        narration = manifest["narration"]
        self.assertEqual(narration["voice"], ["bm_george"])
        self.assertEqual(narration["tier"], ["local"])
        self.assertEqual(narration["clips"], 2)
        self.assertEqual(set(narration["engine_used"]), {"kokoro (bm_george)", "cached"})
        self.assertEqual(narration["speed"], [0.9])
        # Per-video verifiability.
        by_video = {u["video"]: u for u in manifest["uploads"]}
        first = by_video["data/videos_short/01-lost-city-of-gold.mp4"]
        self.assertEqual(first["narration_voice"], "bm_george")
        self.assertEqual(first["narration_engine"], "kokoro (bm_george)")
        second = by_video["data/videos_short/02-the-second-mystery.mp4"]
        self.assertEqual(second["narration_voice"], "bm_george")
        self.assertEqual(second["narration_engine"], "cached")

    def test_manifest_narration_empty_when_nothing_narrated(self):
        manifest = self._manifest([{"step": "trends", "status": "ok", "detail": "x"}], [])
        self.assertEqual(manifest["narration"], {})


# --------------------------------------- real synthesis + real ffmpeg render
@requires_kokoro
class KokoroLockedNarratorRenderTests(unittest.TestCase):
    """Prove the shipped narration IS Kokoro bm_george, with a real render.

    Runs the daily workflow's exact narration entry point — `python -m
    src.narrate` with the shipped config.yaml (tier local, bm_george,
    speed 0.9) — in a subprocess, asserts the engine/voice actually used
    from the run log, then renders a 1080x1920 video around that Kokoro
    narration with ffmpeg and probes the result (streams, duration,
    non-silent audio). One synthesis per class (setUpClass) keeps it fast.
    """

    TEXT = ("Deep beneath the sands of Egypt lies a city that vanished "
            "overnight. For three thousand years, no one could explain how "
            "it disappeared. Modern satellite scans are finally revealing "
            "what the ancients could not see.")

    @classmethod
    def setUpClass(cls):
        cls._old_cwd = os.getcwd()
        cls.tmp = tempfile.mkdtemp(prefix="kokoro-locked-narrator-")
        os.chdir(cls.tmp)
        os.makedirs("data", exist_ok=True)
        cls.scripts = os.path.join(cls.tmp, "scripts.json")
        with open(cls.scripts, "w", encoding="utf-8") as fh:
            json.dump([{"rank": 1, "topic": "The city that vanished",
                        "text": cls.TEXT}], fh)
        cls.outdir = os.path.join(cls.tmp, "audio")
        cls.mp3 = os.path.join(cls.outdir, "01-the-city-that-vanished.mp3")
        env = dict(os.environ, PYTHONPATH=REPO_ROOT)
        cls.proc = subprocess.run(
            [sys.executable, "-m", "src.narrate", "--input", cls.scripts,
             "--outdir", cls.outdir, "--config", SHIPPED_CONFIG],
            capture_output=True, text=True, timeout=1800, cwd=cls.tmp, env=env)

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls._old_cwd)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _assert_narrated_ok(self):
        self.assertEqual(
            self.proc.returncode, 0,
            "python -m src.narrate (daily narration step) failed:\n"
            f"stdout:\n{self.proc.stdout[-2000:]}\nstderr:\n{self.proc.stderr[-2000:]}")

    def _run_log_entry(self):
        """The synthesis entry from setUpClass's subprocess run — the FIRST
        narrate: entry in the class's run log (alphabetically earlier tests
        such as the cached re-run may append further entries after it)."""
        with open("data/run_log.json", encoding="utf-8") as fh:
            steps = json.load(fh).get("steps", [])
        entries = [s["detail"] for s in steps
                   if str(s.get("step", "")).startswith("narrate:")
                   and isinstance(s.get("detail"), dict)]
        self.assertTrue(entries, "no narrate: entry in the run log")
        self.assertNotEqual(entries[0].get("used"), "cached",
                            "the first entry must be the real synthesis, not a cache hit")
        return entries[0]

    def test_voice_actually_used_is_kokoro_bm_george(self):
        self._assert_narrated_ok()
        detail = self._run_log_entry()
        self.assertEqual(detail["used"], "kokoro (bm_george)",
                         "the engine that really synthesized must be Kokoro bm_george")
        self.assertEqual(detail["voice"], "bm_george")
        self.assertEqual(detail["tier"], "local")
        self.assertAlmostEqual(float(detail["speed"]), 0.9)
        self.assertIn("kokoro (bm_george)", self.proc.stdout)

    def test_narration_audio_and_timings_sidecar_written(self):
        self._assert_narrated_ok()
        self.assertTrue(os.path.exists(self.mp3))
        self.assertGreater(os.path.getsize(self.mp3), 1000,
                           "narration must not be trivial/empty")
        sidecar = self.mp3 + ".timings.json"
        self.assertTrue(os.path.exists(sidecar),
                        "Kokoro must write the timings sidecar for captions")
        with open(sidecar, encoding="utf-8") as fh:
            timings = json.load(fh)
        self.assertTrue(timings.get("words") or timings.get("sentences"))
        for cue in (timings.get("sentences") or []):
            self.assertLessEqual(cue["start"], cue["end"])
        if HAS_FFMPEG:
            self.assertGreater(_ffprobe_duration(self.mp3), 1.0)

    def test_cached_rerun_still_records_the_locked_voice(self):
        """A cache hit (same script + voice + tier) skips synthesis but must
        still log bm_george, so the manifest stays verifiable on re-runs."""
        self._assert_narrated_ok()
        rc = narrate.main(["--input", self.scripts, "--outdir", self.outdir,
                           "--config", SHIPPED_CONFIG])
        self.assertEqual(rc, 0)
        with open("data/run_log.json", encoding="utf-8") as fh:
            steps = json.load(fh).get("steps", [])
        entries = [s["detail"] for s in steps
                   if str(s.get("step", "")).startswith("narrate:")
                   and isinstance(s.get("detail"), dict)]
        self.assertEqual(entries[-1]["used"], "cached")
        self.assertEqual(entries[-1]["voice"], "bm_george")
        self.assertEqual(entries[-1]["tier"], "local")

    @requires_ffmpeg
    def test_real_ffmpeg_render_with_kokoro_narration(self):
        self._assert_narrated_ok()
        narration_seconds = _ffprobe_duration(self.mp3)
        self.assertGreater(narration_seconds, 1.0)
        video = os.path.join(self.tmp, "kokoro_bm_george_render.mp4")
        _run(["ffmpeg", "-y", "-v", "error",
              "-f", "lavfi", "-i",
              f"color=c=0x101820:s=1080x1920:r=30:d={narration_seconds:.3f}",
              "-i", self.mp3,
              "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "128k", "-shortest", video], timeout=900)
        self.assertTrue(os.path.exists(video))
        probe = _run(["ffprobe", "-v", "error", "-show_entries",
                      "stream=codec_type,codec_name", "-show_entries",
                      "format=duration", "-of", "json", video])
        info = json.loads(probe.stdout)
        codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
        self.assertIn("video", codecs)
        self.assertIn("audio", codecs, "the render must carry the Kokoro narration")
        self.assertAlmostEqual(float(info["format"]["duration"]),
                               narration_seconds, delta=1.0)
        # Non-silent: the Kokoro narration is audible in the render.
        detect = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", video, "-af", "volumedetect",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=300)
        mean = [ln for ln in detect.stderr.splitlines() if "mean_volume" in ln]
        self.assertTrue(mean, f"volumedetect output missing: {detect.stderr[-500:]}")
        mean_db = float(mean[0].split("mean_volume:")[1].split("dB")[0].strip())
        self.assertGreater(mean_db, -60.0,
                           f"render audio looks silent (mean_volume {mean_db} dB)")


if __name__ == "__main__":
    unittest.main()
