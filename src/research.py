"""Free, key-less research: Wikipedia REST + Wikidata -> verified facts
and real {title, url} sources that feed the KNOWN tier and the shock
hook. No API key, no paid service, $0 by default.

What this does (and does NOT do):
- Pulls the Wikipedia summary extract and a few structured Wikidata
  claims for a topic. Every fact carries the real page it came from as
  its source. Nothing is invented: facts are verbatim sentences from
  the extract or literal Wikidata values, each with a URL.
- Resolves COMPOSITE topics to the page they are actually about. A live
  trend candidate's topic is often a whole post title ("AI tech mystery
  when cuneiform met modern slang"); no article matches that
  word-for-word, so a plain full-topic search returns nothing and the
  script keeps its placeholder sources + empty shock hook (QA blocks).
  `core_entity_queries` distils the core entity and `research_topic`
  tries those queries until a page yields facts — a hit from a derived
  query whose title shares nothing with it is rejected, so a fact from
  an unrelated page is never attached.
- Surfaces a `shock_candidate`: a surprising-but-TRUE sentence taken
  verbatim from the extract (one containing a number, date, or
  superlative), with its Wikipedia source. It is a CANDIDATE — the
  creator still verifies it in the review queue before publishing, and
  the QA accuracy gate still requires a filled source.
- Optional LLM draft tier (template -> local -> api). The default
  `template` tier composes the verified facts into prose with no
  network call. The `api` tier (OpenAI-compatible) is opt-in via an env
  key and NEVER bypasses drop_unverified / the QA gate.

Network failures are non-fatal: research_topic returns an empty result
(provider="none") and the pipeline falls back to its template scripts.
Research is opt-in (config research_enabled, default false) so the
$0/offline default behaviour is unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request

UA = {"User-Agent": "faceless-creator/1.0 (research; +https://github.com/anonalien420-cyber/faceless-creator)"}

# Wikidata properties worth surfacing as plain facts (label, property id).
WD_PROPS = [
    ("inception", "P571"),
    ("country", "P17"),
    ("location", "P276"),
    ("instance of", "P31"),
    ("discoverer", "P61"),
    ("date of discovery", "P575"),
]

SUPERLATIVES = re.compile(
    r"\b(oldest|largest|smallest|first|only|never|longest|deepest|"
    r"tallest|most|least|ancient|earliest|latest|rare|unexplained|"
    r"mysterious|unknown|lost|hidden)\b", re.IGNORECASE)
NUMBER = re.compile(r"\b\d[\d,\.]*\b|\b\d+(?:st|nd|rd|th)\b")
# Scale / contrast words: a sentence carrying one of these is the kind of
# "real scale, contrast, or twist" the shock hook is meant to be, so a
# page whose extract has no number or superlative can still yield a
# shock candidate (verbatim + sourced, exactly like the others).
SCALE = re.compile(
    r"(?i:\b(?:million|billion|thousand|centur(?:y|ies)|decade|decades|"
    r"percent|half|twice|double|triple|dozen|years?\s+ago)\b|%)"
    r"|\b(?:BC|BCE|AD|CE)\b")


def _shock_sentence(sentences):
    """First sentence that reads as surprising (number, scale, or
    superlative), or ''. Pure function — the sentence is returned
    verbatim, never paraphrased into a bigger claim."""
    for sentence in sentences:
        if (NUMBER.search(sentence) or SUPERLATIVES.search(sentence)
                or SCALE.search(sentence)):
            return sentence
    return ""


# ------------------------------------------------------ topic -> search queries
# A live trend candidate's topic is often a whole post title ("AI tech
# mystery when cuneiform met modern slang"). No Wikipedia article matches
# that word-for-word, so a plain full-topic search returns nothing,
# research yields no facts, and the script keeps its placeholder sources
# and its empty shock hook — the QA accuracy gate then blocks the video.
# The helpers below distil the CORE ENTITY from such a topic so the
# lookup still lands on a real article. They only choose WHAT to search
# for: every fact, every source, and the shock candidate still come
# verbatim from the page that is fetched, and a hit from a derived query
# that is not actually about that query is rejected (page_matches_query).

# Function words and verbs that carry no subject.
QUERY_STOPWORDS = frozenset("""
a an and are as at be been being but by can could did do does for from had has
have he her here him his how i if in into is it its me my no nor not of on or
our out over she so than that the their them then there these they this to too
under up us was we were what when where which who whom whose why will with
would you your about above after again against all also am among any around
because before behind below between both during each few further itself just
like made make many more much must near off once only other others own same
since some such through thus until very via while within without
cannot cant wont dont isnt wasnt arent didnt doesnt ive youre theyre thats
whats heres theres lets whos
met meet meets meeting happen happens happened really actually finally still
ever say says said show shows showed shown reveal reveals revealed find finds
found discover discovers discovered know knows known think thought thinks
look looks looking want wants need needs use used using become became come
came went gone seen saw abandon abandoned abandoning reopen reopens
reopened get gets got give gives gave take takes took keep keeps kept put
puts set sets turn turns turned help helps helped try tries tried stop stops
stopped start starts started begin begins began leave leaves left build
builds built create creates created write writes wrote written read reads
call calls called name names named mean means meant seem seems seemed
appear appears appeared remain remains remained exist exists existed live
lives lived die dies died kill kills killed lose loses win wins won rise
rises rose fall falls fell open opens opened close closes closed move moves
moved change changes changed lead leads led bring brings brought hold
holds held stand stands stood sit sits sat lie lies lay run runs ran walk
walks walked travel travels travelled return returns returned arrive
arrives arrived escape escapes escaped vanish vanishes vanished disappear
disappears disappeared solve solves solved uncover uncovers uncovered prove
proves proved proven claim claims claimed believe believes believed suggest
suggests suggested argue argues argued debate debates debated wonder
wonders wondered
""".split())

# The channel's own format words: they describe the VIDEO, not its subject.
GENERIC_TOPIC_WORDS = frozenset("""
ai tech technology technological modern mystery mysteries mysterious history
historical historic unsolved unexplained investigation investigate investigated
investigating explained explain explanation story stories truth true real
secret secrets hidden lost ancient discovery discoveries fact facts science
scientific scientist scientists research researcher researchers video videos
short shorts today world time year years day days people way ways work works
reconstruction forensic satellite archaeology archaeological artifact
artifacts event events search searches interest trending topic topics update
updates news latest breaking
""".split())

# Frequent words that must never be used as a single-word lookup: on their
# own they resolve to a generic article ("City", "Place") that has nothing
# to do with the topic.
COMMON_TOPIC_WORDS = frozenset("""
city cities town towns country countries earth place places man men woman
women person life death war wars king kings queen queens empire power water
fire land sea river mountain desert island lake valley north south east west
central upper lower new old great little big large small high low first last
next another same different good bad best worst long short young hard easy
dark black white red blue gold golden stone iron bronze age era period
century decades night times part parts side sides end ends start beginning
middle top bottom front back left right group groups system systems order
area areas field fields level levels point points form forms number numbers
reason reasons result results question questions answer answers problem
problems idea ideas case cases thing things mechanism civilization culture
cultures society societies kingdom dynasty millennium colony colonies temple
tomb palace pyramid pyramids ruin ruins text texts script scripts language
languages word words letter letters book books map maps picture pictures
image images photo photos footage film movie episode series channel
room rooms house home wall walls gate gates road roads bridge ship ships
treasure grave graves skeleton skeletons fossil fossils machine computer
battery batteries
""".split())


def _tokens(text):
    """Words (Unicode letters/digits; inner apostrophes/hyphens kept)."""
    return re.findall(r"[^\W_][\w'\-]*", text or "")


def _stems(word):
    """Crude stem variants so 'cities'/'city' and 'maps'/'map' match."""
    w = re.sub(r"[^a-z0-9]", "", word.lower())
    if len(w) <= 3:
        return {w}
    out = {w}
    if w.endswith("ies") and len(w) > 4:
        out.add(w[:-3] + "y")
    if w.endswith("s") and not w.endswith("ss"):
        out.add(w[:-1])
    if w.endswith("es"):
        out.add(w[:-2])
    return out


def _token_stems(text):
    stems = set()
    for tok in _tokens(text):
        if len(tok) > 1:
            stems |= _stems(tok)
    return stems


def _entity_tokens(text):
    """Tokens that can name the subject: stopwords and generic
    channel-format words removed, original order and case kept."""
    return [t for t in _tokens(text)
            if t.lower() not in QUERY_STOPWORDS
            and t.lower() not in GENERIC_TOPIC_WORDS]


def _proper_noun_runs(tokens):
    """Runs of 2+ capitalised words ("Indus Valley", "Lost City")."""
    runs, current = [], []
    for tok in tokens:
        if tok[:1].isupper() and tok.lower() not in QUERY_STOPWORDS:
            current.append(tok)
            continue
        if len(current) >= 2:
            runs.append(" ".join(current))
        current = []
    if len(current) >= 2:
        runs.append(" ".join(current))
    return runs


def _is_distinctive(token):
    """True for a word that is specific enough to look up on its own."""
    low = token.lower().strip("'-")
    if len(low) < 3 or low in COMMON_TOPIC_WORDS:
        return False
    if token[:1].isupper():
        return len(low) >= 4
    return len(low) >= 7


def core_entity_queries(topic, limit=6):
    """Search queries for a topic, most specific first.

    1. the whole topic (what a plain topic has always used),
    2. proper-noun phrases inside it ("Indus Valley", "Lost City"),
    3. single proper nouns ("Pompeii", "Antikythera"),
    4. the topic minus stopwords and generic channel words,
    5. single long lowercase words ("cuneiform").

    Returns at most `limit` queries, de-duplicated case-insensitively.
    """
    tokens = _tokens(topic)
    if not tokens:
        return []
    queries = [" ".join(tokens)]
    queries.extend(sorted(_proper_noun_runs(tokens), key=lambda r: -len(r.split())))
    entity = _entity_tokens(topic)
    distinctive = [t for t in dict.fromkeys(entity) if _is_distinctive(t)]
    by_length = sorted(distinctive, key=lambda t: (-len(t), t.lower()))
    # Proper nouns are the best entity signal there is; long lowercase
    # words ("cuneiform") come last.
    queries.extend(t for t in by_length if t[:1].isupper())
    if len(entity) >= 2:
        queries.append(" ".join(entity))
    queries.extend(t for t in by_length if not t[:1].isupper())
    seen, out = set(), []
    for query in queries:
        key = " ".join(query.lower().split())
        if key and key not in seen:
            seen.add(key)
            out.append(query)
    return out[:limit]


def page_matches_query(title, query):
    """True when a resolved page title really is about the query.

    A search engine happily returns its best page for a nonsense phrase.
    A fact from a page that shares nothing with the topic is not a
    source for this topic, so it is rejected: the title must contain at
    least half of the query's subject words (all of them, for a
    single-word query). Applied to the DERIVED core-entity queries and
    to the Wikidata entity label — the plain all-words topic search is
    unchanged.
    """
    wanted = [t for t in dict.fromkeys(_entity_tokens(query)) if len(t) > 1]
    if not wanted:
        wanted = [t for t in dict.fromkeys(_tokens(query)) if len(t) > 1]
    if not wanted:
        return False
    title_stems = _token_stems(title)
    matched = sum(1 for word in wanted if _stems(word) & title_stems)
    return matched > 0 and matched * 2 >= len(wanted)


def _get_json(url, headers=None, timeout=20):
    """Fetch + parse JSON. Patched in tests; raises on network failure."""
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if s.strip()]


def _search_titles(query, lang="en"):
    """Wikipedia search hits for a query (raises on network failure)."""
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search"
           f"&srsearch={urllib.parse.quote(query)}&srlimit=1&format=json")
    data = _get_json(url)
    return [hit["title"] for hit in data.get("query", {}).get("search", [])
            if hit.get("title")]


def search_wikipedia(topic, lang="en"):
    """Best-matching Wikipedia page title for a topic (or '')."""
    try:
        titles = _search_titles(topic, lang)
        return titles[0] if titles else ""
    except Exception as exc:
        print(f"WARNING: Wikipedia search failed ({exc}).", file=sys.stderr)
        return ""


def fetch_summary(title, lang="en"):
    url = (f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
           f"{urllib.parse.quote(title.replace(' ', '_'))}")
    try:
        return _get_json(url)
    except Exception as exc:
        print(f"WARNING: Wikipedia summary failed ({exc}).", file=sys.stderr)
        return {}


def fetch_related_summaries(title, lang="en", limit=3, exclude=()):
    """REST summaries for pages that are ABOUT the resolved one.

    A topic's real story usually lives in a linked article, not in the
    one-paragraph summary of its headline entity: "Great Pyramid of
    Giza" links to the ScanPyramids project, and the ScanPyramids page
    is where the 2017 cosmic-ray muon detection of the Big Void is
    described. This pulls short extracts from at most `limit` related
    pages so `research_topic` has more than one paragraph of verified
    material to build a grounded script body from.

    Only pages the fetched article itself links to are considered (the
    candidate list comes from the article's related/see-also section),
    `exclude` drops pages already used (the main article, a
    disambiguation page), and every returned page keeps its own real
    desktop URL as the source. Nothing is inferred: the extracts are
    verbatim. Network failures are non-fatal — an empty list means the
    caller keeps the one page it already has.
    """
    url = (f"https://{lang}.wikipedia.org/api/rest_v1/page/related/"
           f"{urllib.parse.quote(title.replace(' ', '_'))}")
    try:
        data = _get_json(url)
    except Exception as exc:
        print(f"WARNING: Wikipedia related pages failed ({exc}).", file=sys.stderr)
        return []
    skip = {t.lower() for t in exclude if t}
    out = []
    for page in (data or {}).get("pages", [])[: max(0, limit)]:
        name = page.get("title", "")
        if not name or name.lower() in skip:
            continue
        # Fetch the summary (not the related-page stub) so every extract
        # arrives with its canonical title and real desktop URL.
        summary = fetch_summary(name, lang)
        if not summary or summary.get("type") == "disambiguation":
            continue
        if not (summary.get("extract") or "").strip():
            continue
        out.append(summary)
    return out


def parse_summary(summary):
    """Turn a REST summary into facts + a shock candidate, each sourced.

    Pure function (no network) so it is unit-testable. Facts are the
    extract's sentences verbatim; the source is the real desktop page
    URL. The shock candidate is the first sentence that looks genuinely
    surprising (a number/date or a superlative) — still verbatim, still
    sourced, never paraphrased into a bigger claim.
    """
    if not summary or summary.get("type") == "disambiguation":
        return {"title": "", "extract": "", "url": "", "facts": [], "shock_candidate": None}
    title = summary.get("title", "")
    extract = summary.get("extract", "") or ""
    url = (summary.get("content_urls", {}).get("desktop", {}).get("page", "")
           or f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")
    source = {"title": f"Wikipedia: {title}", "url": url, "no_public_url": False}
    sentences = _sentences(extract)
    facts = [{"text": s, "source": dict(source), "tier": "KNOWN"} for s in sentences]
    shock_text = _shock_sentence(sentences)
    shock = ({"text": shock_text, "tier": "KNOWN", "source": dict(source)}
             if shock_text else None)
    return {"title": title, "extract": extract, "url": url,
            "facts": facts, "shock_candidate": shock}


def search_wikidata(topic, lang="en"):
    url = (f"https://www.wikidata.org/w/api.php?action=wbsearchentities"
           f"&search={urllib.parse.quote(topic)}&language={lang}&limit=1&format=json")
    try:
        data = _get_json(url)
        hits = data.get("search", [])
        return hits[0]["id"] if hits else ""
    except Exception as exc:
        print(f"WARNING: Wikidata search failed ({exc}).", file=sys.stderr)
        return ""


def _wd_value(claim, entity_data):
    """Render a Wikidata claim's main value as plain text (best effort)."""
    try:
        snak = claim["mainsnak"]["datavalue"]
    except (KeyError, TypeError):
        return ""
    vtype = snak.get("type")
    value = snak.get("value")
    if vtype == "time":
        # +1850-00-00T00:00:00Z -> 1850; -3400-00-00T00:00:00Z -> 3400 BCE
        # (the sign is kept as an era so a BCE year is never read as CE).
        m = re.match(r"([+-]?)(\d+)", str(value.get("time", "")))
        if not m:
            return ""
        return f"{m.group(2)} BCE" if m.group(1) == "-" else m.group(2)
    if vtype == "wikibase-entityid":
        qid = value.get("id", "")
        label = (entity_data.get("entities", {}).get(qid, {})
                 .get("labels", {}).get("en", {}).get("value", ""))
        return label or qid
    if vtype == "string":
        return str(value)
    if vtype == "quantity":
        return str(value.get("amount", "")).lstrip("+")
    return ""


def parse_wikidata(entity_data, entity_id):
    """Extract a few labelled facts from Wikidata EntityData JSON.

    Pure function. Each fact is '<label>: <value>' with the Wikidata
    entity URL as its source. Only literal values present in the data
    are surfaced — nothing is inferred or invented.
    """
    entity = (entity_data or {}).get("entities", {}).get(entity_id, {})
    if not entity:
        return []
    label = entity.get("labels", {}).get("en", {}).get("value", entity_id)
    claims = entity.get("claims", {})
    url = f"https://www.wikidata.org/wiki/{entity_id}"
    source = {"title": f"Wikidata: {label}", "url": url, "no_public_url": False}
    facts = []
    for prop_label, pid in WD_PROPS:
        for claim in claims.get(pid, [])[:1]:
            value = _wd_value(claim, entity_data)
            if value:
                facts.append({"text": f"{label} — {prop_label}: {value}.",
                              "source": dict(source), "tier": "KNOWN"})
    return facts


def fetch_wikidata(entity_id):
    url = f"https://www.wikidata.org/wiki/Special:EntityData/{entity_id}.json"
    try:
        return _get_json(url)
    except Exception as exc:
        print(f"WARNING: Wikidata entity fetch failed ({exc}).", file=sys.stderr)
        return {}


def _shock_from_facts(facts):
    """Sourced shock candidate from already-verified facts, or None.

    Used only when the page extract has no sentence carrying a number,
    scale word, or superlative. The fact is returned verbatim with its
    own source — nothing is paraphrased into a bigger claim.
    """
    for fact in facts or []:
        text = (fact.get("text") or "").strip()
        if text and fact.get("source") and _shock_sentence([text]):
            return {"text": text, "tier": "KNOWN", "source": dict(fact["source"])}
    return None


# ------------------------------------------------------- grounded script facts
#
# A long-form script used to be nine minutes of template prose with the
# topic name dropped in (daily run #33: the Great Pyramid video passed QA
# 18/18 while never naming the Big Void, muons, Khufu, or 2017). The fix
# is to build the body FROM the researched facts, so the helpers below
# select, order, and rank the verified facts a script body is built from.
# Everything here is pure (no network) except `collect_research_facts`,
# which only calls the existing research functions.

# Words that carry no evidence of their own: a fact made mostly of these
# adds nothing a script body can name.
_FACT_STOPWORDS = frozenset("""
a an and are as at be been being but by for from had has have he her his in
into is it its of on or that the their them there these they this those to
was were which while who whom whose with within without would could should
also after again against all any because before both during each few more
most other over same some such than then through under until very what when
where why how been being done does did not no nor only own too up out off
about above across among around between down during further here how its
itself just once same she so some still such than that these those through
""".split())

# Generic narrative scaffolding: words a template paragraph uses to sound
# like it is saying something. A "fact" that is mostly these (e.g. "the
# mystery is still unexplained") names nothing and is not grounded content.
_FILLER_WORDS = frozenset("""
mystery mysteries mysterious unexplained explain explains explained
explanation theory theories researchers researcher disagree disagrees
disagreement evidence record records finding findings verified verify
investigation investigate investigated honest honestly ordinary rare
question questions answer answers still missing missing piece pieces
context detail details story stories claim claims claim theory.
""".split())

NUMBER_RE = re.compile(r"\b\d[\d,\.]*\b|\b\d+(?:st|nd|rd|th)\b")
YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")


def fact_tokens(text):
    """Content tokens of a fact: lowercase words minus stopwords.

    Stems are NOT applied here (callers compare whole words); `_stems`
    handles plural/past variants where they matter.
    """
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'\-]*", text or "")
            if w.lower() not in _FACT_STOPWORDS and len(w) > 2]


def _is_proper(tok):
    return bool(tok) and tok[0].isupper() and tok.lower() not in _FACT_STOPWORDS


def fact_score(text, topic=""):
    """How much *named* content a fact carries (higher = more grounded).

    A proper noun, a number, and a long distinctive word are what make a
    sentence about something (ScanPyramids, 2017, 30-metre, muons). Generic
    narrative scaffolding ("what is still unexplained is the part that
    keeps researchers coming back") carries no such term, so it is capped
    low and never becomes a chapter of the script.
    """
    tokens = fact_tokens(text)
    if not tokens:
        return 0.0
    score, specific = 0.0, 0
    for tok in tokens:
        low = tok.lower()
        if low in _FILLER_WORDS:
            continue
        if _is_proper(tok):
            score += 3.0
            specific += 1
        elif len(low) >= 7:
            score += 2.0
            specific += 1
        else:
            score += 0.5
    score += 3.0 * len(NUMBER_RE.findall(text or ""))
    if NUMBER_RE.search(text or ""):
        specific += 1
    if specific == 0:
        score = min(score, 1.0)  # filler-only sentence: names nothing
    # Normalise a little so one very long sentence cannot dominate purely
    # by length (a 40-word list of proper nouns is not 4x a 10-word one).
    return round(score / (1.0 + 0.04 * len(tokens)), 3)



def is_grounded_fact(text, min_score=2.0):
    """True when a sentence names something specific (not filler)."""
    return fact_score(text) >= min_score


def fact_key(text):
    """Normalised identity of a fact (dedupes verbatim repeats)."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def key_facts(facts, topic="", limit=8, min_score=2.0):
    """The facts a script body must actually name, most grounded first.

    These are what the QA content check greps for: the distinctive
    entities/claims of the research (proper nouns, numbers, years) that
    a grounded long-form script has to cover. Pure function.
    """
    ranked = []
    seen = set()
    for fact in facts or []:
        if isinstance(fact, str):
            fact = {"text": fact}
        text = (fact.get("text") or "").strip()
        key = fact_key(text)
        if not text or not key or key in seen:
            continue
        score = fact_score(text, topic)
        if score < min_score:
            continue
        seen.add(key)
        entry = {"text": text, "score": score}
        if fact.get("source"):
            entry["source"] = fact["source"]
        ranked.append(entry)
    ranked.sort(key=lambda f: f["score"], reverse=True)
    return ranked[:limit]


# Terms that are proper nouns in a sentence but name no entity a viewer
# could look up: a chapter is not "about" the words "One" or "Another".
GENERIC_PROPER = frozenset("""
one two three four five six seven eight nine ten another other many most
some few this that these those it its he she they we you i first second
third last next new old same such both each every no yes
""".split())


def key_term(tok):
    """The searchable form of a proper noun: lowercased, possessives and
    trailing punctuation stripped ("Khufu's" -> "khufu")."""
    low = tok.lower().strip("'-")
    if low.endswith("'s"):
        low = low[:-2]
    return low


def key_fact_terms(key_facts_list, per_fact=2, topic=""):
    """Distinctive terms (proper nouns / numbers) for each key fact.

    Used by the QA content gate: for every key fact, at least one of its
    terms must appear in the narration, or the script is not covering the
    research it was built from. A term must be something a viewer could
    look up, so numbers and years always qualify; capitalised words qualify
    when they are not merely the first word of a sentence (which is often
    an ordinary verb: "Built in the early 26th century..."); and words the
    topic itself already names are skipped, because the topic appears in
    the title and the opening line whether or not the body covers anything.
    Named terms come first, with the fact's longest distinctive words as
    the fallback when a sentence names nothing capitalised. Pure function.
    """
    topic_stems = _token_stems(topic)

    def _relevant(word):
        if not word or len(word) < 3 or word in GENERIC_PROPER:
            return False
        if word in _FACT_STOPWORDS or word in _FILLER_WORDS:
            return False
        return not (topic_stems and (_stems(word) & topic_stems))

    out = []
    for fact in key_facts_list or []:
        text = fact.get("text", "") if isinstance(fact, dict) else str(fact)
        named, long_words, seen = [], [], set()
        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", text)
        for index, tok in enumerate(tokens):
            term = key_term(tok)
            if term in seen or not _relevant(term):
                continue
            seen.add(term)
            if NUMBER_RE.search(tok) or (_is_proper(tok) and index > 0):
                named.append(term)
            elif not _is_proper(tok) and len(term) >= 6:
                long_words.append(term)
        terms = named or long_words
        out.append({"text": text, "terms": terms[:per_fact]})
    return out


def collect_research_facts(topic, config=None, lang="en", extra_pages=2):
    """Full verified research for a topic: the main page, its related
    pages, and Wikidata, merged into one fact list with real sources.

    `research_topic` already resolves a composite topic to the page it is
    about and returns that page's facts. A documentary needs more than
    one paragraph, so this also reads at most `extra_pages` pages the
    article links to (the linked article is usually where the actual
    discovery is described — e.g. Great Pyramid of Giza -> ScanPyramids,
    where the 2017 muon detection of the Big Void lives). Every fact is
    verbatim with its own page URL; nothing is invented or paraphrased.

    Returns the research_topic dict extended with:
    - facts: main page facts, then related-page facts, then Wikidata facts
    - page_titles: every page used (for the review queue)
    - key_facts: the grounded facts a script body must name (key_facts())
    Network failures are non-fatal: whatever resolved is returned.
    """
    result = research_topic(topic, config, lang)
    titles = [result.get("page_title")] if result.get("page_title") else []
    main_facts = list(result.get("facts") or [])
    # Facts already on the result include Wikidata's; separate them so the
    # related-page facts land before the structured one-line claims.
    wd_facts = [f for f in main_facts
                if "Wikidata" in str((f.get("source") or {}).get("title", ""))]
    page_facts = [f for f in main_facts if f not in wd_facts]
    related = []
    if titles and extra_pages > 0:
        related = fetch_related_summaries(
            titles[0], lang, limit=extra_pages, exclude=set(titles))
    related_facts = []
    for summary in related:
        parsed = parse_summary(summary)
        if not parsed["facts"]:
            continue
        titles.append(parsed["title"])
        related_facts.extend(parsed["facts"])
        if not any(s.get("url") == parsed["url"] for s in result.get("sources") or []):
            result.setdefault("sources", []).append(
                {"title": f"Wikipedia: {parsed['title']}", "url": parsed["url"],
                 "no_public_url": False})
    facts = page_facts + related_facts + wd_facts
    if facts:
        result["provider"] = "wikipedia+wikidata"
    result["facts"] = facts
    result["page_titles"] = titles
    result["related_page_titles"] = [p["title"] for p in related]
    result["key_facts"] = key_facts(facts, topic)
    return result


def research_topic(topic, config=None, lang="en"):
    """Aggregate Wikipedia + Wikidata research for a topic.

    Tries the topic itself first, then the core-entity queries from
    `core_entity_queries`, until a page that really is about the topic
    yields facts — preferring one that also carries a shock candidate,
    because the QA accuracy gate requires a sourced shock hook. When
    the extract has no shock sentence, a sourced Wikidata fact is used
    instead, so "sources filled but shock hook empty" (the daily run
    #34 Short) cannot happen.

    Returns {topic, provider, facts, sources, shock_candidate, query,
    page_title, queries_tried}. On any failure returns provider="none"
    with empty lists so callers fall back to template scripts (the
    placeholder sources stay and QA blocks). Never raises on network
    errors.
    """
    config = config or {}
    lang = config.get("research_language", lang) or lang
    result = {"topic": topic, "provider": "none", "facts": [],
              "sources": [], "shock_candidate": None, "query": "",
              "page_title": "", "queries_tried": []}
    best = None
    for index, query in enumerate(core_entity_queries(topic)):
        result["queries_tried"].append(query)
        try:
            titles = _search_titles(query, lang)
        except Exception as exc:
            print(f"WARNING: Wikipedia search failed for '{query}' ({exc}).",
                  file=sys.stderr)
            break  # offline: the remaining queries would fail the same way
        title = titles[0] if titles else ""
        # The plain topic is an all-words search, so whatever it returns
        # already contains every word of the topic — unchanged behaviour
        # for the topics that resolved before. The DERIVED queries are
        # looser, so a hit there must really be about the query.
        if not title or (index and not page_matches_query(title, query)):
            continue  # no hit, or a page that is not about this query
        summary = parse_summary(fetch_summary(title, lang))
        if not summary["facts"]:
            continue  # disambiguation page / empty extract: next query
        found = {"query": query, "title": summary["title"] or title,
                 "summary": summary}
        if summary["shock_candidate"]:
            best = found
            break
        best = best or found
    facts, sources, shock, page_title = [], [], None, ""
    if best:
        summary = best["summary"]
        page_title = best["title"]
        facts = list(summary["facts"])
        shock = summary["shock_candidate"]
        if summary["url"]:
            sources.append({"title": summary["facts"][0]["source"]["title"]
                            if summary["facts"] else f"Wikipedia: {summary['title']}",
                            "url": summary["url"], "no_public_url": False})
    # Wikidata is looked up by the RESOLVED page, not by the raw composite
    # topic (which no entity label matches), and an entity whose label
    # shares nothing with the query is not a source for this topic.
    wd_query = page_title or " ".join(_tokens(topic))
    wd_facts = []
    eid = search_wikidata(wd_query, lang)
    if eid:
        wd_facts = parse_wikidata(fetch_wikidata(eid), eid)
        label = wd_facts[0]["source"]["title"].split("Wikidata: ", 1)[-1] if wd_facts else ""
        if not label or not page_matches_query(label, wd_query):
            wd_facts = []
        facts.extend(wd_facts)
        if wd_facts:
            sources.append(wd_facts[0]["source"])
    if shock is None:
        shock = _shock_from_facts(wd_facts)
    if facts:
        result.update(provider="wikipedia+wikidata", facts=facts,
                      sources=sources, shock_candidate=shock,
                      query=best["query"] if best else wd_query,
                      page_title=page_title)
    return result


# ------------------------------------------------------------- LLM draft tier
def llm_draft(topic, facts, tier="template"):
    """Compose a draft paragraph from VERIFIED facts.

    tier:
      - template (default, $0, offline): joins the sourced facts into
        prose. No network, no invention.
      - local: placeholder for a local model; falls back to template
        when no local backend is configured (never fails the run).
      - api: OpenAI-compatible chat completion, opt-in via LLM_API_KEY
        (or OPENAI_API_KEY) + LLM_API_BASE. The draft is STILL passed
        through drop_unverified + the QA gate by the caller; this
        function only produces text, it never publishes.

    Returns {text, tier, sources}. Sources are the facts' real sources.
    """
    sources = [f["source"] for f in facts if f.get("source")]
    if tier == "api":
        key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        base = os.environ.get("LLM_API_BASE", "https://api.openai.com/v1")
        model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
        if key:
            try:
                body = json.dumps({
                    "model": model,
                    "messages": [
                        {"role": "system", "content":
                         "Write a short, accurate narration paragraph using ONLY "
                         "the provided verified facts. Do not invent dates, names, "
                         "or findings. If a fact is uncertain, say so."},
                        {"role": "user", "content":
                         f"Topic: {topic}\nVerified facts:\n" +
                         "\n".join(f"- {f['text']}" for f in facts)},
                    ],
                    "temperature": 0.4,
                }).encode("utf-8")
                req = urllib.request.Request(
                    f"{base}/chat/completions", data=body, method="POST",
                    headers={"Authorization": f"Bearer {key}",
                             "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.load(resp)
                text = data["choices"][0]["message"]["content"].strip()
                return {"text": text, "tier": "api", "sources": sources}
            except Exception as exc:
                print(f"WARNING: LLM api draft failed ({exc}); using template.",
                      file=sys.stderr)
        else:
            print("WARNING: LLM api tier requested but no LLM_API_KEY; "
                  "using template tier.", file=sys.stderr)
    # template / local fallback: join verified facts, no invention.
    text = " ".join(f["text"] for f in facts) or (
        f"Here is what the verified record shows about {topic}.")
    return {"text": text, "tier": "template", "sources": sources}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Free Wikipedia/Wikidata research.")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--output", default="")
    parser.add_argument("--lang", default="en")
    parser.add_argument("--llm-tier", default="template",
                        choices=["template", "local", "api"])
    args = parser.parse_args(argv)
    result = research_topic(args.topic, lang=args.lang)
    if args.llm_tier != "template" and result["facts"]:
        result["draft"] = llm_draft(args.topic, result["facts"], tier=args.llm_tier)
    text = json.dumps(result, indent=2)
    if args.output:
        os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"Research -> {args.output} ({len(result['facts'])} facts, "
              f"provider {result['provider']})")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
