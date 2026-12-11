"""Topic Hunter: the Deep Scan agent that discovers documentary topics.

The agent itself lives in `agents/topic_hunter_agent.py`; this package holds the
supporting, unit-testable pieces:

- `seeds`        — the curated historical seed corpus (subject areas, never claims)
- `discover`     — turn live trend entries + seeds into candidate topics
- `coverage`     — estimate how much documentary coverage already exists
- `scoring`      — the 100-point weighted evaluation
- `database`     — the persistent topic database (dedupe + history + manual search)
- `cards`        — the 13-field topic card (premise, angles, titles, sources, ...)
"""

from src.orchestrator.agents.topic_hunter.discover import discover_candidates

__all__ = ["discover_candidates"]
