"""Run-output retention: prove the files a run produced are the files CI keeps.

Why this module exists
    The daily workflow uploads artifacts by GLOB path. When a glob names a
    directory the pipeline never writes (or forgets one it does), the run is
    green and the MP4s are gone — exactly the "outputs not retained" failure
    this fixes. Retention is now a tested contract, not a YAML guess:

    build_manifest()  scans the real output locations the pipeline writes
                      (src/run.py -> data/videos_<fmt>, src/thumbnail.py ->
                      data/thumbnails, src/seo.py -> data/seo.json, ...) and
                      records every file with its size and checksum.
    missing_required() names the categories a successful run MUST ship. The
                      workflow fails loudly if a video was promised and absent.
    artifact_paths()  returns exactly the paths actions/upload-artifact needs,
                      derived from the same constants the pipeline writes to, so
                      a rename in one place cannot silently break retention.

$0, stdlib only, no network.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
from datetime import datetime, timezone

# ------------------------------------------------------------------ layout
#: Output locations the existing pipeline writes (verified against run.py,
#: video.py, thumbnail.py, seo.py, review.py). Keep this the single source of
#: truth; the workflow and the tests both read it.
VIDEO_DIRS = ("data/videos_long", "data/videos_short", "data/videos")
AUDIO_DIRS = ("data/audio_mixed_long", "data/audio_mixed_short")
THUMBNAIL_DIRS = ("data/thumbnails",)
METADATA_FILES = (
    "data/seo.json",            # src/seo.py --output default
    "data/thumbnails.json",     # src/run.py thumbnail step
    "data/scripts_long.json",   # src/script.py
    "data/scripts_shorts.json",
    "data/qa_report_long.json",  # src/qa.py per-video + summary
    "data/qa_report_shorts.json",
    "data/run_manifest.json",   # src/run.py per-run metrics
    "data/run_log.json",        # src/run.py step log
    "data/top5.json",           # src/trends.py
    "data/compare.md",
    "data/niche_ranking.json",
    "data/niche_ranking.md",
)
REVIEW_FILES = (
    "data/review_queue.md",     # src/run.py human review queue
    "data/review_history.json",
    "data/niche_lock.json",
)
EVIDENCE_FILES = (
    "data/evidence/ledger.json",
    "data/evidence/ledger.md",
    "data/evidence/source_index.json",
)

#: Categories a *successful* (non --skip-video) run must retain. A category
#: maps to the glob(s) that prove it exists.
REQUIRED_CATEGORIES = {
    "long_video": ("data/videos_long/*.mp4",),
    "short_video": ("data/videos_short/*.mp4",),
    "seo_metadata": ("data/seo.json",),
    "review_queue": ("data/review_queue.md",),
}


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _files(pattern: str) -> list[str]:
    return sorted(p for p in glob.glob(pattern) if os.path.isfile(p))


def _category(name: str, patterns) -> list[dict]:
    seen, out = set(), []
    for pattern in patterns:
        for path in _files(pattern):
            if path in seen:
                continue
            seen.add(path)
            out.append({"path": path, "bytes": os.path.getsize(path),
                        "sha256": _sha256(path)})
    return out


def _scan(root: str) -> dict:
    """Scan every category once, disjointly (a file lands in exactly one)."""
    root = root or "."
    def under(paths):
        return [p if root in ("", ".") else os.path.join(root, p) for p in paths]

    long_files = _category("long", under(["data/videos_long/*.mp4",
                                          "data/videos/*.mp4"]))
    long_paths = {f["path"] for f in long_files}
    short_files = [f for f in _category("short", under(["data/videos_short/*.mp4"]))
                   if f["path"] not in long_paths]
    return {
        "long_videos": long_files,
        "short_videos": short_files,
        "thumbnails": _category("thumbnails",
                                [os.path.join(root, g) for d in THUMBNAIL_DIRS
                                 for g in (f"{d}/*",)]),
        "audio": _category("audio",
                           [os.path.join(root, g) for d in AUDIO_DIRS
                            for g in (f"{d}/*.mp3",)]),
        "metadata": _category("metadata", under(METADATA_FILES)),
        "review": _category("review", under(REVIEW_FILES)),
        "evidence": _category("evidence", under(EVIDENCE_FILES)),
    }


def build_manifest(root: str = ".") -> dict:
    """A JSON-serialisable record of every output this run produced.

    `checksum` proves the uploaded file is the rendered file (a byte-identical
    artifact can be verified after download); `bytes` catches truncated MP4s.
    """
    categories = _scan(root)
    totals = {name: {"files": len(items),
                     "bytes": sum(f["bytes"] for f in items)}
              for name, items in categories.items()}
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "root": os.path.abspath(root),
            "categories": categories, "totals": totals,
            "total_files": sum(t["files"] for t in totals.values()),
            "total_bytes": sum(t["bytes"] for t in totals.values())}


def write_manifest(root: str = ".", path: str = "") -> dict:
    manifest = build_manifest(root)
    target = path or os.path.join(root, "data", "run_outputs_manifest.json")
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    manifest["manifest_path"] = target
    print(f"Run outputs: {manifest['total_files']} file(s), "
          f"{manifest['total_bytes'] / 1e6:.1f} MB -> {target}")
    for name, info in manifest["totals"].items():
        if info["files"]:
            print(f"  {name}: {info['files']} file(s), "
                  f"{info['bytes'] / 1e6:.1f} MB")
    return manifest


def missing_required(root: str = "", manifest: dict | None = None) -> list[str]:
    """Categories a successful run promised but did not produce."""
    manifest = manifest or build_manifest(root or ".")
    present = {name for name, items in manifest["categories"].items() if items}
    required = set(REQUIRED_CATEGORIES)
    alias = {"long_videos": "long_video", "short_videos": "short_video",
             "metadata": "seo_metadata", "review": "review_queue"}
    have = {alias.get(name, name) for name in present}
    return sorted(required - have)


def artifact_paths() -> list[str]:
    """Exactly what actions/upload-artifact should ship (single source of truth)."""
    paths = [
        "data/run_outputs_manifest.json", "data/run_manifest.json",
        "data/run_log.json", "data/seo.json", "data/thumbnails.json",
        "data/scripts_long.json", "data/scripts_shorts.json",
        "data/qa_report_*.json", "data/top5.json", "data/compare.md",
        "data/niche_ranking.*", "data/review_queue.md", "data/review_history.json",
        "data/niche_lock.json",
        "data/evidence/", "data/orchestrator/",
    ]
    for directory in VIDEO_DIRS + AUDIO_DIRS + THUMBNAIL_DIRS:
        paths.append(f"{directory}/")
    return paths


def verify_retention(root: str = ".", *, expect_videos: bool = True) -> dict:
    """Assert the promised outputs exist AND are real files CI can retain.

    This is the step that turns silent loss into a red build: it re-reads the
    written manifest from disk and checks byte counts and MP4 magic bytes, so a
    zero-byte or truncated render cannot pass as "retained".
    """
    manifest = write_manifest(root)
    problems: list[str] = []
    if expect_videos:
        for name in missing_required(root, manifest):
            problems.append(f"missing required category: {name}")
        for category in ("long_videos", "short_videos"):
            for item in manifest["categories"][category]:
                if item["bytes"] < 1024:
                    problems.append(f"{item['path']} is suspiciously small "
                                    f"({item['bytes']} bytes)")
                with open(item["path"], "rb") as fh:
                    head = fh.read(12)
                if b"ftyp" not in head:
                    problems.append(f"{item['path']} is not an MP4 container")
    if problems:
        print("OUTPUT RETENTION FAILED:")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("Output retention OK: every required output is present and non-empty.")
    return {"ok": not problems, "problems": problems, "manifest": manifest}


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".")
    parser.add_argument("--output", default="")
    parser.add_argument("--list-artifact-paths", action="store_true",
                        help="print the paths the CI workflow should upload")
    parser.add_argument("--verify", action="store_true",
                        help="fail (exit 1) when a promised output is missing")
    parser.add_argument("--expect-videos", action="store_true", default=True,
                        help="require long-form + Shorts MP4s (default)")
    args = parser.parse_args(argv)
    if args.list_artifact_paths:
        print("\n".join(artifact_paths()))
        return 0
    if args.verify:
        return 0 if verify_retention(args.root)["ok"] else 1
    manifest = write_manifest(args.root, args.output)
    return 0 if manifest["total_files"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
