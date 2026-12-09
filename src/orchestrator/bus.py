"""Append-only message bus for orchestrator <-> agent communication.

Every message (task, result, error, progress, approval, human decision) is
appended to `data/orchestrator/<project_id>/bus.jsonl`. Append-only gives:

- a complete audit trail of who was asked to do what, and what they said
  (this is what "never fabricate completed work" is checked against);
- crash safety (a half-written tail line is ignored on read);
- cheap tailing for the dashboard while a production is running.

Writes are locked per project (POSIX advisory lock via fcntl when
available) so the dashboard server and a running production can share a
project directory without interleaving partial lines.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from datetime import datetime, timezone

try:  # POSIX only; the pipeline targets Linux/macOS.
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

_LOCK = threading.Lock()

MESSAGE_KINDS = ("task", "result", "error", "progress", "status",
                 "approval", "decision", "note", "handoff", "feedback")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MessageBus:
    """JSONL sink/source for one project's agent messages."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    # ------------------------------------------------------------ write
    def append(self, kind: str, *, agent: str = "orchestrator",
               stage: str = "", payload: dict | None = None) -> dict:
        if kind not in MESSAGE_KINDS:
            raise ValueError(f"unknown message kind {kind!r}; "
                             f"expected one of {MESSAGE_KINDS}")
        entry = {"kind": kind, "agent": agent, "stage": stage,
                 "at": _now(), "payload": dict(payload or {})}
        line = json.dumps(entry, ensure_ascii=False)
        with _LOCK:
            with open(self.path, "a", encoding="utf-8") as fh:
                if fcntl is not None:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                    except OSError:  # pragma: no cover - exotic filesystem
                        pass
                fh.write(line + "\n")
                fh.flush()
                if fcntl is not None:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:  # pragma: no cover
                        pass
        return entry

    task = lambda self, **kw: self.append("task", **kw)          # noqa: E731
    result = lambda self, **kw: self.append("result", **kw)      # noqa: E731
    error = lambda self, **kw: self.append("error", **kw)        # noqa: E731
    progress = lambda self, **kw: self.append("progress", **kw)  # noqa: E731
    status = lambda self, **kw: self.append("status", **kw)      # noqa: E731
    approval = lambda self, **kw: self.append("approval", **kw)  # noqa: E731
    decision = lambda self, **kw: self.append("decision", **kw)  # noqa: E731
    note = lambda self, **kw: self.append("note", **kw)          # noqa: E731

    # ------------------------------------------------------------- read
    def read(self) -> list[dict]:
        """All valid messages. A truncated trailing line is skipped, never
        fatal — a crash mid-write must not brick the project."""
        out: list[dict] = []
        if not os.path.exists(self.path):
            return out
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        parsed = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict) and "kind" in parsed:
                        out.append(parsed)
        except OSError:
            return out
        return out

    def iter_kind(self, kind: str) -> Iterator[dict]:
        for entry in self.read():
            if entry.get("kind") == kind:
                yield entry

    def last(self, kind: str | None = None) -> dict | None:
        found = None
        for entry in self.read():
            if kind is None or entry.get("kind") == kind:
                found = entry
        return found

    def errors(self) -> list[dict]:
        return [e for e in self.iter_kind("error")]

    def recent(self, limit: int = 50) -> list[dict]:
        return self.read()[-limit:]
