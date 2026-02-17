"""Dynamic rendering layer — Playwright for JS-heavy pages.

Handles both sync and async contexts transparently:
  * If called from an asyncio event loop (e.g. FastAPI), Playwright
    work is dispatched to a thread via ``run_in_executor`` to avoid the
    "Sync API inside asyncio loop" error.
  * If called from sync code (e.g. CLI tests), uses sync API directly.

Only invoked when static HTTP fetch fails to produce usable content
(empty body, anti-bot challenge, SPA shell, etc.).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import time
from pathlib import Path
from typing import Any

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.renderer")

# Thread-local Playwright state — each thread gets its own browser
import threading
_tls = threading.local()


def _ensure_browser():
    """Lazy-initialise a Playwright browser for the current thread."""
    browser = getattr(_tls, "browser", None)
    if browser is not None:
        return browser
    try:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        _tls.pw = pw
        _tls.browser = browser
        logger.info("Playwright Chromium launched (headless, tid=%s)",
                     threading.current_thread().name)
        return browser
    except Exception as exc:
        logger.error("Cannot launch Playwright: %s", exc)
        raise


def _in_async_loop() -> bool:
    """Check if we're inside a running asyncio event loop."""
    try:
        loop = asyncio.get_running_loop()
        return loop is not None
    except RuntimeError:
        return False


# Shared thread pool for offloading Playwright work from async context
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                   thread_name_prefix="pw")


def _run_sync_or_offload(fn, *args, **kwargs):
    """Run ``fn`` synchronously, or offload to thread if in asyncio loop."""
    if not _in_async_loop():
        return fn(*args, **kwargs)
    # Offload to a real thread so sync Playwright doesn't conflict
    future = _executor.submit(fn, *args, **kwargs)
    return future.result(timeout=cfg.RENDER_TIMEOUT_MS / 1000 + 10)


# ── Sync implementations (run in thread when needed) ─────────────────

def _render_page_sync(
    url: str,
    wait_ms: int,
    timeout_ms: int,
) -> dict[str, Any]:
    t0 = time.time()
    browser = _ensure_browser()
    context = browser.new_context(
        viewport={"width": cfg.RENDER_VIEWPORT_WIDTH,
                   "height": cfg.RENDER_VIEWPORT_HEIGHT},
        user_agent=cfg.USER_AGENT,
    )
    page = context.new_page()
    try:
        page.goto(url, timeout=timeout_ms, wait_until="networkidle")
    except Exception:
        page.goto(url, timeout=timeout_ms, wait_until="load")

    if wait_ms > 0:
        page.wait_for_timeout(wait_ms)

    html = page.content()
    final_url = page.url
    page.close()
    context.close()

    elapsed = round(time.time() - t0, 2)
    return {"ok": True, "url": final_url, "html": html, "elapsed": elapsed}


def _screenshot_sync(
    url: str,
    save_path: str,
    full_page: bool,
    width: int,
    height: int,
    wait_ms: int,
    timeout_ms: int,
) -> dict[str, Any]:
    browser = _ensure_browser()
    context = browser.new_context(
        viewport={"width": width, "height": height},
        user_agent=cfg.USER_AGENT,
    )
    page = context.new_page()
    try:
        page.goto(url, timeout=timeout_ms, wait_until="networkidle")
    except Exception:
        page.goto(url, timeout=timeout_ms, wait_until="load")

    if wait_ms > 0:
        page.wait_for_timeout(wait_ms)

    out = Path(save_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(out), full_page=full_page)
    saved_url = page.url
    page.close()
    context.close()
    return {
        "ok": True,
        "path": str(out.resolve()),
        "url": saved_url,
        "width": width,
        "height": height,
    }


# ── Public API — safe from both sync and async contexts ──────────────

def render_page(
    url: str,
    *,
    wait_ms: int = cfg.RENDER_WAIT_AFTER_LOAD_MS,
    timeout_ms: int = cfg.RENDER_TIMEOUT_MS,
) -> dict[str, Any]:
    """Render a page with Playwright and return rendered HTML."""
    try:
        return _run_sync_or_offload(
            _render_page_sync, url, wait_ms, timeout_ms)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def screenshot_url(
    url: str,
    save_path: str,
    *,
    full_page: bool = True,
    width: int = cfg.RENDER_VIEWPORT_WIDTH,
    height: int = cfg.RENDER_VIEWPORT_HEIGHT,
    wait_ms: int = cfg.RENDER_WAIT_AFTER_LOAD_MS,
    timeout_ms: int = cfg.RENDER_TIMEOUT_MS,
) -> dict[str, Any]:
    """Screenshot a URL and save to disk."""
    try:
        return _run_sync_or_offload(
            _screenshot_sync, url, save_path, full_page,
            width, height, wait_ms, timeout_ms)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _search_discover_sync(
    base_url: str,
    query: str,
    timeout_ms: int,
) -> dict[str, Any]:
    """Navigate to base_url, find search input, submit query, return final URL.

    Uses standard HTML semantics (type="search", role="searchbox", etc.)
    to locate the search input — no domain-specific selectors.
    """
    t0 = time.time()
    browser = _ensure_browser()
    context = browser.new_context(
        viewport={"width": cfg.RENDER_VIEWPORT_WIDTH,
                   "height": cfg.RENDER_VIEWPORT_HEIGHT},
        user_agent=cfg.USER_AGENT,
    )
    page = context.new_page()
    try:
        page.goto(base_url, timeout=timeout_ms, wait_until="networkidle")
    except Exception:
        page.goto(base_url, timeout=timeout_ms, wait_until="load")

    # Standard HTML search input detection — no hardcoded domains
    el = page.query_selector(
        'input[type="search"], '
        'input[role="searchbox"], '
        'textarea[role="searchbox"]'
    )
    if not el:
        # Fallback: visible text inputs with search-related attributes
        for inp in page.query_selector_all('input[type="text"], input:not([type])'):
            attrs = " ".join(
                (inp.get_attribute(a) or "")
                for a in ("name", "placeholder", "aria-label", "id", "class")
            ).lower()
            if any(kw in attrs for kw in ("search", "query", "keyword",
                                           "q", "搜索", "搜")):
                el = inp
                break

    found = False
    result_url = ""
    if el:
        # click() to focus first, then type() character-by-character
        # (fill() doesn't trigger Vue/React reactive bindings)
        el.click()
        page.wait_for_timeout(300)
        el.select_text()
        page.keyboard.press("Backspace")
        page.keyboard.type(query, delay=30)
        page.wait_for_timeout(500)
        page.keyboard.press("Enter")
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            page.wait_for_load_state("load", timeout=10000)
        result_url = page.url
        found = True

    page.close()
    context.close()
    elapsed = round(time.time() - t0, 2)
    return {"ok": found, "url": result_url, "elapsed": elapsed}


def discover_search_url(
    base_url: str,
    query: str,
    *,
    timeout_ms: int = cfg.RENDER_TIMEOUT_MS,
) -> dict[str, Any]:
    """Discover search results URL by performing search via Playwright.

    Navigates to ``base_url``, locates the search input using standard HTML
    semantics, enters ``query``, submits, and returns the final URL.
    Thread-safe — uses the same infrastructure as ``render_page``.
    """
    try:
        return _run_sync_or_offload(
            _search_discover_sync, base_url, query, timeout_ms)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def close_browser() -> None:
    """Shut down the browser instance for the current thread."""
    browser = getattr(_tls, "browser", None)
    pw = getattr(_tls, "pw", None)
    if browser:
        try:
            browser.close()
        except Exception:
            pass
        _tls.browser = None
    if pw:
        try:
            pw.stop()
        except Exception:
            pass
        _tls.pw = None
