"""Fetch layer — HTTP fetching with retry, throttle, and per-domain rate-limit.

Uses httpx (already a project dependency) for reliable HTTP requests.
Provides Scrapy-like features (concurrency cap, per-domain delay, retries,
auto-backoff) without the Twisted reactor, so it integrates cleanly with
the existing asyncio-based executor.
"""
from __future__ import annotations

import logging
import time
import threading
from typing import Any
from urllib.parse import urlparse

import httpx

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.fetcher")

# ── Per-domain throttle ──────────────────────────────────────────────
_domain_last_request: dict[str, float] = {}
_domain_lock = threading.Lock()


def _throttle(url: str) -> None:
    """Sleep if needed to respect per-domain rate limit."""
    domain = urlparse(url).netloc
    if not domain:
        return
    with _domain_lock:
        last = _domain_last_request.get(domain, 0.0)
        now = time.time()
        gap = cfg.FETCH_DOMAIN_DELAY - (now - last)
        if gap > 0:
            time.sleep(gap)
        _domain_last_request[domain] = time.time()


def _build_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": cfg.USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
    }
    if extra:
        headers.update(extra)
    return headers


def fetch_url(
    url: str,
    *,
    timeout: int = cfg.FETCH_TIMEOUT,
    max_retries: int = cfg.FETCH_MAX_RETRIES,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
) -> dict[str, Any]:
    """Fetch a single URL with retry and throttle.

    Returns:
        {"ok": True, "url": final_url, "status": int,
         "html": str, "content_type": str, "elapsed": float}
        or {"ok": False, "error": str}
    """
    _throttle(url)
    t0 = time.time()

    for attempt in range(max_retries):
        try:
            with httpx.Client(
                timeout=timeout,
                follow_redirects=follow_redirects,
                limits=httpx.Limits(max_connections=cfg.FETCH_MAX_CONCURRENT),
            ) as client:
                resp = client.get(url, headers=_build_headers(headers))

                content_type = resp.headers.get("content-type", "")
                content_len = int(resp.headers.get("content-length", 0))
                if content_len > cfg.MAX_RESPONSE_BYTES:
                    return {"ok": False, "error": f"Response too large: {content_len} bytes"}

                html = resp.text[:cfg.MAX_RESPONSE_BYTES]
                elapsed = round(time.time() - t0, 2)
                return {
                    "ok": True,
                    "url": str(resp.url),
                    "status": resp.status_code,
                    "html": html,
                    "content_type": content_type,
                    "elapsed": elapsed,
                }

        except httpx.TimeoutException:
            logger.warning("Timeout fetching %s (attempt %d)", url[:80], attempt + 1)
        except httpx.ConnectError as exc:
            logger.warning("Connection error %s: %s", url[:80], exc)
        except Exception as exc:
            logger.warning("Fetch error %s: %s", url[:80], exc)

        if attempt < max_retries - 1:
            backoff = cfg.FETCH_RETRY_BACKOFF * (attempt + 1)
            time.sleep(backoff)

    return {"ok": False, "error": f"Failed after {max_retries} attempts: {url}"}


def fetch_binary(
    url: str,
    *,
    timeout: int = cfg.DOWNLOAD_TIMEOUT,
    max_size: int = cfg.DOWNLOAD_MAX_SIZE_BYTES,
) -> dict[str, Any]:
    """Fetch binary content (PDF, image, etc.).

    Returns:
        {"ok": True, "url": str, "data": bytes, "content_type": str}
        or {"ok": False, "error": str}
    """
    _throttle(url)
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            resp = client.get(url, headers=_build_headers())
            resp.raise_for_status()
            if len(resp.content) > max_size:
                return {"ok": False, "error": f"File too large: {len(resp.content)} bytes"}
            return {
                "ok": True,
                "url": str(resp.url),
                "data": resp.content,
                "content_type": resp.headers.get("content-type", ""),
            }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
