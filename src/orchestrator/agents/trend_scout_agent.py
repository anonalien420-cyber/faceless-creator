"""Trend Scout — finds and ranks historical documentary topics that will work.

Two modes, one output contract:

1. AUTO (the real one): claims come from the repo's own free trend collectors
   (`src/trends.py` — Reddit public JSON + Google Trends RSS, no key needed)
   and optional project-supplied manual candidates (a human's verified list).
   Nothing is invented: if every live source is unavailable and no manual list
   exists, the agent returns `needs_human` with the exact fix, never a made-up
   "trending topic".

2. SEED TOPICS: when live sources are thin (common offline / in CI), the agent
   proposes DIRECTIONS from a curated, non-factual seed list of historical
   subject areas ("lost cities", "sunken harbours", "cold-case archaeology").
   Those entries carry `origin="seed"` and score 0 audience interest — they are
   shown separately and are never described as trending.

Every candidate is scored on the four axes the brief names, on a 0..1 scale,
with the evidence for each sub-score kept in `components`:

  audience_interest     share of the best raw demand score seen in this run
  originality           1 - similarity to already-covered topics (src/similarity.py)
  research_availability share of free providers that returned records
                        (openalex / crossref / internet_archive / met / si)
  documentary_potential dates + scale + "mystery/unknown" language in the
                        returned records (a story to tell, not a definition)

The output is a ranked shortlist with supporting sources, and the orchestrator
records the LLM-free rationale for every rank, so a human can audit why a topic
was picked without trusting a black box.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from src.orchestrator.agents.base import Agent
from src.orchestrator.agents.evidence_agent import UNKNOWN_MARK, has_concrete_assertion

# Curated subject AREAS, not claims. Used only when live trend sources return
# nothing, and labelled as seeds so nobody mistakes them for research.
SEED_TOPICS = (
    ("sunken harbours of the ancient Mediterranean", "underwater archaeology"),
    ("abandoned island settlements", "settlement history"),
    ("lost cities documented in early survey maps", "cartographic history"),
    ("medieval shipwrecks with intact cargo", "maritime archaeology"),
    ("gold rushes abandoned mid-claim", "frontier history"),
    ("palaces never finished by their builders", "architectural history"),
    ("volcanic eruptions that buried whole towns", "natural disasters"),
    ("libraries destroyed by fire", "book history"),
    ("desert caravanserais lost to the dunes", "trade-route history"),
    ("observatories built and forgotten", "history of science"),
)

# Words that make a topic promising for a documentary (story shape).
STORY_WORDS = re.compile(
    r"(?i)\b(lost|mystery|mysterious|vanished|disappeared|abandoned|buried|"
    r"hidden|secret|unexplained|unsolved|cursed|forgotten|rediscovered|"
    r"disputed|origin|truth|why|how)\b")

# Words that make a trend candidate NOT historical (the channel's niche).
NOT_HISTORY = re.compile(
    r"(?i)\b(celebrity|gossip|drama|beef|review|tutorial|how to code|price|"
    r"stock|salary|loan|deal|coupon|gameplay|streamer)\b")

MIN_TOPIC_CHARS = 8
MAX_TOPIC_CHARS = 120


def normalise_topic(title: str) -> str:
    """Trend titles are often full headlines; keep a documentary-sized topic."""
    text = re.sub(r"\s+", " ", (title or "")).strip()
    text = re.sub(r"^(?:they |we |i )?(?:found|scanned|discovered)\b", "",
                  text, flags=re.IGNORECASE).strip()
    return text[:MAX_TOPIC_CHARS].strip(" -–—:.")


def topic_viable(topic: str) -> tuple[bool, str]:
    """Reject topics that cannot become a sourced history documentary."""
    if len(topic) < MIN_TOPIC_CHARS:
        return False, "too short to be a documentary subject"
    if NOT_HISTORY.search(topic):
        return False, "off-niche (not historical)"
    if not re.search(r"[a-zA-Z]", topic):
        return False, "no words in the topic"
    return True, ""


class TrendScoutAgent(Agent):
    name = "trend_scout_agent"
    role = "Trend Scout"
    stages = ("trend_scout",)

    # ---------------------------------------------------------------- run
    def run_trend_scout(self, task, context):
        config = context.get("config") or {}
        decision = context.get("selection") or {}
        manual_probe = task["payload"].get("topics") or []
        if decision.get("topic") and decision.get("mode") in ("direct", "manual"):
            return self._direct_topic(task, decision, manual_probe)

        try:
            from src.trends import collect_for_niche, niche_list
        except Exception as exc:  # noqa: BLE001 - repo module must exist
            return self.failure(task, "trends_unavailable",
                                f"the repo's trend collectors are unavailable: {exc}")

        niche = (config.get("trend_niche") or (niche_list(config) or [""])[0])
        manual = list(config.get("manual_candidates") or [])
        manual += [{"title": c, "topic": c, "source": "manual",
                    "niche": niche, "verified": True} for c in manual_probe]
        manual_only = bool(config.get("trend_manual_only", False))
        limit = int(config.get("trend_limit", 5) or 5)

        try:
            top, per_source, statuses, _audio, deduped = collect_for_niche(
                config, manual, niche, manual_only=manual_only)
        except Exception as exc:  # noqa: BLE001 - collectors are best-effort
            return self.needs_human(
                task, "trends_failed",
                f"live trend collection failed for niche {niche!r}: {exc}",
                hint="Pass a specific topic (`--topic`) or supply "
                     "manual_candidates in the project config.")

        candidates = self._candidates(deduped or top, niche)
        providers = config.get("research_providers")
        with ThreadPoolExecutor(max_workers=4) as pool:
            probe = {c["topic"]: pool.submit(self._probe, c["topic"], providers)
                     for c in candidates[: min(len(candidates), 12)]}
        history = self._history_topics()
        scored = [self._score(c, probe.get(c["topic"]) and probe[c["topic"]].result(),
                              history) for c in candidates]
        scored = [c for c in scored if c["viable"]]
        scored.sort(key=lambda c: c["score"], reverse=True)
        shortlist = scored[:limit]

        had_live = any(c.get("origin") != "manual" for c in candidates)
        warnings = []
        if not shortlist and not had_live:
            warnings.append("no live trend candidates and no manual candidates")
        seeds = [] if shortlist else [
            self._seed_score(topic, tag) for topic, tag in SEED_TOPICS[:limit]]
        unavailable = {}
        for future in probe.values():
            result = future.result() if future is not None else None
            if result:
                unavailable.update(result.get("unavailable") or {})
        outputs = {
            "shortlist": shortlist,
            "seeds": seeds,
            "sources": statuses,
            "source_status": {"live_candidates": had_live,
                              "manual_only": manual_only,
                              "providers_unavailable": unavailable},
            "niche": niche,
        }
        if shortlist:
            top_pick = shortlist[0]
            return self.result(
                task,
                summary=(f"{len(shortlist)} ranked topic(s); #1 {top_pick['topic']!r} "
                         f"(score {top_pick['score']:.2f})"),
                outputs=outputs, warnings=warnings, next_stage="research")
        if seeds:
            return self.result(
                task,
                summary=(f"no live or manual trend candidates for {niche!r}; "
                         f"{len(seeds)} seed topic direction(s) proposed"),
                outputs=outputs,
                warnings=warnings + ["seed topics are subject areas, not trends "
                                     "and not evidence — pick one as a direction"],
                next_stage="research")
        return self.needs_human(
            task, "no_topics",
            f"No documentary topics could be found for niche {niche!r}.",
            hint="Pass --topic, supply manual_candidates, or check network access "
                 "for the free collectors.",
            warnings=warnings)

    # ------------------------------------------------------------- modes
    def _direct_topic(self, task, decision, manual_probe):
        """A human already chose the topic: score it honestly and return it."""
        topic = decision["topic"]
        verdict, reason = topic_viable(topic)
        history = self._history_topics()
        probe = self._probe(topic, None)
        scored = self._score({"topic": topic, "title": topic,
                              "origin": decision.get("mode", "direct"),
                              "raw": {}, "source": "manual"}, probe, history)
        scored.update({
            "chosen": True, "mode": decision.get("mode", "direct"),
            "selection_source": "human-supplied topic",
            "selection_reason": "the caller named this topic explicitly",
        })
        if not verdict:
            return self.result(
                task, summary=f"topic accepted as given (note: {reason})",
                outputs={"shortlist": [scored], "selection": scored,
                         "seeds": [], "source_status": {
                             "live_candidates": False, "manual_only": True,
                             "providers_unavailable": probe.get("unavailable", {})}},
                warnings=[reason], next_stage="research")
        return self.result(
            task, summary=f"topic accepted as given: {topic!r} "
                          f"(score {scored['score']:.2f})",
            outputs={"shortlist": [scored], "selection": scored, "seeds": [],
                     "source_status": {
                         "live_candidates": False, "manual_only": True,
                         "providers_unavailable": probe.get("unavailable", {})}},
            next_stage="research")

    # ------------------------------------------------------------ pieces
    @staticmethod
    def _candidates(entries, niche):
        out, seen = [], set()
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            title = entry.get("title") or entry.get("topic") or ""
            topic = entry.get("topic") or normalise_topic(title)
            if not topic:
                continue
            key = re.sub(r"[^a-z0-9]+", " ", topic.lower()).strip()
            if key in seen:
                continue
            seen.add(key)
            viable, reason = topic_viable(topic)
            out.append({
                "topic": topic, "title": title or topic,
                "origin": "manual" if entry.get("source") == "manual" else "live",
                "source": entry.get("source", ""),
                "url": entry.get("url", ""),
                "niche": entry.get("niche", niche),
                "raw": {"score": entry.get("score", 0),
                        "views": entry.get("views"),
                        "verified": bool(entry.get("verified")),
                        "demand_note": entry.get("demand_note", "")},
                "supporting_sources": [{"title": title or topic,
                                        "url": entry.get("url", ""),
                                        "no_public_url": not bool(entry.get("url"))}]
                if entry.get("url") else [],
                "viable": viable, "viability_note": reason,
            })
        return out

    @staticmethod
    def _probe(topic, providers):
        """Free-provider availability check; failures are recorded, not fatal."""
        try:
            from src.orchestrator import providers as provider_mod
            return provider_mod.collect(topic, providers, limit=4)
        except Exception as exc:  # noqa: BLE001
            return {"records": [], "counts": {}, "unavailable": {"all": str(exc)},
                    "providers": []}

    @staticmethod
    def _history_topics():
        try:
            from src.script import load_topic_history
            entries = load_topic_history("data/topic_history.json")
            return [e.get("topic", "") for e in entries if isinstance(e, dict)]
        except Exception:  # noqa: BLE001 - history is an optimisation only
            return []

    def _score(self, candidate, probe, history) -> dict:
        raw = float((candidate.get("raw") or {}).get("score") or 0)
        best = float((candidate.get("raw") or {}).get("best_in_run") or 0)
        records = (probe or {}).get("records") or []
        counts = (probe or {}).get("counts") or {}
        unavailable = (probe or {}).get("unavailable") or {}
        attempted = (probe or {}).get("providers") or []
        live_providers = [p for p in attempted if p not in unavailable]
        research = (sum(1 for p in live_providers if counts.get(p))
                    / len(attempted)) if attempted else 0.0
        originality = self._originality(candidate["topic"], history)
        potential, cues = self._potential(candidate["topic"], records)
        interest = 1.0 if candidate.get("origin") == "manual" and not best and \
            (candidate.get("raw") or {}).get("verified") else (
                0.0 if not best else min(1.0, raw / best))
        if candidate.get("origin") == "manual" and interest == 0.0:
            # A human-supplied topic has demonstrated intent even without trends.
            interest = 0.5
        components = {"audience_interest": round(interest, 3),
                      "originality": round(originality, 3),
                      "research_availability": round(research, 3),
                      "documentary_potential": round(potential, 3)}
        weights = {"audience_interest": 0.35, "originality": 0.20,
                   "research_availability": 0.20, "documentary_potential": 0.25}
        score = round(sum(components[k] * weights[k] for k in weights), 3)
        sources = list(candidate.get("supporting_sources") or [])
        for record in records[:4]:
            if record.get("url"):
                sources.append({"title": f"{record['record_type']}: {record['title']}",
                                "url": record["url"], "no_public_url": False})
        return {
            "topic": candidate["topic"],
            "title": candidate.get("title", candidate["topic"]),
            "origin": candidate.get("origin", ""),
            "source": candidate.get("source", ""),
            "url": candidate.get("url", ""),
            "score": score,
            "components": components,
            "reasons": self._reasons(components, cues, counts),
            "research": {"records": len(records), "counts": counts,
                         "unavailable": unavailable,
                         "top_records": records[:6]},
            "supporting_sources": sources,
            "viable": candidate.get("viable", True),
            "viability_note": candidate.get("viability_note", ""),
            "chosen": False,
        }

    @staticmethod
    def _originality(topic, history):
        if not history:
            return 1.0
        try:
            from src.similarity import is_similar_topic
            _, matched, score = is_similar_topic(topic, history, 0.6)
            return max(0.0, round(1.0 - float(score or 0.0), 3))
        except Exception:  # noqa: BLE001
            return 0.5

    @staticmethod
    def _potential(topic, records):
        cues = []
        if STORY_WORDS.search(topic):
            cues.append("story framing in the topic")
        if UNKNOWN_MARK.search(topic):
            cues.append("open-question framing")
        text = " ".join(str(r.get("title", "")) + " " + str(r.get("description", ""))
                        for r in records)
        dated = sum(1 for r in records if re.search(r"\b1[0-9]{3}\b|\b[0-9]{2,3}0? ?(?:BCE?|CE)\b",
                                                   str(r.get("date", "")) + " " +
                                                   str(r.get("title", ""))))
        if dated:
            cues.append(f"{dated} record(s) carry dates")
        if has_concrete_assertion(text):
            cues.append("records contain concrete details")
        score = min(1.0, 0.25 + 0.25 * bool(STORY_WORDS.search(topic))
                    + 0.2 * min(1.0, dated / 3) + 0.3 * min(1.0, len(records) / 4))
        return score, cues

    @staticmethod
    def _reasons(components, cues, counts):
        reasons = []
        if components["audience_interest"] >= 0.66:
            reasons.append("strong demand signal from a live source")
        elif components["audience_interest"] >= 0.34:
            reasons.append("moderate demand signal")
        else:
            reasons.append("no measured audience demand (honest zero)")
        reasons.append(f"originality {components['originality']:.2f} vs covered topics")
        available = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()) if v)
        reasons.append(f"free sources with records: {available or 'none'}")
        reasons.extend(cues)
        return reasons

    @staticmethod
    def _seed_score(topic, tag):
        return {"topic": topic, "title": topic, "origin": "seed", "source": "seed",
                "url": "", "score": 0.0,
                "components": {"audience_interest": 0.0, "originality": 1.0,
                               "research_availability": 0.0,
                               "documentary_potential": 0.5},
                "reasons": ["seed subject area (not a trend, not evidence)",
                            f"curated tag: {tag}"],
                "research": {"records": 0, "counts": {}, "unavailable": {},
                             "top_records": []},
                "supporting_sources": [], "viable": True, "viability_note": "",
                "chosen": False, "label": tag}
