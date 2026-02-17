"""Web tools — centralised configuration.

All tunables live here so that every layer (search / fetch / extract / render /
download) stays in sync without hard-coding magic numbers.
"""
from __future__ import annotations

import os

# ── SearXNG ──────────────────────────────────────────────────────────
SEARXNG_URL: str = os.getenv("SEARXNG_URL", "http://localhost:8888")
SEARXNG_TIMEOUT: int = int(os.getenv("SEARXNG_TIMEOUT", "15"))
SEARXNG_DEFAULT_ENGINES: str = os.getenv(
    "SEARXNG_ENGINES", "google,bing,duckduckgo"
)
SEARXNG_DEFAULT_RESULTS: int = 8

# ── HTTP Fetcher ─────────────────────────────────────────────────────
FETCH_TIMEOUT: int = 30
FETCH_MAX_RETRIES: int = 3
FETCH_RETRY_BACKOFF: float = 1.5          # seconds, multiplied each try
FETCH_MAX_CONCURRENT: int = 6             # per-batch limit
FETCH_DOMAIN_DELAY: float = 1.0           # seconds between requests to same domain
MAX_RESPONSE_BYTES: int = 10 * 1024 * 1024  # 10 MB cap

USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# ── Trafilatura extraction ───────────────────────────────────────────
EXTRACT_OUTPUT_FORMAT: str = "txt"        # 'txt', 'xml', 'json'
EXTRACT_INCLUDE_LINKS: bool = True
EXTRACT_INCLUDE_IMAGES: bool = True
EXTRACT_INCLUDE_TABLES: bool = True
EXTRACT_MAX_CHARS: int = 50_000           # truncate if longer

# ── Playwright renderer ─────────────────────────────────────────────
RENDER_TIMEOUT_MS: int = 30_000
RENDER_VIEWPORT_WIDTH: int = 1920
RENDER_VIEWPORT_HEIGHT: int = 1080
RENDER_WAIT_AFTER_LOAD_MS: int = 2_000    # settle time after page load

# ── Downloader ───────────────────────────────────────────────────────
DOWNLOAD_TIMEOUT: int = 120
DOWNLOAD_CHUNK_SIZE: int = 64 * 1024      # 64 KB
DOWNLOAD_MAX_SIZE_BYTES: int = 200 * 1024 * 1024  # 200 MB cap

# ── LLM Refiner ──────────────────────────────────────────────────────
# Uses the same Ollama instance as the planner (no extra VRAM cost).
REFINER_OLLAMA_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
REFINER_MODEL: str = os.getenv("OLLAMA_MODEL", "qwen3:8b")
REFINER_TIMEOUT: int = 60                # seconds
REFINER_MAX_INPUT_CHARS: int = 12_000    # truncate source text before sending
REFINER_MAX_OUTPUT_TOKENS: int = 1024    # num_predict — keep output short
REFINER_TEMPERATURE: float = 0.2         # low temp for factual extraction
REFINER_MIN_CONTENT_LEN: int = 300       # skip refinement for short content
REFINER_NUM_CTX: int = 8192              # context window

# ── Clean output protocol ───────────────────────────────────────────
# Fields exposed to the LLM planner — kept minimal to avoid noise.
CLEAN_SEARCH_FIELDS = ("rank", "url", "title", "snippet", "engine")
CLEAN_CONTENT_FIELDS = ("url", "title", "content_md", "metadata", "images")
