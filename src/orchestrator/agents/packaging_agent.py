"""Thumbnail & SEO Agent.

Role: thumbnails (two truth-checked A/B variants via the existing
`src/thumbnail.py`) and metadata (via `src/seo.py::build_entry`).

Two additions the orchestrator owns:
- the description always carries the disclosure line when the visuals plan
  requires one (AI reconstructions must never be presented as archive
  footage);
- the description's "Sources you can check" block is built from the ledger,
  so every cited source is one the evidence trail actually used
  (no invented URLs, no orphan citations).
"""

from __future__ import annotations

from src.orchestrator.agents.base import Agent


def sources_block(sources: list[dict]) -> str:
    if not sources:
        return ""
    lines = ["Sources you can check:"]
    for source in sources:
        title = source.get("title") or source.get("url") or "?"
        if source.get("url"):
            lines.append(f"- {title}: {source['url']}")
        else:
            lines.append(f"- {title} (no public URL — available on request)")
    return "\n".join(lines)


class PackagingAgent(Agent):
    name = "packaging_agent"
    role = "Thumbnail & SEO Agent"
    stages = ("packaging",)

    def run_packaging(self, task, context):
        script = task["payload"].get("script") or {}
        ledger = self.adapter("ledger")(context)
        fmt = script.get("format", "long")
        seo = self.adapter("seo")(script, fmt, context) or {}
        title = seo.get("recommended_title") or script.get("topic", "")
        description = seo.get("description") or ""
        sources = ledger.description_sources()
        block = sources_block(sources)
        if block and "Sources you can check" not in description:
            description = f"{description}\n\n{block}".strip()
        disclosure = task["payload"].get("disclosure_text") or ""
        disclosure_required = bool(task["payload"].get("disclosure_required"))
        if disclosure_required and disclosure and "AI-generated" not in description:
            description = f"{description}\n\n{disclosure}".strip()
        warnings = []
        thumbnails = []
        thumb = getattr(self.adapters, "thumbnail", None)
        if thumb is None:
            warnings.append("thumbnail generator unavailable (Pillow missing) — "
                            "flagged in the review queue; video unaffected")
        else:
            thumbs = thumb(script, fmt, context) or []
            thumbnails = [t for t in thumbs if t]
            if thumbnails and not all(t.get("qa_ok") for t in thumbnails):
                warnings.append("a thumbnail variant failed its own QA — "
                                "flagged for the human reviewer")
        outputs = {"packaging": {
            "title": title,
            "description": description,
            "tags": seo.get("tags") or [],
            "pinned_comment": seo.get("pinned_comment", ""),
            "thumbnails": thumbnails,
            "titles": seo.get("titles") or [title],
            "sources": sources,
            "disclosure_in_description": bool(disclosure_required and disclosure
                                              and disclosure in description),
        }}
        summary = (f"title {title!r}; {len(thumbnails)} thumbnail variant(s); "
                   f"{len(sources)} source(s) cited"
                   + ("; AI disclosure included" if disclosure_required else ""))
        return self.result(task, summary=summary, outputs=outputs,
                           warnings=warnings, next_stage="qc")
