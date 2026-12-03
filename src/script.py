"""Write ORIGINAL scripts: Shorts (30-60s) and long-form (8-12 min).

Originality rule (also in README.md): scripts are generated from an
original angle — hook, beats/sections, call to action — using only the
candidate's topic as a prompt. Never copy a source video's title, script,
or wording, never reuse copyrighted characters or music, and never
present a paraphrase of someone else's script as your own work.
If a candidate has no usable topic, it is skipped, not copied.

Shorts target: 120-180 words (roughly 45-60 seconds spoken).
Long-form target: 1200-1800 words (roughly 8-12 minutes spoken), with
chapters/sections. The long script's sections become YouTube chapters
in the upload description (timestamps computed from narration length
in run.py — chapters are section titles, not copied content).

Long-form history bodies are GROUNDED in the research (see
GROUNDED_MIN_FACTS / grounded_sections below): each chapter quotes one
verified, sourced fact verbatim and names its source, instead of
composing structural prose with the topic name dropped in. Facts come
from src.research.collect_research_facts (the page the topic is about,
plus the pages it links to) and are recorded on the script so QA can
check that the narration actually names them.

Hook styles (review.py can set review_preferred_hook_style in
config.yaml to the style winning videos share; script.py honours it
unless --hook-style is passed explicitly):
- statement: "Stop scrolling. If X has been stressing you out..."
- question:  "What if X is simpler than everyone says?"
- shock:     "Most people get X completely backwards."
- story:     "I used to get X wrong every single week."

History-mystery style (--style history_mystery, auto-detected when the
locked/first niche in config.yaml mentions history + mystery):
every script presents EVIDENCE first, then COMPETING THEORIES (each
labelled as a theory, never as proven fact), then WHAT IS STILL
UNEXPLAINED. It never presents a theory as proven fact, and it never
invents historical "facts": with research available, the concrete
claims are quoted from sourced research; without it, the template's
claims stay structural ("researchers found...", "one theory says...")
and the placeholder sources block the video. The script's `notes`
field carries the rule that every concrete claim must be checked
against a real source before publishing, with sources cited in
`sources`. The generator itself cites no invented source.

Shock, honestly (see README "Shock, honestly"): a history video
opens with a verified SHOCK HOOK — a genuinely surprising but TRUE
fact (scale, contrast, or twist) supplied with its source, labelled
KNOWN, and carried in the script's `shock_hook` field. The generator
cannot invent a shock fact: supply one per video via the candidate's
`shock_fact` + `shock_source` fields (or fill `shock_hook` in the
script JSON by hand). A shock claim without a source is DROPPED by
drop_unverified, and the QA gate then blocks the video — there is no
shocking claim without a source, ever. Curiosity loops close every
section with an open question the next section answers, and every
video ends with a cliffhanger / next-episode tease in addition to
the open viewer question. Shock comes from real scale, contrast,
and twists in verified facts — never from exaggeration, invented
numbers, or misleading framing.
"""

import argparse
import json
import os
import re

try:
    from src.config import load_config
except ImportError:
    from config import load_config

try:
    from src.research import key_facts
except ImportError:  # direct module import (tests, `python script.py`)
    from research import key_facts

STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "how",
    "why", "what", "best", "top", "you", "your", "with", "that", "this",
}

EXTRA_SENTENCES = [
    "That is it. Small, repeatable, and honest beats big, dramatic, and abandoned.",
    "Start tonight, while it is still fresh, and let the streak do the talking.",
    "If it feels boring, that is usually a sign it is working.",
    "One good week beats one perfect day, every time.",
]

# Distinct padding lines for long-form scripts. The old code repeated ONE
# sentence 20-30 times to hit the word target; these rotate so the filler
# is varied, and they are inserted BEFORE the CTA so the ending stays put.
LONG_PADDING = [
    "The point is not to do more, it is to do the same small thing often enough that it stops feeling like a decision.",
    "Most of the progress here is invisible day to day, which is exactly why people quit right before it starts to compound.",
    "If you only remember one idea, make it this: consistency beats intensity, and a rough plan you keep beats a perfect plan you drop.",
    "It is worth slowing down at this point, because the temptation is to add complexity right when simplicity is doing the work.",
    "Notice that none of this requires motivation on demand; it requires a setup that works on the days motivation does not show up.",
    "A bad week is not a verdict on the system, it is feedback about one friction point you can remove before the next week starts.",
    "The people who stick with this are rarely the most disciplined; they are the ones who made restarting cheap and drama-free.",
    "Keep the bar low enough that a tired version of you can still clear it, and raise it only once the habit runs on its own.",
    "What looks like a small choice today is really a vote for the kind of routine you want to be living a month from now.",
    "When in doubt, shrink the step rather than skip it, because a tiny rep keeps the chain alive where a skipped one breaks it.",
]

HISTORY_LONG_PADDING = [
    "It helps to separate what the record actually supports from what later retellings added, because the two are easy to confuse once a story becomes popular.",
    "Researchers who disagree about the conclusion often agree about the evidence; the argument is about what that evidence is allowed to mean.",
    "A useful discipline here is to ask what would change the answer, and whether anyone has actually gone looking for that test.",
    "New instruments do not settle old questions by themselves; they only narrow the range of answers the existing evidence can still support.",
    "When a detail survives every retelling unchanged, it is worth checking whether it was ever verified, or simply repeated until it felt true.",
    "The honest move when the trail goes cold is to say so plainly, and to leave the question open rather than dress up a guess as a finding.",
    "Context matters as much as the artifact: the same object can look ordinary or extraordinary depending on what else was found beside it.",
    "Every reconstruction carries the assumptions of the people who built it, so read it as a model to test, not a photograph of the past.",
    "What makes a mystery durable is not a lack of clues but an excess of explanations that each fit some of the clues and none of them fit all.",
    "If fresh evidence ever surfaces, the right response is to update the story in public, not to quietly leave an older, wrong version standing.",
]

# A second structural paragraph per long section, to raise the real content
# word count so less padding is needed. No concrete historical claims.
LONG_SECTION_EXTRA = {
    "The problem, honestly":
        "So before any tactic, name the real constraint: your actual week, with its "
        "actual energy and its actual interruptions. A system designed for that week "
        "will outlast one designed for an imaginary, freer version of your life.",
    "The mistake most people make":
        "The repair is unglamorous. Subtract before you add. Take the list of changes "
        "you were going to make and cross out all but the first, then give that one "
        "room to become automatic before you even think about the second.",
    "The simple system":
        "The reason this works is that it removes the need to decide. Once the action "
        "is tied to a time and a place you already pass through every day, starting "
        "stops being a negotiation and becomes a default.",
    "What it looks like in practice":
        "Judge the system by its restarts, not its streaks. A routine that survives a "
        "missed day and resumes the next morning is stronger than one that looks "
        "perfect for two weeks and then collapses for a month.",
    "Common traps":
        "All three traps share a root: treating the habit as a statement about who you "
        "are instead of a small thing you do. Keep it small and behavioral, and the "
        "traps lose most of their grip.",
    "Your 7-day plan":
        "At the end of the week, resist the urge to overhaul what worked. Keep the "
        "version that survived, change at most one thing, and let the next seven days "
        "build quietly on the first seven.",
}

HISTORY_SECTION_EXTRA = {
    "The mystery":
        "Part of what keeps {topic} alive as a question is that every new generation of "
        "researchers brings tools the last one did not have, and each pass reframes "
        "what counts as a clue without ever quite closing the case.",
    "What the evidence actually shows":
        "It is worth stating the limits of the record out loud: what was found, what "
        "was only reported secondhand, and what has never been found at all. Keeping "
        "those three categories apart is most of the work.",
    "Theory one":
        "The strength of this reading is its economy; it asks for the fewest unusual "
        "assumptions. Its weakness is the residue it leaves behind, the details it "
        "explains by shrugging rather than by evidence.",
    "Theory two":
        "The appeal of this reading is that it takes the awkward details seriously "
        "instead of explaining them away. The cost is that it asks for more, and "
        "extraordinary explanations need correspondingly strong support.",
    "What modern tech reveals":
        "The pattern across these tools is the same: they trade speculation for "
        "measurement wherever measurement is possible, and they are honest about the "
        "places where it still is not.",
    "What is still unexplained":
        "Naming the open questions precisely is itself progress, because a well-posed "
        "question tells the next researcher where to dig, while a vague sense of "
        "mystery tells them nothing.",
}


def _pad_to_target(body, cta, target, pool):
    """Pad the body toward the word target BEFORE appending the CTA, using
    rotating distinct lines, so the closing question/tease is never buried
    or trimmed off. Trims the body (never the CTA) if it is already long."""
    budget = max(0, target - len(cta.split()))
    if len(body.split()) > budget + 100:
        body = _trim_to_words(body, budget)
    i = 0
    while len(body.split()) < budget and i < len(pool) * 2:
        body = f"{body} {pool[i % len(pool)]}"
        i += 1
    return f"{body} {cta}"


def _fit_short(hook, beats, cta, target):
    """Fit a Short to ~target words while ALWAYS keeping the hook and the
    closing CTA/tease. Trims whole sentences from the longest beat instead
    of chopping the ending off. Returns (text, fitted_beats)."""
    target = max(120, target)
    beats = list(beats)

    def total():
        return len(" ".join([hook] + beats + [cta]).split())

    guard = 0
    while total() > target + 10 and guard < 200:
        guard += 1
        idx = max(range(len(beats)), key=lambda i: len(beats[i].split()))
        sents = _sentences(beats[idx])
        if len(sents) <= 1:
            break  # every beat is one sentence; keep the structure intact
        beats[idx] = " ".join(sents[:-1])
    return " ".join([hook] + beats + [cta]), beats


def topic_from_candidate(candidate):
    topic = (candidate.get("topic") or "").strip()
    if topic:
        return topic
    title = candidate.get("title", "")
    words = [w for w in re.findall(r"[a-zA-Z']+", title.lower()) if w not in STOPWORDS]
    return " ".join(words[:4]) or "this topic"


def hook_for(style, topic):
    styles = {
        "statement": (
            f"Stop scrolling. If {topic} has been stressing you out, "
            "this is the one habit that actually changes it."),
        "question": (
            f"What if {topic} is simpler than everyone makes it sound? "
            "Here is the version that actually works in real life."),
        "shock": (
            f"Most people get {topic} completely backwards, and that one "
            "mistake is why they keep starting over."),
        "story": (
            f"I used to get {topic} wrong every single week, until I stopped "
            "trying to fix everything at once."),
    }
    return styles.get(style, styles["statement"])


def _sentences(text):
    return re.split(r"(?<=[.!?])\s+", text.strip())


def _trim_to_words(text, target):
    """Trim whole sentences to near target words (never mid-sentence)."""
    words = text.split()
    if len(words) <= target + 20:
        return text
    kept, count = [], 0
    for sentence in _sentences(text):
        if count + len(sentence.split()) > target and kept:
            break
        kept.append(sentence)
        count += len(sentence.split())
    return " ".join(kept)


def build_script(topic, hook_style="statement", target_words=None):
    """Short script: hook + 3 beats + CTA, 120-180 words by default."""
    hook = hook_for(hook_style, topic)
    beat1 = (
        "First, most people try to fix everything at once. That fails because "
        "willpower runs out fast. Pick one small win you can repeat every single "
        "day, and protect it like an appointment."
    )
    beat2 = (
        "Second, make it automatic. Put the decision on your calendar, set a "
        "reminder, and remove one friction point tonight. When the easy choice "
        "is also the right choice, you stop relying on motivation."
    )
    beat3 = (
        "Third, track it for seven days, not seven months. A short streak you "
        "can see beats a perfect plan you never start. If you miss a day, "
        "restart the next morning without the guilt spiral."
    )
    cta = (
        "Try it today, save this video so you can find it again, and tell me "
        "in the comments which small win you are picking first."
    )
    target = target_words or 150
    beats = [beat1, beat2, beat3]
    i = 0
    while len(" ".join([hook] + beats + [cta]).split()) < target and i < len(EXTRA_SENTENCES):
        beats.append(EXTRA_SENTENCES[i])
        i += 1
    text, beats = _fit_short(hook, beats, cta, target)
    return {
        "hook": hook,
        "beats": beats,
        "cta": cta,
        "text": text,
        "word_count": len(text.split()),
        "format": "short",
    }


CLAIM_TIERS = {
    # KNOWN: verified, sourced fact — must have a real source in `sources`.
    # DEBATED: genuine disagreement; both sides must be named, neither
    #   presented as settled. UNKNOWN: genuinely unexplained — stated
    #   plainly, never filled in with a guess.
    "KNOWN": "Verified, sourced fact.",
    "DEBATED": "Genuine disagreement; both sides named, neither settled.",
    "UNKNOWN": "Genuinely unexplained; stated plainly, never guessed at.",
}

HISTORY_NOTES = (
    "History-mystery rules for this script — CONTENT PRINCIPLE: "
    "everything must be historically accurate and only what is known "
    "to be true. Be interesting and well informed, and leave the "
    "mystery open so viewers can bring their own thoughts and "
    "speculations. Every section carries a claim tier: KNOWN (verified, "
    "sourced fact), DEBATED (genuine disagreement, both sides named), "
    "or UNKNOWN (genuinely unexplained, never filled in with a guess). "
    "No invented dates, names, quotes, artifacts, or findings: any "
    "concrete claim without a real source is DROPPED from the script, "
    "not softened into a guess, and listed in `dropped_unverified`. "
    "Tone: dramatic delivery (hook, pacing, visuals) is welcome, but "
    "never by exaggerating a fact — if a fact is uncertain, say so on "
    "screen and in narration. Viewer speculation is engagement, never "
    "evidence: a commenter's theory must never be presented in a later "
    "video as fact. Evidence first, competing theories labelled as "
    "theories, and a clear what-is-still-unexplained section. The "
    "template itself contains no concrete historical claims — every "
    "concrete date, name, or finding must be checked against a real "
    "source before publishing, and the sources used must be cited in "
    "the video description / notes. SHOCK, HONESTLY: open with a "
    "verified shock hook (a genuinely surprising but TRUE fact, "
    "labelled KNOWN, with its source in `shock_hook`); shock comes "
    "from real scale, contrast, or a twist in verified facts, never "
    "from exaggeration, invented numbers, or misleading framing. A "
    "shock claim without a source is dropped and blocks upload. Keep "
    "curiosity loops running — each section ends with an open question "
    "the next section answers — and end with a next-episode tease as "
    "well as the open viewer question, so viewers leave wanting the "
    "next investigation, not a made-up answer to this one."
)

# Section title -> claim tier for history-mystery long scripts.
HISTORY_SECTION_TIERS = {
    "The mystery": "UNKNOWN",
    "What the evidence actually shows": "KNOWN",
    "Theory one": "DEBATED",
    "Theory two": "DEBATED",
    "What modern tech reveals": "KNOWN",
    "What is still unexplained": "UNKNOWN",
}

OPEN_VIEWER_QUESTION = "What do you think happened?"


def drop_unverified(script, unverified_claims):
    """Drop concrete claims that have no real source.

    `unverified_claims` is a list of claim strings a human (or a source
    check) could not verify. Each is removed from the script text, its
    section text, and its beats where it appears, and recorded in
    `dropped_unverified` — it is NEVER softened into a guess or kept
    with hedging language. Returns the updated script dict.
    """
    dropped = list(script.get("dropped_unverified", []))
    for claim in unverified_claims or []:
        if not claim or claim in dropped:
            continue
        script["text"] = script["text"].replace(claim, "").strip()
        for section in script.get("sections", []):
            section["text"] = section["text"].replace(claim, "").strip()
        script["beats"] = [b.replace(claim, "").strip()
                           for b in script.get("beats", [])]
        # A dropped shock claim takes the shock hook with it: no
        # shocking claim without a source, in any field.
        hook = script.get("shock_hook") or {}
        if hook.get("text") and hook["text"] in claim:
            script["shock_hook"] = None
            if script.get("hook") == hook["text"]:
                script["hook"] = ""
        dropped.append(claim)
    script["dropped_unverified"] = dropped
    script["word_count"] = len(script["text"].split())
    return script

HISTORY_SOURCES_PLACEHOLDER = [
    "Sources to cite before publishing (do NOT publish with this placeholder): "
    "attach the real primary sources, museum/academic records, and reputable "
    "reporting you verified for this topic. No source was invented by this generator.",
]

# Curiosity loops: each section ends with an open question that the
# NEXT section answers. Generic structural questions only — they claim
# no fact, so they need no source. The last section instead ends with
# the viewer question + next-episode tease.
# Short loops are kept to a few words: the full loop sentences
# would push a Short past its 30-60s (120-180 word) target.
SHORT_CURIOSITY_LOOPS = {
    "What the evidence actually shows":
        " Why do experts disagree?",
    "Competing theories":
        " So what is still missing?",
}
LONG_CURIOSITY_LOOPS = {
    "The mystery":
        " So what do we actually know for certain? That is where the "
        "evidence comes in.",
    "What the evidence actually shows":
        " If the evidence is this solid, why do experts still disagree? "
        "The theories are next.",
    "Theory one":
        " That explains part of it — but what about the evidence it "
        "cannot explain? The second theory takes that on.",
    "Theory two":
        " Two theories, both incomplete. What do modern tools add? "
        "That is next.",
    "What modern tech reveals":
        " Even with new tools, something is still missing. What is it? "
        "The final section names it.",
}


def normalize_sources(sources):
    """Normalize script sources to [{title, url, no_public_url}].

    Same rules as seo.normalize_sources(): dicts ({title, url} or
    {title, no_public_url: true}) and plain strings are accepted, a
    plain string starting with http is its own URL, any other string
    is a title flagged no-public-URL — a URL is NEVER invented.
    Placeholder entries are dropped entirely. Returns [] when no real
    sources were supplied; builders then keep HISTORY_SOURCES_PLACEHOLDER
    as a fail-safe (the QA gate blocks on it).
    """
    normalized = []
    for entry in sources or []:
        if isinstance(entry, dict):
            title = (entry.get("title") or "").strip()
            url = (entry.get("url") or "").strip() or None
            if not title and not url:
                continue
            if any(m.lower() in (title or "").lower()
                   for m in ("do NOT publish", "placeholder")):
                continue
            normalized.append({
                "title": title or url,
                "url": url,
                "no_public_url": bool(entry.get("no_public_url")) or url is None,
            })
        else:
            text = str(entry).strip()
            if not text or any(m.lower() in text.lower()
                               for m in ("do NOT publish", "placeholder")):
                continue
            if text.startswith("http"):
                normalized.append({"title": text, "url": text,
                                   "no_public_url": False})
            else:
                normalized.append({"title": text, "url": None,
                                   "no_public_url": True})
    return normalized


def normalize_shock_source(source):
    """Normalize a shock source to {title, url, no_public_url} or None.

    Accepts a dict ({title, url} or {title, no_public_url: true}) or a
    plain string (treated as a title with no public URL — the URL is
    NEVER invented). Returns None for empty/placeholder sources.
    """
    if not source:
        return None
    if isinstance(source, dict):
        title = (source.get("title") or "").strip()
        url = (source.get("url") or "").strip() or None
        if not title and not url:
            return None
        return {"title": title or url or "Untitled source",
                "url": url,
                "no_public_url": bool(source.get("no_public_url")) or url is None}
    text = str(source).strip()
    if not text or any(m.lower() in text.lower()
                       for m in ("do NOT publish", "placeholder")):
        return None
    if text.startswith("http"):
        return {"title": text, "url": text, "no_public_url": False}
    return {"title": text, "url": None, "no_public_url": True}


def make_shock_hook(shock_fact, shock_source):
    """Build the verified shock hook, or return None.

    Returns (hook_dict, dropped_entry): hook_dict is
    {text, tier: "KNOWN", source} when BOTH a fact and a real source
    are supplied; otherwise None plus a dropped_unverified entry
    explaining why (an unsourced shock claim is dropped, never kept).
    """
    fact = (shock_fact or "").strip()
    if not fact:
        return None, None
    source = normalize_shock_source(shock_source)
    if source is None:
        return None, f"SHOCK HOOK (dropped, no source): {fact}"
    return {"text": fact, "tier": "KNOWN", "source": source}, None


def next_episode_tease(next_topic, short=False):
    """Cliffhanger tease for the next video. Generic unless a real
    next topic is supplied — a next topic is never invented. The
    short form is one sentence, so a Short stays in its 30-60s
    (120-180 word) target."""
    if short:
        return (f"Next time: {next_topic}."
                if next_topic else "Next time, a new mystery.")
    if next_topic:
        return (f"Next time, we investigate {next_topic} — and the "
                "evidence there is even stranger. Subscribe so you do "
                "not miss it.")
    return ("Next time, we open a new mystery from somewhere else in "
            "the world — one the textbooks barely mention. Subscribe "
            "so you do not miss it.")


def build_history_short_script(topic, hook_style="question", target_words=150,
                               shock_fact=None, shock_source=None,
                               next_topic=None, sources=None):
    """Short history-mystery script: shock hook + evidence + theories +
    unexplained + CTA, with curiosity loops and a next-episode tease.

    Every claim is hedged on purpose: theories are theories, evidence is
    described as evidence, and the ending names what is still unknown.
    If shock_fact + shock_source are supplied, the shock hook IS the
    opening line (KNOWN, sourced). If a shock fact arrives without a
    source, it is dropped into `dropped_unverified` and the opening
    falls back to a generic curiosity line that claims nothing — and
    the QA gate will block the video until a verified shock hook is
    supplied, because a history video must open with a sourced shock
    fact, not a placeholder.
    """
    shock_hook, dropped = make_shock_hook(shock_fact, shock_source)
    hook = (
        shock_hook["text"] if shock_hook else
        f"Something about {topic} still does not add up — and modern tools "
        "are finally putting it to the test."
    )
    evidence = (
        "Here is what the evidence actually shows, as far as researchers can "
        "verify it. There are records, physical traces, and findings studied "
        "for years — and they agree on some points while leaving others wide open."
    )
    theories = (
        "Researchers disagree on what it means. One theory says the explanation "
        "is more ordinary than it looks. Another says something rarer is going "
        "on. Neither theory is proven — treating either one as settled fact "
        "would be misleading, so we will not do that here."
    )
    unexplained = (
        "What is still unexplained is the part that keeps researchers coming "
        "back: the pieces that do not fit either theory cleanly. Modern tools "
        "— scans, forensic analysis, satellite imagery, reconstruction — are "
        "narrowing the gap, but they have not closed it yet."
    )
    # Curiosity loops: each section ends with the question the next
    # section answers (generic questions, no factual claims).
    evidence = evidence + SHORT_CURIOSITY_LOOPS["What the evidence actually shows"]
    theories = theories + SHORT_CURIOSITY_LOOPS["Competing theories"]
    tease = next_episode_tease(next_topic, short=True)
    cta = (
        f"{OPEN_VIEWER_QUESTION} Which theory do you find most convincing, "
        "and why? Tell me in the comments — your speculation is welcome, "
        "and it stays speculation until evidence proves otherwise. "
        f"{tease}"
    )
    text, fitted = _fit_short(hook, [evidence, theories, unexplained], cta, target_words)
    evidence, theories, unexplained = fitted
    sections = [
        {"title": "What the evidence actually shows", "tier": "KNOWN",
         "text": evidence},
        {"title": "Competing theories", "tier": "DEBATED", "text": theories},
        {"title": "What is still unexplained", "tier": "UNKNOWN",
         "text": unexplained},
    ]
    return {
        "hook": hook,
        "shock_hook": shock_hook,
        "next_episode_tease": tease,
        "beats": fitted,
        "sections": sections,
        "claim_tiers": CLAIM_TIERS,
        "cta": cta,
        "text": text,
        "word_count": len(text.split()),
        "format": "short",
        "style": "history_mystery",
        "notes": HISTORY_NOTES,
        # Real sources supplied by the caller (trends candidate or
        # research) replace the placeholder; with none, the placeholder
        # stays as a fail-safe and the QA gate blocks upload.
        "sources": normalize_sources(sources) or HISTORY_SOURCES_PLACEHOLDER,
        "dropped_unverified": [dropped] if dropped else [],
    }


HISTORY_LONG_SECTIONS = [
    ("The mystery", [
        "Let us start with the mystery itself, and with what makes {topic} "
        "worth investigating rather than just repeating. Something happened, "
        "or something was found, that does not fit neatly into the story we "
        "usually tell about that time and place. That misfit is the whole "
        "reason researchers keep returning to it. It is not that there is no "
        "evidence — there is, and some of it is strong — it is that the "
        "evidence does not yet point to one settled answer, and honest "
        "researchers say so instead of pretending otherwise.",
    ]),
    ("What the evidence actually shows", [
        "Before theories, the evidence. What can actually be verified matters "
        "more than what sounds exciting. Records, physical traces, and "
        "findings that have been examined and re-examined form the floor of "
        "this story: the parts that different researchers, even ones who "
        "disagree, tend to accept. Where the record is thin, we will say so. "
        "A gap in the evidence is not a licence to fill it with a guess and "
        "call the guess a discovery. Keeping the verified parts and the "
        "missing parts separate is what separates an investigation from a story.",
    ]),
    ("Theory one", [
        "The first theory worth taking seriously says the explanation is more "
        "ordinary than the mystery suggests. Its supporters point to the "
        "evidence that fits their reading, and they argue that the strange "
        "parts have explanations we already understand, once the context is "
        "right. This theory is a theory, not a verdict: it explains some of "
        "the evidence well and other parts less well, and its supporters "
        "disagree among themselves about the details. That is normal for a "
        "live question, and it is not a weakness to admit it.",
    ]),
    ("Theory two", [
        "The second theory says something rarer is going on. Its supporters "
        "point to the evidence the first theory struggles with, and they argue "
        "that the ordinary explanation leaves too much unexplained. This "
        "theory is also a theory, not a verdict. It is worth hearing out "
        "because it takes the awkward evidence seriously, and it is worth "
        "holding to a high standard for exactly the same reason. An exciting "
        "theory still needs evidence, and excitement is not evidence.",
    ]),
    ("What modern tech reveals", [
        "This is where modern tools change the investigation. Satellite "
        "imagery can reveal patterns invisible from the ground. Forensic "
        "analysis can test materials and traces in ways earlier researchers "
        "could not. AI reconstruction can model what a site, an object, or an "
        "event might have looked like, given the evidence we have. Each tool "
        "narrows the range of possible answers — and each tool has limits, "
        "because a reconstruction is only as good as the evidence fed into "
        "it. Modern tech tests theories; it does not bless them.",
    ]),
    ("What is still unexplained", [
        "So what is still unexplained about {topic}? The pieces that do not "
        "fit either theory cleanly, the questions new tools have raised "
        "faster than they have answered, and the evidence nobody has found "
        "yet — or that may no longer exist. That is the honest ending, and "
        "it is also the interesting one: a mystery that is still open is an "
        "invitation to keep looking, not a permission to stop and declare an "
        "answer. If new evidence appears, this story should be updated, and "
        "any earlier video on it should be corrected, not quietly left standing.",
    ]),
]


# ---------------------------------------------------------------------
# Grounded long-form scripts
#
# The long-form builder used to compose nine minutes of structural prose
# with the topic name dropped into it (daily run #33: the Great Pyramid
# video passed QA 18/18 while the narration never once said "void",
# "muon", "Khufu", "Grand Gallery", or "2017"). A long-form script is now
# built FROM the researched facts: each chapter quotes one verified,
# sourced fact verbatim, names the source it came from, and adds only
# original connective narration that makes no claim of its own. Nothing
# is invented and nothing is paraphrased into a bigger claim; a run whose
# research returned nothing falls back to the structural builder and the
# QA accuracy gate blocks it on sources.
# ---------------------------------------------------------------------

# A chapter needs at least this many grounded facts (facts carrying a
# proper noun, a number, or a distinctive term) to be worth building;
# below it the research was too thin to carry a documentary.
GROUNDED_MIN_FACTS = 3
# Numbers and years in a fact, for chapter titles ("2017", "30").
_NUMBER_RE = re.compile(r"\b\d[\d,\.]*\b|\b\d+(?:st|nd|rd|th)\b")

# Chapters are capped so every framing below is used at most twice, which
# keeps the body clear of the repeated-filler problem the length check
# guards against.
GROUNDED_MAX_CHAPTERS = 10

BEAT_LEADS = [
    "Start with the part of {topic} that is documented rather than repeated.",
    "The next piece of the record is specific, dated, and checkable, which is why it belongs here.",
    "Here is another concrete entry in the {topic} file.",
    "This is where {topic} stops being atmosphere and becomes something a viewer can look up.",
    "The detail that follows is the kind that settles arguments, because it can be checked independently.",
    "Another documented detail carries this part of the story, and it names names and numbers.",
    "Set the speculation aside for a moment and read what the record actually states.",
    "This is the sort of claim anyone can check in a minute, so it belongs in the narration word for word.",
    "Now a detail that is easy to overlook and hard to argue with, because it is on the record.",
    "Here is where the {topic} story gets concrete: a name, a place, and something that was actually found.",
    "Keep the standard high and take the next claim straight from the source rather than from a retelling.",
    "One more entry from the record, again taken from the source rather than from a retelling.",
]

QUOTE_LEADS = [
    "The record says it plainly:",
    "The source sentence reads:",
    "In the words of the record:",
    "Straight from the source:",
    "The documented wording is this:",
    "Quoted rather than summarised:",
    "The source puts it this way:",
    "Taken directly from the record:",
    "Here is the sentence itself:",
    "The record's own phrasing is:",
    "Word for word, the source says:",
    "The entry states:",
]

ATTRIBUTIONS = [
    "That comes from {label}.",
    "The source behind it is {label}.",
    "It is documented in {label}.",
    "{label} records it, and it is listed with this video.",
    "You can check it in {label}.",
    "The citation is {label}.",
    "The record behind this is {label}.",
    "{label} is where that sentence comes from.",
    "That sentence is carried by {label}.",
    "The reference for it is {label}.",
    "It sits in {label}, with the URL in the description.",
    "{label} is the citation for it.",
]

BEAT_GLOSS = [
    "That is a claim with a paper trail behind it, which is exactly the kind that survives scrutiny.",
    "Notice how much of the weight here sits in the specifics rather than in the adjectives.",
    "It is a small sentence to read and a large one to argue with, because it can be checked.",
    "The interesting part is not the drama but the fact that someone put it on the record where it can be challenged.",
    "Read that again and you can hear the difference between a finding and a rumour.",
    "This is the kind of detail that later storytellers smooth over, which is why it is worth saying plainly.",
    "Nothing in that sentence needs embellishing; the specifics do the work on their own.",
    "It also sets a limit, because anything beyond what the record states is interpretation rather than evidence.",
    "Evidence like this does not end a mystery, but it does tell you which guesses are already ruled out.",
    "That detail is the reason this story keeps being revisited rather than closed.",
    "It is unglamorous, checkable, and considerably stranger than the invented version would have been.",
    "Once a fact is that specific, the honest question changes from what if to what follows.",
]

LOOP_CLOSERS = [
    "Which leaves the next question for the record itself, and that is where this goes next.",
    "So how far does the documented picture actually reach? The next entry answers part of that.",
    "That raises the obvious follow-up, so let us follow it into the next piece of evidence.",
    "There is a second documented detail that only makes sense beside this one, so here it is.",
    "The record does not stop there, and the next entry matters as much as this one.",
    "Hold that detail in mind, because the next part of the file changes how it reads.",
    "The next question is whether the rest of the evidence agrees, and it is worth checking directly.",
    "One more entry carries the story forward, again quoted rather than retold.",
    "What the record says next is the part most retellings leave out entirely.",
    "Keep that in view, because the following detail is where the picture gets sharper.",
    "The file continues past this point, and the next line is where it gets specific.",
    "That is half of the documented picture; the next entry is the other half of this thread.",
]

# A second observation per chapter, so a grounded chapter carries real
# narration around the quoted fact instead of leaning on padding. Like
# BEAT_GLOSS these assert nothing beyond the record quoted above.
BEAT_GLOSS_TWO = [
    "Later accounts tend to compress it into a single dramatic line, and the compression is where the errors get in.",
    "The phrase to watch is the qualifying one, because it marks the edge of what the evidence actually supports.",
    "It is the sort of entry that rewards a slow read, since almost every clause can be checked separately.",
    "Rumour travels faster than this sentence did, which is why the sentence is worth quoting in full.",
    "Anyone repeating the story from memory tends to drop the qualifiers, and the qualifiers are the honest part.",
    "The wording is restrained on purpose, and restraint is what a documentary should follow rather than fight.",
    "It reads like bookkeeping, and bookkeeping is exactly what makes a claim useful later.",
    "The details here are the difference between a story people tell and a record people can audit.",
    "Notice the order of events as stated, because the order is often what retellings scramble.",
    "None of that requires interpretation, which is precisely why it belongs in the evidence section.",
    "It sits in the record as a plain statement, and plain statements are the hardest ones to argue with.",
    "The claim is narrow, and its narrowness is what makes it hold up under scrutiny.",
]

# The theories chapter. These sentences claim nothing: they describe the
# shape of a disagreement and say plainly that neither side is settled.
DEBATE_FRAMES = [
    "What researchers actually disagree about is interpretation rather than the record quoted above: the same evidence is read as ordinary engineering on one side and as an unresolved anomaly on the other.",
    "The competing readings differ on what the documented evidence is allowed to mean, and neither side has produced the test that would close the argument.",
    "Two camps read this file differently, and both accept the facts while disputing the explanation, which is normal for a question this old.",
    "The dispute is about significance rather than substance: everyone can check the record, and reasonable people still draw different conclusions from it.",
]

# The closing unknown section, stated plainly. No claims, no guesses.
UNKNOWN_FRAMES = [
    "What is still genuinely unknown about {topic} is the part the record does not contain, and no amount of confident narration changes that.",
    "The open question about {topic} is not a gap in the storytelling but a gap in the evidence, and it stays open here.",
    "What remains unresolved about {topic} is exactly what the sources do not settle, so this video will not settle it either.",
]

# Words that look capitalised but name no entity worth a chapter title.
_TITLE_SKIP = {
    "the", "a", "an", "it", "in", "on", "at", "by", "for", "with", "this", "that",
    "these", "those", "he", "she", "they", "we", "its", "his", "her", "their",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "no", "not", "but", "and", "or", "if", "when", "while", "after", "before",
    "during", "as", "from", "to", "of", "which", "who", "there", "then", "both",
    "each", "every", "some", "many", "most", "another", "other", "such", "only",
}


def fact_source_label(source):
    """A short, honest name for a fact's source, usable in narration.

    Never invents a citation: it names the source the research step
    actually returned (a Wikipedia page, a Wikidata record, or a titled
    document), and falls back to the description's source list.
    """
    source = source or {}
    title = (source.get("title") or "").strip()
    if title.lower().startswith("wikipedia:"):
        return f"the Wikipedia entry on {title.split(':', 1)[1].strip()}"
    if title.lower().startswith("wikidata:"):
        return f"the Wikidata record for {title.split(':', 1)[1].strip()}"
    if title:
        return f"the source titled {title}"
    return "the source listed in the description"


def _clean_sentence(text):
    return " ".join((text or "").split()).strip()


def _dedupe_facts(facts):
    """Unique, non-empty facts, in the order the research returned them."""
    out, seen = [], set()
    for fact in facts or []:
        if isinstance(fact, str):
            fact = {"text": fact}
        text = _clean_sentence(fact.get("text"))
        if not text:
            continue
        key = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
        if key in seen:
            continue
        seen.add(key)
        entry = dict(fact)
        entry["text"] = text
        out.append(entry)
    return out


def _proper_phrase(text):
    """The longest capitalised phrase in a sentence ("Grand Gallery").

    A lone capitalised word at the start of the sentence is just the
    first word ("Built in the early 26th century"), not a name, so a
    single-word phrase is only accepted when it appears mid-sentence.
    """
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", text or "")
    best, run, run_start = [], [], 0
    for index, word in enumerate(words + [""]):
        low = word.lower()
        if word and low in ("of", "the", "on", "in", "at", "de", "al") and run:
            run.append(word)
        elif word and word[0].isupper() and low not in _TITLE_SKIP and low not in STOPWORDS:
            if not run:
                run_start = index
            run.append(word)
        else:
            if len(run) > len(best) and not (len(run) == 1 and run_start == 0):
                best = list(run)
            run = []
    while best and best[-1].lower() in ("of", "the", "on", "in", "at", "de", "al"):
        best.pop()
    return " ".join(best)


def _fact_chapter_title(fact, index, used):
    """A chapter title naming the fact's own subject, unique in the video."""
    text = fact.get("text", "")
    title = _proper_phrase(text)
    if len(title.split()) == 1 and len(title) < 4:
        title = ""
    if not title:
        numbers = _NUMBER_RE.findall(text)
        title = f"The {numbers[0]} entry" if numbers else ""
    if not title:
        source_title = ((fact.get("source") or {}).get("title") or "")
        if ":" in source_title:
            title = source_title.split(":", 1)[1].strip()
    if not title:
        title = f"From the record, part {index + 1}"
    title = title[0].upper() + title[1:] if title else title
    if title in used:
        numbers = [n for n in _NUMBER_RE.findall(text) if n not in title]
        if numbers:
            title = f"{title}: {numbers[0]}"
        part = 2
        base = title
        while title in used:
            title = f"{base}, part {part}"
            part += 1
    used.append(title)
    return title


def grounded_sections(topic, facts, max_chapters=GROUNDED_MAX_CHAPTERS, skip=(),
                      max_words=None):
    """Chapters built from verified facts: one fact, one source, per beat.

    Returns [] when the research is too thin to carry a documentary, so
    the caller can fall back to the structural builder. Every chapter's
    `text` quotes the fact verbatim and names its source; the section
    also carries `fact`/`fact_source` so the review queue shows exactly
    which verified sentence it was built from. `max_words` bounds the
    chapters (never below GROUNDED_MIN_FACTS) so the assembled body lands
    inside the long-form word contract instead of being trimmed later —
    trimming would cut the closing "still unknown" section.
    """
    skip_keys = {re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip() for s in skip}
    usable = [f for f in _dedupe_facts(facts)
              if re.sub(r"[^a-z0-9]+", " ", f["text"].lower()).strip() not in skip_keys]
    grounded = [f for f in usable if key_facts([{"text": f["text"]}], topic=topic)]
    if len(grounded) < GROUNDED_MIN_FACTS:
        return []
    sections, used_titles, used_words = [], [], 0
    for index, fact in enumerate(grounded[:max_chapters]):
        label = fact_source_label(fact.get("source"))
        parts = [
            BEAT_LEADS[index % len(BEAT_LEADS)].format(topic=topic),
            f"{QUOTE_LEADS[index % len(QUOTE_LEADS)]} \u201c{fact['text'].rstrip('.')}.\u201d",
            ATTRIBUTIONS[index % len(ATTRIBUTIONS)].format(label=label),
            BEAT_GLOSS[index % len(BEAT_GLOSS)],
            BEAT_GLOSS_TWO[index % len(BEAT_GLOSS_TWO)],
        ]
        if index + 1 < len(grounded):
            parts.append(LOOP_CLOSERS[index % len(LOOP_CLOSERS)])
        text = " ".join(p for p in parts if p)
        chapter_words = len(text.split())
        if (max_words and len(sections) >= GROUNDED_MIN_FACTS
                and used_words + chapter_words > max_words):
            break
        used_words += chapter_words
        sections.append({
            "title": _fact_chapter_title(fact, index, used_titles),
            "text": text,
            "tier": fact.get("tier") or "KNOWN",
            "fact": fact["text"],
            "fact_source": fact.get("source") or {},
        })
    disputed = [f for f in usable if (f.get("tier") or "").upper() == "DEBATED"]
    debate = DEBATE_FRAMES[0]
    if disputed:
        debate = (f"{disputed[0]['text'].rstrip('.')}. "
                  f"{DEBATE_FRAMES[0]}")
    sections.append({"title": "What researchers disagree about", "tier": "DEBATED",
                     "text": debate,
                     "fact": disputed[0]["text"] if disputed else "",
                     "fact_source": (disputed[0].get("source") if disputed else {}) or {}})
    sections.append({"title": "What is still unknown", "tier": "UNKNOWN",
                     "text": UNKNOWN_FRAMES[0].format(topic=topic)})
    return sections


def build_history_long_script(topic, hook_style="question", target_words=1500,
                              shock_fact=None, shock_source=None,
                              next_topic=None, sources=None, facts=None):
    """Long history-mystery script built from the researched facts.

    With `facts` (the verified, sourced facts the research step returned
    for this topic) the body is grounded: each chapter quotes one fact
    verbatim, names the source it came from, and adds only original
    connective narration plus a short "what researchers disagree about"
    and "what is still unknown" section that asserts nothing new. That is
    what stops a nine-minute video from being template prose with the
    topic name dropped in (daily run #33).

    Without usable facts (research disabled, network down, nothing
    resolved) the structural builder is used instead and the placeholder
    sources stay, so the QA gate blocks the video rather than shipping a
    script that says nothing about its subject.

    Either way: shock hook only from a sourced fact, 1200-1800 words,
    curiosity loops, and the open viewer question + tease at the end.
    """
    shock_hook, dropped = make_shock_hook(shock_fact, shock_source)
    usable = _dedupe_facts(facts)
    # Room left for the fact chapters once the hook, intro, closing
    # sections and CTA are accounted for.
    chapter_budget = max(600, target_words - 420)
    # The shock hook is already read as the opening line, so it is not
    # repeated as a chapter as well.
    skip = [shock_hook["text"]] if shock_hook else []
    sections = grounded_sections(topic, usable, skip=skip, max_words=chapter_budget)
    grounded = bool(sections)
    hook_fact = None
    if grounded and not shock_hook:
        # With no sourced shock fact supplied, open on the most grounded
        # researched fact itself — and keep that sentence out of the
        # chapters so the narration does not read it twice.
        ranked = key_facts(usable, topic=topic, limit=1)
        if ranked:
            without = grounded_sections(topic, usable, skip=[ranked[0]["text"]],
                                        max_words=chapter_budget)
            if without:
                sections, hook_fact = without, ranked[0]
    if shock_hook:
        hook = shock_hook["text"]
    elif hook_fact:
        hook = (f"\u201c{hook_fact['text'].rstrip('.')}.\u201d That is the record, "
                f"quoted exactly, and it comes from "
                f"{fact_source_label(hook_fact.get('source'))}.")
    else:
        hook = (
            f"Something about {topic} still does not add up — and in this video, "
            "we are investigating it properly: evidence first, theories labelled "
            "as theories, and an honest account of what is still unexplained."
        )
    if grounded:
        intro = (
            f"What follows is built from the verified record on {topic}, one "
            "documented fact at a time, each quoted exactly and named with the "
            "source it came from. Where the record disagrees with itself, this "
            "will say so; where it simply stops, this will say that too, "
            "instead of filling the gap with a guess. Your theories are welcome "
            "at the end, and they stay theories until evidence proves otherwise."
        )
    else:
        intro = (
            "We will cover the mystery itself, what the evidence actually shows, "
            "two competing theories and what each one explains — and fails to "
            "explain — what modern tools like satellite imagery, forensic "
            "analysis, and AI reconstruction reveal, and what remains unexplained. "
            "Nothing here is presented as proven unless the evidence proves it."
        )
        for title, paragraphs in HISTORY_LONG_SECTIONS:
            body = " ".join(p.format(topic=topic) for p in paragraphs)
            extra = HISTORY_SECTION_EXTRA.get(title)
            if extra:
                body += " " + extra.format(topic=topic)
            # Curiosity loop: the question the NEXT section answers.
            body = body + LONG_CURIOSITY_LOOPS.get(title, "")
            sections.append({"title": title, "text": body,
                             "tier": HISTORY_SECTION_TIERS.get(title, "UNKNOWN")})
    tease = next_episode_tease(next_topic)
    cta = (
        f"If this investigation helped, subscribe for the next one. "
        f"{OPEN_VIEWER_QUESTION} Tell me in the comments which explanation you "
        "find most convincing — and what evidence would change your mind. "
        "Your theories are welcome here, and they stay theories until "
        "evidence proves otherwise. "
        + ("The summary: the record above is checkable, the reading of it is "
           "still argued over, and what it was for is still open. "
           if grounded else
           "The summary: the evidence is real, the theories disagree, and "
           "the mystery is still open. ")
        + f"{tease}"
    )
    body = " ".join([hook, intro] + [s["text"] for s in sections])
    # Grounded bodies carry the facts themselves; if the fact base is too
    # thin to reach the target, the same editorial padding tops it up so
    # the length contract (1200-1800 words) still holds.
    text = _pad_to_target(body, cta, target_words, HISTORY_LONG_PADDING)
    chapters = ["Intro"] + [s["title"] for s in sections] + ["Summary"]
    script = {
        "hook": hook,
        "shock_hook": shock_hook,
        "next_episode_tease": tease,
        "sections": sections,
        "chapters": chapters,
        "claim_tiers": CLAIM_TIERS,
        "cta": cta,
        "text": text,
        "word_count": len(text.split()),
        "format": "long",
        "style": "history_mystery",
        "notes": HISTORY_NOTES,
        # Real sources supplied by the caller (trends candidate or
        # research) replace the placeholder; with none, the placeholder
        # stays as a fail-safe and the QA gate blocks upload.
        "sources": normalize_sources(sources) or HISTORY_SOURCES_PLACEHOLDER,
        "dropped_unverified": [dropped] if dropped else [],
        # True when the body was actually built from researched facts.
        "grounded": grounded,
        # Build parameters, kept so a later research pass (apply_research)
        # can rebuild the body grounded without losing them.
        "target_words": target_words,
        "next_topic": next_topic or "",
        "hook_style": hook_style,
    }
    if grounded:
        script["key_facts"] = [s.get("fact") for s in sections if s.get("fact")]
        if hook_fact:
            script["key_facts"] = [hook_fact["text"]] + script["key_facts"]
        script["fact_sources"] = [
            {"fact": s["fact"], "source": s.get("fact_source") or {}}
            for s in sections if s.get("fact")]
    return script


LONG_SECTIONS = [
    ("The problem, honestly", [
        "Let us start with why this feels hard, because the usual advice skips that part. "
        "Most people do not fail at {topic} because they are lazy. They fail because the "
        "starting point they were given is wrong: it asks for a perfect week, a perfect "
        "routine, and a perfect mindset, all at once. Nobody lives like that. Real weeks "
        "have late nights, bad weather, busy days, and days when motivation simply does "
        "not show up. A plan that only works on a perfect day is not a plan, it is a wish. "
        "So the first thing to fix is not your effort, it is the expectation. If you have "
        "tried before and stopped, that is data, not a character flaw. It tells you the "
        "old approach asked too much, too fast, with too little room for a normal life.",
    ]),
    ("The mistake most people make", [
        "The most common mistake with {topic} is trying to change five things on Monday "
        "morning. By Wednesday, three of them are gone, and by Friday the whole thing "
        "feels like proof that you cannot do it. That cycle is expensive, because every "
        "restart costs confidence. The fix is almost boring: change one thing, and let "
        "it survive a bad week before you add anything else. One thing that survives is "
        "worth more than five things that collapse. If you catch yourself adding a second "
        "habit before the first one is automatic, that is the mistake happening in real "
        "time. Pause, protect the first win, and let the second one wait its turn.",
    ]),
    ("The simple system", [
        "Here is the system, in full. Pick one small action that takes under ten minutes "
        "and ties directly to {topic}. Attach it to something you already do every day, "
        "like making coffee or getting home from work, so you do not need a reminder to "
        "remember it. Write it on your calendar for the same time daily, and set one alarm "
        "for the first week only. Then track it with a single mark per day, on paper or "
        "in your phone, for seven days. That is the whole system. No app subscription, "
        "no complicated spreadsheet, no new personality required. Simple survives; "
        "complicated gets abandoned the first time life gets busy, and life always gets busy.",
    ]),
    ("What it looks like in practice", [
        "In practice, a good week of {topic} does not look impressive from the outside. "
        "It looks like seven small marks in a row, a couple of days where you did the "
        "minimum and moved on, and one day where you almost skipped and did it anyway. "
        "That almost-skipped day is the most important one, because it is where the habit "
        "stops depending on mood. Do not chase a perfect streak; chase a fast restart. "
        "Missing a day is normal. Missing two days in a row is where the slide starts, "
        "so the rule is simple: never miss twice. If you miss once, the next morning is "
        "a restart, not a failure, and you do not owe anyone an explanation for it.",
    ]),
    ("Common traps", [
        "Watch for three traps. The first is the gear trap: buying tools, courses, or "
        "equipment for {topic} before you have done the basic version for two weeks. "
        "Gear feels like progress, but it is usually procrastination with a receipt. "
        "The second is the comparison trap: measuring your week one against someone "
        "else's year ten. You only see their highlight reel, never their first month. "
        "The third is the all-or-nothing trap: one missed day becomes a reason to quit "
        "for a month. All three traps have the same cure, which is to return to the one "
        "small action, today, without drama and without a big announcement about it.",
    ]),
    ("Your 7-day plan", [
        "Here is your plan for the next seven days. Day one, pick the one small action "
        "and do it once, however imperfectly. Day two, attach it to your daily anchor and "
        "set the alarm. Days three and four, just collect the marks; do not improve the "
        "system yet. Day five, remove one friction point that slowed you down. Day six, "
        "notice what almost made you skip, and fix that one thing. Day seven, look at "
        "the row of marks and decide: keep this exact version for another week, or make "
        "one small upgrade. Then start again. That is how {topic} stops being a project "
        "you restart and becomes something you simply do, quietly, every day.",
    ]),
]


def build_long_script(topic, hook_style="statement", target_words=1500):
    """Long-form script: hook + intro + 6 sections + CTA, 1200-1800 words."""
    hook = hook_for(hook_style, topic)
    intro = (
        f"In this video, we are going deep on {topic}: not the quick tips version, "
        "but the version that holds up when life gets busy. We will cover the real "
        "problem, the mistake most people make, a simple system you can actually keep, "
        "what it looks like in practice, the traps to avoid, and a seven-day plan you "
        "can start tonight. If you want the short version, the summary is at the end, "
        "but the middle is where the useful part lives, so stay with it."
    )
    sections = []
    for title, paragraphs in LONG_SECTIONS:
        body = " ".join(p.format(topic=topic) for p in paragraphs)
        extra = LONG_SECTION_EXTRA.get(title)
        if extra:
            body += " " + extra.format(topic=topic)
        sections.append({"title": title, "text": body})
    cta = (
        "If this helped, subscribe for the next deep dive, and tell me in the comments "
        "which part you are starting with first. The summary: pick one small action, "
        "attach it to something you already do, track it for seven days, and never miss "
        "twice. Start tonight, and let the streak do the talking."
    )
    body = " ".join([hook, intro] + [s["text"] for s in sections])
    text = _pad_to_target(body, cta, target_words, LONG_PADDING)
    chapters = ["Intro"] + [s["title"] for s in sections] + ["Summary"]
    return {
        "hook": hook,
        "sections": sections,
        "chapters": chapters,
        "cta": cta,
        "text": text,
        "word_count": len(text.split()),
        "format": "long",
    }


def load_candidates(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, list):
        return data
    return data.get("candidates", data.get("videos", []))


# ----------------------------------------------------- hook variants (Phase 2)
HOOK_STYLES = ("statement", "question", "shock", "story")


def hook_variants(topic):
    """All four hook phrasings for a topic, for A/B selection. The winning
    style (from review.py performance data) is used as the script's hook;
    the rest are kept in `hook_variants` so the creator can swap them."""
    return {style: hook_for(style, topic) for style in HOOK_STYLES}


def select_hook_style(config, explicit=""):
    """Pick the hook style: explicit flag wins, else the review-derived
    preference (review_preferred_hook_style), else 'statement'."""
    if explicit:
        return explicit
    preferred = (config or {}).get("review_preferred_hook_style", "")
    return preferred if preferred in HOOK_STYLES else "statement"


# ----------------------------------------------------- topic memory (Phase 2)
def load_topic_history(path="data/topic_history.json"):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else data.get("topics", [])
    except (OSError, ValueError):
        return []


def _topic_key(topic):
    return re.sub(r"[^a-z0-9]+", " ", (topic or "").lower()).strip()


def is_recent_topic(topic, history, days=30, now=None):
    """True when a normalized topic was already covered within `days`."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    key = _topic_key(topic)
    if not key:
        return False
    for entry in history:
        if _topic_key(entry.get("topic", "")) != key:
            continue
        raw = entry.get("date", "")
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return True  # undated entry: treat as covered (conservative)
        if (now - dt).days < days:
            return True
    return False


def record_topics(topics, path="data/topic_history.json", now=None):
    """Append covered topics (with date) to the topic-memory file."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    history = load_topic_history(path)
    for topic in topics:
        if topic:
            history.append({"topic": topic, "date": now.isoformat()})
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(history, fh, indent=2)
    return history


# ----------------------------------------------------- research (Phase 2)
def _refit_short(script):
    """Re-fit a Short after its opening line changed (research hook).

    The sourced shock fact REPLACES the generic opening line and the
    body is trimmed back to the word budget the builder landed on, so a
    researched Short stays a 30-60s Short instead of growing past it.
    Beats and the sections that mirror them stay in step.
    """
    beats = list(script.get("beats") or [])
    target = int(script.get("word_count") or 150)
    text, fitted = _fit_short(script.get("hook", ""), beats,
                              script.get("cta", ""), target)
    script["beats"] = fitted
    script["text"] = text
    sections = script.get("sections") or []
    if len(sections) == len(fitted):
        for section, beat in zip(sections, fitted, strict=True):
            section["text"] = beat


def apply_research(script, research):
    """Fill a history-mystery script's sources + shock hook from verified
    Wikipedia/Wikidata research, WITHOUT inventing anything.

    - Replaces the placeholder `sources` with the real {title, url} sources
      research found (only when research actually returned sources).
    - Sets the shock hook to research's sourced shock_candidate when the
      script has none, and makes it the opening hook line. On a Short the
      shock fact replaces the generic opening line and the body is
      re-fitted to the same word budget (see _refit_short).
    - Appends verified facts to the first KNOWN section so the evidence
      section carries real, sourced content.

    Everything still flows through drop_unverified + the QA accuracy gate:
    a shock hook without a source is never set, and placeholder sources
    are only replaced by real ones. Returns the updated script dict.
    """
    if not research or not research.get("facts"):
        return script
    if script.get("style") == "history_mystery":
        # Merge research sources with any real candidate-supplied
        # sources already on the script (deduped by title+url); the
        # placeholder is replaced only by real ones.
        merged = normalize_sources(script.get("sources")) + \
            normalize_sources(research.get("sources"))
        seen_keys, deduped = set(), []
        for src in merged:
            key = (src["title"], src["url"])
            if key not in seen_keys:
                seen_keys.add(key)
                deduped.append(src)
        if deduped:
            script["sources"] = deduped
    shock = research.get("shock_candidate")
    shock_source = normalize_shock_source(shock.get("source")) if shock else None
    if shock and shock.get("text") and shock_source and not script.get("shock_hook"):
        script["shock_hook"] = {"text": shock["text"], "tier": "KNOWN",
                                "source": shock_source}
        script["hook"] = shock["text"]
        if script.get("format") == "short":
            _refit_short(script)
        elif script.get("text") and not script["text"].startswith(shock["text"]):
            # Lead the body with the sourced shock fact.
            script["text"] = shock["text"] + " " + script["text"]
    facts = research.get("facts") or []
    # A long-form script built before research ran would otherwise stay
    # template prose with three facts glued onto one section (daily run
    # #33). Rebuild the body from the facts so every chapter is grounded;
    # if the fact base is too thin to ground anything, the script is left
    # as it was and the QA content gate blocks it (see qa.check_accuracy).
    if facts and script.get("format") == "long" and not script.get("grounded"):
        rebuilt = build_history_long_script(
            script.get("topic", ""),
            hook_style=script.get("hook_style", "question"),
            target_words=int(script.get("target_words") or script.get("word_count") or 1500),
            shock_fact=(script.get("shock_hook") or {}).get("text"),
            shock_source=(script.get("shock_hook") or {}).get("source"),
            next_topic=script.get("next_topic") or None,
            sources=script.get("sources"),
            facts=facts)
        if rebuilt.get("grounded"):
            script.update(rebuilt)
    elif facts:
        # Enrich the first KNOWN section with verified facts (sourced).
        for section in script.get("sections", []):
            if section.get("tier") == "KNOWN":
                addition = " ".join(f["text"] for f in facts[:3])
                section["text"] = (section.get("text", "") + " " + addition).strip()
                break
    # The researched facts themselves, so the QA content gate can check
    # that the body actually names them (see qa.check_accuracy).
    if facts:
        script["research_facts"] = [f.get("text", "") for f in facts if f.get("text")]
        script["research_fact_sources"] = [
            {"text": f.get("text", ""), "source": f.get("source") or {}}
            for f in facts if f.get("text")]
    script["research_provider"] = research.get("provider", "none")
    # Which entity the verified facts actually came from — visible in the
    # script JSON and the review queue instead of being buried.
    if research.get("query"):
        script["research_query"] = research["query"]
    if research.get("page_title"):
        script["research_page_title"] = research["page_title"]
    script["word_count"] = len(script.get("text", "").split())
    return script


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/top5.json")
    parser.add_argument("--output", default="data/scripts.json")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--format", default="short", choices=["short", "long"])
    parser.add_argument("--hook-style", default="")
    parser.add_argument("--target-words", type=int, default=0)
    parser.add_argument("--style", default="",
                        help="Script style: general (default) or history_mystery. "
                             "Empty = auto-detect from config's first niche "
                             "(history + mystery -> history_mystery).")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args(argv)

    config = {}
    try:
        config = load_config(args.config)
    except Exception:
        pass
    hook_style = args.hook_style or config.get("review_preferred_hook_style", "") or "statement"
    # Style: explicit --style wins; otherwise auto-detect from the locked
    # / first niche (history + mystery in its name -> history_mystery).
    style = args.style
    if not style:
        first_niche = ((config.get("niches") or [config.get("niche", "")])[0]
                       if (config.get("niches") or config.get("niche")) else "")
        lowered = (first_niche or "").lower()
        style = "history_mystery" if ("history" in lowered and "myster" in lowered) else "general"
    if style == "history_mystery":
        hook_style = args.hook_style or "question"
    if args.format == "long":
        target = args.target_words or 1500
        builder = build_history_long_script if style == "history_mystery" else build_long_script
    else:
        # Review length preference (seconds) -> words at ~150 wpm.
        length = config.get("review_preferred_length_seconds")
        target = args.target_words or (int(length) * 150 // 60 if length else 150)
        builder = build_history_short_script if style == "history_mystery" else build_script
    candidates = load_candidates(args.input)
    # Topic memory: skip topics already covered recently so the channel
    # does not repeat itself across days (opt-out via topic_memory).
    if config.get("topic_memory", True):
        history = load_topic_history()
        days = int(config.get("topic_memory_days", 30) or 30)
        threshold = float(config.get("topic_similarity_threshold", 0.6) or 0.6)
        try:
            from src.similarity import is_similar_topic
        except ImportError:
            from similarity import is_similar_topic
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        recent_topics = []
        for entry in history:
            try:
                dt = datetime.fromisoformat(str(entry.get("date", "")).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (now - dt).days >= days:
                    continue
            except ValueError:
                pass
            recent_topics.append(entry.get("topic", ""))
        fresh = []
        for cand in candidates:
            topic = topic_from_candidate(cand)
            if is_recent_topic(topic, history, days):
                continue
            # Semantic dedupe: skip paraphrases of recently-covered topics
            # ("Lost city of X" vs "X's forgotten ruins"), not just exact hits.
            similar, matched, score = is_similar_topic(topic, recent_topics, threshold)
            if similar:
                print(f"Topic memory: skipping '{topic}' — {score} similar to "
                      f"recent '{matched}'.")
                continue
            fresh.append(cand)
        skipped = len(candidates) - len(fresh)
        if skipped:
            print(f"Topic memory: skipped {skipped} recently-covered topic(s).")
        candidates = fresh or candidates  # never starve a run entirely
    research_enabled = bool(config.get("research_enabled", False))
    scripts = []
    for rank, cand in enumerate(candidates[: args.count], start=1):
        topic = topic_from_candidate(cand)
        # History sources + shock hook + next-episode tease come from
        # the candidate (verified by a human before the run, carried
        # through trends.py base_entry) — the generator never invents
        # any of them. With no real sources the builder keeps the
        # placeholder fail-safe and the QA gate blocks upload.
        extra = {}
        if style == "history_mystery":
            extra = {"shock_fact": cand.get("shock_fact"),
                     "shock_source": cand.get("shock_source"),
                     "next_topic": cand.get("next_topic"),
                     "sources": cand.get("sources")}
        # Free Wikipedia/Wikidata research fills real sources + a sourced
        # shock hook when the candidate did not supply them, and on a
        # long-form video its facts ARE the body (see
        # build_history_long_script). Enabled by default
        # (config research_enabled): without it the daily run ships the
        # placeholder and QA blocks. Network failure is non-fatal —
        # research returns empty, the placeholder stays, and the QA block
        # remains.
        research = {}
        if research_enabled and style == "history_mystery":
            try:
                from src.research import collect_research_facts
            except ImportError:
                from research import collect_research_facts
            # Long-form reads the article's related pages too (the linked
            # article is usually where a discovery is described); a Short
            # needs one page, so it does not pay for extra requests.
            research = collect_research_facts(
                topic, config, extra_pages=2 if args.format == "long" else 0)
            if args.format == "long" and research.get("facts"):
                extra["facts"] = research["facts"]
        script = builder(topic, hook_style=hook_style, target_words=target, **extra)
        if research:
            apply_research(script, research)
        script.setdefault("dropped_unverified", [])
        # Hook A/B variants: the review-preferred style is the hook; the
        # other phrasings are kept so the creator can swap them.
        variants = hook_variants(topic)
        scripts.append({
            "rank": rank,
            "topic": topic,
            "source_url": cand.get("url", ""),
            "source_channel": cand.get("channel", ""),
            "original_script": True,
            "hook_style": hook_style,
            "hook_variants": variants,
            "style": script.get("style", style),
            **script,
        })
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(scripts, fh, indent=2)
    for item in scripts:
        print(f"#{item['rank']} [{item['format']}] {item['topic']} — {item['word_count']} words")
    print(f"Wrote {len(scripts)} {args.format} scripts to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
