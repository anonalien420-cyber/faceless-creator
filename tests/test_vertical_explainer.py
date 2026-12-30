"""Offline tests for reusable archive-print rendering and its free narrator."""
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

from src import explainer
from src.host_animation import AnimatedHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "episodes/antikythera-vertical"


class VerticalExplainerTests(unittest.TestCase):
    def setUp(self):
        self.episode, self.directory = explainer.load_package(str(PACKAGE))

    def renderer(self, index=0, words=()):
        scene = copy.deepcopy(self.episode["explainer"]["scenes"][index])
        scene["_style"] = "archive_print"
        scene["_words"] = words
        scene["_art_paths"] = {
            k: str(PACKAGE / v["file"]) for k, v in scene["illustration"].items()
        }
        return explainer.scene_renderer(scene, str(PACKAGE / scene["visual"]["file"]),
                                         216, 384, 8, {})

    def test_unapproved_sample_never_passes_production_gate(self):
        self.assertFalse(self.episode["audit"]["research_approved"])
        self.assertFalse(self.episode["audit"]["script_approved"])
        self.assertEqual(len(explainer.gate(self.episode)), 2)
        self.assertEqual(explainer.gate(self.episode, preview=True), [])
        queue = (ROOT / "episodes/queue.txt").read_text()
        self.assertNotIn("antikythera-vertical", queue)

    def test_preview_preserves_factual_and_licence_gate(self):
        self.episode["research"]["claims"][0]["sources"] = []
        self.episode["explainer"]["scenes"][0]["visual"]["license"] = "CC BY-NC 4.0"
        errors = explainer.gate(self.episode, preview=True)
        self.assertTrue(any("sources" in e for e in errors))
        self.assertTrue(any("licence" in e for e in errors))

    def test_art_and_photo_cannot_be_misrepresented(self):
        scene = self.episode["explainer"]["scenes"][0]
        scene["visual"]["ai_generated"] = True
        scene["illustration"]["background"].pop("ai_generated")
        errors = explainer.gate(self.episode, preview=True)
        self.assertTrue(any("historical photos" in e for e in errors))
        self.assertTrue(any("art declaration" in e for e in errors))

    def test_source_credits_disclose_photo_framing(self):
        text = explainer.sources_markdown(self.episode)
        self.assertIn("cropped/resized", text)
        self.assertIn("Logg Tandy", text)
        self.assertIn("CC BY 4.0", text)
        self.assertIn("nature05357", text)

    def test_invalid_crop_and_orientation_rejected(self):
        self.episode["explainer"]["format"] = "long"
        self.episode["explainer"]["scenes"][0]["visual"]["crop"] = [1, 0, 0, 1]
        self.episode["explainer"]["scenes"][0]["print_angle"] = 80
        errors = explainer.gate(self.episode, preview=True)
        for expected in ("format: short", "photo crop", "print_angle"):
            self.assertTrue(any(expected in e for e in errors))

    def test_all_five_layouts_keep_credit_clear_and_move(self):
        for i in range(5):
            renderer = self.renderer(i)
            self.assertIsNotNone(renderer.credit_guard.getbbox())
            first, later = renderer.base(0), renderer.base(4)
            self.assertEqual(first.size, (216, 384))
            self.assertIsNotNone(ImageChops.difference(first, later).getbbox())
            self.assertEqual(renderer.base(4).tobytes(), later.tobytes())
            # The protected attribution area is independent of host pose/mouth motion.
            original = renderer.host.frame
            renderer.host.frame = lambda t: Image.new("RGBA", (760, 1000))
            without_host = renderer.base(4)
            renderer.host.frame = original
            diff = ImageChops.difference(later, without_host).convert("L").resize((864, 1536))
            protected = renderer.credit_guard.point(lambda v: 255 if v == 255 else 0)
            # Resampling can blend at the guard edge: compare an eroded interior.
            from PIL import ImageFilter
            protected = protected.filter(ImageFilter.MinFilter(13))
            self.assertIsNone(ImageChops.multiply(diff, protected).getbbox())

    def test_long_renderer_selection_is_unchanged(self):
        scene = {"id": "classic", "visual": {"kind": "photo"}}
        photo = str(PACKAGE / "media/fragA.webp")
        renderer = explainer.scene_renderer(scene, photo, 192, 108, 4, {})
        self.assertIsInstance(renderer, explainer.SceneRenderer)
        self.assertEqual(renderer.base(1).size, (192, 108))
        original, _ = explainer.load_package(str(ROOT / "episodes/antikythera-mechanism"))
        self.assertEqual(explainer.gate(original), [])

    def test_free_voice_config_precedence_and_no_paid_engine(self):
        cfg = {"explainer_narration": {"voice": "am_adam", "speed": 1.1}}
        self.assertEqual(explainer.narration_options({}, {}), ("kokoro", "bm_george", .92))
        self.assertEqual(explainer.narration_options({}, cfg), ("kokoro", "am_adam", 1.1))
        exp = {"narrator": {"voice": "bf_emma", "speed": .95}}
        self.assertEqual(explainer.narration_options(exp, cfg), ("kokoro", "bf_emma", .95))
        self.assertEqual(explainer.narration_options(exp, cfg, voice="bm_george", speed=1),
                         ("kokoro", "bm_george", 1.0))
        for kwargs in ({"engine": "elevenlabs"}, {"voice": "not-kokoro"}, {"speed": 0}):
            with self.assertRaises(ValueError):
                explainer.narration_options({}, {}, **kwargs)

    def test_audio_cache_changes_with_voice_and_speed(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = str(Path(tmp) / "scene.wav")

            def synth(text, voice, out, speed):
                # A real valid audio fixture, no network and no voice substitution.
                import wave
                with wave.open(out, "wb") as audio:
                    audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                    audio.writeframes(bytes(24000 * 2))

            with patch("src.narrate.narrate_kokoro", side_effect=synth) as call:
                explainer.narrate_scene("A bronze machine.", wav, "bm_george", .92)
                explainer.narrate_scene("A bronze machine.", wav, "bm_george", .92)
                self.assertEqual(call.call_count, 1)
                explainer.narrate_scene("A bronze machine.", wav, "am_adam", .92)
                explainer.narrate_scene("A bronze machine.", wav, "am_adam", 1)
                self.assertEqual(call.call_count, 3)

    def test_missing_kokoro_is_loud_not_a_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("src.narrate.narrate_kokoro", side_effect=RuntimeError("Kokoro missing")):
                with patch("src.narrate.narrate_edge") as edge:
                    with self.assertRaisesRegex(RuntimeError, "Kokoro missing"):
                        explainer.narrate_scene("A bronze machine.", str(Path(tmp) / "x.wav"),
                                                "bm_george", .92)
                    edge.assert_not_called()

    def test_heart_sample_and_michael_one_setting(self):
        exp = self.episode["explainer"]
        self.assertEqual(explainer.narration_options(exp, {})[1], "af_heart")
        exp["narrator"]["voice"] = "am_michael"
        self.assertEqual(explainer.narration_options(exp, {})[1], "am_michael")
        with self.assertRaisesRegex(ValueError, "pose in the rig"):
            AnimatedHost(str(PACKAGE / "art/host/rig.json"), [], [{"word": 0, "pose": "missing"}])

    def test_word_timed_lips_pause_blink_and_pose(self):
        rig = str(PACKAGE / "art/host/rig.json")
        words = [{"text": "wow", "start": 0, "end": .5},
                 {"text": "bronze", "start": 1, "end": 1.5}]
        host = AnimatedHost(rig, words, [{"word": 1, "pose": "point"}])
        self.assertEqual(host.state(.1)["mouth"], "round")
        self.assertEqual(host.state(.8)["mouth"], "closed")
        self.assertEqual(host.state(1.2)["pose"], "point")
        self.assertTrue(host.state(3.15)["blink"])
        self.assertFalse(host.state(3.4)["blink"])
        self.assertNotEqual(host.frame(.1).tobytes(), host.frame(.8).tobytes())

    @unittest.skipUnless(explainer.shutil.which("ffmpeg"), "ffmpeg required")
    def test_encoded_preview_and_long_smoke(self):
        """Exercises the real raw-frame encoder and watermarked preview output."""
        with tempfile.TemporaryDirectory() as tmp:
            for short in (False, True):
                if short:
                    renderer = self.renderer()
                    scene, asset = renderer.scene, str(PACKAGE / "media/fragA.webp")
                    scene["_preview"] = True
                    w, h = 216, 384
                else:
                    scene = {"id": "long", "visual": {"kind": "photo"}}
                    asset, w, h = str(PACKAGE / "media/fragA.webp"), 192, 108
                out = str(Path(tmp) / f"{short}.mp4")
                explainer.render_scene_segment((scene, asset, None, w, h, .2, [], out, {}))
                probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                                  "stream=width,height,codec_name", "-of", "json", out])
                stream = json.loads(probe)["streams"][0]
                self.assertEqual((stream["width"], stream["height"]), (w, h))
                self.assertEqual(stream["codec_name"], "h264")


if __name__ == "__main__":
    unittest.main()
