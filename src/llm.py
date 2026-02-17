"""LLM clients — Ollama (planner).

Ollama client supports streaming with real-time <think> callback.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

import httpx

logger = logging.getLogger("localvision.llm")

# ── Thinking tag handling ──

_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.DOTALL)


def strip_think(text: str) -> str:
    """Strip <think>...</think> blocks from thinking model output (qwen3, etc.)."""
    result = _THINK_RE.sub("", text).strip()
    return result if result else text


def extract_json(text: str) -> str:
    """Try to extract a JSON object or array from text."""
    text = strip_think(text)
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        return stripped
    for ch, end_ch in [("{", "}"), ("[", "]")]:
        idx = text.find(ch)
        if idx >= 0:
            depth = 0
            for i in range(idx, len(text)):
                if text[i] == ch:
                    depth += 1
                elif text[i] == end_ch:
                    depth -= 1
                    if depth == 0:
                        return text[idx:i + 1]
    return stripped


class OllamaClient:
    """Async Ollama client with streaming <think> support."""

    def __init__(self, base_url: str = "http://localhost:11434", model: str = "qwen3:8b",
                 timeout: float = 180, keep_alive: str = "5m") -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.keep_alive = keep_alive

    async def chat(self, messages: list[dict], *, schema: dict | None = None,
                   temperature: float = 0.3, num_predict: int = 4096, num_ctx: int = 8192,
                   on_thinking: Callable[[str], None] | None = None) -> str:
        """Chat completion with optional real-time thinking stream.

        If on_thinking is provided, uses streaming mode with think:true
        and calls the callback with each chunk of reasoning text.
        The final return value contains only the answer (thinking stripped).
        """
        # Only enable thinking when the caller wants to stream it.
        # Thinking tokens share the num_predict budget with content tokens;
        # if a thinking loop exhausts the budget, content is empty → parse fails.
        use_think = on_thinking is not None

        effective_predict = num_predict
        if use_think:
            # Reserve extra tokens for thinking overhead
            effective_predict = num_predict + 6144

        options: dict[str, Any] = {
            "temperature": temperature,
            "num_predict": effective_predict,
            "num_ctx": num_ctx,
            "repeat_penalty": 1.5,
            "repeat_last_n": 512,
        }
        use_stream = use_think
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": use_stream,
            "think": use_think,
            "options": options,
            "keep_alive": self.keep_alive,
        }
        if schema:
            payload["format"] = schema

        if not use_stream:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                content = data.get("message", {}).get("content", "")
                return strip_think(content)

        # Streaming — forward message.thinking chunks to callback
        content_parts: list[str] = []
        _think_text = ""            # accumulated thinking text (not chunks)
        _think_loop_detected = False
        _think_last_check = 0       # char count at last loop check
        _MAX_THINK_CHARS = 8_000    # hard ceiling
        _THINK_CHECK_INTERVAL = 400 # check every N new chars

        _content_text = ""          # accumulated content text
        _content_loop_detected = False
        _content_last_check = 0
        _MAX_CONTENT_CHARS = 15_000
        _CONTENT_CHECK_INTERVAL = 500

        def _has_repetition(text: str) -> bool:
            """Detect sequential repetition (LLM looping).

            Checks whether a long block from the tail of the text
            appeared verbatim earlier. This is precise: real loops
            produce exact repetitions, while structured JSON has
            varying content (numbers, paths) in each repeated template.
            """
            if len(text) < 300:
                return False
            # Strategy: try decreasing window sizes.
            # A large exact match is a strong signal; fall back to
            # shorter samples counted multiple times.
            earlier = text[:-150] if len(text) > 300 else text[:len(text)//2]

            # Pass 1: exact long block (150 chars) from tail in earlier text
            if len(text) >= 400:
                block = text[-150:]
                if block in earlier:
                    return True

            # Pass 2: shorter samples (80, 60 chars) appearing 2+ times
            for slen in (80, 60):
                if len(text) < slen * 3:
                    continue
                sample = text[-slen:]
                head = text[:-slen]
                if head.count(sample) >= 2:
                    return True

            return False

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            async with client.stream("POST", f"{self.base_url}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    msg = data.get("message", {})

                    # ── Thinking chunk ──
                    think_delta = msg.get("thinking", "")
                    if think_delta and not _think_loop_detected:
                        _think_text += think_delta

                        # Check for loop periodically (by char count, not chunks)
                        if (len(_think_text) - _think_last_check
                                >= _THINK_CHECK_INTERVAL
                                and len(_think_text) > 500):
                            _think_last_check = len(_think_text)
                            if _has_repetition(_think_text):
                                _think_loop_detected = True
                                on_thinking(
                                    "\n[thinking loop detected, "
                                    "waiting for answer...]")
                                logger.warning(
                                    "Thinking loop at %d chars",
                                    len(_think_text))

                        if not _think_loop_detected:
                            if len(_think_text) <= _MAX_THINK_CHARS:
                                on_thinking(think_delta)
                            elif (len(_think_text) - len(think_delta)
                                    <= _MAX_THINK_CHARS):
                                on_thinking("\n[thinking truncated]")

                    # ── Content chunk ──
                    content_delta = msg.get("content", "")
                    if content_delta:
                        content_parts.append(content_delta)
                        _content_text += content_delta

                        # Check for loop periodically
                        if (len(_content_text) - _content_last_check
                                >= _CONTENT_CHECK_INTERVAL
                                and len(_content_text) > 800):
                            _content_last_check = len(_content_text)
                            if _has_repetition(_content_text):
                                _content_loop_detected = True
                                logger.warning(
                                    "Content loop at %d chars",
                                    len(_content_text))
                                break

                        # Hard ceiling
                        if len(_content_text) > _MAX_CONTENT_CHARS:
                            logger.warning(
                                "Content exceeded %d chars, truncating",
                                _MAX_CONTENT_CHARS)
                            break

                    if data.get("done"):
                        break

        full_content = "".join(content_parts)
        return strip_think(full_content)

    async def chat_with_image(self, prompt: str, image_b64: str, *, schema: dict | None = None,
                              temperature: float = 0.3) -> str:
        """Vision chat — text + base64 image, with <think> stripping."""
        messages = [{"role": "user", "content": prompt, "images": [image_b64]}]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": 2048, "num_ctx": 8192},
            "keep_alive": self.keep_alive,
        }
        if schema:
            payload["format"] = schema
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "")
            return strip_think(content)

    async def health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                return resp.status_code == 200
        except Exception:
            return False


