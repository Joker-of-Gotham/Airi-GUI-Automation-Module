"""Scrapy batch runner — subprocess-based Scrapy crawler for heavy operations.

Runs Scrapy in a child process to avoid Twisted reactor conflicts with the
main asyncio event loop.  Uses Scrapy's AutoThrottle, concurrent request
limits, and retry middleware natively.

Usage from tool code:
    from .scrapy_runner import batch_crawl
    results = batch_crawl(["https://a.com", "https://b.com"])
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("localvision.tools.web.scrapy_runner")

# Inline spider script executed in the subprocess
_SPIDER_SCRIPT = r'''
"""Minimal Scrapy spider — fetch a list of URLs, extract with trafilatura."""
import json, sys, os
# Ensure parent packages are available
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import scrapy
from scrapy.crawler import CrawlerProcess

class FetchSpider(scrapy.Spider):
    name = "fetch_spider"

    def __init__(self, urls_file="", output_file="", **kwargs):
        super().__init__(**kwargs)
        with open(urls_file) as f:
            self.start_urls = json.load(f)
        self.output_file = output_file
        self.results = []

    def parse(self, response):
        try:
            import trafilatura
            content = trafilatura.extract(
                response.text, url=response.url,
                output_format="txt", include_links=True
            ) or ""
        except Exception:
            content = ""

        title = response.css("title::text").get("") or ""
        self.results.append({
            "url": response.url,
            "status": response.status,
            "title": title.strip(),
            "content": content[:50000],
        })

    def closed(self, reason):
        with open(self.output_file, "w", encoding="utf-8") as f:
            json.dump(self.results, f, ensure_ascii=False)


if __name__ == "__main__":
    urls_file = sys.argv[1]
    output_file = sys.argv[2]
    process = CrawlerProcess(settings={
        "LOG_LEVEL": "WARNING",
        "CONCURRENT_REQUESTS": 6,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 2,
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": 1.0,
        "AUTOTHROTTLE_MAX_DELAY": 10.0,
        "AUTOTHROTTLE_TARGET_CONCURRENCY": 3.0,
        "RETRY_TIMES": 3,
        "DOWNLOAD_TIMEOUT": 30,
        "ROBOTSTXT_OBEY": False,
        "USER_AGENT": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    })
    process.crawl(FetchSpider, urls_file=urls_file, output_file=output_file)
    process.start()
'''


def batch_crawl(
    urls: list[str],
    timeout: int = 120,
) -> list[dict[str, Any]]:
    """Crawl multiple URLs using Scrapy in a subprocess.

    Leverages Scrapy's built-in:
      - AutoThrottle (adaptive per-domain rate limiting)
      - CONCURRENT_REQUESTS / per-domain limits
      - Retry middleware with exponential backoff
      - DOWNLOAD_TIMEOUT

    Returns:
        List of {"url", "status", "title", "content"} dicts.
    """
    if not urls:
        return []

    with tempfile.TemporaryDirectory() as tmpdir:
        urls_file = Path(tmpdir) / "urls.json"
        output_file = Path(tmpdir) / "output.json"
        spider_file = Path(tmpdir) / "spider.py"

        urls_file.write_text(json.dumps(urls), encoding="utf-8")
        spider_file.write_text(_SPIDER_SCRIPT, encoding="utf-8")

        try:
            result = subprocess.run(
                [sys.executable, str(spider_file), str(urls_file), str(output_file)],
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            if result.returncode != 0:
                logger.error("Scrapy spider failed: %s", result.stderr[:500])
                return []

            if output_file.exists():
                return json.loads(output_file.read_text(encoding="utf-8"))
            return []
        except subprocess.TimeoutExpired:
            logger.error("Scrapy spider timed out after %ds", timeout)
            return []
        except Exception as exc:
            logger.error("Scrapy runner error: %s", exc)
            return []
