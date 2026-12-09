"""Keyless archival stills: Wikimedia Commons, Internet Archive, Library of Congress.

Public-domain and Creative Commons licenses are kept. Non-commercial and
all-rights-reserved files are dropped. Pexels is not called here — video.py
uses it only when PEXELS_API_KEY is set. Network errors return no assets
so the render can fall back to a gradient instead of failing the run.
"""

import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request

USER_AGENT = "TheDeepScan/1.0 (history documentary pipeline; educational; keyless archival)"

_NC = re.compile(r"non-?commercial|\bnc\b", re.IGNORECASE)
_ND = re.compile(r"no-?deriv|non-?deriv|\bnd\b|by-nd", re.IGNORECASE)
_RESERVED = re.compile(r"all rights reserved", re.IGNORECASE)
_ALLOWED = re.compile(
    r"public\s*domain|publicdomain|cc0|cc-zero|zero/1\.0|"
    r"creativecommons\.org/licenses/by|"
    r"creativecommons\.org/publicdomain|"
    r"cc by-sa|cc-by-sa|cc by\b|cc-by\b|"
    r"creative commons|"
    r"no known copyright restrictions|no known restrictions|\bpd\b",
    re.IGNORECASE,
)


def strip_html(value):
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def license_allowed(name, url=""):
    """True for PD / CC0 / CC BY / CC BY-SA. False for NC, ND, ARR, or unknown."""
    blob = strip_html(f"{name or ''} {url or ''}")
    if not blob:
        return False
    if _NC.search(blob) or _ND.search(blob) or _RESERVED.search(blob):
        return False
    return bool(_ALLOWED.search(blob))


def _get_json(url, timeout=25):
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _download(url, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    import hashlib
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("/")[-1].split("?")[0]) or "asset"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    if not re.search(r"\.(jpe?g|png|webp|gif|tif)$", base, re.IGNORECASE):
        base += ".jpg"
    dest = os.path.join(dest_dir, f"{digest}-{base}")
    if not os.path.exists(dest) or os.path.getsize(dest) == 0:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
    return dest


def _meta_value(meta, key):
    raw = (meta or {}).get(key) or {}
    if isinstance(raw, dict):
        return strip_html(raw.get("value", ""))
    return strip_html(raw)


def search_wikimedia(query, limit=6):
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": "6",
        "gsrlimit": str(max(1, limit)),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1920",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    data = _get_json(url)
    pages = (data.get("query") or {}).get("pages") or {}
    if isinstance(pages, list):
        page_list = pages
    else:
        page_list = list(pages.values())
    assets = []
    for page in page_list:
        info = (page.get("imageinfo") or [None])[0] or {}
        meta = info.get("extmetadata") or {}
        license_name = _meta_value(meta, "LicenseShortName") or _meta_value(meta, "License")
        license_url = _meta_value(meta, "LicenseUrl")
        if not license_allowed(license_name, license_url):
            continue
        mime = info.get("mime") or ""
        if mime and not mime.startswith("image/"):
            continue
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        thumb_w = int(info.get("thumbwidth") or 0)
        file_url = info.get("url") or info.get("thumburl") or ""
        if thumb_w and width and thumb_w < width and thumb_w >= 1080:
            file_url = info.get("thumburl") or file_url
        if not file_url:
            continue
        artist = _meta_value(meta, "Artist")
        credit = _meta_value(meta, "Credit")
        title = strip_html(page.get("title") or query).replace("File:", "").strip()
        assets.append({
            "url": file_url,
            "source_url": info.get("descriptionurl") or file_url,
            "license": license_name,
            "license_url": license_url,
            "attribution": artist or credit or "Wikimedia Commons contributor",
            "title": title,
            "width": width or thumb_w,
            "height": height or int(info.get("thumbheight") or 0),
            "provider": "Wikimedia Commons",
            "type": "image",
        })
    return assets


def search_internet_archive(query, limit=4):
    """Public-domain / CC stills. License is checked again on each hit."""
    q = (
        f"mediatype:image AND ({query}) AND "
        "(licenseurl:*publicdomain* OR licenseurl:*creativecommons.org/publicdomain* "
        "OR licenseurl:*creativecommons.org/licenses/by*)"
    )
    params = [("q", q), ("rows", str(max(1, limit))), ("page", "1"),
              ("output", "json"), ("fl[]", "identifier"), ("fl[]", "title"),
              ("fl[]", "licenseurl")]
    url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params)
    data = _get_json(url, timeout=25)
    docs = ((data.get("response") or {}).get("docs") or [])[:limit]
    assets = []
    for doc in docs:
        identifier = doc.get("identifier") or ""
        license_url = doc.get("licenseurl") or ""
        if isinstance(license_url, list):
            license_url = license_url[0] if license_url else ""
        if not identifier:
            continue
        if license_url and not license_allowed(license_url, license_url):
            continue
        try:
            meta = _get_json(f"https://archive.org/metadata/{urllib.parse.quote(identifier)}", timeout=25)
        except Exception:
            continue
        license_url = license_url or (meta.get("metadata") or {}).get("licenseurl") or ""
        if isinstance(license_url, list):
            license_url = license_url[0] if license_url else ""
        if not license_allowed(license_url, license_url):
            continue
        chosen = None
        for entry in meta.get("files") or []:
            name = entry.get("name") or ""
            if not re.search(r"\.(jpe?g|png)$", name, re.IGNORECASE):
                continue
            if name.endswith("_thumb.jpg") or "thumb" in name.lower():
                continue
            size = int(entry.get("size") or 0)
            if size and size < 80_000:
                continue
            chosen = entry
            break
        if not chosen:
            continue
        name = chosen["name"]
        file_url = f"https://archive.org/download/{identifier}/{urllib.parse.quote(name)}"
        assets.append({
            "url": file_url,
            "source_url": f"https://archive.org/details/{identifier}",
            "license": license_url,
            "license_url": license_url,
            "attribution": (meta.get("metadata") or {}).get("creator") or "Internet Archive",
            "title": doc.get("title") or identifier,
            "width": int(chosen.get("width") or 0),
            "height": int(chosen.get("height") or 0),
            "provider": "Internet Archive",
            "type": "image",
        })
    return assets


def search_library_of_congress(query, limit=5):
    params = {"q": query, "fo": "json", "c": str(max(1, limit))}
    url = "https://www.loc.gov/photos/?" + urllib.parse.urlencode(params)
    data = _get_json(url, timeout=25)
    assets = []
    for item in (data.get("results") or [])[:limit]:
        rights = " ".join(
            str(item.get(key) or "") for key in ("rights_advisory", "rights", "restriction"))
        if not license_allowed(rights, ""):
            continue
        image = ""
        image_urls = item.get("image_url") or []
        if isinstance(image_urls, list) and image_urls:
            image = image_urls[-1]
        elif isinstance(image_urls, str):
            image = image_urls
        if not image:
            for resource in item.get("resources") or []:
                if isinstance(resource, dict) and resource.get("image"):
                    image = resource["image"]
                    break
        if not image:
            continue
        title = item.get("title") or query
        if isinstance(title, dict):
            title = title.get("title") or query
        assets.append({
            "url": image,
            "source_url": item.get("url") or item.get("id") or image,
            "license": strip_html(rights) or "no known restrictions",
            "license_url": "",
            "attribution": "Library of Congress",
            "title": strip_html(title) if not isinstance(title, str) else title,
            "width": 0,
            "height": 0,
            "provider": "Library of Congress",
            "type": "image",
        })
    return assets


def fetch_archival_stills(queries, dest_dir="data/stock", limit=4, min_resolution=1080):
    """Download up to `limit` allowed stills for the queries, in provider order.

    Wikimedia is tried first, then Internet Archive, then the Library of
    Congress. Assets whose reported longest side is below min_resolution
    are skipped. Unknown dimensions are downloaded and left for the
    renderer's probe to accept or reject.
    """
    found = []
    seen = set()
    queries = [q.strip() for q in (queries or []) if q and str(q).strip()][:4]
    for query in queries:
        candidates = []
        for search in (search_wikimedia, search_internet_archive, search_library_of_congress):
            try:
                candidates.extend(search(query, limit=4))
            except Exception as exc:
                print(f"WARNING: {search.__name__} failed for {query!r}: {exc}", file=sys.stderr)
        for asset in candidates:
            if len(found) >= limit:
                break
            url = asset.get("url") or ""
            if not url or url in seen:
                continue
            longest = max(int(asset.get("width") or 0), int(asset.get("height") or 0))
            if longest and longest < int(min_resolution):
                print(f"REJECTED archival (below {min_resolution}px): {asset.get('title')} "
                      f"{asset.get('width')}x{asset.get('height')}")
                continue
            seen.add(url)
            try:
                local = _download(url, dest_dir)
            except Exception as exc:
                print(f"WARNING: archival download failed ({url}): {exc}", file=sys.stderr)
                continue
            item = dict(asset)
            item["file"] = local
            item["path"] = local
            item["type"] = "image"
            found.append(item)
            print(f"Archival still: {item.get('title')} [{item.get('provider')}] "
                  f"{item.get('license')} -> {local}")
        if len(found) >= limit:
            break
    return found
