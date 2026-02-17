"""Search layer — SearXNG HTTP API client.

Queries a self-hosted SearXNG instance and returns a clean list of results.
Falls back gracefully when SearXNG is unreachable.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.search")


def searxng_search(
    query: str,
    num_results: int = cfg.SEARXNG_DEFAULT_RESULTS,
    engines: str = cfg.SEARXNG_DEFAULT_ENGINES,
    categories: str = "general",
    language: str = "auto",
) -> list[dict[str, Any]]:
    """Query SearXNG and return ranked results.

    Returns:
        List of dicts with keys: rank, url, title, snippet, engine.
    """
    params: dict[str, Any] = {
        "q": query,
        "format": "json",
        "engines": engines,
        "categories": categories,
        "language": language,
        "pageno": 1,
    }
    try:
        with httpx.Client(timeout=cfg.SEARXNG_TIMEOUT) as client:
            resp = client.get(f"{cfg.SEARXNG_URL}/search", params=params)
            resp.raise_for_status()
            data = resp.json()
    except httpx.ConnectError:
        logger.error("SearXNG unreachable at %s", cfg.SEARXNG_URL)
        return []
    except Exception as exc:
        logger.error("SearXNG search failed: %s", exc)
        return []

    raw_results = data.get("results", [])
    seen_urls: set[str] = set()
    clean: list[dict[str, Any]] = []
    for idx, r in enumerate(raw_results):
        url = r.get("url", "")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        clean.append({
            "rank": idx + 1,
            "url": url,
            "title": r.get("title", ""),
            "snippet": r.get("content", ""),
            "engine": r.get("engine", ""),
        })
        if len(clean) >= num_results:
            break

    logger.info("SearXNG returned %d results for: %s", len(clean), query[:60])
    return clean
