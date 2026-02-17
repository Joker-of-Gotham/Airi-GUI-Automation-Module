"""TUI Application — interactive task execution terminal.

Two modes:
  /plan <task>   → staged: normalize + plan, then /execute
  /auto <task>   → automatic: plan + execute in one shot

Ollama is auto-started and verified before the interactive loop begins.

Usage:
    cd F:\\local-gui
    python -m tui
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from rich.console import Console

from src.config import get_settings
from src.llm import OllamaClient
from src.planner import Planner
from src.services import ServiceManager
from src.executor import Executor
import src.tools as tools

from tui.render import Renderer, THEME
from tui.input import create_session, get_prompt_text

logger = logging.getLogger("localvision.tui")

# ── Session state ──
_session: dict[str, Any] = {
    "instruction": "",
    "task_spec": None,
    "plan": None,       # Three-level plan (list of phase dicts)
}

# Global reference for cleanup
_svc: ServiceManager | None = None


async def main() -> None:
    """Entry point — start services, initialize, run interactive loop."""
    global _svc

    # ── Setup ──
    console = Console(theme=THEME, force_terminal=True)
    renderer = Renderer(console)
    settings = get_settings()

    logging.basicConfig(level=logging.WARNING, format="%(name)s %(message)s")
    logging.getLogger("localvision.executor").setLevel(logging.WARNING)
    logging.getLogger("localvision.tools").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Suppress verbose third-party library logs that spam the console
    for noisy in ("trafilatura", "trafilatura.xml", "trafilatura.core",
                  "trafilatura.utils", "trafilatura.readability_lxml",
                  "courlan", "htmldate", "justext"):
        logging.getLogger(noisy).setLevel(logging.ERROR)

    # Register tools
    tools.register_all()
    tools_count = len(tools.list_tools())

    # ────────────────────────────────────────────
    # Service auto-start & verification
    # ────────────────────────────────────────────
    svc = ServiceManager(settings)
    _svc = svc

    console.print()
    console.print("  [bold]Initializing services...[/]\n")

    # 1) Ollama
    ollama_ok = await _boot_ollama(console, svc, settings)

    console.print()

    # ── Init LLM client ──
    ollama = OllamaClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout=settings.ollama_timeout,
        keep_alive=settings.ollama_keep_alive,
    )

    planner = Planner(ollama, desktop_path=settings.desktop_path,
                      username=settings.username)

    # Banner
    renderer.banner(settings.ollama_model, "",
                    tools_count, ollama_ok)

    # ── Interactive loop (prompt_toolkit) ──
    session = create_session()
    prompt = get_prompt_text()

    try:
        while True:
            try:
                line = await session.prompt_async(prompt)
            except EOFError:
                renderer.goodbye()
                break
            except KeyboardInterrupt:
                continue  # Ctrl+C cancels current input, not exit

            line = line.strip()
            if not line:
                continue

            if line.startswith("/"):
                await _handle_command(line, console, renderer, planner,
                                      ollama, settings, svc)
                continue

            renderer.info("Use /plan <task> or /auto <task>. Type /help for commands.")
    finally:
        svc.cleanup()


# ════════════════════════════════════════════════════
# Service boot helpers
# ════════════════════════════════════════════════════

async def _boot_ollama(console: Console, svc: ServiceManager, settings: Any) -> bool:
    """Ensure Ollama is running and the planner model is available."""
    with console.status("  [info]Checking Ollama...[/]", spinner="dots"):
        ok = await svc.ensure_ollama(
            on_status=lambda msg: console.print(f"    [dim]{msg}[/]")
        )

    if not ok:
        console.print("  [error]FAIL[/]  Ollama not available")
        console.print("         Install from https://ollama.com or run: ollama serve")
        return False

    console.print(f"  [success]OK[/]    Ollama running")

    # Check planner model
    model = settings.ollama_model
    model_ok = await svc.check_ollama_model(model)
    if model_ok:
        console.print(f"  [success]OK[/]    Planner model: {model}")
    else:
        console.print(f"  [warning]WARN[/]  Model '{model}' not found in Ollama")
        console.print(f"          Run: ollama pull {model}")
        return False
    return True


# ════════════════════════════════════════════════════
# Command dispatch
# ════════════════════════════════════════════════════

async def _handle_command(line: str, console: Console, renderer: Renderer,
                          planner: Planner,
                          ollama: OllamaClient,
                          settings: Any, svc: ServiceManager | None = None) -> None:
    parts = line.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else ""

    if cmd in ("/help", "/?"):
        renderer.help()

    elif cmd == "/tools":
        renderer.tools_list(tools.list_tools())

    elif cmd == "/health":
        o_ok = await ollama.health()
        renderer.health(o_ok, settings.ollama_base_url)

    elif cmd == "/clear":
        console.clear()

    elif cmd in ("/quit", "/exit"):
        renderer.goodbye()
        raise SystemExit(0)

    elif cmd == "/call":
        await _handle_call(arg, renderer)

    elif cmd == "/plan":
        if not arg:
            renderer.error("Usage: /plan <task description>")
            return
        await _run_plan(arg, renderer, planner)

    elif cmd == "/execute":
        if _session["plan"] is None:
            renderer.no_plan_stored()
            return
        await _run_execute(renderer, planner, settings)

    elif cmd == "/auto":
        if not arg:
            renderer.error("Usage: /auto <task description>")
            return
        await _run_auto(arg, renderer, planner, settings)

    else:
        renderer.error(f"Unknown command: {cmd}  (try /help)")


async def _handle_call(arg: str, renderer: Renderer) -> None:
    """Direct tool call: /call <tool_name> <json_args>"""
    parts = arg.split(maxsplit=1)
    if not parts:
        renderer.error("Usage: /call <tool> [json_args]")
        return
    tool_name = parts[0]
    kwargs: dict[str, Any] = {}
    if len(parts) > 1:
        try:
            kwargs = json.loads(parts[1])
        except json.JSONDecodeError as e:
            renderer.error(f"Invalid JSON: {e}")
            return
    result = tools.call(tool_name, **kwargs)
    renderer.tool_result(tool_name, result)


# ════════════════════════════════════════════════════
# Mode 1: Staged — /plan + /execute
# ════════════════════════════════════════════════════

async def _run_plan(instruction: str, renderer: Renderer,
                    planner: Planner) -> None:
    """Normalize + plan, store result for later /execute."""
    global _session
    renderer.task_header(instruction)

    def _on_think_norm(chunk: str) -> None:
        if not renderer._thinking_active:
            renderer.think_start("Normalizing")
        renderer.think_chunk(chunk)

    renderer.phase_normalizing()
    try:
        task_spec = await planner.normalize(instruction, on_thinking=_on_think_norm)
        renderer.think_end()
        renderer.phase_normalized(task_spec.get("goal", ""), task_spec)
    except Exception as exc:
        renderer.think_end()
        renderer.error(f"Normalize failed: {exc}")
        return

    def _on_think_plan(chunk: str) -> None:
        if not renderer._thinking_active:
            renderer.think_start("Planning")
        renderer.think_chunk(chunk)

    renderer.phase_planning()
    try:
        phases = await planner.plan(task_spec, on_thinking=_on_think_plan)
        renderer.think_end()
        renderer.phase_planned(phases)
    except Exception as exc:
        renderer.think_end()
        renderer.error(f"Plan failed: {exc}")
        return

    if not phases:
        renderer.error("Empty plan generated")
        return

    _session["instruction"] = instruction
    _session["task_spec"] = task_spec
    _session["plan"] = phases
    renderer.plan_stored_hint()


async def _run_execute(renderer: Renderer, planner: Planner,
                       settings: Any) -> None:
    """Execute the stored plan from /plan."""
    instruction = _session["instruction"]
    phases = _session["plan"]

    renderer.task_header(instruction)

    if not renderer.confirm_execute():
        renderer.cancelled()
        return

    renderer.phase_executing()

    executor = Executor(
        planner=planner,
        on_event=lambda etype, detail, data=None: renderer.on_event(etype, detail, data),
    )
    try:
        await executor.execute_plan(instruction, phases)
    except KeyboardInterrupt:
        renderer.cancelled()
    except Exception as exc:
        renderer.error(f"Execution failed: {exc}")

    _session["plan"] = None


# ════════════════════════════════════════════════════
# Mode 2: Auto — /auto (plan + execute, no confirmation)
# ════════════════════════════════════════════════════

async def _run_auto(instruction: str, renderer: Renderer,
                    planner: Planner,
                    settings: Any) -> None:
    """Full auto: normalize -> plan -> execute without confirmation."""
    renderer.task_header(instruction)

    def _on_think_norm(chunk: str) -> None:
        if not renderer._thinking_active:
            renderer.think_start("Normalizing")
        renderer.think_chunk(chunk)

    renderer.phase_normalizing()
    try:
        task_spec = await planner.normalize(instruction, on_thinking=_on_think_norm)
        renderer.think_end()
        renderer.phase_normalized(task_spec.get("goal", ""), task_spec)
    except Exception as exc:
        renderer.think_end()
        renderer.error(f"Normalize failed: {exc}")
        return

    def _on_think_plan(chunk: str) -> None:
        if not renderer._thinking_active:
            renderer.think_start("Planning")
        renderer.think_chunk(chunk)

    renderer.phase_planning()
    try:
        phases = await planner.plan(task_spec, on_thinking=_on_think_plan)
        renderer.think_end()
        renderer.phase_planned(phases)
    except Exception as exc:
        renderer.error(f"Plan failed: {exc}")
        return

    if not phases:
        renderer.error("Empty plan generated")
        return

    renderer.phase_executing()

    executor = Executor(
        planner=planner,
        on_event=lambda etype, detail, data=None: renderer.on_event(etype, detail, data),
    )
    try:
        await executor.execute_plan(instruction, phases)
    except KeyboardInterrupt:
        renderer.cancelled()
    except Exception as exc:
        renderer.error(f"Execution failed: {exc}")
