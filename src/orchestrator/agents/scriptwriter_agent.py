"""Documentary Scriptwriter.

Role: write the documentary from the verified evidence using the existing
script builders (`src/script.py::build_narrative_script` /
`build_history_*_script`), then split it into scenes.

Guardrails:
- Every factual line in the narration must be traceable to a ledger claim.
  The builder produces `facts_used` (text + source); those become claims and
  are matched against the script's sentences.
- Framing sentences (bridges, curiosity loops, the CTA) assert nothing and
  are recorded as `screenplay`, not as facts.
- Unmatched concrete sentences (dates/numbers/assertive verbs) are sent to
  the Evidence agent for adjudication. A rejected one is a hard failure —
  the scriptwriter cannot sneak in an invented fact.
"""

from __future__ import annotations

import re

from src.orchestrator.agents.base import Agent
from src.orchestrator.agents.evidence_agent import has_concrete_assertion

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_SPLIT.split(text or "") if s.strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


def fact_in_sentence(fact: str, sentence: str) -> bool:
    """True when the sentence carries the claim text verbatim (allowing
    leading framing and trailing questions)."""
    fact_n, sent_n = _norm(fact), _norm(sentence)
    if not fact_n:
        return False
    if fact_n in sent_n:
        return True
    # Long facts may be truncated by builders; require a distinctive prefix.
    words = fact_n.split()
    if len(words) >= 8:
        head = " ".join(words[:8])
        return head in sent_n
    return False


class ScriptwriterAgent(Agent):
    name = "scriptwriter_agent"
    role = "Documentary Scriptwriter"
    stages = ("script",)

    def run_script(self, task, context):
        build = self.adapter("build_script")
        ledger = self.adapter("ledger")(context)
        evidence_agent = getattr(self.adapters, "evidence_agent", None)
        entry = build(context)
        script = entry.get("script") or {}
        if not script.get("text"):
            return self.failure(task, "empty_script",
                                "the script builder returned no narration")
        if script.get("needs_research"):
            return self.needs_human(
                task, "script_needs_research",
                "The builder could not write from verified facts; the draft is "
                "a research notice, not publishable narration.",
                hint="Gather more sourced facts, then resume from the research "
                     "stage.")
        fmt = script.get("format", "long")
        scenes = self._scenes(script)
        claims_proposed = []
        framing = []
        section_of = {}
        for scene_index, scene in enumerate(scenes, start=1):
            for sentence in sentences(scene["text"]):
                section_of.setdefault(sentence, f"scene-{scene_index}")
        for scene_index, scene in enumerate(scenes, start=1):
            for sentence in sentences(scene["text"]):
                key = f"script:scene{scene_index}"
                matched = False
                for fact in script.get("facts_used") or []:
                    if fact_in_sentence(str(fact.get("fact", "")), sentence):
                        claim = self._claim_for_fact(ledger, fact)
                        if claim:
                            ledger.mark_used(claim["id"], key)
                        matched = True
                        break
                if matched:
                    continue
                if not has_concrete_assertion(sentence):
                    # Framing/curiosity-loop/CTA text asserts nothing, so it
                    # is NOT a claim and must not inflate the KNOWN count.
                    framing.append({"text": sentence,
                                    "scene": f"scene-{scene_index}",
                                    "kind": "screenplay framing"})
                    continue
                claims_proposed.append({
                    "text": sentence, "section": f"scene-{scene_index}",
                    "source": None})
        if claims_proposed:
            if evidence_agent is None:
                return self.failure(
                    task, "no_evidence_agent",
                    "the script contains assertive sentences that are not in the "
                    "evidence ledger, and no evidence agent is bound to review them")
            review = evidence_agent.review_script_claims(claims_proposed, ledger)
            if review["rejected"]:
                for rejection in review["rejected"]:
                    ledger.add_claim(
                        text=rejection["text"], tier="UNKNOWN", source=None,
                        section=rejection.get("section", "script"),
                        verification="unverified")
                ledger.save()
                return self.failure(
                    task, "unsourced_script_claims",
                    "the script asserts facts that are not backed by evidence: "
                    + "; ".join(r["text"][:90] for r in review["rejected"][:3]),
                    hint="Rewrite the offending lines from verified facts, or add "
                         "sources for them, then resume from the script stage.")
        ledger.save()
        outputs = {
            "script": script,
            "scenes": scenes,
            "framing_lines": framing,
            "format": fmt,
            "style": script.get("style", ""),
            "claims": [{"id": c["id"], "text": c["text"], "tier": c["tier"]}
                       for c in ledger.claims],
        }
        return self.result(
            task, summary=(f"{fmt} script, {len(scenes)} scene(s), "
                           f"{script.get('word_count', 0)} words; every factual "
                           f"line traced to a ledger claim "
                           f"({len(framing)} framing line(s) assert no facts)"),
            outputs=outputs, next_stage="creative")

    @staticmethod
    def _claim_for_fact(ledger, fact: dict) -> dict | None:
        fact_text, fact_source = fact.get("fact", ""), fact.get("source") or {}
        for claim in ledger.claims:
            if _norm(claim["text"]) != _norm(str(fact_text)):
                continue
            source = claim.get("source") or {}
            if (source.get("title") == fact_source.get("title")
                    and source.get("url") == fact_source.get("url")):
                return claim
        return None

    @staticmethod
    def _scenes(script: dict) -> list[dict]:
        sections = script.get("sections") or []
        if sections:
            return [{"index": i, "title": s.get("title", f"Scene {i}"),
                     "text": s.get("text", ""), "tier": s.get("tier", "KNOWN")}
                    for i, s in enumerate(sections, start=1)]
        # Shorts built without sections: chunk the narration into beats.
        chunks = sentences(script.get("text", ""))
        group, scenes, index = [], [], 1
        for sentence in chunks:
            group.append(sentence)
            if len(group) >= 2:
                scenes.append({"index": index,
                               "title": f"Beat {index}",
                               "text": " ".join(group), "tier": "KNOWN"})
                group, index = [], index + 1
        if group:
            scenes.append({"index": index, "title": f"Beat {index}",
                           "text": " ".join(group), "tier": "KNOWN"})
        return scenes
