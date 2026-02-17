"""Mouse and keyboard input tools.

DPI-aware coordinate mapping from 0-1000 normalized space
to physical screen pixels. Uses clipboard paste for reliable CJK input.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import time
from typing import Any

import src.tools as registry

logger = logging.getLogger("localvision.tools.input")

# DPI awareness — must run before any screen queries
try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

_MOUSE_MOVE_DURATION = max(0.12, float(os.getenv("MOUSE_MOVE_DURATION_S", "0.20")))
_SCREEN_SIZE: tuple[int, int] | None = None


def _screen_wh() -> tuple[int, int]:
    global _SCREEN_SIZE
    if _SCREEN_SIZE is None:
        _SCREEN_SIZE = _detect_screen_size()
        logger.info("Screen resolution: %dx%d", *_SCREEN_SIZE)
    return _SCREEN_SIZE


def _detect_screen_size() -> tuple[int, int]:
    try:
        user32 = ctypes.windll.user32
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if sw > 0 and sh > 0:
            return sw, sh
    except Exception:
        pass
    try:
        import mss
        with mss.mss() as sct:
            mon = sct.monitors[1]
            return mon["width"], mon["height"]
    except Exception:
        pass
    return 1920, 1080


def _parse_box(box_str: str) -> tuple[int, int]:
    if box_str is None:
        raise ValueError("Cannot parse coordinates: None")
    clean = re.sub(r"<\|box_\w+\|>", "", str(box_str)).strip()
    match = re.search(r"\((\d+),\s*(\d+)\)", clean)
    if match:
        x, y = int(match.group(1)), int(match.group(2))
        if 0 <= x <= 1000 and 0 <= y <= 1000:
            return x, y
        raise ValueError(f"Coordinates out of range: ({x},{y})")
    raise ValueError(f"Cannot parse coordinates: {box_str!r}")


def _to_screen(x: int, y: int) -> tuple[int, int]:
    sw, sh = _screen_wh()
    rx, ry = int(x * sw / 1000), int(y * sh / 1000)
    return max(0, min(sw - 1, rx)), max(0, min(sh - 1, ry))


def _send_unicode_chars(text: str) -> None:
    """Send Unicode characters directly via Win32 SendInput.

    This bypasses IME entirely — each character is sent as a
    KEYEVENTF_UNICODE event, which Windows delivers as WM_CHAR.
    Works for CJK, emoji, and any Unicode character.
    """
    import ctypes.wintypes

    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    INPUT_KEYBOARD = 1

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.wintypes.WORD),
            ("wScan", ctypes.wintypes.WORD),
            ("dwFlags", ctypes.wintypes.DWORD),
            ("time", ctypes.wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUT(ctypes.Structure):
        class _INPUT(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]
        _fields_ = [
            ("type", ctypes.wintypes.DWORD),
            ("_input", _INPUT),
        ]

    send_input = ctypes.windll.user32.SendInput
    send_input.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
    send_input.restype = ctypes.c_uint

    for char in text:
        code = ord(char)
        # Key down
        inp_down = INPUT()
        inp_down.type = INPUT_KEYBOARD
        inp_down._input.ki.wVk = 0
        inp_down._input.ki.wScan = code
        inp_down._input.ki.dwFlags = KEYEVENTF_UNICODE
        inp_down._input.ki.time = 0
        inp_down._input.ki.dwExtraInfo = None
        # Key up
        inp_up = INPUT()
        inp_up.type = INPUT_KEYBOARD
        inp_up._input.ki.wVk = 0
        inp_up._input.ki.wScan = code
        inp_up._input.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        inp_up._input.ki.time = 0
        inp_up._input.ki.dwExtraInfo = None

        arr = (INPUT * 2)(inp_down, inp_up)
        send_input(2, arr, ctypes.sizeof(INPUT))
        time.sleep(0.01)


def _set_clipboard(text: str) -> None:
    """Set clipboard content using Win32 API (supports Unicode/CJK).

    Tries multiple methods for reliability:
      1. ctypes Win32 API with proper 64-bit declarations
      2. PowerShell Set-Clipboard (reliable fallback)
    """
    # ── Method 1: ctypes Win32 API with explicit type declarations ──
    try:
        import ctypes.wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # Declare proper types for 64-bit Python
        user32.OpenClipboard.argtypes = [ctypes.wintypes.HWND]
        user32.OpenClipboard.restype = ctypes.wintypes.BOOL
        user32.CloseClipboard.restype = ctypes.wintypes.BOOL
        user32.EmptyClipboard.restype = ctypes.wintypes.BOOL
        user32.SetClipboardData.argtypes = [ctypes.wintypes.UINT, ctypes.wintypes.HANDLE]
        user32.SetClipboardData.restype = ctypes.wintypes.HANDLE
        kernel32.GlobalAlloc.argtypes = [ctypes.wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.GlobalUnlock.restype = ctypes.wintypes.BOOL
        kernel32.GlobalFree.argtypes = [ctypes.wintypes.HANDLE]

        CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
        opened = False
        for _ in range(20):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.05)
        if opened:
            try:
                user32.EmptyClipboard()
                encoded = text.encode("utf-16-le") + b"\x00\x00"
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
                if h_mem:
                    ptr = kernel32.GlobalLock(h_mem)
                    if ptr:
                        ctypes.memmove(ptr, encoded, len(encoded))
                        kernel32.GlobalUnlock(h_mem)
                        result = user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                        if result:
                            return  # success — clipboard owns h_mem now
                    kernel32.GlobalFree(h_mem)
            finally:
                user32.CloseClipboard()
            logger.warning("Win32 SetClipboardData failed, trying PowerShell")
        else:
            logger.warning("Cannot open clipboard (locked), trying PowerShell")
    except Exception as exc:
        logger.warning("Win32 clipboard error: %s, trying PowerShell", exc)

    # ── Method 2: PowerShell fallback ──
    import subprocess
    # Escape for PowerShell single-quoted string (double the single quotes)
    escaped = text.replace("'", "''")
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"Set-Clipboard -Value '{escaped}'"],
            timeout=5, capture_output=True, check=True,
        )
        return  # success
    except Exception as exc:
        raise RuntimeError(f"All clipboard methods failed: {exc}") from exc


def _clipboard_paste(text: str) -> None:
    """Set clipboard and paste via Ctrl+V.

    Before pasting, briefly switches to English IME mode to avoid
    the Chinese IME intercepting the Ctrl+V shortcut.
    """
    _set_clipboard(text)
    time.sleep(0.05)

    import pyautogui

    # Ctrl+V paste — works regardless of IME state
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.15)


def register_tools() -> None:
    import pyautogui

    def inject_click(start_box: str, **_: Any) -> str:
        """Click at screen position. start_box: '(x,y)' in 0-1000 range."""
        x, y = _parse_box(start_box)
        rx, ry = _to_screen(x, y)
        pyautogui.moveTo(rx, ry, duration=_MOUSE_MOVE_DURATION)
        pyautogui.click()
        return f"clicked ({x},{y}) -> screen({rx},{ry})"

    def inject_double_click(start_box: str, **_: Any) -> str:
        """Double-click at screen position."""
        x, y = _parse_box(start_box)
        rx, ry = _to_screen(x, y)
        pyautogui.moveTo(rx, ry, duration=_MOUSE_MOVE_DURATION)
        pyautogui.doubleClick()
        return f"double-clicked ({x},{y}) -> screen({rx},{ry})"

    def inject_right_click(start_box: str, **_: Any) -> str:
        """Right-click at screen position."""
        x, y = _parse_box(start_box)
        rx, ry = _to_screen(x, y)
        pyautogui.moveTo(rx, ry, duration=_MOUSE_MOVE_DURATION)
        pyautogui.rightClick()
        return f"right-clicked ({x},{y}) -> screen({rx},{ry})"

    def inject_type(content: str, clear_first: bool = True, click_before: str = "", **_: Any) -> str:
        """Type text. Uses clipboard paste for reliable Unicode/CJK input.

        click_before: optional '(x,y)' to click first.
        Falls back to pyautogui.write ONLY for pure ASCII text.
        """
        if click_before and click_before.strip():
            try:
                x, y = _parse_box(click_before)
                rx, ry = _to_screen(x, y)
                pyautogui.moveTo(rx, ry, duration=_MOUSE_MOVE_DURATION)
                pyautogui.click()
                time.sleep(0.15)
            except Exception as exc:
                logger.warning("click_before failed: %s", exc)
        if clear_first:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)

        # Always prefer clipboard paste — it handles all languages
        try:
            _clipboard_paste(content)
            return f"typed {len(content)} chars via clipboard"
        except Exception as exc:
            logger.warning("Clipboard paste failed: %s", exc)

        # Fallback: typewrite ONLY for pure ASCII
        is_ascii = all(ord(c) < 128 for c in content)
        if is_ascii:
            pyautogui.write(content, interval=0.02)
            return f"typed {len(content)} chars via typewrite"

        # Non-ASCII with broken clipboard — try character-by-character
        # via Win32 SendInput (WM_CHAR equivalent)
        try:
            _send_unicode_chars(content)
            return f"typed {len(content)} chars via sendinput"
        except Exception as exc2:
            logger.error("All input methods failed: %s", exc2)
            return f"FAILED to type {len(content)} chars: {exc2}"

    def inject_hotkey(key: str, **_: Any) -> str:
        """Press keyboard shortcut. key: 'CTRL+C', 'ENTER', 'F11', etc."""
        parts = [k.strip().lower() for k in key.split("+")]
        key_map = {
            "ctrl": "ctrl", "control": "ctrl", "alt": "alt",
            "shift": "shift", "enter": "enter", "return": "enter",
            "tab": "tab", "escape": "escape", "esc": "escape",
            "space": "space", "backspace": "backspace", "delete": "delete",
        }
        mapped = [key_map.get(p, p) for p in parts]
        if len(mapped) == 1:
            pyautogui.press(mapped[0])
        else:
            pyautogui.hotkey(*mapped)
        return f"hotkey: {'+'.join(mapped)}"

    def inject_scroll(start_box: str = "(500,500)", direction: str = "down", amount: int = 3, **_: Any) -> str:
        """Scroll at screen position."""
        x, y = _parse_box(start_box)
        rx, ry = _to_screen(x, y)
        pyautogui.moveTo(rx, ry)
        if direction == "up":
            pyautogui.scroll(amount)
        elif direction == "down":
            pyautogui.scroll(-amount)
        elif direction == "left":
            pyautogui.hscroll(-amount)
        elif direction == "right":
            pyautogui.hscroll(amount)
        return f"scrolled {direction} x{amount} at ({rx},{ry})"

    def inject_drag(start_box: str, end_box: str, **_: Any) -> str:
        """Drag from start to end position."""
        sx, sy = _parse_box(start_box)
        ex, ey = _parse_box(end_box)
        rsx, rsy = _to_screen(sx, sy)
        rex, rey = _to_screen(ex, ey)
        pyautogui.moveTo(rsx, rsy)
        pyautogui.drag(rex - rsx, rey - rsy, duration=0.5)
        return f"dragged ({rsx},{rsy}) -> ({rex},{rey})"

    # ── High-level wrapper tools for plan-level calls ──

    def send_hotkey(keys: str, window_title: str = "", **_: Any) -> str:
        """Send a keyboard shortcut, optionally focusing a window first.

        Args:
            keys: Key combo like 'CTRL+C', 'ENTER', 'F', 'SPACE', 'ALT+F4'.
            window_title: Partial window title to focus before sending
                          (e.g. 'Chrome', 'Notepad'). Empty = current window.
        """
        if window_title:
            try:
                from src.tools import call as _call
                _call("focus_window", title_contains=window_title,
                      maximize=False)
                time.sleep(0.3)
            except Exception:
                pass
        return inject_hotkey(key=keys)

    def paste_text(text: str, window_title: str = "", **_: Any) -> str:
        """Paste text into the current or specified window via clipboard.

        Args:
            text: The text content to paste.
            window_title: Partial window title to focus before pasting.
        """
        if window_title:
            try:
                from src.tools import call as _call
                _call("focus_window", title_contains=window_title,
                      maximize=False)
                time.sleep(0.3)
            except Exception:
                pass
        return inject_type(content=text, clear_first=False)

    registry.register("inject_click", inject_click)
    registry.register("inject_double_click", inject_double_click)
    registry.register("inject_right_click", inject_right_click)
    registry.register("inject_type", inject_type)
    registry.register("inject_hotkey", inject_hotkey)
    registry.register("inject_scroll", inject_scroll)
    registry.register("inject_drag", inject_drag)
    registry.register("send_hotkey", send_hotkey)
    registry.register("paste_text", paste_text)
