"""Execution Loop — three-level plan (Phase → Step → Action).

Iterates through phases/steps/actions, dispatching each action to:
  - Direct tool call (fs.*, shell.*, os.*, browser.*, hotkey.*, clipboard.*, office.*)

Supports inter-action data flow via template references:
  {{prev}}           — output of the immediately preceding action
  {{output:N.M.K}}   — output of phase N, step M, action K
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json as _json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx as _httpx
from PIL import Image

import src.tools as tools

logger = logging.getLogger("localvision.executor")

# Template pattern: {{prev}} or {{output:1.2.1}}
_TEMPLATE_RE = re.compile(r"\{\{(prev|output:\d+\.\d+\.\d+(?::\w+)?)\}\}")

# ── Tool dispatch map: skill name → registered tool function name ──
SKILL_MAP: dict[str, str] = {
    # Filesystem
    "fs.write_file": "write_file",
    "fs.read_file": "read_file",
    "fs.ensure_dir": "ensure_dir",
    "fs.list_dir": "list_dir",
    "fs.file_exists": "file_exists",
    "fs.move_file": "move_file",
    "fs.copy_file": "copy_file",
    # Shell / process
    "shell.run_command": "run_command",
    "shell.get_env": "get_env",
    "os.open_with_default": "open_with_default",
    "os.start_process": "start_process",
    "os.get_env": "get_env",
    # Keyboard / clipboard (high-level wrappers)
    "hotkey.send": "send_hotkey",
    "clipboard.paste": "paste_text",
    # Office — create
    "office.create_docx": "create_docx",
    "office.create_xlsx": "create_xlsx",
    "office.create_pptx": "create_pptx",
    # Office — read / modify
    "office.read_xlsx": "read_xlsx",
    "office.modify_xlsx": "modify_xlsx",
    "office.read_docx": "read_docx",
    # Office — PDF export
    "office.docx_to_pdf": "docx_to_pdf",
    "office.xlsx_to_pdf": "xlsx_to_pdf",
    "office.pptx_to_pdf": "pptx_to_pdf",
    # Web tools
    "web.search": "web_search",
    "web.fetch_content": "web_fetch_content",
    "web.download_file": "web_download_file",
    "web.download_image": "web_download_image",
    "web.screenshot": "web_screenshot",
    "web.find_in_page": "web_find_in_page",
    "web.batch_fetch": "web_batch_fetch",
    "web.search_and_extract": "web_search_and_extract",
    "web.research": "web_research",
    # Screen / window
    "screen.capture": "capture_screen",
    "screen.info": "get_screen_info",
    "window.focus": "focus_window",
    "window.list": "list_windows",
    "window.foreground": "get_foreground_window",
}

# Tools whose outputs are "transparent" — they only return confirmation
# messages (e.g. "ensured: ...", "opened: ...") and should NOT overwrite
# _last_output, so that {{prev}} still points to the last data-producing action.
_TRANSPARENT_TOOLS: set[str] = {
    "fs.ensure_dir",
    "fs.file_exists",
    "os.open_with_default",
    "os.start_process",
    "hotkey.send",
    "clipboard.paste",
}

# Tools whose outputs benefit from LLM verification/correction.
# These produce substantial content that downstream steps depend on.
_VERIFY_TOOLS: set[str] = {
    "web.research",
    "web.fetch_content",
    "web.find_in_page",
    "web.batch_fetch",
    "web.search_and_extract",
}

class Executor:
    """Execute a three-level plan with real-time event callbacks."""

    def __init__(self, planner: Any,
                 max_retries: int = 2,
                 on_event: Callable[[str, str, Any], None] | None = None) -> None:
        self.planner = planner
        self.max_retries = max_retries
        self.on_event = on_event
        # Inter-action data flow
        self._action_outputs: dict[str, str] = {}   # action_id → output text
        self._last_output: str = ""                  # most recent action output
        # Window context for browser/hotkey focusing
        self._window_hint: str = ""   # Title substring to locate the target window
        # Task goal — injected into web tools for LLM refinement
        self._task_goal: str = ""
        # Browser URL tracking
        self._current_browser_url: str = ""
        self._last_pasted_text: str = ""
        # Chrome DevTools (CDP) — if enabled, sync real browser URL
        self._cdp_port: int | None = None
        self._cdp_profile_dir: str = ""

    # ── LLM output verification / correction ─────────────────────────────

    def _sync_llm_verify(self, prompt: str, emit_fn: Callable | None) -> str:
        """Synchronous Ollama call for output verification (runs in thread).

        Uses short context and low token budget for fast turnaround.
        """
        from src.tools.web import config as web_cfg

        payload = {
            "model": web_cfg.REFINER_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "think": False,
            "options": {"temperature": 0.2, "num_predict": 800, "num_ctx": 4096},
            "keep_alive": "5m",
        }

        parts: list[str] = []
        try:
            with _httpx.Client(timeout=60) as client:
                with client.stream(
                    "POST",
                    f"{web_cfg.REFINER_OLLAMA_URL}/api/chat",
                    json=payload,
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line.strip():
                            continue
                        try:
                            data = _json.loads(line)
                        except _json.JSONDecodeError:
                            continue
                        delta = data.get("message", {}).get("content", "")
                        if delta:
                            parts.append(delta)
                            if emit_fn:
                                try:
                                    emit_fn(delta)
                                except Exception:
                                    pass
                        if data.get("done"):
                            break
            return "".join(parts).strip()
        except Exception as exc:
            logger.warning("Verify LLM call failed: %s", exc)
            return ""


    # _llm_decide_action removed — superseded by _llm_web_decide (web-guided)
    # _step_verify_by_result removed — superseded by _llm_web_decide (web-guided)

    async def _verify_output(self, tool: str, desc: str, output: str,
                              events: list) -> str:
        """LLM-powered output verification and correction.

        Short-context dialogue that checks:
          1. Is the output relevant to the task goal?
          2. Is the content coherent (no mixed/corrupted content)?
          3. Does it contain what the action was supposed to produce?

        Returns original output if verified, or corrected version if issues
        are detected.  The process is streamed to TUI via verify_* events.
        """
        if not self._task_goal or tool not in _VERIFY_TOOLS:
            return output
        if not output or len(output) < 100:
            return output

        self._emit(events, "verify_start",
                   f"Verifying output from {tool} ({len(output)} chars)...")

        excerpt = output[:2500]
        prompt = (
            f"## Output Verification\n\n"
            f"**Task goal**: {self._task_goal}\n"
            f"**Action**: {desc}\n"
            f"**Tool**: {tool}\n\n"
            f"--- Tool output ---\n{excerpt}\n--- End ---\n\n"
            f"Check this output:\n"
            f"1. Is it relevant to the task goal above?\n"
            f"2. Is the content coherent? (not mixed with unrelated content "
            f"from other pages/articles)\n"
            f"3. Does it contain what the action was supposed to produce?\n\n"
            f"If the output is correct and useful: respond with exactly PASS\n"
            f"If correction is needed: respond with ONLY the corrected/cleaned "
            f"content (no explanation, no prefix, no markdown fence)."
        )

        def _emit_v(chunk: str) -> None:
            self._emit(events, "verify_stream", chunk)

        response = await asyncio.to_thread(
            self._sync_llm_verify, prompt, _emit_v)

        if not response:
            self._emit(events, "verify_done", "skipped (LLM unavailable)",
                       data={"status": "skip"})
            return output

        first_line = response.split("\n")[0].strip().upper()
        if first_line == "PASS" or first_line.startswith("PASS"):
            self._emit(events, "verify_done", "output verified OK",
                       data={"status": "pass"})
            return output

        self._emit(events, "verify_done",
                   f"content corrected ({len(response)} chars)",
                   data={"status": "corrected"})
        return response

    # ── Window readiness ──

    async def _ensure_window_ready(self, timeout: float = 8.0) -> bool:
        """Maximize target window, bring to foreground, and wait until UI is stable.

        Three-phase approach:
          1. Poll until the target window appears (by title substring).
          2. Maximize + bring to foreground; verify it's the foreground window.
          3. Screenshot stability check — compare centre-crop hashes to confirm
             the UI has finished rendering / animating.

        Returns True if the window was found and stabilised.
        """
        hint = self._window_hint
        if not hint:
            # No hint — best effort: just wait
            await asyncio.sleep(2.0)
            return True

        # ── Phase 1: poll for window to appear ──
        deadline = time.time() + timeout
        found = False
        while time.time() < deadline:
            result = tools.call("focus_window", title_contains=hint, maximize=True)
            if "not found" not in str(result).lower():
                found = True
                break
            await asyncio.sleep(0.8)

        if not found:
            logger.warning("Window '%s' not found within %.1fs", hint, timeout)
            await asyncio.sleep(2.0)
            return False

        # ── Phase 2: verify foreground ──
        await asyncio.sleep(0.6)
        fg = tools.call("get_foreground_window")
        fg_title = fg.get("title", "") if isinstance(fg, dict) else ""
        if hint.lower() not in fg_title.lower():
            # Retry once
            tools.call("focus_window", title_contains=hint, maximize=True)
            await asyncio.sleep(0.6)

        # ── Phase 3: screenshot stability ──
        prev_hash = self._center_hash()
        for check in range(4):
            await asyncio.sleep(0.8)
            curr_hash = self._center_hash()
            if curr_hash and prev_hash and curr_hash == prev_hash:
                logger.info("Window '%s' UI stable after %d checks", hint, check + 1)
                return True
            prev_hash = curr_hash

        # Best effort — window is focused even if screenshots keep changing
        logger.info("Window '%s' focused (stability timeout)", hint)
        await asyncio.sleep(0.5)
        return True

    @staticmethod
    def _center_hash() -> str:
        """Quick perceptual hash of the centre 60 % of the screen.

        Ignores taskbar, clock, and screen-edge cursors so that only real
        content changes are detected.
        """
        try:
            raw_b64 = tools.call("capture_screen")
            if not raw_b64 or isinstance(raw_b64, dict):
                return ""
            raw = base64.b64decode(raw_b64)
            img = Image.open(io.BytesIO(raw))
            w, h = img.size
            mx, my = w // 5, h // 5
            centre = img.crop((mx, my, w - mx, h - my))
            thumb = centre.resize((48, 48), Image.LANCZOS).convert("L")
            return hashlib.md5(thumb.tobytes()).hexdigest()
        except Exception:
            return ""

    # ── Chrome DevTools (CDP) helpers ───────────────────────────────────

    @staticmethod
    def _pick_free_port() -> int:
        """Pick an available localhost TCP port for CDP."""
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    @staticmethod
    def _cdp_wait_ready_sync(port: int, timeout_s: float = 6.0) -> bool:
        """Wait until Chrome CDP endpoint responds."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                with _httpx.Client(timeout=1.5) as client:
                    resp = client.get(f"http://127.0.0.1:{port}/json/version")
                    if resp.status_code == 200:
                        return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    @staticmethod
    def _cdp_pick_url_from_targets(
        targets: list[dict[str, Any]],
        *,
        current_url: str = "",
        expected_url: str = "",
    ) -> str:
        """Pick the most relevant page URL from CDP targets.

        Uses root-domain matching (e.g. search.bilibili.com matches
        www.bilibili.com) so subdomain navigations are not missed.
        Prefers the most-recently-created tab that differs from current_url.
        """
        def _root(u: str) -> str:
            try:
                from urllib.parse import urlparse
                host = (urlparse(u).netloc or "").lower()
                parts = host.split(".")
                return ".".join(parts[-2:]) if len(parts) >= 2 else host
            except Exception:
                return ""

        pages = [
            t for t in (targets or [])
            if isinstance(t, dict) and t.get("type") == "page"
            and isinstance(t.get("url"), str)
            and t["url"].startswith(("http://", "https://"))
            and not t["url"].startswith(("chrome-extension://", "devtools://"))
        ]
        if not pages:
            return ""

        # Prefer a tab whose URL differs from current (new navigation / new tab)
        cur_root = _root(current_url)
        changed = [t for t in pages if t["url"] != current_url]
        same_site = [t for t in changed if _root(t["url"]) == cur_root] if cur_root else []
        if same_site:
            return same_site[-1]["url"]
        if changed:
            return changed[-1]["url"]
        return pages[-1].get("url", "")

    @staticmethod
    def _cdp_pick_url_sync(port: int, current_url: str, expected_url: str) -> str:
        """Sync: query CDP targets and pick a URL."""
        try:
            with _httpx.Client(timeout=2.0) as client:
                resp = client.get(f"http://127.0.0.1:{port}/json/list")
                resp.raise_for_status()
                data = resp.json()
            targets = data if isinstance(data, list) else []
        except Exception:
            targets = []
        return Executor._cdp_pick_url_from_targets(
            targets, current_url=current_url, expected_url=expected_url
        )

    async def _refresh_browser_url_from_cdp(
        self,
        events: list,
        *,
        expected_url: str = "",
        emit: bool = True,
    ) -> str:
        """Best-effort: sync ``_current_browser_url`` from the real browser."""
        if not self._cdp_port:
            return self._current_browser_url
        picked = await asyncio.to_thread(
            self._cdp_pick_url_sync,
            int(self._cdp_port),
            self._current_browser_url,
            expected_url,
        )
        if picked and picked != self._current_browser_url:
            if emit:
                self._emit(events, "exec_info",
                           f"URL同步: {self._current_browser_url[:60]} -> {picked[:60]}")
            self._current_browser_url = picked
        return self._current_browser_url

    async def _wait_for_url_change_from_cdp(
        self,
        prev_url: str,
        events: list,
        *,
        timeout_s: float = 10.0,
    ) -> str:
        """Wait until CDP-reported URL changes from ``prev_url``."""
        if not self._cdp_port:
            return self._current_browser_url
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            await self._refresh_browser_url_from_cdp(
                events, emit=False
            )
            if self._current_browser_url and self._current_browser_url != prev_url:
                self._emit(events, "exec_info",
                           f"URL更新: {self._current_browser_url[:80]}")
                return self._current_browser_url
            await asyncio.sleep(0.6)
        return self._current_browser_url

    def _update_window_hint(self, tool: str, args: dict) -> None:
        """Extract a window-title hint after a window-launching tool."""
        if tool == "os.open_with_default":
            path = args.get("path", "")
            if path and not path.startswith(("http://", "https://", "www.")):
                self._window_hint = Path(path).name   # e.g. "notes.md"
        elif tool == "os.start_process":
            exe = args.get("executable", "")
            if exe:
                self._window_hint = Path(exe).stem     # e.g. "notepad"
        elif tool == "browser.open_url":
            # Best-effort: most plans explicitly say "open Chrome".
            # A stable window hint greatly improves reliability for subsequent
            # clipboard/hotkey actions that must target the browser.
            import os
            self._window_hint = os.getenv("BROWSER_WINDOW_HINT", "Chrome")

    # ── Template resolution ──

    @staticmethod
    def _extract_output(result: Any) -> str:
        """Extract a human-readable output string from a tool result."""
        if isinstance(result, dict):
            # shell.run_command → {"stdout": "...", "stderr": "...", "exit_code": 0}
            if "stdout" in result:
                stdout = result["stdout"].strip()
                stderr = result.get("stderr", "").strip()
                exit_code = result.get("exit_code", 0)
                # Include stderr/exit_code when command failed
                if exit_code != 0 and stderr:
                    return f"{stdout}\n[exit_code={exit_code}] {stderr}".strip()
                return stdout
            if "result" in result:
                val = result["result"]
                if isinstance(val, dict) and "stdout" in val:
                    return val["stdout"].strip()
                return str(val)
            if "error" in result:
                return result.get("error", "")
        if isinstance(result, (list, tuple)):
            return str(result)
        return str(result) if result is not None else ""

    def _resolve_templates(self, value: Any) -> Any:
        """Recursively resolve {{prev}}, {{output:N.M.K}}, and
        {{output:N.M.K:url}} / {{output:N.M.K:path}} references in args."""
        if isinstance(value, str):
            def _replace(m: re.Match) -> str:
                ref = m.group(1)
                if ref == "prev":
                    return self._last_output
                if ref.startswith("output:"):
                    tail = ref[7:]  # "1.2.1" or "1.2.1:url"
                    if ":" in tail:
                        action_id, field = tail.rsplit(":", 1)
                    else:
                        action_id, field = tail, ""
                    raw = self._action_outputs.get(action_id, "")
                    if not raw:
                        return m.group(0)
                    if not field:
                        return raw
                    return self._extract_field(raw, field)
                return m.group(0)
            return _TEMPLATE_RE.sub(_replace, value)
        if isinstance(value, dict):
            return {k: self._resolve_templates(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_templates(item) for item in value]
        return value

    @staticmethod
    def _extract_field(text: str, field: str) -> str:
        """Extract a named sub-field from an action output string.

        Supported fields:
          url  — first http(s) URL in the text
          path — first Windows/Unix file path in the text
        Falls back to the full text if extraction fails.
        """
        if field == "url":
            m = re.search(r'https?://[^\s<>")\]]+', text)
            if m:
                return m.group(0).rstrip(".,;:)")
        elif field == "path":
            m = re.search(r'[A-Za-z]:[\\\/][^\s<>"]+|/[^\s<>"]+', text)
            if m:
                return m.group(0).rstrip(".,;:)")
        return text

    def _emit(self, events: list, event_type: str, detail: str, data: Any = None) -> None:
        event = {"type": event_type, "detail": detail, "time": time.time()}
        if data is not None:
            event["data"] = data
        events.append(event)
        if self.on_event:
            self.on_event(event_type, detail, data)

    async def run(self, instruction: str) -> dict[str, Any]:
        """Full pipeline: normalize → plan → execute."""
        events: list[dict] = []
        self._emit(events, "normalizing", instruction)
        task_spec = await self.planner.normalize(instruction)
        self._emit(events, "normalized", task_spec.get("goal", ""), data=task_spec)

        self._emit(events, "planning", "")
        phases = await self.planner.plan(task_spec)
        total_actions = sum(
            len(a) for p in phases for s in p.get("steps", []) for a in [s.get("actions", [])]
        )
        self._emit(events, "planned", f"{len(phases)} phases, {total_actions} actions", data=phases)

        result = await self.execute_plan(instruction, phases, events, task_spec)
        result["task_spec"] = task_spec
        return result

    async def execute_plan(self, instruction: str, phases: list[dict],
                           events: list[dict] | None = None,
                           task_spec: dict | None = None) -> dict[str, Any]:
        """Execute a three-level plan: phases → steps → actions."""
        if events is None:
            events = []
        t0 = time.time()
        completed_actions: list[dict] = []
        total_actions = 0
        failed_action: dict | None = None
        # Reset inter-action context
        self._action_outputs.clear()
        self._last_output = ""
        # Capture task goal for LLM-guided web refinement
        self._task_goal = (
            (task_spec.get("goal", "") if task_spec else "")
            or instruction
        )

        # Track which steps succeeded — used for dependency-aware skipping
        _step_ok_map: dict[str, bool] = {}
        _any_prior_phase_failed = False  # Track cross-phase failures

        for pi, phase in enumerate(phases):
            phase_title = phase.get("title", f"Phase {pi + 1}")
            self._emit(events, "phase_start", phase_title,
                       data={"phase_index": pi, "title": phase_title})

            # ── Cross-phase dependency check ──
            # If a prior phase failed AND this phase has template-dependent
            # actions, skip it — the preconditions are not met.
            phase_has_deps = False
            if _any_prior_phase_failed:
                for _s in phase.get("steps", []):
                    for _a in _s.get("actions", []):
                        _ra = str(_a.get("args", {}))
                        if "{{output:" in _ra or "{{prev}}" in _ra:
                            phase_has_deps = True
                            break
                    if phase_has_deps:
                        break

            if _any_prior_phase_failed and phase_has_deps:
                self._emit(events, "phase_skipped",
                           f"Phase {pi+1} skipped (prior phase failed, "
                           f"dependencies unmet)",
                           data={"phase_index": pi, "title": phase_title})
                # Mark all steps in this phase as failed
                for _si, _s in enumerate(phase.get("steps", [])):
                    _sid = f"{pi+1}.{_si+1}"
                    _step_ok_map[_sid] = False
                    for _ai, _act in enumerate(_s.get("actions", [])):
                        total_actions += 1
                continue

            phase_failed = False  # Once a phase has a critical failure, skip rest

            for si, step in enumerate(phase.get("steps", [])):
                step_title = step.get("title", f"Step {pi+1}.{si+1}")
                step_id = f"{pi+1}.{si+1}"

                # --- Dependency-aware skip (within phase) ---
                # If any previous step in this phase failed, skip.
                if phase_failed:
                    self._emit(events, "step_skipped",
                               f"{step_id}: skipped (previous step failed)",
                               data={"step_id": step_id})
                    _step_ok_map[step_id] = False
                    continue

                self._emit(events, "step_start", f"{step_id}: {step_title}",
                           data={"phase_index": pi, "step_index": si,
                                 "step_id": step_id, "title": step_title})

                actions = step.get("actions", [])
                step_ok = True

                for ai, action in enumerate(actions):
                    total_actions += 1
                    tool = action.get("tool", "")
                    raw_args = action.get("args") or {}
                    desc = action.get("desc", "")
                    action_id = f"{step_id}.{ai+1}"

                    # Resolve {{prev}} and {{output:N.M.K}} templates
                    args = self._resolve_templates(raw_args)

                    # Log template resolutions for observability
                    if isinstance(raw_args, dict):
                        for k, v in raw_args.items():
                            if isinstance(v, str) and "{{" in v:
                                resolved = args.get(k, v) if isinstance(args, dict) else v
                                rv_preview = str(resolved)[:120]
                                self._emit(events, "template_resolve",
                                           f"{action_id}.{k}: {v} -> {rv_preview}")

                    self._emit(events, "action_start", f"{action_id}: {desc}",
                               data={"action_id": action_id, "tool": tool,
                                     "args": args, "desc": desc})

                    success = False
                    error_msg = ""
                    action_result: Any = None
                    for attempt in range(self.max_retries + 1):
                        try:
                            action_result = await self._execute_action(tool, args, desc, events)
                            if action_result.get("ok", True):
                                success = True
                                self._emit(events, "action_done", f"{action_id}: ok",
                                           data={"action_id": action_id})
                                break
                            else:
                                error_msg = action_result.get("error", "unknown")
                        except Exception as exc:
                            error_msg = str(exc)

                        if attempt < self.max_retries:
                            self._emit(events, "action_retry", f"{action_id}: retry {attempt + 2}",
                                       data={"action_id": action_id, "attempt": attempt + 2})
                            await asyncio.sleep(1)

                    if success:
                        # Store output for {{prev}} / {{output:N.M.K}}
                        raw_result = action_result if isinstance(action_result, dict) else {}
                        inner = raw_result.get("result", raw_result) if raw_result else ""
                        out_str = self._extract_output(inner)

                        # ── LLM verification / correction ──
                        # For content-producing tools, verify the output
                        # against the task goal using a short LLM dialogue.
                        if (tool in _VERIFY_TOOLS
                                and isinstance(out_str, str)
                                and len(out_str) > 100):
                            out_str = await self._verify_output(
                                tool, desc, out_str, events)

                        self._action_outputs[action_id] = out_str

                        # Store auxiliary aliases for {{output:N.M.K:url}} etc.
                        r = inner if isinstance(inner, dict) else raw_result

                        # :url — from explicit urls list (already sorted by
                        # usefulness: direct resource links first, page URLs
                        # last), or from primary output if it IS a URL.
                        url_alias = ""
                        urls = r.get("urls") if isinstance(r, dict) else None
                        if urls and isinstance(urls, list) and urls:
                            url_alias = str(urls[0])
                            # Also store all URLs for indexed access
                            for ui, u in enumerate(urls):
                                self._action_outputs[
                                    f"{action_id}:url{ui}"] = str(u)
                        elif (isinstance(out_str, str)
                              and out_str.startswith(("http://", "https://"))
                              and len(out_str) < 2048
                              and "\n" not in out_str):
                            url_alias = out_str
                        if url_alias:
                            self._action_outputs[f"{action_id}:url"] = url_alias

                        # :path — from explicit path field
                        path_val = r.get("path") if isinstance(r, dict) else None
                        if path_val:
                            self._action_outputs[f"{action_id}:path"] = str(path_val)

                        # Emit detailed result summary for observability
                        summary_parts = []
                        preview = out_str[:200] if isinstance(out_str, str) else str(out_str)[:200]
                        if preview:
                            summary_parts.append(f"output({len(out_str)}ch): {preview}")
                        if url_alias:
                            summary_parts.append(f":url = {url_alias}")
                        if path_val:
                            summary_parts.append(f":path = {path_val}")
                        if summary_parts:
                            self._emit(events, "action_output",
                                       f"{action_id}: {' | '.join(summary_parts)}",
                                       data={"action_id": action_id,
                                             "output_preview": preview,
                                             "url": url_alias,
                                             "path": str(path_val) if path_val else ""})

                        # Only update _last_output for data-producing tools.
                        if tool not in _TRANSPARENT_TOOLS:
                            self._last_output = out_str
                        completed_actions.append({
                            "action_id": action_id, "tool": tool, "desc": desc, "status": "done"
                        })
                    else:
                        failed_action = action
                        step_ok = False
                        self._emit(events, "action_failed", f"{action_id}: {error_msg}",
                                   data={"action_id": action_id, "error": error_msg})

                        # Diagnose and potentially replan
                        try:
                            screenshot_b64 = tools.call("capture_screen") or ""
                            diagnosis = await self.planner.diagnose(
                                action, [e["detail"] for e in events[-5:]], screenshot_b64)
                            self._emit(events, "diagnosis", diagnosis.get("diagnosis", ""),
                                       data=diagnosis)
                        except Exception as exc:
                            self._emit(events, "diagnosis", f"diagnosis failed: {exc}")
                        break  # Stop this step's actions on failure

                _step_ok_map[step_id] = step_ok
                # Emit step completion
                if step_ok:
                    self._emit(events, "step_done", f"{step_id}: ok",
                               data={"step_id": step_id})
                else:
                    self._emit(events, "step_failed", f"{step_id}: failed",
                               data={"step_id": step_id})
                    phase_failed = True  # mark so subsequent steps in this phase are skipped

            # Propagate phase failure to cross-phase tracker
            if phase_failed:
                _any_prior_phase_failed = True

        elapsed_total = round(time.time() - t0, 2)
        ok = len(completed_actions) == total_actions and total_actions > 0
        self._emit(events, "task_done",
                   f"{len(completed_actions)}/{total_actions} actions",
                   data={"completed": len(completed_actions), "total": total_actions,
                         "elapsed": elapsed_total, "ok": ok})

        return {"ok": ok, "completed": len(completed_actions), "total": total_actions,
                "elapsed": elapsed_total, "events": events}

    async def _execute_action(self, tool: str, args: dict, desc: str,
                              events: list) -> dict[str, Any]:
        """Execute a single action by dispatching to the appropriate tool."""
        # Direct tool dispatch
        if tool in SKILL_MAP:
            tool_name = SKILL_MAP[tool]
            call_args = dict(args)

            # Inject LLM refiner context for web tools — enables query-aware
            # content filtering with streaming output during extraction.
            if tool.startswith("web.") and self._task_goal:
                call_args["_query_context"] = self._task_goal
                call_args["_on_refine_chunk"] = (
                    lambda chunk: self._emit(events, "refine_stream", chunk)
                )

            # tools.call() does smart arg mapping via inspect.signature
            result = await asyncio.to_thread(tools.call, tool_name, **call_args)
            if isinstance(result, dict) and result.get("error") and not result.get("ok"):
                return result
            # shell.run_command returns {"stdout","stderr","exit_code"} —
            # treat non-zero exit as failure so executor can retry/diagnose
            if (isinstance(result, dict) and "exit_code" in result
                    and result["exit_code"] != 0):
                stderr = result.get("stderr", "").strip()
                stdout = result.get("stdout", "").strip()
                detail = stderr or stdout or "command failed"
                return {"ok": False, "error": detail, "result": result}
            # Window-launching tools: track hint + full readiness wait
            if tool in ("os.open_with_default", "os.start_process"):
                self._update_window_hint(tool, args)
                self._emit(events, "window_wait",
                           f"Waiting for window '{self._window_hint}' to appear and stabilise...")
                await self._ensure_window_ready(timeout=10.0)
            return {"ok": True, "result": result}

        # Browser URL
        if tool == "browser.open_url":
            url = (args.get("url") or args.get("link")
                   or args.get("address") or args.get("href")
                   or args.get("uri") or "")
            if not url:
                return {"ok": False, "error": "no url"}
            # Accept browser-internal protocols directly
            _BROWSER_PROTOCOLS = ("http://", "https://", "about:", "chrome:",
                                  "edge:", "file://")
            # Guard: if the resolved value is clearly not a URL (e.g. a
            # markdown blob from web.research), try to extract the first
            # http(s) URL from the text instead of failing.
            if not url.startswith(_BROWSER_PROTOCOLS) or len(url) > 2048:
                import re as _re
                found = _re.search(r'https?://[^\s<>"\)]+', url)
                if found:
                    url = found.group(0).rstrip(".,;:)")
                else:
                    return {"ok": False,
                            "error": f"Resolved value is not a valid URL (len={len(url)}). "
                                     "Use web.search to get a URL, not web.research."}
            # Prefer launching Chrome with CDP enabled so we can sync the real
            # browser URL (no hardcoded URL patterns; no clipboard hacks).
            launched_cdp = False
            try:
                if not self._cdp_port:
                    import os as _os2
                    port = self._pick_free_port()
                    # Persistent profile so login/cookies survive across runs
                    profile_dir = _os2.path.join(
                        _os2.path.dirname(_os2.path.dirname(_os2.path.abspath(__file__))),
                        "var", "chrome-profile")
                    _os2.makedirs(profile_dir, exist_ok=True)
                    chrome_args = [
                        f"--remote-debugging-port={port}",
                        f"--user-data-dir={profile_dir}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-popup-blocking",
                        "--new-window",
                        url,
                    ]
                    tools.call("start_process", executable="chrome.exe", args=chrome_args)
                    # Wait for CDP endpoint to come up
                    ready = await asyncio.to_thread(self._cdp_wait_ready_sync, port, 6.0)
                    if ready:
                        self._cdp_port = int(port)
                        self._cdp_profile_dir = profile_dir
                        launched_cdp = True
            except Exception as exc:
                logger.debug("CDP Chrome launch failed: %s", exc)
                self._cdp_port = None
                self._cdp_profile_dir = ""
                launched_cdp = False

            if not launched_cdp:
                # Fallback: open in system default browser
                import os as _os
                _os.startfile(url)

            # Update window hint (enables reliable focusing for subsequent steps)
            self._update_window_hint(tool, args)
            self._current_browser_url = url

            # Wait until browser window is focused & stable
            await self._ensure_window_ready(timeout=12.0)

            # Best-effort: sync URL from real browser (CDP)
            if self._cdp_port:
                await self._refresh_browser_url_from_cdp(events, expected_url=url)

            return {"ok": True, "result": f"opened: {url}"}

        # Hotkey — dispatch via SKILL_MAP; add window_title hint
        if tool == "hotkey.send":
            if self._window_hint:
                args.setdefault("window_title", self._window_hint)
            mapped = tools._smart_map("send_hotkey", args)
            try:
                result = tools.call("send_hotkey", **mapped)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            await asyncio.sleep(0.8)
            keys_val = mapped.get("keys", "")
            if str(keys_val).upper() in ("ENTER", "RETURN") and self._last_pasted_text:
                self._last_pasted_text = ""
                if self._cdp_port:
                    await asyncio.sleep(3)
                    await self._refresh_browser_url_from_cdp(events)
            return {"ok": True, "result": result}

        # Clipboard paste — dispatch via SKILL_MAP; add window_title hint
        if tool == "clipboard.paste":
            if self._window_hint:
                args.setdefault("window_title", self._window_hint)
            mapped = tools._smart_map("paste_text", args)
            text = mapped.get("text", "")
            if text:
                self._last_pasted_text = text
            try:
                result = tools.call("paste_text", **mapped)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            await asyncio.sleep(0.5)
            return {"ok": True, "result": result}

        return {"ok": False, "error": f"Unknown tool: {tool}"}

