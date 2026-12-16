"""Frameless, always-on-top, circular-clipped ULTRON Holographic HUD floating desktop widget & tray."""

from __future__ import annotations

import ctypes
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import httpx

from ultron.logging_setup import get_logger

log = get_logger("ultron.widget")

_WINDOW_TITLE = "U.L.T.R.O.N. PRIME HUD"
_ICON_PATH = Path(__file__).resolve().parent.parent / "web" / "ultron.ico"


def try_activate_existing_instance(port_file: Optional[Path], command: str = "ACTIVATE") -> bool:
    """Signal an already-running ULTRON widget/tray instance instead of spawning a duplicate."""
    if port_file is None or not port_file.exists():
        return False
    try:
        port = int(port_file.read_text(encoding="utf-8").strip())
        if port <= 0:
            return False
        with socket.create_connection(("127.0.0.1", port), timeout=0.8) as sock:
            sock.sendall((command.strip() + "\n").encode("utf-8"))
            sock.settimeout(0.8)
            ack = sock.recv(16).decode("utf-8", errors="ignore").strip()
            return ack.startswith("OK")
    except Exception:
        return False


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
            if wpid == pid and "U.L.T.R.O.N." in (win32gui.GetWindowText(hwnd) or ""):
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

    def __init__(self, hub_http_url: str, token: str, on_listen: Optional[Callable[[], bool]] = None):
        self.hub_http_url = hub_http_url.rstrip("/")
        self.token = token
        self._on_listen = on_listen
        self._window = None
        self._mode = "orb"
        self._closing_cb: Optional[Callable[[], None]] = None

    def attach(self, window) -> None:
        self._window = window

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        win = self._window
        if win is None:
            return
        native = getattr(win, "native", None)
        if native is not None and sys.platform == "win32":
            try:
                import System

                if getattr(native, "InvokeRequired", False):
                    native.BeginInvoke(System.Action(fn))
                else:
                    fn()
                return
            except Exception:
                pass
        fn()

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

    def show_and_activate(self, *, mode: Optional[str] = None, trigger_listen: bool = True) -> None:
        win = self._window
        if win is None:
            return

        def _bring_up() -> None:
            try:
                win.show()
            except Exception:
                pass
            native = getattr(win, "native", None)
            if native is not None and sys.platform == "win32":
                try:
                    import System.Windows.Forms as wf

                    if native.WindowState == wf.FormWindowState.Minimized:
                        native.WindowState = wf.FormWindowState.Normal
                    native.Visible = True
                    native.TopMost = True
                    native.BringToFront()
                    native.Activate()
                except Exception:
                    pass
            if mode and mode != self._mode:
                try:
                    win.evaluate_js(
                        f"document.body.classList.{'add' if mode == 'orb' else 'remove'}('orb-mode')"
                    )
                except Exception:
                    pass
                self.set_mode(mode)
            else:
                for delay in (0.06, 0.25):
                    threading.Timer(delay, _apply_win32_window_shape, args=(self._mode, win)).start()

        self._run_on_ui(_bring_up)
        if trigger_listen:
            threading.Thread(target=self.trigger_node_listen, daemon=True).start()

    def hide_to_tray(self) -> None:
        win = self._window
        if win is None:
            return

        def _hide() -> None:
            try:
                win.hide()
            except Exception:
                pass

        self._run_on_ui(_hide)

    def trigger_node_listen(self) -> dict:
        if self._on_listen is not None:
            try:
                if self._on_listen():
                    return {"ok": True, "local": True}
            except Exception:
                pass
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
        if self._closing_cb:
            try:
                self._closing_cb()
            except Exception:
                pass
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


def _start_control_server(
    bridge: WidgetBridge, port_file: Optional[Path]
) -> tuple[Optional[socket.socket], threading.Event]:
    stop_ev = threading.Event()
    if port_file is None:
        return None, stop_ev
    try:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.5)
        port_file.write_text(str(srv.getsockname()[1]), encoding="utf-8")

        def _serve() -> None:
            while not stop_ev.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    cmd = conn.recv(64).decode("utf-8", errors="ignore").strip().upper()
                    conn.sendall(b"OK\n")
                    if cmd == "SHOW_HUD":
                        bridge.show_and_activate(mode="hud", trigger_listen=True)
                    elif cmd == "TOGGLE":
                        native = getattr(bridge._window, "native", None)
                        is_vis = bool(getattr(native, "Visible", True)) if native is not None else True
                        if is_vis:
                            bridge.hide_to_tray()
                        else:
                            bridge.show_and_activate(trigger_listen=True)
                    else:
                        bridge.show_and_activate(trigger_listen=True)

        threading.Thread(target=_serve, name="ultron-widget-ctrl", daemon=True).start()
        return srv, stop_ev
    except Exception as exc:
        log.debug("Control socket disabled: %s", exc)
        return None, stop_ev


def _attach_win32_tray(win, bridge: WidgetBridge) -> Callable[[], None]:
    """Attach a WinForms NotifyIcon in the taskbar tray (Left click -> activate Orb + Listen)."""
    holder: dict = {"tray": None}

    def _create() -> None:
        try:
            import clr

            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System.Drawing as sd
            import System.Windows.Forms as wf

            tray = wf.NotifyIcon()
            tray.Text = "U.L.T.R.O.N. — Click to Activate"
            if _ICON_PATH.exists():
                tray.Icon = sd.Icon(str(_ICON_PATH))
                native = getattr(win, "native", None)
                if native is not None:
                    native.Icon = sd.Icon(str(_ICON_PATH))
            else:
                tray.Icon = sd.SystemIcons.Application

            menu = wf.ContextMenuStrip()
            mi_listen = menu.Items.Add("Activate & Listen")
            mi_orb = menu.Items.Add("Show Crimson Orb")
            mi_hud = menu.Items.Add("Expand ULTRON HUD")
            mi_hide = menu.Items.Add("Hide to Tray")
            menu.Items.Add("-")
            mi_exit = menu.Items.Add("Exit ULTRON")

            mi_listen.Click += lambda s, e: bridge.show_and_activate(trigger_listen=True)
            mi_orb.Click += lambda s, e: bridge.show_and_activate(mode="orb", trigger_listen=False)
            mi_hud.Click += lambda s, e: bridge.show_and_activate(mode="hud", trigger_listen=False)
            mi_hide.Click += lambda s, e: bridge.hide_to_tray()
            mi_exit.Click += lambda s, e: bridge.close_widget()

            def _on_mouse_click(sender, e) -> None:
                if e.Button == wf.MouseButtons.Left:
                    bridge.show_and_activate(trigger_listen=True)

            tray.MouseClick += _on_mouse_click
            tray.ContextMenuStrip = menu
            tray.Visible = True
            holder["tray"] = tray
        except Exception as exc:
            log.debug("Win32 tray setup skipped: %s", exc)

    def _dispose() -> None:
        tray = holder.get("tray")
        if tray is not None:
            def _clean() -> None:
                try:
                    tray.Visible = False
                    tray.Dispose()
                except Exception:
                    pass
            bridge._run_on_ui(_clean)
            holder["tray"] = None

    bridge._run_on_ui(_create)
    return _dispose


def launch_widget(
    hub_http_url: str,
    token: str,
    *,
    start_mode: str = "orb",
    start_hidden: bool = False,
    enable_tray: bool = True,
    control_port_file: Optional[Path] = None,
    on_listen: Optional[Callable[[], bool]] = None,
    on_closed: Optional[Callable[[], None]] = None,
) -> None:
    """Create and run the floating frameless circular/HUD ULTRON widget + Taskbar Tray on main thread."""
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

    bridge = WidgetBridge(hub_http_url, token, on_listen=on_listen)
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
        hidden=start_hidden,
        background_color="#120308",
    )
    bridge.attach(win)

    def _schedule_clip() -> None:
        if start_hidden:
            return
        for delay in (0.12, 0.45, 1.15):
            threading.Timer(delay, _apply_win32_window_shape, args=(bridge._mode, win)).start()

    ctrl_sock, ctrl_stop = _start_control_server(bridge, control_port_file)
    tray_cleanup: dict = {"fn": None}

    def _on_gui_ready() -> None:
        if enable_tray and sys.platform == "win32":
            tray_cleanup["fn"] = _attach_win32_tray(win, bridge)
        if not start_hidden:
            _schedule_clip()

    def _cleanup_resources() -> None:
        ctrl_stop.set()
        if ctrl_sock is not None:
            try:
                ctrl_sock.close()
            except Exception:
                pass
        if control_port_file is not None and control_port_file.exists():
            try:
                control_port_file.unlink()
            except Exception:
                pass
        if tray_cleanup.get("fn"):
            tray_cleanup["fn"]()

    bridge._closing_cb = _cleanup_resources
    win.events.shown += _schedule_clip
    win.events.loaded += _schedule_clip
    if on_closed:
        win.events.closed += lambda: threading.Thread(target=on_closed, daemon=True).start()

    try:
        webview.start(
            func=_on_gui_ready,
            private_mode=False,
            icon=str(_ICON_PATH) if _ICON_PATH.exists() else None,
        )
    finally:
        _cleanup_resources()
        if on_closed:
            on_closed()
