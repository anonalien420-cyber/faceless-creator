"""Claim-level evidence ledger (the orchestrator's trust backbone).

The repo already carries sources per script and KNOWN / DEBATED / UNKNOWN
claim tiers (`src/script.py`, `src/qa.py::check_accuracy`,
`docs/content-policy.md`). This module lifts that material into a durable,
claim-level ledger without changing any of it:

- Every factual claim is one record with a stable id.
- A claim carries the SAME tier vocabulary (KNOWN / DEBATED / UNKNOWN) and
  the source dicts the pipeline already uses (`{title, url, no_public_url}`).
- A claim may reference several sources; each link records HOW it was
  established (verbatim source text, literal Wikidata statement, human
  approval, or unverified screenplay framing).
- Disputed (`DEBATED`) and uncertain (`UNKNOWN`) claims are `gated`: they
  cannot reach narration until a human records a decision.
- Claims are never deleted. A withdrawn claim gets status `withdrawn` with
  a reason, so the audit trail is preserved.
- The ledger renders to Markdown for the human reviewer and to a
  description-ready "Sources you can check" block (URLs never invented:
  a source without a URL is flagged, exactly like `src/qa.py`).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

TIERS = ("KNOWN", "DEBATED", "UNKNOWN")
# Tiers that require an explicit human decision before a claim may ship.
GATED_TIERS = ("DEBATED", "UNKNOWN")
STATUSES = ("proposed", "verified", "needs_review", "approved", "rejected",
            "withdrawn")
VERIFICATION_METHODS = (
    "verbatim_source",   # text quoted/derived verbatim from a named source
    "wikidata_literal",  # rendered from a literal Wikidata statement
    "human_review",      # a human approved this claim explicitly
    "screenplay",        # framing/narration only, no factual assertion
    "unverified",        # arrived without an attributable source
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_source(source: Any) -> dict:
    """Normalise one source to {title, url, no_public_url}.

    Mirrors src/models.Source.from_dict and src/qa._normalized_description_sources:
    a URL is never invented; a plain title is flagged no_public_url.
    """
    if isinstance(source, str):
        text = source.strip()
        if text.startswith("http"):
            return {"title": text, "url": text, "no_public_url": False}
        return {"title": text, "url": None, "no_public_url": True}
    if not isinstance(source, dict):
        raise ValueError(f"source must be a str or dict, got {type(source).__name__}")
    url = (source.get("url") or "").strip() or None
    return {
        "title": (source.get("title") or "").strip() or (url or ""),
        "url": url,
        "no_public_url": bool(source.get("no_public_url")) or url is None,
    }


class EvidenceLedger:
    """Durable, claim-level ledger for one project."""

    def __init__(self, path: str, load: bool = True):
        self.path = path
        self.claims: list[dict] = []
        self.sources: dict[str, dict] = {}  # key -> source record
        if load:
            self._load()

    # ------------------------------------------------------- persistence
    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return  # a corrupt ledger must not crash the orchestrator
        self.claims = list(data.get("claims") or [])
        self.sources = dict(data.get("sources") or {})

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"claims": self.claims, "sources": self.sources,
                       "updated_at": _now()}, fh, indent=2)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ source
    @staticmethod
    def _source_key(source: dict) -> str:
        return f"{source.get('title', '')}|{source.get('url') or ''}"

    def register_source(self, source: Any) -> dict:
        normalized = validate_source(source)
        if not normalized["title"] and not normalized["url"]:
            raise ValueError("cannot register a source with no title and no URL")
        key = self._source_key(normalized)
        record = self.sources.get(key)
        if record is None:
            record = {**normalized, "first_seen": _now(), "uses": 0}
            self.sources[key] = record
        record["uses"] = int(record.get("uses", 0)) + 1
        return record

    # ------------------------------------------------------------- claim
    def add_claim(self, *, text: str, tier: str, source: Any | None = None,
                  section: str = "", verification: str = "unverified",
                  method_detail: str = "", claim_id: str = "",
                  speaker: str = "narration") -> dict:
        """Add one claim. Idempotent by claim_id (re-runs update in place)."""
        text = (text or "").strip()
        if not text:
            raise ValueError("a claim needs non-empty text")
        if tier not in TIERS:
            raise ValueError(f"tier {tier!r} not in {TIERS} "
                             "(KNOWN/DEBATED/UNKNOWN are preserved as-is)")
        if verification not in VERIFICATION_METHODS:
            raise ValueError(f"unknown verification method {verification!r}")
        existing = self.get(claim_id) if claim_id else None
        if existing is not None:
            return existing
        source_record = None
        if source:
            try:
                source_record = self.register_source(source)
            except ValueError:
                source_record = None
        has_source = bool(source_record and underivable(source_record) is False)
        status = self._initial_status(tier, verification, has_source)
        claim = {
            "id": claim_id or f"clm-{len(self.claims) + 1:04d}",
            "text": text,
            "tier": tier,
            "section": section,
            "speaker": speaker,
            "verification": verification,
            "method_detail": method_detail,
            "source": ({"title": source_record["title"], "url": source_record["url"],
                        "no_public_url": source_record["no_public_url"]}
                       if source_record else None),
            "status": status,
            "gated": tier in GATED_TIERS,
            "decision": None,
            "history": [{"event": "added", "at": _now(), "status": status}],
            "uses": [],
            "created_at": _now(),
        }
        self.claims.append(claim)
        return claim

    @staticmethod
    def _initial_status(tier: str, verification: str, has_source: bool) -> str:
        if tier == "KNOWN" and verification in ("verbatim_source", "wikidata_literal") \
                and has_source:
            return "verified"
        if tier == "KNOWN":
            return "needs_review"
        return "needs_review"

    # -------------------------------------------------------------- read
    def get(self, claim_id: str) -> dict | None:
        for claim in self.claims:
            if claim["id"] == claim_id:
                return claim
        return None

    def by_tier(self, tier: str) -> list[dict]:
        return [c for c in self.claims if c["tier"] == tier]

    def open_gates(self) -> list[dict]:
        """Gated (disputed/uncertain) claims with no human decision yet."""
        return [c for c in self.claims
                if c["gated"] and c["status"] not in ("approved", "rejected", "withdrawn")]

    def untraceable(self) -> list[dict]:
        """Claims that would ship as fact without a real source.

        A KNOWN claim with no source, or a gated claim that was never
        decided, cannot pass the accuracy gate. This is what makes
        "every factual claim must have traceable evidence" enforceable.
        """
        bad = []
        for claim in self.claims:
            if claim["status"] == "withdrawn":
                continue
            if claim["tier"] == "KNOWN":
                if claim["verification"] == "screenplay":
                    continue  # framing, asserts no fact
                source = claim.get("source") or {}
                if not source or not (source.get("title") or source.get("url")):
                    bad.append(claim)
            elif claim["gated"] and claim["status"] != "approved":
                bad.append(claim)
        return bad

    def stats(self) -> dict:
        counts = {tier: 0 for tier in TIERS}
        for claim in self.claims:
            counts[claim["tier"]] += 1
        return {
            "total": len(self.claims),
            "by_tier": counts,
            "verified": sum(1 for c in self.claims if c["status"] == "verified"),
            "approved": sum(1 for c in self.claims if c["status"] == "approved"),
            "rejected": sum(1 for c in self.claims if c["status"] == "rejected"),
            "withdrawn": sum(1 for c in self.claims if c["status"] == "withdrawn"),
            "pending_approval": len(self.open_gates()),
            "untraceable": len(self.untraceable()),
            "sources": len(self.sources),
        }

    # ---------------------------------------------------------- decisions
    def decide(self, claim_id: str, decision: str, *, by: str = "human",
               note: str = "") -> dict:
        """Record a human decision for a gated claim. Never overrides
        silently: an unknown claim id raises rather than inventing one."""
        if decision not in ("approved", "rejected", "needs_more_evidence"):
            raise ValueError(f"decision {decision!r} is not a valid decision")
        claim = self.get(claim_id)
        if claim is None:
            raise KeyError(f"no claim {claim_id!r} in the ledger")
        if not claim["gated"]:
            raise ValueError(
                f"claim {claim_id} is {claim['tier']} and not gated; "
                "only disputed/uncertain claims need a human decision")
        claim["status"] = ("approved" if decision == "approved" else
                           "rejected" if decision == "rejected" else "needs_review")
        claim["decision"] = {"decision": decision, "by": by, "note": note,
                             "at": _now()}
        claim["history"].append({"event": "decision", "decision": decision,
                                 "by": by, "at": _now(), "status": claim["status"]})
        return claim

    def withdraw(self, claim_id: str, reason: str) -> dict:
        claim = self.get(claim_id)
        if claim is None:
            raise KeyError(f"no claim {claim_id!r} in the ledger")
        claim["status"] = "withdrawn"
        claim["history"].append({"event": "withdrawn", "reason": reason, "at": _now()})
        return claim

    def mark_used(self, claim_id: str, where: str) -> None:
        claim = self.get(claim_id)
        if claim is None:
            return
        if where not in claim["uses"]:
            claim["uses"].append(where)

    # ------------------------------------------------------------- render
    def render_markdown(self) -> str:
        stats = self.stats()
        lines = ["# Evidence ledger", "",
                 f"Claims: {stats['total']} · sources: {stats['sources']} · "
                 f"pending human approval: {stats['pending_approval']} · "
                 f"untraceable: {stats['untraceable']}", "",
                 "KNOWN / DEBATED / UNKNOWN are the channel's existing claim "
                 "tiers, preserved exactly. Disputed (DEBATED) and uncertain "
                 "(UNKNOWN) claims require a human decision before narration.",
                 ""]
        if stats["untraceable"]:
            lines += ["## Blocking claims (no traceable evidence / undecided)", ""]
            for claim in self.untraceable():
                lines.append(f"- `{claim['id']}` [{claim['tier']}] {claim['text']}")
            lines.append("")
        for tier in TIERS:
            claims = self.by_tier(tier)
            lines += [f"## {tier} ({len(claims)})", ""]
            if not claims:
                lines.append("_none_")
                lines.append("")
                continue
            for claim in claims:
                src = claim.get("source") or {}
                if src.get("url"):
                    src_text = f"[{src.get('title') or src['url']}]({src['url']})"
                elif src.get("title"):
                    src_text = f"{src['title']} (no public URL — see review queue)"
                else:
                    src_text = "**NO SOURCE**"
                decided = ""
                if claim.get("decision"):
                    decided = (f" — human: {claim['decision']['decision']}"
                               f"{(' (' + claim['decision']['note'] + ')') if claim['decision'].get('note') else ''}")
                lines.append(f"- `{claim['id']}` [{claim['status']}{decided}] "
                             f"{claim['text']}")
                lines.append(f"  - source: {src_text} · method: {claim['verification']}")
                if claim.get("section"):
                    lines.append(f"  - section: {claim['section']}")
            lines.append("")
        return "\n".join(lines)

    def description_sources(self) -> list[dict]:
        """Sources for the video description, in order of first use.

        Only real sources reach viewers; a source with no URL is flagged
        explicitly, exactly like src/qa.py::_normalized_description_sources.
        """
        seen, out = set(), []
        for claim in self.claims:
            if claim["status"] in ("withdrawn", "rejected"):
                continue
            source = claim.get("source") or {}
            if not (source.get("title") or source.get("url")):
                continue
            key = (source.get("title"), source.get("url"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"title": source.get("title") or source.get("url"),
                        "url": source.get("url"),
                        "no_public_url": bool(source.get("no_public_url"))
                        or not source.get("url")})
        return out


def underivable(source: dict) -> bool:
    """True when a source record can never back a claim (no title AND no URL)."""
    return not (source.get("title") or source.get("url"))
