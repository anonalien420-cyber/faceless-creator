"""Shorts accuracy: a sourceless trends candidate must still ship a
verified, sourced shock hook — or be blocked by the QA gate.

Why this file exists (daily runs #33 and #34): the live trends
collectors (Google Trends via pytrends/RSS, Reddit's public JSON) call
`trends.base_entry` with NO sources, NO shock_fact and NO shock_source,
so a Shorts candidate arrives sourceless. `script.py` then tries to fill
the gap with key-less Wikipedia/Wikidata research, but a live candidate's
topic is a whole post title ("AI tech mystery when cuneiform met modern
slang"): no article matches that word-for-word, research returned
nothing, the placeholder sources stayed, and QA blocked the Short on
`accuracy_shock_hook_sourced` (run #34: 17/18, the only failure).

The fix is upstream of the script builders, in `research.py`: resolve a
composite topic to the page it is actually about (core entity), reject a
hit from a derived query that shares nothing with it, and fall back to a
sourced Wikidata fact when the page extract carries no shock sentence.
Whole-topic hits must pass the same relevance guard as derived hits. The
placeholder + QA block stay as the fail-safe when nothing verifiable
exists.

Network is patched at `research._get_json` (no live calls in tests).
Render tests need ffmpeg + ffprobe and are skipped otherwise.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import qa, research, script, trends, video

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
requires_ffmpeg = unittest.skipUnless(
    HAS_FFMPEG, "ffmpeg and ffprobe are required for this regression")

# The exact composite Shorts topic from daily run #33.
COMPOSITE_TOPIC = "AI tech mystery when cuneiform met modern slang"

CUNEIFORM_SUMMARY = {
    "title": "Cuneiform",
    "extract": (
        "Cuneiform is a logo-syllabic writing system used to write several "
        "languages of the Near East. It was in use from about 3400 BC until "
        "the first century AD. The script was adapted to write other languages "
        "as well."
    ),
    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Cuneiform"}},
}
CUNEIFORM_SHOCK = "It was in use from about 3400 BC until the first century AD."

CUNEIFORM_ENTITY = {
    "entities": {"Q282930": {
        "labels": {"en": {"value": "Cuneiform"}},
        "claims": {"P571": [{"mainsnak": {"datavalue": {
            "type": "time", "value": {"time": "-3400-00-00T00:00:00Z"}}}}]},
    }},
}

# A page whose extract has no number, scale word or superlative: the
# "sources filled, shock hook empty" shape of daily run #34.
SLANG_SUMMARY = {
    "title": "Slang",
    "extract": "Slang is the informal use of words and phrases in a language.",
    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Slang"}},
}
SLANG_ENTITY = {
    "entities": {"Q3962": {
        "labels": {"en": {"value": "Slang"}},
        "claims": {"P571": [{"mainsnak": {"datavalue": {
            "type": "time", "value": {"time": "+1750-00-00T00:00:00Z"}}}}]},
    }},
}


def _route(url):
    decoded = urllib.parse.unquote(url)
    if "list=search" in decoded:
        return "search", decoded.split("srsearch=", 1)[1].split("&", 1)[0]
    if "/page/summary/" in decoded:
        return "summary", decoded.rsplit("/", 1)[-1].replace("_", " ")
    if "prop=extracts" in decoded:
        return "article", decoded.split("titles=", 1)[1].split("&", 1)[0].replace("_", " ")
    if "wbsearchentities" in decoded:
        return "wd_search", decoded.split("search=", 1)[1].split("&", 1)[0]
    if "Special:EntityData/" in decoded:
        return "wd_entity", decoded.rsplit("/", 1)[-1].split(".", 1)[0]
    raise AssertionError(f"unexpected research URL: {url}")


def fake_network(search_hits=None, summaries=None, wd_search=None, wd_entities=None,
                 article_extracts=None):
    """A stand-in for research._get_json (Wikipedia + Wikidata, no live calls).

    search_hits: {query (lowercase): [page titles]} — a query that is not
    listed returns NO hits, exactly like a real full-topic search for a
    composite topic. summaries: {page title: REST summary JSON}.
    wd_search: {query (lowercase): QID}; wd_entities: {QID: EntityData};
    article_extracts: {page title: plaintext article extract}.
    """
    search_hits = search_hits or {}
    summaries = summaries or {}
    wd_search = wd_search or {}
    wd_entities = wd_entities or {}
    article_extracts = article_extracts or {}

    def _get_json(url, headers=None, timeout=20):
        kind, key = _route(url)
        if kind == "search":
            titles = search_hits.get(key.lower(), [])
            return {"query": {"search": [{"title": t} for t in titles]}}
        if kind == "summary":
            return summaries.get(key, {})
        if kind == "article":
            return {"query": {"pages": {"1": {
                "title": key, "extract": article_extracts.get(key, "")}}}}
        if kind == "wd_search":
            qid = wd_search.get(key.lower(), "")
            return {"search": [{"id": qid}] if qid else []}
        return {"entities": {key: wd_entities.get(key, {})}}

    return _get_json


def cuneiform_network():
    """Only the core entity resolves — the composite topic itself does not."""
    return fake_network(
        search_hits={"cuneiform": ["Cuneiform"]},
        summaries={"Cuneiform": CUNEIFORM_SUMMARY},
        wd_search={"cuneiform": "Q282930"},
        wd_entities={"Q282930": CUNEIFORM_ENTITY["entities"]["Q282930"]},
    )


def _reddit_candidate(title=COMPOSITE_TOPIC):
    """A sourceless candidate straight out of the live Reddit collector."""
    listing = {"data": {"children": [{"data": {
        "title": title, "author": "u/example",
        "permalink": "/r/history/comments/abc/example/",
        "created_utc": 1793000000, "ups": 4200, "num_comments": 310,
    }}]}}
    with mock.patch.object(trends, "_fetch_json", return_value=listing), \
            mock.patch.object(trends.time, "sleep", lambda _s: None):
        entries, _status = trends.reddit_collector(
            {"reddit_subreddits": ["history"], "niche_keywords": ["cuneiform"]},
            [], manual_only=False)
    return trends.dedupe(entries)[0]


def _build_shorts(candidate, network, workdir, count=1):
    """Run the real Shorts script stage on one trends candidate."""
    top5 = os.path.join(workdir, "top5_shorts.json")
    out = os.path.join(workdir, "scripts_shorts.json")
    cfg = os.path.join(workdir, "config.yaml")
    with open(top5, "w", encoding="utf-8") as fh:
        json.dump(candidate if isinstance(candidate, list) else [candidate], fh)
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write("niche: history mysteries investigated with modern tech\n"
                 "research_enabled: true\n"
                 "research_language: en\n"
                 "topic_memory: false\n")
    with mock.patch.object(research, "_get_json", network):
        rc = script.main(["--input", top5, "--output", out, "--format", "short",
                          "--style", "history_mystery", "--count", str(count),
                          "--config", cfg])
    assert rc == 0, f"script stage exited {rc}"
    with open(out, encoding="utf-8") as fh:
        return json.load(fh)


def _status(report, name):
    for entry in report:
        if entry["check"] == name:
            return entry["status"]
    raise AssertionError(f"check {name!r} missing from {report}")


# ------------------------------------------------------- core-entity queries
class CoreEntityQueryTests(unittest.TestCase):
    def test_composite_topic_resolves_to_its_core_entity(self):
        queries = research.core_entity_queries(COMPOSITE_TOPIC)
        self.assertEqual(queries[0], COMPOSITE_TOPIC,
                         "the plain topic must still be tried first")
        self.assertIn("cuneiform", queries)
        # The channel's own format words are never looked up on their own:
        # "mystery" would resolve to an article about mysteries, not this topic.
        for word in ("ai", "tech", "mystery", "modern", "history", "slang"):
            self.assertNotIn(word, [q.lower() for q in queries])

    def test_plain_topic_keeps_its_exact_lookup_first(self):
        queries = research.core_entity_queries("The Antikythera mechanism")
        self.assertEqual(queries[0], "The Antikythera mechanism")
        self.assertIn("Antikythera", queries)

    def test_generic_topic_yields_no_junk_single_word_lookup(self):
        self.assertEqual(research.core_entity_queries("lost cities"), ["lost cities"])
        self.assertEqual(research.core_entity_queries("unsolved history"),
                         ["unsolved history"])

    def test_proper_noun_phrase_is_extracted(self):
        queries = research.core_entity_queries(
            "What really happened to the Indus Valley civilization?")
        self.assertIn("Indus Valley", queries)

    def test_unrelated_page_is_rejected(self):
        self.assertTrue(research.page_matches_query("Cuneiform", "cuneiform"))
        self.assertTrue(research.page_matches_query("Lost city", "lost cities"))
        # A search engine's best guess for a nonsense phrase is not a source.
        self.assertFalse(research.page_matches_query(
            "Artificial intelligence", "AI tech mystery when cuneiform met modern slang"))
        self.assertFalse(research.page_matches_query("The Simpsons", "cuneiform slang"))
        # Generic channel words alone must not make a page look relevant.
        self.assertFalse(research.page_matches_query("Mystery", "AI tech mystery"))


# ------------------------------------------------ research on composite topics
class CompositeTopicResearchTests(unittest.TestCase):
    def test_composite_topic_gets_sourced_facts_and_shock(self):
        with mock.patch.object(research, "_get_json", cuneiform_network()):
            result = research.research_topic(COMPOSITE_TOPIC)
        self.assertEqual(result["provider"], "wikipedia+wikidata")
        self.assertEqual(result["query"], "cuneiform")
        self.assertEqual(result["page_title"], "Cuneiform")
        self.assertTrue(result["facts"])
        self.assertTrue(all(f["source"]["url"] for f in result["facts"]))
        self.assertTrue(result["sources"])
        self.assertEqual(result["sources"][0]["url"],
                         "https://en.wikipedia.org/wiki/Cuneiform")
        shock = result["shock_candidate"]
        self.assertEqual(shock["text"], CUNEIFORM_SHOCK)  # verbatim, not paraphrased
        self.assertEqual(shock["tier"], "KNOWN")
        self.assertEqual(shock["source"]["url"], "https://en.wikipedia.org/wiki/Cuneiform")

    def test_unrelated_hit_for_a_derived_query_is_never_used_as_a_source(self):
        # The search engine's best guess for the loose phrase "cuneiform
        # slang" is a page about a TV show: it shares nothing with the
        # query, so it must not become this Short's source or shock hook.
        network = fake_network(
            search_hits={"cuneiform slang": ["The Simpsons"], "cuneiform": ["Cuneiform"]},
            summaries={
                "The Simpsons": {
                    "title": "The Simpsons",
                    "extract": "The Simpsons is an American animated sitcom that began in 1989.",
                    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/The_Simpsons"}},
                },
                "Cuneiform": CUNEIFORM_SUMMARY,
            },
            wd_search={"cuneiform": "Q282930"},
            wd_entities={"Q282930": CUNEIFORM_ENTITY["entities"]["Q282930"]},
        )
        with mock.patch.object(research, "_get_json", network):
            result = research.research_topic(COMPOSITE_TOPIC)
        self.assertEqual(result["query"], "cuneiform")
        self.assertEqual(result["page_title"], "Cuneiform")
        self.assertEqual(result["shock_candidate"]["text"], CUNEIFORM_SHOCK)
        self.assertTrue(all("Simpsons" not in src["title"] for src in result["sources"]))

    def test_relevant_plain_topic_is_preserved(self):
        with mock.patch.object(research, "_get_json", fake_network(
                search_hits={"cuneiform": ["Cuneiform"]},
                summaries={"Cuneiform": CUNEIFORM_SUMMARY})):
            result = research.research_topic("Cuneiform")
        self.assertEqual(result["page_title"], "Cuneiform")
        self.assertEqual(result["query"], "Cuneiform")

    def test_entityless_topic_rejects_whole_topic_best_match(self):
        with mock.patch.object(research, "_get_json", fake_network(
                search_hits={"ai reconstruction": ["Artificial intelligence"]})):
            result = research.research_topic("AI reconstruction")
        self.assertEqual(result["provider"], "none")
        self.assertEqual(result["sources"], [])

    def test_sourced_wikidata_fact_fills_shock_when_extract_has_none(self):
        network = fake_network(
            search_hits={"modern slang": ["Slang"], "slang": ["Slang"]},
            summaries={"Slang": SLANG_SUMMARY},
            wd_search={"slang": "Q3962"},
            wd_entities={"Q3962": SLANG_ENTITY["entities"]["Q3962"]},
        )
        with mock.patch.object(research, "_get_json", network):
            result = research.research_topic("modern slang")
        self.assertTrue(result["sources"], "sources must be filled")
        shock = result["shock_candidate"]
        self.assertIsNotNone(shock, "sources filled + shock empty must not happen")
        self.assertEqual(shock["tier"], "KNOWN")
        self.assertIn("Wikidata", shock["source"]["title"])
        self.assertTrue(shock["source"]["url"].startswith("https://www.wikidata.org/wiki/"))

    def test_bce_year_is_never_rendered_as_a_ce_year(self):
        facts = research.parse_wikidata(CUNEIFORM_ENTITY, "Q282930")
        self.assertIn("3400 BCE", facts[0]["text"])

    def test_nothing_verifiable_stays_empty(self):
        with mock.patch.object(research, "_get_json", fake_network()):
            result = research.research_topic(COMPOSITE_TOPIC)
        self.assertEqual(result["provider"], "none")
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["sources"], [])
        self.assertIsNone(result["shock_candidate"])

    def test_network_failure_is_non_fatal(self):
        def _offline(*_a, **_k):
            raise OSError("offline")
        with mock.patch.object(research, "_get_json", _offline):
            result = research.research_topic(COMPOSITE_TOPIC)
        self.assertEqual(result["provider"], "none")
        self.assertEqual(result["facts"], [])


SWORD_TOPIC = "They Scanned an Ancient Sword and Found Modern Tech"
SWORD_SHOCK = "The earliest bronze swords date to c. 1600 BC."
SWORD_SUMMARY = {
    "title": "Sword",
    "extract": "A sword is an edged bladed weapon intended for manual cutting or thrusting.",
    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Sword"}},
}


def sword_network(shock=True):
    return fake_network(
        search_hits={SWORD_TOPIC.lower(): ["Technology"], "ancient sword": ["Sword"],
                     "sword": ["Sword"]},
        summaries={"Sword": SWORD_SUMMARY, "Technology": {
            "title": "Technology", "extract": "Technology has existed for thousands of years."}},
        article_extracts={"Sword": (SWORD_SUMMARY["extract"] + "\n== History ==\n" +
                                    SWORD_SHOCK) if shock else ""})


class Run35ResearchTests(unittest.TestCase):
    def test_sword_not_technology_and_full_article_hook(self):
        for topic in (SWORD_TOPIC, SWORD_TOPIC.lower()):
            with self.subTest(topic=topic), mock.patch.object(
                    research, "_get_json", sword_network()):
                result = research.research_topic(topic)
            self.assertEqual(result["page_title"], "Sword")
            self.assertEqual(result["shock_candidate"]["text"], SWORD_SHOCK)
            self.assertTrue(all("Technology" not in src["title"] for src in result["sources"]))

    def test_sword_without_shock_is_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            built = _build_shorts({**_reddit_candidate(), "topic": SWORD_TOPIC}, sword_network(False), d)[0]
        self.assertEqual(built["research_page_title"], "Sword")
        self.assertEqual(_status(qa.check_accuracy(built), "accuracy_shock_hook_sourced"), "fail")

    def test_rank_candidates_not_first_facts_page(self):
        topic = "Sword and Cuneiform"
        network = fake_network(search_hits={topic.lower(): ["Sword", "Cuneiform"]},
                               summaries={"Sword": SWORD_SUMMARY,
                                          "Cuneiform": CUNEIFORM_SUMMARY})
        with mock.patch.object(research, "_get_json", network):
            result = research.research_topic(topic)
        self.assertEqual(result["page_title"], "Cuneiform")
        self.assertIsNotNone(result["shock_candidate"])

    def test_article_scans_past_fact_budget_and_ignores_references(self):
        article = ("A sword is a weapon for cutting. "
                   "The blade is held using a handle. " + SWORD_SHOCK +
                   "\n== References ==\nThere were 999 invented references here.")
        facts = research.parse_article_extract(article, "Sword", max_facts=1)
        self.assertIn(SWORD_SHOCK, [f["text"] for f in facts])
        self.assertFalse(any("999" in f["text"] for f in facts))

    def test_generic_single_word_hit_is_not_a_resolved_entity(self):
        for topic, title in (("They found a mysterious lost city", "City"),
                             ("Experts scanned an ancient tomb", "Tomb")):
            with self.subTest(topic=topic), mock.patch.object(research, "_get_json", fake_network(
                    search_hits={topic.lower(): [title]},
                    summaries={title: {"title": title,
                                       "extract": "There are 500 examples of this subject."}})):
                result = research.research_topic(topic)
            self.assertEqual(result["provider"], "none")

    def test_relevance_breaks_tie_between_sourced_candidates(self):
        network = fake_network(search_hits={"sword": ["Japanese sword", "Sword"]},
                               summaries={"Japanese sword": {
                                   "title": "Japanese sword",
                                   "extract": "Japanese swords have existed for over 1000 years."},
                                   "Sword": {**SWORD_SUMMARY,
                                             "extract": SWORD_SHOCK}})
        with mock.patch.object(research, "_get_json", network):
            result = research.research_topic("Sword")
        self.assertEqual(result["page_title"], "Sword")

    def test_wikidata_numeric_date_from_linked_entity(self):
        summary = {**SWORD_SUMMARY, "wikibase_item": "Q12791"}
        entity = {"labels": {"en": {"value": "Sword"}}, "claims": {
            "P580": [{"mainsnak": {"datavalue": {"type": "time", "value": {
                "time": "-1600-00-00T00:00:00Z"}}}}]}}
        network = fake_network(search_hits={"sword": ["Sword"]},
                               summaries={"Sword": summary}, wd_entities={"Q12791": entity})
        with mock.patch.object(research, "_get_json", network):
            result = research.research_topic("Sword")
        self.assertIn("1600 BCE", result["shock_candidate"]["text"])
        self.assertIn("Q12791", result["shock_candidate"]["source"]["url"])

    def test_pipeline_skips_failed_candidate_for_verified_one(self):
        with tempfile.TemporaryDirectory() as d:
            built = _build_shorts([{**_reddit_candidate(), "topic": "They found something mysterious"},
                                   {**_reddit_candidate(), "topic": SWORD_TOPIC}], sword_network(), d)
        self.assertEqual(len(built), 1)
        self.assertEqual(built[0]["topic"], SWORD_TOPIC)
        self.assertEqual(built[0]["rank"], 1)
        self.assertEqual(_status(qa.check_accuracy(built[0]), "accuracy_shock_hook_sourced"), "pass")


# ----------------------------------------- Shorts built from trends candidates
class ShortsSourcedShockTests(unittest.TestCase):
    def test_live_collector_candidate_is_sourceless(self):
        candidate = _reddit_candidate()
        self.assertEqual(candidate["topic"], COMPOSITE_TOPIC)
        self.assertEqual(candidate["sources"], [])
        self.assertEqual(candidate["shock_fact"], "")
        self.assertIsNone(candidate["shock_source"])

    def test_sourceless_trends_candidate_short_gets_sourced_shock_hook(self):
        with tempfile.TemporaryDirectory() as d:
            scripts = _build_shorts(_reddit_candidate(), cuneiform_network(), d)
        self.assertEqual(len(scripts), 1)
        s = scripts[0]
        self.assertEqual(s["format"], "short")
        self.assertEqual(s["style"], "history_mystery")
        hook = s["shock_hook"]
        self.assertIsNotNone(hook, "the Short still has no shock hook")
        self.assertEqual(hook["text"], CUNEIFORM_SHOCK)
        self.assertEqual(hook["tier"], "KNOWN")
        self.assertEqual(hook["source"]["url"], "https://en.wikipedia.org/wiki/Cuneiform")
        self.assertEqual(s["hook"], CUNEIFORM_SHOCK)
        self.assertTrue(s["text"].startswith(CUNEIFORM_SHOCK))
        self.assertNotEqual(s["sources"], script.HISTORY_SOURCES_PLACEHOLDER)
        self.assertTrue(all(src.get("url") for src in s["sources"]))
        self.assertEqual(s["research_query"], "cuneiform")
        report = qa.check_accuracy(s)
        failed = [c["check"] for c in report if c["status"] == "fail"]
        self.assertEqual(failed, [], f"QA accuracy gate still fails: {report}")

    def test_short_stays_a_short_after_research(self):
        with tempfile.TemporaryDirectory() as d:
            scripts = _build_shorts(_reddit_candidate(), cuneiform_network(), d)
        s = scripts[0]
        # 120-180 words (~30-60s spoken); the existing Shorts ceiling is 165.
        self.assertLessEqual(s["word_count"], 165)
        self.assertTrue(s["text"].rstrip().endswith(s["cta"].rstrip()),
                        "the ending (open question + tease) must survive the re-fit")
        self.assertEqual(len(s["sections"]), 3)
        self.assertEqual([sec["tier"] for sec in s["sections"]],
                         ["KNOWN", "DEBATED", "UNKNOWN"])

    def test_short_is_blocked_by_qa_when_nothing_verifiable_exists(self):
        with tempfile.TemporaryDirectory() as d:
            scripts = _build_shorts(_reddit_candidate(), fake_network(), d)
        s = scripts[0]
        # Fail-safe: the placeholder stays and no shock hook is invented.
        self.assertEqual(s["sources"], script.HISTORY_SOURCES_PLACEHOLDER)
        self.assertIsNone(s["shock_hook"])
        report = qa.check_accuracy(s)
        self.assertEqual(_status(report, "accuracy_sources_filled"), "fail")
        self.assertEqual(_status(report, "accuracy_known_has_source"), "fail")
        self.assertEqual(_status(report, "accuracy_shock_hook_sourced"), "fail")

    def test_sourced_shock_hook_is_never_overwritten_by_research(self):
        s = script.build_history_short_script(
            topic="The Antikythera mechanism",
            shock_fact="It predicted eclipses with bronze gears.",
            shock_source={"title": "Wikipedia: Antikythera",
                          "url": "https://en.wikipedia.org/wiki/Antikythera_mechanism"})
        research_result = {
            "provider": "wikipedia+wikidata", "facts": [{"text": "A fact."}],
            "sources": [{"title": "Wikipedia: Cuneiform",
                         "url": "https://en.wikipedia.org/wiki/Cuneiform"}],
            "shock_candidate": {"text": "Another fact.", "tier": "KNOWN",
                                "source": {"title": "Wikipedia: Cuneiform",
                                           "url": "https://en.wikipedia.org/wiki/Cuneiform"}},
        }
        out = script.apply_research(s, research_result)
        self.assertEqual(out["shock_hook"]["text"],
                         "It predicted eclipses with bronze gears.")

    def test_review_queue_shows_the_shock_hook_and_research_entity(self):
        from src import config, run
        with tempfile.TemporaryDirectory() as d:
            sourced = _build_shorts(_reddit_candidate(), cuneiform_network(), d)[0]
            outputs = [{"script": sourced, "video": "v.mp4", "format": "short",
                        "narration": "n.mp3", "qa_report": "r.json"}]
            cwd = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs("data", exist_ok=True)  # run.py main() does this
                run.write_review_queue(
                    outputs, "history mysteries investigated with modern tech",
                    config.load_config(), types.SimpleNamespace(upload=False), [], {})
                queue = Path("data/review_queue.md").read_text(encoding="utf-8")
            finally:
                os.chdir(cwd)
        self.assertIn(CUNEIFORM_SHOCK, queue)
        self.assertIn("Wikipedia: Cuneiform", queue)
        self.assertIn("research entity: Cuneiform", queue)


# ------------------------------------------------ real ffmpeg render + QA gate
def _narration(path, seconds):
    """Synthetic narration bed (no TTS engine is reachable from tests)."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", f"sine=frequency=220:duration={seconds}",
                    "-af", "volume=-20dB", "-c:a", "aac", path],
                   check=True, capture_output=True, text=True, timeout=300)
    return path


@requires_ffmpeg
class ShortRenderQATests(unittest.TestCase):
    def test_rendered_short_passes_qa_and_unsourced_one_is_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            sourced = _build_shorts({**_reddit_candidate(), "topic": SWORD_TOPIC}, sword_network(), d)[0]
            blocked = _build_shorts(_reddit_candidate(), fake_network(), d)[0]
            audio = os.path.join(d, "narration.m4a")
            _narration(audio, 55)
            out = os.path.join(d, "01-short.mp4")
            video.build_video(sourced, audio, out, visuals=[], bitrate="2M",
                              width=1080, height=1920)
            self.assertTrue(os.path.exists(out))
            ok = qa.run_qa(out, narration=audio, script_text=sourced["text"],
                           title=sourced["topic"],
                           report_path=os.path.join(d, "qa_sourced.json"),
                           fmt="short", script=sourced)
            self.assertTrue(ok, "a rendered Short with a sourced shock hook "
                                "must pass the QA gate")
            with open(os.path.join(d, "qa_sourced.json"), encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["overall"], "pass")
            self.assertEqual(_status(report["checks"], "accuracy_shock_hook_sourced"),
                             "pass")
            self.assertEqual(_status(report["checks"], "accuracy_sources_filled"), "pass")
            # Same render, script with nothing verified: the gate must block it.
            blocked_ok = qa.run_qa(out, narration=audio, script_text=blocked["text"],
                                   title=blocked["topic"],
                                   report_path=os.path.join(d, "qa_blocked.json"),
                                   fmt="short", script=blocked)
            self.assertFalse(blocked_ok, "QA must block a Short with no verified source")
            with open(os.path.join(d, "qa_blocked.json"), encoding="utf-8") as fh:
                blocked_report = json.load(fh)
            self.assertEqual(blocked_report["overall"], "fail")
            self.assertEqual(
                _status(blocked_report["checks"], "accuracy_shock_hook_sourced"), "fail")


if __name__ == "__main__":
    unittest.main()
