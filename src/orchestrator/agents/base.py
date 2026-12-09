"""Base class shared by every specialized agent.

An agent is deliberately small: it receives ONE structured task plus the
shared project context, does its piece by calling existing pipeline code
(or pure logic), and returns a structured result — or raises a
`CapabilityMissing` / reports a recoverable error.

Contract enforcement lives here so no agent can drift:
- the result is validated against `contracts.validate_result`;
- a success result must list at least one artefact when the stage spec
  requires artefacts, and every artefact path must exist on disk
  ("never fabricate completed work");
- an exception becomes a structured error result, never a silent success;
- an agent cannot mark a deterministic failure recoverable.
"""

from __future__ import annotations

import os
import traceback

from src.orchestrator.contracts import (
    ContractError,
    make_error,
    make_result,
    utc_now,
    validate_result,
    validate_task,
)
from src.orchestrator.stages import STAGE_SPECS


class CapabilityMissing(RuntimeError):
    """A required, real capability is unavailable in this environment.

    Raised with an actionable hint (install X / set Y). The orchestrator
    turns it into a `needs_human` stage with a blocker — it never fakes the
    work, and it never marks the project complete.
    """

    def __init__(self, capability: str, hint: str):
        super().__init__(f"missing capability: {capability} ({hint})")
        self.capability = capability
        self.hint = hint


class Agent:
    """Base class. Subclasses implement `run_<stage>` methods."""

    name = "agent"
    role = "specialized agent"
    # Stages this agent is allowed to accept. Enforced by the orchestrator.
    stages: tuple[str, ...] = ()

    def __init__(self, adapters=None):
        self.adapters = adapters

    # ------------------------------------------------------- orchestration
    def handle(self, task: dict, context: dict) -> dict:
        """Validate the task, dispatch to the stage method, validate result."""
        validate_task(task)
        if task["stage"] not in self.stages:
            raise ContractError(
                f"{self.name} cannot handle stage {task['stage']!r} "
                f"(handles {self.stages})")
        handler = getattr(self, f"run_{task['stage']}", None)
        if handler is None:  # pragma: no cover - programming error
            raise ContractError(f"{self.name} declares stage {task['stage']!r} "
                                "but has no run_<stage> method")
        try:
            result = handler(task, context)
        except CapabilityMissing as exc:
            result = make_result(
                task, "needs_human",
                summary=f"{self.role}: {exc.capability} is unavailable",
                errors=[make_error("capability_missing", str(exc),
                                   recoverable=False, stage=task["stage"],
                                   hint=exc.hint)])
        except Exception as exc:  # noqa: BLE001 - agents must never crash the run
            result = make_result(
                task, "failed",
                summary=f"{self.role} failed: {exc}",
                errors=[make_error("agent_exception", f"{type(exc).__name__}: {exc}",
                                   recoverable=False, stage=task["stage"],
                                   detail=traceback.format_exc()[-1500:])])
        validate_result(result)
        self._verify_artifacts(task["stage"], result)
        return result

    def _verify_artifacts(self, stage: str, result: dict) -> None:
        """No fabricated work: a "done" stage with missing files is a failure."""
        if result["status"] != "success":
            return
        spec = STAGE_SPECS[stage]
        if not spec.artifact_keys:
            return
        artifacts = result.get("artifacts") or []
        if not artifacts:
            raise ContractError(
                f"{self.name} reported success for {stage} but produced no "
                f"artefact (expected one of {spec.artifact_keys})")
        missing = [path for path in artifacts if not os.path.exists(path)]
        if missing:
            raise ContractError(
                f"{self.name} reported success for {stage} but artefact(s) do "
                f"not exist: {missing}")

    # ------------------------------------------------------------ helpers
    def result(self, task, status="success", *, summary="", outputs=None,
               errors=None, warnings=None, artifacts=None,
               next_stage=None) -> dict:
        return make_result(task, status, summary=summary, outputs=outputs,
                           errors=errors, warnings=warnings,
                           artifacts=artifacts, next_stage=next_stage)

    def failure(self, task, code, message, *, recoverable=False, detail="",
                hint="") -> dict:
        return make_result(
            task, "failed", summary=message,
            errors=[make_error(code, message, recoverable=recoverable,
                               stage=task["stage"], detail=detail, hint=hint)])

    def needs_human(self, task, code, message, *, hint="", warnings=None,
                    outputs=None) -> dict:
        return make_result(
            task, "needs_human", summary=message, warnings=warnings or [],
            outputs=outputs,
            errors=[make_error(code, message, recoverable=False,
                               stage=task["stage"], hint=hint)])

    def adapter(self, name):
        """Return a bound adapter or raise CapabilityMissing with its hint."""
        bound = getattr(self.adapters, name, None) if self.adapters is not None else None
        if bound is None:
            raise CapabilityMissing(
                name, getattr(self.adapters, "hints", {}).get(name, "")
                or "run `faceless deepscan doctor` for the readiness report")
        return bound

    def capabilities(self) -> dict:
        names = ("research", "narration", "music", "render", "thumbnail",
                 "seo", "qa", "stock", "pronunciation")
        return {name: getattr(self.adapters, name, None) is not None
                for name in names}

    def describe(self) -> dict:
        return {"name": self.name, "role": self.role,
                "stages": list(self.stages),
                "status": "idle", "capabilities": self.capabilities()}


def agent_label(name: str) -> str:
    return {
        "master_orchestrator": "Executive Orchestrator",
        "trend_scout_agent": "Topic Hunter",
        "topic_hunter_agent": "Topic Hunter",
        "research_agent": "Research Agent",
        "archive_agent": "Archive & Source Agent",
        "evidence_agent": "Evidence & Fact-Checking Agent",
        "timeline_agent": "Timeline Agent",
        "scriptwriter_agent": "Documentary Scriptwriter",
        "creative_director_agent": "Creative Director",
        "visual_agent": "Visual & Animation Agent",
        "narration_agent": "Narration Agent",
        "edit_sound_agent": "Video Editing & Sound Agent",
        "packaging_agent": "Thumbnail & SEO Agent",
        "qc_agent": "Quality Control Agent",
    }.get(name, name.replace("_", " ").title())


def now() -> str:
    return utc_now()
