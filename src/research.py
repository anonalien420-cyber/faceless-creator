"""Free, key-less research: Wikipedia REST + Wikidata -> verified facts
and real {title, url} sources that feed the KNOWN tier and the shock
hook. No API key, no paid service, $0 by default.

What this does (and does NOT do):
- Pulls the Wikipedia summary plus a bounded full-article extract and
  structured Wikidata claims for a topic. Every fact carries the real
  page it came from as its source. Nothing is invented: article sentences
  are kept verbatim; Wikidata facts are rendered from literal values.
- Resolves COMPOSITE topics to the page they are actually about. A live
  trend candidate's topic is often a whole post/video title ("They
  Scanned an Ancient Sword and Found Modern Tech"); Wikipedia search is
  best-match, so a whole-topic search can return an unrelated broad page
  like "Technology". `core_entity_queries` distils candidate entity
  queries, every hit — including the whole-topic search — must pass
  `page_matches_query` and topic alignment, and candidate pages are
  ranked by `(has_shock, relevance_score, fact_count)` rather than
  locking in the first page with facts.
- Surfaces a `shock_candidate`: a surprising-but-TRUE sentence taken
  verbatim from the summary or fuller article sections (containing a
  number, date, scale/era word, or superlative), or a sourced Wikidata
  fact carrying a literal number/date when the prose extract is purely
  definitional. It is a CANDIDATE — the creator still verifies it in the
  review queue before publishing, and the QA accuracy gate still
  requires a filled source.
- Returns `provider="none"` when a video-title topic resolves to no real
  entity rather than attaching an unrelated page's facts, so `script.py`
  can skip the candidate (or leave placeholder sources for QA to block).
- Optional LLM draft tier (template -> local -> api). The default
  `template` tier composes the verified facts into prose with no
  network call. The `api` tier (OpenAI-compatible) is opt-in via an env
  key and NEVER bypasses drop_unverified / the QA gate.

Network failures are non-fatal: failed full-article lookups fall back
to the summary and Wikidata; if all research fails, research_topic
returns provider="none" and the script is marked as needing research.
Research is controlled by config `research_enabled` (enabled in the
shipped config); it makes no paid calls.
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
# Temporal and numeric properties come first so entities whose Wikipedia lead
# is purely definitional still surface a sourced date/measurement when present.
WD_PROPS = [
    ("inception", "P571"),
    ("start time", "P580"),
    ("end time", "P582"),
    ("earliest date", "P1319"),
    ("latest date", "P1326"),
    ("date of discovery", "P575"),
    ("point in time", "P585"),
    ("dissolved", "P576"),
    ("date of official opening", "P1619"),
    ("publication date", "P577"),
    ("date of birth", "P569"),
    ("date of death", "P570"),
    ("time period", "P2348"),
    ("length", "P2043"),
    ("height", "P2048"),
    ("width", "P2049"),
    ("mass", "P2067"),
    ("area", "P2046"),
    ("elevation", "P2044"),
    ("population", "P1082"),
    ("quantity", "P1114"),
    ("country", "P17"),
    ("location", "P276"),
    ("location of discovery", "P189"),
    ("instance of", "P31"),
    ("made from material", "P186"),
    ("discoverer", "P61"),
    ("official language", "P37"),
    ("creator", "P170"),
    ("named after", "P138"),
    ("part of", "P361"),
    ("preceded by", "P155"),
    ("followed by", "P156"),
    ("significant event", "P793"),
    ("manufacturer", "P176"),
    ("collection", "P195"),
    ("capital", "P36"),
    ("heritage designation", "P1435"),
]

WD_QUALIFIER_TIME_PROPS = [
    ("inception", "P571"),
    ("start time", "P580"),
    ("earliest date", "P1319"),
    ("point in time", "P585"),
    ("end time", "P582"),
]

SUPERLATIVES = re.compile(
    r"\b(oldest|largest|smallest|first|only|never|longest|deepest|"
    r"tallest|most|least|ancient|earliest|latest|rare|unexplained|"
    r"mysterious|unknown|lost|hidden)\b", re.IGNORECASE)
STRONG_SUPERLATIVES = re.compile(
    r"\b(oldest|largest|smallest|first|never|longest|deepest|"
    r"tallest|ancient|earliest|latest|rare|unexplained|"
    r"mysterious|unknown|lost|hidden)\b", re.IGNORECASE)
NUMBER = re.compile(r"\b\d[\d,\.]*\b|\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
# Scale / contrast / historical-age words: a sentence carrying one of these
# expresses concrete temporal or physical scale, so an extract without digits
# can still yield a verbatim, sourced shock candidate.
SCALE = re.compile(
    r"(?i:\b(?:millions?|billions?|thousands?|hundreds?|millenni(?:um|a)|"
    r"centur(?:y|ies)|decades?|percent|half|twice|double|triple|dozens?|"
    r"years?\s+ago|bronze\s+age|iron\s+age|stone\s+age|neolithic|"
    r"paleolithic|middle\s+ages)\b|%)"
    r"|\b(?:BC|BCE|AD|CE)\b")

_ABBREV_RE = re.compile(
    r"(?i:\b(?:c|ca|cca|fl|approx|est|cf|vs|viz|al|fig|figs|no|nos|"
    r"vol|vols|pp|ch|dr|mr|mrs|ms|prof|st|mt|jr|sr)\."
    r"|\b(?:e\.g|i\.e|a\.d|b\.c|b\.c\.e|c\.e)\.)\s+"
    r"|\b([A-Z]\.)\s+(?=[A-Z])"
)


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
# A live trend candidate's topic is often a whole post/video title ("They
# Scanned an Ancient Sword and Found Modern Tech"). Wikipedia search is
# best-match rather than all-words boolean AND, so a whole-topic query can
# return an unrelated umbrella page ("Technology"). The helpers below
# distil candidate core-entity queries AND enforce relevance on every
# query (including the whole-topic query) so an unrelated page is never
# attached as a "verified" source.

# Function words, indefinites, and action verbs that carry no subject.
QUERY_STOPWORDS = frozenset("""
a an and are as at be been being but by can could did do does for from had has
have he her here him his how i if in into is it its me my no nor not of on or
our out over she so than that the their them then there these they this to too
under up us was we were what when where which who whom whose why will with
would you your about above after again against all also am among any around
because before behind below between both during each few further itself just
like made make many more much must near off once only other others own same
since some such through thus until very via while within without
across along always anywhere anybody anyone anything beneath beyond despite
ever everybody everyone everything inside never nobody nothing nowhere outside
somebody someone something somewhere toward towards underneath
cannot cant wont dont isnt wasnt arent didnt doesnt ive youre theyre thats
whats heres theres lets whos
met meet meets meeting happen happens happened really actually finally still
say says said show shows showed shown reveal reveals revealed find finds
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
scan scans scanned scanning test tests tested testing study studies studied
studying analyze analyzes analyzed analyzing analyse analyses analysed
analysing examine examines examined examining explore explores explored
exploring excavate excavates excavated excavating unearth unearths unearthed
unearthing decode decodes decoded decoding decipher deciphers deciphered
deciphering reconstruct reconstructs reconstructed reconstructing baffle
baffles baffled baffling stun stuns stunned stunning shock shocks shocked
shocking
""".split())

# The channel's own format words: they describe the VIDEO, not its subject.
GENERIC_TOPIC_WORDS = frozenset("""
ai tech technology technological modern mystery mysteries mysterious history
historical historic unsolved unexplained investigation investigate investigated
investigating explained explain explanation story stories truth true real
secret secrets hidden lost ancient discovery discoveries fact facts science
scientific scientist scientists research researcher researchers archaeologist
archaeologists historian historians expert experts scholar scholars video
videos short shorts today world time year years day days people way ways work
works reconstruction forensic satellite archaeology archaeological artifact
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
next another same different good bad best worst oldest largest smallest
biggest longest deepest tallest strangest weirdest long short young hard easy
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
    if w.endswith("ization") and len(w) > 8:
        out.add(w[:-7] + "isation")
    elif w.endswith("isation") and len(w) > 8:
        out.add(w[:-7] + "ization")
    return out


_COMMON_STEMS = frozenset().union(*(_stems(w) for w in COMMON_TOPIC_WORDS))


def _is_common_word(word):
    return bool(_stems(word) & _COMMON_STEMS)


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


def _specific_entity_tokens(text):
    """Entity tokens that are specific subjects rather than generic nouns
    like 'city', 'tomb', 'house', or 'stone'."""
    return [t for t in _entity_tokens(text)
            if len(t) > 1 and not _is_common_word(t)]


def _proper_noun_runs(tokens):
    """Runs of 2+ capitalised words ("Indus Valley", "Lost City") that
    contain at least one subject word (never pure format phrases like
    "Modern Tech" or "Ancient History")."""
    runs, current = [], []
    for tok in tokens:
        if tok[:1].isupper() and tok.lower() not in QUERY_STOPWORDS:
            current.append(tok)
            continue
        if len(current) >= 2:
            phrase = " ".join(current)
            if _entity_tokens(phrase):
                runs.append(phrase)
        current = []
    if len(current) >= 2:
        phrase = " ".join(current)
        if _entity_tokens(phrase):
            runs.append(phrase)
    return runs


def _is_distinctive(token):
    """True for a word that is specific enough to look up on its own."""
    low = token.lower().strip("'-")
    if len(low) < 3 or _is_common_word(low):
        return False
    if token[:1].isupper():
        return len(low) >= 4
    return len(low) >= 7


def core_entity_queries(topic, limit=6):
    """Search queries for a topic, most specific first.

    1. the whole topic,
    2. proper-noun phrases inside it ("Indus Valley", "Ancient Sword"),
    3. single proper nouns ("Pompeii", "Antikythera", "Sword"),
    4. the topic minus stopwords and generic channel words,
    5. single long/sole distinctive lowercase words ("cuneiform", "sword").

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
    # Proper nouns are a strong entity signal; lowercase words come after
    # the combined entity phrase.
    queries.extend(t for t in by_length if t[:1].isupper())
    if len(entity) >= 2:
        queries.append(" ".join(entity))
    elif (len(entity) == 1 and len(entity[0].strip("'-")) >= 4
          and not _is_common_word(entity[0])):
        queries.append(entity[0])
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

    Wikipedia search is best-match, NOT an all-words match ("They Scanned
    an Ancient Sword and Found Modern Tech" returns "Technology"). Every
    query — including the whole-topic query and Wikidata labels — must
    therefore pass this check:
    - Queries with no subject tokens (only stopwords / generic channel
      words, e.g. "AI tech mystery" or "Modern Tech") never match.
    - The page title must contain at least half of the query's subject
      words (all of them, for a single-subject-word query).
    - If every matched subject word is a generic common noun ("city",
      "tomb", "desert"), a multi-word query only matches a multi-word
      concept sharing >=2 non-stopword words ("Lost city" for "lost
      cities", "Bronze Age"), never a bare common-noun page ("Tomb").
    """
    wanted = [t for t in dict.fromkeys(_entity_tokens(query)) if len(t) > 1]
    if not wanted:
        return False
    title_stems = _token_stems(title)
    if not title_stems:
        return False
    matched_words = [word for word in wanted if _stems(word) & title_stems]
    matched = len(matched_words)
    if matched == 0 or matched * 2 < len(wanted):
        return False
    if all(_is_common_word(w) for w in matched_words):
        query_tokens = [t for t in dict.fromkeys(_tokens(query)) if len(t) > 1]
        if len(query_tokens) <= 1:
            return len([t for t in _tokens(title) if len(t) > 1]) == 1
        content_words = [t for t in query_tokens if t.lower() not in QUERY_STOPWORDS]
        content_matched = sum(1 for w in content_words if _stems(w) & title_stems)
        return content_matched >= 2
    return True


def relevance_score(title, topic, query=""):
    """Rank how closely a Wikipedia/Wikidata title matches `topic` (>0 if valid).

    Combines:
    - specific-entity coverage & count (words outside COMMON_TOPIC_WORDS,
      e.g. "Sword", "Cuneiform", "Atlantis"),
    - overall entity-token coverage,
    - title precision (fraction of the title's content words present in
      `topic`, so "Sword" outranks an unmentioned subtype like "Japanese
      sword").
    Returns 0.0 when `title` fails `page_matches_query` or shares no
    entity token with `topic`.
    """
    check_query = query or topic
    if not page_matches_query(title, check_query):
        return 0.0
    topic_entities = [t for t in dict.fromkeys(_entity_tokens(topic)) if len(t) > 1]
    if not topic_entities:
        return 0.0
    title_stems = _token_stems(title)
    entity_matched = sum(1 for t in topic_entities if _stems(t) & title_stems)
    if entity_matched == 0:
        return 0.0
    specific = [t for t in dict.fromkeys(_specific_entity_tokens(topic)) if len(t) > 1]
    specific_matched = sum(1 for t in specific if _stems(t) & title_stems)
    if not specific and not page_matches_query(title, topic):
        return 0.0
    specific_cov = (specific_matched / len(specific)) if specific else 0.0
    entity_cov = entity_matched / len(topic_entities)
    topic_content = [t for t in dict.fromkeys(_tokens(topic))
                     if len(t) > 1 and t.lower() not in QUERY_STOPWORDS]
    topic_stems = set().union(*(_stems(t) for t in topic_content)) if topic_content else set()
    title_content = [t for t in dict.fromkeys(_tokens(title))
                     if len(t) > 1 and t.lower() not in QUERY_STOPWORDS]
    title_hits = sum(1 for t in title_content if _stems(t) & topic_stems)
    title_precision = (title_hits / len(title_content)) if title_content else 0.0
    return (4.0 * specific_cov
            + 1.0 * specific_matched
            + 2.0 * entity_cov
            + 1.5 * title_precision)


def _get_json(url, headers=None, timeout=20):
    """Fetch + parse JSON. Patched in tests; raises on network failure."""
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _sentences(text):
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    protected = _ABBREV_RE.sub(lambda m: m.group(0).rstrip() + "\x00", cleaned)
    parts = re.split(r"(?<=[.!?])\s+", protected)
    return [p.replace("\x00", " ").strip() for p in parts if p.strip()]


def _search_titles(query, lang="en", limit=5):
    """Wikipedia search hits for a query (raises on network failure)."""
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search"
           f"&srsearch={urllib.parse.quote(query)}&srlimit={int(limit)}&format=json")
    data = _get_json(url)
    return [hit["title"] for hit in data.get("query", {}).get("search", [])
            if hit.get("title")]


def search_wikipedia(topic, lang="en"):
    """Best-matching relevant Wikipedia page title for a topic (or '')."""
    try:
        titles = _search_titles(topic, lang)
        for title in titles:
            if page_matches_query(title, topic):
                return title
        return ""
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


def parse_summary(summary):
    """Turn a REST summary into facts + a shock candidate, each sourced.

    Pure function (no network) so it is unit-testable. Facts are the
    extract's sentences verbatim; the source is the real desktop page
    URL. The shock candidate is the first sentence that looks genuinely
    surprising (a number/date, scale word, or superlative) — still
    verbatim, still sourced, never paraphrased into a bigger claim.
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


def fetch_article_extract(title, lang="en"):
    """Fetch a plaintext article extract for deeper research (best-effort).

    Follows redirects so alternate titles resolve to the target article's
    full text. Network/API failures return an empty extract so the summary
    and Wikidata fallback still work.
    """
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&prop=extracts"
           f"&explaintext=1&exsectionformat=wiki&redirects=1"
           f"&titles={urllib.parse.quote(title)}&format=json")
    try:
        data = _get_json(url)
        pages = data.get("query", {}).get("pages", {})
        if isinstance(pages, list):
            return str(pages[0].get("extract", "") or "") if pages else ""
        if isinstance(pages, dict):
            return str(next(iter(pages.values()), {}).get("extract", "") or "")
    except Exception as exc:
        print(f"WARNING: Wikipedia full-article extract failed for '{title}' ({exc}).",
              file=sys.stderr)
    return ""


def parse_article_extract(extract, title, url="", max_facts=120, max_chars=100000):
    """Extract a bounded ordered set of article sentences as sourced facts.

    Reference/notes/see-also sections are cut off. Citation marker numbers
    are removed, while claim text is left verbatim. If the first `max_facts`
    sentences are purely definitional, continues scanning the remainder of
    the bounded extract so a shock-worthy sentence in a later section is
    still captured with its real source URL.
    """
    text = str(extract or "")[:max_chars]
    terminal = re.search(
        r"(?im)^={2,}\s*(?:see also|references|notes|footnotes|further reading|"
        r"external links|bibliography|sources)\s*={2,}\s*$", text)
    if terminal:
        text = text[:terminal.start()]
    text = re.sub(r"(?m)^={1,6}\s*.*?\s*={1,6}\s*$", " ", text)
    text = re.sub(r"\[(?:\d+|citation needed|clarification needed)\]", "", text,
                  flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    page_url = url or f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
    source = {"title": f"Wikipedia: {title}", "url": page_url,
              "no_public_url": False}
    facts, seen = [], set()
    has_shock = False
    for sentence in _sentences(text):
        sentence = sentence.strip()
        words = sentence.split()
        key = sentence.casefold()
        if (len(words) < 5 or len(words) > 90 or len(sentence) > 800
                or key in seen):
            continue
        is_shock = bool(NUMBER.search(sentence) or SCALE.search(sentence)
                        or STRONG_SUPERLATIVES.search(sentence))
        if len(facts) < max_facts:
            seen.add(key)
            facts.append({"text": sentence, "source": dict(source), "tier": "KNOWN"})
            has_shock = has_shock or is_shock
        elif not has_shock and is_shock:
            seen.add(key)
            facts.append({"text": sentence, "source": dict(source), "tier": "KNOWN"})
            break
    return facts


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
    """Render a Wikidata claim's or qualifier's value as plain text."""
    try:
        snak_holder = claim["mainsnak"] if "mainsnak" in claim else claim
        snak = snak_holder["datavalue"]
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
        year = m.group(2).lstrip("0") or "0"
        return f"{year} BCE" if m.group(1) == "-" else year
    if vtype == "wikibase-entityid":
        qid = value.get("id", "")
        label = (entity_data.get("entities", {}).get(qid, {})
                 .get("labels", {}).get("en", {}).get("value", ""))
        return label
    if vtype == "string":
        return str(value)
    if vtype == "quantity":
        amount = str(value.get("amount", "")).lstrip("+")
        unit_uri = str(value.get("unit", ""))
        if amount and "/entity/Q" in unit_uri:
            unit_qid = unit_uri.rsplit("/", 1)[-1]
            unit_label = (entity_data.get("entities", {}).get(unit_qid, {})
                          .get("labels", {}).get("en", {}).get("value", ""))
            if unit_label:
                return f"{amount} {unit_label}"
            # Never strip an unknown measurement unit from a sourced claim.
            return ""
        return amount
    return ""


def parse_wikidata(entity_data, entity_id):
    """Extract labelled facts from Wikidata EntityData JSON.

    Pure function. Each fact is '<label> — <prop>: <value>.' with the
    Wikidata entity URL as its source. Only literal values present in the
    data are surfaced — nothing is inferred or invented.
    """
    entity = (entity_data or {}).get("entities", {}).get(entity_id, {})
    if not entity:
        return []
    label = entity.get("labels", {}).get("en", {}).get("value", entity_id)
    claims = entity.get("claims", {})
    url = f"https://www.wikidata.org/wiki/{entity_id}"
    source = {"title": f"Wikidata: {label}", "url": url, "no_public_url": False}
    facts, seen = [], set()
    for prop_label, pid in WD_PROPS:
        for claim in claims.get(pid, [])[:1]:
            value = _wd_value(claim, entity_data)
            if value:
                text = f"{label} — {prop_label}: {value}."
                if text not in seen:
                    seen.add(text)
                    facts.append({"text": text, "source": dict(source), "tier": "KNOWN"})
            qualifiers = claim.get("qualifiers") or {}
            for q_label, q_pid in WD_QUALIFIER_TIME_PROPS:
                for q_snak in qualifiers.get(q_pid, [])[:1]:
                    q_val = _wd_value(q_snak, entity_data)
                    if q_val:
                        q_text = f"{label} — {q_label}: {q_val}."
                        if q_text not in seen:
                            seen.add(q_text)
                            facts.append({"text": q_text, "source": dict(source),
                                          "tier": "KNOWN"})
    return facts


def fetch_wikidata(entity_id):
    url = f"https://www.wikidata.org/wiki/Special:EntityData/{entity_id}.json"
    try:
        return _get_json(url)
    except Exception as exc:
        print(f"WARNING: Wikidata entity fetch failed ({exc}).", file=sys.stderr)
        return {}


def _shock_rank(text):
    """Rank a candidate shock sentence (>0 if valid): prefer concrete
    numbers/dates/scale in hook-sized sentences over weak determiners."""
    if not _shock_sentence([text]):
        return 0
    words = len(text.split())
    concise = 1 if words <= 45 else 0
    if NUMBER.search(text) or SCALE.search(text):
        return 4 + concise
    if STRONG_SUPERLATIVES.search(text):
        return 2 + concise
    return 1


def _shock_from_facts(facts):
    """Best sourced shock candidate from already-verified facts, or None.

    Used when the lead summary has no shock sentence (e.g. a definitional
    lead like "A sword is an edged, bladed weapon..."). Scans fuller
    article facts or Wikidata facts, preferring concrete numbers/dates/scale
    over weak superlatives while preserving earlier article order on ties.
    The chosen fact is returned verbatim with its own source.
    """
    best_fact, best_rank = None, 0
    for fact in facts or []:
        text = (fact.get("text") or "").strip()
        if not text or not fact.get("source"):
            continue
        rank = _shock_rank(text)
        if rank > best_rank:
            best_fact, best_rank = fact, rank
            if rank >= 5:
                break
    if not best_fact:
        return None
    return {"text": (best_fact.get("text") or "").strip(),
            "tier": "KNOWN",
            "source": dict(best_fact["source"])}


def _fetch_verified_wikidata_facts(wd_query, topic, lang="en", preferred_qid=""):
    """Fetch Wikidata facts for `wd_query`, rejecting unrelated labels."""
    eids = []
    if preferred_qid:
        eids.append(preferred_qid)
    searched = search_wikidata(wd_query, lang)
    if searched and searched not in eids:
        eids.append(searched)
    for eid in eids:
        wd_facts = parse_wikidata(fetch_wikidata(eid), eid)
        if not wd_facts:
            continue
        label = wd_facts[0]["source"]["title"].split("Wikidata: ", 1)[-1]
        if label and page_matches_query(label, wd_query) and relevance_score(label, topic, wd_query) > 0:
            return wd_facts
    return []


def research_topic(topic, config=None, lang="en"):
    """Aggregate Wikipedia + Wikidata research for a topic.

    - Rejects topics that carry no real subject entity (only stopwords /
      generic channel words), returning provider="none" rather than
      attaching an unrelated page's facts.
    - Applies relevance checking (`relevance_score` / `page_matches_query`)
      to EVERY query — including the whole-topic search — because Wikipedia
      search is best-match, not an all-words boolean match.
    - Evaluates distinct relevant candidates across `core_entity_queries`
      and ranks them by `(has_shock, relevance_score, fact_count, -order)`
      instead of locking in the first page with facts.
    - Sources shock candidates verbatim from the lead summary, fuller
      article sections, or literal numeric/date Wikidata claims.

    Returns {topic, provider, facts, sources, shock_candidate, query,
    page_title, queries_tried}. Never raises on network errors.
    """
    config = config or {}
    lang = config.get("research_language", lang) or lang
    result = {"topic": topic, "provider": "none", "facts": [],
              "sources": [], "shock_candidate": None, "query": "",
              "page_title": "", "queries_tried": []}
    if not _entity_tokens(topic):
        return result

    candidates = []
    seen_titles = set()
    for order, query in enumerate(core_entity_queries(topic)):
        result["queries_tried"].append(query)
        try:
            titles = _search_titles(query, lang)
        except Exception as exc:
            print(f"WARNING: Wikipedia search failed for '{query}' ({exc}).",
                  file=sys.stderr)
            break  # offline: the remaining queries would fail the same way
        scored_titles = [
            (relevance_score(t, topic, query), idx, t)
            for idx, t in enumerate(titles)
        ]
        matching_titles = [
            t for rel, _idx, t in sorted(scored_titles, key=lambda item: (-item[0], item[1]))
            if rel > 0
        ]
        for title in matching_titles:
            if title.casefold() in seen_titles:
                # Already evaluated this page under an earlier query.
                continue
            seen_titles.add(title.casefold())
            raw_summary = fetch_summary(title, lang)
            summary = parse_summary(raw_summary)
            resolved_title = summary["title"] or title
            rel = max(relevance_score(resolved_title, topic, query),
                      relevance_score(resolved_title, topic, topic))
            if rel <= 0:
                continue  # redirected to an unrelated umbrella page
            if resolved_title.casefold() != title.casefold():
                if resolved_title.casefold() in seen_titles:
                    continue
                seen_titles.add(resolved_title.casefold())
            page_url = (summary["url"] or
                        f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(resolved_title.replace(' ', '_'))}")
            article_facts = parse_article_extract(
                fetch_article_extract(resolved_title, lang), resolved_title, page_url)
            summary_facts = list(summary["facts"])
            known_text = {f["text"].casefold() for f in summary_facts}
            new_article_facts = [f for f in article_facts
                                 if f["text"].casefold() not in known_text]
            facts = summary_facts + new_article_facts
            if not facts:
                continue  # disambiguation page / empty extract: try next title
            shock = summary["shock_candidate"] or _shock_from_facts(article_facts)
            wd_facts = []
            wd_checked = False
            if shock is None:
                wd_checked = True
                wd_facts = _fetch_verified_wikidata_facts(
                    resolved_title, topic, lang=lang,
                    preferred_qid=str((raw_summary or {}).get("wikibase_item") or ""))
                shock = _shock_from_facts(wd_facts)
            candidates.append({
                "order": order,
                "query": query,
                "title": resolved_title,
                "raw_summary": raw_summary or {},
                "summary": summary,
                "facts": facts,
                "article_fact_count": len(new_article_facts),
                "shock": shock,
                "url": page_url,
                "wd_facts": wd_facts,
                "wd_checked": wd_checked,
                "relevance": rel,
            })

    best = (max(candidates,
                key=lambda c: (bool(c["shock"]),
                               round(c["relevance"], 4),
                               min(len(c["facts"]), 10),
                               -c["order"]))
            if candidates else None)

    facts, sources, shock, page_title = [], [], None, ""
    article_fact_count = 0
    if best:
        page_title = best["title"]
        facts = list(best["facts"])
        shock = best["shock"]
        article_fact_count = best["article_fact_count"]
        if best["url"]:
            sources.append({"title": f"Wikipedia: {page_title}",
                            "url": best["url"], "no_public_url": False})
        if best["wd_checked"]:
            wd_facts = best["wd_facts"]
        else:
            wd_facts = _fetch_verified_wikidata_facts(
                page_title, topic, lang=lang,
                preferred_qid=str(best["raw_summary"].get("wikibase_item") or ""))
    else:
        wd_query = " ".join(_tokens(topic))
        wd_facts = _fetch_verified_wikidata_facts(wd_query, topic, lang=lang)

    if wd_facts:
        facts.extend(wd_facts)
        sources.append(wd_facts[0]["source"])
    if shock is None:
        shock = _shock_from_facts(wd_facts)
    if facts:
        result.update(provider="wikipedia+wikidata", facts=facts,
                      sources=sources, shock_candidate=shock,
                      query=best["query"] if best else " ".join(_tokens(topic)),
                      page_title=page_title,
                      article_fact_count=article_fact_count)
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
