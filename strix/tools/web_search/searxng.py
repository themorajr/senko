"""Senko: free web search through a private SearXNG instance (no API key).

docker-compose runs SearXNG as the ``searxng`` service on the network the run
workers join; ``SENKO_SEARXNG_URL`` (e.g. ``http://searxng:8080``) points the
engine at it. SearXNG asks several public search engines (DuckDuckGo, Startpage,
Brave, Bing, Mojeek, Wikipedia, GitHub, Stack Overflow ...) and returns their
results as JSON; the agent gets a ranked list of titles, URLs and snippets.
"""

from __future__ import annotations

from typing import Any

import requests

from strix.config import load_settings


_TIMEOUT = 30
_SNIPPET_CHARS = 600
_CATEGORIES = "general,it"


def searxng_url() -> str:
    return (load_settings().integrations.searxng_url or "").strip().rstrip("/")


def searxng_content(base: str, query: str, max_results: int) -> str:
    """Ranked results (title, URL, snippet) from SearXNG's JSON API."""
    with requests.get(
        f"{base}/search",
        params={"q": query, "format": "json", "categories": _CATEGORIES, "safesearch": "0"},
        headers={"Accept": "application/json", "User-Agent": "Senko"},
        timeout=_TIMEOUT,
    ) as response:
        response.raise_for_status()
        body: dict[str, Any] = response.json()
    blocks: list[str] = []
    seen: set[str] = set()
    for item in body.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or url).strip()
        snippet = " ".join(str(item.get("content") or "").split())[:_SNIPPET_CHARS]
        blocks.append(f"### {title}\n{url}" + (f"\n{snippet}" if snippet else ""))
        if len(blocks) >= max_results:
            break
    if not blocks:
        down = [str(e[0]) for e in body.get("unresponsive_engines") or [] if e]
        detail = f" (engines not answering: {', '.join(down[:6])})" if down else ""
        return (
            f"No results for this query{detail}. Rephrase it (shorter: product, version, "
            "error text) or try again in a minute."
        )
    answers = [
        str(a.get("answer") if isinstance(a, dict) else a) for a in body.get("answers") or []
    ]
    head = ("Answer: " + answers[0] + "\n\n") if answers and answers[0] else ""
    return head + "\n\n".join(blocks)
