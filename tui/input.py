"""TUI Input — prompt_toolkit-based input with auto-complete, multi-line, paste.

Features:
  - Command auto-completion (Tab): /plan, /auto, /execute, /tools, etc.
  - Multi-line input: Shift+Enter or paste inserts newlines; Enter submits
  - Paste detection: multi-line clipboard content is pasted correctly
  - History: Up/Down arrow navigates previous inputs
  - Ctrl+C: cancel current input, Ctrl+D: exit
"""
from __future__ import annotations

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.formatted_text import HTML


# ── Command completer ──

_COMMANDS = [
    ("/plan", "Normalize + plan a task (Phase>Step>Action)"),
    ("/auto", "Full auto: plan + execute without confirmation"),
    ("/execute", "Execute the stored plan from /plan"),
    ("/tools", "List all registered tools"),
    ("/call", "Call a tool directly: /call <tool> <json>"),
    ("/health", "Check LLM connectivity"),
    ("/clear", "Clear the terminal screen"),
    ("/help", "Show available commands"),
    ("/quit", "Exit the application"),
    ("/exit", "Exit the application"),
]


class CommandCompleter(Completer):
    """Auto-complete slash commands."""

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor.lstrip()

        # Only complete at the start of input for slash commands
        if not text or (text.startswith("/") and " " not in text):
            word = text
            for cmd, desc in _COMMANDS:
                if cmd.startswith(word):
                    yield Completion(
                        cmd,
                        start_position=-len(word),
                        display=cmd,
                        display_meta=desc,
                    )


# ── Key bindings ──

def _create_bindings() -> KeyBindings:
    """Create key bindings: Enter=submit, Shift+Enter=newline."""
    kb = KeyBindings()

    @kb.add(Keys.Enter)
    def _submit(event):
        """Submit on Enter (but allow multi-line if buffer has explicit newlines from paste)."""
        buf = event.current_buffer
        # If text ends with a backslash, treat as line continuation
        if buf.text.rstrip().endswith("\\"):
            buf.insert_text("\n")
        else:
            buf.validate_and_handle()

    @kb.add(Keys.Escape, Keys.Enter)  # Alt+Enter
    def _newline_alt(event):
        event.current_buffer.insert_text("\n")

    return kb


# ── Session factory ──

def create_session() -> PromptSession:
    """Create a configured PromptSession for the TUI."""
    return PromptSession(
        completer=CommandCompleter(),
        history=InMemoryHistory(),
        key_bindings=_create_bindings(),
        multiline=False,  # We handle newlines via key bindings
        enable_history_search=True,
        mouse_support=False,
        complete_while_typing=True,
    )


def get_prompt_text() -> HTML:
    """Return the styled prompt."""
    return HTML("<ansicyan><b>&gt; </b></ansicyan>")
