"""The Topic Hunter's 100-point weighted evaluation.

Weights (sum = 100), exactly as specified:

    Audience interest      25
    Curiosity factor       20
    Research availability  20
    Storytelling potential 15
    Competition gap        10
    Timeliness             10

Rules that keep the score honest:
- Every sub-score is computed from something that exists in this run: a live
  demand entry (with its own verified numbers), free-provider research results,
  the project's topic history, or an explicit, labelled estimate.
- Nothing is ever "assumed trending": a topic with no demand evidence scores
  ZERO on audience interest and the card says "not measured".
- Estimates (seed coverage level, timeliness window) are labelled
  `estimated: true` with a reason, so a reader can discount them.
- Storytelling potential is a TEXT heuristic (does the research contain a
  conflict, a date, a gap?), not a popularity proxy.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

WEIGHTS = {
    "audience_interest": 25,
    "curiosity": 20,
    "research_availability": 20,
    "storytelling": 15,
    "competition_gap": 10,
    "timeliness": 10,
}
assert sum(WEIGHTS.values()) == 100

MAX_SUBSCORE = 100

# --- curiosity / story cue lexicons ---------------------------------------
CURIOSITY_CUES = {
    "mystery": r"\b(mystery|mysterious|unexplained|unsolved|puzzle|enigma)\b",
    "vanishing": r"\b(vanished|disappeared|missing|lost|absent)\b",
    "contradiction": r"\b(contradict\w*|paradox|impossible|should not|anomal\w*)\b",
    "scale": r"\b(entire|whole|thousands|millions|centuries|every)\b",
    "discovery": r"\b(discovered|unearthed|found|revealed|rediscovered)\b",
    "forbidden": r"\b(secret|hidden|forbidden|banned|suppressed)\b",
}
STORY_CUES = r"\b(survived|last|first|only|refused|betrayed|escaped|trapped|race|" \
              r"deadline|winter|starvation|rescue|mutiny|standoff|ultimatum)\b"
DATE_RE = re.compile(r"\b(1[0-9]{3}|[0-9]{3,4}\s?(?:BCE?|CE|AD)|[0-9]{1,2}th century)\b")
CONFLICT_RE = re.compile(r"\b(dispute\w*|contested|disagree\w*|conflicting|debated|"
                         r"rival|competing)\b")
QUESTION_RE = re.compile(r"\?\s*$")


def _clamp(value: float) -> float:
    return max(0.0, min(float(MAX_SUBSCORE), round(float(value), 1)))


def _scale(value: float, low: float, high: float) -> float:
    """Map a raw signal to 0..100 with a linear ramp between low and high."""
    if high <= low:
        return 0.0
    return _clamp((value - low) / (high - low) * 100)


# --------------------------------------------------------------- audience
def audience_interest(entries: list[dict], best_in_run: float = 0.0) -> dict:
    """Measured demand only. No entries -> 0 and `measured: False`.

    `entries` are the trend entries (from src/trends.py) whose topic/title
    matches the candidate. Each entry's own `score` is the repo's demand score
    (recency + engagement + velocity). We take the best match and normalise it
    against the strongest candidate of the cycle, so 100 = the cycle's leader.
    """
    if not entries or best_in_run <= 0:
        return {"score": 0.0, "measured": False,
                "reason": "no live demand data for this topic in this cycle"}
    best = max(float(e.get("score") or 0) for e in entries)
    verified = any(bool(e.get("verified")) for e in entries)
    sources = sorted({e.get("source", "") for e in entries if e.get("source")})
    score = _clamp(best / best_in_run * 100)
    if not verified:
        # Unverified manual pastes can never score as strong as measured data.
        score = _clamp(score * 0.6)
    return {"score": score, "measured": True,
            "reason": f"strongest matching trend entry scores {best:.1f} of "
                      f"{best_in_run:.1f} this cycle"
                      + ("" if verified else " (unverified manual entry, discounted)"),
            "sources": sources, "verified": verified}


# --------------------------------------------------------------- curiosity
def curiosity(topic: str, framing: str = "") -> dict:
    """Does the topic pose an open question worth a click? Lexicon-based."""
    text = f"{topic} {framing}".lower()
    hits = [name for name, pattern in CURIOSITY_CUES.items()
            if re.search(pattern, text)]
    score = 40 + 15 * len(hits)
    if QUESTION_RE.search(topic) or re.search(r"\b(why|how|what happened)\b", text):
        score += 10
    return {"score": _clamp(score), "measured": True,
            "reason": ("curiosity cues: " + ", ".join(hits)) if hits
                      else "no strong curiosity framing; score is the base 40"}


# -------------------------------------------------------------- research
def research_availability(counts: dict, attempted: list, unavailable: dict) -> dict:
    """Share of REACHABLE free providers that returned records.

    A topic that only one provider knows is weaker than one that shows up in
    academic AND archival AND museum sources, so breadth is scored explicitly.
    Providers that could not be reached (offline, rate limit) are excluded from
    the denominator and reported: an unreachable source is 'not measured', not
    'no research exists'.
    """
    attempted = list(attempted or [])
    if not attempted:
        return {"score": 0.0, "measured": False,
                "reason": "no free providers were queried for this topic"}
    live = [p for p in attempted if p not in (unavailable or {})]
    if not live:
        return {"score": 0.0, "measured": False,
                "reason": f"no free provider was reachable ({len(attempted)} "
                          "attempted, all unavailable) — research availability "
                          "is unmeasured, not zero",
                "unmeasured": True}
    with_records = [p for p in live if (counts or {}).get(p)]
    if not with_records:
        return {"score": 0.0, "measured": True,
                "reason": f"all {len(live)} reachable free providers returned nothing"}
    breadth = len(with_records) / max(1, len(live))
    depth = min(1.0, sum(int(counts.get(p) or 0) for p in with_records) / 12)
    score = _clamp(100 * (0.65 * breadth + 0.35 * depth))
    return {"score": score, "measured": True,
            "reason": f"{len(with_records)}/{len(live)} reachable free providers "
                      f"have records ({', '.join(with_records)})",
            "providers": with_records}


# ---------------------------------------------------------- storytelling
def storytelling(topic: str, framing: str, records: list[dict]) -> dict:
    """Is there a story shape: dates, conflicts, scale, a bounded arc?"""
    text = " ".join([topic, framing] + [str(r.get("title", "")) for r in records])
    score = 30.0
    cues = []
    if DATE_RE.search(text):
        score += 20
        cues.append("dated events")
    if CONFLICT_RE.search(text):
        score += 25
        cues.append("documented disagreement")
    if re.search(STORY_CUES, text, re.IGNORECASE):
        score += 15
        cues.append("human stakes")
    if len(records) >= 3:
        score += 10
        cues.append("multiple independent records")
    return {"score": _clamp(score), "measured": True,
            "reason": ("story cues: " + ", ".join(cues)) if cues
                      else "little narrative material yet; re-check after research"}


# ------------------------------------------------------- competition gap
def competition_gap(coverage_estimate: float | None,
                    competing_examples: list[dict]) -> dict:
    """100 = no coverage found, 0 = highly covered.

    coverage_estimate is the seed's editorial estimate (0..1) OR None when the
    topic came from a live/manual source. Competing examples found by a free
    search tighten the estimate (each confirming example raises coverage).
    """
    estimated = coverage_estimate is not None
    coverage = coverage_estimate if estimated else 0.5
    if competing_examples:
        # One documented competitor => at least that much coverage exists.
        coverage = max(coverage, min(0.95, 0.25 * len(competing_examples)))
        estimated = True
    score = _clamp(100 * (1.0 - coverage))
    note = ("estimated from the curated seed corpus"
            if estimated and not competing_examples
            else f"adjusted by {len(competing_examples)} competing examples")
    return {"score": score, "measured": not estimated,
            "estimated": estimated, "reason": note,
            "coverage_estimate": round(coverage, 2)}


# -------------------------------------------------------------- timeliness
def timeliness(published_dates: list[str], now: datetime | None = None) -> dict:
    """How fresh is the demand signal?

    Only real dates from the trend entries are used; a seed with no date scores
    the neutral 40 with `measured: False`.
    """
    now = now or datetime.now(timezone.utc)
    ages = []
    for raw in published_dates or []:
        try:
            stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            ages.append((now - stamp).days)
        except (ValueError, TypeError):
            continue
    if not ages:
        return {"score": 40.0, "measured": False,
                "reason": "no publish dates available (neutral score)"}
    newest = min(ages)
    if newest <= 7:
        score = 100
    elif newest <= 30:
        score = 80
    elif newest <= 90:
        score = 55
    elif newest <= 365:
        score = 30
    else:
        score = 10
    return {"score": _clamp(score), "measured": True,
            "reason": f"newest matching signal is {newest} day(s) old"}


# ------------------------------------------------------------------ total
def total_score(components: dict) -> dict:
    """Weighted total out of 100, with each part reported.

    `components` maps each of the six keys to a dict with "score"/"measured".
    """
    total = 0.0
    parts = {}
    for key, weight in WEIGHTS.items():
        part = components.get(key) or {}
        sub = float(part.get("score") or 0)
        contribution = round(sub * weight / 100, 1)
        total += contribution
        parts[key] = {"weight": weight, "subscore": round(sub, 1),
                      "points": contribution,
                      "measured": bool(part.get("measured")),
                      "estimated": bool(part.get("estimated")),
                      "reason": part.get("reason", "")}
    unmeasured = [key for key, part in parts.items() if not part["measured"]]
    return {"total": round(min(100.0, total), 1), "components": parts,
            "unmeasured": unmeasured,
            "comparable": not unmeasured,
            "note": ("score is a partial total: " + ", ".join(unmeasured)
                     + " could not be measured this cycle") if unmeasured else
                    "all six components measured"}


def grade(total: float) -> str:
    if total >= 75:
        return "strong candidate"
    if total >= 60:
        return "promising"
    if total >= 45:
        return "needs more research"
    return "weak / do not pursue yet"
