"""Thumbnail generator (PIL/ffmpeg, no paid API, no copied art).

Design: bold, high-contrast, large focal crop from the video's own
visual, max 3-4 huge words. The words come from the episode title or
hook, not from a stock clickbait line. A before/after split is drawn
only when the script actually talks about a before and an after.

Two variants per video (different text + focal crop) so the creator
can A/B pick in the review queue; both are logged to data/seo.json
by run.py (see src/seo.py --thumbnails-file).

HARD RULE — enforced by validate_claim() below, in code and in README:
the thumbnail must match something actually in the video. No fake
results, no fake money amounts, no person/object that isn't in the
content, no misleading shock claims. Misleading thumbnails risk
YouTube strikes and viewer distrust. The generator REFUSES any
thumbnail text whose claim is not in the script and falls back to a
truthful curiosity line (topic-based, no invented claim):
- A "$X" amount in the text must appear in the script text.
- A "#N" claim must refer to a real numbered item (beat/section N
  must exist in the script).
- Any other content word in the text must appear in the script or
  the topic (generic curiosity words like "stop", "believe", "this"
  are exempt — they make no factual claim).
If validation fails, the refused text and the fallback are printed,
so the refusal is visible, not silent.

Originality rule: a thumbnail uses ONLY this project's own visuals
(the HD stock image/clip frame, or a frame from the project's own
rendered video). Never another creator's thumbnail, never copyrighted
art or characters. If no own visual is available, the fallback is a
plain dark gradient with text — still original.

QA check (check_thumbnail): the file must exist, be exactly the
expected size (not low-res), and not be blank (pixel standard
deviation above a small threshold — a solid-colour image fails).
"""

import argparse
import json
import os
import re
import subprocess
import sys

GENERIC_WORDS = {
    "you", "won't", "wont", "believe", "stop", "doing", "this", "the",
    "mistake", "secret", "why", "how", "what", "nobody", "tells",
    "big", "fix", "revealed", "truth", "real", "finally", "shocking",
    "a", "an", "and", "is", "it", "in", "for", "your",
}


def focal_from_energy(column_energy):
    """Pick a horizontal focal fraction (0..1) from per-column visual
    energy. Pure function (unit-testable without PIL): the focal point is
    the energy-weighted centroid, biased toward the strongest region so a
    face/object off-centre is kept in frame instead of cropped away."""
    if not column_energy or sum(column_energy) <= 0:
        return 0.5
    n = len(column_energy)
    if max(column_energy) == min(column_energy):
        return 0.5  # uniform energy: no subject to bias toward, keep centre
    total = sum(column_energy)
    centroid = sum(i * e for i, e in enumerate(column_energy)) / total
    peak = max(range(n), key=lambda i: column_energy[i])
    # Blend centroid (stable) with the peak (sharp subject) 60/40.
    frac = (0.6 * centroid + 0.4 * peak) / max(1, n - 1)
    return max(0.0, min(1.0, frac))


def _column_energy(image, cols=32):
    """Per-column luminance variance (a cheap saliency proxy: edges and
    detail = high energy). Downsamples for speed; no heavy deps."""
    small = image.convert("L").resize((cols, max(2, image.height * cols // max(1, image.width))))
    pixels = list(small.getdata())
    w, h = small.size
    energy = []
    for x in range(w):
        col = [pixels[y * w + x] for y in range(h)]
        mean = sum(col) / len(col)
        energy.append(sum((p - mean) ** 2 for p in col) / len(col))
    return energy


def _fill_crop(image, width, height, focal="center"):
    from PIL import Image
    iw, ih = image.size
    scale = max(width / iw, height / ih)
    resized = image.resize((int(iw * scale) + 1, int(ih * scale) + 1), Image.LANCZOS)
    if focal == "saliency":
        frac = focal_from_energy(_column_energy(image))
        left = int((resized.width - width) * frac)
        left = max(0, min(left, resized.width - width))
    elif focal == "left":
        left = max(0, (resized.width - width) // 4)
    elif focal == "right":
        left = max(0, 3 * (resized.width - width) // 4)
    else:
        left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def grab_frame(video, at_seconds=0.5):
    """Grab one frame from the rendered video (own content only)."""
    out = video + ".thumb_frame.jpg"
    subprocess.run(["ffmpeg", "-y", "-ss", str(at_seconds), "-i", video,
                    "-frames:v", "1", out],
                   capture_output=True, check=True)
    return out


def validate_claim(text, script_text, topic="", n_items=None):
    """Return (ok, reason). Refuses claims not backed by the script.

    - $ amounts must appear in the script.
    - #N must be <= the number of real items (beats/sections), when known.
    - Other content words must appear in the script or the topic.
    Generic curiosity words are exempt (they claim nothing factual).
    """
    script_lower = (script_text or "").lower()
    topic_words = set(re.findall(r"[a-z']+", (topic or "").lower()))
    for amount in re.findall(r"\$\s?[\d,]+(?:\.\d+)?", text):
        normalized = amount.replace(" ", "")
        if normalized not in script_lower and amount.lower() not in script_lower:
            return False, f"money amount {amount!r} is not in the script"
    for num in re.findall(r"#(\d+)", text):
        n = int(num)
        marker = f"#{num}"
        if n_items is not None and n > n_items:
            return False, f"#{n} does not exist (script has {n_items} items)"
        if marker not in script_lower and marker not in (topic or "").lower():
            return False, f"{marker} is not a numbered point in the script or topic"
    for raw in re.findall(r"[a-z0-9']+", text.lower()):
        word = raw.strip("'\"")
        if not word or word in GENERIC_WORDS or word in topic_words or len(word) <= 2:
            continue
        # Whole-word match: a substring test let "art" pass inside "start",
        # weakening the truth check.
        if not re.search(r"\b" + re.escape(word) + r"\b", script_lower):
            return False, f"word {word!r} is not in the script/topic"
    return True, "claim matches the script"


def fallback_line(topic):
    """Truthful curiosity line: topic words + a neutral hook, max 4 words,
    no claim. 'Fix' read oddly for non-how-to niches (e.g. 'Lost Cities
    Fix'), so use a question instead."""
    words = [w for w in re.findall(r"[A-Za-z']+", topic or "")][:3]
    if not words:
        return "What Happened?"
    return " ".join(words[:3]) + "?"


_EDGE_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "at", "by",
    "with", "from", "into", "over",
}


def _line_from(text, limit=4):
    """Up to `limit` words, without a leading or trailing stopword."""
    words = re.findall(r"[A-Za-z0-9']+", text or "")[:limit]
    while words and words[-1].lower() in _EDGE_STOP:
        words.pop()
    while words and words[0].lower() in _EDGE_STOP:
        words.pop(0)
    return " ".join(words)


def curiosity_lines(topic, script_text, n_items=None, title="", hook=""):
    """Two accurate lines from the title and the hook, max 4 words each.

    Stock lines such as "You Won't Believe #3" or "Stop Doing This" are
    not generated. A candidate that fails validate_claim falls back to
    the topic so the thumbnail cannot invent a claim.
    """
    candidates = []
    for source in (title, hook, topic):
        line = _line_from(source, 4)
        if line and line not in candidates:
            candidates.append(line)
    if not candidates:
        candidates.append(fallback_line(topic))
    checked = []
    for line in candidates:
        ok, _reason = validate_claim(line, script_text, topic=topic, n_items=n_items)
        chosen = line if ok else fallback_line(topic)
        if chosen not in checked:
            checked.append(chosen)
    while len(checked) < 2:
        fallback = fallback_line(topic)
        checked.append(fallback if fallback not in checked else checked[0])
        if checked[-1] == checked[0] and len(checked) >= 2:
            break
    return checked[:2]


def make_thumbnail(text, output, image=None, video=None, fmt="long",
                   script_text="", topic="", n_items=None,
                   focal="center", accent=(255, 203, 5),
                   before_after=False, brand=None, preserve=False):
    from PIL import Image, ImageDraw, ImageFont
    # Brand kit: accent colour + font fall back to the channel defaults
    # when no brand is supplied, so thumbnails match the video cards.
    font_name = "DejaVuSans-Bold.ttf"
    if brand is not None:
        try:
            from src.brand import font_file, hex_to_rgb
        except ImportError:
            from brand import font_file, hex_to_rgb
        accent = hex_to_rgb(getattr(brand, "accent", "#FFCB05"), accent)
        font_name = font_file(getattr(brand, "font", "DejaVu Sans"))
    width, height = (1280, 720) if fmt == "long" else (1080, 1920)
    # Validate the claim BEFORE drawing; refuse + fall back visibly.
    ok, reason = validate_claim(text, script_text, topic=topic, n_items=n_items)
    if not ok:
        fallback = fallback_line(topic)
        print(f"THUMBNAIL CLAIM REFUSED: {text!r} — {reason}. "
              f"Falling back to truthful line {fallback!r}.")
        text = fallback
    # Explicit thumbnail lines are drawn as given. Generated lines stay
    # at four words so a title does not become a paragraph.
    words = (text or "").split()
    short_text = text.strip() if preserve else " ".join(words[:4])
    if image and os.path.exists(image):
        base = Image.open(image).convert("RGB")
        canvas = _fill_crop(base, width, height, focal=focal)
    elif video and os.path.exists(video):
        frame = grab_frame(video)
        canvas = _fill_crop(Image.open(frame).convert("RGB"), width, height, focal=focal)
    else:
        # Original fallback: dark gradient, no borrowed art.
        canvas = Image.new("RGB", (width, height), (15, 23, 42))
        for y in range(height):
            shade = int(15 + (30 - 15) * y / max(height - 1, 1))
            ImageDraw.Draw(canvas).line([(0, y), (width, y)], fill=(shade, 30, 80))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    band_h = height // 3
    draw.rectangle([0, height - band_h, width, height], fill=(0, 0, 0, 160))
    # Bright accent strip across the top of the text band.
    draw.rectangle([0, height - band_h, width, height - band_h + 14], fill=accent + (255,))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(canvas)
    if before_after:
        # Only drawn when the script supports a before/after contrast
        # (caller checks for before/after language in the script).
        mid = width // 2
        draw.line([(mid, 0), (mid, height - band_h)], fill="white", width=6)
        try:
            small = ImageFont.truetype("DejaVuSans-Bold.ttf", 36)
        except OSError:
            small = ImageFont.load_default()
        draw.text((20, 20), "BEFORE", font=small, fill="white",
                  stroke_width=3, stroke_fill="black")
        draw.text((mid + 20, 20), "AFTER", font=small, fill="white",
                  stroke_width=3, stroke_fill="black")
    try:
        font = ImageFont.truetype(font_name, 92 if fmt == "long" else 84)
    except OSError:
        font = ImageFont.load_default()
    # Wrap the (max 4) words into at most 2 lines.
    lines, current = [], ""
    for word in short_text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) > width - 80 and current:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    lines = lines[:3]
    line_h = 100 if fmt == "long" else 96
    total_h = len(lines) * line_h
    y = height - band_h + (band_h - total_h) // 2 + 10
    for line in lines:
        text_w = draw.textlength(line, font=font)
        x = (width - text_w) / 2
        # Strong outline + shadow for clickbait legibility.
        draw.text((x + 4, y + 4), line, font=font, fill="black",
                  stroke_width=8, stroke_fill="black")
        draw.text((x, y), line, font=font, fill="white",
                  stroke_width=8, stroke_fill="black")
        y += line_h
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    canvas.save(output)
    print(f"Thumbnail -> {output} ({width}x{height}, text: {short_text!r}, "
          f"focal: {focal}, accent: {accent})")
    return short_text


def generate_variants(topic, script_text, outdir, slug, image=None,
                      video=None, fmt="long", n_items=None, custom_text="",
                      brand=None, title="", hook="", rank=1):
    """Generate 2 A/B variants. Returns list of (path, text, qa_ok, qa_detail).

    Variant A uses a saliency-aware focal crop (keeps the subject in
    frame) and the brand accent; variant B uses a side crop + the brand's
    alternate accent. Both carry the brand font so they match the cards."""
    before_after = ("before" in (script_text or "").lower()
                    and "after" in (script_text or "").lower())
    lines = curiosity_lines(topic, script_text, n_items, title=title or topic, hook=hook)
    if custom_text:
        lines = [custom_text, lines[1] if len(lines) > 1 else fallback_line(topic)]
    alt_accent = (227, 53, 13)
    if brand is not None:
        try:
            from src.brand import hex_to_rgb
        except ImportError:
            from brand import hex_to_rgb
        alt_accent = hex_to_rgb(getattr(brand, "accent_alt", "#E3350D"), alt_accent)
    specs = [
        ("a", lines[0], "saliency", (255, 203, 5)),  # brand accent, subject crop
        ("b", lines[1], "left", alt_accent),         # alt accent, side crop
    ]
    results = []
    for suffix, line, focal, accent in specs:
        path = os.path.join(outdir, f"{fmt}-{int(rank):02d}-{slug}-thumb-{suffix}.png")
        drawn = make_thumbnail(line, path, image=image, video=video, fmt=fmt,
                               script_text=script_text, topic=topic, n_items=n_items,
                               focal=focal, accent=accent, before_after=before_after,
                               brand=brand, preserve=bool(custom_text and line == custom_text))
        ok, detail = check_thumbnail(path, fmt=fmt)
        print(f"Thumbnail QA {'PASS' if ok else 'FAIL'} (variant {suffix}): {detail}")
        results.append({"path": path, "text": drawn, "variant": suffix,
                        "qa_ok": ok, "qa_detail": detail})
    return results


def check_thumbnail(path, fmt="long"):
    """QA: exists, exact expected size, not blank. Returns (ok, detail)."""
    import statistics

    from PIL import Image
    want = (1280, 720) if fmt == "long" else (1080, 1920)
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False, "missing or empty"
    try:
        image = Image.open(path).convert("L")
    except Exception as exc:
        return False, f"unreadable: {exc}"
    if image.size != want:
        return False, f"size {image.size} != expected {want} (low-res/wrong size)"
    pixels = list(image.resize((64, 64)).getdata())
    std = statistics.pstdev(pixels)
    if std < 5:
        return False, f"blank/near-solid image (pixel stddev {std:.1f})"
    return True, f"{image.size}, pixel stddev {std:.1f} (not blank)"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--text", default="", help="Thumbnail words (max 4 used).")
    parser.add_argument("--output", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--video", default="")
    parser.add_argument("--format", default="long", choices=["long", "short"])
    parser.add_argument("--check", default="", help="Only QA-check this existing file.")
    parser.add_argument("--script-text", default="",
                        help="Script text to validate thumbnail claims against.")
    parser.add_argument("--topic", default="")
    parser.add_argument("--variants", action="store_true",
                        help="Generate 2 A/B variants instead of one thumbnail.")
    parser.add_argument("--slug", default="video")
    parser.add_argument("--outdir", default="data/thumbnails")
    args = parser.parse_args(argv)
    if args.check:
        ok, detail = check_thumbnail(args.check, fmt=args.format)
        print(f"Thumbnail QA {'PASS' if ok else 'FAIL'}: {args.check} — {detail}")
        return 0 if ok else 1
    if args.variants:
        n_items = None
        if args.script_text:
            # Beats/sections: count of section-like markers is unknown
            # here, so use 3 (Shorts) / 6 (long) only when the caller
            # did not supply --text with a #N claim; validation of #N
            # without n_items falls back to script text presence.
            n_items = None
        results = generate_variants(args.topic, args.script_text, args.outdir,
                                    args.slug, image=args.image or None,
                                    video=args.video or None, fmt=args.format,
                                    n_items=n_items, custom_text=args.text,
                                    title=args.topic, hook=args.script_text)
        print(json.dumps(results, indent=2))
        return 0 if all(r["qa_ok"] for r in results) else 1
    if not args.output:
        print("ERROR: --output is required unless --variants or --check.",
              file=sys.stderr)
        return 1
    make_thumbnail(args.text, args.output, image=args.image or None,
                   video=args.video or None, fmt=args.format,
                   script_text=args.script_text, topic=args.topic)
    ok, detail = check_thumbnail(args.output, fmt=args.format)
    print(f"Thumbnail QA {'PASS' if ok else 'FAIL'}: {detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
