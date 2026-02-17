"""Web Research Agent — LLM-driven multi-round information gathering.

Implements a ReAct (Reasoning + Acting) loop where the planner LLM
autonomously decides what to search, what to fetch, what to extract,
and when to stop.  This solves the fundamental limitation of the
"plan-once-execute-all" architecture: internet tasks have **information
dependencies** that cannot be resolved at planning time.

Design principles — "化整为零，协同组合":
  * Each action does ONE thing well:
      - ``fetch`` → clean article text (trafilatura) — papers, docs, blogs
      - ``find``  → keyword search over FULL page (visible text) — sidebar,
        metadata, counts, any specific data point
      - ``search`` → internet search → URL list
      - ``download`` → file download
  * The ReAct loop is the flexibility layer: the LLM decides the
    combination and order of actions based on what it learns each round.
  * No hard-coded truncation ratios, no static supplements.  If the
    LLM needs sidebar data that ``fetch`` didn't show, it uses ``find``.
  * Same Ollama model as planner (zero extra VRAM).
  * think: false — reasoning happens in the explicit "Thought:" field.
  * Discovered URLs are tracked and included in ``done`` results.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable

import httpx

from . import config as cfg

logger = logging.getLogger("localvision.tools.web.researcher")

# ── System prompt — the "soul" of the research agent ─────────────────

_SYSTEM = """\
你是互联网信息研究助手。你的任务是根据用户目标，通过多轮搜索和网页抓取来收集完整信息。

## 可用动作（每轮只能用一个）

{"tool":"search","query":"搜索词"}
  搜索互联网，返回URL和摘要列表。

{"tool":"fetch","url":"完整URL"}
  快速抓取网页正文（HTTP请求，适合大多数页面）。
  注意：某些网站会拦截自动化请求，返回"robot policy"、"verification"等拦截消息。
  如果fetch返回的是拦截消息而非真实内容，改用render。

{"tool":"render","url":"完整URL"}
  用浏览器完整渲染页面（包括执行JavaScript），然后提取内容。
  比fetch慢，但能绑过反爬拦截、处理JS动态页面。
  当fetch失败或返回拦截消息时使用。

{"tool":"find","url":"完整URL","keyword":"关键词"}
  在网页完整文本中搜索关键词，返回关键词周围的上下文片段。
  适合查找具体数据点：统计数字、License、Star数、特定段落、下载链接等。

{"tool":"download","url":"文件直链URL","save_path":"本地绝对路径（含文件名和扩展名）"}
  下载文件/图片到本地。url必须是文件的直接下载链接（非网页URL）。

{"tool":"done","findings":"Markdown格式的研究结果（精简版）","urls":"主要发现的URL列表(逗号分隔)"}
  结束研究，返回收集到的关键信息。
  注意：findings要**精简**，只包含目标直接需要的信息（如关键数据点、URLs、结论）。
  不要复制粘贴大段原始内容。如果是视频列表，只列出前3-5项即可。

## 每轮输出格式（严格遵守）

Thought: 分析当前已知信息，说明下一步要做什么以及为什么
Action: {"tool":"...","...":"..."}

## 核心原则

1. **信息链思维**：每一步都建立在上一步的结果之上。先搜索找到URL，再抓取获取内容，再从内容中提取关键信息。
2. **fetch → render 递进**：先用fetch（快），如果返回拦截消息或内容不足，改用render（浏览器渲染）。
3. **禁止重复**：绝不重复完全相同的动作。如果一个方法失败，必须换策略。
4. **精准提取**：done的findings只包含目标要求的具体事实和数据。不要复制粘贴原始输出。
5. **完整性**：确保目标要求的所有信息都收集到才调用done。
6. **下载文件时**：先通过fetch/render/find确认文件的**直接下载URL**（通常以.png/.jpg/.pdf等结尾，或包含upload/download路径），再用download。网页URL≠文件URL。save_path必须是完整文件路径（含文件名和扩展名）。
7. **find的关键词选择**：用最能定位目标信息的独特关键词。"""

# ── Dynamic context management ───────────────────────────────────────
# No hard-coded character limits.  The ONLY real constraint is the model's
# context window (num_ctx from config).  Everything is derived from that,
# and LLM calls handle condensation when the window fills up.


def _context_budget() -> int:
    """Usable character budget derived from the model's actual num_ctx.

    Estimate: ~3 chars per token for mixed en/zh, keep 25 % headroom
    for the model's next response.
    """
    return int(cfg.REFINER_NUM_CTX * 3 * 0.75)


def _total_chars(messages: list[dict[str, str]]) -> int:
    return sum(len(m.get("content", "")) for m in messages)


def _condense_text(text: str, goal: str, budget: int) -> str:
    """LLM-driven condensation: extract key facts within *budget* chars.

    Called only when the text actually exceeds the available budget.
    The LLM decides what is important — no hard truncation rules.
    """
    prompt = (
        f"Goal: {goal}\n\n"
        f"The following content is too long for our context window. "
        f"Extract ALL key facts, data, numbers, names, URLs, lists, tables, "
        f"and relevant information.  Remove only navigation chrome, "
        f"boilerplate, ads, and truly redundant repetition.\n\n"
        f"--- Content ---\n{text[:budget * 2]}\n--- End ---\n\n"
        f"Return a condensed version that preserves every important detail."
    )
    try:
        condensed = _call_llm([{"role": "user", "content": prompt}])
        if condensed and len(condensed.strip()) > 30:
            return condensed.strip()
    except Exception:
        pass
    # Last-resort fallback — should rarely happen
    return text[:budget]


# ── Action execution ─────────────────────────────────────────────────

def _execute_action(action: dict[str, Any]) -> str:
    """Execute a research action and return a text result."""
    tool_name = action.get("tool", "")

    if tool_name == "search":
        query = action.get("query", "")
        if not query:
            return "[error] search requires 'query'"
        from .search import searxng_search
        results = searxng_search(query, num_results=8)
        if not results:
            return f"[error] No results for: {query}"
        lines = []
        for r in results:
            lines.append(f"[{r.get('rank','')}] {r.get('title','')}")
            lines.append(f"    URL: {r.get('url','')}")
            snippet = r.get('snippet', '')
            if snippet:
                lines.append(f"    {snippet[:300]}")
        return "\n".join(lines)

    if tool_name == "fetch":
        url = action.get("url", "")
        if not url:
            return "[error] fetch requires 'url'"
        from .fetcher import fetch_url
        from .extractor import extract_content, extract_visible_text

        raw = fetch_url(url)
        html = raw.get("html", "") if raw.get("ok") else ""
        final_url = raw.get("url", url)

        result_text = ""
        title = ""

        # Layer 1: trafilatura — best for clean article content
        if html:
            extracted = extract_content(html, final_url)
            clean = extracted.get("content", "")
            title = extracted.get("title", "")
            if clean and len(clean.strip()) >= 200:
                result_text = f"Title: {title}\n\n{clean}" if title else clean

        # Layer 2: visible text — covers sidebars, metadata, structured pages
        if not result_text or len(result_text.strip()) < 200:
            if html:
                visible = extract_visible_text(html, final_url)
                if visible and len(visible.strip()) >= 100:
                    result_text = visible

        # Layer 3: Playwright rendering — for JS-heavy / dynamic pages
        if not result_text or len(result_text.strip()) < 100:
            try:
                from .renderer import render_page
                rendered = render_page(url)
                if rendered.get("ok") and rendered.get("html"):
                    r_html = rendered["html"]
                    r_extracted = extract_content(r_html, url)
                    r_clean = r_extracted.get("content", "")
                    if r_clean and len(r_clean.strip()) >= 200:
                        result_text = r_clean
                    else:
                        result_text = extract_visible_text(r_html, url)
            except Exception as exc:
                logger.debug("Playwright fallback failed: %s", exc)

        # Final check
        if not result_text or len(result_text.strip()) < 50:
            if not raw.get("ok"):
                return f"[error] {raw.get('error', 'fetch failed')}"
            return ("[error] page returned no extractable content. "
                    "Try: search for alternative sources, or use find "
                    "with a specific keyword on this URL.")

        if _looks_like_blocked(result_text.strip()):
            result_text += (
                "\n\n[Note: page may require authentication or JavaScript. "
                "Try: use render for this URL, or search for alternative sources.]"
            )

        # Append discovered page links (helps LLM find video URLs, etc.)
        if html:
            from .extractor import extract_page_links
            links = extract_page_links(html, final_url)
            if links:
                # Filter to most useful links (with text, skip pure tracking)
                useful = [lk for lk in links
                          if lk["text"] and len(lk["text"]) > 2][:20]
                if useful:
                    link_lines = ["\n\n--- Page Links ---"]
                    for lk in useful:
                        link_lines.append(f"- [{lk['text']}]({lk['url']})")
                    result_text += "\n".join(link_lines)

        return result_text

    if tool_name == "render":
        url = action.get("url", "")
        if not url:
            return "[error] render requires 'url'"
        from .extractor import extract_content, extract_visible_text
        try:
            from .renderer import render_page
            rendered = render_page(url)
            if not rendered.get("ok"):
                return f"[error] render failed: {rendered.get('error', 'unknown')}"
            r_html = rendered.get("html", "")
            if not r_html:
                return "[error] render returned empty HTML"

            # Extract content from rendered page
            extracted = extract_content(r_html, url)
            clean = extracted.get("content", "")
            title = extracted.get("title", "")

            if clean and len(clean.strip()) >= 200:
                return f"Title: {title}\n\n{clean}" if title else clean

            # Fallback to visible text from rendered page
            visible = extract_visible_text(r_html, url)
            if visible and len(visible.strip()) >= 50:
                return visible

            return "[error] render returned page but no extractable content"
        except Exception as exc:
            return f"[error] render failed: {exc}"

    if tool_name == "find":
        url = action.get("url", "")
        keyword = action.get("keyword", "")
        if not url or not keyword:
            return "[error] find requires 'url' and 'keyword'"
        # Search in FULL visible text — covers sidebar, nav, metadata
        from .fetcher import fetch_url
        from .extractor import extract_visible_text, _search_in_text
        raw = fetch_url(url)
        if not raw.get("ok"):
            return f"[error] {raw.get('error', 'fetch failed')}"
        visible = extract_visible_text(raw["html"], raw.get("url", url))
        matches = _search_in_text(visible, keyword, context_chars=250, max_matches=8)
        if not matches:
            return f"[error] keyword '{keyword}' not found on page"
        # Format matches with numbering and position for clarity
        parts = []
        total_len = len(visible)
        for i, m in enumerate(matches, 1):
            pos = int(m.get("position", 0))
            pct = round(100 * pos / total_len) if total_len > 0 else 0
            ctx = m["context"].strip()
            # Remove common navigation noise from start of context
            lines = ctx.split("\n")
            cleaned = []
            for line in lines:
                stripped = line.strip()
                if stripped and len(stripped) > 2:
                    cleaned.append(stripped)
            ctx = "\n".join(cleaned)
            parts.append(f"[Match {i}/{len(matches)}, pos {pct}%]\n{ctx}")
        return "\n\n---\n\n".join(parts)

    if tool_name == "download":
        url = action.get("url", "")
        save_path = action.get("save_path", "")
        if not url or not save_path:
            return "[error] download requires 'url' and 'save_path'"

        # Guard: if save_path is a directory (no extension, or exists as dir),
        # derive a filename from the URL so we don't try to open() a directory.
        import os
        from pathlib import Path as _Path
        sp = _Path(save_path)
        if sp.is_dir() or (not sp.suffix and not sp.name.startswith(".")):
            # Extract filename from URL path
            from urllib.parse import urlparse, unquote
            url_path = urlparse(url).path
            fname = unquote(url_path.split("/")[-1]) if url_path else ""
            if not fname or "." not in fname:
                # Fallback: use a generic name with extension from URL
                ext = ".png" if any(url.lower().endswith(e) for e in
                    (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")) else ".bin"
                fname = f"download{ext}"
            save_path = str(sp / fname)

        from .downloader import download_file, download_image
        is_image = any(url.lower().endswith(ext) for ext in
                       (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico"))
        if is_image:
            result = download_image(url, save_path)
        else:
            result = download_file(url, save_path)
        if not result.get("ok"):
            return f"[error] download failed: {result.get('error', '')}"
        return f"[ok] saved to: {result.get('path', save_path)} ({result.get('size_bytes', '?')} bytes)"

    if tool_name == "done":
        return "__DONE__"

    return f"[error] unknown tool: {tool_name}"


def _looks_like_blocked(text: str) -> bool:
    """Detect pages that returned a block / login / redirect shell
    instead of real content.  Used to append a hint suggesting 'render'.
    """
    lower = text.lower()
    indicators = [
        "you signed in with another tab",
        "reload to refresh your session",
        "enable javascript",
        "please turn javascript on",
        "just a moment",
        "robot policy",
        "security verification",
        "performing security",
        "access denied",
        "please verify you are a human",
        "captcha",
        "cloudflare",
    ]
    return any(ind in lower for ind in indicators)


# ── LLM call with streaming ─────────────────────────────────────────

def _call_llm(
    messages: list[dict[str, str]],
    on_chunk: Callable[[str], None] | None = None,
) -> str:
    """Call Ollama chat API with streaming, return full response text."""
    payload = {
        "model": cfg.REFINER_MODEL,
        "messages": messages,
        "stream": True,
        "think": False,
        "options": {
            "temperature": 0.3,
            "num_predict": 1500,
            "num_ctx": cfg.REFINER_NUM_CTX,
        },
        "keep_alive": "5m",
    }

    parts: list[str] = []
    try:
        with httpx.Client(timeout=cfg.REFINER_TIMEOUT) as client:
            with client.stream(
                "POST", f"{cfg.REFINER_OLLAMA_URL}/api/chat", json=payload,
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
                        parts.append(delta)
                        if on_chunk:
                            try:
                                on_chunk(delta)
                            except Exception:
                                pass  # Never let UI callback errors kill research
                    if data.get("done"):
                        break
        return "".join(parts).strip()
    except Exception as exc:
        logger.error("Researcher LLM call failed: %s", exc)
        return ""


# ── Action parsing ───────────────────────────────────────────────────

_ACTION_RE = re.compile(r"Action:\s*(\{.*\})", re.DOTALL)


def _parse_action(response: str) -> dict[str, Any] | None:
    """Extract the Action JSON from LLM response.

    Handles truncated JSON (common when 'done' findings are too long):
    if the JSON is cut off, attempts to recover by closing strings/braces.
    """
    m = _ACTION_RE.search(response)
    if not m:
        return None
    raw = m.group(1).strip()
    # Handle multi-line JSON — take until the first valid closing brace
    # Try parsing progressively longer substrings
    for end in range(len(raw), 0, -1):
        candidate = raw[:end]
        if candidate.count("{") == candidate.count("}"):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    # Fallback: try the whole thing
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Recovery: truncated JSON from long 'done' findings
    # Try to close open strings and braces to make it parseable
    if '"tool"' in raw and '"done"' in raw:
        # Extract what we can: tool and partial findings
        findings = ""
        urls = ""
        fm = re.search(r'"findings"\s*:\s*"(.*)', raw, re.DOTALL)
        if fm:
            findings = fm.group(1)
            # Remove trailing incomplete escape or quote
            findings = findings.rstrip("\\")
            # Find the last complete sentence (period, newline, etc.)
            for sep in ("\n", "。", ".", "\\n"):
                last = findings.rfind(sep)
                if last > 50:
                    findings = findings[:last + len(sep)]
                    break
            findings = findings.strip('"').strip()
        um = re.search(r'"urls"\s*:\s*"([^"]*)"', raw)
        if um:
            urls = um.group(1)
        if findings:
            result: dict[str, Any] = {"tool": "done", "findings": findings}
            if urls:
                result["urls"] = urls
            return result

    return None


# ── Main research function ───────────────────────────────────────────

def research(
    goal: str,
    *,
    context: str = "",
    save_dir: str = "",
    max_rounds: int = 10,
    on_chunk: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run a multi-round research loop driven by the planner LLM.

    Args:
        goal: What information to gather (natural language).
        context: Additional context (e.g., task description, file paths).
        save_dir: Default directory for file downloads.
        max_rounds: Maximum research rounds before forced termination.
        on_chunk: Streaming callback for real-time UI display.

    Returns:
        {"ok": True, "findings": str, "rounds": int, "elapsed": float,
         "result": str}   ← "result" for {{prev}} compatibility
        or {"ok": False, "error": str}
    """
    t0 = time.time()

    def _emit(text: str) -> None:
        """Safe stream emit — never raises."""
        if on_chunk:
            try:
                on_chunk(text)
            except Exception:
                pass

    # Build initial user message
    user_content = f"研究目标：{goal}"
    if context:
        user_content += f"\n补充上下文：{context}"
    if save_dir:
        user_content += f"\n文件保存目录：{save_dir}"

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": user_content},
    ]

    findings = ""
    discovered_urls: list[str] = []  # Track URLs found during research
    action_history: list[str] = []   # Track action signatures for dedup

    for round_idx in range(1, max_rounds + 1):
        _emit(f"\n--- Round {round_idx} ---\n")

        # Ask LLM for next action
        response = _call_llm(messages, on_chunk=on_chunk)
        if not response:
            _emit("\n[LLM returned empty response, ending research]\n")
            break

        # Parse action
        action = _parse_action(response)
        if not action:
            messages.append({"role": "assistant", "content": response})
            messages.append({"role": "user", "content":
                "[system] Your response did not contain a valid Action JSON. "
                "Please output: Thought: ... Action: {\"tool\":\"...\", ...}"
            })
            _emit("\n[action parse failed, retrying...]\n")
            continue

        tool_name = action.get("tool", "")

        # Track discovered URLs for structured output
        if tool_name == "fetch" and action.get("url"):
            _track_url(discovered_urls, action["url"])
        if tool_name == "download" and action.get("url"):
            _track_url(discovered_urls, action["url"])

        # Check for done
        if tool_name == "done":
            findings = action.get("findings", "")
            # Also grab any URLs the LLM listed
            if action.get("urls"):
                for u in str(action["urls"]).split(","):
                    _track_url(discovered_urls, u.strip())
            _emit(f"\n[research complete after {round_idx} rounds]\n")
            break

        # Anti-repetition: detect identical actions
        action_sig = json.dumps(action, sort_keys=True, ensure_ascii=False)
        if action_sig in action_history:
            _emit(f"\n[duplicate action detected, skipping]\n")
            messages.append({"role": "assistant", "content": response})
            messages.append({"role": "user", "content":
                "[system] You repeated an identical action that was already "
                "executed. This is not productive. You MUST try a different "
                "approach: use a different keyword, a different URL, a different "
                "tool, or call done with the information you have collected so far."
            })
            continue
        action_history.append(action_sig)

        # Execute the action
        _emit(f"\n>> Executing: {tool_name}")
        args_preview = {k: v for k, v in action.items() if k != "tool"}
        if args_preview:
            preview_str = json.dumps(args_preview, ensure_ascii=False)
            if len(preview_str) > 120:
                preview_str = preview_str[:120] + "..."
            _emit(f"({preview_str})")
        _emit("\n")

        action_result = _execute_action(action)

        # Stream the result to TUI (full content, no truncation)
        _emit(f"<< Result ({len(action_result)} chars): "
              f"{action_result[:600]}")
        if len(action_result) > 600:
            _emit("...")
        _emit("\n")

        # ── Dynamic context management ──
        # No hard truncation.  We check whether adding this result would
        # exceed the model's context window.  If yes, we first compress
        # older rounds (LLM-driven), then condense the new result only
        # if the single result itself is larger than the remaining budget.
        budget = _context_budget()
        current_usage = _total_chars(messages)

        # Step 1: if history is already heavy, compress older rounds first
        if current_usage > budget * 0.6 and len(messages) > 6:
            _compress_history(messages, goal)
            current_usage = _total_chars(messages)

        # Step 2: if this single result exceeds the remaining budget,
        # use LLM to condense it (preserving all key facts)
        remaining = max(budget - current_usage, budget // 4)
        if len(action_result) > remaining:
            action_result_for_ctx = _condense_text(
                action_result, goal, remaining)
        else:
            action_result_for_ctx = action_result

        # Add to conversation history with quality check hint
        messages.append({"role": "assistant", "content": response})
        messages.append({"role": "user", "content":
            f"[Round {round_idx} result]\n{action_result_for_ctx}\n\n"
            "[Check] In your next Thought, first assess this result: "
            "Is it relevant to the goal? Is the content coherent and on-topic? "
            "Is anything missing? If the content seems mixed with unrelated "
            "material, plan a corrective action."
        })

    else:
        _emit(f"\n[max rounds ({max_rounds}) reached, assembling findings]\n")
        if not findings:
            messages.append({"role": "user", "content":
                "[system] Maximum rounds reached. You MUST call done now with "
                "whatever findings you have collected so far."
            })
            response = _call_llm(messages, on_chunk=on_chunk)
            action = _parse_action(response)
            if action and action.get("tool") == "done":
                findings = action.get("findings", "")

    elapsed = round(time.time() - t0, 2)

    if not findings:
        findings = _extract_findings_from_history(messages)

    # ── LLM verification of final findings ──
    # Short-context dialogue: check findings against goal, remove off-topic
    # content, ensure completeness.  This catches content mixing issues.
    if findings:
        findings = _verify_findings(goal, findings, _emit)

    if findings:
        # Extract URLs embedded in findings text and add to discovered list.
        # This catches direct download links, API endpoints, etc. that
        # the LLM mentioned in findings but didn't put in the urls field.
        _extract_urls_from_text(findings, discovered_urls)

        # Append discovered URLs to findings for downstream use
        if discovered_urls:
            findings += "\n\n## Discovered URLs\n"
            findings += "\n".join(f"- {u}" for u in discovered_urls)

        # ── Smart URL ordering ──
        # Put direct resource URLs (files, images, APIs) before page URLs.
        # This ensures {{output:N.M.K:url}} picks the most useful URL.
        _reorder_urls_by_usefulness(discovered_urls)

        return {
            "ok": True,
            "findings": findings,
            "urls": discovered_urls,
            "rounds": round_idx if 'round_idx' in dir() else 0,
            "elapsed": elapsed,
            "result": findings,
        }
    return {"ok": False, "error": "Research produced no findings", "result": ""}


def _verify_findings(
    goal: str, findings: str,
    emit_fn: Callable[[str], None] | None = None,
) -> str:
    """LLM verification: check findings against the research goal.

    Uses a focused, short-context LLM call to:
      1. Detect off-topic / mixed content
      2. Remove content from unrelated sources
      3. Ensure all requested information is present

    Returns cleaned findings, or original if already correct.
    """
    def _emit(text: str) -> None:
        if emit_fn:
            try:
                emit_fn(text)
            except Exception:
                pass

    _emit("\n[Verifying findings against research goal...]\n")

    prompt = (
        f"## Task: Verify research output\n\n"
        f"**Research goal**: {goal}\n\n"
        f"**Research findings**:\n{findings[:3000]}\n\n"
        "Carefully check these findings:\n"
        "1. Does EVERY sentence relate to the research goal?\n"
        "2. Web scraping often mixes content from different sections of a "
        "page (e.g., abstracts from DIFFERENT papers, sidebar content, "
        "recommendations, unrelated articles). Look for TOPIC SHIFTS that "
        "indicate mixed-in content from another source.\n"
        "3. Is any critical information for the goal missing?\n\n"
        "IMPORTANT: If you find content that clearly belongs to a DIFFERENT "
        "topic/paper/article than what the goal asks for, you MUST remove it.\n\n"
        "If findings are already clean and correct: return them exactly as-is.\n"
        "If correction needed: return ONLY the cleaned findings "
        "(no explanation, no prefix like 'Here is the corrected version')."
    )

    response = _call_llm(
        [{"role": "user", "content": prompt}],
        on_chunk=emit_fn,
    )

    if response and len(response.strip()) > 30:
        _emit("\n[Findings verified]\n")
        return response.strip()

    _emit("\n[Verification skipped — using original findings]\n")
    return findings


def _track_url(url_list: list[str], url: str) -> None:
    """Add a URL to the tracking list (deduped).

    Handles protocol-relative URLs (//example.com) by prepending https:.
    """
    url = url.strip()
    # Protocol-relative URLs (common on Bilibili, Wikimedia, etc.)
    if url.startswith("//"):
        url = "https:" + url
    if url and url.startswith("http") and url not in url_list:
        url_list.append(url)


_URL_RE = re.compile(
    r"(?:https?:)?//[^\s\)\]\},\"'<>]+", re.ASCII
)


def _extract_urls_from_text(text: str, url_list: list[str]) -> None:
    """Parse all URLs from findings text and add to the tracking list."""
    for m in _URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;:)")
        _track_url(url_list, url)


def _reorder_urls_by_usefulness(urls: list[str]) -> None:
    """Reorder URLs in-place: direct resource links first, page links last.

    A 'direct resource' URL is one that points to an actual file
    (image, PDF, etc.) rather than an HTML page.  This is determined
    by the URL structure — no hard-coded domain list.
    """
    def _score(u: str) -> int:
        """Higher score = more useful as a direct resource."""
        lower = u.lower()
        s = 0
        # URLs with file extensions for common resource types
        from urllib.parse import urlparse
        path = urlparse(lower).path
        if any(path.endswith(ext) for ext in (
                ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
                ".pdf", ".zip", ".tar", ".gz", ".mp4", ".mp3")):
            s += 10
        # URLs containing upload/download/raw/static paths
        if any(kw in lower for kw in (
                "/upload", "/download", "/raw/", "/static/",
                "/files/", "/media/", "/assets/")):
            s += 5
        # Wiki/category/search pages are less useful as direct links
        if "/wiki/" in lower and "/File:" not in u:
            s -= 3
        if "category:" in lower or "search" in lower:
            s -= 5
        return s

    urls.sort(key=_score, reverse=True)


def _compress_history(messages: list[dict[str, str]],
                      goal: str = "") -> None:
    """Compress older conversation rounds using LLM summarization.

    Keeps system prompt, initial goal, and the most recent rounds.
    Older rounds are summarized by the LLM to preserve key facts
    while freeing context window space.
    """
    if len(messages) < 8:
        return

    system = messages[0]
    initial = messages[1]
    # Keep last 4 messages (2 recent rounds)
    recent = messages[-4:]
    middle = messages[2:-4]

    # Collect round contents for LLM summarization
    round_texts = []
    for msg in middle:
        content = msg.get("content", "")
        if msg["role"] == "user" and content.startswith("[Round"):
            round_texts.append(content)
        elif msg["role"] == "assistant" and "Thought:" in content:
            # Keep the LLM's reasoning too
            round_texts.append(f"(LLM reasoning) {content}")

    raw = "\n\n".join(round_texts)

    if not goal:
        goal = initial.get("content", "")

    # Always use LLM to summarize — let it decide what matters
    try:
        prompt = (
            f"Research goal: {goal}\n\n"
            f"Below is the history of earlier research rounds. "
            f"Summarize it, preserving ALL key facts, URLs, numbers, "
            f"data points, and important findings discovered so far. "
            f"Remove only boilerplate and redundant repetitions.\n\n"
            f"{raw}"
        )
        summary_text = _call_llm([{"role": "user", "content": prompt}])
        if not summary_text or len(summary_text.strip()) < 30:
            summary_text = raw  # fallback: keep raw if LLM fails
    except Exception:
        summary_text = raw

    messages.clear()
    messages.append(system)
    messages.append(initial)
    messages.append({"role": "user",
                     "content": f"[Previous rounds summary]\n{summary_text}"})
    messages.extend(recent)


def _extract_findings_from_history(messages: list[dict[str, str]]) -> str:
    """Last resort: extract useful information from conversation history.

    Collects all non-error round results and uses LLM to synthesize them
    into coherent findings.
    """
    parts = []
    for msg in messages:
        if msg["role"] == "user" and "[Round" in msg["content"]:
            content = msg["content"]
            if "[error]" not in content and "__DONE__" not in content:
                lines = content.split("\n")[1:]
                text = "\n".join(lines).strip()
                if len(text) > 30:
                    parts.append(text)

    if not parts:
        return ""

    raw = "\n\n---\n\n".join(parts)

    # Use LLM to synthesize rather than returning raw fragments
    try:
        goal_msg = next((m for m in messages
                         if m["role"] == "user" and not m["content"].startswith("[")),
                        None)
        goal_text = goal_msg["content"] if goal_msg else ""
        prompt = (
            f"Research goal: {goal_text}\n\n"
            f"Below are raw research results collected across multiple rounds. "
            f"Synthesize them into a coherent, complete answer to the goal. "
            f"Preserve all key facts and data.\n\n{raw}"
        )
        synthesized = _call_llm([{"role": "user", "content": prompt}])
        if synthesized and len(synthesized.strip()) > 30:
            return synthesized.strip()
    except Exception:
        pass

    return raw
