"""Rich-based TUI rendering — three-level plan display + execution progress.

All display logic lives here — the app module only deals with control flow.
"""
from __future__ import annotations

import json
import time
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text
from rich.theme import Theme
from rich.tree import Tree

# ── Custom theme ──

THEME = Theme({
    "info": "cyan",
    "success": "bold green",
    "warning": "bold yellow",
    "error": "bold red",
    "dim": "dim",
    "think": "dim italic",
    "phase": "bold magenta",
    "step.id": "bold cyan",
    "step.skill": "magenta",
    "step.desc": "white",
    "action.tool": "bold yellow",
    "action.args": "dim",
})


class Renderer:
    """Stateless renderer — each method prints one visual block."""

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console(theme=THEME, force_terminal=True)
        self._step_start_time: float = 0.0
        self._thinking_active: bool = False
        self._think_line_chars: int = 0  # chars on the current display line
        self._stream_buf: str = ""        # line-buffer for refine_stream

    # ── Thinking stream ──

    def think_start(self, label: str = "Thinking") -> None:
        """Begin a thinking display block."""
        self._thinking_active = True
        self._think_line_chars = 0
        self.console.print(f"  [think]{label}: ", end="")

    def think_chunk(self, text: str) -> None:
        """Append a streaming chunk of thinking text (no length limit)."""
        if not self._thinking_active:
            return
        # Replace newlines with spaces for inline display; wrap at ~100 chars
        display = text.replace("\n", " ")
        for ch in display:
            if self._think_line_chars >= 100:
                self.console.print()
                self.console.print("          ", end="")  # indent continuation
                self._think_line_chars = 0
            self.console.print(f"[think]{escape(ch)}[/]", end="", highlight=False)
            self._think_line_chars += 1

    def think_end(self) -> None:
        """End the thinking display block."""
        if self._thinking_active:
            self.console.print()  # newline
            self._thinking_active = False

    # ── Banner ──

    def banner(self, planner_model: str, vlm_model: str = "",
               tools_count: int = 0, ollama_ok: bool = False) -> None:
        o_status = "[success]online[/]" if ollama_ok else "[warning]offline[/]"
        grid = Table.grid(padding=(0, 2))
        grid.add_column(justify="right", style="dim")
        grid.add_column()
        grid.add_row("Planner", f"{planner_model}  ({o_status})")
        grid.add_row("Tools", f"{tools_count} registered")

        self.console.print()
        self.console.print(Panel(
            grid,
            title="[bold cyan]LocalVision GUI Agent[/]",
            border_style="cyan",
            padding=(1, 3),
        ))
        self.console.print(
            "  [dim]Type /help for commands, /plan or /auto to start.\n"
            "  Tab=auto-complete  Alt+Enter=newline  Ctrl+C=cancel input[/]\n"
        )

    # ── Help ──

    def help(self) -> None:
        tbl = Table(show_header=False, box=None, padding=(0, 2))
        tbl.add_column(style="bold cyan", min_width=28)
        tbl.add_column(style="dim")
        tbl.add_row("/plan <task>", "Normalize + plan (Phase>Step>Action), review before execute")
        tbl.add_row("/execute", "Execute the stored plan from /plan")
        tbl.add_row("/auto <task>", "Full auto: plan + execute without confirmation")
        tbl.add_row("", "")
        tbl.add_row("/tools", "List all registered tools")
        tbl.add_row("/call <tool> <json>", "Call a tool directly")
        tbl.add_row("/health", "Check LLM connectivity")
        tbl.add_row("/clear", "Clear screen")
        tbl.add_row("/quit  /exit  Ctrl+C", "Exit")
        self.console.print(Panel(tbl, title="[bold]Commands[/]", border_style="dim", padding=(1, 2)))

    # ── Tools list ──

    def tools_list(self, tools_info: list[dict]) -> None:
        tbl = Table(title=f"Tools ({len(tools_info)})", border_style="dim",
                    title_style="bold", padding=(0, 1))
        tbl.add_column("Name", style="cyan", min_width=22)
        tbl.add_column("Description", style="dim")
        for t in tools_info:
            tbl.add_row(t["name"], t["doc"])
        self.console.print(tbl)

    # ── Health ──

    def health(self, ollama_ok: bool, ollama_url: str) -> None:
        o_icon = "[success]OK[/]" if ollama_ok else "[error]FAIL[/]"
        self.console.print(f"  {o_icon}  Ollama (planner)  {escape(ollama_url)}")

    # ── Tool direct call ──

    def tool_result(self, tool_name: str, result: Any) -> None:
        r = str(result)
        if len(r) > 500:
            r = r[:500] + "..."
        self.console.print(f"  [cyan]{escape(tool_name)}[/] -> {escape(r)}")

    # ── Task lifecycle ──

    def task_header(self, instruction: str) -> None:
        self.console.print()
        self.console.print(Rule(style="dim"))

    def phase_normalizing(self) -> None:
        self.console.print("  [info]...[/] Normalizing instruction")

    def phase_normalized(self, goal: str, task_spec: dict | None = None) -> None:
        self.console.print(f"  [success]OK[/] Goal: {escape(goal)}")
        if task_spec:
            artifacts = task_spec.get("artifacts") or []
            if artifacts:
                parts = []
                for a in artifacts:
                    tag = a.get("type", "?")
                    name = a.get("suggested_name") or a.get("final_path") or a.get("search_query") or a.get("artifact_id", "")
                    parts.append(f"{tag}:{name}")
                self.console.print(f"    [dim]Artifacts: {escape(', '.join(parts))}[/]")

    def phase_planning(self) -> None:
        self.console.print("  [info]...[/] Generating three-level plan")

    def phase_planned(self, phases: list[dict]) -> None:
        """Render three-level plan: Phase → Step → Action as a tree."""
        total_actions = sum(
            len(s.get("actions", []))
            for p in phases for s in p.get("steps", [])
        )
        total_steps = sum(len(p.get("steps", [])) for p in phases)
        self.console.print(
            f"  [success]OK[/] Plan: {len(phases)} phases, {total_steps} steps, {total_actions} actions"
        )
        self.console.print()

        tree = Tree("[bold]Plan[/]", guide_style="dim")
        for pi, phase in enumerate(phases):
            title = phase.get("title", f"Phase {pi+1}")
            phase_branch = tree.add(f"[phase]Phase {pi+1}: {escape(title)}[/]")

            for si, step in enumerate(phase.get("steps", [])):
                step_title = step.get("title", f"Step {pi+1}.{si+1}")
                step_branch = phase_branch.add(
                    f"[step.id]{pi+1}.{si+1}[/] {escape(step_title)}"
                )

                for ai, action in enumerate(step.get("actions", [])):
                    tool = action.get("tool", "?")
                    desc = action.get("desc", "")
                    args = action.get("args") or {}

                    args_str = ""
                    if args:
                        args_short = {}
                        for k, v in args.items():
                            sv = str(v)
                            args_short[k] = sv if len(sv) <= 60 else sv[:57] + "..."
                        args_str = f" [action.args]{escape(json.dumps(args_short, ensure_ascii=False))}[/]"

                    step_branch.add(
                        f"[action.tool]{escape(tool)}[/]{args_str}"
                        + (f"\n[dim]{escape(desc)}[/]" if desc and desc != tool else "")
                    )

        self.console.print(Panel(tree, border_style="dim", padding=(1, 2)))

    def plan_stored_hint(self) -> None:
        self.console.print("  [dim]Plan stored. Use /execute to run.[/]\n")

    def no_plan_stored(self) -> None:
        self.console.print("  [warning]No plan stored. Use /plan <task> first.[/]")

    def confirm_execute(self) -> bool:
        try:
            ans = self.console.input("  Execute? [bold]\\[Y/n][/] ").strip().lower()
            return ans in ("", "y", "yes")
        except (EOFError, KeyboardInterrupt):
            self.console.print()
            return False

    # ── Execution progress ──

    def phase_executing(self) -> None:
        self.console.print()

    def exec_phase_start(self, title: str, index: int) -> None:
        self.console.print(f"\n  [phase]>>> Phase {index+1}: {escape(title)}[/]")

    def exec_phase_skipped(self, detail: str, index: int, title: str) -> None:
        self.console.print(
            f"\n  [warning]>>> Phase {index+1}: {escape(title)}[/]  "
            f"[dim]SKIPPED (prior phase failed)[/]")

    def exec_step_start(self, step_id: str, title: str) -> None:
        self._step_start_time = time.time()
        self.console.print(f"  [info]>>[/]  [step.id]{escape(step_id)}[/] {escape(title)}")

    def exec_action_start(self, action_id: str, tool: str, args: dict, desc: str) -> None:
        args_brief = ""
        if args:
            items = []
            for k, v in args.items():
                sv = str(v)
                items.append(f"{k}={sv if len(sv) <= 50 else sv[:47] + '...'}")
            args_brief = f"({', '.join(items)})"
        self.console.print(
            f"       [action.tool]{escape(tool)}[/][dim]{escape(args_brief)}[/]"
        )

    def exec_action_done(self, action_id: str) -> None:
        self.flush_stream()
        self.console.print(f"       [success]OK[/]  {escape(action_id)}")

    def exec_action_failed(self, action_id: str, error: str) -> None:
        self.flush_stream()
        self.console.print(f"       [error]FAIL[/]  {escape(action_id)}: {escape(error[:100])}")

    def exec_action_retry(self, action_id: str, attempt: int) -> None:
        self.console.print(f"       [warning]RETRY[/]  {escape(action_id)} #{attempt}")

    def exec_action_output(self, data: dict) -> None:
        """Show action result summary — output preview, URL alias, path."""
        aid = data.get("action_id", "?")
        preview = data.get("output_preview", "")
        url = data.get("url", "")
        path = data.get("path", "")
        # Truncate preview for display
        if preview and len(preview) > 120:
            preview = preview[:117] + "..."
        if preview:
            self.console.print(
                f"         [dim]output:[/] {escape(preview)}")
        if url:
            self.console.print(
                f"         [dim]:url  =[/] [link]{escape(url)}[/link]")
        if path:
            self.console.print(
                f"         [dim]:path =[/] {escape(path)}")

    def exec_template_resolve(self, detail: str) -> None:
        """Show template resolution for debugging."""
        self.console.print(f"         [dim]{escape(detail[:150])}[/]")

    def exec_verify_start(self, detail: str) -> None:
        """Show that LLM verification is starting."""
        self.flush_stream()
        self.console.print(
            f"         [bold cyan]>> Verify:[/] {escape(detail[:120])}")

    def exec_verify_stream(self, chunk: str) -> None:
        """Stream LLM verification output, line-buffered."""
        if not chunk:
            return
        self._stream_buf += chunk
        while "\n" in self._stream_buf:
            line, self._stream_buf = self._stream_buf.split("\n", 1)
            line = line.strip()
            if line:
                self.console.print(
                    f"            [dim cyan]{escape(line[:150])}[/]")
        if len(self._stream_buf) > 200:
            partial = self._stream_buf.strip()
            if partial:
                self.console.print(
                    f"            [dim cyan]{escape(partial[:150])}[/]")
            self._stream_buf = ""

    def exec_verify_done(self, detail: str, data: dict) -> None:
        """Show verification result."""
        self.flush_stream()
        status = data.get("status", "")
        if status == "pass":
            self.console.print(
                "         [bold green]<< Verified OK[/]")
        elif status == "corrected":
            self.console.print(
                f"         [bold yellow]<< Corrected by LLM[/] ({escape(detail[:80])})")
        else:
            self.console.print(
                f"         [dim]{escape(detail[:100])}[/]")

    def exec_refine_stream(self, chunk: str) -> None:
        """Show LLM/research streaming output, line-buffered for readability.

        Buffers incoming chunks until a newline is found.  Complete lines are
        printed immediately; partial lines stay in the buffer until more data
        arrives or the buffer exceeds a visual threshold (for real-time feel).
        """
        if not chunk:
            return
        self._stream_buf += chunk

        # Flush complete lines
        while "\n" in self._stream_buf:
            line, self._stream_buf = self._stream_buf.split("\n", 1)
            line = line.strip()
            if line:
                self.console.print(f"         [dim italic]{escape(line)}[/]")

        # For long buffered content without newlines, flush for real-time feel
        if len(self._stream_buf) > 200:
            partial = self._stream_buf.strip()
            if partial:
                self.console.print(f"         [dim italic]{escape(partial)}[/]")
            self._stream_buf = ""

    def flush_stream(self) -> None:
        """Flush any remaining refine_stream buffer (call at action end)."""
        if self._stream_buf.strip():
            self.console.print(
                f"         [dim italic]{escape(self._stream_buf.strip())}[/]")
        self._stream_buf = ""

    def exec_step_done(self, step_id: str) -> None:
        elapsed = round(time.time() - self._step_start_time, 2)
        self.console.print(f"  [success]OK[/]  [step.id]{escape(step_id)}[/] done [dim]({elapsed}s)[/]")

    def exec_step_failed(self, step_id: str) -> None:
        self.console.print(f"  [error]FAIL[/]  [step.id]{escape(step_id)}[/] failed")

    # ── Diagnosis ──

    def diagnosis(self, text: str) -> None:
        self.console.print(f"  [warning]![/]  Diagnosis: {escape(text[:150])}")

    # ── Task result ──

    def task_result(self, ok: bool, completed: int, total: int, elapsed: float) -> None:
        if ok:
            style, icon = "success", "OK"
            msg = f"Task completed: {completed}/{total} actions ({elapsed}s)"
        else:
            style, icon = "error", "FAIL"
            msg = f"Task incomplete: {completed}/{total} actions ({elapsed}s)"
        self.console.print()
        self.console.print(Panel(
            f"  [{style}]{icon}[/] {msg}",
            border_style=style.split()[0] if " " in style else style,
            padding=(0, 2),
        ))
        self.console.print()

    def cancelled(self) -> None:
        self.console.print("  [dim]Cancelled.[/]\n")

    # ── Generic ──

    def error(self, msg: str) -> None:
        self.console.print(f"  [error]Error:[/] {escape(msg)}")

    def info(self, msg: str) -> None:
        self.console.print(f"  [info]{escape(msg)}[/]")

    def goodbye(self) -> None:
        self.console.print("\n  [dim]Goodbye.[/]\n")

    # ── Event dispatcher (used as executor callback) ──

    def on_event(self, event_type: str, detail: str, data: Any = None) -> None:
        """Route executor events to the appropriate render method."""
        d = data if isinstance(data, dict) else {}

        if event_type == "normalizing":
            self.phase_normalizing()
        elif event_type == "normalized":
            self.phase_normalized(detail, data if isinstance(data, dict) else None)
        elif event_type == "planning":
            self.phase_planning()
        elif event_type == "planned":
            if isinstance(data, list):
                self.phase_planned(data)
        elif event_type == "phase_start":
            self.exec_phase_start(d.get("title", detail), d.get("phase_index", 0))
        elif event_type == "phase_skipped":
            self.exec_phase_skipped(detail, d.get("phase_index", 0),
                                    d.get("title", detail))
        elif event_type == "step_start":
            self.exec_step_start(d.get("step_id", "?"), d.get("title", detail))
        elif event_type == "step_done":
            self.exec_step_done(d.get("step_id", "?"))
        elif event_type == "step_failed":
            self.exec_step_failed(d.get("step_id", "?"))
        elif event_type == "action_start":
            self.exec_action_start(
                d.get("action_id", "?"), d.get("tool", "?"),
                d.get("args", {}), d.get("desc", detail))
        elif event_type == "action_done":
            self.exec_action_done(d.get("action_id", "?"))
        elif event_type == "action_failed":
            self.exec_action_failed(d.get("action_id", "?"), d.get("error", detail))
        elif event_type == "action_retry":
            self.exec_action_retry(d.get("action_id", "?"), d.get("attempt", 0))
        elif event_type == "action_output":
            self.exec_action_output(d)
        elif event_type == "template_resolve":
            self.exec_template_resolve(detail)
        elif event_type == "verify_start":
            self.exec_verify_start(detail)
        elif event_type == "verify_stream":
            self.exec_verify_stream(detail)
        elif event_type == "verify_done":
            self.exec_verify_done(detail, d)
        elif event_type == "refine_stream":
            self.exec_refine_stream(detail)
        elif event_type == "exec_info":
            self.console.print(f"         [dim]>> {escape(detail[:120])}[/]")
        elif event_type == "diagnosis":
            self.diagnosis(detail)
        elif event_type == "task_done":
            self.task_result(
                d.get("ok", False), d.get("completed", 0),
                d.get("total", 0), d.get("elapsed", 0))
