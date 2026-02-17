"""Download layer — file and image download with validation.

Handles:
  - Direct HTTP download (images, PDFs, archives)
  - Content-type validation
  - Size limits
  - Progress-aware chunked download
  - Auto-creates parent directories
"""
from __future__ import annotations

import logging
import mimetypes
import time
from pathlib import Path
from typing import Any

import httpx

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.downloader")


def download_file(
    url: str,
    save_path: str,
    *,
    timeout: int = cfg.DOWNLOAD_TIMEOUT,
    max_size: int = cfg.DOWNLOAD_MAX_SIZE_BYTES,
    expected_type: str = "",
) -> dict[str, Any]:
    """Download a file from URL to local path.

    Args:
        url: Source URL.
        save_path: Destination absolute path.
        timeout: Seconds before timeout.
        max_size: Max bytes to download.
        expected_type: MIME prefix filter (e.g. "image/", "application/pdf").

    Returns:
        {"ok": True, "path": str, "size_bytes": int, "content_type": str, "elapsed": float}
        or {"ok": False, "error": str}
    """
    t0 = time.time()
    out = Path(save_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            with client.stream("GET", url, headers={
                "User-Agent": cfg.USER_AGENT,
            }) as resp:
                resp.raise_for_status()

                ct = resp.headers.get("content-type", "")
                if expected_type and expected_type not in ct:
                    # Try the URL extension as fallback check
                    guessed, _ = mimetypes.guess_type(url)
                    if guessed and expected_type not in guessed:
                        return {
                            "ok": False,
                            "error": f"Content-type mismatch: got {ct}, expected {expected_type}",
                        }

                total = 0
                with open(out, "wb") as f:
                    for chunk in resp.iter_bytes(cfg.DOWNLOAD_CHUNK_SIZE):
                        total += len(chunk)
                        if total > max_size:
                            f.close()
                            out.unlink(missing_ok=True)
                            return {"ok": False, "error": f"File exceeds {max_size} bytes"}
                        f.write(chunk)

        elapsed = round(time.time() - t0, 2)
        logger.info("Downloaded %s → %s (%d bytes, %.1fs)", url[:80], save_path, total, elapsed)
        return {
            "ok": True,
            "path": str(out.resolve()),
            "size_bytes": total,
            "content_type": ct,
            "elapsed": elapsed,
        }
    except Exception as exc:
        out.unlink(missing_ok=True)
        return {"ok": False, "error": str(exc)}


def download_image(
    url: str,
    save_path: str,
    *,
    timeout: int = cfg.DOWNLOAD_TIMEOUT,
    validate: bool = True,
) -> dict[str, Any]:
    """Download an image file and optionally validate it's a real image.

    Returns:
        {"ok": True, "path": str, "size_bytes": int, "content_type": str,
         "width": int, "height": int, "elapsed": float}
        or {"ok": False, "error": str}
    """
    result = download_file(url, save_path, timeout=timeout, expected_type="image/")
    if not result.get("ok"):
        # Retry without type check (some servers mis-report content-type)
        result = download_file(url, save_path, timeout=timeout)

    if not result.get("ok"):
        return result

    if validate:
        try:
            from PIL import Image
            img = Image.open(result["path"])
            img.verify()
            img = Image.open(result["path"])
            result["width"] = img.width
            result["height"] = img.height
        except Exception as exc:
            Path(result["path"]).unlink(missing_ok=True)
            return {"ok": False, "error": f"Invalid image: {exc}"}

    return result
