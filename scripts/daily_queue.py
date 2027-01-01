"""Choose what the daily run does, and make sure no episode is posted twice.

A queued episode (episodes/queue.txt) is in one of these states:
  - not approved yet (no approval.json): the daily run renders it for review.
  - approved: the exact MP4 the owner watched is stored in the GitHub release
    `episode-<id>`. The daily run downloads and posts that file. It is never
    re-rendered, because a new render has a different sha256 from the approval.
  - posting.json / posted.json on that release: an upload was started / finished.
    The episode is skipped. posting.json alone means the run died mid-upload:
    check YouTube, and delete that asset only if the video is not there.

Commands:
  python scripts/daily_queue.py select [--episode ID]
  python scripts/daily_queue.py approve --episode DIR --out RENDER_DIR --approved-by NAME
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.upload import approval_path_for, file_sha256  # noqa: E402

POSTING, POSTED = "posting.json", "posted.json"
VIDEO_ASSET = "video.mp4"


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False)


def _gh_ok(*args):
    result = gh(*args)
    if result.returncode != 0:
        raise SystemExit(f"gh {args[0]} {args[1]} failed: {result.stderr.strip()}")
    return result.stdout


def release_tag(episode_dir):
    return f"episode-{os.path.basename(os.path.normpath(episode_dir))}"


def episode_path(entry):
    return entry if entry.startswith("episodes/") else f"episodes/{entry}"


def read_queue(path="episodes/queue.txt"):
    with open(path, encoding="utf-8") as fh:
        lines = [line.split("#", 1)[0].strip() for line in fh]
    return [episode_path(line) for line in lines if line]


def release_assets(tag):
    """Asset names of the release. Any gh failure stops the run: guessing could double-post."""
    data = json.loads(_gh_ok("release", "view", tag, "--json", "assets"))
    return {asset["name"] for asset in data["assets"]}


def choose(episode_dirs, assets_for=release_assets):
    """Return (episode_dir, approved). Approved episodes go before unapproved ones."""
    unapproved = None
    for directory in episode_dirs:
        if not os.path.exists(approval_path_for(directory)):
            unapproved = unapproved or directory
            continue
        assets = assets_for(release_tag(directory))
        if POSTED in assets:
            print(f"::notice::{directory} is already posted; skipping.")
        elif POSTING in assets:
            print(f"::warning::{directory}: an earlier upload started but did not finish. "
                  f"Check YouTube; delete {POSTING} from release {release_tag(directory)} "
                  "only if the video is not there.")
        else:
            return directory, True
    return unapproved, False


def fetch_approved(episode_dir, out_dir):
    """Download the approved render and point its report at the local file."""
    os.makedirs(out_dir, exist_ok=True)
    _gh_ok("release", "download", release_tag(episode_dir), "--dir", out_dir, "--clobber")
    report_path = os.path.join(out_dir, "explainer_report.json")
    with open(report_path, encoding="utf-8") as fh:
        report = json.load(fh)
    report["video"] = os.path.join(out_dir, VIDEO_ASSET)
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)


def mark(episode_dir, name, payload):
    """Attach a state marker. Fails if it already exists, so it doubles as a lock."""
    with tempfile.TemporaryDirectory() as temp:
        path = os.path.join(temp, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        _gh_ok("release", "upload", release_tag(episode_dir), path)


def select(episode=""):
    dirs = [episode_path(episode)] if episode else read_queue()
    directory, approved = choose(dirs)
    values = {"EMPTY_QUEUE": "1"}
    if directory:
        out_dir = f"data/explainer/{os.path.basename(os.path.normpath(directory))}"
        if approved:
            fetch_approved(directory, out_dir)
        values = {"EP_DIR": directory, "EP_OUT": out_dir, "EP_APPROVED": "1" if approved else "0"}
    else:
        print("::notice::Nothing to do today. Add an episode id to episodes/queue.txt.")
    target = os.environ.get("GITHUB_ENV")
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    print(lines, end="")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(lines)
    return 0


def approve(episode_dir, out_dir, approved_by):
    """Store a watched, clean render in its release and write approval.json."""
    with open(os.path.join(episode_dir, "episode.json"), encoding="utf-8") as fh:
        episode = json.load(fh)
    with open(os.path.join(out_dir, "explainer_report.json"), encoding="utf-8") as fh:
        report = json.load(fh)
    audit = episode.get("audit") or {}
    if audit.get("research_approved") is not True or audit.get("script_approved") is not True:
        raise SystemExit("Refusing: the facts and script are not both approved in episode.json.")
    if report.get("human_approved") is not True or report.get("preview"):
        raise SystemExit("Refusing: this is a preview render. Render it again without --preview.")
    with tempfile.TemporaryDirectory() as temp:
        video = shutil.copy(report["video"], os.path.join(temp, VIDEO_ASSET))
        digest = file_sha256(video)
        _gh_ok("release", "create", release_tag(episode_dir), video,
               os.path.join(out_dir, "description.md"),
               os.path.join(out_dir, "explainer_report.json"),
               "--title", f"Approved video: {episode['id']}", "--latest=false",
               "--notes", f"Approved by {approved_by}. sha256 {digest}")
    with open(approval_path_for(episode_dir), "w", encoding="utf-8") as fh:
        json.dump({"approved": True, "approved_by": approved_by,
                   "episode_id": episode["id"], "mp4_sha256": digest}, fh, indent=2)
    print(f"Approved {episode['id']}. Commit approval.json and add the id to episodes/queue.txt.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    pick = sub.add_parser("select")
    pick.add_argument("--episode", default="")
    ok = sub.add_parser("approve")
    ok.add_argument("--episode", required=True)
    ok.add_argument("--out", required=True)
    ok.add_argument("--approved-by", required=True)
    args = parser.parse_args(argv)
    if args.command == "select":
        return select(args.episode)
    return approve(args.episode, args.out, args.approved_by)


if __name__ == "__main__":
    raise SystemExit(main())
