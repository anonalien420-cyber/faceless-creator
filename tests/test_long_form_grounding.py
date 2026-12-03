"""Long-form scripts must be built from the researched facts, not template prose.

Daily run #33 shipped a 9-minute Great Pyramid video ("The Great Pyramid
Mystery: The Oldest Cover-Up In History", 548.2s) that passed QA 18/18
while its narration never once said "void", "muon", "Khufu", "Grand
Gallery", "chamber", or "2017". The research step fetched those facts for
the shock hook and the source list; the script body builders ignored them
and composed structural paragraphs with the topic name dropped in.

These tests pin the fix:
- the long-form builder writes each chapter around one verified, sourced
  fact (quoted verbatim, source named) when research supplies facts;
- it still degrades gracefully (structural body + placeholder sources,
  which the QA gate blocks) when research returns nothing;
- `qa.check_accuracy` gains an additive content check
  (`accuracy_topic_facts_covered`) that BLOCKS a long-form script which
  does not name its researched facts, and is not applicable when research
  supplied none (so a network failure cannot wedge the run);
- the real pipeline stage (`script.main --format long`) produces a
  grounded body end to end through the research step, and a real ffmpeg
  render of that script burns captions naming the facts (checked by
  reading the rendered .ass caption file back).

The Wikipedia extracts used below are test fixtures in the shape the
Wikipedia REST API returns; the historical claims they carry (2017
ScanPyramids muon radiography, Nature doi:10.1038/nature24647, a void of
at least 30 m above the Grand Gallery, three muon detector technologies,
contents and purpose unknown) are the real, published findings.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from collections import Counter
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import qa, research, script  # noqa: E402

TOPIC = "The Great Pyramid Mystery: The Oldest Cover-Up In History"

GREAT_PYRAMID_EXTRACT = (
    "The Great Pyramid of Giza is the largest Egyptian pyramid. "
    "It served as the tomb of pharaoh Khufu, who ruled during the Fourth "
    "Dynasty of the Old Kingdom. "
    "Built in the early 26th century BC over a period of about 27 years, "
    "the pyramid is the oldest of the Seven Wonders of the Ancient World, "
    "and the only one to remain largely intact."
)
GREAT_PYRAMID_SUMMARY = {
    "title": "Great Pyramid of Giza",
    "type": "standard",
    "extract": GREAT_PYRAMID_EXTRACT,
    "content_urls": {
        "desktop": {"page": "https://en.wikipedia.org/wiki/Great_Pyramid_of_Giza"}},
}

SCANPYRAMIDS_EXTRACT = (
    "The ScanPyramids project is a scientific mission launched in October 2015 "
    "to scan Egyptian pyramids using non-invasive techniques. "
    "In 2017 the collaboration reported in the journal Nature the discovery of "
    "a large void inside the Great Pyramid, at least 30 metres long and located "
    "above the Grand Gallery. "
    "The void was detected with cosmic-ray muon detectors that measured the "
    "density of the monument from three complementary technologies. "
    "No known chamber corresponds to the void, and its contents and purpose "
    "remain unknown."
)
SCANPYRAMIDS_SUMMARY = {
    "title": "ScanPyramids",
    "type": "standard",
    "extract": SCANPYRAMIDS_EXTRACT,
    "content_urls": {
        "desktop": {"page": "https://en.wikipedia.org/wiki/ScanPyramids"}},
}

NATURE_PAPER_SUMMARY = {
    "title": "Discovery of a big void in Khufu's Pyramid by observation of cosmic-ray muons",
    "type": "standard",
    "extract": (
        "Discovery of a big void in Khufu's Pyramid by observation of "
        "cosmic-ray muons is a 2017 paper published in Nature with the "
        "doi:10.1038/nature24647. "
        "It reported a void at least 30 metres long above the Grand Gallery, "
        "found by combining nuclear emulsion films, scintillator hodoscopes "
        "and gas detectors."
    ),
    "content_urls": {"desktop": {"page": "https://doi.org/10.1038/nature24647"}},
}

# The entities a long-form script about this topic has to name.
KEY_TERMS = ["void", "muon", "khufu", "grand gallery", "chamber", "2017",
             "scanpyramids", "nature"]


def _route(url):
    decoded = urllib.parse.unquote(url)
    if "list=search" in decoded:
        return "search", decoded.split("srsearch=", 1)[1].split("&", 1)[0]
    if "/page/related/" in decoded:
        return "related", decoded.rsplit("/", 1)[-1].replace("_", " ")
    if "/page/summary/" in decoded:
        return "summary", decoded.rsplit("/", 1)[-1].replace("_", " ")
    if "wbsearchentities" in decoded:
        return "wd_search", decoded.split("search=", 1)[1].split("&", 1)[0]
    if "Special:EntityData/" in decoded:
        return "wd_entity", decoded.rsplit("/", 1)[-1].split(".", 1)[0]
    raise AssertionError(f"unexpected research URL: {url}")


def pyramid_network(related=True):
    """Offline stand-in for research._get_json: the real pages, no network."""
    summaries = {
        "Great Pyramid of Giza": GREAT_PYRAMID_SUMMARY,
        "ScanPyramids": SCANPYRAMIDS_SUMMARY,
        "Discovery of a big void in Khufu's Pyramid by observation of cosmic-ray muons":
            NATURE_PAPER_SUMMARY,
    }

    def _get_json(url, headers=None, timeout=20):
        kind, key = _route(url)
        if kind == "search":
            # Any query that names the monument finds its article, exactly
            # like the real search API; a nonsense query finds nothing.
            if "great pyramid" in key.lower():
                return {"query": {"search": [{"title": "Great Pyramid of Giza"}]}}
            return {"query": {"search": []}}
        if kind == "related":
            pages = ([SCANPYRAMIDS_SUMMARY, NATURE_PAPER_SUMMARY] if related else [])
            return {"pages": [{"title": p["title"], "extract": p["extract"],
                               "type": "standard",
                               "content_urls": p["content_urls"]} for p in pages]}
        if kind == "summary":
            return summaries.get(key, {})
        if kind == "wd_search":
            return {"search": []}
        return {"entities": {key: {}}}

    return _get_json


EMPTY_NETWORK = pyramid_network(related=False)


def empty_network():
    def _get_json(url, headers=None, timeout=20):
        kind, key = _route(url)
        if kind == "search":
            return {"query": {"search": []}}
        if kind == "summary":
            return {}
        if kind == "related":
            return {"pages": []}
        if kind == "wd_search":
            return {"search": []}
        return {"entities": {key: {}}}

    return _get_json


def pyramid_facts():
    """The verified facts the research step returns for this topic."""
    out = []
    for summary in (GREAT_PYRAMID_SUMMARY, SCANPYRAMIDS_SUMMARY, NATURE_PAPER_SUMMARY):
        parsed = research.parse_summary(summary)
        out.extend(parsed["facts"])
    return out


def _build_long(network, workdir, topic=TOPIC):
    """Run the real long-form script stage on one candidate."""
    top5 = os.path.join(workdir, "top5.json")
    out = os.path.join(workdir, "scripts_long.json")
    cfg = os.path.join(workdir, "config.yaml")
    with open(top5, "w", encoding="utf-8") as fh:
        json.dump([{"title": topic, "topic": topic, "source": "youtube",
                    "url": "https://youtu.be/EXAMPLE", "channel": "Example",
                    "published": "2026-11-30"}], fh)
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write("niche: history mysteries investigated with modern tech\n"
                 "research_enabled: true\n"
                 "research_language: en\n"
                 "topic_memory: false\n")
    with mock.patch.object(research, "_get_json", network):
        rc = script.main(["--input", top5, "--output", out, "--format", "long",
                          "--style", "history_mystery", "--count", "1",
                          "--config", cfg])
    assert rc == 0, f"script stage exited {rc}"
    with open(out, encoding="utf-8") as fh:
        return json.load(fh)[0]


def _status(report, name):
    for entry in report:
        if entry["check"] == name:
            return entry["status"]
    raise AssertionError(f"check {name!r} missing from report: {report}")


HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True)


# ------------------------------------------------- grounded long-form scripts
class GroundedLongScriptTests(unittest.TestCase):
    def test_body_is_built_from_the_researched_facts(self):
        s = script.build_history_long_script(TOPIC, facts=pyramid_facts())
        text = s["text"].lower()
        self.assertTrue(s["grounded"])
        for term in KEY_TERMS:
            self.assertIn(term, text, f"narration never mentions {term!r}")
        # The story's actual claims, verbatim from the record.
        for claim in ("doi:10.1038/nature24647", "30 metres", "grand gallery",
                      "cosmic-ray muon", "no known chamber"):
            self.assertIn(claim, text, f"missing researched claim {claim!r}")
        self.assertIn("still unknown", " ".join(s["chapters"]).lower())

    def test_every_chapter_quotes_one_sourced_fact(self):
        facts = pyramid_facts()
        s = script.build_history_long_script(TOPIC, facts=facts)
        known = [sec for sec in s["sections"] if sec["tier"] == "KNOWN"]
        self.assertGreaterEqual(len(known), 5)
        for section in known:
            self.assertTrue(section.get("fact"), "KNOWN chapter has no fact")
            self.assertIn(section["fact"].rstrip(".")[:60].lower(),
                          section["text"].lower(),
                          "chapter does not quote its researched fact")
            self.assertTrue(section.get("fact_source", {}).get("url"),
                            "chapter fact has no source URL")
            # The narration names where the sentence came from.
            self.assertIn(script.fact_source_label(section["fact_source"]).lower(),
                          section["text"].lower())

    def test_tiers_and_length_and_ending_still_hold(self):
        s = script.build_history_long_script(TOPIC, facts=pyramid_facts())
        tiers = {sec["tier"] for sec in s["sections"]}
        self.assertEqual(tiers, {"KNOWN", "DEBATED", "UNKNOWN"})
        self.assertGreaterEqual(s["word_count"], 1200)
        self.assertLessEqual(s["word_count"], 1800)
        sentences = [x.strip() for x in s["text"].split(".") if len(x.split()) > 8]
        self.assertLessEqual(Counter(sentences).most_common(1)[0][1], 2)
        self.assertTrue(s["text"].rstrip().endswith(s["cta"].rstrip()))
        self.assertIn("what do you think happened", s["text"].lower())

    def test_chapter_titles_are_unique_and_name_the_subject(self):
        s = script.build_history_long_script(TOPIC, facts=pyramid_facts())
        titles = [c for c in s["chapters"]]
        self.assertEqual(len(titles), len(set(titles)), "duplicate YouTube chapters")
        joined = " ".join(titles).lower()
        self.assertIn("pyramid", joined)
        self.assertIn("scanpyramids", joined)

    def test_closing_sections_survive_every_target_length(self):
        facts = pyramid_facts()
        for target in (1200, 1500, 1800):
            s = script.build_history_long_script(TOPIC, facts=facts,
                                                 target_words=target)
            self.assertGreaterEqual(s["word_count"], 1200)
            self.assertLessEqual(s["word_count"], 1800)
            debate, unknown = s["sections"][-2], s["sections"][-1]
            self.assertEqual(debate["tier"], "DEBATED")
            self.assertEqual(unknown["tier"], "UNKNOWN")
            for section in (debate, unknown):
                self.assertIn(section["text"].lower()[:40], s["text"].lower(),
                              "trimming dropped a closing section")

    def test_no_research_keeps_the_structural_body_and_placeholder(self):
        s = script.build_history_long_script(TOPIC)
        self.assertFalse(s["grounded"])
        self.assertGreaterEqual(s["word_count"], 1200)
        self.assertLessEqual(s["word_count"], 1800)
        self.assertEqual(s["sources"], script.HISTORY_SOURCES_PLACEHOLDER)
        self.assertEqual(len(s["sections"]), len(script.HISTORY_LONG_SECTIONS))

    def test_thin_research_does_not_fake_grounding(self):
        # One filler sentence carries no nameable entity: not a documentary.
        facts = [{"text": "What is still unexplained is the part that keeps "
                           "researchers coming back.",
                  "tier": "KNOWN",
                  "source": {"title": "Wikipedia: X", "url": "http://x"}}]
        s = script.build_history_long_script(TOPIC, facts=facts)
        self.assertFalse(s["grounded"])


# ------------------------------------------------------- QA content gate
class TopicCoverageGateTests(unittest.TestCase):
    def test_grounded_script_passes_and_reports_coverage(self):
        facts = pyramid_facts()
        s = script.build_history_long_script(TOPIC, facts=facts)
        # Check against the FULL researched record, not just the facts the
        # builder chose to quote.
        s["research_facts"] = [f["text"] for f in facts]
        s["sources"] = [f["source"] for f in facts]
        s["shock_hook"] = {"text": pyramid_facts()[0]["text"], "tier": "KNOWN",
                           "source": pyramid_facts()[0]["source"]}
        coverage = qa.fact_coverage(s)
        self.assertTrue(coverage["applicable"])
        self.assertGreaterEqual(coverage["ratio"], 0.6,
                                f"uncovered researched facts: {coverage['missing']}")
        self.assertEqual(_status(qa.check_accuracy(s),
                                 "accuracy_topic_facts_covered"), "pass")

    def test_template_body_that_never_names_its_facts_is_blocked(self):
        # Exactly run #33: structural prose, real sources, real researched
        # facts recorded on the script — but the body says nothing about them.
        s = script.build_history_long_script(TOPIC)
        facts = pyramid_facts()
        s["sources"] = [f["source"] for f in facts]
        s["research_facts"] = [f["text"] for f in facts]
        s["shock_hook"] = {"text": facts[0]["text"], "tier": "KNOWN",
                           "source": facts[0]["source"]}
        report = qa.check_accuracy(s)
        self.assertEqual(_status(report, "accuracy_topic_facts_covered"), "fail")
        # The rest of the gate still passes: this is an ADDITIVE check, and
        # it is the only thing standing between run #33 and an upload.
        failing = [c["check"] for c in report if c["status"] == "fail"]
        self.assertEqual(failing, ["accuracy_topic_facts_covered"])

    def test_check_is_not_applicable_without_researched_facts(self):
        s = script.build_history_long_script(TOPIC)
        self.assertFalse(qa.fact_coverage(s)["applicable"])
        self.assertEqual(_status(qa.check_accuracy(s),
                                 "accuracy_topic_facts_covered"), "pass")

    def test_short_scripts_are_out_of_scope(self):
        s = script.build_history_short_script(TOPIC)
        s["research_facts"] = [f["text"] for f in pyramid_facts()]
        self.assertEqual(_status(qa.check_accuracy(s),
                                 "accuracy_topic_facts_covered"), "pass")

    def test_key_fact_terms_ignore_the_topic_name_and_sentence_openers(self):
        entries = research.key_fact_terms(
            research.key_facts(pyramid_facts(), topic=TOPIC), topic=TOPIC)
        terms = {t for e in entries for t in e["terms"]}
        for weak in ("the", "great", "pyramid", "mystery", "built", "one"):
            self.assertNotIn(weak, terms)
        self.assertTrue({"2017", "scanpyramids", "khufu"} & terms)


# --------------------------------------------------- research + pipeline flow
class ResearchPipelineTests(unittest.TestCase):
    def test_research_collects_related_pages_into_its_facts(self):
        with mock.patch.object(research, "_get_json", pyramid_network()):
            result = research.collect_research_facts(TOPIC, {})
        self.assertIn("Great Pyramid of Giza", result["page_titles"])
        self.assertIn("ScanPyramids", result["page_titles"])
        texts = " ".join(f["text"] for f in result["facts"])
        self.assertIn("muon", texts)
        self.assertIn("2017", texts)
        self.assertTrue(result["key_facts"])
        urls = {s["url"] for s in result["sources"]}
        self.assertIn("https://en.wikipedia.org/wiki/ScanPyramids", urls)

    def test_pipeline_builds_a_grounded_long_form_body(self):
        with tempfile.TemporaryDirectory() as d:
            s = _build_long(pyramid_network(), d)
        self.assertTrue(s["grounded"])
        text = s["text"].lower()
        for term in KEY_TERMS:
            self.assertIn(term, text, f"pipeline narration never says {term!r}")
        self.assertTrue(s["sources"] and s["sources"] != script.HISTORY_SOURCES_PLACEHOLDER)
        self.assertGreaterEqual(s["word_count"], 1200)
        self.assertLessEqual(s["word_count"], 1800)
        self.assertEqual(_status(qa.check_accuracy(s),
                                 "accuracy_topic_facts_covered"), "pass")

    def test_pipeline_without_research_still_degrades_and_is_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            s = _build_long(empty_network(), d)
        self.assertFalse(s["grounded"])
        self.assertEqual(s["sources"], script.HISTORY_SOURCES_PLACEHOLDER)
        self.assertEqual(_status(qa.check_accuracy(s), "accuracy_sources_filled"), "fail")

    def test_apply_research_regrounds_an_unresearched_long_script(self):
        s = script.build_history_long_script(TOPIC)
        self.assertFalse(s["grounded"])
        with mock.patch.object(research, "_get_json", pyramid_network()):
            result = research.collect_research_facts(TOPIC, {})
        self.assertTrue(result["facts"])
        script.apply_research(s, result)
        self.assertTrue(s["grounded"], "apply_research left the body ungrounded")
        self.assertIn("muon", s["text"].lower())
        self.assertTrue(s["shock_hook"]["source"]["url"])
        self.assertGreaterEqual(s["word_count"], 1200)
        self.assertEqual(_status(qa.check_accuracy(s),
                                 "accuracy_topic_facts_covered"), "pass")


# ------------------------------------------------------------- render proof
def _captions_text(ass_path):
    """The narration as it was burned on screen (ASS Dialogue text)."""
    lines = []
    with open(ass_path, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("Dialogue:"):
                text = line.split(",", 9)[-1].strip()
                text = re.sub(r"\{[^}]*\}", "", text)  # strip override tags
                lines.append(text)
    return " ".join(lines)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe not available")
class GroundedRenderTests(unittest.TestCase):
    """A real render of the grounded script, with its captions read back."""

    def test_rendered_long_form_captions_name_the_researched_facts(self):
        from src import video

        facts = pyramid_facts()
        s = script.build_history_long_script(TOPIC, facts=facts, target_words=1200)
        s["topic"] = TOPIC
        s["sources"] = [f["source"] for f in facts]
        s["shock_hook"] = {"text": facts[0]["text"], "tier": "KNOWN",
                           "source": facts[0]["source"]}
        with tempfile.TemporaryDirectory() as d:
            audio = os.path.join(d, "narration.m4a")
            duration = 24
            _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                  "-i", f"sine=frequency=220:duration={duration}",
                  "-c:a", "aac", audio])
            out = os.path.join(d, "long.mp4")
            video.build_video(s, audio, out, visuals=[], duration=duration,
                              bitrate="300k", width=320, height=180,
                              min_resolution=1, show_citations=True)
            self.assertTrue(os.path.exists(out + ".ass"))
            captions = _captions_text(out + ".ass").lower()
            for term in ("void", "muon", "khufu", "grand gallery", "chamber",
                         "2017"):
                self.assertIn(term, captions,
                              f"rendered captions never show {term!r}")
            # The burned-on narration also satisfies the content gate.
            as_script = dict(s)
            as_script["text"] = captions
            as_script.pop("sections", None)
            self.assertEqual(_status(qa.check_accuracy(as_script),
                                     "accuracy_topic_facts_covered"), "pass")
            ok = qa.run_qa(out, narration=audio, script_text=s["text"],
                           title=s["topic"], fmt="long",
                           report_path=os.path.join(d, "qa.json"), script=s)
            self.assertTrue(ok, "QA failed on the rendered grounded video")


if __name__ == "__main__":
    unittest.main()
