"""Web tools package — search, fetch, extract, render, download.

Registers all web-related tools in the central tool registry following
the same pattern as other tool modules (filesystem, shell, office, etc.).
"""
from __future__ import annotations

import src.tools as registry


def register_tools() -> None:
    """Register all web tools in the global tool registry."""
    from .pipeline import (
        web_search,
        web_fetch_content,
        web_download_file,
        web_download_image,
        web_screenshot,
        web_find_in_page,
        web_batch_fetch,
        web_search_and_extract,
        web_research,
    )

    registry.register("web_search", web_search)
    registry.register("web_fetch_content", web_fetch_content)
    registry.register("web_download_file", web_download_file)
    registry.register("web_download_image", web_download_image)
    registry.register("web_screenshot", web_screenshot)
    registry.register("web_find_in_page", web_find_in_page)
    registry.register("web_batch_fetch", web_batch_fetch)
    registry.register("web_search_and_extract", web_search_and_extract)
    registry.register("web_research", web_research)
