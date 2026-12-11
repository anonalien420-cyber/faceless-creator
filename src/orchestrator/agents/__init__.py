"""Agent registry — the eleven specialized agents the master orchestrator
coordinates, plus the master itself.

Order here is presentation order for the dashboard; stage ownership comes
from `stages.STAGE_SPECS` so there is exactly one source of truth.
"""

from __future__ import annotations

from src.orchestrator.agents.archive_agent import ArchiveAgent
from src.orchestrator.agents.creative_director_agent import CreativeDirectorAgent
from src.orchestrator.agents.edit_sound_agent import EditSoundAgent
from src.orchestrator.agents.evidence_agent import EvidenceAgent
from src.orchestrator.agents.narration_agent import NarrationAgent
from src.orchestrator.agents.packaging_agent import PackagingAgent
from src.orchestrator.agents.qc_agent import QCAgent
from src.orchestrator.agents.research_agent import ResearchAgent
from src.orchestrator.agents.scriptwriter_agent import ScriptwriterAgent
from src.orchestrator.agents.timeline_agent import TimelineAgent
from src.orchestrator.agents.topic_hunter_agent import TopicHunterAgent
from src.orchestrator.agents.visual_agent import VisualAgent

SPECIALIZED_AGENTS = (
    TopicHunterAgent,
    ResearchAgent,
    ArchiveAgent,
    EvidenceAgent,
    TimelineAgent,
    ScriptwriterAgent,
    CreativeDirectorAgent,
    VisualAgent,
    NarrationAgent,
    EditSoundAgent,
    PackagingAgent,
    QCAgent,
)

# Agents that extend the original eleven (Phase 1 work and later additions).
# Kept separate so the core list stays readable and the registry can grow.
EXTRA_AGENTS: tuple = ()

AGENT_CLASSES = {cls.name: cls for cls in SPECIALIZED_AGENTS}

__all__ = ["SPECIALIZED_AGENTS", "AGENT_CLASSES", "build_agents"]


def build_agents(adapters=None) -> dict:
    """Instantiate every agent (built-in, extra, runtime-registered).

    A freshly built agent gets the shared adapter bundle exactly once, here.
    Rebuilding an existing instance would silently strip its adapters, so the
    registry supplies CLASSES and this function alone owns instance creation.
    """
    from src.orchestrator import registry
    built = {cls.name: cls(adapters=adapters) for cls in EXTRA_AGENTS}
    built.update(registry.agents(adapters=adapters))
    return built
