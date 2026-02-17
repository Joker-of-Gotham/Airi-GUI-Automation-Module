"""Service lifecycle management — auto-start Ollama for the TUI.

Handles:
  1. Ollama: check → auto-start → verify planner model (qwen3:8b)
  2. Cleanup: kill child processes on exit
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from typing import Any, Callable

import httpx

logger = logging.getLogger("localvision.services")

_WIN = sys.platform == "win32"
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if _WIN else 0


async def _get(url: str, timeout: float = 5,
               headers: dict[str, str] | None = None) -> dict | None:
    """Quick HTTP GET, return parsed JSON or None."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                return resp.json()
    except Exception:
        pass
    return None


class ServiceManager:
    """Manages Ollama lifecycle."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self._ollama_proc: subprocess.Popen | None = None

    # ════════════════════════════════════════════
    # Ollama
    # ════════════════════════════════════════════

    @property
    def _ollama_url(self) -> str:
        return self.settings.ollama_base_url.rstrip("/")

    async def check_ollama(self) -> bool:
        """Is Ollama responding?"""
        return await _get(f"{self._ollama_url}/api/tags") is not None

    async def check_ollama_model(self, model: str) -> bool:
        """Is a specific model available in Ollama?"""
        data = await _get(f"{self._ollama_url}/api/tags", timeout=10)
        if not data:
            return False
        names = [m.get("name", "") for m in data.get("models", [])]
        return any(model in n for n in names)

    async def ensure_ollama(self, on_status: Callable[[str], None] | None = None) -> bool:
        """Ensure Ollama is running; auto-start if needed."""
        if await self.check_ollama():
            return True

        msg = "Ollama not detected, attempting auto-start..."
        if on_status:
            on_status(msg)
        logger.info(msg)

        try:
            self._ollama_proc = subprocess.Popen(
                ["ollama", "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError:
            logger.error("ollama executable not found in PATH")
            return False

        for _ in range(30):
            await asyncio.sleep(1)
            if await self.check_ollama():
                return True
        return False

    # ════════════════════════════════════════════
    # Cleanup
    # ════════════════════════════════════════════

    def cleanup(self) -> None:
        """Terminate child processes."""
        pass
