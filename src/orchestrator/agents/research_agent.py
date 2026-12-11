"""Research Agent — investigates a topic and produces a structured report.

It performs two stages:

research  (selection -> facts)
    Combine three free layers, each of which keeps its own attribution:
      1. `src/research.py` — Wikipedia REST + Wikidata with the repo's existing
         composite-topic entity resolution (reused, not reimplemented);
      2. `src.orchestrator.providers` — free scholarly/archive/museum APIs
         (OpenAlex, Crossref, Internet Archive, Met, Smithsonian; no key);
      3. project-supplied manual sources (a human's verified list).
    Every fact must carry a source {title, url}; unattributed prose is dropped
    and reported, never promoted to evidence.

research_report (evidence -> report)
    Turn the ledger into a structured report: claims by KNOWN / DEBATED /
    UNKNOWN (preserved exactly), citations with URLs, the open questions, the
    conflicting accounts, and the rejected claims that a human must resolve.
    It writes NO new facts: the report is a view of the ledger, which is what
    makes "no fabricated sources or claims" checkable.
"""

from __future__ import annotations

import os
import re

from src.orchestrator.agents.base import Agent
from src.orchestrator.agents.evidence_agent import HEDGE, UNKNOWN_MARK

QUESTION = re.compile(r"\?\s*$")
CONFLICT_WORDS = re.compile(
    r"(?i)\b(dispute[ds]?|contested|controversial|disagree\w*|rival|conflicting|"
    r"debated|competing|conflicting accounts|revisionist)\b")

PROVIDER_PROVENANCE = {
    "openalex": "OpenAlex scholarly index (free, no key)",
    "crossref": "Crossref DOI registry (free, no key)",
    "internet_archive": "Internet Archive digitised records (free, no key)",
    "met_museum": "The Met collection API (free, no key)",
    "smithsonian": "Smithsonian Open Access (free; optional api.data.gov key)",
}


class ResearchAgent(Agent):
    name = "research_agent"
    role = "Research Agent"
    stages = ("research", "research_report")

    # ============================================================ RESEARCH
    def run_research(self, task, context):
        topic = context.get("topic") or ""
        selection = context.get("selection") or {}
        if not topic and selection.get("topic"):
            topic = selection["topic"]
        if not topic:
            return self.failure(task, "no_topic", "research needs a topic")
        config = context.get("config") or {}
        resources = task["payload"].get("resources") or {}
        warnings: list[str] = []

        # ---- layer 1: the repo's Wikipedia/Wikidata research (reused as-is).
        wiki = {"provider": "none", "facts": [], "sources": [],
                "queries_tried": [], "page_title": ""}
        if config.get("research_enabled", True):
            try:
                research = self.adapter("research")
                wiki = research(topic, config) or wiki
            except Exception as exc:  # noqa: BLE001 - degrade, report
                warnings.append(f"Wikipedia/Wikidata research failed: {exc}")
        else:
            warnings.append("Wikipedia/Wikidata research disabled by config")

        facts = [f for f in (wiki.get("facts") or [])
                 if isinstance(f, dict) and str(f.get("text", "")).strip()
                 and isinstance(f.get("source"), dict)
                 and (f["source"].get("title") or f["source"].get("url"))]

        # ---- layer 2: free institutional providers.
        # Reached ONLY through the adapter: the simulated harness returns an
        # explicit "not called" record, so a simulation can never open a
        # socket here (see tests/test_simulation_isolation.py).
        provider_result = {"records": [], "counts": {}, "unavailable": {},
                           "providers": []}
        collect_providers = getattr(self.adapters, "collect_providers", None)
        if collect_providers is None:
            warnings.append("no provider adapter bound: institutional "
                            "providers were not queried")
        else:
            try:
                provider_result = collect_providers(
                    topic,
                    config.get("research_providers") or resources.get("providers"),
                    int(config.get("research_provider_limit", 6) or 6))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"institutional providers failed: {exc}")
        for record in provider_result.get("records") or []:
            text = _record_line(record)
            if text and record.get("url"):
                facts.append({"text": text,
                              "source": {"title": f"{record['provider']}: "
                                                  f"{record['title'][:120]}",
                                         "url": record["url"],
                                         "no_public_url": False},
                              "record": record})

        # ---- layer 3: project-supplied manual sources (human-verified).
        for item in resources.get("sources") or []:
            text = str(item.get("text") or item.get("claim") or "").strip()
            source = item.get("source") or {"title": item.get("title", ""),
                                            "url": item.get("url", "")}
            if text and isinstance(source, dict) and (source.get("title")
                                                      or source.get("url")):
                facts.append({"text": text, "source": source, "record": {
                    "provider": "manual", "record_type": "manual_source"}})

        if not facts:
            return self.needs_human(
                task, "no_sourced_facts",
                f"No sourced facts found for {topic!r} "
                f"(wikipedia={wiki.get('provider', 'none')}, "
                f"providers={provider_result.get('counts') or 'none'}).",
                hint="Try a more specific topic, supply verified sources, or check "
                     "network access. The documentary cannot proceed without evidence.",
                warnings=warnings + [f"queries tried: {wiki.get('queries_tried') or []}"])

        # Provenance: which free services were actually reachable this run.
        available = {name: count for name, count in
                     (provider_result.get("counts") or {}).items() if count}
        provenance = {
            "wikipedia": {"provider": wiki.get("provider"),
                          "page_title": wiki.get("page_title", ""),
                          "queries_tried": wiki.get("queries_tried") or [],
                          "facts": len(facts) - sum(available.values())},
            "providers": {name: {"records": count,
                                 "source": PROVIDER_PROVENANCE.get(name, name)}
                          for name, count in available.items()},
            "unavailable": provider_result.get("unavailable") or {},
            "manual_sources": sum(1 for item in resources.get("sources") or []),
        }
        outputs = {
            "facts": facts,
            "sources": _unique_sources(facts),
            "research_sources": [
                {"provider": "wikipedia", "status": wiki.get("provider", "none")},
                *[{"provider": name, "status": "unavailable"}
                  for name in provenance["unavailable"]],
                *[{"provider": name, "status": f"{count} records"}
                  for name, count in available.items()],
            ],
            "research_mode": "multi_source",
            "research_page_title": wiki.get("page_title", ""),
            "provenance": provenance,
        }
        summary = (f"{len(outputs['facts'])} sourced fact(s) from "
                   f"{_describe_sources(provenance)}")
        return self.result(task, summary=summary, outputs=outputs,
                           warnings=warnings, next_stage="archive")

    # ===================================================== RESEARCH REPORT
    def run_research_report(self, task, context):
        ledger = self.adapter("ledger")(context)
        topic = context.get("topic", "")
        research = context.get("provenance") or {}
        claims = [c for c in ledger.claims]
        if not claims:
            return self.failure(task, "no_claims",
                                "the research report needs at least one ledger claim")
        rejected = [c for c in claims if c["status"] == "rejected"]
        gated_open = ledger.open_gates()
        by_tier = {tier: [c for c in claims if c["tier"] == tier]
                   for tier in ("KNOWN", "DEBATED", "UNKNOWN")}

        open_questions = self._open_questions(by_tier, ledger)
        conflicts = self._conflicts(by_tier, context)
        citations = []
        for claim in claims:
            source = claim.get("source") or {}
            if claim["status"] == "rejected":
                continue
            entry = {"claim_id": claim["id"],
                     "title": source.get("title") or "NO SOURCE",
                     "url": source.get("url"),
                     "no_public_url": bool(source.get("no_public_url"))
                     or not source.get("url")}
            if not any((c["title"], c["url"]) == (entry["title"], entry["url"])
                       for c in citations):
                citations.append(entry)

        report = {
            "topic": topic,
            "generated_from": "the evidence ledger — claims and citations only, "
                              "no new facts",
            "known": [self._cite(c) for c in by_tier["KNOWN"]
                      if c["status"] != "rejected"],
            "debated": [self._cite(c) for c in by_tier["DEBATED"]
                        if c["status"] != "rejected"],
            "unknown": [self._cite(c) for c in by_tier["UNKNOWN"]
                        if c["status"] != "rejected"],
            "open_questions": open_questions,
            "conflicting_accounts": conflicts,
            "citations": citations,
            "rejected_claims": [{"claim_id": c["id"], "text": c["text"],
                                 "tier": c["tier"],
                                 "reason": "human reviewer rejected this claim"}
                                for c in rejected],
            "unreviewed_claims": [{"claim_id": c["id"], "text": c["text"],
                                   "tier": c["tier"]} for c in gated_open],
            "sources_used": research,
            "stats": ledger.stats(),
        }
        report_dir = self.adapters.project_dir(context) if self.adapters else "data"
        os.makedirs(report_dir, exist_ok=True)
        json_path = os.path.join(report_dir, "research_report.json")
        md_path = os.path.join(report_dir, "research_report.md")
        with open(json_path, "w", encoding="utf-8") as fh:
            import json as _json
            _json.dump(report, fh, indent=2, default=str)
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(self.render_markdown(report))
        outputs = {"research_report": report,
                   "report_path": json_path, "report_markdown": md_path}
        warnings = []
        if gated_open:
            warnings.append(f"{len(gated_open)} disputed/uncertain claim(s) await "
                            "a human decision — reported, not presented as settled")
        if rejected:
            warnings.append(f"{len(rejected)} claim(s) were rejected by a reviewer "
                            "and are excluded from the report body")
        summary = (f"research report for {topic!r}: {len(report['known'])} KNOWN, "
                   f"{len(report['debated'])} DEBATED, {len(report['unknown'])} "
                   f"UNKNOWN, {len(citations)} citation(s), "
                   f"{len(open_questions)} open question(s)")
        return self.result(task, summary=summary, outputs=outputs,
                           artifacts=[json_path], warnings=warnings,
                           next_stage=None)

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _cite(claim: dict) -> dict:
        source = claim.get("source") or {}
        decision = claim.get("decision") or {}
        return {"claim_id": claim["id"], "text": claim["text"],
                "status": claim["status"],
                "source": {"title": source.get("title", ""),
                           "url": source.get("url"),
                           "no_public_url": bool(source.get("no_public_url"))
                           or not source.get("url")},
                "verification": claim.get("verification", ""),
                "human_decision": decision.get("decision", "")}

    @staticmethod
    def _open_questions(by_tier, ledger) -> list[dict]:
        questions = []
        for claim in by_tier["UNKNOWN"] + by_tier["DEBATED"]:
            if claim["status"] == "rejected":
                continue
            text = claim["text"].strip()
            if QUESTION.search(text) or UNKNOWN_MARK.search(text) or HEDGE.search(text):
                questions.append({"claim_id": claim["id"], "tier": claim["tier"],
                                  "question": text,
                                  "why_open": ("the record is missing or unexplained"
                                               if claim["tier"] == "UNKNOWN" else
                                               "the sources disagree"),
                                  "source": claim.get("source") or {}})
        return questions[:20]

    @staticmethod
    def _conflicts(by_tier, context) -> list[dict]:
        conflicts = list(context.get("timeline_conflicts") or [])
        for claim in by_tier["DEBATED"]:
            if claim["status"] == "rejected":
                continue
            if CONFLICT_WORDS.search(claim["text"]):
                conflicts.append({"claims": [claim["id"]],
                                  "reason": "claim describes a disputed account",
                                  "text": claim["text"]})
        return conflicts

    def render_markdown(self, report: dict) -> str:
        lines = [f"# Research report — {report['topic']}", "",
                 f"_Generated from the evidence ledger only "
                 f"({report['generated_from']})._", "",
                 f"KNOWN {len(report['known'])} · DEBATED {len(report['debated'])} · "
                 f"UNKNOWN {len(report['unknown'])} · citations "
                 f"{len(report['citations'])}", ""]
        for tier in ("known", "debated", "unknown"):
            lines += [f"## {tier.upper()}", ""]
            if not report[tier]:
                lines += ["_none_", ""]
                continue
            for item in report[tier]:
                src = item["source"]
                cite = (f"[{src['title']}]({src['url']})" if src.get("url")
                        else f"{src.get('title') or 'NO SOURCE'} "
                             "(no public URL)")
                human = (f" — human: {item['human_decision']}"
                         if item.get("human_decision") else "")
                lines.append(f"- `{item['claim_id']}` {item['text']}{human}")
                lines.append(f"  - source: {cite}")
            lines.append("")
        lines += ["## Open questions", ""]
        lines += ([f"- [{q['tier']}] {q['question']} — {q['why_open']}"
                   for q in report["open_questions"]] or ["_none_"])
        lines += ["", "## Conflicting accounts", ""]
        lines += ([f"- {c.get('reason', 'conflict')}: {c.get('text') or c.get('claims')}"
                   for c in report["conflicting_accounts"]] or ["_none_"])
        lines += ["", "## Citations", ""]
        lines += ([f"- {c['title']}: {c['url']}" if c.get("url")
                   else f"- {c['title']} (no public URL)" for c in report["citations"]]
                  or ["_none_"])
        if report["rejected_claims"]:
            lines += ["", "## Claims a reviewer rejected (excluded)", ""]
            lines += [f"- `{c['claim_id']}` {c['text']}" for c in report["rejected_claims"]]
        if report["unreviewed_claims"]:
            lines += ["", "## Claims still needing a human decision", ""]
            lines += [f"- `{c['claim_id']}` [{c['tier']}] {c['text']}"
                      for c in report["unreviewed_claims"]]
        lines += ["", "## Source availability",
                  f"- Wikipedia/Wikidata: {report['sources_used'].get('wikipedia')}"]
        for name, info in (report["sources_used"].get("providers") or {}).items():
            lines.append(f"- {info.get('source', name)}: {info.get('records')} record(s)")
        for name, reason in (report["sources_used"].get("unavailable") or {}).items():
            lines.append(f"- {name}: UNAVAILABLE ({reason})")
        lines += ["", "> Human review is still required: this report proves sources "
                      "exist and are attributed — it cannot prove a source is true.", ""]
        return "\n".join(lines)


def _record_line(record: dict) -> str:
    """One factual line about a provider record, using the record's own words."""
    title = str(record.get("title") or "").strip()
    if not title:
        return ""
    bits = []
    if record.get("date"):
        bits.append(str(record["date"]))
    if record.get("authors"):
        bits.append(", ".join(record["authors"][:3]))
    if record.get("collection"):
        bits.append(str(record["collection"]))
    detail = "; ".join(b for b in bits if b)
    label = {"scholarly_work": "Scholarly work",
             "published_article": "Published article",
             "digitised_record": "Digitised record",
             "museum_record": "Museum record",
             "museum_object": "Museum object"}.get(record.get("record_type", ""),
                                                   "Record")
    return f"{label}: {title}" + (f" ({detail})" if detail else "") + "."


def _unique_sources(facts: list[dict]) -> list[dict]:
    seen, out = set(), []
    for fact in facts:
        source = fact.get("source") or {}
        key = (source.get("title"), source.get("url"))
        if key in seen or not (source.get("title") or source.get("url")):
            continue
        seen.add(key)
        out.append({"title": source.get("title", ""), "url": source.get("url"),
                    "no_public_url": bool(source.get("no_public_url"))
                    or not source.get("url")})
    return out


def _describe_sources(provenance: dict) -> str:
    parts = []
    wiki = provenance.get("wikipedia") or {}
    if wiki.get("facts"):
        parts.append(f"Wikipedia/Wikidata ({wiki['facts']})")
    for name, info in (provenance.get("providers") or {}).items():
        parts.append(f"{name} ({info.get('records')})")
    if provenance.get("manual_sources"):
        parts.append(f"manual sources ({provenance['manual_sources']})")
    return ", ".join(parts) or "no sources"
