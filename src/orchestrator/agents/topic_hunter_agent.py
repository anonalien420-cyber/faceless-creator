"""Deep Scan Topic Hunter — the autonomous topic discovery agent.

One run = one research CYCLE:

  1. COLLECT   ~50 candidates from free sources: the repo's live trend
               collectors (`src/trends.py`: Reddit public JSON + Google Trends
               RSS + optional YouTube key), project/manual candidates, explicit
               search terms, and the curated seed corpus (rotated per cycle and
               filtered against the topic database).  `src/trends.collect_for_niche`
               is called in manual-only mode and MERGED with the Hunter's own
               collectors, so nothing the repo already gathers is lost.
  2. RESEARCH  every candidate gets a free-provider probe (OpenAlex, Crossref,
               Internet Archive, Met, Smithsonian via `providers.py`) and a
               coverage estimate for the competition gap.
  3. SCORE     the 100-point weighted evaluation (`topic_hunter.scoring`):
               audience interest 25, curiosity 20, research availability 20,
               storytelling 15, competition gap 10, timeliness 10.
  4. RANK      dedupe against the database + each other, rank, return the TOP
               10 as complete 13-field topic cards, and record the cycle.
  5. NEVER     invent trending statistics, approve a topic for production, or
               present speculation as evidence. A thin cycle says so.

Modes (via the task payload's `selection`):
  auto   — research the rank-1 topic (the orchestrator records why).
  rank   — a human picked shortlist rank N.
  direct — a human typed a topic; it is scored like any other, flagged
           `human_supplied: true` and returned even if it misses the top 10.
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor

from src.orchestrator.agents.base import Agent
from src.orchestrator.agents.topic_hunter import cards as card_mod
from src.orchestrator.agents.topic_hunter import scoring
from src.orchestrator.agents.topic_hunter.database import TopicDatabase
from src.orchestrator.agents.topic_hunter.discover import discover_candidates

DEFAULT_LIMIT = 50
RETURN_TOP = 10
PROBE_WORKERS = 6

# Free, additional collectors the repo does not have. Each is keyless and its
# failure is recorded, never fatal. (YouTube trends need a paid-quota API key —
# flagged in the cycle notes, never required.)
NEWS_FEEDS = (
    ("Live Science: archaeology",
     "https://www.livescience.com/feeds/all", r"(?i)\b(archaeolog\w*|ancient|"
     r"lost|discover\w*|shipwreck|excavat\w*)\b"),
    ("Phys.org: archaeology",
     "https://phys.org/rss-feed/breaking/archaeology/", r"(?i)\b(ancient|"
     r"archaeolog\w*|excavat\w*|ruins?|artifact\w*)\b"),
)


def _clean(text: str, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


class TopicHunterAgent(Agent):
    name = "topic_hunter_agent"
    role = "Topic Hunter"
    stages = ("trend_scout",)

    # ---------------------------------------------------------------- run
    def run_trend_scout(self, task, context):
        config = context.get("config") or {}
        payload = task["payload"] or {}
        db = TopicDatabase(self._db_path(context))
        limit = int(config.get("topic_hunter_candidates", DEFAULT_LIMIT) or DEFAULT_LIMIT)
        returned = int(config.get("topic_hunter_return", RETURN_TOP) or RETURN_TOP)
        manual = list(config.get("manual_candidates") or []) + list(
            payload.get("topics") or [])

        # 1. collect ----------------------------------------------------
        collected = self._collect(context, manual, db)
        search_terms = list(config.get("topic_hunter_search") or [])
        direct_topic = self._direct_topic(context.get("selection") or {}, config)
        pinned = [term for term in search_terms if term] + ([direct_topic]
                                                           if direct_topic else [])
        discovery = discover_candidates(
            collected["entries"], limit=limit, offset=db.rotate_offset(),
            db=db, search_terms=search_terms, niche=context.get("niche") or "",
            pin=tuple(pinned))
        candidates = discovery["candidates"]
        warnings = list(collected["warnings"])
        if not candidates:
            return self._no_candidates(task, db, collected)
        # A database that already contains everything the seeds can offer.
        if discovery.get("exhausted") and len(candidates) < limit:
            warnings.append(
                f"only {len(candidates)} fresh candidate(s) available: the topic "
                "database already covers most of the seed corpus. Add live "
                "sources (YT_API_KEY), manual candidates, or new search terms.")

        # 2+3. probe and score every candidate --------------------------
        selection = context.get("selection") or {}
        probes = self._probe_all(candidates + discovery.get("pinned", []),
                                 config, direct_topic)
        ranked = self._rank(candidates + discovery.get("pinned", []), probes,
                            direct_topic, config)

        # 4. cards for the top N ---------------------------------------
        shortlist = ranked[:returned]
        # A human-requested search term is always returned, even if it ranks
        # outside the top N — a manual search that silently returns nothing is
        # worse than one that says "this scored low".
        wanted = {str(term).strip().lower() for term in search_terms}
        if direct_topic:
            wanted.add(direct_topic.strip().lower())
        for card in ranked:
            if card["topic_name"].strip().lower() in wanted and card not in shortlist:
                shortlist.append(card)
        selection_card = self._select(ranked, shortlist, selection, config,
                                      direct_topic)
        if selection_card is not None and selection_card not in shortlist:
            shortlist = shortlist + [selection_card]
        providers_unavailable = {}
        for probe in probes.values():
            providers_unavailable.update(probe.get("unavailable") or {})
        sources_status = {
            "sources": collected["status"],
            "providers_unavailable": providers_unavailable,
            "live_candidates": sum(1 for c in candidates if c["origin"] == "live"),
            "manual_candidates": sum(1 for c in candidates
                                     if c["origin"] in ("manual", "manual_search")),
            "seed_candidates": sum(1 for c in candidates if c["origin"] == "seed"),
        }
        cycle = db.record_cycle(
            candidates=len(candidates), returned=len(shortlist),
            sources=collected["status"],
            providers_unavailable=providers_unavailable,
            notes=collected["notes"] + warnings)
        db.record_topics(shortlist, cycle=cycle["cycle"])
        if selection_card is not None:
            db.mark(selection_card["topic_name"], "selected")

        outputs = {
            "shortlist": shortlist,
            "selection": self._selection_record(selection_card, selection, config,
                                                direct_topic, shortlist),
            "cycle": cycle,
            "database": db.stats(),
            "skipped": discovery["skipped"][:50],
            "source_status": sources_status,
            "seeds": [self._seed_row(card) for card in shortlist if card["origin"] == "seed"],
        }
        if selection_card is None and not shortlist:
            return self._no_candidates(task, db, collected)
        summary = self._summary(cycle, shortlist, candidates, collected)
        return self.result(task, summary=summary, outputs=outputs,
                           warnings=warnings, next_stage="research")

    # ------------------------------------------------------------ collect
    def _collect(self, context, manual, db) -> dict:
        config = context.get("config") or {}
        niche = context.get("niche") or ""
        entries, status, notes, warnings = [], {}, [], []

        # The repo's own collectors, in manual-only mode (no surprise network),
        # merged with anything else the project supplied.
        try:
            from src.trends import collect_for_niche, niche_list
            scope = niche or (niche_list(config) or [""])[0]
            manual_entries = []
            for item in manual:
                if isinstance(item, dict):
                    entry = dict(item)
                    # src/trends collectors only consume source-tagged manual
                    # rows ("youtube"/"reddit"/...); a human-supplied topic has
                    # no platform, so it enters through the manual_search lane
                    # instead of being silently dropped here.
                    if entry.get("source") in (None, "", "manual"):
                        entry["source"] = "manual_search"
                    manual_entries.append(entry)
                else:
                    manual_entries.append({"title": str(item), "topic": str(item),
                                           "source": "manual_search",
                                           "verified": True})
            top, _per, repo_status, _audio, deduped = collect_for_niche(
                dict(config), manual_entries, scope, manual_only=True)
            entries.extend(deduped or top)
            status.update({f"repo:{k}": v for k, v in (repo_status or {}).items()})
        except Exception as exc:  # noqa: BLE001 - degrade, never fail the cycle
            warnings.append(f"repo trend collectors unavailable: {exc}")

        # Optional extra free collectors (keyless RSS). Off by default in tests.
        if config.get("topic_hunter_news", True) and not config.get("research_providers") == []:
            news, news_status, news_notes = self._news_entries()
            entries.extend(news)
            status.update(news_status)
            notes.extend(news_notes)
        else:
            status["news_rss"] = "skipped (offline mode)"

        # Optional YouTube trend search: needs a free-quota API key. Never
        # required, and its absence is reported as a blocker-free note.
        status["youtube_trends"] = ("configured (YT_API_KEY)" if os.environ.get("YT_API_KEY")
                                    else "unavailable: YouTube Data API needs a free "
                                         "YT_API_KEY (not required)")
        return {"entries": entries, "status": status, "notes": notes,
                "warnings": warnings}

    def _news_entries(self):
        """Keyless RSS headlines on history/archaeology. Failure is recorded."""
        import urllib.request
        import xml.etree.ElementTree as ET
        entries, status, notes = [], {}, []
        for name, url, pattern in NEWS_FEEDS:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "faceless-hunter"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    root = ET.fromstring(resp.read(400_000))
                items = root.findall(".//item")
                kept = 0
                for item in items[:40]:
                    title = _clean(item.findtext("title") or "")
                    link = _clean((item.findtext("link") or ""), 300)
                    published = _clean((item.findtext("pubDate") or ""), 40)
                    if not title or not re.search(pattern, title):
                        continue
                    entries.append({"source": name, "title": title, "topic": "",
                                    "url": link, "published": published,
                                    "score": 0, "verified": False,
                                    "demand_signal": "editorial coverage, not "
                                                     "audience demand"})
                    kept += 1
                status[name] = f"{kept} relevant headline(s)"
                notes.append(f"{name}: headlines are coverage signals used only "
                             "for the competition gap, never for audience interest")
            except Exception as exc:  # noqa: BLE001
                status[name] = f"unavailable ({type(exc).__name__})"
        return entries, status, notes

    # -------------------------------------------------------------- probe
    @staticmethod
    def _direct_topic(selection: dict, config: dict) -> str:
        if selection.get("mode") == "direct" and selection.get("topic"):
            return selection["topic"]
        return (config.get("topic") or "").strip()

    def _probe_all(self, candidates, config, direct_topic) -> dict:
        providers = config.get("research_providers")
        jobs = {}
        with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
            for cand in candidates:
                jobs[cand["topic"]] = pool.submit(self._probe, cand["topic"], providers)
            results = {}
            for topic, future in jobs.items():
                try:
                    results[topic] = future.result(timeout=180)
                except Exception as exc:  # noqa: BLE001
                    results[topic] = {"records": [], "counts": {}, "providers": [],
                                      "unavailable": {"probe": str(exc)}}
        if direct_topic:
            results.setdefault(direct_topic, self._probe(direct_topic, providers))
        return results

    @staticmethod
    def _probe(topic, providers):
        try:
            from src.orchestrator import providers as provider_mod
            return provider_mod.collect(topic, providers, limit=4)
        except Exception as exc:  # noqa: BLE001
            return {"records": [], "counts": {}, "unavailable": {"all": str(exc)},
                    "providers": []}

    # -------------------------------------------------------------- rank
    def _rank(self, candidates, probes, direct_topic, config) -> list[dict]:
        scored = []
        for cand in candidates:
            probe = probes.get(cand["topic"]) or {}
            scored.append(self._score(cand, probe))
        if direct_topic:
            scored.append(self._score(
                {"topic": direct_topic, "framing": "", "origin": "human_supplied",
                 "source": "human-supplied topic", "entries": [], "sources": [],
                 "region": "", "period": "", "coverage": None, "key": direct_topic},
                probes.get(direct_topic) or {}))
        best_in_run = max((float(e.get("score") or 0) for c in candidates
                           for e in c.get("entries") or []), default=0.0)
        for row in scored:
            row["_best_in_run"] = best_in_run
        ranked = [self._finalize(row) for row in scored]
        ranked.sort(key=lambda r: (r["overall_score"], r["topic_name"].lower()),
                    reverse=True)
        return ranked

    def _score(self, cand: dict, probe: dict) -> dict:
        entries = cand.get("entries") or []
        counts = probe.get("counts") or {}
        unavailable = probe.get("unavailable") or {}
        attempted = probe.get("providers") or []
        records = probe.get("records") or []
        dates = [e.get("published", "") for e in entries if e.get("published")]

        audience = scoring.audience_interest(entries, 0)  # filled in finalize
        components = {
            "audience_interest": audience,
            "curiosity": scoring.curiosity(cand["topic"], cand.get("framing", "")),
            "research_availability": scoring.research_availability(
                counts, attempted, unavailable),
            "storytelling": scoring.storytelling(cand["topic"],
                                                 cand.get("framing", ""), records),
            "competition_gap": scoring.competition_gap(
                cand.get("coverage"), self._coverage_evidence(cand)),
            "timeliness": scoring.timeliness(dates),
        }
        sources, competing = self._classify_sources(records)
        component_of = lambda part: (part or {}).get("provider", "")  # noqa: E731
        primary = [s for s in sources
                   if card_mod.PROVIDER_TIERS.get(component_of(s), ("",))[0] == "primary"]
        academic = [s for s in sources
                    if card_mod.PROVIDER_TIERS.get(component_of(s), ("",))[0] == "academic"]
        return {
            "candidate": cand, "components": components, "sources": sources,
            "primary": primary, "academic": academic,
            "competing": competing,
            "attempted": attempted, "counts": counts, "unavailable": unavailable,
            "records": records,
        }

    @staticmethod
    def _coverage_evidence(cand: dict) -> list[dict]:
        """Existing coverage of this subject: encyclopedic entries + headlines.

        Only evidence that the subject is ALREADY covered counts here. A live
        trend entry is demand, not coverage, so it is deliberately excluded.
        """
        evidence = []
        for entry in cand.get("entries") or []:
            if str(entry.get("source", "")).startswith(("Live Science", "Phys.org")):
                evidence.append({"title": entry.get("title", ""),
                                 "url": entry.get("url", ""),
                                 "why": "recent editorial coverage"})
        return evidence

    @staticmethod
    def _classify_sources(records: list[dict]):
        """Split provider records into citable sources vs competing coverage."""
        sources, competing = [], []
        for record in records:
            provider = record.get("provider", "")
            url = record.get("url") or ""
            kind, label = card_mod.PROVIDER_TIERS.get(provider, ("other", provider))
            item = {"title": record.get("title", ""), "url": url,
                    "provider": provider, "kind": kind,
                    "label": label, "date": record.get("date", "")}
            sources.append(item)
            if kind == "secondary" and url:
                competing.append({"title": record.get("title", ""), "url": url,
                                  "why": "existing encyclopedic/video coverage"})
        return sources, competing

    def _finalize(self, row: dict) -> dict:
        cand = row["candidate"]
        best = row.get("_best_in_run", 0.0)
        row["components"]["audience_interest"] = scoring.audience_interest(
            cand.get("entries") or [], best)
        result = scoring.total_score(row["components"])
        result["grade"] = scoring.grade(result["total"])
        titles = card_mod.responsible_titles(
            cand["topic"], cand.get("framing", ""),
            allowed_text=" ".join(str(r.get("title", "")) for r in row["records"]))
        difficulty = card_mod.research_difficulty(
            row["counts"], row["attempted"], row["unavailable"],
            primary_count=len({s["provider"] for s in row["primary"]}))
        split = card_mod.split_facts_and_speculation(row["records"],
                                                     cand.get("framing", ""))
        status = {"providers_queried": row["attempted"],
                  "records_by_provider": row["counts"],
                  "unavailable": row["unavailable"]}
        card = card_mod.build_card(
            topic=cand["topic"], framing=cand.get("framing", ""),
            origin=cand.get("origin", ""), source=cand.get("source", ""),
            url=(cand.get("entries") or [{}])[0].get("url", ""),
            region=cand.get("region", ""), period=cand.get("period", ""),
            scores=result, research={
                "records_found": len(row["records"]),
                "counts": row["counts"],
                "note": "free-provider probe, 4 records/provider max"},
            primary_sources=row["primary"], academic_sources=row["academic"],
            competing_examples=row["competing"], titles=titles,
            difficulty=difficulty, facts_split=split, sources_status=status,
            demand_evidence=row["components"]["audience_interest"])
        card["human_supplied"] = cand.get("origin") == "human_supplied"
        card["key"] = cand.get("key", "")
        return card

    # ----------------------------------------------------------- selection
    @staticmethod
    def _select(ranked, shortlist, selection, config, direct_topic):
        if direct_topic:
            # The human named the topic: select THAT card, wherever it ranked.
            for card in ranked:
                if card.get("human_supplied"):
                    return card
            return None
        mode = selection.get("mode") or config.get("topic_hunter_select") or "auto"
        if mode == "auto":
            return shortlist[0] if shortlist else None
        if mode == "rank":
            rank = int(selection.get("rank") or config.get("topic_hunter_rank") or 1)
            return shortlist[rank - 1] if 0 < rank <= len(shortlist) else None
        return shortlist[0] if shortlist else None

    @staticmethod
    def _selection_record(card, selection, config, direct_topic, shortlist):
        if card is None:
            return {"topic": "", "mode": "awaiting_pick",
                    "reason": "no candidate cleared the score floor",
                    "candidates": [{"rank": i + 1, "topic": c["topic_name"],
                                    "score": c["overall_score"]}
                                   for i, c in enumerate(shortlist)]}
        mode = ("direct" if direct_topic else
                ("rank" if (selection.get("mode") == "rank"
                            or config.get("topic_hunter_rank")) else "auto"))
        return {
            "topic": card["topic_name"], "mode": mode,
            "rank": next((i + 1 for i, c in enumerate(shortlist)
                          if c is card), 1),
            "score": card["overall_score"], "grade": card["grade"],
            "origin": card["origin"], "human_supplied": card.get("human_supplied", False),
            "reason": ("the caller named this topic (scored, not auto-ranked)"
                       if mode == "direct" else
                       f"{card['grade']}: {card['overall_score']}/100 on the "
                       "weighted topic evaluation"),
            "components": {k: v["subscore"] for k, v in
                           card["score_breakdown"].items()},
        }

    # --------------------------------------------------------------- misc
    def _no_candidates(self, task, db, collected):
        stats = db.stats()
        return self.result(
            task,
            summary=("no fresh candidates in this cycle: the database already "
                     f"covers {stats['topics_tracked']} topic(s)"),
            outputs={"shortlist": [], "selection": {"topic": "", "mode": "awaiting_pick",
                                                    "reason": "database exhausted"},
                     "cycle": {"candidates_evaluated": 0, "returned": 0},
                     "database": stats, "skipped": [],
                     "source_status": {"sources": collected["status"]},
                     "seeds": []},
            warnings=collected["warnings"] + [
                "add manual candidates or search terms, set YT_API_KEY for live "
                "YouTube trends, or pass an explicit topic"],
            next_stage="research")

    @staticmethod
    def _seed_row(card):
        """A seed card, trimmed for the dashboard's 'seed directions' list."""
        return {"topic": card["topic_name"],
                "label": "seed direction (not a trend, not evidence)",
                "score": card["overall_score"],
                "research": card["research"]}

    @staticmethod
    def _summary(cycle, shortlist, candidates, collected) -> str:
        top = shortlist[0] if shortlist else None
        measured = sum(1 for c in shortlist
                       if c["score_breakdown"]["audience_interest"]["measured"])
        failed = sum(1 for card in shortlist
                     for _ in (card["source_availability"].get("unavailable") or {}))
        pieces = [f"cycle {cycle['cycle']}: {len(candidates)} candidate(s) "
                  f"evaluated, top {len(shortlist)} returned"]
        if top:
            pieces.append(f"#1 {top['topic_name']!r} "
                          f"({top['overall_score']}/100, {top['grade']})")
        pieces.append(f"{measured} of {len(shortlist)} have measured demand")
        if failed:
            pieces.append(f"{failed} free provider(s) unreachable")
        return "; ".join(pieces)

    def _db_path(self, context: dict) -> str:
        project_dir = self.adapters.project_dir(context) if self.adapters else "data"
        return os.path.join(project_dir, "topic_database.json")
