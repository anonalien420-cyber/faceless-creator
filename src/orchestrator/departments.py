"""Departments, reporting lines and agent availability.

Part of the centralized collaboration layer. The Executive Orchestrator is the
single coordinator; the five departments group the specialized agents that
already exist in `registry` — no new agents are invented here, and an agent
that is not registered is never listed as staffed.

    Intelligence & Topic Discovery  -> Topic Hunter
    Research & Investigation        -> Research, Archive, Evidence Auditor (2 passes)
    Storytelling & Creative         -> Scriptwriter, Timeline, Creative Director
    Video Production                -> Visual, Narration, Edit/Sound
    Publishing & Growth             -> Packaging/SEO, QC, (Analytics feedback)

Reporting is two-level by design: every agent reports to the Executive
Orchestrator (which routes and gates), and department leads are the first
contact for a revision/return request inside their own department. That keeps
the graph acyclic and every message addressable to one agent.
"""

from __future__ import annotations

from src.orchestrator.registry import agent_classes

ORCHESTRATOR = "master_orchestrator"

DEPARTMENTS: dict[str, dict] = {
    "intelligence": {
        "label": "Intelligence & Topic Discovery",
        "purpose": "Find and rank documentary topics; never approve one.",
        "members": ("topic_hunter_agent",),
        "lead": "topic_hunter_agent",
    },
    "research": {
        "label": "Research & Investigation",
        "purpose": "Sourced facts, provenance, and the two Evidence Auditor passes.",
        "members": ("research_agent", "archive_agent", "evidence_agent"),
        "lead": "evidence_agent",
    },
    "storytelling": {
        "label": "Storytelling & Creative",
        "purpose": "Turn approved evidence into a script and a creative plan.",
        "members": ("scriptwriter_agent", "timeline_agent",
                    "creative_director_agent"),
        "lead": "creative_director_agent",
    },
    "production": {
        "label": "Video Production",
        "purpose": "Visuals, narration, editing and sound for the finished film.",
        "members": ("visual_agent", "narration_agent", "edit_sound_agent"),
        "lead": "edit_sound_agent",
    },
    "publishing": {
        "label": "Publishing & Growth",
        "purpose": "Metadata, QC, the human approval gate, and performance "
                   "feedback back to the Topic Hunter.",
        "members": ("packaging_agent", "qc_agent"),
        "lead": "qc_agent",
    },
}

# Non-agent contributors that still send/receive structured messages.
ADVISORY = {
    "analytics": {
        "label": "Analytics & Growth",
        "department": "publishing",
        "purpose": "Performance feedback for the Topic Hunter (bus `feedback`).",
    },
}

# The documented production workflow, in order. `trend_scout` is the stage the
# Topic Hunter owns (it replaced the older Trend Scout agent); both names are
# kept here so a reader can map the brief onto the code.
WORKFLOW = (
    ("topic_hunter_agent", "trend_scout", "Topic Hunter"),
    ("research_agent", "research", "Research Agent"),
    ("archive_agent", "archive", "Archive & Source Agent"),
    ("evidence_agent", "evidence", "Evidence Auditor (research package)"),
    ("scriptwriter_agent", "script", "Scriptwriter"),
    ("evidence_agent", "script_review", "Evidence Auditor (script claims)"),
    ("creative_director_agent", "creative", "Creative Director"),
    ("visual_agent", "visuals", "Visual Generator"),
    ("narration_agent", "narration", "Narration Agent"),
    ("edit_sound_agent", "edit_sound", "Video Editor"),
    ("packaging_agent", "packaging", "Publishing Team (SEO/metadata)"),
    ("qc_agent", "qc", "Quality Control"),
)


def department_of(agent_name: str) -> str:
    for key, dept in DEPARTMENTS.items():
        if agent_name in dept["members"]:
            return key
    if agent_name in ADVISORY:
        return ADVISORY[agent_name]["department"]
    return ""


def reporting_line(agent_name: str) -> dict:
    """Who an agent reports to, and who it may address directly."""
    dept = department_of(agent_name)
    lead = DEPARTMENTS.get(dept, {}).get("lead", "")
    return {
        "reports_to": ORCHESTRATOR,
        "department": dept,
        "department_lead": lead,
        # Direct peers: the lead of its own department (for revision requests)
        # and the orchestrator. Nothing else may be addressed implicitly.
        "may_address": sorted({ORCHESTRATOR, lead} - {agent_name, ""}),
    }


def roster(adapters=None) -> list[dict]:
    """Every REGISTERED agent with its department and reporting line.

    Agents are read from the live registry, so a department can never claim
    an agent that the system does not actually have.
    """
    registered = agent_classes()
    rows = []
    for key, dept in DEPARTMENTS.items():
        for name in dept["members"]:
            cls = registered.get(name)
            line = reporting_line(name)
            rows.append({
                "name": name,
                "label": getattr(cls, "role", name) if cls else name,
                "department": key,
                "department_label": dept["label"],
                "registered": cls is not None,
                "lead": dept["lead"] == name,
                **line,
            })
    for name, info in ADVISORY.items():
        rows.append({"name": name, "label": info["label"],
                     "department": info["department"],
                     "department_label": DEPARTMENTS[info["department"]]["label"],
                     "registered": False, "lead": False,
                     "reports_to": ORCHESTRATOR,
                     "department_lead": DEPARTMENTS[info["department"]]["lead"],
                     "may_address": [ORCHESTRATOR, "topic_hunter_agent"]})
    return rows


def unassigned_agents() -> list[str]:
    """Registered agents with no department — surfaced, never silently hidden."""
    known = {name for dept in DEPARTMENTS.values() for name in dept["members"]}
    return sorted(set(agent_classes()) - known - {ORCHESTRATOR})
