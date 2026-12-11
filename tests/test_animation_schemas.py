"""Animation Department — schemas, format profiles, storyboard, continuity.

Covers Issue #22 acceptance criterion 6 (schemas, format profiles,
continuity, evidence traceability at build time) with pure-stdlib tests that
run everywhere; the JSON Schema cross-check runs when ``jsonschema`` is
installed (it is in requirements.txt).
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.animation.continuity import (  # noqa: E402
    BIBLE_KIND,
    build_style_bible,
    check_continuity,
    load_style_bible,
    save_style_bible,
)
from src.animation.formats import (  # noqa: E402
    PROFILE_IDS,
    ProfileError,
    get_profile,
    validate_profile,
)
from src.animation.schemas import (  # noqa: E402
    SCHEMA_VERSION,
    StoryboardError,
    validate_storyboard,
)
from src.animation.storyboard import (  # noqa: E402
    build_storyboard,
    scene_manifest,
)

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
    {"id": "C003",
     "text": "Ramps and sledges appear in modern reconstructions of the work.",
     "tier": "DEBATED"},
]


def make_storyboard(**overrides) -> dict:
    kwargs = dict(
        episode_id="test-episode",
        topic="Test topic",
        script_text=SCRIPT,
        scenes=None,
        claims=CLAIMS,
        creative=None,
        profile_id="documentary_animation",
        output_format="short",
        narration_mode="tts_unavailable",
        style_bible_path="animation/style_bible.json",
    )
    kwargs.update(overrides)
    return build_storyboard(**kwargs)


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.storyboard = make_storyboard()

    def test_valid_storyboard_passes(self):
        self.assertEqual(validate_storyboard(self.storyboard),
                         self.storyboard)
        self.assertEqual(self.storyboard["schema_version"], SCHEMA_VERSION)

    def test_missing_scene_field_is_rejected_with_the_field_name(self):
        broken = copy.deepcopy(self.storyboard)
        del broken["scenes"][1]["duration_seconds"]
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("duration_seconds", str(caught.exception))

    def test_missing_visual_keys_are_rejected(self):
        broken = copy.deepcopy(self.storyboard)
        del broken["scenes"][0]["visual"]["camera"]
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("visual", str(caught.exception))
        self.assertIn("camera", str(caught.exception))

    def test_unknown_schema_version_is_refused(self):
        broken = copy.deepcopy(self.storyboard)
        broken["schema_version"] = "9.9.9"
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("unsupported", str(caught.exception))

    def test_duplicate_scene_ids_are_refused(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][1]["scene_id"] = broken["scenes"][0]["scene_id"]
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("duplicate scene_id", str(caught.exception))

    def test_overlapping_narration_is_refused(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][1]["narration"]["start"] = \
            broken["scenes"][0]["narration"]["start"]
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("before the previous scene ends", str(caught.exception))

    def test_asset_without_license_is_refused(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][0]["assets"] = [{
            "asset_id": "x", "path": "/tmp/x.png", "kind": "generated_local",
            "source": "test", "sha256": ""}]
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("license", str(caught.exception))

    def test_narration_mode_must_be_declared(self):
        broken = copy.deepcopy(self.storyboard)
        broken["narration"]["mode"] = "mystery_voice"
        with self.assertRaises(StoryboardError) as caught:
            validate_storyboard(broken)
        self.assertIn("narration.mode", str(caught.exception))

    def test_json_schema_file_validates_the_same_fixture(self):
        try:
            import jsonschema
        except ImportError:  # pragma: no cover - CI installs requirements
            self.skipTest("jsonschema not installed (declared in requirements)")
        schema_path = os.path.join(
            os.path.dirname(__file__), "..", "schemas",
            "storyboard.schema.json")
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(self.storyboard, schema)
        broken = copy.deepcopy(self.storyboard)
        del broken["scenes"][0]["evidence"]
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(broken, schema)


class FormatProfileTests(unittest.TestCase):
    def test_the_five_issue_profiles_exist(self):
        self.assertEqual(set(PROFILE_IDS), {
            "documentary_animation", "stickman_explainer",
            "historical_storytelling", "educational_explainer",
            "character_consistency"})

    def test_every_profile_is_structurally_valid(self):
        for profile_id in PROFILE_IDS:
            with self.subTest(profile=profile_id):
                self.assertEqual(validate_profile(profile_id), [])

    def test_character_consistency_is_a_skill_not_a_fourth_format(self):
        self.assertEqual(get_profile("character_consistency")["kind"], "skill")

    def test_unknown_profile_raises_with_the_available_list(self):
        with self.assertRaises(ProfileError) as caught:
            get_profile("mime_show")
        self.assertIn("documentary_animation", str(caught.exception))

    def test_profiles_carry_uncertainty_and_camera_contracts(self):
        for profile_id in PROFILE_IDS:
            profile = get_profile(profile_id)
            with self.subTest(profile=profile_id):
                self.assertTrue(profile["uncertainty_style"]["label"])
                self.assertIn(profile["default_motion"],
                              profile["shot_vocabulary"])
                self.assertTrue(profile["palette"])

    def test_returned_profile_is_a_copy(self):
        profile = get_profile("documentary_animation")
        profile["palette"] = ()
        self.assertTrue(get_profile("documentary_animation")["palette"])


class StoryboardBuilderTests(unittest.TestCase):
    def setUp(self):
        self.storyboard = make_storyboard()

    def test_segments_are_verbatim_script_slices(self):
        normalized = " ".join(SCRIPT.split())
        for scene in self.storyboard["scenes"]:
            self.assertIn(" ".join(scene["script_segment"].split()), normalized)

    def test_documented_claims_become_evidence_ids(self):
        scene = self.storyboard["scenes"][0]
        self.assertEqual(scene["evidence"]["basis"], "documented")
        self.assertIn("C001", scene["evidence"]["claim_ids"])
        self.assertFalse(scene["illustrative"])

    def test_uncertain_claims_force_a_labelled_reconstruction(self):
        matching = [s for s in self.storyboard["scenes"]
                    if "C003" in s["evidence"]["claim_ids"]]
        self.assertTrue(matching, "the DEBATED claim should match a scene")
        scene = matching[0]
        self.assertEqual(scene["evidence"]["basis"], "reconstruction")
        self.assertTrue(scene["illustrative"])
        self.assertTrue(scene["uncertainty_label"])
        self.assertIn("RECONSTRUCTION", scene["uncertainty_label"])

    def test_reconstruction_kind_is_labelled_even_with_documented_claims(self):
        storyboard = make_storyboard(creative={
            "scene_plans": [{"scene": 1, "shot": "establishing",
                             "keywords": ["plateau"]}]})
        scene = storyboard["scenes"][0]
        self.assertEqual(scene["visual"]["kind"], "reconstruction")
        self.assertTrue(scene["illustrative"])
        self.assertTrue(scene["uncertainty_label"])

    def test_camera_moves_stay_inside_the_profile_vocabulary(self):
        vocabulary = set(get_profile("documentary_animation")["shot_vocabulary"])
        for scene in self.storyboard["scenes"]:
            self.assertIn(scene["visual"]["camera"], vocabulary)

    def test_short_output_is_vertical_and_long_is_horizontal(self):
        short = make_storyboard(output_format="short")
        long_form = make_storyboard(output_format="long")
        self.assertEqual((short["output"]["width"], short["output"]["height"]),
                         (1080, 1920))
        self.assertEqual((long_form["output"]["width"],
                          long_form["output"]["height"]), (1920, 1080))

    def test_script_with_too_few_scenes_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            make_storyboard(script_text="One lone sentence. And one more.")
        self.assertIn("at least", str(caught.exception))

    def test_narration_timeline_is_cumulative_and_ordered(self):
        cursor = 0.0
        for scene in self.storyboard["scenes"]:
            self.assertAlmostEqual(scene["narration"]["start"], cursor,
                                   places=3)
            cursor = scene["narration"]["end"]
        self.assertAlmostEqual(self.storyboard["target_duration_seconds"],
                               cursor, places=3)

    def test_caption_cues_cover_each_scene(self):
        for scene in self.storyboard["scenes"]:
            cues = scene["captions"]["cues"]
            self.assertTrue(cues)
            self.assertGreaterEqual(cues[-1]["end"], cues[0]["start"])
            joined = " ".join(c["text"] for c in cues)
            self.assertTrue(joined.split())

    def test_scene_manifest_is_compact_and_validated(self):
        manifest = scene_manifest(self.storyboard)
        self.assertEqual(manifest["kind"], "deep_scan_scene_manifest")
        self.assertEqual(len(manifest["scenes"]),
                         len(self.storyboard["scenes"]))
        first = manifest["scenes"][0]
        self.assertIn("scene_id", first)
        self.assertIn("evidence", first)


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.storyboard = make_storyboard()
        self.bible = build_style_bible(
            "test-episode", "documentary_animation",
            characters=[{"id": "narrator-figure",
                         "name": "The Guide",
                         "description": "original stick guide"}])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bible_roundtrip_and_wrong_kind_refusal(self):
        path = save_style_bible(os.path.join(self.tmp, "bible.json"),
                                self.bible)
        loaded = load_style_bible(path)
        self.assertEqual(loaded["kind"], BIBLE_KIND)
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["kind"] = "something_else"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        with self.assertRaises(ValueError):
            load_style_bible(path)

    def test_fresh_storyboard_passes_continuity_with_its_bible(self):
        findings = check_continuity(self.storyboard, self.bible)
        self.assertTrue(all(f["ok"] for f in findings),
                        [f for f in findings if not f["ok"]])

    def test_missing_bible_fails_continuity(self):
        findings = check_continuity(self.storyboard, None)
        self.assertFalse(findings[0]["ok"])

    def test_foreign_style_profile_is_detected(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][0]["style_profile"] = "stickman_explainer"
        broken["format_profile"] = "stickman_explainer"
        findings = {f["check"]: f for f in check_continuity(broken, self.bible)}
        self.assertFalse(findings["scene_style_profiles"]["ok"])

    def test_undeclared_character_is_detected(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][0]["visual"]["characters"] = ["intruder"]
        findings = {f["check"]: f for f in check_continuity(broken, self.bible)}
        self.assertFalse(findings["characters_registered"]["ok"])
        self.assertIn("intruder", findings["characters_registered"]["detail"])

    def test_registered_character_passes(self):
        bible = build_style_bible(
            "test-episode", "documentary_animation",
            characters=[{"id": "guide", "name": "Guide"}])
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][0]["visual"]["characters"] = ["guide"]
        findings = {f["check"]: f for f in check_continuity(broken, bible)}
        self.assertTrue(findings["characters_registered"]["ok"])

    def test_off_vocabulary_camera_move_is_detected(self):
        broken = copy.deepcopy(self.storyboard)
        broken["scenes"][0]["visual"]["camera"] = "shaky_cams"
        findings = {f["check"]: f for f in check_continuity(broken, self.bible)}
        self.assertFalse(findings["camera_vocabulary"]["ok"])

    def test_bible_rejects_duplicate_character_ids(self):
        with self.assertRaises(ValueError):
            build_style_bible("x", "documentary_animation", characters=[
                {"id": "a"}, {"id": "a"}])


class CoreStageGraphUntouchedTests(unittest.TestCase):
    """Guard: the animation work must not have edited the core stage graph."""

    def test_documentary_stage_graph_is_unchanged(self):
        from src.orchestrator import contracts, registry, stages
        self.assertEqual(len(contracts.STAGES), 16)
        self.assertEqual(set(stages.STAGE_SPECS), set(contracts.STAGES))
        self.assertEqual(len(registry.workflow("documentary").stages), 14)

    def test_animation_stages_are_not_core_stages(self):
        from src.animation.pipeline import ANIMATION_STAGES
        from src.orchestrator import contracts
        overlap = set(ANIMATION_STAGES) & set(contracts.STAGES)
        self.assertEqual(overlap, set())


if __name__ == "__main__":
    unittest.main()
