"""Narration Agent.

Role: synthesize narration with the channel's LOCKED voice (Kokoro
bm_george, speed 0.9) through the existing `src/narrate.py` entry point, keep
the transcript beside the audio, and run the pronunciation check.

The locked voice is not negotiable here: if Kokoro cannot load, the adapter
raises CapabilityMissing and the stage becomes `needs_human`. It never
silently ships a different voice (`src/narrate.py` already refuses to fall
back for the local tier; this agent refuses to pretend otherwise).

Pronunciation check: flagged terms are reported with the exact respelling
that can be added to the narration overrides, and every transcript is
written for the human reviewer. An unresolved flag blocks the video from
automatic approval (it is a `needs_review` warning, not a fabricated pass).
"""

from __future__ import annotations

import json
import os
import re

from src.orchestrator.agents.base import Agent

ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
FOREIGN_HINTS = re.compile(r"(?i)\b(crème|déjà|naïve|Göbekli|Çatalhöyük|Würm|"
                         r"Sacsayhuamán|Teotihuacán|Pumapunku)\b")
INITIALISM_UNSAFE = {"II", "III", "IV", "IX", "XI", "XII", "XX"}


def pronunciation_flags(text: str, overrides: dict | None = None) -> list[dict]:
    """Deterministic pronunciation pre-flight.

    Flags acronyms/initialisms (letter-by-letter vs word pronunciation),
    diacritics, and any term in the caller's override list. Returns
    [{term, suggestion, reason}]. Pure, offline, no audio needed.
    """
    overrides = overrides or {}
    flags: dict[str, dict] = {}
    for match in ACRONYM.findall(text or ""):
        if match in overrides or match in INITIALISM_UNSAFE:
            continue
        # A known word-looking acronym ("NASA") may need a hint anyway;
        # the reviewer decides, so it is always surfaced.
        letters = " ".join(match)
        flags.setdefault(match, {
            "term": match, "suggestion": letters.lower(),
            "reason": "initialism — confirm letter-by-letter or word reading"})
    for match in FOREIGN_HINTS.findall(text or ""):
        if match in overrides:
            continue
        flags.setdefault(match, {
            "term": match, "suggestion": "",
            "reason": "diacritics/loanword — verify the synth reading"})
    for term, suggestion in overrides.items():
        if term and term in (text or ""):
            flags.setdefault(term, {"term": term, "suggestion": suggestion,
                                    "reason": "narrator override applied"})
    return list(flags.values())


class NarrationAgent(Agent):
    name = "narration_agent"
    role = "Narration Agent"
    stages = ("narration",)

    def run_narration(self, task, context):
        script = task["payload"].get("script") or {}
        text = script.get("text", "")
        if not text.strip():
            return self.failure(task, "no_text", "narration needs the script text")
        narrate = self.adapter("narrate")
        result = narrate(script, context) or {}
        audio = result.get("audio", "")
        if not audio or not os.path.exists(audio):
            return self.failure(
                task, "no_audio",
                "narration produced no audio file (locked voice unavailable?)",
                hint=result.get("error") or "install kokoro + soundfile")
        config = context.get("config") or {}
        overrides = config.get("pronunciation_overrides") or {}
        flags = pronunciation_flags(text, overrides)
        transcript_path = ""
        transcript_dir = self.adapters.transcripts_dir(context) if self.adapters else ""
        if transcript_dir:
            os.makedirs(transcript_dir, exist_ok=True)
            transcript_path = os.path.join(transcript_dir, "narration.txt")
            with open(transcript_path, "w", encoding="utf-8") as fh:
                fh.write(text)
            report_path = os.path.join(transcript_dir, "pronunciation.json")
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump({"flags": flags, "voice": result.get("voice", ""),
                           "engine": result.get("used", "")}, fh, indent=2)
        warnings = [f"pronunciation review: {flag['term']} ({flag['reason']})"
                    for flag in flags]
        outputs = {"narration": {
            "audio": audio,
            "word_count": len(text.split()),
            "voice": result.get("voice", ""),
            "engine": result.get("used", ""),
            "timings": result.get("timings", ""),
            "transcript": transcript_path,
            "pronunciation_flags": flags,
        }}
        summary = (f"narrated with {result.get('used') or result.get('voice')}"
                   f" — {len(text.split())} words, {len(flags)} pronunciation "
                   "flag(s) for review")
        return self.result(task, summary=summary, outputs=outputs,
                           artifacts=[audio], warnings=warnings,
                           next_stage="edit_sound")
