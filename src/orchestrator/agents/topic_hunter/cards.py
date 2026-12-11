"""The 13-field topic card the Topic Hunter returns for every shortlisted topic.

Fields (exactly as specified):
    topic name, documentary premise, why audiences might watch, suggested angle,
    three potential titles, available primary sources, supporting academic
    sources, competing video examples, research difficulty, overall score,
    evidence limitations — plus the machine-readable score breakdown, the
    separate facts/speculation split, and the source availability record.

Hard rules enforced here:
- A title may never assert an outcome the research does not support. Titles are
  built from the topic + framing (questions/claims that the sources are being
  asked to answer), never from invented "shocking" numbers.
- "Compelling but factually responsible" is checked: a title containing a
  number/date that does not appear in the research is rejected and replaced.
- Facts and speculation stay in separate lists. Speculation is labelled and
  never counted as evidence.
"""

from __future__ import annotations

import re

PROVIDER_TIERS = {
    # provider -> (kind, display label)
    "openalex": ("academic", "OpenAlex scholarly records"),
    "crossref": ("academic", "Crossref published articles"),
    "internet_archive": ("primary", "Internet Archive digitised records"),
    "met_museum": ("primary", "The Met collection objects"),
    "smithsonian": ("primary", "Smithsonian Open Access records"),
    "wikipedia": ("secondary", "Wikipedia/Wikidata entries"),
    "manual": ("manual", "human-supplied sources (unverified by this agent)"),
}

GENERIC_TITLES = {
    "mystery": ["{base}: The Evidence", "{base} — What the Record Says",
                "The Real Story of {base}"],
    "question": ["What Really Happened to {base}?",
                 "{base}: What We Don't Know",
                 "Why {base} Remains Unresolved"],
    "reveal": ["{base}: What the Sources Actually Show",
               "The Documents Behind {base}",
               "{base} — Separating Fact from Legend"],
}
# Number-free fallbacks used to top a card back up to three titles when a
# number-carrying title is rejected for being unsupported by the research.
SAFE_FALLBACKS = ("{base}: What the Sources Show", "{base} — The Evidence So Far",
                  "Inside {base}", "{base}: Fact, Legend and the Gap Between")
BANNED_TITLE_WORDS = re.compile(
    r"(?i)\b(shocking|insane|crazy|unbelievable|mind-blowing|you won'?t "
    r"believe|secretly|nobody tells you|must see|exposed)\b")


# ------------------------------------------------------------------ titles
TITLE_CASE_EXCEPTIONS = {"of", "the", "and", "a", "an", "at", "in", "on", "to",
                         "for", "from", "by"}


def _title_case(text: str) -> str:
    words = re.split(r"(\s+)", (text or "").strip())
    out = []
    for index, word in enumerate(words):
        if not word.strip():
            out.append(word)
            continue
        if index and word.lower() in TITLE_CASE_EXCEPTIONS:
            out.append(word.lower())
        else:
            out.append(word[:1].upper() + word[1:])
    return "".join(out)


def _base_titles(topic: str, framing: str) -> list[str]:
    pretty = _title_case(topic)
    style = "question" if re.search(r"(?i)\b(lost|vanished|disappeared|mystery|"
                                    r"unexplained|unsolved|who|why|how)\b", topic) \
        else "reveal"
    templates = GENERIC_TITLES[style]
    titles = [template.format(base=pretty) for template in templates]
    if framing:
        titles[2] = f"{pretty}: {framing.strip().capitalize()}"[:95]
    return titles


def _numbers_in(text: str) -> set[str]:
    return set(re.findall(r"\b\d[\d,.]*\b", text or ""))


def responsible_titles(topic: str, framing: str, allowed_text: str = "",
                       limit: int = 3) -> dict:
    """Three titles that do not outrun the evidence.

    A numeric/date claim in a title must appear in `allowed_text` — the RESEARCH
    the free providers returned. A number that only appears in the topic or its
    framing (e.g. a seed's "in 1845") is NOT dressed up as a title claim until
    research documents it. That is the machine version of "factually
    responsible": no title may assert a fact the research has not produced.
    """
    allowed = _numbers_in(allowed_text)
    kept, rejected = [], []
    for title in _base_titles(topic, framing):
        if BANNED_TITLE_WORDS.search(title):
            rejected.append({"title": title, "why": "sensational wording"})
            continue
        unsupported = _numbers_in(title) - allowed
        if unsupported:
            rejected.append({"title": title,
                             "why": f"numbers not present in the research: "
                                    f"{sorted(unsupported)}"})
            continue
        kept.append(title)
    # Top back up to `limit` with number-free templates. The base itself keeps
    # the unsupported number, so fall back to a number-free base.
    bare = re.sub(r"\s+in\s+\b\d[\d,.]*\b", "", topic).strip() or "This Story"
    base = _title_case(bare)
    for template in SAFE_FALLBACKS:
        if len(kept) >= limit:
            break
        candidate = template.format(base=base)[:95]
        if _numbers_in(candidate) - allowed:
            continue
        if candidate not in kept and not BANNED_TITLE_WORDS.search(candidate):
            kept.append(candidate)
    if not kept:
        kept = [f"{_title_case(topic)} — What the Sources Show"[:95]]
    return {"titles": kept[:limit], "rejected": rejected}


# --------------------------------------------------------------- difficulty
def research_difficulty(counts: dict, attempted: list, unavailable: dict,
                        primary_count: int) -> dict:
    """A practical estimate (low/medium/high) of how hard sourcing will be."""
    live = [p for p in (attempted or []) if p not in (unavailable or {})]
    records = sum(int((counts or {}).get(p) or 0) for p in live)
    if not live:
        return {"level": "unknown",
                "reason": "no free provider was reachable in this cycle"}
    if records == 0:
        return {"level": "high",
                "reason": "no free provider returned anything; expect manual archive work"}
    if primary_count >= 2 and records >= 6:
        return {"level": "low",
                "reason": f"{records} records across {len(live)} providers, "
                          f"{primary_count} primary-source providers"}
    if records >= 2:
        return {"level": "medium",
                "reason": f"{records} records across {len(live)} providers; "
                          "more primary material would help"}
    return {"level": "high",
            "reason": "only a single thin record; needs on-the-ground or archive research"}


# --------------------------------------------------------------- evidence
def split_facts_and_speculation(records: list[dict], framing: str) -> dict:
    """Separate documented material from speculation in the research.

    Facts  = records that carry a title AND a public URL (a citable location).
    Leads  = records with no public URL (may be real, cannot be checked here).
    Speculation = the topic's framing / open questions, always labelled as
    such and never counted as evidence.
    """
    facts, leads = [], []
    for record in records or []:
        item = {"title": record.get("title", ""),
                "provider": record.get("provider", ""),
                "url": record.get("url", ""),
                "date": record.get("date", "")}
        (facts if record.get("url") else leads).append(item)
    questions = []
    if framing:
        questions.append(framing)
    if re.search(r"(?i)\b(lost|vanished|unsolved|unexplained|mystery)\b", framing or ""):
        questions.append("What the surviving record cannot establish is part of the story")
    return {"documented": facts, "unverifiable_leads": leads,
            "speculation": questions}


EVIDENCE_LIMITATIONS = (
    "Scores are an editorial aid, not measurements of audience size.",
    "Audience interest is only as good as the free trend sources reachable at "
    "the time; if they failed, the score says 'not measured', not 'unpopular'.",
    "Seed coverage levels are estimates from the curated corpus.",
    "A source existing does not make it correct; every claim still needs human "
    "review before production (KNOWN / DEBATED / UNKNOWN).",
    "This agent does not approve topics for production; a human does.",
)


def build_card(*, topic: str, framing: str, origin: str, source: str, url: str,
               region: str, period: str, scores: dict, research: dict,
               primary_sources: list, academic_sources: list,
               competing_examples: list, titles: dict, difficulty: dict,
               facts_split: dict, sources_status: dict,
               demand_evidence: dict) -> dict:
    """Assemble one topic card. Pure data in, pure data out."""
    premise = (f"An investigation into {topic}"
               + (f" — {framing}." if framing else "."))
    watch = []
    if demand_evidence.get("measured"):
        watch.append("Live sources show measurable interest in this subject")
    else:
        watch.append("No live demand data was available: interest here is a "
                     "judgement call, not a measurement")
    if scores["components"]["curiosity"]["subscore"] >= 55:
        watch.append("The subject carries an open question (mystery framing)")
    if facts_split["documented"]:
        watch.append(f"{len(facts_split['documented'])} documented record(s) "
                     "give the episode a factual spine")
    angle = (f"Test the {framing or 'central question'} against the primary and "
             "academic record, and show the viewer what the evidence can and "
             "cannot establish.")
    return {
        "topic_name": topic,
        "documentary_premise": premise,
        "why_audiences_might_watch": watch,
        "suggested_angle": angle,
        "potential_titles": titles["titles"],
        "rejected_titles": titles["rejected"],
        "available_primary_sources": primary_sources,
        "supporting_academic_sources": academic_sources,
        "competing_video_examples": competing_examples,
        "research_difficulty": difficulty,
        "overall_score": scores["total"],
        "score_breakdown": scores["components"],
        "score_note": scores.get("note", ""),
        "unmeasured_components": scores.get("unmeasured", []),
        "grade": scores.get("grade", ""),
        "evidence_limitations": list(EVIDENCE_LIMITATIONS),
        "documented_facts": facts_split["documented"],
        "unverifiable_leads": facts_split["unverifiable_leads"],
        "speculation": facts_split["speculation"],
        "source_availability": sources_status,
        "origin": origin,
        "source": source,
        "url": url,
        "region": region,
        "period": period,
        "research": research,
    }
