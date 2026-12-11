"""Deep Scan master orchestrator package.

A central coordinator for the documentary production pipeline already in
this repo. It does not replace `src/run.py` (the daily automated path) and
does not duplicate research, scripting, narration, music, rendering, QA,
thumbnails, or upload planning — its agents call those existing modules.

See docs/orchestrator.md for the architecture and usage.
"""

from __future__ import annotations

from src.orchestrator.contracts import STAGE_LABELS, STAGES, ContractError

__all__ = ["STAGES", "STAGE_LABELS", "ContractError"]
