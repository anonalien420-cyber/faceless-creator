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

Hook styles (review.py can set review_preferred_hook_style in
config.yaml to the style winning videos share; script.py honours it
unless --hook-style is passed explicitly):
- statement: "Stop scrolling. If X has been stressing you out..."
- question:  "What if X is simpler than everyone says?"
- shock:     "Most people get X completely backwards."
- story:     "I used to get X wrong every single week."

Narrative style (--style narrative): uses sourced research facts as the
actual story beats, with a curiosity-led opening, paced evidence reveals,
and an open question. Transitions may create suspense, but do not add
claims; thin research is surfaced instead of padded with filler.

History-mystery style (--style history_mystery, auto-detected when the
locked/first niche in config.yaml mentions history + mystery):
every script presents EVIDENCE first, then COMPETING THEORIES (each
labelled as a theory, never as proven fact), then WHAT IS STILL
UNEXPLAINED. It never presents a theory as proven fact, and it never
invents historical "facts": dates, names, and findings in the template
are structural ("researchers found...", "one theory says..."), and the
script's `notes` field carries the rule that every concrete claim
must be checked against a real source before publishing, with sources
cited in `sources`. The generator itself cites no invented source.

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


def build_history_long_script(topic, hook_style="question", target_words=1500,
                              shock_fact=None, shock_source=None,
                              next_topic=None, sources=None):
    """Long history-mystery script: shock hook + mystery + evidence +
    2 theories + modern tech + unexplained, 1200-1800 words, with
    chapters, curiosity loops, and a next-episode tease. Shock-hook
    rules are the same as the short builder: sourced fact or nothing —
    an unsourced shock claim is dropped and the QA gate blocks upload
    until a verified shock hook is supplied."""
    shock_hook, dropped = make_shock_hook(shock_fact, shock_source)
    hook = (
        shock_hook["text"] if shock_hook else
        f"Something about {topic} still does not add up — and in this video, "
        "we are investigating it properly: evidence first, theories labelled "
        "as theories, and an honest account of what is still unexplained."
    )
    intro = (
        "We will cover the mystery itself, what the evidence actually shows, "
        "two competing theories and what each one explains — and fails to "
        "explain — what modern tools like satellite imagery, forensic "
        "analysis, and AI reconstruction reveal, and what remains unexplained. "
        "Nothing here is presented as proven unless the evidence proves it."
    )
    sections = []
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
        f"{OPEN_VIEWER_QUESTION} Tell me in the comments which theory you "
        "find most convincing — and what evidence would change your mind. "
        "Your theories are welcome here, and they stay theories until "
        "evidence proves otherwise. The summary: the evidence is real, "
        "the theories disagree, and the mystery is still open. "
        f"{tease}"
    )
    body = " ".join([hook, intro] + [s["text"] for s in sections])
    text = _pad_to_target(body, cta, target_words, HISTORY_LONG_PADDING)
    chapters = ["Intro"] + [s["title"] for s in sections] + ["Summary"]
    return {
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
    }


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



def _narrative_facts(research_result=None, candidate_facts=None):
    """Keep only concrete fact lines that arrive with an identifiable source.

    The narrative layer may rearrange verified evidence for pacing, but it
    never invents a date, name, number, or finding to fill a word target.
    """
    raw = list(candidate_facts or [])
    if research_result:
        raw.extend(research_result.get("facts") or [])
    facts, seen = [], set()
    for item in raw:
        if isinstance(item, str):
            continue  # un-attributed prose is not research evidence
        text = str(item.get("text") or "").strip()
        source = item.get("source")
        if isinstance(source, str):
            source = {"title": source, "url": None, "no_public_url": True}
        if not text or not isinstance(source, dict) or not source.get("title"):
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        facts.append({"text": text, "source": source})
    return facts


def build_narrative_script(topic, research_result=None, candidate_facts=None,
                           target_words=150, fmt="short"):
    """Build a paced, curiosity-led script from sourced facts only.

    The script uses an opening detail, escalating evidence beats, short
    curiosity bridges, and a closing question. Bridges are framing, not
    factual claims. If research is sparse, it says so instead of padding
    the narration with generic or invented material.
    """
    research_result = research_result or {}
    facts = _narrative_facts(research_result, candidate_facts)
    if not facts:
        message = (
            f"There is not enough sourced information here to tell a reliable "
            f"story about {topic}. Add verified facts with their sources, or "
            "enable research and try again."
        )
        return {
            "hook": message, "beats": [], "sections": [], "cta": "",
            "text": message, "word_count": len(message.split()),
            "format": fmt, "style": "narrative", "sources": [],
            "facts_used": [], "needs_research": True,
            "needs_more_research": True,
            "notes": "No sourced facts were available; this is a research notice, not publishable narration.",
        }

    shock = research_result.get("shock_candidate") or {}
    shock_text = (shock.get("text") or "").strip()
    opening_index = next((i for i, f in enumerate(facts)
                          if shock_text and f["text"] == shock_text), 0)
    opening = facts[opening_index]
    ordered = [opening] + [f for i, f in enumerate(facts) if i != opening_index]
    # Shorts move quickly. For long-form, choose enough sourced sentences
    # to approach the requested run time; if the source cannot support it,
    # preserve the shortfall rather than fabricate padding.
    if fmt == "short":
        ordered = ordered[:4]
    else:
        selected = []
        estimated_words = 40  # hook + payoff + closing bridge
        for fact in ordered[:60]:
            selected.append(fact)
            estimated_words += len(fact["text"].split()) + 15
            if estimated_words >= max(1200, target_words):
                break
        ordered = selected
    bridges = [
        "Now set that beside the next sourced detail.",
        "Hold that thought; here is another fact from the record.",
        "The next line gives us a different detail to weigh.",
        "Before drawing a conclusion, look at what follows.",
        "Keep that question in mind as we add the next piece.",
        "Now move to the next part of the source.",
        "Here is one more detail to compare with the first.",
        "And the record gives us another point to consider.",
    ]
    curiosity_loops = [
        "What does the next source add?",
        "How does the next detail fit?",
        "What should we compare it with?",
        "Does the record give us another angle?",
        "What can the next fact help us test?",
        "Which part of the story is still missing?",
    ]
    sections, beats = [], []
    for i, fact in enumerate(ordered):
        lead = ("Start with this sourced detail: " if i == 0
                else bridges[(i - 1) % len(bridges)] + " ")
        line = lead + fact["text"]
        # Varied short questions create forward motion without adding claims.
        if i < len(ordered) - 1:
            line += " " + curiosity_loops[i % len(curiosity_loops)]
        beats.append(line)
        title = "The opening detail" if i == 0 else f"Evidence detail {i + 1}"
        sections.append({"title": title,
                         "text": line, "tier": "KNOWN",
                         "facts": [fact["text"]], "sources": [fact["source"]]})
    payoff = ("Here is the clearest supported takeaway: "
              f"{ordered[-1]['text']}")
    sections.append({"title": "The evidence-backed payoff", "text": payoff,
                     "tier": "KNOWN", "facts": [ordered[-1]["text"]],
                     "sources": [ordered[-1]["source"]]})
    next_episode_tease = (
        f"Next, let us ask what another reliable source could add about {topic}."
    )
    cta = (f"That is what the available evidence supports about {topic}; "
           "the gaps are worth keeping visible, not filling with guesses. "
           f"Which detail would you investigate next? {next_episode_tease}")
    hook = (f"{opening['text']} But what does that detail actually tell us? "
            "Let us follow the evidence, one piece at a time." if len(ordered) > 1 else
            f"{opening['text']} What can we responsibly conclude from that?")
    # The opening fact is sourced; the question creates a curiosity gap
    # without promising a twist the evidence may not support.
    beats[0] = hook
    sections[0]["text"] = hook
    text = " ".join([hook] + beats[1:] + [payoff, cta])
    sources = normalize_sources([f["source"] for f in ordered])
    source_map = [{"fact": f["text"], "source": f["source"]} for f in ordered]
    minimum = 120 if fmt == "short" else 1200
    return {
        "hook": hook, "beats": beats, "sections": sections,
        "payoff": payoff, "next_episode_tease": next_episode_tease,
        "chapters": [s["title"] for s in sections] if fmt == "long" else [],
        "cta": cta, "text": text, "word_count": len(text.split()),
        "format": fmt, "style": "narrative", "sources": sources,
        "research_provider": research_result.get("provider", "none"),
        "research_query": research_result.get("query", ""),
        "research_page_title": research_result.get("page_title", ""),
        "facts_used": source_map, "needs_research": False,
        "needs_more_research": len(text.split()) < minimum,
        "notes": ("Narrative framing may build suspense, but concrete claims are limited to the sourced fact lines. "
                  "Verify each source and collect more evidence before expanding a long-form script."),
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
    # Enrich the first KNOWN section with verified facts (sourced).
    facts = research.get("facts") or []
    for section in script.get("sections", []):
        if section.get("tier") == "KNOWN" and facts:
            addition = " ".join(f["text"] for f in facts[:3])
            section["text"] = (section.get("text", "") + " " + addition).strip()
            break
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
                        help="Script style: general, narrative (sourced, suspense-led), or history_mystery. "
                             "Empty = configured style or auto-detect from niche.")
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
    style = args.style or config.get("script_style", "")
    if not style:
        first_niche = ((config.get("niches") or [config.get("niche", "")])[0]
                       if (config.get("niches") or config.get("niche")) else "")
        lowered = (first_niche or "").lower()
        style = "history_mystery" if ("history" in lowered and "myster" in lowered) else "general"
    if style not in {"general", "narrative", "history_mystery"}:
        raise SystemExit(f"Unsupported script style: {style}")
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
    unverified_fallbacks = []
    for cand in candidates:
        rank = len(scripts) + 1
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
        if style == "narrative":
            script = build_narrative_script(
                topic, target_words=target, fmt=args.format,
                candidate_facts=cand.get("facts"))
        else:
            script = builder(topic, hook_style=hook_style, target_words=target, **extra)
        # Free Wikipedia/Wikidata research fills real sources + a sourced
        # shock hook when the candidate did not supply them. Enabled by
        # default (config research_enabled): without it the daily run
        # ships the placeholder and QA blocks. Network failure is
        # non-fatal — research_topic returns empty and the placeholder
        # (and the QA block) remain.
        if research_enabled and style in {"history_mystery", "narrative"}:
            try:
                from src.research import research_topic
            except ImportError:
                from research import research_topic
            research_result = research_topic(topic, config)
            if style == "history_mystery":
                apply_research(script, research_result)
            else:
                script = build_narrative_script(
                    topic, research_result=research_result,
                    candidate_facts=cand.get("facts"), target_words=target,
                    fmt=args.format)
        script.setdefault("dropped_unverified", [])
        # Hook A/B variants: the review-preferred style is the hook; the
        # other phrasings are kept so the creator can swap them.
        variants = hook_variants(topic)
        item = {
            "rank": rank,
            "topic": topic,
            "source_url": cand.get("url", ""),
            "source_channel": cand.get("channel", ""),
            "original_script": True,
            "hook_style": hook_style,
            "hook_variants": variants,
            "style": script.get("style", style),
            **script,
        }
        if (research_enabled and style in {"history_mystery", "narrative"}
                and (script.get("needs_research") or
                     (style == "history_mystery" and not script.get("shock_hook")))):
            unverified_fallbacks.append(item)
            print(f"Skipping candidate without usable sourced facts/hook: {topic}")
            continue
        scripts.append(item)
        if len(scripts) >= args.count:
            break
    if not scripts:
        # Preserve a loud QA failure if no candidate could be verified.
        scripts = unverified_fallbacks[:args.count]
    for rank, item in enumerate(scripts, start=1):
        item["rank"] = rank
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(scripts, fh, indent=2)
    for item in scripts:
        print(f"#{item['rank']} [{item['format']}] {item['topic']} — {item['word_count']} words")
    print(f"Wrote {len(scripts)} {args.format} scripts to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
