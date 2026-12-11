"""Simulation adapters — an explicit, clearly-labelled demo/test harness.

These adapters exercise the FULL orchestration (every stage, every gate,
retries, pauses, approvals) without network or the locked Kokoro model.
They are used by the test suite and by `faceless deepscan sim`, and every
artefact they produce is marked `simulated: true` in the project file, the
dashboard and the review queue.

Honesty rules this harness follows:
- No audio is presented as narration. The demo narration is a synthesized
  tone, labelled "simulated tone" in the project artefacts.
- No video is presented as a finished documentary. The render still goes
  through the real `src/video.py` + `src/qa.py` pipeline when ffmpeg is
  present, but the audio is a tone, so the project is explicitly
  simulation-only and can never be approved for publishing.
- Sources are example.org records: real URLs to call, clearly fictional
  claims, so nobody mistakes the demo for evidence.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

from src.orchestrator.adapters import _duration
from src.orchestrator.agents.base import CapabilityMissing
from src.orchestrator.ledger import EvidenceLedger
from src.orchestrator.providers import DEFAULT_PROVIDERS as DEFAULT_PROVIDER_NAMES

EXAMPLE_SOURCES = (
    {"title": "EXAMPLE archive record — replace with a real source",
     "url": "https://example.org/archive/record-1", "no_public_url": False},
    {"title": "EXAMPLE museum catalogue entry",
     "url": "https://example.org/museum/catalogue-2", "no_public_url": False},
)


class SimulatedAdapters:
    """Deterministic, offline stand-ins for the real pipeline adapters."""

    name = "simulated"
    hints = {
        "research": "simulation adapters always return example facts",
        "render": "install ffmpeg + ffprobe to run the simulated render",
        "music": "install ffmpeg to render the demo audio bed",
    }

    def __init__(self, project=None, workdir: str = "data"):
        self.project = project
        self.workdir = workdir
        self._ledger = None

    def capability_report(self) -> dict:
        have_ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
        return {"ffmpeg": have_ffmpeg, "kokoro_locked_narrator": False,
                "simulated": True, "research_module": True,
                "thumbnail_pillow": False, "yaml": False,
                "edge_tts_optional": False}

    def project_dir(self, context: dict) -> str:
        if self.project is not None:
            return self.project.dir
        return os.path.join(self.workdir, "orchestrator",
                            context.get("project_id", "adhoc"))

    def transcripts_dir(self, context: dict) -> str:
        return os.path.join(self.project_dir(context), "transcripts")

    # ------------------------------------------------------ topic discovery
    def topic_hunter_db(self, context: dict) -> str:
        return os.path.join(self.project_dir(context), "topic_database.json")

    def trend_candidates(self, config: dict) -> list[dict]:
        """Deterministic, clearly-labelled candidates for an offline demo.

        The same titles as data/trends_input.example.json (which is already
        marked "EXAMPLE ONLY"), so a simulated discovery run exercises the
        exact shape a live collector returns without pretending to be live.
        """
        return [
            {"title": "EXAMPLE: The lost city that maps cannot place",
             "topic": "a lost city that maps cannot place",
             "source": "manual", "url": "https://example.org/trends/lost-city",
             "niche": "history mysteries", "verified": False, "score": 0},
            {"title": "EXAMPLE: An artifact that should not exist",
             "topic": "an artifact that should not exist",
             "source": "manual", "url": "https://example.org/trends/artifact",
             "niche": "history mysteries", "verified": False, "score": 0},
            {"title": "EXAMPLE: What happened at the unexplained event?",
             "topic": "an unexplained event nobody can fully account for",
             "source": "manual", "url": "https://example.org/trends/event",
             "niche": "history mysteries", "verified": False, "score": 0},
        ]

    # ------------------------------- research (Phase 1 discovery workflow)
    def research(self, topic: str, config: dict) -> dict:
        """Live-shaped, clearly-labelled facts for an OFFLINE discovery run.

        Same output contract as `RealAdapters.research` so the Research Agent,
        the ledger and the report all run for real; the prose is labelfiction
        ("the record for X") and every source is an EXAMPLE URL. It is
        therefore never mistakable for a claim about the world — the ledger
        still classifies it KNOWN/DEBATED/UNKNOWN exactly as it would live.
        """
        if self.name == "simulated" and config.get("discovery_sim", True) and \
                not os.environ.get("FACELESS_SIM_FULL_PIPELINE"):
            return {
                "topic": topic,
                "provider": "simulation (labelled EXAMPLE — not evidence)",
                "facts": [
                    {"text": f"The record for {topic} is first catalogued in 1889.",
                     "source": dict(EXAMPLE_SOURCES[0])},
                    {"text": ("Some researchers dispute the 1889 reading, arguing "
                              "the catalogue entry may have been amended later."),
                     "source": dict(EXAMPLE_SOURCES[1])},
                    {"text": ("The original survey notes have never been located, "
                              "so part of the record remains unexplained."),
                     "source": dict(EXAMPLE_SOURCES[0])},
                    {"text": (f"Excavation reports list 42 objects attributed to "
                              f"{topic} by 1901."),
                     "source": dict(EXAMPLE_SOURCES[2 if len(EXAMPLE_SOURCES) > 2 else 0])},
                ],
                "sources": [dict(s) for s in EXAMPLE_SOURCES],
                "shock_candidate": None,
                "query": topic,
                "page_title": "Simulation — not a real record",
                "queries_tried": [topic],
                "provenance": {"wikipedia": {"provider": "simulation",
                                             "facts": 4},
                               "providers": {},
                               "unavailable": {"openalex": "offline simulation",
                                               "crossref": "offline simulation",
                                               "internet_archive": "offline simulation"},
                               "manual_sources": 0},
            }
        return self._pipeline_research(topic, config)

    def collect_trends(self, config: dict, manual: list, niche: str) -> dict:
        """OFFLINE: no collector is ever called during a simulation.

        The repo's own `collect_for_niche(..., manual_only=True)` is used
        because it is genuinely local (it reads the seed corpus and the manual
        list, never a socket). Everything network-bound — live RSS, YouTube,
        TikTok, Reddit, Google Trends — is skipped by `manual_only`.

        That keeps the Hunter exercising its REAL scoring, ranking, database
        and dedupe code on real seed titles, while the simulation provably
        makes no request. If the import fails the labelled example candidates
        are used instead, so an offline demo still completes.
        """
        from src.orchestrator.agents.topic_hunter import seeds as seed_corpus
        from src.trends import collect_for_niche
        try:
            top, per, status, audio, deduped = collect_for_niche(
                dict(config), manual, niche, manual_only=True)
        except Exception:  # noqa: BLE001 - fall back to the seed corpus
            top = per = deduped = None
            status, audio = {}, None
        entries = list(deduped or top or [])
        if not entries and manual:
            entries = list(manual)
        if not entries:
            # No manual list supplied: use the repo's OWN seed corpus, which is
            # local data (no request). The Hunter still ranks it for real.
            entries = [{"source": "manual_search", "title": subject,
                        "topic": subject, "url": "", "published": "",
                        "score": 0, "verified": False, "niche": niche}
                       for subject, *_ in seed_corpus.SEEDS]
        status = dict(status or {})
        status["simulation"] = ("local seed corpus + manual list only; "
                                "no live collector is called in simulation mode")
        return {"top": top or [], "per_source": per or {},
                "status": status, "audio": audio, "entries": entries}

    def niche_list(self, config: dict) -> list[str]:
        niches = config.get("niches") or []
        if isinstance(niches, str):
            return [niches]
        return [str(n) for n in niches]

    def collect_news(self, feeds) -> tuple:
        """OFFLINE: no RSS fetch during a simulation."""
        return [], {"news_rss": "offline simulation: no feed fetched"}, []

    def collect_providers(self, topic: str, providers, limit: int = 4) -> dict:
        """OFFLINE: report providers as unavailable-in-simulation, never call."""
        return {"records": [], "counts": {},
                "unavailable": {name: "offline simulation: provider not called"
                                for name in (providers or DEFAULT_PROVIDER_NAMES)},
                "providers": list(providers or DEFAULT_PROVIDER_NAMES)}

    def _pipeline_research(self, topic: str, config: dict) -> dict:
        return {
            "topic": topic,
            "provider": "simulation",
            "facts": [
                {"text": f"The record for {topic} is first catalogued in 1889.",
                 "source": dict(EXAMPLE_SOURCES[0])},
                {"text": ("Some researchers dispute the 1889 reading, arguing the "
                          "catalogue entry may have been amended later."),
                 "source": dict(EXAMPLE_SOURCES[1])},
                {"text": ("The original survey notes have never been located, so "
                          "part of the record remains unexplained."),
                 "source": dict(EXAMPLE_SOURCES[0])},
            ],
            "sources": [dict(EXAMPLE_SOURCES[0]), dict(EXAMPLE_SOURCES[1])],
            "shock_candidate": None,
            "query": topic,
            "page_title": "Simulation — not a real record",
            "queries_tried": [topic],
        }

    # -------------------------------------------------------------- ledger
    def ledger(self, context: dict) -> EvidenceLedger:
        if self._ledger is None:
            self._ledger = EvidenceLedger(
                os.path.join(self.project_dir(context), "ledger.json"))
        return self._ledger

    def evidence_agent(self):
        from src.orchestrator.agents.evidence_agent import EvidenceAgent
        return EvidenceAgent(adapters=self)

    # -------------------------------------------------------------- script
    def build_script(self, context: dict) -> dict:
        from src.script import build_narrative_script
        facts = [f for f in (context.get("facts") or []) if f.get("source")]
        fmt = (context.get("config") or {}).get("sim_format", "short")
        script = build_narrative_script(context.get("topic", ""),
                                        candidate_facts=facts, fmt=fmt)
        script.update({"rank": 1, "topic": context.get("topic", ""), "format": fmt,
                       "style": "narrative"})
        return {"rank": 1, "topic": context.get("topic", ""),
                "original_script": True, "hook_style": "statement",
                "hook_variants": {}, "source_url": "", "source_channel": "",
                "script": script, **script}

    # ------------------------------------------------------------- narrate
    def narrate(self, script: dict, context: dict) -> dict:
        if not shutil.which("ffmpeg"):
            raise CapabilityMissing("render", self.hints["render"])
        outdir = os.path.join(self.project_dir(context), "audio")
        os.makedirs(outdir, exist_ok=True)
        audio = os.path.join(outdir, "01-simulated-narration.mp3")
        words = max(1, len(script.get("text", "").split()))
        seconds = max(6.0, words / 2.6)
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=196:duration={seconds:.2f}",
                        "-af", "volume=0.25", "-c:a", "libmp3lame", audio],
                       check=True, capture_output=True)
        timings = audio + ".timings.json"
        with open(timings, "w", encoding="utf-8") as fh:
            json.dump({"words": _fake_words(script.get("text", ""), seconds),
                       "simulated": True}, fh)
        return {"audio": audio, "voice": "SIMULATED (tone, not narration)",
                "used": "simulation tone", "timings": timings,
                "duration": _duration(audio)}

    # --------------------------------------------------------------- music
    def music(self, audio: str, context: dict) -> dict:
        if not shutil.which("ffmpeg"):
            raise CapabilityMissing("render", self.hints["render"])
        outdir = os.path.join(self.project_dir(context), "mixed")
        os.makedirs(outdir, exist_ok=True)
        output = os.path.join(outdir, "mixed.mp3")
        subprocess.run(["ffmpeg", "-y", "-i", audio, "-af",
                        "loudnorm=I=-14:TP=-1.5:LRA=11",
                        "-c:a", "libmp3lame", output],
                       check=True, capture_output=True)
        # Mirror src/music.py::_carry_timings: the caption timings travel with
        # the mixed track, so subtitles stay synced to the narration.
        sidecar = audio + ".timings.json"
        if os.path.exists(sidecar):
            shutil.copyfile(sidecar, output + ".timings.json")
        return {"audio": output, "kind": "simulated_bed",
                "detail": {"simulated": True,
                           "note": "demo bed only — no music library track used"}}

    # -------------------------------------------------------------- render
    def render(self, script: dict, audio: str, visuals: dict, context: dict,
               disclosure: bool = False, disclosure_text: str = "") -> dict:
        from src.config import load_config
        from src.video import build_video
        if not shutil.which("ffmpeg"):
            raise CapabilityMissing("render", self.hints["render"])
        config = load_config("config.yaml")
        videos_dir = os.path.join(self.project_dir(context), "videos")
        os.makedirs(videos_dir, exist_ok=True)
        fmt = script.get("format", "short")
        width, height = (1920, 1080) if fmt == "long" else (1080, 1920)
        output = os.path.join(videos_dir, "01-simulated.mp4")
        build_video(script, audio, output,
                    visuals=[a["path"] for a in (visuals.get("assets") or [])
                             if a.get("path")] or None,
                    width=width, height=height,
                    bitrate=config.get("video_bitrate", "10M"),
                    min_resolution=int(config.get("min_resolution", 1080) or 1080),
                    end_card_text="Simulation — not for publishing",
                    transitions=config.get("transitions", "varied") or "varied",
                    safe_zone=0.25, karaoke=True, show_citations=True,
                    loop_ending=False, cover_frame=False)
        with open(output + ".disclosure.json", "w", encoding="utf-8") as fh:
            json.dump({"applied": bool(disclosure),
                       "text": disclosure_text if disclosure else "",
                       "simulated": True}, fh)
        return {"video": output, "captions": output + ".ass",
                "timings": audio + ".timings.json"}

    # ---------------------------------------------------------- thumbnails
    def thumbnail(self, script: dict, fmt: str, context: dict) -> list:
        return  # no Pillow in the simulation path: packaging warns honestly

    # --------------------------------------------------------------- seo
    def seo(self, script: dict, fmt: str, context: dict) -> dict:
        topic = script.get("topic", "documentary")
        return {
            "format": fmt, "topic": topic,
            "titles": [f"{topic[:52].title()} — The Deep Scan (simulation)"],
            "recommended_title": f"{topic[:52].title()} — The Deep Scan (simulation)",
            "description": (f"SIMULATION RUN — not a publishable documentary.\n\n"
                            f"{script.get('hook', '')}"),
            "tags": ["simulation", "demo"], "pinned_comment": "Simulation.",
            "sources": script.get("sources") or [],
        }

    # ----------------------------------------------------------------- qa
    def qa(self, video: str, script: dict, narration: str, context: dict):
        from src.qa import run_qa
        report_path = os.path.join(self.project_dir(context), "qa_report.json")
        ok = run_qa(video, narration=narration or None,
                    script_text=script.get("text", ""),
                    title=script.get("topic", ""), report_path=report_path,
                    fmt=script.get("format", "short"), script=script)
        with open(report_path, encoding="utf-8") as fh:
            return ok, json.load(fh)


def _fake_words(text: str, seconds: float) -> list[dict]:
    words = (text or "").split()
    if not words:
        return []
    step = seconds / len(words)
    return [{"text": word, "start": round(i * step, 3),
             "end": round((i + 1) * step, 3)} for i, word in enumerate(words)]


def simulation_notice() -> str:
    return ("SIMULATED production — every artefact is demo-only and must "
            "never be published; narration audio is a tone, sources are "
            "example.org placeholders.")
