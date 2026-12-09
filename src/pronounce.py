"""Pronunciation lexicon applied before TTS.

Historical names stay spelled correctly in scripts and captions. The
lexicon swaps them for a single-word respelling only in the string sent
to Kokoro or Edge TTS. data/pronunciations.yaml is the shipped list.
"""

import os
import re


def load_lexicon(path="data/pronunciations.yaml"):
    """Return (term, spoken) pairs, longest term first.

    Accepts a flat YAML mapping. Missing file or unreadable YAML yields
    an empty list so narration still runs.
    """
    if not path or not os.path.exists(path):
        return []
    entries = []
    try:
        import yaml
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        if isinstance(data, dict):
            raw = data.get("lexicon", data)
            if isinstance(raw, dict):
                entries = [(str(k), str(v)) for k, v in raw.items()
                           if k and v and not str(k).startswith("#")]
            elif isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("term") and item.get("say"):
                        entries.append((str(item["term"]), str(item["say"])))
    except Exception:
        entries = _load_lexicon_fallback(path)
    entries = [(term, say) for term, say in entries if " " not in say.strip()]
    entries.sort(key=lambda pair: len(pair[0]), reverse=True)
    return entries


def _load_lexicon_fallback(path):
    entries = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            term, _, say = stripped.partition(":")
            term, say = term.strip().strip("\"'"), say.strip().strip("\"'")
            if term and say:
                entries.append((term, say))
    return entries


def merge_lexicon(entries, override):
    """Overlay creative.pronunciations onto the file lexicon. Override wins."""
    extra = []
    for term, say in (override or {}).items():
        term, say = str(term).strip(), str(say).strip()
        if term and say and " " not in say:
            extra.append((term, say))
    replaced = {term.lower() for term, _say in extra}
    merged = [(term, say) for term, say in (entries or []) if term.lower() not in replaced]
    merged.extend(extra)
    merged.sort(key=lambda pair: len(pair[0]), reverse=True)
    return merged


def speakable(say):
    """Lowercase all-caps syllables so Kokoro does not spell the letters.

    "TUN-hime" becomes "tun-hime". Mixed-case forms such as "Koofoo" are
    left alone. No replacement should contain an all-caps token.
    """
    def lower_caps(match):
        token = match.group(0)
        if len(token) >= 2 and token.isupper():
            return token.lower()
        return token
    return re.sub(r"[A-Za-z']+", lower_caps, str(say or ""))


def apply_lexicon(text, entries):
    """Replace whole-word lexicon hits with their spoken form.

    `entries` is the list from load_lexicon (already longest-first).
    Spoken forms are single tokens so the word count stays the same.
    All-caps syllables are lowercased before they reach Kokoro.
    """
    out = text or ""
    for term, say in entries or []:
        if not term or not say:
            continue
        spoken = speakable(say)
        pattern = re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
        out = pattern.sub(lambda _match, spoken=spoken: spoken, out)
    return out


def restore_display_words(words, display_text, spoken_text):
    """Put written spellings back onto TTS timing tokens.

    Only tokens that exactly match a replaced spoken form are restored,
    and only when the display and spoken strings still have the same
    number of whitespace-separated words. Otherwise the timings are
    returned unchanged (captions stay on whatever the engine emitted).
    """
    if not words:
        return words
    display = (display_text or "").split()
    spoken = (spoken_text or "").split()
    if len(display) != len(spoken):
        return words
    mapping = {}
    for shown, said in zip(display, spoken, strict=True):
        if shown != said:
            mapping[said] = shown
            mapping[said.strip(".,!?;:")] = shown
    if not mapping:
        return words
    restored = []
    for word in words:
        text = str(word.get("text", ""))
        key = text.strip()
        bare = key.strip(".,!?;:")
        if key in mapping:
            text = mapping[key]
        elif bare in mapping:
            suffix = key[len(bare):] if key.startswith(bare) else ""
            shown = mapping[bare]
            text = shown if shown.endswith(suffix) or not suffix else shown + suffix
        restored.append({**word, "text": text})
    return restored
