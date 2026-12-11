"""Timeline Agent.

Role: order dated claims chronologically, and report contradictions instead
of silently picking a winner. Two claims that date the same subject to
different years become a DEBATED gate — a human resolves it, the agent does
not guess.

Dates are extracted only from the claim text itself (no invented dates):
explicit years ("1889"), BCE years ("3400 BCE"), and "c."/"ca." circa
markers. A claim with no date is not on the timeline; that is not an error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.orchestrator.agents.base import Agent

YEAR = re.compile(r"\b(?:c\.\s*|ca\.\s*)?(\d{3,4})\s*(BCE|BC|CE|AD)\b"
                  r"|\b(?:c\.\s*|ca\.\s*)?(\d{4})\b")

# Words that make two claims "about the same subject" for conflict purposes.
SUBJECT_STOP = set("""the and for with from into that this were was have has
had been being after before during about which their they there than then
when where what who whom whose also only more most less many much very
into over under between across through around near both each other some
such same first last early late new old""".split())


@dataclass
class Dated:
    claim_id: str
    year: int  # signed: BCE is negative
    era: str
    text: str


def extract_year(text: str) -> tuple[int, str] | None:
    """Return (signed year, era label) for the first dated expression."""
    match = YEAR.search(text or "")
    if not match:
        return None
    if match.group(1):
        year = int(match.group(1))
        era = (match.group(2) or "").upper()
        return (-year, "BCE") if era in ("BC", "BCE") else (year, "CE")
    return int(match.group(3)), "CE"


def _subject_words(text: str) -> set[str]:
    words = re.findall(r"[a-z']+", (text or "").lower())
    return {w for w in words if len(w) > 4 and w not in SUBJECT_STOP}


def find_conflicts(dated: list[Dated]) -> list[dict]:
    """Claims that share a subject but disagree in year by >5 years."""
    conflicts = []
    for i, left in enumerate(dated):
        for right in dated[i + 1:]:
            shared = _subject_words(left.text) & _subject_words(right.text)
            if len(shared) < 2:
                continue
            if abs(left.year - right.year) <= 5:
                continue
            conflicts.append({
                "claims": [left.claim_id, right.claim_id],
                "years": [left.year, right.year],
                "shared_terms": sorted(shared),
                "reason": (f"claims share subject terms {sorted(shared)} but "
                           f"date it {left.year} vs {right.year}"),
            })
    return conflicts


class TimelineAgent(Agent):
    name = "timeline_agent"
    role = "Timeline Agent"
    stages = ("timeline",)

    def run_timeline(self, task, context):
        ledger = self.adapter("ledger")(context)
        dated: list[Dated] = []
        undated = 0
        for claim in ledger.claims:
            if claim["status"] in ("withdrawn", "rejected"):
                continue
            found = extract_year(claim["text"])
            if not found:
                undated += 1
                continue
            dated.append(Dated(claim["id"], found[0], found[1], claim["text"]))
        dated.sort(key=lambda d: d.year)
        timeline = [{"claim_id": d.claim_id, "year": d.year, "era": d.era,
                     "label": f"{abs(d.year) if d.year > 0 else abs(d.year)} {d.era}",
                     "text": d.text} for d in dated]
        conflicts = find_conflicts(dated)
        warnings = []
        if conflicts:
            # Do not resolve silently: escalate every conflict to a gate.
            for conflict in conflicts:
                for claim_id in conflict["claims"]:
                    claim = ledger.get(claim_id)
                    if claim and claim["tier"] == "KNOWN":
                        claim["tier"] = "DEBATED"
                        claim["gated"] = True
                        claim["status"] = "needs_review"
                        claim["history"].append({
                            "event": "tier_raised", "at": claim["history"][-1]["at"],
                            "reason": conflict["reason"]})
                    ledger.mark_used(claim_id, "timeline_conflict")
            ledger.save()
            warnings.append(f"{len(conflicts)} timeline conflict(s) escalated to "
                            "DEBATED gates for human review")
        summary = (f"{len(timeline)} dated claim(s) ordered, {undated} undated, "
                   f"{len(conflicts)} conflict(s)")
        outputs = {"timeline": timeline, "conflicts": conflicts,
                   "undated": undated}
        if ledger.open_gates():
            return self.needs_human(
                task, "timeline_gate",
                f"{len(ledger.open_gates())} gated claim(s) await a human "
                "decision before the script can be written.",
                hint="faceless deepscan approve --project <id> --claim <id> "
                     "--decision approve|reject|needs_more_evidence",
                warnings=warnings)
        return self.result(task, summary=summary, outputs=outputs,
                           warnings=warnings, next_stage="script")
