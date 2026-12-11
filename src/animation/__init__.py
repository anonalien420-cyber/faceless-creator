"""Deep Scan Animation & Visual Storytelling capability (Issue #22).

Additive package: it consumes approved script/evidence artifacts, never
invents facts, and records every task in the existing TaskStore. It does
not import ``src.upload`` and cannot publish anything.

The five formats from the issue are format profiles/skills (``formats.py``),
not autonomous agents: all animation work is attributed to the existing
``visual_agent`` in the Video Production department.
"""

from __future__ import annotations

from src.animation.formats import PROFILE_IDS, get_profile
from src.animation.schemas import (
    SCHEMA_VERSION,
    StoryboardError,
    validate_storyboard,
)

__all__ = [
    "SCHEMA_VERSION",
    "PROFILE_IDS",
    "StoryboardError",
    "get_profile",
    "validate_storyboard",
]
