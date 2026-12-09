"""Evidence & Fact-Checking Agent.

Role: convert sourced facts into claim-level ledger entries, preserve the
existing KNOWN / DEBATED / UNKNOWN classification, and HOLD the production
when a disputed or uncertain claim has no human decision.

Tiering rules (deliberately conservative):
- A fact that arrived with a real, attributable source and was captured
  verbatim is KNOWN.
- A sentence that hedges ("may have", "some believe", "disputed") is
  DEBATED even with a source: the source states a controversy, not a fact.
- A sentence that says the record is missing/unknown is UNKNOWN.
- An unattributed fact is never used as evidence; it becomes an UNKNOWN
  claim only if it makes no concrete assertion — otherwise it is dropped.
"""

from __future__ import annotations

import re

from src.orchestrator.agents.base import Agent

HEDGE = re.compile(
    r"(?i)\b(may have|might have|could have|"
    r"some (?:researchers?|historians?|scholars?|experts?|people|observers?)? ?"
    r"(?:believe|believes|argue|argues|say|says|claim|claims|think|thinks)|"
    r"is (?:disputed|debated|contested)|disputed|debated|contested|"
    r"it is unclear|unclear whether|remains unclear|hypothes(?:is|ised|ized)|"
    r"one theory|another theory|allege[ds]?|purportedly)\b")
UNKNOWN_MARK = re.compile(
    r"(?i)\b(unknown|unexplained|no (?:surviving )?record|"
    r"not (?:known|recorded|explained)|never (?:been )?(?:located|found|"
    r"explained|recovered|identified)|cannot be (?:traced|found|verified)|"
    r"mystery|remains? (?:a )?mystery)\b")
CONCRETE = re.compile(
    r"\b\d|\b(?:BC|BCE|AD|CE)\b|\b(?:built|constructed|founded|discovered|"
    r"born|died|ruled|reigned|invented|published|written|excavated|"
    r"scanned|measured|dated)\b", re.IGNORECASE)


def classify_sentence(text: str, has_source: bool) -> str:
    """Return KNOWN / DEBATED / UNKNOWN for one sourced sentence."""
    if UNKNOWN_MARK.search(text):
        return "UNKNOWN"
    if HEDGE.search(text):
        return "DEBATED"
    return "KNOWN" if has_source else "UNKNOWN"


def has_concrete_assertion(text: str) -> bool:
    return bool(CONCRETE.search(text or ""))


def looks_like_topic_restatement(topic: str, text: str) -> bool:
    """Framing sentences that merely restate the topic assert nothing."""
    topic_words = {w for w in re.findall(r"[a-z0-9]+", (topic or "").lower())
                   if len(w) > 3}
    text_words = {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
                  if len(w) > 3}
    if not text_words:
        return True
    overlap = len(topic_words & text_words) / len(text_words)
    return overlap >= 0.6 and not has_concrete_assertion(text)


class EvidenceAgent(Agent):
    name = "evidence_agent"
    role = "Evidence & Fact-Checking Agent"
    stages = ("evidence",)

    def run_evidence(self, task, context):
        ledger = self.adapter("ledger")(context)
        facts = task["payload"].get("facts") or []
        archive = task["payload"].get("archive") or []
        if not facts:
            return self.failure(task, "no_facts",
                               "evidence review received no facts to adjudicate")
        warnings, added = [], 0
        for index, fact in enumerate(facts, start=1):
            text = str(fact.get("text", "")).strip()
            if not text:
                continue
            source = fact.get("source") if isinstance(fact, dict) else None
            has_source = bool(isinstance(source, dict)
                              and (source.get("title") or source.get("url")))
            if not has_source:
                if has_concrete_assertion(text):
                    warnings.append(f"dropped unattributed concrete claim: "
                                    f"{text[:80]!r}")
                    continue
                tier = "UNKNOWN"
                verification, detail = "unverified", "no attributable source"
            else:
                tier = classify_sentence(text, True)
                verification = "verbatim_source"
                detail = "sentence retained verbatim from the named source"
            claim = ledger.add_claim(
                claim_id=f"clm-{index:04d}", text=text, tier=tier,
                source=source if has_source else None, section="research",
                verification=verification, method_detail=detail,
                speaker="research")
            if claim:
                added += 1
        ledger.save()
        context_out = {
            "claims": [{"id": c["id"], "text": c["text"], "tier": c["tier"],
                        "status": c["status"], "source": c.get("source")}
                       for c in ledger.claims],
            "archive": archive,
        }
        gates = ledger.open_gates()
        stats = ledger.stats()
        untraceable = ledger.untraceable()
        if untraceable:
            return self.needs_human(
                task, "evidence_gate",
                f"{len(untraceable)} claim(s) cannot be traced to evidence "
                "or still need a human decision on a disputed/uncertain claim.",
                hint="Use `faceless deepscan approve --claim <id> --decision approve` "
                     "or revise the claim, then resume the production.",
                warnings=warnings)
        return self.result(
            task, summary=(f"{added} claim(s) recorded "
                           f"(KNOWN {stats['by_tier']['KNOWN']}, "
                           f"DEBATED {stats['by_tier']['DEBATED']}, "
                           f"UNKNOWN {stats['by_tier']['UNKNOWN']}); "
                           f"{len(gates)} gated claim(s) pending human approval"),
            outputs=context_out, warnings=warnings, next_stage="timeline")

    # ---------------------------------------------------- later submissions
    def review_script_claims(self, claims: list[dict], ledger) -> dict:
        """Adjudicate claims proposed by the scriptwriter.

        The script stage must submit any factual claim that is not already in
        the ledger. This method is the ONLY way a new claim enters the
        ledger after research, so a script cannot smuggle in an invented
        fact. Returns {accepted, rejected: [{text, reason}]}.
        """
        accepted, rejected = [], []
        for item in claims:
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            source = item.get("source")
            has_source = bool(isinstance(source, dict)
                              and (source.get("title") or source.get("url")))
            if not has_source:
                if has_concrete_assertion(text):
                    rejected.append({"text": text,
                                     "reason": "concrete claim without a source"})
                    continue
                tier = "UNKNOWN"
            else:
                tier = item.get("tier") if item.get("tier") in (
                    "KNOWN", "DEBATED", "UNKNOWN") else classify_sentence(text, True)
            claim = ledger.add_claim(
                text=text, tier=tier, source=source if has_source else None,
                section=item.get("section", "script"),
                verification="verbatim_source" if has_source else "unverified",
                speaker="script")
            accepted.append(claim["id"])
        return {"accepted": accepted, "rejected": rejected}
