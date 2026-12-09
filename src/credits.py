"""Credits for visuals and music.

Every third-party asset used in a render is appended to data/credits.json
and data/credits.md with its source URL and license. The upload step
copies that block into the YouTube description.
"""

import json
import os

CREDITS_JSON = "data/credits.json"
CREDITS_MD = "data/credits.md"

SYNTHETIC_DISCLOSURE = (
    "Disclosure: this video includes AI-generated or reconstructed visuals. "
    "Those images are not archival footage of the events described."
)


def _empty():
    return {"assets": [], "synthetic_videos": []}


def reset_credits(path=CREDITS_JSON):
    """Start a run with an empty credits file so earlier runs do not leak in."""
    _write(_empty(), path)
    return _empty()


def load_credits(path=CREDITS_JSON):
    if not os.path.exists(path):
        return _empty()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("assets", [])
    data.setdefault("synthetic_videos", [])
    return data


def _asset_key(asset):
    return asset.get("source_url") or asset.get("file") or asset.get("title") or ""


def add_assets(assets, path=CREDITS_JSON):
    """Merge assets into the run credits file. Returns the updated dict."""
    data = load_credits(path)
    seen = {_asset_key(item) for item in data["assets"]}
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        key = _asset_key(asset)
        if key and key in seen:
            continue
        data["assets"].append(asset)
        if key:
            seen.add(key)
    _write(data, path)
    return data


def mark_synthetic(video_path, path=CREDITS_JSON):
    data = load_credits(path)
    videos = data.setdefault("synthetic_videos", [])
    if video_path and video_path not in videos:
        videos.append(video_path)
    _write(data, path)
    return data


def video_is_synthetic(video_path, path=CREDITS_JSON):
    return video_path in (load_credits(path).get("synthetic_videos") or [])


def _write(data, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    md_path = CREDITS_MD if path == CREDITS_JSON else os.path.splitext(path)[0] + ".md"
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(description_credits(data))
        fh.write("\n")


def description_credits(data=None, path=CREDITS_JSON):
    """Plain-text credits block for a description. Empty if nothing was recorded."""
    data = data if data is not None else load_credits(path)
    assets = data.get("assets") or []
    if not assets:
        return ""
    lines = ["Credits (source and license):"]
    for asset in assets:
        bits = [asset.get("title") or asset.get("file") or "asset"]
        if asset.get("provider"):
            bits.append(asset["provider"])
        if asset.get("license"):
            bits.append(asset["license"])
        source = asset.get("source_url") or ""
        if source:
            bits.append(source)
        if asset.get("attribution"):
            bits.append("credit: " + asset["attribution"])
        lines.append("- " + " — ".join(str(bit) for bit in bits if bit))
    return "\n".join(lines)
