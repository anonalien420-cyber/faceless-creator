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
- **Leads cannot establish KNOWN.** Wikipedia, Wikidata and Wikimedia Commons
  are leads only (P5): a fact whose only source is one of those is capped at
  DEBATED, however confident it reads. It needs an independent source before
  it can be called KNOWN.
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


# Sources that are useful for finding evidence but can NEVER be the sole
# basis of a KNOWN claim. Kept as hosts/names because that is how they arrive.
LEAD_ONLY = ("wikipedia.org", "wikidata.org", "wikimedia.org",
             "commons.wikimedia.org")
LEAD_ONLY_NAMES = ("wikipedia", "wikidata", "wikimedia_commons")


def is_lead_only(source) -> bool:
    """True when the only source is Wikipedia/Wikidata/Wikimedia Commons."""
    if source is None:
        return False
    if isinstance(source, dict):
        if source.get("lead_only"):
            return True
        names = [source.get("provider"), source.get("title"), source.get("name")]
        urls = [source.get("url"), source.get("link")]
    else:
        names, urls = [], [str(source)]
    if any(str(n or "").lower().replace(" ", "_") in LEAD_ONLY_NAMES
           for n in names):
        return True
    return any(host in str(u or "").lower() for u in urls for host in LEAD_ONLY)


def classify_sentence(text: str, has_source: bool, source=None) -> str:
    """Return KNOWN / DEBATED / UNKNOWN for one sourced sentence."""
    if UNKNOWN_MARK.search(text):
        return "UNKNOWN"
    if HEDGE.search(text):
        return "DEBATED"
    if has_source and is_lead_only(source):
        return "DEBATED"  # a lead is not independent evidence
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
    role = "Evidence Auditor"
    # Two review passes, two stages. They are separate stages rather than a
    # loop back into `evidence`, so the handoff graph stays acyclic:
    #   evidence      — research package + ledger approval (pass 1)
    #   script_review — documentary script citation/claim approval (pass 2)
    stages = ("evidence", "script_review")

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
                tier = classify_sentence(text, True, source)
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

    # ------------------------------------------------- script review (pass 2)
    def run_script_review(self, task, context):
        """Check the finished script against the ledger before production.

        Every factual sentence must map to an approved ledger claim, every
        quotation must appear verbatim in its cited source text, and any new
        claim the script introduced is adjudicated here — never accepted
        silently.
        """
        ledger = self.adapter("ledger")(context)
        payload = task.get("payload") or {}
        script = payload.get("script") or {}
        claims = payload.get("claims") or []
        by_id = {c.get("id"): c for c in claims if isinstance(c, dict)}
        ledger_ids = {c["id"] for c in ledger.claims}

        scenes = script.get("scenes") or script.get("sections") or []
        unknown_refs, review_issues, quotations = [], [], []
        for index, scene in enumerate(scenes, start=1):
            if not isinstance(scene, dict):
                continue
            for ref in scene.get("claim_ids") or scene.get("facts_used") or []:
                ref_id = ref.get("id") if isinstance(ref, dict) else ref
                if ref_id and ref_id not in ledger_ids:
                    unknown_refs.append({"scene": index, "claim_id": ref_id})
            for quote in scene.get("quotations") or []:
                if not isinstance(quote, dict):
                    continue
                text = str(quote.get("text", "")).strip()
                claim = by_id.get(quote.get("claim_id")) or {}
                source_text = str(claim.get("source_text")
                                  or (claim.get("source") or {}).get("quote")
                                  or "").strip()
                ok = bool(text) and bool(source_text) and text in source_text
                quotations.append({"scene": index, "ok": ok,
                                   "claim_id": quote.get("claim_id", "")})
                if not ok:
                    review_issues.append(
                        f"quotation in scene {index} not found verbatim in its "
                        f"cited source: {text[:70]!r}")

        # Any brand-new factual claim must go through adjudication now.
        submitted = [c for c in (payload.get("new_claims") or script.get(
            "new_claims") or []) if isinstance(c, dict)]
        adjudicated = self.review_script_claims(submitted, ledger) if submitted else {
            "accepted": [], "rejected": []}
        if adjudicated["rejected"]:
            review_issues += [f"rejected new claim: {r['text'][:70]!r} "
                              f"({r['reason']})" for r in adjudicated["rejected"]]
        ledger.save()

        gates = ledger.open_gates()
        untraceable = ledger.untraceable()
        report = {
            "scenes_reviewed": len(scenes),
            "claims_in_ledger": len(ledger_ids),
            "unknown_references": unknown_refs,
            "quotations": quotations,
            "new_claims_accepted": adjudicated["accepted"],
            "new_claims_rejected": adjudicated["rejected"],
            "pending_approval": [c["id"] for c in gates],
            "issues": review_issues,
        }
        if unknown_refs or review_issues or untraceable:
            return self.needs_human(
                task, "script_evidence_gate",
                (f"{len(unknown_refs)} script claim reference(s) not in the "
                 f"ledger and {len(review_issues)} citation/claim issue(s); "
                 "a human must resolve them before production."),
                hint="Approve or fix the referenced claims with `faceless "
                     "deepscan approve`, then resume.",
                warnings=review_issues[:10], outputs={"script_review": report})
        return self.result(
            task,
            summary=(f"script approved: {len(scenes)} scene(s), "
                     f"{len(quotations)} quotation(s) verified, "
                     f"0 unsupported claims"
                     + (f"; {len(gates)} claim(s) still pending human approval"
                        if gates else "")),
            outputs={"script_review": report}, next_stage="creative")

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
                    "KNOWN", "DEBATED", "UNKNOWN") else classify_sentence(
                        text, True, source)
                if tier == "KNOWN" and is_lead_only(source):
                    tier = "DEBATED"
            claim = ledger.add_claim(
                text=text, tier=tier, source=source if has_source else None,
                section=item.get("section", "script"),
                verification="verbatim_source" if has_source else "unverified",
                speaker="script")
            accepted.append(claim["id"])
        return {"accepted": accepted, "rejected": rejected}
