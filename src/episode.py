"""Approved episode packages.

`python -m src.run --episode <dir>` renders from a shared episode directory
instead of auto-trends. The directory holds episode.json. Rendering is
refused unless audit.research_approved and audit.script_approved are both
true. Production paths and status are written back into that file.

The JSON Schema is schemas/episode.schema.json. Validation here is
enforced in code so a missing jsonschema install cannot skip the gate.
"""

import json
import os

CLASSIFICATIONS = {"KNOWN", "DEBATED", "UNKNOWN"}
SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "schemas", "episode.schema.json")


def schema_document(path=SCHEMA_PATH):
    """Load the JSON Schema shipped with the repo."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def resolve_episode_path(path):
    """Return (episode.json path, directory). Accepts a directory or a file."""
    if not path:
        raise SystemExit("Refusing to render: --episode path is empty.")
    if os.path.isdir(path):
        episode_path = os.path.join(path, "episode.json")
        directory = path
    else:
        episode_path = path
        directory = os.path.dirname(path) or "."
    if not os.path.exists(episode_path):
        raise SystemExit(f"Refusing to render: episode file not found at {episode_path}.")
    return episode_path, directory


def validate_episode(episode):
    """Return a list of schema errors. Empty means the package is well formed.

    This does not apply the evidence gate. load_episode_package does.
    """
    errors = []
    if not isinstance(episode, dict):
        return ["episode.json must be a JSON object"]
    for key in ("id", "topic", "status", "research", "audit", "script",
                "creative", "production", "qa"):
        if key not in episode:
            errors.append(f"missing {key}")
    if not str(episode.get("id") or "").strip():
        errors.append("id is empty")
    if not str(episode.get("topic") or "").strip():
        errors.append("topic is empty")
    research = episode.get("research") if isinstance(episode.get("research"), dict) else {}
    claims = research.get("claims") if isinstance(research, dict) else None
    claim_ids = set()
    if not isinstance(claims, list) or not claims:
        errors.append("research.claims must be a non-empty list")
        claims = []
    for index, claim in enumerate(claims, start=1):
        if not isinstance(claim, dict):
            errors.append(f"research.claims[{index}] must be an object")
            continue
        cid = str(claim.get("id") or "").strip()
        if not cid:
            errors.append(f"research.claims[{index}] missing id")
        elif cid in claim_ids:
            errors.append(f"duplicate claim id {cid}")
        else:
            claim_ids.add(cid)
        if not str(claim.get("text") or "").strip():
            errors.append(f"claim {cid or index} missing text")
        classification = claim.get("classification")
        if classification not in CLASSIFICATIONS:
            errors.append(
                f"claim {cid or index} classification must be KNOWN, DEBATED, or UNKNOWN")
        sources = claim.get("sources")
        if not isinstance(sources, list) or not sources:
            errors.append(f"claim {cid or index} needs at least one source")
            continue
        for source in sources:
            if not isinstance(source, dict):
                errors.append(f"claim {cid or index} source must be an object")
                continue
            if not str(source.get("title") or "").strip():
                errors.append(f"claim {cid or index} source missing title")
            url = str(source.get("url") or "").strip()
            if classification == "KNOWN" and not (url.startswith("http") and "." in url):
                errors.append(f"KNOWN claim {cid or index} needs an http(s) source url")
    audit = episode.get("audit") if isinstance(episode.get("audit"), dict) else None
    if not isinstance(audit, dict):
        errors.append("audit must be an object")
    else:
        for flag in ("research_approved", "script_approved"):
            if not isinstance(audit.get(flag), bool):
                errors.append(f"audit.{flag} must be a boolean")
    script = episode.get("script") if isinstance(episode.get("script"), dict) else None
    if not isinstance(script, dict):
        errors.append("script must be an object")
    else:
        if "long_text" not in script or not isinstance(script.get("long_text"), str):
            errors.append("script.long_text must be a string")
        shorts = script.get("shorts")
        paragraphs = script.get("paragraphs") or []
        if not isinstance(shorts, list):
            errors.append("script.shorts must be a list")
            shorts = []
        if paragraphs and not isinstance(paragraphs, list):
            errors.append("script.paragraphs must be a list")
            paragraphs = []
        if not shorts and not paragraphs and not str(script.get("long_text") or "").strip():
            errors.append("script needs shorts or paragraphs to render")
        for label, items in (("shorts", shorts), ("paragraphs", paragraphs)):
            for index, item in enumerate(items, start=1):
                if not isinstance(item, dict):
                    errors.append(f"script.{label}[{index}] must be an object with text and claim_ids")
                    continue
                if not str(item.get("text") or "").strip():
                    errors.append(f"script.{label}[{index}] missing text")
                ids = item.get("claim_ids")
                if not isinstance(ids, list) or not ids:
                    errors.append(f"script.{label}[{index}] needs claim_ids")
                    continue
                for cid in ids:
                    if cid not in claim_ids:
                        errors.append(f"script.{label}[{index}] references unknown claim {cid}")
        if str(script.get("long_text") or "").strip() and not paragraphs:
            errors.append("script.long_text is set but script.paragraphs with claim_ids is missing")
    creative = episode.get("creative") if isinstance(episode.get("creative"), dict) else None
    if not isinstance(creative, dict):
        errors.append("creative must be an object")
    else:
        if not isinstance(creative.get("title", ""), str):
            errors.append("creative.title must be a string")
        if not isinstance(creative.get("thumbnail_text", ""), str):
            errors.append("creative.thumbnail_text must be a string")
        scenes = creative.get("scenes")
        if not isinstance(scenes, list):
            errors.append("creative.scenes must be a list")
        else:
            for index, scene in enumerate(scenes, start=1):
                if not isinstance(scene, dict):
                    errors.append(f"creative.scenes[{index}] must be an object")
                    continue
                for field in ("narration", "visual_query", "asset_type"):
                    if field not in scene:
                        errors.append(f"creative.scenes[{index}] missing {field}")
                if "ai_generated" in scene and not isinstance(scene.get("ai_generated"), bool):
                    errors.append(f"creative.scenes[{index}].ai_generated must be a boolean")
    if episode.get("production") is not None and not isinstance(episode.get("production"), dict):
        errors.append("production must be an object")
    if episode.get("qa") is not None and not isinstance(episode.get("qa"), dict):
        errors.append("qa must be an object")
    return errors


def evidence_gate(episode):
    """Raise SystemExit unless a human approved research and the script."""
    audit = episode.get("audit") or {}
    if audit.get("research_approved") is not True or audit.get("script_approved") is not True:
        raise SystemExit(
            "Refusing to render: audit.research_approved and audit.script_approved "
            "must both be true (evidence gate).")


def _claims_by_id(episode):
    return {claim["id"]: claim for claim in episode["research"]["claims"] if claim.get("id")}


def _facts_for(episode, claim_ids):
    claims = _claims_by_id(episode)
    facts = []
    sources = []
    seen = set()
    for cid in claim_ids:
        claim = claims.get(cid)
        if not claim:
            continue
        source = (claim.get("sources") or [{}])[0]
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


def _script_dict(episode, text, claim_ids, fmt, rank):
    creative = episode.get("creative") or {}
    scenes = creative.get("scenes") or []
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
        "scenes": scenes,
        "contains_synthetic": synthetic,
        "claim_ids": list(claim_ids),
        "episode_id": episode.get("id", ""),
    }


def scripts_from_episode(episode):
    """Build long and short script lists the existing narrate/video stages accept."""
    script = episode.get("script") or {}
    creative = episode.get("creative") or {}
    paragraphs = script.get("paragraphs") or []
    long_scripts = []
    if paragraphs:
        text = "\n\n".join(p.get("text", "").strip() for p in paragraphs if p.get("text"))
        claim_ids = []
        for paragraph in paragraphs:
            for cid in paragraph.get("claim_ids") or []:
                if cid not in claim_ids:
                    claim_ids.append(cid)
        if text:
            long_scripts.append(_script_dict(episode, text, claim_ids, "long", 1))
    elif str(script.get("long_text") or "").strip():
        long_scripts.append(_script_dict(
            episode, script["long_text"], [], "long", 1))
    short_scripts = []
    for index, short in enumerate(script.get("shorts") or [], start=1):
        short_scripts.append(_script_dict(
            episode, short.get("text", ""), short.get("claim_ids") or [], "short", index))
    # Title/thumbnail from creative win even if a scene narration was used as the hook.
    for item in long_scripts + short_scripts:
        if creative.get("title"):
            item["title"] = creative["title"]
    return long_scripts, short_scripts


def load_episode_package(path):
    """Load, validate, and enforce the evidence gate. Return a state dict."""
    episode_path, directory = resolve_episode_path(path)
    try:
        with open(episode_path, encoding="utf-8") as fh:
            episode = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Refusing to render: could not read {episode_path}: {exc}") from exc
    errors = validate_episode(episode)
    if errors:
        raise SystemExit("Refusing to render: episode package is invalid:\n- " + "\n- ".join(errors))
    evidence_gate(episode)
    long_scripts, short_scripts = scripts_from_episode(episode)
    if not long_scripts and not short_scripts:
        raise SystemExit("Refusing to render: episode has no narration to render.")
    return {
        "episode": episode,
        "path": episode_path,
        "directory": directory,
        "long_scripts": long_scripts,
        "short_scripts": short_scripts,
    }


def update_episode(state, status=None, production=None, qa=None):
    """Write status, production, and qa back into episode.json. Other fields stay."""
    episode = state["episode"]
    if status:
        episode["status"] = status
    if production:
        block = dict(episode.get("production") or {})
        block.update(production)
        episode["production"] = block
    if qa is not None:
        episode["qa"] = qa
    path = state["path"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(episode, fh, indent=2)
        fh.write("\n")
    return episode
