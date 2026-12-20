"""Web search for the /search command, through Firecrawl (https://www.firecrawl.dev).

ONE call does both jobs: Firecrawl searches the web AND returns the main text of each result
page as markdown (scrapeOptions.formats = markdown). We then keep only a short piece of each
page so everything fits in the local model's context window.

API used: POST {FIRECRAWL_API_URL}/v2/search   header  Authorization: Bearer <FIRECRAWL_API_KEY>
Standard library only (urllib): nothing new to install.

Web pages are UNTRUSTED data: the agent wraps them with sanitizer.untrusted() before the model
sees them, and the /search path never runs any command, so a page cannot make the agent act.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from config import (FIRECRAWL_API_KEY, FIRECRAWL_API_URL, SEARCH_CHARS_PER_PAGE,
                    SEARCH_MAX_RESULTS, SEARCH_TIMEOUT)


class SearchError(Exception):
    pass


@dataclass
class WebResult:
    n: int              # [1], [2]... used for citations
    title: str
    url: str
    description: str
    content: str        # main text of the page (shortened), "" if it could not be read


def _clean(markdown: str, limit: int) -> str:
    """Drop images/link clutter and blank lines, then cut to `limit` characters."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", markdown or "")          # images
    text = re.sub(r"\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)", r"\1", text)  # [text](url) -> text
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text[:limit] + (" ..." if len(text) > limit else "")


def search(query: str, limit: int = SEARCH_MAX_RESULTS, api_key: str = FIRECRAWL_API_KEY,
           opener=urllib.request.urlopen) -> list[WebResult]:
    if not api_key:
        raise SearchError("FIRECRAWL_API_KEY is missing in .env. Create a free key at "
                          "https://www.firecrawl.dev and add:  FIRECRAWL_API_KEY=fc-...")
    query = query.strip()[:500]                     # Firecrawl's maximum query length
    body = {
        "query": query,
        "limit": max(1, min(limit, 10)),
        "sources": [{"type": "web"}],
        "timeout": SEARCH_TIMEOUT * 1000,
        "scrapeOptions": {"formats": [{"type": "markdown"}], "onlyMainContent": True},
    }
    req = urllib.request.Request(
        f"{FIRECRAWL_API_URL}/v2/search", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
    try:
        with opener(req, timeout=SEARCH_TIMEOUT + 15) as r:
            payload = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error", "")
        except Exception:
            detail = ""
        hints = {401: "the API key is wrong", 402: "no Firecrawl credits left",
                 429: "too many requests, wait a little"}
        raise SearchError(f"Firecrawl HTTP {e.code}: {hints.get(e.code, detail or 'request failed')}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SearchError(f"cannot reach Firecrawl: {e}") from None
    if not payload.get("success", False):
        raise SearchError(f"Firecrawl error: {payload.get('error', 'unknown error')}")

    data = payload.get("data") or {}
    items = data.get("web", []) if isinstance(data, dict) else data      # v2 (dict) or v1 (list)
    results = []
    for item in items[:limit]:
        meta = item.get("metadata") or {}
        url = item.get("url") or meta.get("sourceURL") or meta.get("url") or ""
        if not url:
            continue
        results.append(WebResult(
            n=len(results) + 1,
            title=(item.get("title") or meta.get("title") or url).strip(),
            url=url,
            description=(item.get("description") or meta.get("description") or "").strip(),
            content=_clean(item.get("markdown") or "", SEARCH_CHARS_PER_PAGE)))
    return results
