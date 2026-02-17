"""Shell command execution tools."""
from __future__ import annotations

import logging
import re
import subprocess
from typing import Any

import src.tools as registry

logger = logging.getLogger("localvision.tools.shell")

_DENY_PATTERNS = (
    r"(^|\s)format(\s|$)", r"(^|\s)diskpart(\s|$)",
    r"(^|\s)del\s+/s(\s|$)", r"(^|\s)rd\s+/s(\s|$)",
    r"(^|\s)rm\s+-rf(\s|$)", r"(^|\s)shutdown(\s|$)",
)


def register_tools() -> None:

    def run_command(command: str, timeout: int = 60,
                    working_directory: str = "",
                    shell: str = "powershell", **_: Any) -> dict:
        """Execute a shell command and return stdout, stderr, exit_code.

        Args:
            command: The command string to execute.
            timeout: Max seconds to wait (default 60).
            working_directory: Working directory for the command (optional).
            shell: 'powershell' (default) or 'cmd'.
        """
        cmd_lower = command.lower().strip()
        for denied in _DENY_PATTERNS:
            if re.search(denied, cmd_lower):
                return {"stdout": "", "stderr": f"Blocked: {denied}", "exit_code": -1}

        cwd = working_directory or None
        if shell == "powershell":
            ps_command = command.replace(" && ", "; ")
            utf8_prefix = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            args = ["powershell", "-NoProfile", "-Command",
                    utf8_prefix + ps_command]
        else:
            args = ["cmd", "/c", command]
        try:
            result = subprocess.run(
                args, capture_output=True, timeout=timeout,
                text=True, encoding="utf-8", errors="replace",
                cwd=cwd,
            )
            return {
                "stdout": result.stdout[:10_000],
                "stderr": result.stderr[:5_000],
                "exit_code": result.returncode,
            }
        except subprocess.TimeoutExpired:
            return {"stdout": "", "stderr": f"Timed out after {timeout}s", "exit_code": -2}
        except Exception as exc:
            return {"stdout": "", "stderr": str(exc), "exit_code": -3}

    def get_env(name: str, **_: Any) -> str:
        """Read the value of an environment variable."""
        import os
        return os.environ.get(name, "")

    def start_process(executable: str, args: list[str] | None = None, **_: Any) -> str:
        """Start a process without waiting for it to finish.

        Handles URI protocols (ms-settings:, mailto:, etc.) via os.startfile.
        If the given path doesn't exist, attempts to locate the executable
        by searching common installation directories and the system PATH.
        """
        import os
        import shutil
        from pathlib import Path

        # URI protocol (ms-settings:about, mailto:, etc.) → use os.startfile
        if ":" in executable and not executable[1:3].startswith(":\\"):
            uri = executable
            if args:
                uri = executable + " ".join(args)
            os.startfile(uri)
            return f"started: {uri}"

        resolved = executable
        p = Path(executable)

        if not p.exists():
            # Strategy 1: try the filename on system PATH
            name = p.name  # e.g. "chrome.exe"
            found = shutil.which(name)

            # Strategy 2: search common Windows install locations
            if not found:
                search_roots = [
                    os.environ.get("ProgramFiles", r"C:\Program Files"),
                    os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                    os.environ.get("LOCALAPPDATA", ""),
                    os.environ.get("APPDATA", ""),
                ]

                def _safe_iterdir(d: Path):
                    """Iterate directory entries, skipping permission errors."""
                    try:
                        return list(d.iterdir())
                    except (PermissionError, OSError):
                        return []

                for root in search_roots:
                    if not root or found:
                        break
                    root_path = Path(root)
                    if not root_path.is_dir():
                        continue
                    for depth1 in _safe_iterdir(root_path):
                        if found:
                            break
                        if not depth1.is_dir():
                            continue
                        candidate = depth1 / name
                        if candidate.exists():
                            found = str(candidate)
                            break
                        for depth2 in _safe_iterdir(depth1):
                            if found:
                                break
                            if not depth2.is_dir():
                                continue
                            candidate = depth2 / name
                            if candidate.exists():
                                found = str(candidate)
                                break
                            for depth3 in _safe_iterdir(depth2):
                                if not depth3.is_dir():
                                    continue
                                candidate = depth3 / name
                                if candidate.exists():
                                    found = str(candidate)
                                    break

            if found:
                resolved = found

        cmd = [resolved] + (args or [])
        subprocess.Popen(cmd, shell=False)
        return f"started: {resolved}"

    def open_with_default(path: str, **_: Any) -> str:
        """Open a file or URL with the system default application.

        If the path looks like a local file that doesn't exist, creates an
        empty file (with parent directories) before opening, so startfile
        doesn't crash on missing files.
        """
        import os
        from pathlib import Path
        p = Path(path)
        # If it's a local path (not URL) and doesn't exist, create it
        if not path.startswith(("http://", "https://", "www.")):
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.touch()
        os.startfile(str(p.resolve()))
        return f"opened: {path}"

    registry.register("run_command", run_command)
    registry.register("start_process", start_process)
    registry.register("open_with_default", open_with_default)
    registry.register("get_env", get_env)
