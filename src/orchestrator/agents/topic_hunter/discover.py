"""Build a cycle's candidate pool: live trends + manual searches + seeds.

The Hunter needs ~50 candidates per cycle. Sources, in priority order:

1. LIVE trend entries (from the repo's own `src/trends.py` collectors — Reddit
   public JSON, Google Trends RSS, optional YouTube API key). Each entry is a
   candidate whose demand is MEASURED.
2. MANUAL inputs: project candidates and explicit search terms the user typed.
3. SEEDS: the curated subject-area corpus, rotated by cycle and filtered
   against the topic database so repeat cycles propose fresh topics.

Dedupe happens twice: a normalized keyword key (catches punctuation/word-order
noise) and TF-IDF similarity (catches "the lost city nobody can place" vs
"lost city nobody can place"). Topics already recorded in the database are
excluded unless `include_covered` is set, which is what "avoid duplicate
topics, maintain a historical topic database" requires.
"""

from __future__ import annotations

import re

from src.orchestrator.agents.topic_hunter import seeds as seed_corpus

SIMILARITY_THRESHOLD = 0.85


def normalize_key(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (topic or "").lower()).strip()


def _similar(a: str, b: str, corpus: list[str]) -> float:
    try:
        from src.similarity import similarity
        return similarity(a, b, corpus=corpus)
    except Exception:  # noqa: BLE001 - similarity is an optimisation, not a gate
        return 0.0


def _is_duplicate(topic: str, existing: list[str]) -> bool:
    key = normalize_key(topic)
    if not key:
        return True
    if key in {normalize_key(other) for other in existing}:
        return True
    return any(_similar(topic, other, existing) >= SIMILARITY_THRESHOLD
               for other in existing)


def _entry_topic(entry: dict) -> str:
    topic = (entry.get("topic") or "").strip()
    title = (entry.get("title") or "").strip()
    if topic:
        return re.sub(r"\s+", " ", topic)[:120]
    # Headlines make poor topics; strip the channel-style lead-ins and shorten.
    cleaned = re.sub(r"(?i)^(example:\s*)", "", title)
    cleaned = re.sub(r"(?i)^(they |we |i )?(found|scanned|discovered)\b", "",
                     cleaned).strip(" -–—:.")
    return cleaned[:120]


def candidate_from_entry(entry: dict, niche: str = "") -> dict:
    topic = _entry_topic(entry)
    return {
        "topic": topic,
        "framing": entry.get("demand_signal") or "",
        "origin": "manual" if entry.get("source") == "manual" else "live",
        "source": entry.get("source", ""),
        "entries": [entry],
        "sources": list(entry.get("sources") or []),
        "region": "", "period": "", "coverage": None,
        "niche": entry.get("niche") or niche,
        "key": normalize_key(topic),
    }


def candidate_from_seed(seed, index: int = 0) -> dict:
    subject, framing, region, period, coverage = seed
    return {
        "topic": subject,
        "framing": framing,
        "origin": "seed",
        "source": "curated seed corpus",
        "entries": [],
        "sources": [],
        "region": region, "period": period, "coverage": coverage,
        "seed_index": index,
        "key": normalize_key(subject),
    }


def discover_candidates(entries=(), *, limit: int = 50, offset: int = 0,
                        db=None, search_terms=(), include_covered: bool = False,
                        niche: str = "", pin=()) -> dict:
    """Return {"candidates": [...], "skipped": [...], "exhausted": bool,
    "pinned": [...]}.

    `db` is a TopicDatabase (or None). `offset` rotates the seed corpus so a
    later cycle starts from different seeds. `pin` names topics a HUMAN asked
    for (an explicit topic or a manual search term); they are returned in
    `pinned` even when the database has seen them or they miss the top N — a
    human request is never silently dropped. The pool is deterministic for a
    given (entries, offset, db, pin) combination — no randomness anywhere.
    """
    picked: list[dict] = []
    pinned: list[dict] = []
    skipped: list[dict] = []
    topics: list[str] = []

    def offer(candidate: dict, *, allow_seen: bool = False) -> None:
        topic = candidate["topic"]
        if not topic:
            return
        if _is_duplicate(topic, topics):
            skipped.append({"topic": topic, "why": "duplicate of another candidate"})
            return
        if not allow_seen and db is not None and not include_covered and db.seen(topic):
            if allow_seen is False and topic in {str(p).strip() for p in pin}:
                pinned.append(candidate)
                topics.append(topic)
                return
            skipped.append({"topic": topic, "why": "already in the topic database"})
            return
        picked.append(candidate)
        topics.append(topic)

    # 1. explicit search terms / topics the user asked for (manual topic search).
    pinned_names = {str(p).strip() for p in pin}
    for name in pinned_names:
        candidate = {"topic": name,
                     "framing": ("requested by the caller" if name not in
                                 {str(t).strip() for t in search_terms}
                                 else "requested by manual search"),
                     "origin": ("manual_search" if name in
                                {str(t).strip() for t in search_terms}
                                else "human_supplied"),
                     "source": "manual search", "entries": [], "sources": [],
                     "region": "", "period": "", "coverage": None,
                     "niche": niche, "key": normalize_key(name)}
        offer(candidate, allow_seen=True)
        pinned.append(picked.pop()) if picked and picked[-1]["topic"] == name else None
        if name not in topics:
            pinned.append(candidate)
            topics.append(name)

    # 2. live + manual trend entries, strongest first.
    ordered = sorted(entries or [], key=lambda e: float(e.get("score") or 0),
                     reverse=True)
    for entry in ordered:
        if len(picked) >= limit:
            break
        offer(candidate_from_entry(entry, niche=niche))

    # 3. seeds, rotated, skipping anything the database already knows.
    rotated = seed_corpus.rotate(offset)
    for index, seed in enumerate(rotated):
        if len(picked) >= limit:
            break
        offer(candidate_from_seed(seed, index=index + offset))

    # 4. If the database has absorbed every seed, say so instead of cycling
    #    silently into repeats.
    exhausted = len(picked) < min(limit, len(ordered) + seed_corpus.seed_count())
    return {"candidates": picked[:limit], "skipped": skipped,
            "pinned": pinned,
            "exhausted": exhausted and len(picked) < limit,
            "pool_size": len(picked)}
