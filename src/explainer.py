"""Premium explainer renderer: 2D cartoon scenes + real archival media, fact-gated.

    python -m src.explainer episodes/<id>            # full render
    python -m src.explainer episodes/<id> --check    # fact/rights gate only
    python -m src.explainer episodes/<id> --scenes 1-4 --out /tmp/proof

An explainer package is an ``episode.json`` with ``research.claims`` (each claim
classified KNOWN / DEBATED / UNKNOWN with real sources), ``audit`` approvals and
an ``explainer`` block listing scenes. Every scene carries its narration, the
claim ids that narration rests on, and one visual:

* ``cartoon`` - an original illustration committed with the package
  (``ai_generated: true``). It is always labelled ILLUSTRATION on screen.
* ``photo`` - a real photograph (archival or museum) with licence, credit and
  source page. Downloaded from ``url`` when ``file`` is not present.
* ``footage`` - real video (research animation, archive film, stock) with the
  same rights fields, trimmed with ``start``.
* ``title`` - a cartoon title card (spinning gear cut-out over a backdrop).

The gate refuses to render when any narrated scene lacks claims, any KNOWN
claim lacks a non-lead source (Wikipedia/YouTube/Reddit/blogs are leads only),
a DEBATED/UNKNOWN claim is narrated without hedging, the package is not
approved, or a real asset lacks an allowed licence. A cartoon can illustrate a
sourced fact; it can never be presented as evidence, so the label is burned in.

Rendering is pure Python (Pillow + numpy) piping frames into ffmpeg, so it runs
on a $0 GitHub Actions runner. Narration uses the channel's locked Kokoro voice
through ``src.narrate.narrate_kokoro``.
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import urllib.request
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(ROOT, "assets", "fonts")
FPS = 30
XFADE = 0.45          # seconds of cross-dissolve into each scene
ASIDE_MAX_WORDS = 20  # host asides may skip claim_ids but must stay short and fact-free
LEAD_IN = 0.30        # silence before narration starts in a scene
TAIL = 0.55           # breath after narration ends
USER_AGENT = "DeepScanExplainer/1.0 (https://github.com/anonalien420-cyber/faceless-creator)"

FORMATS = {"long": (1920, 1080), "short": (1080, 1920)}

ACCENT = (232, 178, 76)       # warm ochre
INK = (14, 22, 30)
CREAM = (246, 238, 222)

_LEAD_URL = re.compile(
    r"wikipedia\.org|wikidata\.org|youtube\.com|youtu\.be|reddit\.com|"
    r"blogspot\.|wordpress\.com|medium\.com|\bblog\b", re.IGNORECASE)
_HEDGE = re.compile(
    r"\b(may|might|could|possibly|perhaps|unclear|unknown|debated|disputed|"
    r"uncertain|suspect|suggests?|proposed|points? to|no one knows|"
    r"nobody knows|not proven|still don't know|still do not know|"
    r"remains? (?:unknown|a mystery|unproven))\b", re.IGNORECASE)
_ALLOWED_LICENSE = re.compile(
    r"public\s*domain|\bpd\b|cc0|cc[ -]by(?:[ -]sa)?|creative commons attribution|"
    r"pexels license|pixabay (?:content )?license|no known copyright", re.IGNORECASE)
_BANNED_LICENSE = re.compile(r"\bnc\b|non-?commercial|\bnd\b|no-?deriv|all rights reserved",
                             re.IGNORECASE)


# --------------------------------------------------------------------------
# Package + gate
# --------------------------------------------------------------------------

def load_package(path):
    directory = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    with open(os.path.join(directory, "episode.json"), encoding="utf-8") as fh:
        episode = json.load(fh)
    return episode, directory


def source_is_lead(source):
    return bool(_LEAD_URL.search(str(source.get("url") or "")))


def gate(episode):
    """Return a list of blocking problems. Empty list means render is allowed."""
    problems = []
    audit = episode.get("audit") or {}
    if not audit.get("research_approved"):
        problems.append("audit.research_approved is not true")
    if not audit.get("script_approved"):
        problems.append("audit.script_approved is not true")
    claims = {c.get("id"): c for c in (episode.get("research") or {}).get("claims", [])}
    for cid, claim in claims.items():
        cls = claim.get("classification")
        if cls not in {"KNOWN", "DEBATED", "UNKNOWN"}:
            problems.append(f"claim {cid}: classification {cls!r} is not KNOWN/DEBATED/UNKNOWN")
        sources = [s for s in claim.get("sources") or [] if s.get("url")]
        if not sources:
            problems.append(f"claim {cid}: no sources with URLs")
        elif cls == "KNOWN" and all(source_is_lead(s) for s in sources):
            problems.append(f"claim {cid}: KNOWN claim cites only lead sources (Wikipedia etc.)")
    scenes = (episode.get("explainer") or {}).get("scenes") or []
    if not scenes:
        problems.append("explainer.scenes is empty")
    for index, scene in enumerate(scenes, start=1):
        label = scene.get("id") or f"scene {index}"
        narration = (scene.get("narration") or "").strip()
        ids = scene.get("claim_ids") or []
        if narration and not ids:
            if scene.get("aside"):
                # Host asides ("I'm Archie, let's dig in") carry no facts: short and no numbers.
                if len(narration.split()) > ASIDE_MAX_WORDS or re.search(r"\d", narration):
                    problems.append(f"{label}: aside must be <= {ASIDE_MAX_WORDS} words with no numbers "
                                    "(put facts in a sourced scene)")
            else:
                problems.append(f"{label}: narration has no claim_ids")
        for cid in ids:
            if cid not in claims:
                problems.append(f"{label}: cites unknown claim {cid}")
            elif claims[cid].get("classification") in {"DEBATED", "UNKNOWN"} \
                    and not _HEDGE.search(narration):
                problems.append(f"{label}: narrates {claims[cid]['classification']} claim "
                                f"{cid} without hedging language")
        visual = scene.get("visual") or {}
        kind = visual.get("kind")
        if kind not in {"cartoon", "photo", "footage", "title", "host"}:
            problems.append(f"{label}: visual.kind {kind!r} is not cartoon/photo/footage/title/host")
            continue
        if kind == "host":
            if not (episode.get("explainer") or {}).get("host"):
                problems.append(f"{label}: host scene but explainer.host is not set")
            continue
        if kind in {"cartoon", "title"}:
            if not visual.get("ai_generated", False) and not visual.get("original_art", False):
                problems.append(f"{label}: cartoon art must declare ai_generated or original_art")
        else:
            lic = str(visual.get("license") or "")
            if not lic or _BANNED_LICENSE.search(lic) or not _ALLOWED_LICENSE.search(lic):
                problems.append(f"{label}: licence {lic!r} is not PD/CC0/CC BY/CC BY-SA/stock")
            if not visual.get("source_page") and not visual.get("url"):
                problems.append(f"{label}: real asset needs source_page or url")
            if not visual.get("credit"):
                problems.append(f"{label}: real asset needs a credit line")
    return problems


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------

def _download(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=180) as resp, open(dest + ".part", "wb") as fh:
        shutil.copyfileobj(resp, fh)
    os.replace(dest + ".part", dest)
    return dest


def resolve_asset(visual, directory, cache_dir):
    """Local path for a scene visual: committed file first, then cached download."""
    rel = visual.get("file")
    if rel:
        local = rel if os.path.isabs(rel) else os.path.join(directory, rel)
        if os.path.exists(local):
            return local
    url = visual.get("url")
    if not url:
        raise SystemExit(f"Asset missing: {rel!r} and no url to fetch it from.")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", url.rsplit("/", 1)[-1])[-90:]
    dest = os.path.join(cache_dir, hashlib.sha1(url.encode()).hexdigest()[:10] + "_" + name)
    if not os.path.exists(dest):
        print(f"[explainer] downloading {url}")
        _download(url, dest)
    return dest


def _font(name, size):
    path = os.path.join(FONT_DIR, name)
    if os.path.exists(path):
        return ImageFont.truetype(path, size)
    return ImageFont.truetype("DejaVuSans-Bold.ttf", size)


def _load_rgb(path):
    if path.lower().endswith(".webp") or path.lower().endswith((".tif", ".tiff")):
        img = Image.open(path)
    else:
        img = Image.open(path)
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, INK)
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


# --------------------------------------------------------------------------
# Narration
# --------------------------------------------------------------------------

def narrate_scene(text, out_wav, voice, speed, engine="kokoro"):
    """Narrate one scene. Returns (duration_seconds, words[{text,start,end}])."""
    key = hashlib.sha1(f"{engine}|{voice}|{speed}|{text}".encode()).hexdigest()[:12]
    stamp = out_wav + ".key"
    if not (os.path.exists(out_wav) and os.path.exists(stamp)
            and open(stamp).read() == key):
        sys.path.insert(0, ROOT)
        try:
            from src import narrate as nar
        except ImportError:  # pragma: no cover
            import narrate as nar
        spoken = text
        try:
            from src.pronounce import apply_lexicon, load_lexicon
            spoken = apply_lexicon(text, load_lexicon(os.path.join(ROOT, "data", "pronunciations.yaml")))
        except Exception:
            pass
        if engine == "kokoro":
            nar.narrate_kokoro(spoken, voice, out_wav, speed)
        else:
            mp3 = out_wav[:-4] + ".mp3"
            nar.narrate_edge(spoken, voice, mp3, speed)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, "-ar", "24000", out_wav], check=True)
            if os.path.exists(mp3 + ".timings.json"):
                shutil.copy(mp3 + ".timings.json", out_wav + ".timings.json")
        with open(stamp, "w") as fh:
            fh.write(key)
    duration = _probe_duration(out_wav)
    words = []
    tpath = out_wav + ".timings.json"
    if os.path.exists(tpath):
        with open(tpath, encoding="utf-8") as fh:
            words = json.load(fh).get("words") or []
    display = text.split()
    if words and len(words) != len(display):
        words = _realign(display, words, duration)
    elif words:
        words = [dict(w, text=d) for w, d in zip(words, display, strict=False)]
    else:
        words = _even_words(display, duration)
    return duration, words


def _even_words(display, duration):
    total = sum(len(w) + 1 for w in display) or 1
    t, out = 0.0, []
    for w in display:
        d = duration * (len(w) + 1) / total
        out.append({"text": w, "start": t, "end": t + d})
        t += d
    return out


def _realign(display, words, duration):
    """Kokoro tokens split punctuation; map display words onto token timing."""
    tokens = [w for w in words if re.search(r"\w", w.get("text", ""))]
    if not tokens:
        return _even_words(display, duration)
    out, j = [], 0
    for word in display:
        core = re.sub(r"[^\w']", "", word).lower()
        if j < len(tokens):
            tok = tokens[j]
            start, end = tok["start"], tok["end"]
            joined = re.sub(r"[^\w']", "", tok["text"]).lower()
            while joined != core and len(joined) < len(core) and j + 1 < len(tokens):
                j += 1
                joined += re.sub(r"[^\w']", "", tokens[j]["text"]).lower()
                end = tokens[j]["end"]
            j += 1
            out.append({"text": word, "start": start, "end": end})
        else:
            last = out[-1]["end"] if out else 0.0
            out.append({"text": word, "start": last, "end": min(duration, last + 0.3)})
    return out


def _probe_duration(path):
    res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


# --------------------------------------------------------------------------
# Frame rendering
# --------------------------------------------------------------------------

def _ease(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


MOTIONS = {
    # (zoom_start, zoom_end, (fx0, fy0), (fx1, fy1)) - focus point in 0..1 of the source
    "push_in": (1.04, 1.16, (0.5, 0.5), (0.5, 0.5)),
    "pull_out": (1.18, 1.04, (0.5, 0.5), (0.5, 0.5)),
    "pan_right": (1.14, 1.14, (0.40, 0.5), (0.60, 0.5)),
    "pan_left": (1.14, 1.14, (0.60, 0.5), (0.40, 0.5)),
    "tilt_up": (1.14, 1.14, (0.5, 0.62), (0.5, 0.38)),
    "tilt_down": (1.14, 1.14, (0.5, 0.38), (0.5, 0.62)),
    "drift": (1.08, 1.12, (0.47, 0.5), (0.53, 0.5)),
    "still": (1.02, 1.04, (0.5, 0.5), (0.5, 0.5)),
}


class Frame:
    """Shared per-format overlays (vignette, grain)."""

    def __init__(self, width, height, seed=7):
        self.w, self.h = width, height
        yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
        nx = (xx - width / 2) / (width / 2)
        ny = (yy - height / 2) / (height / 2)
        r = np.sqrt(nx * nx * 0.85 + ny * ny)
        self.vignette = (1.0 - 0.38 * np.clip((r - 0.55) / 0.75, 0, 1) ** 1.6)[..., None]
        rng = np.random.default_rng(seed)
        self.grain = [rng.normal(0, 3.0, (height // 2, width // 2)).astype(np.float32)
                      for _ in range(6)]

    def finish(self, img, n, grade=True):
        arr = np.asarray(img, dtype=np.float32)
        if grade:
            arr = arr * self.vignette
            g = self.grain[(n // 3) % len(self.grain)]  # held grain compresses far better
            g = np.repeat(np.repeat(g, 2, axis=0), 2, axis=1)[: self.h, : self.w]
            arr = arr + g[..., None]
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _cover_transform(src, out_w, out_h, zoom, fx, fy):
    """Affine sample of src so it covers out_w x out_h at `zoom`, centred on focus."""
    sw, sh = src.size
    base = max(out_w / sw, out_h / sh)
    scale = base * zoom
    view_w, view_h = out_w / scale, out_h / scale
    cx = min(max(fx * sw, view_w / 2), sw - view_w / 2)
    cy = min(max(fy * sh, view_h / 2), sh - view_h / 2)
    x0, y0 = cx - view_w / 2, cy - view_h / 2
    inv = 1.0 / scale
    return src.transform((out_w, out_h), Image.AFFINE, (inv, 0, x0, 0, inv, y0),
                         resample=Image.BICUBIC)


class SceneRenderer:
    def __init__(self, scene, asset_path, width, height, duration, cutouts):
        self.scene = scene
        self.visual = scene.get("visual") or {}
        self.kind = self.visual.get("kind")
        self.w, self.h = width, height
        self.duration = duration
        self.motion = MOTIONS.get(self.visual.get("motion") or "push_in", MOTIONS["push_in"])
        self.cutouts = cutouts
        self.asset_path = asset_path
        self.src = None
        self.backdrop = None
        if self.kind in {"cartoon", "photo", "title", "host"} and asset_path:
            img = _load_rgb(asset_path)
            crop = self.visual.get("crop")  # optional [x0, y0, x1, y1] as 0..1 fractions
            if crop:
                cw, ch = img.size
                img = img.crop((int(crop[0] * cw), int(crop[1] * ch), int(crop[2] * cw), int(crop[3] * ch)))
            sw, sh = img.size
            # Keep sources around 1.25x of the frame for crisp bicubic sampling.
            target = max(width / sw, height / sh) * 1.25
            if target < 1:
                img = img.resize((int(sw * target), int(sh * target)), Image.LANCZOS)
            self.src = img
            fit = self.visual.get("fit") or ("contain" if self._aspect_mismatch(img) else "cover")
            self.fit = fit
            if fit == "contain":
                self.backdrop = self._blurred_backdrop(img)
        rng = random.Random(scene.get("id", "x"))
        self.particles = [(rng.random(), rng.random(), rng.uniform(0.6, 1.4), rng.uniform(2, 7))
                          for _ in range(70)]

    def _aspect_mismatch(self, img):
        ar_src = img.size[0] / img.size[1]
        ar_out = self.w / self.h
        return self.kind == "photo" and (ar_src / ar_out < 0.8 or ar_src / ar_out > 1.25)

    def _blurred_backdrop(self, img):
        cover = _cover_transform(img, self.w // 4, self.h // 4, 1.1, 0.5, 0.5)
        cover = cover.filter(ImageFilter.GaussianBlur(12))
        arr = np.asarray(cover, dtype=np.float32) * 0.45
        return Image.fromarray(arr.astype(np.uint8)).resize((self.w, self.h), Image.BILINEAR)

    def base(self, t):
        p = _ease(t / max(self.duration, 0.01))
        z0, z1, f0, f1 = self.motion
        zoom = z0 + (z1 - z0) * p
        fx = f0[0] + (f1[0] - f0[0]) * p
        fy = f0[1] + (f1[1] - f0[1]) * p
        if self.kind == "title":
            return self._title(t, zoom)
        if self.fit == "contain":
            frame = self.backdrop.copy()
            sw, sh = self.src.size
            box_h = int(self.h * 0.84 * (0.97 + 0.05 * p))
            box_w = int(box_h * sw / sh)
            if box_w > self.w * 0.9:
                box_w = int(self.w * 0.9)
                box_h = int(box_w * sh / sw)
            pic = self.src.resize((box_w, box_h), Image.BICUBIC)
            x = (self.w - box_w) // 2
            y = (self.h - box_h) // 2
            if self.visual.get("_host_corner"):
                # leave the right side to the host and the bottom to the captions
                box_h = int(self.h * 0.72 * (0.97 + 0.05 * p))
                box_w = int(box_h * sw / sh)
                if box_w > self.w * 0.60:
                    box_w = int(self.w * 0.60)
                    box_h = int(box_w * sh / sw)
                pic = self.src.resize((box_w, box_h), Image.BICUBIC)
                x = int(self.w * 0.45) - box_w // 2
                y = int(self.h * 0.42) - box_h // 2
            shadow = Image.new("L", (box_w + 60, box_h + 60), 0)
            ImageDraw.Draw(shadow).rectangle((30, 30, box_w + 30, box_h + 30), fill=170)
            shadow = shadow.filter(ImageFilter.GaussianBlur(18))
            frame.paste((0, 0, 0), (x - 30, y - 18), shadow)
            frame.paste(CREAM, (x - 8, y - 8, x + box_w + 8, y + box_h + 8))
            frame.paste(pic, (x, y))
            return frame
        return _cover_transform(self.src, self.w, self.h, zoom, fx, fy)

    def _title(self, t, zoom):
        frame = _cover_transform(self.src, self.w, self.h, zoom, 0.5, 0.5)
        frame = frame.filter(ImageFilter.GaussianBlur(6))
        arr = np.asarray(frame, dtype=np.float32) * 0.30
        frame = Image.fromarray(arr.astype(np.uint8))
        gear = self.cutouts.get("gear")
        if gear is not None:
            size = int(min(self.w, self.h) * 0.44)
            g = gear.resize((size, size), Image.LANCZOS).rotate(-t * 18, resample=Image.BICUBIC)
            alpha = min(1.0, t / 0.6)
            a = g.split()[-1].point(lambda v: int(v * alpha))
            frame.paste(g, ((self.w - size) // 2, int(self.h * 0.36 - size / 2)), a)
        frame = frame.convert("RGBA")
        layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        title = self.visual.get("title_text") or ""
        sub = self.visual.get("subtitle_text") or ""
        f1 = _font("Montserrat-ExtraBold.ttf", int(self.h * 0.082))
        f2 = _font("Montserrat-Bold.ttf", int(self.h * 0.030))
        k = _ease((t - 0.3) / 0.7)
        if title:
            while draw.textlength(title, font=f1) > self.w * 0.9:
                f1 = _font("Montserrat-ExtraBold.ttf", f1.size - 4)
            tw = draw.textlength(title, font=f1)
            y = int(self.h * 0.64 + (1 - k) * 24)
            draw.text(((self.w - tw) / 2 + 4, y + 5), title, font=f1, fill=(0, 0, 0, int(200 * k)))
            draw.text(((self.w - tw) / 2, y), title, font=f1, fill=CREAM + (int(255 * k),))
            rule = int(self.w * 0.12 * k)
            ry = y + f1.size + int(self.h * 0.035)
            draw.rectangle((self.w // 2 - rule, ry, self.w // 2 + rule, ry + 4), fill=ACCENT + (255,))
            if sub:
                sw = draw.textlength(sub, font=f2)
                draw.text(((self.w - sw) / 2, ry + int(self.h * 0.03)), sub, font=f2,
                          fill=ACCENT + (int(255 * k),))
        frame.alpha_composite(layer)
        return frame.convert("RGB")

    def fx(self, frame, t):
        effects = self.visual.get("fx") or []
        if not effects and not self.visual.get("gear_overlay"):
            return frame
        layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for (px, py, speed, size) in self.particles:
            if "bubbles" in effects:
                y = (py - t * 0.07 * speed) % 1.0
                x = px + 0.006 * math.sin(t * 2 + py * 20)
                r = size * 0.8
                cx, cy = x * self.w, y * self.h
                d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(220, 240, 255, 120), width=2)
            if "dust" in effects:
                y = (py + t * 0.012 * speed) % 1.0
                x = (px + t * 0.008 * speed) % 1.0
                r = size * 0.35
                a = int(60 + 50 * math.sin(t * speed * 2 + px * 9))
                cx, cy = x * self.w, y * self.h
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 236, 200, max(0, a)))
            if "stars" in effects:
                a = int(90 + 90 * math.sin(t * speed * 3 + px * 40))
                cx, cy = px * self.w, py * self.h * 0.6
                d.ellipse((cx - 1.5, cy - 1.5, cx + 1.5, cy + 1.5), fill=(255, 255, 240, max(0, a)))
        if "light_rays" in effects:
            for i in range(4):
                x = self.w * (0.25 + 0.18 * i) + 40 * math.sin(t * 0.5 + i)
                a = int(26 + 14 * math.sin(t * 0.9 + i * 1.7))
                d.polygon([(x - 30, 0), (x + 30, 0), (x + 220, self.h), (x + 80, self.h)],
                          fill=(200, 235, 255, a))
        if "flicker" in effects:
            a = int(18 + 16 * math.sin(t * 9) * math.sin(t * 3.3))
            d.rectangle((0, 0, self.w, self.h), fill=(255, 190, 110, max(0, a)))
        frame = frame.convert("RGBA")
        frame.alpha_composite(layer)
        gear_spec = self.visual.get("gear_overlay")
        if gear_spec and self.cutouts.get("gear") is not None:
            size = int(self.h * gear_spec.get("size", 0.35))
            g = self.cutouts["gear"].resize((size, size), Image.LANCZOS)
            g = g.rotate(-t * gear_spec.get("speed", 12), resample=Image.BICUBIC)
            a = g.split()[-1].point(lambda v: int(v * gear_spec.get("opacity", 0.85)))
            frame.paste(g, (int(self.w * gear_spec.get("x", 0.8) - size / 2),
                            int(self.h * gear_spec.get("y", 0.5) - size / 2)), a)
        return frame.convert("RGB")


class FootageReader:
    def __init__(self, path, start, width, height, duration, speed=1.0):
        self.w, self.h = width, height
        vf = (f"setpts={1/speed:.4f}*PTS,fps={FPS},scale={width}:{height}:force_original_aspect_ratio=increase,"
              f"crop={width}:{height},format=rgb24")
        self.proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-ss", str(start), "-i", path, "-t", str(duration * speed + 1),
             "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE)
        self.last = Image.new("RGB", (width, height), INK)

    def next(self):
        raw = self.proc.stdout.read(self.w * self.h * 3)
        if len(raw) == self.w * self.h * 3:
            self.last = Image.frombytes("RGB", (self.w, self.h), raw)
        return self.last

    def close(self):
        try:
            self.proc.stdout.close()
            self.proc.kill()
        except Exception:
            pass


def _wrap_words(words, max_chars):
    """Group timed words into caption phrases, breaking on punctuation."""
    phrases, cur = [], []
    for w in words:
        cur.append(w)
        text = " ".join(x["text"] for x in cur)
        if len(text) >= max_chars or re.search(r"[.,;:!?\u2014]$", w["text"]):
            phrases.append(cur)
            cur = []
    if cur:
        phrases.append(cur)
    return phrases



# --------------------------------------------------------------------------
# Cartoon host (on-screen narrator)
# --------------------------------------------------------------------------

def _speech_envelope(wav_path, fps, lead_in, total_frames):
    """Per-frame 0..1 loudness of the scene narration (for lip-sync)."""
    import wave
    env = np.zeros(total_frames, dtype=np.float32)
    if not wav_path or not os.path.exists(wav_path):
        return env
    with wave.open(wav_path, "rb") as fh:
        rate, ch, width = fh.getframerate(), fh.getnchannels(), fh.getsampwidth()
        raw = fh.readframes(fh.getnframes())
    dtype = {2: np.int16, 4: np.int32}.get(width, np.int16)
    data = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    data /= float(np.iinfo(dtype).max)
    hop = rate / fps
    for n in range(total_frames):
        a = int((n / fps - lead_in) * rate)
        b = int(a + hop)
        if b <= 0 or a >= len(data):
            continue
        seg = data[max(0, a):min(len(data), b)]
        if len(seg):
            env[n] = float(np.sqrt(np.mean(seg * seg)))
    peak = float(np.percentile(env[env > 0], 95)) if np.any(env > 0) else 1.0
    env = np.clip(env / max(peak, 1e-4), 0, 1)
    # light smoothing so the mouth doesn't flicker frame to frame
    return np.convolve(env, np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="same")


def _composite_clipped(frame, src, x, y):
    """alpha_composite that tolerates sprites hanging off any edge of the frame."""
    fw, fh = frame.size
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(fw, x + src.size[0]), min(fh, y + src.size[1])
    if x1 <= x0 or y1 <= y0:
        return
    frame.alpha_composite(src.crop((x0 - x, y0 - y, x1 - x, y1 - y)), (x0, y0))


def _host_mode(scene, host_cfg, width, height):
    if not host_cfg:
        return "off"
    kind = (scene.get("visual") or {}).get("kind")
    if kind == "host":
        return "full"
    mode = (scene.get("host") or {}).get("mode", host_cfg.get("default_mode", "corner"))
    if kind == "title" or (width < height and mode == "corner"):
        return "off"
    return mode


_ROUND_VOWEL = re.compile(r"^[^aeiouy]*(o|u|w|oo|ou)", re.I)


def mouth_track(env, words, fps, lead_in):
    """Map loudness (+ the current word) to mouth shapes, opening and closing per syllable.

    Speech energy pulses at roughly syllable rate; the mouth closes in the dips between
    pulses, opens wide only on strong local peaks, and holds each shape >= 2 frames.
    """
    n_frames = len(env)
    shapes, last, hold = [], "closed", 0
    for n in range(n_frames):
        level = float(env[n])
        t = n / fps - lead_in
        word = next((w["text"] for w in words if w["start"] - 0.03 <= t <= w["end"]), "")
        local = env[max(0, n - 3):min(n_frames, n + 4)]
        peak = float(local.max()) if len(local) else 0.0
        if level < 0.14 or not word:
            want = "closed"
        elif level < 0.62 * peak:
            want = "closed" if level < 0.35 else "mid"      # dip between syllables
        elif level > 0.72 and level >= 0.92 * peak:
            want = "wide"                                    # stressed syllable
        else:
            want = "oo" if _ROUND_VOWEL.search(word) else "mid"
        if want != last and hold < 2:
            want = last
        hold = hold + 1 if want == last else 0
        if hold > 7 and want != "closed":                    # never gape: blink the jaw shut
            want, hold = ("mid" if want == "wide" else "closed"), 0
        last = want
        shapes.append(want)
    return shapes


class Host:
    """A 2D cartoon presenter: pose images + mouth/blink patches pasted on top."""

    def __init__(self, pack_dir):
        with open(os.path.join(pack_dir, "host.json")) as fh:
            meta = json.load(fh)
        self.meta = meta
        self.poses = {p: Image.open(os.path.join(pack_dir, f"pose_{p}.png")).convert("RGBA")
                      for p in meta["poses"]}
        self.patches = {k: (Image.open(os.path.join(pack_dir, f"{k}.png")).convert("RGBA"), tuple(v))
                        for k, v in meta["patches"].items()}
        studio = os.path.join(pack_dir, "studio.jpg")
        self.studio = studio if os.path.exists(studio) else None
        self._cache = {}

    def sprite(self, pose, mouth, blink):
        key = (pose, mouth, blink)
        if key not in self._cache:
            img = self.poses.get(pose, self.poses["neutral"]).copy()
            if mouth != "closed":
                patch, off = self.patches[f"mouth_{mouth}"]
                img.alpha_composite(patch, off)
            if blink:
                patch, off = self.patches["blink"]
                img.alpha_composite(patch, off)
            if len(self._cache) > 40:
                self._cache.clear()
            self._cache[key] = img
        return self._cache[key]

    @staticmethod
    def blink_frames(seed, total, fps):
        rng = random.Random(seed)
        out, t = set(), rng.uniform(0.8, 2.5)
        while t * fps < total:
            start = int(t * fps)
            out.update(range(start, start + max(2, int(0.12 * fps))))
            t += rng.uniform(2.4, 5.0)
        return out

    def draw(self, frame, mode, pose, mouth, blink, t, level, pop):
        """Composite the host onto an RGBA frame. mode: 'corner' or 'full'."""
        w, h = frame.size
        sw, sh = self.poses["neutral"].size
        if mode == "full":
            height = h * 1.02
            cx, top = w * 0.66, h * 0.05
        else:
            height = h * 0.88
            cx, top = w * 0.855, h * 0.30
        scale = height / sh * (0.97 + 0.03 * pop)
        bob = math.sin(t * 2 * math.pi * 0.33) * h * 0.004 + level * h * 0.006
        tilt = math.sin(t * 2 * math.pi * 0.21) * 1.1 + (level - 0.3) * 0.8
        spr = self.sprite(pose, mouth, blink)
        size = (max(1, int(sw * scale)), max(1, int(sh * scale)))
        spr = spr.resize(size, Image.BICUBIC).rotate(tilt, resample=Image.BICUBIC, expand=False,
                                                    center=(size[0] / 2, size[1]))
        x = int(cx - size[0] / 2)
        y = int(top + bob + (1 - pop) * h * 0.04)
        # soft dark glow so he reads against busy pictures
        alpha = spr.split()[-1].resize((max(1, size[0] // 4), max(1, size[1] // 4)))
        glow = alpha.filter(ImageFilter.GaussianBlur(6)).resize(size, Image.BILINEAR)
        shade = Image.new("RGBA", size, INK + (0,))
        shade.putalpha(glow.point(lambda v: int(v * 0.55)))
        _composite_clipped(frame, shade, x + 10, y + 6)
        _composite_clipped(frame, spr, x, y)
        return frame

class Overlay:
    def __init__(self, width, height):
        self.w, self.h = width, height
        short = height > width
        self.cap_font = _font("Montserrat-ExtraBold.ttf", int((0.040 if not short else 0.024) * height))
        self.chip_font = _font("Montserrat-Bold.ttf", int(0.019 * max(width, height)))
        self.lt_font = _font("Montserrat-ExtraBold.ttf", int(0.024 * max(width, height)))
        self.credit_font = _font("Montserrat-SemiBold.ttf", int(0.0125 * max(width, height)))
        self.max_chars = 34 if not short else 24
        self.cap_y = int(height * (0.86 if not short else 0.70))
        self.cap_cx = None  # caption centre x; moved left when the host stands in the corner

    def chip(self, draw, text, t):
        if not text or not text.strip():
            return
        a = _ease(t / 0.5)
        x, y = int(self.w * 0.035), int(self.h * 0.05)
        tw = draw.textlength(text, font=self.chip_font)
        pad = 12
        draw.rounded_rectangle((x, y, x + tw + pad * 2, y + self.chip_font.size + pad * 1.4),
                               radius=8, fill=(14, 22, 30, int(190 * a)))
        draw.text((x + pad, y + pad * 0.55), text, font=self.chip_font,
                  fill=ACCENT + (int(255 * a),))

    def lower_third(self, draw, text, t, duration):
        if not text:
            return
        k = _ease((t - 0.35) / 0.6) * (1 - _ease((t - (duration - 0.6)) / 0.5))
        if k <= 0:
            return
        x = int(self.w * 0.035 - (1 - k) * 60)
        y = int(self.h * (0.70 if self.w > self.h else 0.16))
        tw = draw.textlength(text, font=self.lt_font)
        draw.rectangle((x, y, x + 10, y + self.lt_font.size + 22), fill=ACCENT + (int(255 * k),))
        draw.rectangle((x + 10, y, x + 10 + tw + 36, y + self.lt_font.size + 22),
                       fill=(14, 22, 30, int(205 * k)))
        draw.text((x + 28, y + 9), text, font=self.lt_font, fill=CREAM + (int(255 * k),))

    def credit(self, draw, text, top=False):
        if not text:
            return
        tw = draw.textlength(text, font=self.credit_font)
        x = self.w - tw - int(self.w * 0.03)
        y = int(self.h * (0.045 if top else 0.952))
        pad = 8
        draw.rounded_rectangle((x - pad, y - pad * 0.6, x + tw + pad, y + self.credit_font.size + pad * 0.8),
                               radius=6, fill=(10, 16, 22, 150))
        draw.text((x, y), text, font=self.credit_font, fill=(235, 228, 214, 235))

    def caption(self, draw, phrases, t):
        current = None
        for i, ph in enumerate(phrases):
            start = ph[0]["start"]
            end = phrases[i + 1][0]["start"] if i + 1 < len(phrases) else ph[-1]["end"] + 0.4
            if start - 0.05 <= t < end:
                current = ph
                break
        if not current:
            return
        text_words = [w["text"] for w in current]
        widths = [draw.textlength(w + " ", font=self.cap_font) for w in text_words]
        total = sum(widths)
        x = (self.cap_cx or self.w / 2) - total / 2
        y = self.cap_y
        pad = 16
        space = draw.textlength(" ", font=self.cap_font)
        draw.rounded_rectangle((x - pad * 1.4, y - pad * 0.7, x + total - space + pad * 1.4,
                                y + self.cap_font.size + pad * 0.9), radius=14,
                               fill=(10, 16, 22, 165))
        active_i = -1
        for i, word in enumerate(current):
            if word["start"] - 0.02 <= t:
                active_i = i
        if active_i >= 0 and t > current[active_i]["end"] + 0.25:
            active_i = -1
        for i, (w, wd) in enumerate(zip(text_words, widths, strict=False)):
            color = ACCENT if i == active_i else CREAM
            draw.text((x + 2, y + 3), w, font=self.cap_font, fill=(0, 0, 0, 220))
            draw.text((x, y), w, font=self.cap_font, fill=color + (255,))
            x += wd


def _scene_label(scene):
    visual = scene.get("visual") or {}
    if visual.get("label"):
        return visual["label"]
    kind = visual.get("kind")
    if kind == "cartoon":
        return "ILLUSTRATION"
    if kind == "photo":
        return "PHOTO"
    if kind == "footage":
        return "FOOTAGE"
    return ""  # title and host scenes carry no chip


def _credit_line(scene):
    visual = scene.get("visual") or {}
    if visual.get("kind") in {"photo", "footage"}:
        return f"{visual.get('credit', '')} · {visual.get('license', '')}".strip(" ·")
    return ""


def render_scene_segment(job):
    """Render one scene (with cross-dissolve from the previous scene) to a video file."""
    (scene, asset, prev, width, height, duration, words, out, cutout_paths, host_cfg, wav) = job
    host, host_mode, pose, mouths, blinks, env, pop_in = None, "off", "neutral", [], set(), None, False
    total = int(round(duration * FPS))
    if host_cfg:
        hs = scene.get("host") or {}
        kind = (scene.get("visual") or {}).get("kind")
        host_mode = _host_mode(scene, host_cfg, width, height)
        if host_mode != "off":
            host = Host(host_cfg["pack"])
            pose = hs.get("pose", "neutral")
            env = _speech_envelope(wav, FPS, LEAD_IN, total)
            mouths = mouth_track(env, words, FPS, LEAD_IN)
            blinks = Host.blink_frames(scene.get("id", "x"), total, FPS)
            prev_hs = (prev[0].get("host") or {}) if prev else {}
            pop_in = prev is None or prev_hs.get("pose", "neutral") != pose or \
                (prev[0].get("visual") or {}).get("kind") in {"title", "host"} or kind == "host"
            if host_mode == "corner":
                scene = dict(scene, visual=dict(scene.get("visual") or {}, _host_corner=True))
    cutouts = {k: Image.open(v).convert("RGBA") for k, v in cutout_paths.items() if v}
    frame_fx = Frame(width, height, seed=hash(scene.get("id")) & 0xFFFF)
    overlay = Overlay(width, height)
    if host_mode != "off":
        overlay.cap_cx = width * (0.38 if host_mode == "corner" else 0.34)
    phrases = _wrap_words([dict(w, start=w["start"] + LEAD_IN, end=w["end"] + LEAD_IN)
                           for w in words], overlay.max_chars)
    renderer = SceneRenderer(scene, asset, width, height, duration, cutouts)
    reader = None
    visual = scene.get("visual") or {}
    if renderer.kind == "footage":
        reader = FootageReader(asset, float(visual.get("start", 0)), width, height, duration,
                               float(visual.get("speed", 1.0)))
    prev_frame = None
    if prev is not None:
        prev_scene, prev_asset, prev_duration = prev
        if (prev_scene.get("visual") or {}).get("kind") == "footage":
            pv = prev_scene["visual"]
            pr = FootageReader(prev_asset, float(pv.get("start", 0)) +
                               max(0.0, prev_duration - 0.1) * float(pv.get("speed", 1.0)),
                               width, height, 0.2)
            prev_frame = pr.next()
            pr.close()
        else:
            if _host_mode(prev_scene, host_cfg, width, height) == "corner":
                prev_scene = dict(prev_scene, visual=dict(prev_scene.get("visual") or {}, _host_corner=True))
            pr = SceneRenderer(prev_scene, prev_asset, width, height, prev_duration, cutouts)
            prev_frame = pr.fx(pr.base(prev_duration), prev_duration)
        prev_frame = frame_fx.finish(prev_frame, 0, grade=True)
    enc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{width}x{height}", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-tune", "film", "-pix_fmt", "yuv420p",
         "-r", str(FPS), out], stdin=subprocess.PIPE)
    label = _scene_label(scene)
    credit = _credit_line(scene)
    lower = scene.get("lower_third") or ""
    for n in range(total):
        t = n / FPS
        if reader is not None:
            img = reader.next()
            img = renderer.fx(img, t)
        else:
            img = renderer.fx(renderer.base(t), t)
        img = frame_fx.finish(img, n, grade=visual.get("grade", True))
        if prev_frame is not None and t < XFADE:
            img = Image.blend(prev_frame, img, _ease(t / XFADE))
        img = img.convert("RGBA")
        if host is not None:
            pop = _ease(t / 0.35) if pop_in else 1.0
            host.draw(img, host_mode, pose, mouths[n] if n < len(mouths) else "closed",
                      n in blinks, t, float(env[n]) if n < len(env) else 0.0, pop)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        overlay.chip(draw, label, t)
        overlay.lower_third(draw, lower, t, duration)
        overlay.credit(draw, credit, top=host_mode == "corner")
        overlay.caption(draw, phrases, t)
        img.alpha_composite(layer)
        enc.stdin.write(img.convert("RGB").tobytes())
    enc.stdin.close()
    enc.wait()
    if reader:
        reader.close()
    if enc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed for {scene.get('id')}")
    return out


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------

MUSIC_LUFS = -24.0     # music bed level before ducking (gaps between lines)
DUCK_RATIO = 4         # how hard the bed dips under narration
MASTER_LUFS = -14.0    # YouTube loudness target


def _measure_loudness(path, prefilter=""):
    """Return integrated loudness stats (loudnorm JSON) for an audio file."""
    af = (prefilter + "," if prefilter else "") + "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json"
    res = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", af, "-f", "null", "-"],
                         capture_output=True, text=True, check=True)
    blob = res.stderr[res.stderr.rindex("{"):res.stderr.rindex("}") + 1]
    return json.loads(blob)


def _master(src, out, target=MASTER_LUFS):
    """Two-pass linear loudness master so the music/voice balance is preserved."""
    m = _measure_loudness(src)
    af = (f"loudnorm=I={target}:TP=-1.5:LRA=20:linear=true:measured_I={m['input_i']}:"
          f"measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
          f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-af", af, "-ar", "48000",
                    "-c:a", "aac", "-b:a", "192k", out], check=True)
    return out


def build_audio(scene_audio, durations, music, out, workdir, music_lufs=MUSIC_LUFS, duck_ratio=DUCK_RATIO):
    """Place narration at scene offsets, add an audible ducked music bed, master to -14 LUFS.

    The bed is first levelled to ``music_lufs`` (measured, not guessed), so any track
    sits at the same place in the mix. Under narration a sidechain compressor dips it
    a further few dB; in pauses and on the title card it comes back up.
    """
    total = sum(durations)
    inputs, filters, labels = [], [], []
    offset = 0.0
    for i, (wav, dur) in enumerate(zip(scene_audio, durations, strict=False)):
        if wav:
            inputs += ["-i", wav]
            idx = len(inputs) // 2 - 1
            ms = int((offset + LEAD_IN) * 1000)
            filters.append(f"[{idx}:a]aresample=48000,adelay={ms}|{ms}[n{i}]")
            labels.append(f"[n{i}]")
        offset += dur
    narr = os.path.join(workdir, "narration_full.wav")
    if labels:
        fc = ";".join(filters) + ";" + "".join(labels) + \
             f"amix=inputs={len(labels)}:normalize=0,apad,atrim=0:{total:.3f}[out]"
        subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", fc,
                        "-map", "[out]", "-ac", "2", narr], check=True)
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=stereo", "-t", f"{total:.3f}", narr], check=True)
    premaster = os.path.join(workdir, "premaster.wav")
    if music and os.path.exists(music):
        # Level the narration to -16 LUFS so the music offset is predictable.
        voice_gain = 0.0
        if labels:
            voice_gain = -16.0 - float(_measure_loudness(narr)["input_i"])
        music_gain = music_lufs - float(_measure_loudness(music)["input_i"])
        fc = (f"[0:a]volume={voice_gain:.2f}dB,asplit=2[v][sc];"
              f"[1:a]aresample=48000,aformat=channel_layouts=stereo,aloop=loop=-1:size=2e9,"
              f"atrim=0:{total:.3f},volume={music_gain:.2f}dB,"
              f"afade=t=in:d=2,afade=t=out:st={max(0, total - 4):.3f}:d=4[m];"
              f"[m][sc]sidechaincompress=threshold=0.02:ratio={duck_ratio}:attack=60:release=700:makeup=1[md];"
              f"[v][md]amix=inputs=2:normalize=0[out]")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", narr, "-i", music,
                        "-filter_complex", fc, "-map", "[out]", "-ar", "48000", premaster], check=True)
    else:
        shutil.copyfile(narr, premaster)
    return _master(premaster, out)


# --------------------------------------------------------------------------
# Credits / sources
# --------------------------------------------------------------------------

def sources_markdown(episode):
    claims = (episode.get("research") or {}).get("claims", [])
    seen, lines = set(), ["Sources:"]
    for claim in claims:
        for s in claim.get("sources") or []:
            url = s.get("url")
            if url and url not in seen and not source_is_lead(s):
                seen.add(url)
                lines.append(f"- {s.get('title', url)} ({s.get('publisher', '')}) {url}".replace(" ()", ""))
    lines.append("")
    lines.append("Images and footage:")
    for scene in (episode.get("explainer") or {}).get("scenes", []):
        v = scene.get("visual") or {}
        if v.get("kind") in {"photo", "footage"}:
            line = f"- {v.get('title') or v.get('credit')}: {v.get('credit')}, {v.get('license')}, {v.get('source_page') or v.get('url')}"
            if line not in lines:
                lines.append(line)
    lines.append("- Cartoon illustrations: original artwork made for this video (AI-assisted), "
                 "illustrating the sourced narration; they are not historical images.")
    return "\n".join(lines)


def write_srt(scene_words, durations, path):
    def ts(x):
        h, r = divmod(x, 3600)
        m, s = divmod(r, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int((s % 1) * 1000):03d}"
    cues, offset = [], 0.0
    for words, dur in zip(scene_words, durations, strict=False):
        for ph in _wrap_words(words, 42):
            cues.append((offset + LEAD_IN + ph[0]["start"], offset + LEAD_IN + ph[-1]["end"],
                         " ".join(w["text"] for w in ph)))
        offset += dur
    with open(path, "w", encoding="utf-8") as fh:
        for i, (a, b, text) in enumerate(cues, start=1):
            fh.write(f"{i}\n{ts(a)} --> {ts(b)}\n{text}\n\n")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def _scene_range(spec, count):
    if not spec:
        return list(range(count))
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a) - 1, int(b)))
        else:
            out.append(int(part) - 1)
    return [i for i in out if 0 <= i < count]


def render(path, out_dir=None, scenes_spec=None, voice=None, speed=None, engine=None,
           workers=None, fmt=None):
    episode, directory = load_package(path)
    problems = gate(episode)
    if problems:
        raise SystemExit("Refusing to render, fact/rights gate failed:\n- " + "\n- ".join(problems))
    exp = episode["explainer"]
    fmt = fmt or exp.get("format", "long")
    width, height = FORMATS[fmt]
    voice = voice or exp.get("voice", "bm_george")
    speed = float(speed or exp.get("speed", 0.92))
    engine = engine or exp.get("voice_engine", "kokoro")
    out_dir = out_dir or os.path.join(ROOT, "data", "explainer", episode.get("id", "episode"))
    work = os.path.join(out_dir, "work")
    cache = os.path.join(ROOT, "data", "explainer_cache")
    os.makedirs(work, exist_ok=True)
    scenes = exp["scenes"]
    chosen = _scene_range(scenes_spec, len(scenes))
    scenes = [scenes[i] for i in chosen]

    host_cfg = None
    if exp.get("host"):
        host_cfg = dict(exp["host"])
        pack = host_cfg.get("pack", "assets/host/archie")
        host_cfg["pack"] = pack if os.path.isabs(pack) else os.path.join(ROOT, pack)
    assets, audio, durations, words = [], [], [], []
    for scene in scenes:
        visual = scene.get("visual") or {}
        if visual.get("kind") == "host" and not (visual.get("file") or visual.get("url")):
            assets.append(host_cfg and Host(host_cfg["pack"]).studio)
        else:
            assets.append(resolve_asset(visual, directory, cache) if (visual.get("file") or visual.get("url")) else None)
        text = (scene.get("narration") or "").strip()
        if text:
            wav = os.path.join(work, f"{scene['id']}.wav")
            dur, w = narrate_scene(text, wav, voice, speed, engine)
            audio.append(wav)
            words.append(w)
            durations.append(max(float(scene.get("min_duration", 0)), LEAD_IN + dur + TAIL))
        else:
            audio.append(None)
            words.append([])
            durations.append(float(scene.get("duration", 3.5)))
        print(f"[explainer] {scene['id']}: {durations[-1]:.1f}s ({visual.get('kind')})")

    cutouts = {k: (v if os.path.isabs(v) else os.path.join(directory, v))
               for k, v in (exp.get("cutouts") or {}).items()}
    jobs = []
    for i, scene in enumerate(scenes):
        prev = (scenes[i - 1], assets[i - 1], durations[i - 1]) if i > 0 else None
        seg = os.path.join(work, f"seg_{i:03d}_{scene['id']}.mp4")
        jobs.append((scene, assets[i], prev, width, height, durations[i], words[i], seg, cutouts,
                     host_cfg, audio[i]))
    workers = workers or max(1, min(4, os.cpu_count() or 1))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        segments = list(pool.map(render_scene_segment, jobs))

    listing = os.path.join(work, "segments.txt")
    with open(listing, "w") as fh:
        for seg in segments:
            fh.write(f"file '{os.path.abspath(seg)}'\n")
    silent = os.path.join(work, "video_silent.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listing,
                    "-c", "copy", silent], check=True)
    music = exp.get("music") and os.path.join(ROOT, exp["music"])
    mix = build_audio(audio, durations, music, os.path.join(work, "mix.m4a"), work,
                      music_lufs=float(exp.get("music_lufs", MUSIC_LUFS)))
    slug = re.sub(r"[^a-z0-9]+", "-", (exp.get("title") or episode.get("id", "video")).lower()).strip("-")[:70]
    final = os.path.join(out_dir, f"{slug}{'-short' if fmt == 'short' else ''}.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", silent, "-i", mix, "-c:v", "copy",
                    "-c:a", "copy", "-shortest", "-movflags", "+faststart", final], check=True)
    write_srt(words, durations, final[:-4] + ".srt")
    with open(os.path.join(out_dir, "description.md"), "w", encoding="utf-8") as fh:
        fh.write((exp.get("description") or "").strip() + "\n\n" + sources_markdown(episode) + "\n")
        if exp.get("music_credit"):
            fh.write("\nMusic:\n- " + exp["music_credit"].strip() + "\n")
    report = {"video": final, "duration": round(sum(durations), 2), "format": fmt,
              "voice": f"{engine}:{voice}@{speed}", "scenes": [
                  {"id": s["id"], "kind": (s.get("visual") or {}).get("kind"),
                   "duration": round(d, 2), "claims": s.get("claim_ids", [])}
                  for s, d in zip(scenes, durations, strict=False)], "gate": "passed"}
    with open(os.path.join(out_dir, "explainer_report.json"), "w") as fh:
        json.dump(report, fh, indent=2)
    print(f"[explainer] wrote {final} ({report['duration']:.1f}s)")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("episode", help="episode directory (contains episode.json)")
    ap.add_argument("--check", action="store_true", help="run the fact/rights gate only")
    ap.add_argument("--out", help="output directory")
    ap.add_argument("--scenes", help="subset, e.g. 1-4,7")
    ap.add_argument("--voice")
    ap.add_argument("--speed")
    ap.add_argument("--engine", choices=["kokoro", "edge"])
    ap.add_argument("--format", choices=sorted(FORMATS))
    ap.add_argument("--workers", type=int)
    args = ap.parse_args(argv)
    if args.check:
        episode, _ = load_package(args.episode)
        problems = gate(episode)
        if problems:
            print("Gate FAILED:\n- " + "\n- ".join(problems))
            return 1
        print("Gate passed: every narrated scene is sourced and every asset is cleared.")
        return 0
    render(args.episode, args.out, args.scenes, args.voice, args.speed, args.engine,
           args.workers, args.format)
    return 0


if __name__ == "__main__":
    sys.exit(main())
