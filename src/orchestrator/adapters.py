"""Real-capability adapters: bind agents to the EXISTING pipeline modules.

Nothing here re-implements research, narration, music, rendering, QA,
thumbnails, or SEO — every method calls the module that already ships in
this repo. Adapters exist so agents can be tested with fakes and so a
missing dependency degrades into an explicit capability error instead of an
exception inside a stage.

Cost note ($0 budget): no adapter calls a paid API. Narration uses the
locked Kokoro voice (open weights, local); music uses the configured
royalty-free library (placeholders are skipped, so the shipped config ships
narration-only audio, mastered to target loudness); research is Wikipedia +
Wikidata; thumbnails are local Pillow; upload is never called (dry-run
plans only).
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

from src.orchestrator.agents.base import CapabilityMissing
from src.orchestrator.ledger import EvidenceLedger


def _clean_rss(text: str, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def parse_rss_feeds(feeds) -> tuple:
    """Fetch + parse keyless RSS feeds. A failing feed is recorded, never raised.

    `feeds` is a sequence of (name, url, title_pattern) tuples. This lives in
    the adapter layer so the whole agent layer stays free of network imports
    (enforced by tests/test_simulation_isolation.py).
    """
    entries, status, notes = [], {}, []
    for name, url, pattern in feeds:
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "faceless-hunter"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                root = ET.fromstring(resp.read(400_000))
            kept = 0
            for item in root.findall(".//item")[:40]:
                title = _clean_rss(item.findtext("title") or "")
                link = _clean_rss(item.findtext("link") or "", 300)
                published = _clean_rss(item.findtext("pubDate") or "", 40)
                if not title or not re.search(pattern, title):
                    continue
                entries.append({"source": name, "title": title, "topic": "",
                                "url": link, "published": published,
                                "score": 0, "verified": False,
                                "demand_signal": "editorial coverage, not "
                                                 "audience demand"})
                kept += 1
            status[name] = f"{kept} relevant headline(s)"
            notes.append(f"{name}: headlines are coverage signals used only "
                         "for the competition gap, never for audience interest")
        except Exception as exc:  # noqa: BLE001
            status[name] = f"unavailable ({type(exc).__name__})"
    return entries, status, notes


def _have(*names: str) -> bool:
    return all(importlib.util.find_spec(name) is not None for name in names)


class RealAdapters:
    """Default adapter bundle backed by the repository's own modules."""

    name = "real"

    def __init__(self, project=None, workdir: str = "data"):
        self.project = project
        self.workdir = workdir
        self.hints = {
            "research": "network access to Wikipedia is needed for free research "
                        "(enable research_enabled or supply sourced facts)",
            "narrate": "install the locked narrator: pip install kokoro soundfile "
                       "(see README) — the orchestrator will not substitute a voice",
            "music": "add a royalty-free track to music_library in config.yaml",
            "render": "install ffmpeg + ffprobe (apt install ffmpeg)",
            "thumbnail": "pip install Pillow",
            "seo": "the seo module ships with the repo",
            "qa": "install ffmpeg + ffprobe",
            "stock": "add http(s) URLs to stock_video_urls or set a stock API key",
            "pronunciation": "the pronunciation check is offline/stdlib",
        }
        self._evidence_agent = None

    # ------------------------------------------------------- capabilities
    def capability_report(self) -> dict:
        have_ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
        have_kokoro = _have("kokoro", "soundfile")
        return {
            "ffmpeg": have_ffmpeg,
            "kokoro_locked_narrator": have_kokoro,
            "research_module": True,  # stdlib urllib
            "thumbnail_pillow": _have("PIL"),
            "yaml": _have("yaml"),
            "edge_tts_optional": _have("edge_tts"),
        }

    # ----------------------------------------------------------- helper
    def project_dir(self, context: dict) -> str:
        if self.project is not None:
            return self.project.dir
        return os.path.join(self.workdir, "orchestrator",
                            context.get("project_id", "adhoc"))

    def transcripts_dir(self, context: dict) -> str:
        return os.path.join(self.project_dir(context), "transcripts")

    # --------------------------------------------------------- research
    def research(self, topic: str, config: dict) -> dict:
        from src.research import research_topic
        return research_topic(topic, config)

    # ------------------------------------------------------ topic discovery
    def topic_hunter_db(self, context: dict) -> str:
        """Path of the Topic Hunter's persistent topic database."""
        return os.path.join(self.project_dir(context), "topic_database.json")

    def trend_candidates(self, config: dict) -> list[dict]:
        """Manual candidates from the project config (a human's verified list).

        Live collectors are called by the Trend Scout agent itself through the
        repo's `src/trends.py`; this hook only exposes human-supplied input so
        tests and offline runs can inject a deterministic list.
        """
        return list(config.get("manual_candidates") or [])

    def collect_trends(self, config: dict, manual: list, niche: str) -> dict:
        """The repo's own trend collectors (live network for keyless RSS/APIs).

        Exposed as an ADAPTER so simulation can never reach a live collector:
        an agent must ask for this by name, and the simulated harness simply
        does not provide it.
        """
        from src.trends import collect_for_niche
        top, per, status, audio, deduped = collect_for_niche(
            config, manual, niche, manual_only=True)
        return {"top": top or [], "per_source": per or {},
                "status": status or {}, "audio": audio,
                "entries": deduped or top or []}

    def niche_list(self, config: dict) -> list[str]:
        """Configured niches (pure config lookup, paired with collect_trends)."""
        from src.trends import niche_list
        return list(niche_list(config) or [])

    def collect_news(self, feeds) -> tuple:
        """Keyless RSS parsing (network). Adapter-owned; see collect_trends."""
        return parse_rss_feeds(feeds)

    def collect_providers(self, topic: str, providers, limit: int = 4) -> dict:
        """Free institutional providers (OpenAlex, Europeana, ...).

        Adapter-owned so the simulated harness can return an explicit
        "not available in simulation" record instead of opening a socket.
        """
        from src.orchestrator import providers as provider_mod
        return provider_mod.collect(topic, providers, limit=limit)

    # ---------------------------------------------------------- ledger
    def ledger(self, context: dict) -> EvidenceLedger:
        if getattr(self, "_ledger", None) is None:
            path = os.path.join(self.project_dir(context), "ledger.json")
            self._ledger = EvidenceLedger(path)
        return self._ledger

    def evidence_agent(self):
        if self._evidence_agent is None:
            from src.orchestrator.agents.evidence_agent import EvidenceAgent
            self._evidence_agent = EvidenceAgent(adapters=self)
        return self._evidence_agent

    # ---------------------------------------------------------- script
    def build_script(self, context: dict) -> dict:
        """Build a script with the repo's builders from ledger-approved facts."""
        from src.script import (
            build_history_long_script,
            build_history_short_script,
            build_narrative_script,
        )

        config = context.get("config") or {}
        ledger = self.ledger(context)
        dropped = []
        for claim in ledger.claims:
            if claim["status"] in ("rejected", "withdrawn"):
                continue
            if claim["tier"] == "KNOWN" and claim.get("source") and \
                    claim["verification"] in ("verbatim_source", "wikidata_literal"):
                continue  # already in the ledger; only pass candidate facts below
            if claim["verification"] == "screenplay":
                continue
            dropped.append(claim["id"])
        # Candidate facts come from the research payload recorded in context.
        candidate_facts = [f for f in (context.get("facts") or [])
                           if isinstance(f, dict) and f.get("source")]
        format_ = "short" if int(config.get("short_or_long_scripts", 0)) else "long"
        style = (config.get("script_style") or "narrative").strip() or "narrative"
        topic = context.get("topic", "")
        if style == "narrative":
            script = build_narrative_script(topic, candidate_facts=candidate_facts,
                                            fmt="long" if format_ == "long" else "short")
        elif style == "history_mystery":
            builder = (build_history_long_script if format_ == "long"
                       else build_history_short_script)
            script = builder(topic)
        else:
            from src.script import build_long_script
            from src.script import build_script as build_general
            script = (build_long_script(topic) if format_ == "long"
                      else build_general(topic))
        script["format"] = format_
        script.setdefault("style", style)
        script["rank"] = 1
        script["topic"] = topic
        entry = {"rank": 1, "topic": topic,
                 "source_url": "", "source_channel": "",
                 "original_script": True, "hook_style": "statement",
                 "hook_variants": {}, **script}
        entry["format"] = format_
        return entry

    # --------------------------------------------------------- narrate
    def narrate(self, script: dict, context: dict) -> dict:
        from src.narrate import main as narrate_main
        if not (self.capability_report()["kokoro_locked_narrator"]):
            raise CapabilityMissing(
                "kokoro_locked_narrator",
                self.hints["narrate"])
        outdir = os.path.join(self.project_dir(context), "audio")
        os.makedirs(outdir, exist_ok=True)
        payload = dict(script)
        payload.setdefault("rank", 1)
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        with tmp:
            json.dump([payload], tmp)
        config = context.get("config") or {}
        argv = ["--input", tmp.name, "--outdir", outdir]
        if config.get("narrator_voice"):
            argv += ["--voice", str(config["narrator_voice"])]
        if config.get("narrator_tier"):
            argv += ["--tier", str(config["narrator_tier"])]
        if config.get("narrator_speed"):
            argv += ["--speed", str(config["narrator_speed"])]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = narrate_main(argv)
        except SystemExit as exc:  # narrate.main returns rather than raising
            code = exc.code or 0
        finally:
            os.unlink(tmp.name)
        if code not in (0, None):
            raise CapabilityMissing("kokoro_locked_narrator",
                                    f"{self.hints['narrate']} — {buf.getvalue()[-300:]}")
        slug = _slug(script.get("topic", "documentary"))
        audio = os.path.join(outdir, f"{int(script.get('rank', 1)):02d}-{slug}.mp3")
        if not os.path.exists(audio):
            raise CapabilityMissing("kokoro_locked_narrator",
                                    f"narration wrote no file — {buf.getvalue()[-300:]}")
        detail = _last_narrate_detail()
        timings = audio + ".timings.json" if os.path.exists(audio + ".timings.json") else ""
        return {"audio": audio, "voice": detail.get("voice", ""),
                "used": detail.get("used", ""), "timings": timings,
                "duration": _duration(audio)}

    # ----------------------------------------------------------- music
    def music(self, audio: str, context: dict) -> dict:
        from src.music import main as music_main
        if not shutil.which("ffmpeg"):
            raise CapabilityMissing("render", self.hints["render"])
        outdir = os.path.join(self.project_dir(context), "mixed")
        os.makedirs(outdir, exist_ok=True)
        output = os.path.join(outdir, "mixed.mp3")
        config_path = (context.get("config") or {}).get("_config_path", "config.yaml")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = music_main(["--narration", audio, "--output", output,
                                   "--config", config_path])
        except SystemExit as exc:
            code = exc.code or 0
        if code not in (0, None) or not os.path.exists(output):
            raise CapabilityMissing("music", f"{self.hints['music']} — {buf.getvalue()[-300:]}")
        log = _last_run_log_entry("music") or {}
        kind = "music_bed" if log.get("licensed_track") or log.get("sort_selected") \
            or log.get("trending_profile") or log.get("explicit_music_arg") \
            else "none"
        if log.get("reason", "").startswith("no usable library"):
            kind = "none"
        return {"audio": output, "kind": kind, "detail": log}

    # ---------------------------------------------------------- render
    def render(self, script: dict, audio: str, visuals: dict, context: dict,
               disclosure: bool = False, disclosure_text: str = "") -> dict:
        from src.config import load_config
        from src.video import build_video
        if not shutil.which("ffmpeg"):
            raise CapabilityMissing("render", self.hints["render"])
        config_path = (context.get("config") or {}).get("_config_path", "config.yaml")
        config = load_config(config_path)
        videos_dir = os.path.join(self.project_dir(context), "videos")
        os.makedirs(videos_dir, exist_ok=True)
        fmt = script.get("format", "long")
        width, height = (1920, 1080) if fmt == "long" else (1080, 1920)
        slug = _slug(script.get("topic", "documentary"))
        output = os.path.join(videos_dir, f"01-{slug}.mp4")
        visual_paths = [a.get("path") for a in (visuals.get("assets") or [])
                        if a.get("path")]
        build_video(script, audio, output, visuals=visual_paths or None,
                    bitrate=(config.get("long_video_bitrate", "12M")
                             if fmt == "long" else config.get("video_bitrate", "10M")),
                    min_resolution=int(config.get("min_resolution", 1080) or 1080),
                    width=width, height=height,
                    end_card_text=("Watch the full video today" if fmt == "short"
                                   else "Next episode tomorrow"),
                    transitions=config.get("transitions", "varied") or "varied",
                    safe_zone=float(config.get("captions_safe_zone", 0.25) or 0.25),
                    karaoke=bool(config.get("captions_karaoke", True)),
                    show_citations=bool(config.get("show_citations", True)),
                    loop_ending=bool(config.get("loop_ending", True)),
                    cover_frame=bool(config.get("cover_frame", True)))
        sidecar = output + ".disclosure.json"
        with open(sidecar, "w", encoding="utf-8") as fh:
            json.dump({"applied": bool(disclosure),
                       "text": disclosure_text if disclosure else ""}, fh)
        return {"video": output, "captions": output + ".ass",
                "timings": audio + ".timings.json"
                if os.path.exists(audio + ".timings.json") else "",
                "cover": os.path.splitext(output)[0] + ".cover.jpg"}

    # ---------------------------------------------------------- thumbnails
    def thumbnail(self, script: dict, fmt: str, context: dict) -> list:
        from src.config import load_config
        from src.models import Brand
        from src.thumbnail import generate_variants
        if not _have("PIL"):
            raise CapabilityMissing("thumbnail", self.hints["thumbnail"])
        config_path = (context.get("config") or {}).get("_config_path", "config.yaml")
        config = load_config(config_path)
        outdir = os.path.join(self.project_dir(context), "thumbnails")
        os.makedirs(outdir, exist_ok=True)
        results = generate_variants(
            script.get("topic", ""), script.get("text", ""), outdir,
            _slug(script.get("topic", "doc")), fmt=fmt,
            n_items=len(script.get("sections") or []) or 3,
            brand=Brand.from_config(config))
        return results

    # --------------------------------------------------------------- seo
    def seo(self, script: dict, fmt: str, context: dict) -> dict:
        from src.config import load_config
        from src.seo import build_entry
        config_path = (context.get("config") or {}).get("_config_path", "config.yaml")
        config = load_config(config_path)
        return build_entry(script, config, fmt)

    # ---------------------------------------------------------------- qa
    def qa(self, video: str, script: dict, narration: str, context: dict):
        from src.qa import run_qa
        report_path = os.path.join(self.project_dir(context), "qa_report.json")
        ok = run_qa(video, narration=narration or None,
                    script_text=script.get("text", ""),
                    title=script.get("topic", ""),
                    report_path=report_path, fmt=script.get("format", "long"),
                    script=script)
        try:
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        except (OSError, ValueError):
            report = {"overall": "fail", "checks": []}
        return ok, report


# --------------------------------------------------------------- helpers
def _slug(text: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "script"


def _duration(path: str) -> float:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30)
        return float(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def _last_run_log_entry(step: str) -> dict | None:
    try:
        with open("data/run_log.json", encoding="utf-8") as fh:
            steps = json.load(fh).get("steps", [])
    except (OSError, ValueError):
        return None
    for entry in reversed(steps):
        if entry.get("step") == step:
            detail = entry.get("detail")
            return detail if isinstance(detail, dict) else None
    return None


def _last_narrate_detail() -> dict:
    try:
        with open("data/run_log.json", encoding="utf-8") as fh:
            steps = json.load(fh).get("steps", [])
    except (OSError, ValueError):
        return {}
    for entry in reversed(steps):
        if str(entry.get("step", "")).startswith("narrate:"):
            detail = entry.get("detail")
            if isinstance(detail, dict):
                return detail
    return {}


def logs_tail(path: str, limit: int = 2000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()[-limit:]
    except OSError:
        return ""
