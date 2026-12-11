"""The Topic Hunter's historical topic database.

One JSON file per project (`<project>/topic_database.json`) recording:

- every topic ever proposed, its best score, how many cycles it appeared in,
  and its status (`proposed` / `selected` / `rejected` / `researched`);
- every cycle: timestamp, candidate count, returned count, source status, and
  which free providers were reachable;
- manual search queries and what they matched.

This is what "avoid duplicate topics" and "maintain a historical topic
database" are implemented with, and it is the agent's memory across runs — no
in-memory state, no hidden global.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

VERSION = 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (topic or "").lower()).strip()


class TopicDatabase:
    def __init__(self, path: str):
        self.path = path
        self._data = {"version": VERSION, "topics": {}, "cycles": [], "searches": []}
        self.load()

    # ------------------------------------------------------------- storage
    def load(self) -> TopicDatabase:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self._data.update({
                    "topics": data.get("topics") or {},
                    "cycles": data.get("cycles") or [],
                    "searches": data.get("searches") or [],
                })
        except (OSError, ValueError):
            pass  # a missing or corrupt database starts fresh, never crashes a run
        return self

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._data, fh, indent=2)
        os.replace(tmp, self.path)

    # -------------------------------------------------------------- queries
    def seen(self, topic: str) -> bool:
        """True when a topic (or a near-duplicate) is already recorded."""
        key = _key(topic)
        if not key:
            return False
        if key in self._data["topics"]:
            return True
        try:
            from src.similarity import similarity
            known = list(self._data["topics"])
            return any(similarity(topic, other, corpus=known) >= 0.85
                       for other in known)
        except Exception:  # noqa: BLE001
            return False

    def best(self, topic: str) -> dict:
        return self._data["topics"].get(_key(topic), {})

    def stats(self) -> dict:
        topics = self._data["topics"]
        scores = [t.get("best_score", 0) for t in topics.values()]
        return {"topics_tracked": len(topics),
                "cycles_run": len(self._data["cycles"]),
                "searches": len(self._data["searches"]),
                "best_score": max(scores) if scores else 0.0,
                "selected": sum(1 for t in topics.values()
                                if t.get("status") == "selected")}

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Manual topic search over the recorded database (substring + score)."""
        needle = (query or "").strip().lower()
        hits = []
        for key, entry in self._data["topics"].items():
            if needle and needle not in key and needle not in entry.get("topic", "").lower():
                continue
            hits.append({"topic": entry.get("topic", key),
                         "status": entry.get("status", ""),
                         "best_score": entry.get("best_score", 0.0),
                         "times_seen": entry.get("times_seen", 1),
                         "first_seen": entry.get("first_seen", "")})
        hits.sort(key=lambda h: h["best_score"], reverse=True)
        if needle:
            self._data["searches"].append({"query": query, "at": _now(),
                                           "matches": len(hits)})
            self.save()
        return hits[:limit]

    def rotate_offset(self) -> int:
        """Cycle count — used to rotate the seed corpus between cycles."""
        return len(self._data["cycles"])

    # --------------------------------------------------------------- writes
    def record_cycle(self, *, candidates: int, returned: int, sources: dict,
                     providers_unavailable: dict | None = None,
                     notes: list | None = None) -> dict:
        cycle = {"cycle": len(self._data["cycles"]) + 1, "at": _now(),
                 "candidates_evaluated": candidates, "returned": returned,
                 "sources": dict(sources or {}),
                 "providers_unavailable": dict(providers_unavailable or {}),
                 "notes": list(notes or [])}
        self._data["cycles"].append(cycle)
        self.save()
        return cycle

    def record_topics(self, cards: list[dict], *, cycle: int = 0) -> None:
        for card in cards:
            topic = card.get("topic_name") or ""
            key = _key(topic)
            if not key:
                continue
            entry = self._data["topics"].get(key, {
                "topic": topic, "first_seen": _now(), "times_seen": 0,
                "cycles": [], "best_score": 0.0, "status": "proposed",
            })
            entry["times_seen"] = int(entry.get("times_seen", 0)) + 1
            entry["last_seen"] = _now()
            entry["best_score"] = max(float(entry.get("best_score") or 0),
                                      float(card.get("overall_score") or 0))
            if cycle and cycle not in entry["cycles"]:
                entry["cycles"].append(cycle)
            entry["origin"] = card.get("origin", entry.get("origin", ""))
            entry["region"] = card.get("region", "")
            entry["period"] = card.get("period", "")
            self._data["topics"][key] = entry
        self.save()

    def mark(self, topic: str, status: str) -> None:
        key = _key(topic)
        if key in self._data["topics"]:
            self._data["topics"][key]["status"] = status
            self.save()
