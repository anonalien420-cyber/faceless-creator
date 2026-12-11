"""Render a complete OFFLINE sample animation episode (Issue #22, AC 2+3).

    python -m src.animation.sample [--approve] [--profile ...] [--format short]

The sample is clearly labelled ``SAMPLE`` everywhere: its two factual claims
are real, sourced statements reused from the repository's existing
``episodes/giza-pyramid-short`` test fixture (Wadi al-Jarf papyri DOI +
UNESCO World Heritage listing), and every other sentence is framing that
asserts nothing. No fact, quote or date is invented here.

What it proves end to end, with zero network access:

    approved script + evidence -> storyboard + scene manifest (validated)
    -> style bible -> provenance-tracked assets -> local ffmpeg render
    -> captions (ASS/SRT) + repo-licensed music bed -> visual QA report
    -> human review queue (never auto-approved, never uploaded)

``--approve`` records the human acceptance explicitly (for demo runs only);
without it, the publish plan shows the approval blockers, which is the
default honest state.
"""

from __future__ import annotations

import argparse
import os
import sys

from src.animation.formats import PROFILE_IDS
from src.animation.pipeline import AnimationPipeline

SAMPLE_ID = "sample-animation-great-pyramid"
SAMPLE_TOPIC = "How the Great Pyramid was built (SAMPLE episode)"
SAMPLE_NICHE = "history mysteries"

#: Verbatim from episodes/giza-pyramid-short/episode.json — real, sourced,
#: and labelled a fixture there too.
SAMPLE_CLAIMS = (
    {
        "id": "C001",
        "text": ("The Wadi al-Jarf papyri record crews transporting "
                 "limestone to the pyramid of Khufu at Giza."),
        "tier": "KNOWN",
        "source": {
            "title": ("The Harbor of Khufu on the Red Sea Coast at "
                      "Wadi al-Jarf, Egypt"),
            "url": "https://doi.org/10.5615/neareastarch.77.1.0004",
        },
    },
    {
        "id": "C002",
        "text": ("UNESCO lists the pyramid fields from Giza to Dahshur, "
                 "including the Great Pyramid, as a World Heritage site."),
        "tier": "KNOWN",
        "source": {
            "title": "Memphis and its Necropolis – the Pyramid Fields "
                     "from Giza to Dahshur",
            "url": "https://whc.unesco.org/en/list/86/",
        },
    },
)

#: Five scenes; scenes 1-2 are evidence-backed, 3-5 are framing (they assert
#: nothing concrete — the same split the Scriptwriter/Evidence Auditor make).
SAMPLE_SCENES = (
    {"index": 1, "title": "Papyri on the plateau",
     "text": ("The Wadi al-Jarf papyri record crews transporting limestone "
              "to the pyramid of Khufu at Giza.")},
    {"index": 2, "title": "A protected landscape",
     "text": ("UNESCO lists the pyramid fields from Giza to Dahshur, "
              "including the Great Pyramid, as a World Heritage site.")},
    {"index": 3, "title": "How did they move them?",
     "text": ("For generations, researchers have asked how the blocks were "
              "moved into place. Ramps, sledges and water-slicked sand all "
              "appear in modern reconstructions of the work.")},
    {"index": 4, "title": "Organized hands",
     "text": ("Whatever the method, the crews worked with remarkable "
              "precision under organized conditions.")},
    {"index": 5, "title": "What survives",
     "text": ("Today the plateau draws visitors from every corner of the "
              "world, and the record that survives keeps the conversation "
              "going.")},
)

SAMPLE_SCRIPT_TEXT = " ".join(s["text"] for s in SAMPLE_SCENES)

#: Creative Director plans for the sample — varied shots so the cut exercises
#: evidence cards, a labelled reconstruction, a map and an interstitial.
SAMPLE_SCENE_PLANS = (
    {"scene": 1, "shot": "evidence_card", "keywords": ["papyri", "limestone"],
     "tier": "KNOWN", "synthetic": False, "duration_hint_seconds": 4},
    {"scene": 2, "shot": "map_or_diagram", "keywords": ["Giza", "Dahshur"],
     "tier": "KNOWN", "synthetic": False, "duration_hint_seconds": 4},
    {"scene": 3, "shot": "establishing", "keywords": ["ramps", "sledges"],
     "tier": "KNOWN", "synthetic": False, "duration_hint_seconds": 5},
    {"scene": 4, "shot": "interstitial", "keywords": ["crews", "precision"],
     "tier": "KNOWN", "synthetic": False, "duration_hint_seconds": 4},
    {"scene": 5, "shot": "closing", "keywords": ["plateau", "visitors"],
     "tier": "KNOWN", "synthetic": False, "duration_hint_seconds": 4},
)

SAMPLE_SCRIPT = {
    "text": SAMPLE_SCRIPT_TEXT,
    "word_count": len(SAMPLE_SCRIPT_TEXT.split()),
    "style": "sample_documentary",
    "format": "short",
}


def build_sample_project(root: str = "episodes",
                         project_id: str = SAMPLE_ID,
                         fast: bool = False):
    """Create (or reload) the labelled SAMPLE project with its fixture.

    ``fast=True`` shortens every scene hint to 2.5s (used by the test suite
    to keep real renders quick); the committed sample uses full hints.
    """
    plans = [dict(p) for p in SAMPLE_SCENE_PLANS]
    if fast:
        for plan in plans:
            plan["duration_hint_seconds"] = 2.5
    from src.orchestrator.project import Project

    if Project.exists(project_id, root=root):
        return Project.load(project_id, root=root)
    project = Project.create(
        SAMPLE_TOPIC, niche=SAMPLE_NICHE,
        config={"sim_format": "short", "sample": True},
        root=root, project_id=project_id, workflow="documentary")
    ledger = project.ledger()
    for claim in SAMPLE_CLAIMS:
        ledger.add_claim(
            claim_id=claim["id"], text=claim["text"], tier=claim["tier"],
            source=claim["source"], section="sample_fixture",
            verification="verbatim_source",
            method_detail="SAMPLE fixture reused from episodes/"
                          "giza-pyramid-short (real source, no invention)")
    project.save_ledger(ledger)
    project.update_context(
        script=dict(SAMPLE_SCRIPT),
        scenes=[dict(s) for s in SAMPLE_SCENES],
        claims=[{"id": c["id"], "text": c["text"], "tier": c["tier"],
                 "source": c["source"]} for c in SAMPLE_CLAIMS],
        creative={"scene_plans": plans,
                  "disclosure_required": True,
                  "disclosure_text": ("Visuals include illustrative "
                                      "reconstructions, not photographs.")},
        sample=True,
        simulated=True)
    project.event("sample_fixture_loaded",
                  {"claims": len(SAMPLE_CLAIMS),
                   "scenes": len(SAMPLE_SCENES)})
    project.save()
    return project


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.animation.sample",
        description="Render the offline SAMPLE animation episode.")
    parser.add_argument("--profile", default="documentary_animation",
                        choices=list(PROFILE_IDS))
    parser.add_argument("--format", default="short",
                        choices=["short", "long"], dest="output_format")
    parser.add_argument("--root", default="episodes")
    parser.add_argument("--approve", action="store_true",
                        help="record the HUMAN acceptance of this sample run "
                             "(demo only; without it the publish plan shows "
                             "the approval blockers)")
    args = parser.parse_args(argv)

    from src.animation.capabilities import capability_summary

    project = build_sample_project(root=args.root)
    print(f"SAMPLE project: {project.id} -> {project.dir}")
    print(capability_summary(None))

    pipeline = AnimationPipeline(project, format_profile=args.profile,
                                 output_format=args.output_format,
                                 adapters=None, root=args.root)
    report = pipeline.run()
    print(f"\nrun dir: {report['run_dir']}")
    for stage, outputs in report["steps"].items():
        print(f"  {stage:<18} {outputs.get('summary', '')}")
    qa = report.get("qa") or {}
    print(f"\nQA: {qa.get('overall')} "
          f"({len(qa.get('checks', [])) - len(qa.get('failed', []))}"
          f"/{len(qa.get('checks', []))} checks)")
    for warning in qa.get("warnings") or []:
        print(f"  warning [{warning['check']}]: {warning['detail']}")
    for failed in qa.get("failed") or []:
        print(f"  FAILED: {failed}")

    video = os.path.join(report["run_dir"], "animation.mp4")
    if os.path.exists(video):
        print(f"  cut: {video} ({os.path.getsize(video)} bytes)")
    if args.approve:
        accepted = pipeline.approve(
            by="human (sample demo flag)",
            note="recorded via --approve for the sample demonstration")
        print(f"  accepted: sha256 {accepted['video_sha256'][:16]}…")
    plan = pipeline.publish_plan()
    print("\npublish plan (dry-run, never uploads):")
    print(f"  mode={plan['mode']} public={plan['public']} "
          f"requires_human_approval={plan['requires_human_approval']} "
          f"ready_for_upload={plan['ready_for_upload']}")
    for blocker in plan["approval"]["blockers"]:
        print(f"  blocker: {blocker[:140]}")
    return 0 if (qa.get("overall") == "pass") else 1


if __name__ == "__main__":
    sys.exit(main())
