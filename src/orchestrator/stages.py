"""The production stage graph and its per-stage contracts.

One source of truth for: which agent owns a stage, what a stage consumes,
what a stage must produce, and which artefact must exist before the next
stage may begin. The orchestrator, the dashboard and the tests all read
this module, so a stage cannot be "done" in one place and pending in
another.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.orchestrator.contracts import STAGES


@dataclass(frozen=True)
class StageSpec:
    id: str
    label: str
    agent: str
    description: str
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    # Artifacts (paths) this stage must produce and which must exist on
    # disk when it reports success. Empty means the stage produces data,
    # not files.
    artifact_keys: tuple[str, ...] = ()
    # True when a human must be able to intervene at this stage.
    human_checkpoint: bool = False
    # The stage that receives this stage's output. Declared explicitly so the
    # communication graph is acyclic and every agent has a named recipient
    # (a stage with `hand_to=""` is the last one in its workflow).
    hand_to: str = ""
    # Agent that feeds this stage (informational; mirrors the previous stage).
    fed_by: str = ""
    # Handler method on the owning agent. Empty means `run_<stage>`.
    handler: str = ""
    fields: tuple[str, ...] = field(default_factory=tuple)


STAGE_SPECS: dict[str, StageSpec] = {
    "intake": StageSpec(
        "intake", "Topic intake", "master_orchestrator",
        "Accept a documentary topic (or a discovery request), create the "
        "project, record the human's constraints, and assign the first task.",
        consumes=(), produces=("context",),
        human_checkpoint=True, hand_to="trend_scout"),
    "trend_scout": StageSpec(
        "trend_scout", "Topic discovery", "topic_hunter_agent",
        "Topic Hunter cycle: collect up to 50 candidates from free sources, "
        "evaluate each on the 100-point weighted system, return the top 10 as "
        "evidence-limited topic cards, and never approve one for production.",
        consumes=("context",), produces=("shortlist", "selection"),
        hand_to="research"),
    "research": StageSpec(
        "research", "Research", "research_agent",
        "Gather free, sourced facts (Wikipedia/Wikidata through the existing "
        "research module). Every fact carries its source or is not used.",
        consumes=("context",), produces=("facts", "sources"),
        hand_to="archive"),
    "research_report": StageSpec(
        "research_report", "Research report", "research_agent",
        "Write the structured research report for a selected topic from the "
        "sourced evidence: citations, open questions and conflicting accounts. "
        "Rejected claims are reported to the human — not silently dropped.",
        consumes=("evidence", "archive"), produces=("research_report",),
        human_checkpoint=True, hand_to=""),
    "archive": StageSpec(
        "archive", "Archive & sources", "archive_agent",
        "Register every source with provenance, access time and what it "
        "supports; never invent a URL.",
        consumes=("facts", "sources"), produces=("archive",),
        hand_to="evidence"),
    "evidence": StageSpec(
        "evidence", "Evidence ledger", "evidence_agent",
        "Turn sourced facts into claim-level ledger entries with a "
        "KNOWN/DEBATED/UNKNOWN tier; gate disputed and uncertain claims on a "
        "human decision.",
        consumes=("facts", "archive"), produces=("claims",),
        human_checkpoint=True, hand_to="timeline"),
    "timeline": StageSpec(
        "timeline", "Timeline", "timeline_agent",
        "Order dated claims chronologically and flag timeline conflicts for "
        "human review.",
        consumes=("claims",), produces=("timeline",),
        human_checkpoint=True, hand_to="script"),
    "script": StageSpec(
        "script", "Script", "scriptwriter_agent",
        "Write the documentary script from verified evidence using the "
        "existing script builders, then submit any new claim for evidence "
        "review.",
        consumes=("claims", "timeline"), produces=("script", "scenes"),
        hand_to="script_review"),
    "script_review": StageSpec(
        "script_review", "Script evidence review", "evidence_agent",
        "Second Evidence Auditor pass: check every factual sentence in the "
        "script against the ledger, verify quotations verbatim, and gate any "
        "unsupported or disputed script claim on a human decision.",
        consumes=("script", "claims"), produces=("script_review",),
        human_checkpoint=True, hand_to="creative"),
    "creative": StageSpec(
        "creative", "Creative direction", "creative_director_agent",
        "Set the narrative arc, per-scene direction, pacing and the "
        "imagery-disclosure plan.",
        consumes=("script", "scenes"), produces=("creative",),
        hand_to="visuals"),
    "visuals": StageSpec(
        "visuals", "Visuals & animation", "visual_agent",
        "Turn each scene into a visual prompt and an asset (imported clip, "
        "stock footage, or a disclosed AI/generated background).",
        consumes=("scenes", "creative"), produces=("visuals",),
        hand_to="narration"),
    "narration": StageSpec(
        "narration", "Narration", "narration_agent",
        "Synthesize narration with the locked Kokoro bm_george voice, record "
        "the transcript, and run the pronunciation check.",
        consumes=("script",), produces=("narration",), artifact_keys=("narration",),
        hand_to="edit_sound"),
    "edit_sound": StageSpec(
        "edit_sound", "Edit, sound & subtitles", "edit_sound_agent",
        "Mix the music bed under the narration, stitch the clips into the "
        "complete video, and burn in the synchronized subtitles.",
        consumes=("narration", "visuals"), produces=("videos",),
        artifact_keys=("videos",), hand_to="packaging"),
    "packaging": StageSpec(
        "packaging", "Thumbnail & SEO", "packaging_agent",
        "Generate truth-checked thumbnails and metadata (title, description, "
        "tags, pinned comment) with the ledger's sources.",
        # Thumbnails are optional (Pillow may be absent): the agent warns
        # honestly instead of failing the production, so no artefact is
        # mandatory here. The video artefact is mandatory upstream.
        consumes=("videos", "claims"), produces=("packaging",),
        hand_to="qc"),
    "qc": StageSpec(
        "qc", "Quality control", "qc_agent",
        "Run the existing technical + accuracy QA gate plus orchestrator "
        "gates: claim traceability, disclosure, caption sync.",
        consumes=("videos", "claims"), produces=("qc",),
        human_checkpoint=True, hand_to="publish_prep"),
    "publish_prep": StageSpec(
        "publish_prep", "Approval & publish prep", "master_orchestrator",
        "Assemble the human approval package and a DRY-RUN upload plan. "
        "Public publishing stays impossible until a human says so.",
        consumes=("qc", "packaging"), produces=("publish",),
        human_checkpoint=True, hand_to=""),
}

assert set(STAGE_SPECS) == set(STAGES), "stage specs must cover every stage in order"


def agent_for(stage: str) -> str:
    return STAGE_SPECS[stage].agent


def ordered_stages() -> list[str]:
    return list(STAGES)


def stage_index(stage: str) -> int:
    return STAGES.index(stage)


def build_builtin_agents() -> tuple:
    """Agent classes that ship with the orchestrator (registry import point)."""
    from src.orchestrator.agents import SPECIALIZED_AGENTS
    return SPECIALIZED_AGENTS


def stages_for(workflow: str | tuple[str, ...]) -> list[str]:
    """Resolve a workflow name (via the registry) or an explicit stage tuple."""
    if isinstance(workflow, str):
        from src.orchestrator import registry
        return list(registry.workflow(workflow).stages)
    return list(workflow)
