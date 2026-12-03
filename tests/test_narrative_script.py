import unittest

from src import qa, script


class NarrativeScriptTests(unittest.TestCase):
    def setUp(self):
        self.facts = [
            {"text": "The observatory opened in 1897.",
             "source": {"title": "Observatory history", "url": "https://example.org/history"}},
            {"text": "Its main telescope was built by local engineers.",
             "source": {"title": "Engineering archive", "url": "https://example.org/archive"}},
            {"text": "The original dome is still in use.",
             "source": {"title": "Observatory history", "url": "https://example.org/history"}},
        ]

    def test_narrative_uses_sourced_facts_and_curiosity_beats(self):
        result = script.build_narrative_script(
            "the old observatory", candidate_facts=self.facts)
        self.assertEqual(result["style"], "narrative")
        self.assertEqual(len(result["facts_used"]), 3)
        self.assertIn("The observatory opened in 1897.", result["text"])
        self.assertIn("How does the next detail fit?", result["text"])
        self.assertIn("Here is the clearest supported takeaway", result["text"])
        self.assertIn("Next, let us ask what another reliable source", result["text"])
        self.assertEqual(result["sources"][0]["url"], "https://example.org/history")
        self.assertFalse(result["needs_research"])

    def test_long_narrative_uses_more_sourced_material_to_reach_length(self):
        facts = [{
            "text": f"Record {i} describes a verified, detailed observation that researchers documented about the subject during the historical investigation.",
            "source": {"title": "Research archive", "url": "https://example.org/archive"},
        } for i in range(60)]
        result = script.build_narrative_script(
            "a historical investigation", candidate_facts=facts,
            target_words=1500, fmt="long")
        self.assertGreaterEqual(result["word_count"], 1200)
        self.assertGreater(len(result["facts_used"]), 4)
        self.assertFalse(result["needs_more_research"])

    def test_narrative_does_not_turn_unsourced_prose_into_facts(self):
        result = script.build_narrative_script(
            "a topic", candidate_facts=[{"text": "It happened in 1900."}])
        self.assertTrue(result["needs_research"])
        self.assertEqual(result["facts_used"], [])
        self.assertIn("Add verified facts", result["text"])

    def test_shock_candidate_is_used_only_when_it_matches_a_sourced_fact(self):
        result = script.build_narrative_script("the observatory", research_result={
            "facts": self.facts,
            "shock_candidate": {"text": self.facts[2]["text"]},
        })
        self.assertTrue(result["hook"].startswith("The original dome is still in use."))
        self.assertEqual(result["facts_used"][0]["fact"], self.facts[2]["text"])

    def test_narrative_accuracy_gate_blocks_missing_evidence(self):
        result = script.build_narrative_script("a topic")
        statuses = {c["check"]: c["status"] for c in qa.check_accuracy(result)}
        self.assertEqual(statuses["narrative_sources_filled"], "fail")
        self.assertEqual(statuses["narrative_facts_sourced"], "fail")

    def test_narrative_accuracy_gate_accepts_mapped_sources(self):
        result = script.build_narrative_script(
            "the observatory", candidate_facts=self.facts)
        statuses = {c["check"]: c["status"] for c in qa.check_accuracy(result)}
        self.assertEqual(statuses["narrative_sources_filled"], "pass")
        self.assertEqual(statuses["narrative_facts_sourced"], "pass")
        self.assertEqual(statuses["narrative_source_urls_valid"], "pass")


if __name__ == "__main__":
    unittest.main()
