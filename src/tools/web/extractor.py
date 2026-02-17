"""Content extraction layer — Trafilatura with fallback.

Converts raw HTML into clean, LLM-ready text / markdown.
Strips navigation, ads, scripts, and boilerplate to produce the
"minimum necessary fields" defined in the clean output protocol.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.extractor")


def extract_content(html: str, url: str = "") -> dict[str, Any]:
    """Extract main content from HTML using Trafilatura.

    Returns:
        {"title": str, "content": str, "metadata": dict, "images": list[str]}
    """
    try:
        import trafilatura
        from trafilatura.settings import use_config

        traf_cfg = use_config()
        traf_cfg.set("DEFAULT", "MIN_OUTPUT_SIZE", "50")
        traf_cfg.set("DEFAULT", "MIN_EXTRACTED_SIZE", "50")

        content = trafilatura.extract(
            html,
            url=url,
            output_format=cfg.EXTRACT_OUTPUT_FORMAT,
            include_links=cfg.EXTRACT_INCLUDE_LINKS,
            include_images=cfg.EXTRACT_INCLUDE_IMAGES,
            include_tables=cfg.EXTRACT_INCLUDE_TABLES,
            config=traf_cfg,
        )

        metadata_raw = trafilatura.extract(
            html, url=url, output_format="xmltei",
            include_links=False, include_images=False,
            config=traf_cfg,
        )
        metadata = _parse_metadata(html, metadata_raw, url)
        images = _extract_image_urls(html, url)

        if content:
            if len(content) > cfg.EXTRACT_MAX_CHARS:
                content = content[:cfg.EXTRACT_MAX_CHARS] + "\n...[truncated]"
            return {
                "title": metadata.get("title", ""),
                "content": content,
                "metadata": metadata,
                "images": images,
            }
    except ImportError:
        logger.warning("trafilatura not installed, falling back to basic extraction")
    except Exception as exc:
        logger.warning("Trafilatura extraction failed: %s", exc)

    # Fallback: basic BeautifulSoup extraction
    return _fallback_extract(html, url)


def _parse_metadata(html: str, xmltei: str | None, url: str) -> dict[str, Any]:
    """Extract structured metadata from HTML."""
    meta: dict[str, Any] = {"url": url}
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        # Title
        title_tag = soup.find("title")
        meta["title"] = title_tag.get_text(strip=True) if title_tag else ""

        # OG / meta tags
        for tag in soup.find_all("meta"):
            prop = tag.get("property", "") or tag.get("name", "")
            content_val = tag.get("content", "")
            if prop == "og:title" and content_val:
                meta["title"] = content_val
            elif prop == "og:description" and content_val:
                meta["description"] = content_val
            elif prop in ("author", "og:author") and content_val:
                meta["author"] = content_val
            elif prop in ("article:published_time", "date") and content_val:
                meta["date"] = content_val
            elif prop == "og:site_name" and content_val:
                meta["site"] = content_val
    except ImportError:
        # No BeautifulSoup — try regex
        title_m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.I)
        meta["title"] = title_m.group(1).strip() if title_m else ""
    except Exception:
        pass
    return meta


def _extract_image_urls(html: str, base_url: str) -> list[str]:
    """Extract image URLs from HTML."""
    images: list[str] = []
    try:
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin
        soup = BeautifulSoup(html, "html.parser")
        for img in soup.find_all("img", src=True):
            src = img["src"]
            if src.startswith("data:"):
                continue
            full = urljoin(base_url, src)
            if full not in images:
                images.append(full)
    except ImportError:
        # Regex fallback
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.I):
            src = m.group(1)
            if not src.startswith("data:") and src not in images:
                images.append(src)
    return images[:50]  # cap at 50


def _fallback_extract(html: str, url: str) -> dict[str, Any]:
    """Basic content extraction when Trafilatura is unavailable."""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        # Remove script, style, nav, header, footer
        for tag in soup.find_all(["script", "style", "nav", "header", "footer",
                                   "aside", "noscript", "iframe"]):
            tag.decompose()

        title_tag = soup.find("title")
        title = title_tag.get_text(strip=True) if title_tag else ""

        # Try article or main first
        main = soup.find("article") or soup.find("main") or soup.find("body")
        text = main.get_text(separator="\n", strip=True) if main else ""

        if len(text) > cfg.EXTRACT_MAX_CHARS:
            text = text[:cfg.EXTRACT_MAX_CHARS] + "\n...[truncated]"

        return {
            "title": title,
            "content": text,
            "metadata": {"url": url, "title": title, "extraction": "fallback"},
            "images": _extract_image_urls(html, url),
        }
    except ImportError:
        # Last resort: regex strip
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > cfg.EXTRACT_MAX_CHARS:
            text = text[:cfg.EXTRACT_MAX_CHARS]
        return {
            "title": "",
            "content": text,
            "metadata": {"url": url, "extraction": "regex"},
            "images": [],
        }


def extract_visible_text(html: str, url: str = "") -> str:
    """Extract ALL visible text from HTML — preserving sidebar, nav, metadata.

    Unlike ``extract_content`` (trafilatura) which strips "boilerplate" like
    sidebars, navigation, and footers, this function keeps **everything a
    human can read** on the page.  Only truly invisible elements are removed:
    ``<script>``, ``<style>``, ``<noscript>``, ``<svg>``, ``<path>``.

    Use cases:
      * Information lookup (GitHub stars, license, issue counts)
      * Keyword search across the FULL page
      * Structured data extraction (tables, lists, metadata)
    """
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        # Remove only truly non-visible elements
        for tag in soup.find_all(["script", "style", "noscript", "svg", "path",
                                   "iframe", "template"]):
            tag.decompose()

        title_tag = soup.find("title")
        title = title_tag.get_text(strip=True) if title_tag else ""

        # Get ALL visible text with structure-preserving separator
        body = soup.find("body") or soup
        text = body.get_text(separator="\n", strip=True)

        # Collapse excessive blank lines (3+ → 2)
        text = re.sub(r"\n{3,}", "\n\n", text)

        if len(text) > cfg.EXTRACT_MAX_CHARS:
            text = text[:cfg.EXTRACT_MAX_CHARS] + "\n...[truncated]"

        if title and not text.startswith(title):
            text = f"Title: {title}\n\n{text}"

        return text

    except ImportError:
        # Regex fallback: strip all tags, keep text
        text = re.sub(r"<(script|style|noscript|svg)[^>]*>[\s\S]*?</\1>", " ", html, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[:cfg.EXTRACT_MAX_CHARS]


def extract_page_links(html: str, base_url: str = "") -> list[dict[str, str]]:
    """Extract meaningful links (<a href>) from HTML.

    Returns a list of {"url": str, "text": str} dicts, capped and deduped.
    Useful for discovering video URLs, article links, etc. that may not appear
    in trafilatura-extracted or visible-text content.
    """
    from urllib.parse import urljoin
    links: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "javascript:", "data:")):
                continue
            full = urljoin(base_url, href) if base_url else href
            if full.startswith("//"):
                full = "https:" + full
            # Skip static assets, tracking pixels, etc.
            if any(full.endswith(ext) for ext in
                   (".css", ".js", ".woff", ".woff2", ".ttf")):
                continue
            if full in seen:
                continue
            seen.add(full)
            text = a.get_text(strip=True)[:120]
            links.append({"url": full, "text": text})
    except ImportError:
        # Regex fallback
        for m in re.finditer(
            r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
            html, re.I | re.DOTALL,
        ):
            href, text = m.group(1).strip(), re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if not href or href.startswith(("#", "javascript:", "data:")):
                continue
            full = urljoin(base_url, href) if base_url else href
            if full.startswith("//"):
                full = "https:" + full
            if full in seen:
                continue
            seen.add(full)
            links.append({"url": full, "text": text[:120]})
    return links[:80]


def _search_in_text(
    text: str,
    keyword: str,
    context_chars: int = 300,
    max_matches: int = 5,
) -> list[dict[str, str]]:
    """Find keyword occurrences in text and return surrounding context."""
    matches: list[dict[str, str]] = []
    kw_lower = keyword.lower()
    text_lower = text.lower()
    start = 0

    while len(matches) < max_matches:
        pos = text_lower.find(kw_lower, start)
        if pos == -1:
            break
        ctx_start = max(0, pos - context_chars)
        ctx_end = min(len(text), pos + len(keyword) + context_chars)
        context = text[ctx_start:ctx_end]
        matches.append({
            "keyword": keyword,
            "context": context,
            "position": str(pos),
        })
        start = pos + len(keyword)

    return matches


def extract_text_around_keyword(
    html: str,
    keyword: str,
    context_chars: int = 300,
    max_matches: int = 5,
    url: str = "",
) -> list[dict[str, str]]:
    """Find and extract text surrounding a keyword in page content.

    Strategy: search in FULL visible text first (preserves sidebar/nav/metadata),
    then fall back to trafilatura-extracted content if no matches found.
    This ensures keywords in sidebars (e.g. GitHub Stars, License) are found.

    Returns list of {"keyword", "context", "position"} dicts.
    """
    # Phase 1: search in full visible text (catches sidebar, nav, metadata)
    full_text = extract_visible_text(html, url)
    matches = _search_in_text(full_text, keyword, context_chars, max_matches)
    if matches:
        return matches

    # Phase 2: fallback to trafilatura content (cleaner but may miss sidebar)
    extracted = extract_content(html, url)
    text = extracted.get("content", "")
    if text:
        return _search_in_text(text, keyword, context_chars, max_matches)

    return []
