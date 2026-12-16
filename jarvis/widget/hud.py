"""Frameless, always-on-top, circular-clipped Tony Stark Holographic HUD floating desktop widget."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from typing import Callable, Optional

import httpx

from jarvis.logging_setup import get_logger

log = get_logger("jarvis.widget")

_WINDOW_TITLE = "J.A.R.V.I.S. MK-VII HUD"


def _find_widget_hwnd(window=None) -> int:
    """Resolve the widget's Win32 HWND reliably via native handle or current-PID enumeration."""
    if sys.platform != "win32":
        return 0
    try:
        native = getattr(window, "native", None) if window is not None else None
        if native is not None and getattr(native, "Handle", None) is not None:
            h = int(native.Handle.ToInt64())
            if h:
                return h
    except Exception:
        pass
    try:
        import win32gui
        import win32process

        pid = os.getpid()
        matches = []

        def _enum(hwnd: int, _: object) -> None:
            if not win32gui.IsWindowVisible(hwnd):
                return
            _, wpid = win32process.GetWindowThreadProcessId(hwnd)
            if wpid == pid and "J.A.R.V.I.S." in (win32gui.GetWindowText(hwnd) or ""):
                matches.append(hwnd)

        win32gui.EnumWindows(_enum, None)
        if matches:
            return matches[0]
        return int(win32gui.FindWindow(None, _WINDOW_TITLE) or 0)
    except Exception:
        return 0


def _apply_win32_window_shape(mode: str, window=None) -> None:
    """Physically clip parent & child HWNDs to a centered true circle in 'orb' mode (zero container)."""
    if sys.platform != "win32":
        return
    try:
        import win32gui

        hwnd = _find_widget_hwnd(window)
        if not hwnd:
            return

        # Strip Windows 11 DWM rounded corner & rectangular border chrome
        try:
            dwmapi = ctypes.windll.dwmapi
            dwmapi.DwmSetWindowAttribute(hwnd, 2, ctypes.byref(ctypes.c_int(1)), 4)  # DWMWA_NCRENDERING_POLICY = DISABLED
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(1)), 4)  # DWMWA_WINDOW_CORNER_PREFERENCE = DONOTROUND
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(ctypes.c_uint(0xFFFFFFFE)), 4)  # DWMWA_BORDER_COLOR = NONE
        except Exception:
            pass

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w = max(1, right - left)
        h = max(1, bottom - top)

        child_hwnds = []
        try:
            win32gui.EnumChildWindows(hwnd, lambda ch, _: child_hwnds.append(ch), None)
        except Exception:
            pass

        if mode == "orb":
            # Always clip a centered true circle (w may exceed h on WinForms)
            d = max(40, min(w, h) - 8)
            x0 = (w - d) // 2
            y0 = (h - d) // 2
            rgn = ctypes.windll.gdi32.CreateEllipticRgn(x0, y0, x0 + d, y0 + d)
            ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
            for ch in child_hwnds:
                krgn = ctypes.windll.gdi32.CreateEllipticRgn(x0, y0, x0 + d, y0 + d)
                ctypes.windll.user32.SetWindowRgn(ch, krgn, True)
        else:
            rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 18, 18)
            ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
            for ch in child_hwnds:
                krgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 18, 18)
                ctypes.windll.user32.SetWindowRgn(ch, krgn, True)
    except Exception as exc:
        log.debug("Win32 region clip skipped: %s", exc)


class WidgetBridge:
    """JS-to-Python bridge exposed inside the floating desktop widget (`window.pywebview.api`)."""

    def __init__(self, hub_http_url: str, token: str):
        self.hub_http_url = hub_http_url.rstrip("/")
        self.token = token
        self._window = None
        self._mode = "orb"

    def attach(self, window) -> None:
        self._window = window

    def set_mode(self, mode: str) -> dict:
        if not self._window:
            return {"ok": False}
        import webview

        screens = webview.screens
        sw = screens[0].width if screens else 1920
        sh = screens[0].height if screens else 1080
        cur_x = getattr(self._window, "x", sw - 220)
        cur_y = getattr(self._window, "y", sh - 240)
        cur_w = getattr(self._window, "width", 180)
        cur_h = getattr(self._window, "height", 180)

        if mode == "orb":
            new_w, new_h = 200, 200
            new_x = max(12, min(sw - new_w - 16, cur_x + cur_w - new_w))
            new_y = max(12, min(sh - new_h - 48, cur_y + cur_h - new_h))
        else:
            new_w, new_h = 440, 610
            new_x = max(12, min(sw - new_w - 16, cur_x + cur_w - new_w))
            new_y = max(12, min(sh - new_h - 48, cur_y + cur_h - new_h))

        self._mode = mode
        if sys.platform == "win32":
            try:
                hwnd = _find_widget_hwnd(self._window)
                if hwnd:
                    ctypes.windll.user32.SetWindowRgn(hwnd, 0, True)
            except Exception:
                pass

        self._window.resize(new_w, new_h)
        self._window.move(int(new_x), int(new_y))
        for delay in (0.08, 0.28):
            threading.Timer(delay, _apply_win32_window_shape, args=(mode, self._window)).start()
        return {"ok": True, "mode": mode}

    def trigger_node_listen(self) -> dict:
        try:
            with httpx.Client(timeout=4.0) as client:
                r = client.post(
                    f"{self.hub_http_url}/api/devices/rpc",
                    headers={"Authorization": f"Bearer {self.token}"},
                    json={"action": "listen_now", "params": {}},
                )
                return r.json()
        except Exception as exc:
            return {"error": str(exc)}

    def close_widget(self) -> None:
        if self._window:
            self._window.destroy()


def wait_for_hub(hub_http_url: str, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{hub_http_url.rstrip('/')}/health", timeout=1.5)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def launch_widget(
    hub_http_url: str,
    token: str,
    *,
    start_mode: str = "orb",
    on_closed: Optional[Callable[[], None]] = None,
) -> None:
    """Create and run the floating frameless circular/HUD Tony Stark widget on the main thread."""
    import webview

    wait_for_hub(hub_http_url, timeout=15.0)
    screens = webview.screens
    sw = screens[0].width if screens else 1920
    sh = screens[0].height if screens else 1080

    if start_mode == "orb":
        w, h = 200, 200
    else:
        w, h = 440, 610
    x = max(16, sw - w - 28)
    y = max(16, sh - h - 72)

    bridge = WidgetBridge(hub_http_url, token)
    bridge._mode = start_mode
    url = f"{hub_http_url.rstrip('/')}/?token={token}&widget=1&mode={start_mode}"

    win = webview.create_window(
        title=_WINDOW_TITLE,
        url=url,
        js_api=bridge,
        width=w,
        height=h,
        x=x,
        y=y,
        min_size=(140, 140),
        frameless=True,
        easy_drag=True,
        shadow=False,
        on_top=True,
        transparent=False,
        background_color="#020c16",
    )
    bridge.attach(win)

    def _schedule_clip() -> None:
        for delay in (0.12, 0.45, 1.15):
            threading.Timer(delay, _apply_win32_window_shape, args=(bridge._mode, win)).start()

    win.events.shown += _schedule_clip
    win.events.loaded += _schedule_clip
    if on_closed:
        win.events.closed += lambda: threading.Thread(target=on_closed, daemon=True).start()

    try:
        webview.start(private_mode=False)
    finally:
        if on_closed:
            on_closed()
