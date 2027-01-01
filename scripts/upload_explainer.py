"""Opt-in CI uploader for a rendered explainer package.

Called by .github/workflows/daily.yml after `src.explainer` succeeds.
Preserves every safety gate in src/upload.py:
  - Skips cleanly (exit 0) if UPLOAD_ENABLED != "true".
  - Skips cleanly (exit 0) if YT_TOKEN / token.json is not configured.
  - Skips cleanly (exit 0) if <episode_dir>/approval.json is missing.
  - Uploads via `src.upload --publish-at-peak` (private + scheduled publishAt)
    so there is always a review window before peak publishing.
  - Writes upload_result.json beside the rendered MP4 for the run artifact.
"""

import argparse
import json
import os
import sys

try:
    from scripts import daily_queue
    from src.upload import approval_path_for, assert_upload_permitted, youtube_credentials
    from src.upload import main as upload_main
except ImportError:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from scripts import daily_queue
    from src.upload import approval_path_for, assert_upload_permitted, youtube_credentials
    from src.upload import main as upload_main

THUMBNAIL_CANDIDATES = ("thumbnail.jpg", "thumbnail.png", "cover.jpg", "cover.png")


def find_thumbnail(out_dir, episode):
    """Return an optional thumbnail path beside the render output or package."""
    explicit = ((episode.get("explainer") or {}).get("thumbnail") or "").strip()
    if explicit:
        candidate = explicit if os.path.isabs(explicit) else os.path.join(out_dir, explicit)
        if os.path.exists(candidate):
            return candidate
    for name in THUMBNAIL_CANDIDATES:
        candidate = os.path.join(out_dir, name)
        if os.path.exists(candidate):
            return candidate
    return ""


def _uses_ai_art(scene):
    """True if the main visual, painted background or host was AI-made."""
    layers = [scene.get("visual"), *(scene.get("illustration") or {}).values()]
    return any(isinstance(layer, dict) and layer.get("ai_generated") for layer in layers)


def build_upload_args(episode_dir, out_dir, episode, report, config_path="config.yaml"):
    """Build CLI args for `src.upload.main` from an explainer render output."""
    exp = episode.get("explainer") or {}
    video_path = report.get("video") or ""
    if not video_path or not os.path.exists(video_path):
        raise ValueError(f"Rendered video not found: {video_path!r}")
    title = (exp.get("title") or episode.get("topic") or episode.get("id") or "Untitled").strip()[:100]
    desc_path = os.path.join(out_dir, "description.md")
    description = ""
    if os.path.exists(desc_path):
        with open(desc_path, encoding="utf-8") as fh:
            description = fh.read().strip()[:5000]
    fmt = report.get("format") or exp.get("format") or "long"
    args = [
        "--video", video_path,
        "--title", title,
        "--description", description,
        "--format", fmt if fmt in ("short", "long") else "long",
        "--topic", str(episode.get("topic") or episode.get("id") or ""),
        "--episode-dir", episode_dir,
        "--config", config_path,
        "--publish-at-peak",
    ]
    thumb = find_thumbnail(out_dir, episode)
    if thumb:
        args.extend(["--thumbnail", thumb])
    scenes = exp.get("scenes") or []
    if any(_uses_ai_art(scene) for scene in scenes):
        args.append("--contains-synthetic")
    return args


def write_result(out_dir, status, detail, episode_id=""):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "upload_result.json")
    payload = {"episode_id": episode_id, "status": status, "detail": detail}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Opt-in uploader for rendered explainers.")
    parser.add_argument("--episode", required=True, help="Episode directory containing episode.json.")
    parser.add_argument("--out", required=True, help="Explainer output directory.")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--record-release", action="store_true",
                        help="Mark the episode on its GitHub release so it is posted only once.")
    args = parser.parse_args(argv)

    with open(os.path.join(args.episode, "episode.json"), encoding="utf-8") as fh:
        episode = json.load(fh)
    episode_id = str(episode.get("id") or os.path.basename(args.episode))

    if os.environ.get("UPLOAD_ENABLED", "") != "true":
        msg = "UPLOAD_ENABLED is not 'true'; keeping render as artifact only."
        print(f"::notice::{msg}")
        write_result(args.out, "skipped", msg, episode_id)
        return 0

    if not os.environ.get("YT_TOKEN") and not os.path.exists("token.json"):
        msg = "YT_TOKEN secret is not configured; keeping render as artifact only."
        print(f"::notice::{msg}")
        write_result(args.out, "skipped", msg, episode_id)
        return 0

    approval_path = approval_path_for(args.episode)
    if not os.path.exists(approval_path):
        msg = (
            f"Approval file {approval_path} is missing; keeping render as artifact "
            "only. Add approval.json with approved=true, episode_id, and mp4_sha256 "
            "to allow upload."
        )
        print(f"::notice::{msg}")
        write_result(args.out, "skipped", msg, episode_id)
        return 0

    report_path = os.path.join(args.out, "explainer_report.json")
    with open(report_path, encoding="utf-8") as fh:
        report = json.load(fh)

    upload_args = build_upload_args(args.episode, args.out, episode, report, args.config)
    if args.record_release:
        # Check everything that can be refused before claiming the episode: after
        # the claim, a failure is treated as "maybe posted" and never retried.
        assert_upload_permitted(args.episode, video_path=report["video"])
        youtube_credentials()
        daily_queue.mark(args.episode, daily_queue.POSTING, {"episode_id": episode_id})
    rc = upload_main(upload_args)
    if rc == 0:
        if args.record_release:
            daily_queue.mark(args.episode, daily_queue.POSTED, {"episode_id": episode_id})
        msg = f"Scheduled upload complete for {episode_id}."
        print(f"::notice::{msg}")
        write_result(args.out, "uploaded", msg, episode_id)
    else:
        write_result(args.out, "failed", f"src.upload exited with {rc}", episode_id)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
