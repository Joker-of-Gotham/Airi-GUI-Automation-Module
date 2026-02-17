"""Window management tools."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import time
from typing import Any

import src.tools as registry


def register_tools() -> None:

    def focus_window(pid: int = 0, title_contains: str = "", maximize: bool = True, **_: Any) -> str:
        """Bring a window to foreground by PID or title substring."""
        results: list = []

        def _enum_cb(hwnd, _lp):
            if not ctypes.windll.user32.IsWindowVisible(hwnd):
                return True
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            win_title = buf.value
            if pid:
                win_pid = ctypes.wintypes.DWORD()
                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
                if win_pid.value == pid:
                    results.append(hwnd)
                    return False
            elif title_contains and title_contains.lower() in win_title.lower():
                results.append(hwnd)
                return False
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        ctypes.windll.user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)

        if not results:
            return "window not found"

        hwnd = results[0]
        user32 = ctypes.windll.user32
        SW_RESTORE, SW_MAXIMIZE = 9, 3
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
        our_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != our_tid:
            attached = bool(user32.AttachThreadInput(our_tid, fg_tid, True))
        user32.SetForegroundWindow(hwnd)
        if attached:
            user32.AttachThreadInput(our_tid, fg_tid, False)
        time.sleep(0.05)
        if user32.GetForegroundWindow() != hwnd:
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            user32.SetForegroundWindow(hwnd)
        if maximize:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
            user32.SetForegroundWindow(hwnd)
            return f"focused+maximized (hwnd={hwnd})"
        return f"focused (hwnd={hwnd})"

    def list_windows(**_: Any) -> list[dict]:
        """List all visible windows."""
        windows: list[dict] = []

        def _enum_cb(hwnd, _lp):
            if not ctypes.windll.user32.IsWindowVisible(hwnd):
                return True
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            pid_val = ctypes.wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            proc_name = ""
            try:
                import psutil
                proc_name = psutil.Process(pid_val.value).name()
            except Exception:
                pass
            windows.append({"title": buf.value, "pid": pid_val.value, "process_name": proc_name})
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        ctypes.windll.user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        return windows

    def get_foreground_window(**_: Any) -> dict:
        """Get info about the currently focused window."""
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return {"title": "", "pid": 0}
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = ctypes.wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return {"title": buf.value, "pid": pid.value}

    registry.register("focus_window", focus_window)
    registry.register("list_windows", list_windows)
    registry.register("get_foreground_window", get_foreground_window)
