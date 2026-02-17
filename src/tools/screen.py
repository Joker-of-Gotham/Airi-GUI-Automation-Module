"""Screen capture tools."""
from __future__ import annotations

import base64
import ctypes
import io
import logging
from typing import Any

from PIL import Image

import src.tools as registry

logger = logging.getLogger("localvision.tools.screen")

try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass


def register_tools() -> None:

    def capture_screen(monitor: int = 0, **_: Any) -> str:
        """Capture screenshot, return base64-encoded PNG."""
        import mss
        with mss.mss() as sct:
            monitors = sct.monitors
            if monitor + 1 >= len(monitors):
                monitor = 0
            mon = monitors[monitor + 1]
            img = sct.grab(mon)
            pil_img = Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX")
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("ascii")

    def get_screen_info(**_: Any) -> dict:
        """Get screen resolution, DPI, cursor position."""
        import mss
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            dpi = 96
        width, height = 0, 0
        try:
            user32 = ctypes.windll.user32
            width = user32.GetSystemMetrics(0)
            height = user32.GetSystemMetrics(1)
        except Exception:
            pass
        if width <= 0 or height <= 0:
            with mss.mss() as sct:
                p = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                width, height = p["width"], p["height"]
        cx, cy = 0, 0
        try:
            import pyautogui
            cx, cy = pyautogui.position()
        except Exception:
            pass
        return {"screen_width": width, "screen_height": height, "dpi": dpi, "cursor_x": cx, "cursor_y": cy}

    registry.register("capture_screen", capture_screen)
    registry.register("get_screen_info", get_screen_info)
