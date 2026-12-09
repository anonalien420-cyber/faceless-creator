"""Modular agent + stage registry: the Executive Orchestrator's extension point.

The orchestrator never hard-codes a list of agents. Stages declare which
agent owns them; agents declare which stages they can handle; workflows are
named, ordered lists of stages. Adding an agent later is two calls:

    register_stage(StageSpec("fact_check", "Secondary fact-check", "fact_agent", "..."))
    register_agent(FactAgent())
    register_workflow("fact_check_run", ("intake", "research", "fact_check"), "...")

`build_agents()` then includes the new agent, the CLI/dashboard list it, and
`MasterOrchestrator` can run a workflow that contains its stage — no edits to
the orchestrator itself.

Built-in registrations happen at import time from `stages.STAGE_SPECS` and
`agents.SPECIALIZED_AGENTS`, so this module is the single source of truth for
"what can this system do right now".
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from src.orchestrator.agents.base import Agent
from src.orchestrator.stages import STAGE_SPECS, StageSpec, build_builtin_agents


class RegistryError(ValueError):
    """An invalid registration (duplicate id, unknown stage, ...)."""


@dataclass(frozen=True)
class Workflow:
    name: str
    stages: tuple[str, ...]
    description: str = ""

    def __post_init__(self) -> None:
        if not self.stages:
            raise RegistryError(f"workflow {self.name!r} has no stages")


_LOCK = threading.RLock()
_STAGES: dict[str, StageSpec] = dict(STAGE_SPECS)
# Classes only: the registry never owns an instance (adapters are per-run).
_AGENTS: dict[str, type] = {cls.name: cls for cls in build_builtin_agents()}
_WORKFLOWS: dict[str, Workflow] = {}


def register_stage(spec: StageSpec) -> StageSpec:
    """Add or replace one stage specification."""
    with _LOCK:
        existing = _STAGES.get(spec.id)
        if existing is not None and existing != spec:
            raise RegistryError(
                f"stage {spec.id!r} is already registered with a different spec; "
                "choose another id or re-register intentionally")
        _STAGES[spec.id] = spec
    return spec


def register_agent(agent: Agent | type, *, replace: bool = False):
    """Register an agent (class or instance). Duplicate names are refused.

    Prefer passing the CLASS: the registry stores classes and `build_agents()`
    instantiates them with the per-run adapter bundle.
    """
    cls = agent if isinstance(agent, type) else type(agent)
    if not isinstance(agent, Agent) and not issubclass(cls, Agent):
        raise RegistryError(f"{agent!r} is not an Agent or Agent subclass")
    probe = cls()
    if not probe.stages:
        raise RegistryError(f"agent {probe.name!r} declares no stages")
    with _LOCK:
        if probe.name in _AGENTS and not replace:
            raise RegistryError(f"agent {probe.name!r} is already registered")
        for stage in probe.stages:
            if stage not in _STAGES:
                raise RegistryError(
                    f"agent {probe.name!r} claims unknown stage {stage!r}; "
                    "register the stage spec first")
        _AGENTS[probe.name] = cls
    return cls if agent is cls else probe


def register_workflow(name: str, stages: tuple[str, ...] | list[str],
                      description: str = "") -> Workflow:
    """Register a named, ordered workflow of already-registered stages."""
    unknown = [stage for stage in stages if stage not in _STAGES]
    if unknown:
        raise RegistryError(f"workflow {name!r} names unknown stage(s): {unknown}")
    workflow = Workflow(name=name, stages=tuple(stages), description=description)
    with _LOCK:
        _WORKFLOWS[name] = workflow
    return workflow


def agent_classes() -> dict[str, type]:
    with _LOCK:
        return dict(_AGENTS)


def agents(adapters=None) -> dict[str, Agent]:
    """Fresh agent instances bound to `adapters` (per run, never shared)."""
    with _LOCK:
        classes = dict(_AGENTS)
    return {name: cls(adapters=adapters) for name, cls in classes.items()}


def agent_for(stage: str) -> type | None:
    """The agent class that owns `stage` (registry wins over static specs)."""
    with _LOCK:
        for cls in _AGENTS.values():
            if stage in cls.stages:
                return cls
    return None


def stages() -> dict[str, StageSpec]:
    with _LOCK:
        return dict(_STAGES)


def workflows() -> dict[str, Workflow]:
    with _LOCK:
        return dict(_WORKFLOWS)


def workflow(name: str = "") -> Workflow:
    """Return a workflow by name, or the default documentary workflow."""
    with _LOCK:
        if not name:
            name = "documentary"
        if name not in _WORKFLOWS:
            raise RegistryError(
                f"unknown workflow {name!r}; registered: {sorted(_WORKFLOWS)}")
        return _WORKFLOWS[name]


def reset_for_tests() -> None:
    """Restore the built-in registry (used by tests that register extras)."""
    with _LOCK:
        _STAGES.clear()
        _STAGES.update(STAGE_SPECS)
        _AGENTS.clear()
        _AGENTS.update({cls.name: cls for cls in build_builtin_agents()})
        _WORKFLOWS.clear()
        _register_builtin_workflows()


def _register_builtin_workflows() -> None:
    register_workflow(
        "documentary", ("intake", "research", "archive", "evidence", "timeline",
                        "script", "script_review", "creative", "visuals",
                        "narration", "edit_sound", "packaging", "qc",
                        "publish_prep"),
        "Full documentary production: research through human approval.")
    register_workflow(
        "discovery", ("intake", "trend_scout", "research", "archive", "evidence",
                      "research_report"),
        "Phase 1: find and rank topics, then produce a sourced research report. "
        "Gated claims are reported, not blocked — nothing here is publishable.")
    register_workflow(
        "topic_only", ("intake", "trend_scout"),
        "Fast topic discovery: ranked shortlist only (no research report).")


_register_builtin_workflows()

__all__ = [
    "Workflow", "RegistryError", "register_stage", "register_agent",
    "register_workflow", "agents", "agent_classes", "agent_for", "stages",
    "workflows", "workflow", "reset_for_tests",
]
