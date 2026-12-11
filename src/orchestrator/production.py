"""Production Manager: trigger and MONITOR the existing pipeline.

P4 of the Grok blueprint. This module deliberately contains no renderer, no
TTS, no music mixer and no uploader: those already exist and are already
tested (`src/narrate.py`, `src/music.py`, `src/video.py`, `src/qa.py`,
`src/seo.py`, `src/thumbnail.py`, `src/upload.py`). Its whole job is:

1. **Trigger** — run the repository's own daily pipeline (`python -m src.run`)
   as a subprocess, exactly the way `.github/workflows/daily.yml` does, so
   there is one production path and no second paid rendering system.
2. **Monitor** — read what that pipeline already writes (`data/run_log.json`,
   `data/run_outputs_manifest.json`, `data/videos/**`, `data/qa_report_*.json`)
   and turn it into a structured status a human or the orchestrator can act on.
3. **Verify** — apply the retention contract from `src/run_outputs.py`
   (`verify_retention`) so "the videos exist" means a real, non-truncated MP4
   is on disk, not that a log line was printed.

Nothing here uploads. Publishing still requires the human gate in
`orchestrator.human_approve_production()` plus `UPLOAD_ENABLED`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

from src.run_outputs import artifact_paths, build_manifest, missing_required, verify_retention

# Terminal states a production step can report in data/run_log.json.
FAILED_STEPS = ("failed", "error")
STATUS_FILE = "data/production_status.json"
MANIFEST_PATH = "data/run_outputs_manifest.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: str):
    """Parsed JSON, or an empty container when the file is absent/corrupt."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def read_run_log(root: str = "."):
    """The per-run step log `src/run.py` already writes.

    Older runs wrote a bare list of steps, newer ones a dict with "steps".
    Both are returned as-is; the consumers below accept either shape.
    """
    log = _read_json(os.path.join(root, "data", "run_log.json"))
    return log if isinstance(log, (dict, list)) else {}


def step_statuses(log: dict) -> dict[str, str]:
    """Flatten the pipeline's step log into {step: status}.

    `run.py` writes `{"steps": [{"name":..., "status":..., "detail":...}]}`
    (older runs wrote a bare list). Both shapes are accepted so monitoring an
    existing artefact never crashes.
    """
    steps = log.get("steps") if isinstance(log, dict) else log
    statuses: dict[str, str] = {}
    for step in steps or []:
        if isinstance(step, dict) and step.get("name"):
            statuses[str(step["name"])] = str(step.get("status", ""))
    return statuses


def failed_steps(log: dict) -> list[dict]:
    steps = log.get("steps") if isinstance(log, dict) else log
    return [s for s in steps or []
            if isinstance(s, dict)
            and str(s.get("status", "")).lower() in FAILED_STEPS]


def pipeline_status(root: str = ".") -> dict:
    """A structured, honest view of what the existing pipeline actually did."""
    log = read_run_log(root)
    statuses = step_statuses(log)
    manifest = _read_json(os.path.join(root, MANIFEST_PATH))
    retention = verify_retention(root, expect_videos=True)
    videos = build_manifest(root).get("categories", {})
    return {
        "checked_at": _now(),
        "root": os.path.abspath(root),
        "steps_run": len(statuses),
        "steps": statuses,
        "failed_steps": failed_steps(log),
        "videos": len(videos.get("long_videos") or [])
        + len(videos.get("short_videos") or []),
        "manifest_present": bool(manifest),
        "manifest_files": len(manifest.get("files") or []),
        "missing_required": (missing_required(root, manifest)
                             if manifest else []),
        "retention_ok": retention["ok"],
        "retention_problems": retention["problems"],
        "completed": bool(statuses) and not failed_steps(log) and retention["ok"],
        "publishes_anything": False,
    }


def write_status(root: str = ".", path: str = "") -> dict:
    status = pipeline_status(root)
    target = path or os.path.join(root, STATUS_FILE)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(status, fh, indent=2)
    os.replace(tmp, target)
    return status


def pipeline_command(config_path: str = "config.yaml", extra: list | None = None) -> list[str]:
    """The same invocation the GitHub workflow uses — one production path."""
    return [sys.executable, "-m", "src.run", "--config", config_path,
            *(extra or [])]


def trigger(root: str = ".", *, config_path: str = "config.yaml",
            extra: list | None = None, dry_run: bool = True,
            timeout: int | None = None) -> dict:
    """Start the existing pipeline (never a second renderer).

    `dry_run=True` (the default) is a REFUSAL: it returns the command that
    would run so a human can inspect it. No subprocess is started, no paid API
    is touched, nothing is rendered. Pass `dry_run=False` to actually run.
    """
    command = pipeline_command(config_path, extra)
    record = {"triggered_at": _now(), "command": command, "cwd": os.path.abspath(root),
              "started": False, "returncode": None, "dry_run": bool(dry_run)}
    if dry_run:
        record["note"] = ("dry run: nothing was executed; re-run with "
                          "dry_run=False to start the real pipeline")
        return record
    completed = subprocess.run(command, cwd=root, capture_output=True,
                               text=True, timeout=timeout, check=False)
    record.update(started=True, returncode=completed.returncode,
                  stdout_tail=completed.stdout[-4000:],
                  stderr_tail=completed.stderr[-4000:])
    record["status"] = write_status(root)
    return record


def monitor(root: str = ".", path: str = "") -> dict:
    """Refresh the monitoring snapshot the dashboard reads."""
    return write_status(root, path)


def upload_paths() -> list[str]:
    """Exactly what CI should upload (delegates to the single source of truth)."""
    return artifact_paths()


def manifest_check(root: str = ".") -> dict:
    """Build a fresh manifest view without writing (read-only)."""
    manifest = build_manifest(root)
    return {"files": len(manifest.get("files") or []),
            "categories": manifest.get("categories") or {},
            "missing_required": missing_required(root, manifest)}
