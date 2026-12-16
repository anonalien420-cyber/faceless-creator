"""Fact/rights gate for the explainer renderer (src/explainer.py)."""
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import explainer  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAPER = {"title": "Paper", "url": "https://www.nature.com/articles/nature05357", "publisher": "Nature"}
WIKI = {"title": "Wiki", "url": "https://en.wikipedia.org/wiki/Antikythera_mechanism"}


def _episode():
    return {
        "id": "t",
        "audit": {"research_approved": True, "script_approved": True},
        "research": {"claims": [
            {"id": "c1", "text": "fact", "classification": "KNOWN", "sources": [PAPER]},
            {"id": "c2", "text": "origin", "classification": "DEBATED", "sources": [PAPER]},
        ]},
        "explainer": {"scenes": [
            {"id": "s1", "narration": "It predicted eclipses.", "claim_ids": ["c1"],
             "visual": {"kind": "cartoon", "file": "art/x.jpg", "ai_generated": True}},
            {"id": "s2", "narration": "Its maker remains unknown.", "claim_ids": ["c2"],
             "visual": {"kind": "photo", "url": "https://upload.wikimedia.org/x.jpg",
                        "source_page": "https://commons.wikimedia.org/wiki/File:X.jpg",
                        "license": "CC BY-SA 4.0", "credit": "Someone"}},
        ]},
    }



class ExplainerGateTests(unittest.TestCase):
    def test_valid_package_passes(self):
        assert explainer.gate(_episode()) == []


    def test_requires_both_approvals(self):
        ep = _episode()
        ep["audit"]["script_approved"] = False
        assert any("script_approved" in p for p in explainer.gate(ep))


    def test_narration_without_claims_is_blocked(self):
        ep = _episode()
        ep["explainer"]["scenes"][0]["claim_ids"] = []
        assert any("no claim_ids" in p for p in explainer.gate(ep))


    def test_unknown_claim_id_is_blocked(self):
        ep = _episode()
        ep["explainer"]["scenes"][0]["claim_ids"] = ["c99"]
        assert any("unknown claim c99" in p for p in explainer.gate(ep))


    def test_wikipedia_only_known_claim_is_blocked(self):
        ep = _episode()
        ep["research"]["claims"][0]["sources"] = [WIKI]
        assert any("only lead sources" in p for p in explainer.gate(ep))


    def test_unsourced_claim_is_blocked(self):
        ep = _episode()
        ep["research"]["claims"][0]["sources"] = []
        assert any("no sources" in p for p in explainer.gate(ep))


    def test_debated_claim_needs_hedging(self):
        ep = _episode()
        ep["explainer"]["scenes"][1]["narration"] = "It was built in Corinth."
        assert any("without hedging" in p for p in explainer.gate(ep))


    def test_real_asset_needs_allowed_licence_and_credit(self):
        for bad in ("", "CC BY-NC 4.0", "All rights reserved", "CC BY-ND 4.0"):
            ep = _episode()
            ep["explainer"]["scenes"][1]["visual"]["license"] = bad
            assert any("licence" in p for p in explainer.gate(ep)), bad
        ep = _episode()
        del ep["explainer"]["scenes"][1]["visual"]["credit"]
        assert any("credit" in p for p in explainer.gate(ep))


    def test_cartoon_must_declare_provenance(self):
        ep = _episode()
        del ep["explainer"]["scenes"][0]["visual"]["ai_generated"]
        assert any("ai_generated" in p for p in explainer.gate(ep))


    def test_cartoon_is_always_labelled(self):
        scene = _episode()["explainer"]["scenes"][0]
        assert explainer._scene_label(scene) == "ILLUSTRATION"


    def test_sample_episode_passes_gate_and_sources_are_not_leads(self):
        path = os.path.join(ROOT, "episodes", "antikythera-mechanism")
        ep, _ = explainer.load_package(path)
        assert explainer.gate(ep) == []
        text = explainer.sources_markdown(ep)
        assert "nature.com" in text and "wikipedia.org" not in text


    def test_caption_phrases_break_on_punctuation(self):
        words = [{"text": w, "start": i, "end": i + 1}
                 for i, w in enumerate("In 1900, divers found a wreck.".split())]
        phrases = explainer._wrap_words(words, 40)
        assert [" ".join(w["text"] for w in p) for p in phrases] == ["In 1900,", "divers found a wreck."]

    def test_voynich_episode_passes_gate(self):
        path = os.path.join(ROOT, "episodes", "voynich-manuscript")
        ep, _ = explainer.load_package(path)
        assert explainer.gate(ep) == []
        text = explainer.sources_markdown(ep)
        assert "yale.edu" in text and "wikipedia.org" not in text
        assert ep["explainer"].get("music_credit")


    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_music_bed_is_audible_in_gaps(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            voice = os.path.join(d, "v.wav")
            # 3 s of "speech" (tone), then 21 s of pause where only the bed plays
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "sine=f=220:d=3", "-ar", "48000", voice], check=True)
            music = os.path.join(ROOT, "assets", "music", "lightless-dawn-kevin-macleod.ogg")
            out = os.path.join(d, "mix.m4a")
            explainer.build_audio([voice], [24.0], music, out, d)
            res = subprocess.run(["ffmpeg", "-hide_banner", "-ss", "12", "-t", "6", "-i", out,
                                  "-af", "volumedetect", "-f", "null", "-"],
                                 capture_output=True, text=True)
            mean = float(res.stderr.split("mean_volume:")[1].split()[0])
            assert mean > -35, f"music bed too quiet in gaps: {mean} dB"

    def test_host_aside_needs_no_claims_but_must_be_fact_free(self):
        ep = _episode()
        ep["explainer"]["host"] = {"pack": "assets/host/archie"}
        ep["explainer"]["scenes"].append({"id": "hi", "aside": True, "narration": "I'm Archie. Let's dig in.",
                                          "claim_ids": [], "visual": {"kind": "host"}})
        assert explainer.gate(ep) == []
        ep["explainer"]["scenes"][-1]["narration"] = "In 1912 it was sold."
        assert any("aside" in p for p in explainer.gate(ep))


    def test_host_scene_requires_host_pack(self):
        ep = _episode()
        ep["explainer"]["scenes"].append({"id": "hi", "aside": True, "narration": "Hello there.",
                                          "claim_ids": [], "visual": {"kind": "host"}})
        assert any("explainer.host" in p for p in explainer.gate(ep))


    def test_mouth_never_gapes_and_closes_in_silence(self):
        import numpy as np
        env = np.concatenate([np.zeros(10), np.ones(60), np.zeros(10)]).astype("float32")
        words = [{"text": "talking", "start": 0.0, "end": 99.0}]
        shapes = explainer.mouth_track(env, words, 30, 0.0)
        assert shapes[:5] == ["closed"] * 5 and shapes[-3:] == ["closed"] * 3
        run, longest = 0, 0
        for a, b in zip(shapes, shapes[1:], strict=False):
            run = run + 1 if a == b and a != "closed" else 0
            longest = max(longest, run)
        assert longest <= 8


    def test_host_pack_composites_every_pose_and_mouth(self):
        host = explainer.Host(os.path.join(ROOT, "assets", "host", "archie"))
        for pose in host.meta["poses"]:
            for mouth in ("closed", "mid", "wide", "oo"):
                assert host.sprite(pose, mouth, blink=mouth == "mid").size == tuple(host.meta["size"])
        from PIL import Image
        frame = Image.new("RGBA", (640, 360), (0, 0, 0, 255))
        host.draw(frame, "corner", "point", "wide", False, 0.5, 0.8, 1.0)
        host.draw(frame, "full", "open", "mid", True, 0.5, 0.2, 0.5)
        assert frame.getbbox() is not None


if __name__ == "__main__":
    unittest.main()
