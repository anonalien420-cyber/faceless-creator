"""Archive & Source Agent.

Role: register every source ONCE with provenance (who recorded it, when it
was accessed, what it supports) so the ledger's links are auditable and a
URL is never invented. It re-uses `src/models.Source` normalisation rules
via the ledger's `validate_source`.
"""

from __future__ import annotations

import re

from src.orchestrator.agents.base import Agent
from src.orchestrator.contracts import utc_now
from src.orchestrator.ledger import validate_source

PLACEHOLDER_MARKERS = ("do not publish", "placeholder", "to cite before publishing")


def _is_placeholder(title: str) -> bool:
    lowered = (title or "").lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _archive_key(source: dict) -> str:
    return f"{source.get('title', '')}|{source.get('url') or ''}"


class ArchiveAgent(Agent):
    name = "archive_agent"
    role = "Archive & Source Agent"
    stages = ("archive",)

    def run_archive(self, task, context):
        facts = task["payload"].get("facts") or []
        declared = task["payload"].get("sources") or []
        archive: dict[str, dict] = {}
        warnings = []

        def register(source, origin: str) -> dict | None:
            if not source:
                return None
            try:
                normalized = validate_source(source)
            except ValueError as exc:
                warnings.append(f"skipped malformed source ({exc})")
                return None
            if not (normalized["title"] or normalized["url"]):
                warnings.append("skipped source with no title and no URL")
                return None
            if _is_placeholder(normalized["title"]):
                warnings.append(f"refused placeholder source: "
                                f"{normalized['title'][:60]!r}")
                return None
            if normalized["url"] and not re.match(r"^https?://\S+\.\S+", normalized["url"]):
                warnings.append(f"refused malformed URL {normalized['url']!r}")
                return None
            key = _archive_key(normalized)
            entry = archive.get(key)
            if entry is None:
                entry = {**normalized, "origins": [], "first_seen": utc_now(),
                         "supports": 0}
                archive[key] = entry
            if origin not in entry["origins"]:
                entry["origins"].append(origin)
            return entry

        for source in declared:
            register(source, "research")
        for index, fact in enumerate(facts):
            entry = register(fact.get("source") if isinstance(fact, dict) else None,
                             f"fact:{index}")
            if entry is not None and isinstance(fact, dict):
                text = str(fact.get("text", ""))[:160]
                entry.setdefault("supports_samples", [])
                if text and text not in entry["supports_samples"]:
                    entry["supports_samples"].append(text)
                entry["supports"] += 1

        sources = sorted(archive.values(), key=lambda s: (-s["supports"], s["title"]))
        if not sources:
            return self.needs_human(
                task, "no_archivable_sources",
                "No real, attributable source survived archive review; the "
                "documentary has nothing verifiable to cite.",
                hint="Supply source records with titles/URLs, or re-run research "
                     "against a more specific topic.")
        with_url = sum(1 for s in sources if s.get("url"))
        summary = (f"{len(sources)} source(s) archived "
                   f"({with_url} with a public URL, {len(sources) - with_url} "
                   "flagged no-public-URL)")
        return self.result(
            task, summary=summary,
            outputs={"archive": sources},
            warnings=warnings,
            next_stage="evidence")
