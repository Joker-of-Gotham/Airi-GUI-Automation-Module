"""High-level orchestrated web tools — the functions registered in the tool registry.

Each function follows the clean output protocol: return a dict with
only the fields the LLM needs, no raw HTML, no DOM noise, no logs.

CRITICAL DESIGN RULE — every return dict MUST include a ``"result"`` key
containing a plain-text string suitable for:
  * ``{{prev}}`` / ``{{output:N.M.K}}`` template resolution
  * Direct embedding in downstream ``fs.write_file(content=…)``
  * Human-readable logging

The executor's ``_extract_output`` picks up ``"result"`` automatically.

Pipeline strategy (per the "golden stack"):
  1. Static HTTP fetch (httpx)
  2. Content extraction (trafilatura)
  3. If extraction empty → fallback to Playwright dynamic render + re-extract
  4. **LLM refinement** — if ``_query_context`` is injected by the executor,
     the extracted text is further filtered/focused by the planner LLM
     (Ollama, same model, think=false, streaming via ``_on_refine_chunk``).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from . import config as cfg
from .search import searxng_search
from .fetcher import fetch_url, fetch_binary
from .extractor import extract_content, extract_text_around_keyword
from .downloader import download_file, download_image

logger = logging.getLogger("localvision.tools.web.pipeline")


# ── LLM refiner bridge ──────────────────────────────────────────────

def _maybe_refine(
    raw_text: str,
    kw: dict[str, Any],
    *,
    url: str = "",
) -> str:
    """Conditionally refine text through the LLM if query context is available.

    Extra kwargs injected by the executor (via ``**kw``):
      * ``_query_context``: str — the user's task goal (triggers refinement)
      * ``_on_refine_chunk``: Callable[[str], None] — streaming callback
      * ``_refine``: bool — explicit enable/disable (default True when context exists)

    Returns refined text, or raw_text unchanged if refinement is skipped/fails.
    """
    query_ctx = kw.get("_query_context", "")
    if not query_ctx:
        return raw_text

    # Allow explicit disable
    if kw.get("_refine") is False:
        return raw_text

    on_chunk = kw.get("_on_refine_chunk")

    # Emit start marker so the UI knows refinement is starting
    if on_chunk:
        on_chunk("\n[LLM refine] filtering for: " + query_ctx[:40] + " ...\n")

    try:
        from .refiner import refine_content
        refined = refine_content(
            raw_text,
            query_context=query_ctx,
            on_chunk=on_chunk,
        )

        # Emit end marker
        if on_chunk:
            on_chunk("\n[LLM refine done]\n")

        return refined
    except Exception as exc:
        logger.warning("Refiner error: %s — using raw text", exc)
        if on_chunk:
            on_chunk("\n[refine failed: " + str(exc) + ", using raw text]\n")
        return raw_text


# ── Tool: web_search ─────────────────────────────────────────────────

def web_search(
    query: str,
    num_results: int = cfg.SEARXNG_DEFAULT_RESULTS,
    engines: str = cfg.SEARXNG_DEFAULT_ENGINES,
    categories: str = "general",
    **_: Any,
) -> dict[str, Any]:
    """Search the web via SearXNG and return clean result list.

    ``result`` field = first result URL (for easy ``{{prev}}`` chaining
    into ``web.fetch_content(url="{{prev}}")``).
    """
    results = searxng_search(
        query,
        num_results=num_results,
        engines=engines,
        categories=categories,
    )
    if not results:
        return {"ok": False, "error": f"No results for: {query}"}

    first_url = results[0]["url"]
    return {"ok": True, "query": query, "results": results, "result": first_url}


# ── Tool: web_fetch_content ──────────────────────────────────────────

def web_fetch_content(
    url: str,
    dynamic: bool = False,
    extract: bool = True,
    **kw: Any,
) -> dict[str, Any]:
    """Fetch a URL and extract clean text content.

    If ``_query_context`` is provided (injected by executor), the extracted
    text is further refined by the planner LLM to focus on relevant content.

    ``result`` field = refined/extracted text (``content_md``).
    """
    t0 = time.time()
    method = "static"

    # Phase 1: static fetch
    result = fetch_url(url)
    if not result.get("ok"):
        if not dynamic:
            return result
        method = "playwright"
        result = _render_fallback(url)
        if not result.get("ok"):
            return result

    html = result.get("html", "")
    final_url = result.get("url", url)

    # Phase 2: extract
    if extract:
        extracted = extract_content(html, final_url)
        content = extracted.get("content", "")

        # Phase 3: dynamic fallback if extraction yielded nothing meaningful
        if (not content or len(content.strip()) < 100) and not dynamic:
            logger.info("Static extraction too short (%d chars), trying Playwright",
                        len(content or ""))
            dyn_result = _render_fallback(url)
            if dyn_result.get("ok"):
                html = dyn_result.get("html", "")
                final_url = dyn_result.get("url", url)
                extracted = extract_content(html, final_url)
                method = "static+playwright"

        content_md = extracted.get("content", "")

        # Phase 4: LLM refinement — filter noise, focus on task goal
        refined_md = _maybe_refine(content_md, kw, url=final_url)

        elapsed = round(time.time() - t0, 2)
        return {
            "ok": True,
            "url": final_url,
            "title": extracted.get("title", ""),
            "content_md": refined_md,
            "metadata": extracted.get("metadata", {}),
            "images": extracted.get("images", [])[:20],
            "fetch_trace": {
                "method": method,
                "elapsed": elapsed,
                "refined": refined_md != content_md,
            },
            "result": refined_md,
        }

    elapsed = round(time.time() - t0, 2)
    return {
        "ok": True,
        "url": final_url,
        "html_length": len(html),
        "fetch_trace": {"method": method, "elapsed": elapsed},
        "result": final_url,
    }


def _render_fallback(url: str) -> dict[str, Any]:
    """Try Playwright rendering as fallback."""
    try:
        from .renderer import render_page
        return render_page(url)
    except ImportError:
        return {"ok": False, "error": "Playwright not installed"}
    except Exception as exc:
        return {"ok": False, "error": f"Playwright render failed: {exc}"}


# ── Tool: web_download_file ──────────────────────────────────────────

def web_download_file(
    url: str,
    save_path: str,
    expected_type: str = "",
    **_: Any,
) -> dict[str, Any]:
    """Download a file from URL to local path.

    ``result`` field = saved absolute path.
    """
    r = download_file(url, save_path, expected_type=expected_type)
    if r.get("ok") and "result" not in r:
        r["result"] = r.get("path", save_path)
    return r


# ── Tool: web_download_image ─────────────────────────────────────────

def web_download_image(
    url: str,
    save_path: str,
    **_: Any,
) -> dict[str, Any]:
    """Download an image and validate it.

    ``result`` field = saved absolute path.
    """
    r = download_image(url, save_path)
    if r.get("ok") and "result" not in r:
        r["result"] = r.get("path", save_path)
    return r


# ── Tool: web_screenshot ─────────────────────────────────────────────

def web_screenshot(
    url: str,
    save_path: str,
    full_page: bool = True,
    **_: Any,
) -> dict[str, Any]:
    """Screenshot a web page and save to disk.

    ``result`` field = saved absolute path.
    """
    try:
        from .renderer import screenshot_url
        r = screenshot_url(url, save_path, full_page=full_page)
        if r.get("ok") and "result" not in r:
            r["result"] = r.get("path", save_path)
        return r
    except ImportError:
        return {"ok": False, "error": "Playwright not installed — run: playwright install chromium"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ── Tool: web_find_in_page ───────────────────────────────────────────

def web_find_in_page(
    url: str,
    keyword: str,
    context_chars: int = 300,
    **kw: Any,
) -> dict[str, Any]:
    """Fetch a page and find text around a keyword.

    ``result`` field = concatenated match contexts (optionally LLM-refined).
    """
    result = fetch_url(url)
    if not result.get("ok"):
        return result

    matches = extract_text_around_keyword(
        result["html"], keyword, context_chars=context_chars, url=url,
    )
    if not matches:
        dyn = _render_fallback(url)
        if dyn.get("ok"):
            matches = extract_text_around_keyword(
                dyn["html"], keyword, context_chars=context_chars, url=url,
            )

    if matches:
        match_text = "\n\n".join(m["context"] for m in matches)
        refined = _maybe_refine(match_text, kw, url=url)
        return {
            "ok": True,
            "url": result.get("url", url),
            "keyword": keyword,
            "matches": matches,
            "result": refined,
        }

    return {
        "ok": False,
        "error": f"Keyword '{keyword}' not found on page",
        "url": result.get("url", url),
        "keyword": keyword,
        "matches": [],
    }


# ── Tool: web_batch_fetch ────────────────────────────────────────────

def web_batch_fetch(
    urls: list[str],
    dynamic: bool = False,
    **kw: Any,
) -> dict[str, Any]:
    """Fetch multiple URLs concurrently and extract content from each.

    Forwards ``_query_context`` / ``_on_refine_chunk`` to each sub-fetch
    so individual pages are refined.

    ``result`` field = all extracted texts joined with separators.
    """
    import concurrent.futures

    max_workers = min(len(urls), cfg.FETCH_MAX_CONCURRENT)
    results: list[dict[str, Any]] = []

    # Forward refiner kwargs to each sub-call
    refiner_kw = {k: v for k, v in kw.items() if k.startswith("_")}

    def _fetch_one(u: str) -> dict[str, Any]:
        return web_fetch_content(u, dynamic=dynamic, **refiner_kw)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_one, u): u for u in urls}
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    all_text = "\n\n---\n\n".join(
        f"# {r.get('title', '')}\n{r.get('content_md', '')}"
        for r in results if r.get("ok")
    )
    return {"ok": True, "results": results, "result": all_text}


# ── Tool: web_search_and_extract ─────────────────────────────────────

def web_search_and_extract(
    query: str,
    num_results: int = 3,
    engines: str = cfg.SEARXNG_DEFAULT_ENGINES,
    **kw: Any,
) -> dict[str, Any]:
    """Search + fetch + extract in one call.

    If ``_query_context`` is not explicitly set, defaults to the search
    ``query`` itself — so refinement always has meaningful context.

    ``result`` field = all extracted texts joined (for ``{{prev}}`` →
    ``fs.write_file(content="{{prev}}")``).
    """
    # Auto-set query context to the search query if not provided by executor
    if "_query_context" not in kw:
        kw["_query_context"] = query

    search_result = web_search(query, num_results=num_results, engines=engines)
    if not search_result.get("ok"):
        return search_result

    urls = [r["url"] for r in search_result["results"]]
    batch = web_batch_fetch(urls, **{k: v for k, v in kw.items() if k.startswith("_")})
    if not batch.get("ok"):
        return batch

    enriched: list[dict[str, Any]] = []
    for sr, fr in zip(search_result["results"], batch["results"]):
        merged = {
            "rank": sr.get("rank"),
            "url": fr.get("url", sr.get("url")),
            "title": fr.get("title") or sr.get("title", ""),
            "snippet": sr.get("snippet", ""),
            "content_md": fr.get("content_md", ""),
            "metadata": fr.get("metadata", {}),
        }
        enriched.append(merged)

    all_text = "\n\n---\n\n".join(
        f"# {r['title']}\nURL: {r['url']}\n\n{r['content_md']}"
        for r in enriched if r.get("content_md")
    )
    return {"ok": True, "query": query, "results": enriched, "result": all_text}


# ── Tool: web_research ───────────────────────────────────────────────

def web_research(
    goal: str,
    context: str = "",
    save_dir: str = "",
    **kw: Any,
) -> dict[str, Any]:
    """Multi-round LLM-driven internet research.

    The research agent autonomously decides what to search, fetch, extract,
    and download through a ReAct loop.  This handles complex information
    dependency chains that cannot be resolved at planning time.

    ``result`` field = structured findings text (for ``{{prev}}``).
    """
    from .researcher import research

    on_chunk = kw.get("_on_refine_chunk")

    return research(
        goal=goal,
        context=context,
        save_dir=save_dir,
        on_chunk=on_chunk,
    )
