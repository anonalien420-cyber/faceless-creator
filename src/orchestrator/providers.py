"""Free, key-less research providers for the Research Agent.

The repo's `src/research.py` already covers Wikipedia REST + Wikidata (no key)
and does entity resolution for composite trend topics. This module ADDS the
institutional layer the Research Agent brief asks for — academic publications,
archives, and museums — using only free services:

| provider | what it adds | cost | key |
| --- | --- | --- | --- |
| openalex | ~250M scholarly works with DOIs | free | none |
| crossref | published-article metadata (DOI registry) | free | none |
| internet_archive | digitised books/records (primary-source leads) | free | none |
| smithsonian | Smithsonian Open Access museum records | free | **none for limited use** (an `api.data.gov` key raises limits) |
| met_museum | Met Museum collection records | free | none |
| wikipedia / wikidata | encyclopedic facts, already in the repo | free | none |

Design rules:
- One provider failing (offline, rate-limited, schema drift) NEVER fails the
  research: it is recorded in `unavailable` with the reason.
- Every item carries the exact URL it came from and a verbatim title/description.
  Nothing here paraphrases or invents; a provider's own text is quoted.
- Providers are plain functions registered in `PROVIDERS`, so a new free
  source (or a test fake) is one `@register` away.
- No paid API is called, and nothing requires an account to run the system.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

USER_AGENT = ("faceless-creator/orchestrator (research; "
              "+https://github.com/anonalien420-cyber/faceless-creator)")

PROVIDERS: dict[str, Callable[..., list[dict]]] = {}


def register(name: str):
    def wrap(fn):
        PROVIDERS[name] = fn
        return fn
    return wrap


def fetch_json(url: str, timeout: int = 20) -> Any:
    """Fetch + parse JSON. Patched in tests (never hits the network there)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                              "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _clean(text: str, limit: int = 600) -> str:
    text = re.sub(r"<[^>]+>", "", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _record(*, provider: str, record_type: str, title: str, url: str,
            description: str = "", date: str = "", authors: list | None = None,
            identifier: str = "", collection: str = "") -> dict:
    return {"provider": provider, "record_type": record_type,
            "title": _clean(title, 300), "url": url,
            "description": _clean(description), "date": str(date or ""),
            "authors": list(authors or []), "identifier": str(identifier or ""),
            "collection": collection, "no_public_url": not bool(url)}


@register("openalex")
def openalex(topic: str, limit: int = 8) -> list[dict]:
    """Free scholarly works (no key). Returns titles, DOI links, years."""
    url = (f"https://api.openalex.org/works?search={urllib.parse.quote(topic)}"
           f"&per_page={int(limit)}&sort=relevance_score:desc")
    data = fetch_json(url)
    out = []
    for work in (data.get("results") or []):
        title = work.get("display_name") or work.get("title") or ""
        doi = work.get("doi") or ""
        link = doi if str(doi).startswith("http") else (
            f"https://doi.org/{doi}" if doi else (work.get("id") or ""))
        authors = [a.get("author", {}).get("display_name", "")
                   for a in (work.get("authorships") or [])][:6]
        abstract = ""
        inverted = work.get("abstract_inverted_index") or {}
        if inverted:
            positions = []
            for word, spots in inverted.items():
                positions.extend((spot, word) for spot in spots)
            abstract = " ".join(word for _spot, word in sorted(positions))
        out.append(_record(
            provider="openalex", record_type="scholarly_work", title=title,
            url=link, description=abstract or title,
            date=str(work.get("publication_year") or ""),
            authors=[a for a in authors if a], identifier=str(work.get("id") or ""),
            collection="OpenAlex (scholarly literature)"))
    return out


@register("crossref")
def crossref(topic: str, limit: int = 6) -> list[dict]:
    """Crossref DOI registry metadata (free, no key)."""
    url = (f"https://api.crossref.org/works?query={urllib.parse.quote(topic)}"
           f"&rows={int(limit)}&select=DOI,title,author,issued,container-title,abstract")
    data = fetch_json(url)
    out = []
    for item in ((data.get("message") or {}).get("items") or []):
        doi = item.get("DOI") or ""
        title = " ".join(item.get("title") or [])
        container = " ".join(item.get("container-title") or [])
        authors = [f"{a.get('given', '')} {a.get('family', '')}".strip()
                   for a in (item.get("author") or [])][:6]
        issued = ((item.get("issued") or {}).get("date-parts") or [[None]])[0][0]
        out.append(_record(
            provider="crossref", record_type="published_article", title=title,
            url=f"https://doi.org/{doi}" if doi else "",
            description=item.get("abstract") or title,
            date=str(issued or ""), authors=[a for a in authors if a],
            identifier=doi, collection=container or "Crossref"))
    return out


@register("internet_archive")
def internet_archive(topic: str, limit: int = 6) -> list[dict]:
    """Internet Archive metadata search (free) — digitised primary sources."""
    query = urllib.parse.quote(f"({topic}) AND mediatype:(texts OR image)")
    url = ("https://archive.org/advancedsearch.php?"
           f"q={query}&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=year"
           f"&fl%5B%5D=creator&fl%5B%5D=description&rows={int(limit)}&page=1"
           "&output=json")
    data = fetch_json(url)
    docs = ((data.get("response") or {}).get("docs") or [])
    out = []
    for doc in docs:
        identifier = doc.get("identifier", "")
        creator = doc.get("creator")
        creators = creator if isinstance(creator, list) else ([creator] if creator else [])
        out.append(_record(
            provider="internet_archive", record_type="digitised_record",
            title=doc.get("title") or identifier,
            url=f"https://archive.org/details/{identifier}" if identifier else "",
            description=doc.get("description") if isinstance(doc.get("description"), str)
            else " ".join(doc.get("description") or []) if isinstance(
                doc.get("description"), list) else "",
            date=doc.get("year", ""), authors=[str(c) for c in creators if c],
            identifier=identifier, collection="Internet Archive"))
    return out


@register("smithsonian")
def smithsonian(topic: str, limit: int = 6) -> list[dict]:
    """Smithsonian Open Access (free; an api.data.gov key only raises limits)."""
    url = ("https://api.si.edu/openaccess/api/v1.0/search?q="
           f"{urllib.parse.quote(topic)}&rows={int(limit)}&api_key=")
    data = fetch_json(url)
    rows = ((data.get("response") or {}).get("rows") or [])
    out = []
    for row in rows:
        content = (row.get("content") or {}).get("descriptiveNonRepeating", {})
        title = ((content.get("title") or {}).get("content")) or row.get("title") or ""
        record_id = content.get("record_ID", "")
        link = (content.get("record_link") or
                (f"https://collections.si.edu/search/detail/edanmdm:{record_id}"
                 if record_id else ""))
        freetext = (row.get("content") or {}).get("freetext", {})
        notes = freetext.get("notes") or []
        description = " ".join(n.get("content", "") for n in notes
                               if isinstance(n, dict))
        out.append(_record(
            provider="smithsonian", record_type="museum_record", title=title,
            url=link, description=description, identifier=record_id,
            collection="Smithsonian Open Access"))
    return out


@register("met_museum")
def met_museum(topic: str, limit: int = 4) -> list[dict]:
    """Met Museum collection search (free, no key) — object records."""
    search = fetch_json("https://collectionapi.metmuseum.org/public/collection/v1/"
                        f"search?q={urllib.parse.quote(topic)}&hasImages=true")
    ids = (search.get("objectIDs") or [])[:int(limit)]
    out = []
    for object_id in ids:
        try:
            obj = fetch_json("https://collectionapi.metmuseum.org/public/collection/v1/"
                             f"objects/{object_id}")
        except Exception:  # noqa: BLE001 - one bad object must not fail the rest
            continue
        out.append(_record(
            provider="met_museum", record_type="museum_object",
            title=obj.get("title", ""), url=obj.get("objectURL", ""),
            description="; ".join(filter(None, [obj.get("objectDate", ""),
                                               obj.get("medium", ""),
                                               obj.get("culture", "")])),
            date=obj.get("objectDate", ""),
            identifier=str(object_id), collection=obj.get("department", "The Met")))
    return out


@register("europeana")
def europeana(topic: str, limit: int = 6) -> list[dict]:
    """Europeana cultural-heritage records (free; key raises limits).

    Without `EUROPEANA_API_KEY` the public `search.json` endpoint still answers
    for limited use, so this works at $0. Records are LEADS: Europeana
    metadata is contributed by institutions and may itself be incomplete or
    wrong, so it can point at a primary source but cannot alone establish a
    KNOWN fact.
    """
    key = os.environ.get("EUROPEANA_API_KEY", "")
    query = urllib.parse.urlencode({
        "wskey": key, "query": topic, "rows": int(limit), "profile": "standard",
    } if key else {"query": topic, "rows": int(limit), "profile": "standard"})
    data = fetch_json(f"https://api.europeana.eu/record/v2/search.json?{query}")
    out = []
    for item in (data.get("items") or [])[:int(limit)]:
        title = (item.get("title") or [""])
        title = title[0] if isinstance(title, list) and title else str(title or "")
        out.append(_record(
            provider="europeana", record_type="cultural_heritage_lead",
            title=title,
            url=item.get("guid") or (item.get("edmIsShownAt") or [""])[0]
            if isinstance(item.get("edmIsShownAt"), list) else item.get("guid", ""),
            description=(item.get("dcDescription") or [""])[0]
            if isinstance(item.get("dcDescription"), list)
            else str(item.get("dcDescription") or ""),
            date=(item.get("year") or [""])[0] if isinstance(
                item.get("year"), list) else str(item.get("year") or ""),
            identifier=str(item.get("id", "")),
            collection=str((item.get("dataProvider") or [""])[0]
                           if isinstance(item.get("dataProvider"), list)
                           else item.get("dataProvider") or "")))
        out[-1]["lead_only"] = True
        out[-1]["lead_reason"] = ("institutional metadata: a lead, not "
                                  "independent verification")
    return out


@register("wikimedia_commons")
def wikimedia_commons(topic: str, limit: int = 6) -> list[dict]:
    """Wikimedia Commons file records (free, no key).

    **Leads only.** Commons descriptions are community-written and are
    explicitly NOT usable as sole evidence for a KNOWN claim (P5 rule); the
    record is marked `lead_only=True` so the Evidence Auditor can enforce
    that downstream. The file page URL is the citation target.
    """
    query = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"filetype:bitmap {topic}", "gsrlimit": int(limit),
        "gsrnamespace": 6, "prop": "imageinfo",
        "iiprop": "url|extmetadata", "iiurlwidth": 640,
    })
    data = fetch_json(f"https://commons.wikimedia.org/w/api.php?{query}")
    pages = ((data.get("query") or {}).get("pages") or {})
    out = []
    for page in list(pages.values())[:int(limit)]:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        out.append(_record(
            provider="wikimedia_commons", record_type="commons_file_lead",
            title=meta.get("ObjectName", {}).get("value")
            or page.get("title", ""),
            url=info.get("descriptionurl", ""),
            description=meta.get("ImageDescription", {}).get("value", ""),
            date=meta.get("DateTimeOriginal", {}).get("value", ""),
            identifier=str(page.get("pageid", "")),
            collection="Wikimedia Commons"))
        out[-1]["lead_only"] = True
        out[-1]["lead_reason"] = ("community-written Commons description: a "
                                  "research lead, never sole KNOWN evidence")
    return out


# Providers this module can query, in the order the Research Agent tries them.
# Wikipedia/Wikidata live in src/research.py and are also leads-only.
DEFAULT_PROVIDERS: tuple[str, ...] = ("openalex", "crossref", "internet_archive",
                                     "met_museum", "smithsonian", "europeana",
                                     "wikimedia_commons")


def collect(topic: str, providers: list[str] | tuple[str, ...] | None = None,
            *, limit: int = 6, fetcher=None) -> dict:
    """Query every provider; never raise. Returns records + availability.

    `providers=None` means "all defaults"; an explicit EMPTY list means "do not
    call any provider" (offline runs, tests). That distinction matters: before
    it, `[]` silently meant `all`, so an offline run still opened sockets.

    `fetcher` overrides the network call (tests / offline demos).
    """
    global fetch_json
    names = list(DEFAULT_PROVIDERS if providers is None else providers)
    original = fetch_json
    if fetcher is not None:
        fetch_json = fetcher
    records: list[dict] = []
    counts: dict[str, int] = {}
    unavailable: dict[str, str] = {}
    try:
        for name in names:
            provider = PROVIDERS.get(name)
            if provider is None:
                unavailable[name] = "unknown provider"
                continue
            try:
                found = provider(topic, limit=limit) or []
            except Exception as exc:  # noqa: BLE001 - degrade, record, continue
                unavailable[name] = f"{type(exc).__name__}: {exc}"
                continue
            counts[name] = len(found)
            records.extend(found)
    finally:
        fetch_json = original
    return {"records": records, "counts": counts, "unavailable": unavailable,
            "providers": names}
