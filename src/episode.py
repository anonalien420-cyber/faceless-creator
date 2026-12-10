"""Approved episode packages.

Local: `python -m src.run --episode /absolute/path/to/episode_dir` renders
that directory and writes episode.json back in place.

Actions: workflow_dispatch input `episode` is a path such as
`episodes/<id>/` on the branch being dispatched. The updated episode.json
and the credits file are part of the run artifact.

Rendering is refused unless audit.research_approved and
audit.script_approved are both true, and unless every cited claim passes
the evidence gate. QA is not written here; that belongs to the Orchestrator.
Render notes go under production.
"""

import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

CLASSIFICATIONS = {"KNOWN", "DEBATED", "UNKNOWN"}
SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "schemas", "episode.schema.json")

# Wikipedia, Wikidata, YouTube, Reddit, and blogs are leads. A KNOWN claim
# needs at least one source that is not one of these.
_LEAD_URL = re.compile(
    r"wikipedia\.org|wikidata\.org|youtube\.com|youtu\.be|reddit\.com|"
    r"blogspot\.|wordpress\.com|medium\.com|\bblog\b",
    re.IGNORECASE,
)
# Statuses from which a render may start. production_failed is a retry.
RENDER_STATUSES = {"creative_ready", "production_running", "production_failed"}
_CHICAGO = ZoneInfo("America/Chicago")
_UNCERTAIN = re.compile(
    r"\b(may|might|could|possibly|perhaps|unclear|unknown|debated|disputed|"
    r"unconfirmed|contested|uncertain|alleged|speculation|speculative|"
    r"not known|no record|claims|open question|remains unclear)\b|"
    r"the record is silent|according to",
    re.IGNORECASE,
)


def schema_document(path=SCHEMA_PATH):
    """Load the JSON Schema shipped with the repo."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def episode_directory(path):
    """Directory that holds episode.json. Accepts the directory or the file.

    Passing episode.json must not be treated as a directory, or approval.json
    would be looked up at episode.json/approval.json.
    """
    if not path:
        return ""
    if os.path.isdir(path):
        return path
    if path.endswith(".json"):
        return os.path.dirname(os.path.abspath(path)) or "."
    return path


def resolve_episode_path(path):
    """Return (episode.json path, directory). Accepts a directory or a file."""
    if not path:
        raise SystemExit("Refusing to render: --episode path is empty.")
    if os.path.isdir(path):
        episode_path = os.path.join(path, "episode.json")
        directory = path
    else:
        episode_path = path
        directory = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.exists(episode_path):
        raise SystemExit(f"Refusing to render: episode file not found at {episode_path}.")
    return episode_path, directory


def schema_errors(episode, schema=None):
    """Validate against schemas/episode.schema.json. Requires jsonschema."""
    try:
        import jsonschema
    except ImportError as exc:
        return [f"jsonschema is required to validate an episode ({exc})"]
    schema = schema if schema is not None else schema_document()
    validator = jsonschema.Draft202012Validator(schema)
    return [error.message for error in validator.iter_errors(episode)]


def source_is_lead(source):
    """True for Wikipedia, Wikidata, YouTube, Reddit, blogs, or type=lead."""
    if not isinstance(source, dict):
        return True
    if str(source.get("type") or "").strip().lower() == "lead":
        return True
    blob = " ".join(str(source.get(key) or "") for key in ("url", "publisher", "title"))
    return bool(_LEAD_URL.search(blob))


def claim_has_non_lead_source(claim):
    return any(not source_is_lead(source) for source in (claim.get("sources") or []))


def _cited_blocks(episode):
    script = episode.get("script") or {}
    blocks = []
    for kind, items in (("paragraphs", script.get("paragraphs") or []),
                        ("shorts", script.get("shorts") or [])):
        for index, item in enumerate(items or [], start=1):
            if isinstance(item, dict):
                blocks.append((kind, index, item))
    return blocks


def check_citations(episode):
    """Return (errors, warnings). Errors refuse the render. Warnings are recorded."""
    errors, warnings = [], []
    claims = {
        claim.get("id"): claim
        for claim in ((episode.get("research") or {}).get("claims") or [])
        if isinstance(claim, dict) and claim.get("id")
    }
    unresolved = set()
    for flag in (episode.get("audit") or {}).get("flagged_claims") or []:
        if isinstance(flag, dict) and flag.get("claim_id") and not flag.get("resolved"):
            unresolved.add(flag["claim_id"])
    for kind, index, item in _cited_blocks(episode):
        text = str(item.get("text") or "")
        for cid in item.get("claim_ids") or []:
            where = f"script.{kind}[{index}]"
            claim = claims.get(cid)
            if claim is None:
                errors.append(f"{where} cites unknown claim {cid}")
                continue
            if cid in unresolved:
                errors.append(f"{where} cites {cid}, which has an unresolved audit flag")
            if claim.get("lead_only") is True:
                errors.append(f"{where} cites {cid}, which is lead_only")
            classification = claim.get("classification")
            if classification == "KNOWN" and not claim_has_non_lead_source(claim):
                errors.append(
                    f"{where} cites KNOWN claim {cid} with no non-lead source "
                    "(Wikipedia, Wikidata, YouTube, Reddit, and blogs are leads)")
            if classification in {"DEBATED", "UNKNOWN"} and not _UNCERTAIN.search(text):
                warnings.append(
                    f"{where} cites {classification} claim {cid} without uncertainty language"
                )
    return errors, warnings


def normalize_ws(text):
    """Collapse whitespace so paragraph joins compare stably."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def joined_paragraph_text(script):
    parts = []
    for paragraph in (script or {}).get("paragraphs") or []:
        if isinstance(paragraph, dict) and str(paragraph.get("text") or "").strip():
            parts.append(str(paragraph["text"]))
    return " ".join(parts)


def assert_render_package(episode):
    """Refuse unless the package is ready to shoot and the long text is cited.

    Status must be creative_ready, production_running, or production_failed
    (a retry). creative.title, creative.thumbnail_text, and creative.scenes
    must be non-empty. script.long_text must match the paragraph texts once
    whitespace is normalized, so narration cannot add uncited sentences.
    """
    status = episode.get("status")
    if status not in RENDER_STATUSES:
        raise SystemExit(
            "Refusing to render: status must be creative_ready, "
            f"production_running, or production_failed (got {status!r}).")
    creative = episode.get("creative") if isinstance(episode.get("creative"), dict) else {}
    missing = []
    if not str(creative.get("title") or "").strip():
        missing.append("creative.title")
    if not str(creative.get("thumbnail_text") or "").strip():
        missing.append("creative.thumbnail_text")
    scenes = creative.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        missing.append("creative.scenes")
    if missing:
        raise SystemExit("Refusing to render: empty " + ", ".join(missing) + ".")
    script = episode.get("script") or {}
    if normalize_ws(script.get("long_text")) != normalize_ws(joined_paragraph_text(script)):
        raise SystemExit(
            "Refusing to render: script.long_text does not match the joined "
            "paragraph texts.")


def evidence_gate(episode):
    """Raise SystemExit unless research, the script, and the creative package are ready."""
    audit = episode.get("audit") or {}
    if audit.get("research_approved") is not True or audit.get("script_approved") is not True:
        raise SystemExit(
            "Refusing to render: audit.research_approved and audit.script_approved "
            "must both be true (evidence gate).")
    assert_render_package(episode)
    errors, warnings = check_citations(episode)
    if errors:
        raise SystemExit("Refusing to render: evidence gate failed:\n- " + "\n- ".join(errors))
    return warnings


def chicago_now():
    """ISO 8601 timestamp in America/Chicago, including the UTC offset."""
    return datetime.now(_CHICAGO).isoformat()


def _facts_for(episode, claim_ids):
    claims = {
        claim["id"]: claim
        for claim in (episode.get("research") or {}).get("claims") or []
        if claim.get("id")
    }
    facts, sources, seen = [], [], set()
    for cid in claim_ids:
        claim = claims.get(cid)
        if not claim:
            continue
        non_lead = [source for source in (claim.get("sources") or []) if not source_is_lead(source)]
        source = (non_lead or claim.get("sources") or [{}])[0]
        facts.append({
            "text": claim.get("text", ""),
            "classification": claim.get("classification"),
            "source": {
                "title": source.get("title", ""),
                "url": source.get("url", ""),
                "publisher": source.get("publisher", ""),
                "type": source.get("type", ""),
            },
        })
        key = (source.get("title"), source.get("url"))
        if key not in seen and (source.get("title") or source.get("url")):
            seen.add(key)
            sources.append({
                "title": source.get("title", ""),
                "url": source.get("url", ""),
                "publisher": source.get("publisher", ""),
                "type": source.get("type", ""),
            })
    return facts, sources


def _script_dict(episode, text, claim_ids, fmt, rank, scenes=None):
    creative = episode.get("creative") or {}
    # Local final-render patch: a Short renders its OWN creative.shorts[i].scenes, not the long's 58+ scenes.
    scenes = scenes if scenes else (creative.get("scenes") or [])
    facts, sources = _facts_for(episode, claim_ids)
    synthetic = any(bool(scene.get("ai_generated")) for scene in scenes if isinstance(scene, dict))
    hook = ""
    for scene in scenes:
        narration = (scene.get("narration") or "").strip()
        if narration:
            hook = narration
            break
    if not hook:
        hook = text.strip().split(". ")[0][:180]
    scene_credits = []
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        if scene.get("source_url") or scene.get("license"):
            scene_credits.append({
                "title": scene.get("visual_query") or "scene",
                "source_url": scene.get("source_url") or "",
                "license": scene.get("license") or "",
                "provider": scene.get("asset_type") or "",
                "attribution": "",
                "kind": "scene",
            })
    return {
        "rank": rank,
        "topic": episode.get("topic", ""),
        "title": creative.get("title") or episode.get("topic", ""),
        "text": text.strip(),
        "hook": hook,
        "format": fmt,
        "style": "narrative",
        "sources": sources,
        "facts_used": facts,
        "needs_research": False,
        "thumbnail_text": creative.get("thumbnail_text") or "",
        "description": creative.get("description") or "",
        "ai_disclosure": creative.get("ai_disclosure") or "",
        "pronunciations": creative.get("pronunciations") or {},
        "scenes": scenes,
        "scene_credits": scene_credits,
        "contains_synthetic": synthetic,
        "claim_ids": list(claim_ids),
        "episode_id": episode.get("id", ""),
    }


def scripts_from_episode(episode):
    """Build long and short script lists the existing narrate/video stages accept.

    Paragraphs carry claim ids for the evidence gate. A long video is rendered
    only when long_text is non-empty, so a short-only package does not also
    render a long from those paragraphs.
    """
    script = episode.get("script") or {}
    creative = episode.get("creative") or {}
    long_scripts = []
    long_text = str(script.get("long_text") or "").strip()
    if long_text:
        claim_ids = []
        for paragraph in script.get("paragraphs") or []:
            for cid in paragraph.get("claim_ids") or []:
                if cid not in claim_ids:
                    claim_ids.append(cid)
        long_scripts.append(_script_dict(episode, long_text, claim_ids, "long", 1))
    short_scripts = []
    short_creative = {}
    for position, item in enumerate(creative.get("shorts") or [], start=1):
        if isinstance(item, dict):
            short_creative[int(item.get("short") or position)] = item.get("scenes") or []
    for index, short in enumerate(script.get("shorts") or [], start=1):
        short_scripts.append(_script_dict(
            episode, short.get("text", ""), short.get("claim_ids") or [], "short", index,
            scenes=short_creative.get(index)))
    short_titles = {int(item.get("short") or pos): (item.get("title") or "").strip()
                    for pos, item in enumerate(creative.get("shorts") or [], start=1) if isinstance(item, dict)}
    for item in long_scripts + short_scripts:
        if creative.get("title"):
            item["title"] = creative["title"]
    for item in short_scripts:   # LOCAL FIX: each Short's opening title panel shows the Short's OWN title (creative.shorts[].title), not the long video's title
        own = short_titles.get(int(item.get("rank") or 0))
        if own:
            item["title"] = own
        if creative.get("thumbnail_text"):
            item["thumbnail_text"] = creative["thumbnail_text"]
    return long_scripts, short_scripts


def load_episode_package(path):
    """Load, validate, and enforce the evidence gate. Return a state dict."""
    episode_path, directory = resolve_episode_path(path)
    try:
        with open(episode_path, encoding="utf-8") as fh:
            episode = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Refusing to render: could not read {episode_path}: {exc}") from exc
    errors = schema_errors(episode)
    if errors:
        raise SystemExit("Refusing to render: episode package is invalid:\n- " + "\n- ".join(errors))
    warnings = evidence_gate(episode)
    long_scripts, short_scripts = scripts_from_episode(episode)
    if not long_scripts and not short_scripts:
        raise SystemExit("Refusing to render: episode has no narration to render.")
    return {
        "episode": episode,
        "path": episode_path,
        "directory": directory,
        "long_scripts": long_scripts,
        "short_scripts": short_scripts,
        "evidence_warnings": warnings,
    }


def actions_run_url():
    """GitHub Actions run URL, or None outside Actions."""
    server = (os.environ.get("GITHUB_SERVER_URL") or "").rstrip("/")
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return None


def update_episode(state, status, production, note):
    """Write production status and append history. Never touches qa."""
    episode = state["episode"]
    episode["status"] = status
    block = dict(episode.get("production") or {})
    block.update(production)
    episode["production"] = block
    history = list(episode.get("history") or [])
    history.append({
        "stage": "production",
        "agent": "pipeline",
        "by": "pipeline",
        "status": status,
        "at": chicago_now(),
        "note": note,
    })
    episode["history"] = history
    with open(state["path"], "w", encoding="utf-8") as fh:
        json.dump(episode, fh, indent=2)
        fh.write("\n")
    return episode
