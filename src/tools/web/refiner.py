"""LLM content refiner — uses Ollama to filter and focus extracted web content.

Design principles:
  * Same model as the planner (qwen3:8b) → zero extra VRAM.
  * ``think: false`` → skip extended reasoning, output starts immediately.
  * ``num_predict`` capped (default 1024) → fast, short responses.
  * Synchronous httpx streaming → compatible with sync tool registry.
  * Graceful fallback: if Ollama is down, returns original text unchanged.
  * Streaming callback ``on_chunk(text)`` for real-time UI display.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

import httpx

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.refiner")

# ── System prompt — kept short to minimise prompt tokens ─────────────

_SYSTEM_PROMPT = """\
你是信息提取助手。从网页正文中精确提取与用户目标相关的关键信息。

规则：
1. 只保留与目标直接相关的事实性内容（数据、结论、步骤、定义等）
2. 彻底删除：导航文字、cookie提示、广告、推荐链接、页脚版权、无关段落
3. 保持原始事实，不编造、不推测、不添加评论
4. 用简洁的Markdown格式输出（标题、列表、关键词加粗）
5. 如果正文与目标完全无关，仅输出"[无相关内容]"
6. 输出控制在原文1/3篇幅以内"""


def refine_content(
    raw_text: str,
    query_context: str,
    *,
    on_chunk: Callable[[str], None] | None = None,
    model: str = "",
    max_output_tokens: int = 0,
    temperature: float = 0.0,
) -> str:
    """Refine extracted web content using the planner LLM (Ollama).

    Args:
        raw_text: Trafilatura-extracted text (may still contain noise).
        query_context: The user's task goal / search query — tells the LLM
            what information to focus on.
        on_chunk: Optional streaming callback, called with each text delta.
        model: Ollama model name (defaults to config).
        max_output_tokens: Max tokens to generate (defaults to config).
        temperature: Sampling temperature (defaults to config).

    Returns:
        Refined text (Markdown). Falls back to ``raw_text`` on any error.
    """
    if not query_context:
        return raw_text
    if len(raw_text.strip()) < cfg.REFINER_MIN_CONTENT_LEN:
        return raw_text

    model = model or cfg.REFINER_MODEL
    max_output_tokens = max_output_tokens or cfg.REFINER_MAX_OUTPUT_TOKENS
    temperature = temperature or cfg.REFINER_TEMPERATURE

    # Truncate source to fit context window
    source = raw_text[:cfg.REFINER_MAX_INPUT_CHARS]
    if len(raw_text) > cfg.REFINER_MAX_INPUT_CHARS:
        source += "\n...[原文过长，已截断]"

    user_msg = f"用户目标：{query_context}\n\n网页正文：\n{source}"

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ],
        "stream": True,
        "think": False,       # ← skip extended reasoning, fast output
        "options": {
            "temperature": temperature,
            "num_predict": max_output_tokens,
            "num_ctx": cfg.REFINER_NUM_CTX,
        },
        "keep_alive": "5m",
    }

    t0 = time.time()
    content_parts: list[str] = []

    try:
        with httpx.Client(timeout=cfg.REFINER_TIMEOUT) as client:
            with client.stream(
                "POST",
                f"{cfg.REFINER_OLLAMA_URL}/api/chat",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    delta = data.get("message", {}).get("content", "")
                    if delta:
                        content_parts.append(delta)
                        if on_chunk:
                            on_chunk(delta)

                    if data.get("done"):
                        break

        refined = "".join(content_parts).strip()
        elapsed = round(time.time() - t0, 2)
        logger.info(
            "Refiner: %d→%d chars (%.1fs, model=%s)",
            len(raw_text), len(refined), elapsed, model,
        )

        if not refined or refined == "[无相关内容]":
            return raw_text
        return refined

    except httpx.ConnectError:
        logger.warning("Refiner: Ollama unreachable at %s, returning raw text",
                       cfg.REFINER_OLLAMA_URL)
        return raw_text
    except Exception as exc:
        logger.warning("Refiner failed (%s), returning raw text", exc)
        return raw_text
