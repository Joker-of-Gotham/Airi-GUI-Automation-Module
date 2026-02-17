"""Entry point: python -m tui (from F:\\local-gui directory).

Handles Windows UTF-8 setup, OpenMP DLL conflict fix, and ensures
child processes (vLLM) are cleaned up on exit.
"""
import asyncio
import atexit
import os
import sys
from pathlib import Path

# ── Windows setup ──
if sys.platform == "win32":
    os.system("chcp 65001 >nul 2>&1")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

# Fix OpenMP DLL conflict (Anaconda + PyTorch both ship libiomp5md.dll)
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# Ensure project root is on sys.path
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))


def _cleanup_services() -> None:
    """Best-effort cleanup of child processes at exit."""
    try:
        from tui.app import _svc
        if _svc is not None:
            _svc.cleanup()
    except Exception:
        pass


atexit.register(_cleanup_services)

from tui.app import main  # noqa: E402

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        _cleanup_services()
