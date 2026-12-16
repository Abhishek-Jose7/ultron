"""Windows OS capability adapter using pycaw, psutil, pyperclip, pyautogui, and shell=False subprocesses."""

from __future__ import annotations

import os
import shutil
import subprocess
import urllib.parse
import webbrowser
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import psutil

from ultron.node.adapters.base import PlatformAdapter

_WIN_APPS: Dict[str, List[str]] = {
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    ],
    "firefox": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    ],
    "edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "code": [
        r"%LocalAppData%\Programs\Microsoft VS Code\Code.exe",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
    ],
    "antigravity": [
        r"%LocalAppData%\Programs\Antigravity IDE\Antigravity IDE.exe",
        r"%LocalAppData%\Programs\Antigravity\Antigravity.exe",
        r"C:\Program Files\Antigravity IDE\Antigravity IDE.exe",
        r"C:\Program Files\Antigravity\Antigravity.exe",
    ],
    "cursor": [
        r"%LocalAppData%\Programs\cursor\Cursor.exe",
        r"C:\Program Files\Cursor\Cursor.exe",
    ],
    "discord": [
        r"%LocalAppData%\Discord\Update.exe",
    ],
    "winword": [
        r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
        r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
    ],
    "excel": [
        r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
        r"C:\Program Files (x86)\Microsoft Office\root\Office16\EXCEL.EXE",
    ],
    "powerpnt": [
        r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
        r"C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE",
    ],
    "notepad": ["notepad.exe"],
    "calc": ["calc.exe"],
    "mspaint": ["mspaint.exe"],
    "cmd": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "wt": ["wt.exe"],
    "taskmgr": ["taskmgr.exe"],
    "control": ["control.exe"],
    "explorer": ["explorer.exe"],
    "ms-settings:": ["ms-settings:"],
}


@contextmanager
def _com_scope() -> Iterator[None]:
    inited = False
    try:
        import pythoncom

        pythoncom.CoInitialize()
        inited = True
    except Exception:
        pass
    try:
        yield
    finally:
        if inited:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass


class WindowsAdapter(PlatformAdapter):
    capabilities = [
        "sysinfo",
        "volume",
        "apps",
        "open_url",
        "browser",
        "desktop_ui",
        "screenshot",
        "clipboard",
        "power",
    ]

    def __init__(
        self,
        data_dir: Path,
        *,
        managed_browser: bool = False,
        browser_channel: str = "chrome",
        cdp_url: str = "http://127.0.0.1:9222",
    ):
        super().__init__(data_dir)
        self.managed_browser = managed_browser
        self.browser_channel = browser_channel
        self.cdp_url = cdp_url
        self._browser = None
        self._desktop = None

    def _get_desktop(self):
        if self._desktop is None:
            from ultron.node.desktop import DesktopController

            self._desktop = DesktopController()
        return self._desktop

    def _get_browser(self):
        if self._browser is None:
            from ultron.node.browser import BrowserController
            from ultron.node.desktop import bring_hwnd_to_front, find_window

            def _bring_chrome() -> None:
                hwnd, _ = find_window(self.browser_channel or "chrome")
                if hwnd:
                    bring_hwnd_to_front(hwnd)

            self._browser = BrowserController(
                self.data_dir / "chrome_profile",
                channel=self.browser_channel,
                cdp_url=self.cdp_url,
                on_bring_front=_bring_chrome,
            )
        return self._browser

    def _should_use_playwright(self) -> tuple[bool, Optional[int]]:
        """Prefer existing user Chrome window unless Playwright or CDP 9222 already owns the browser."""
        from ultron.node.browser import _cdp_reachable
        from ultron.node.desktop import find_existing_browser_hwnd

        if self._browser is not None and self._browser.has_active_session():
            return True, None
        if self.managed_browser and _cdp_reachable(self.cdp_url):
            return True, None
        hwnd, _ = find_existing_browser_hwnd()
        if hwnd:
            return False, hwnd
        return bool(self.managed_browser), None

    def browser_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        use_pw, existing_hwnd = self._should_use_playwright()
        if not use_pw and existing_hwnd:
            return self._get_desktop().native_browser_action(existing_hwnd, action, params)
        return self._get_browser().dispatch(action, params)

    def desktop_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        act = (action or "").strip().lower()
        p = dict(params or {})
        if act == "type_in_window":
            target = str(p.get("target_window", "") or p.get("target", "")).strip()
            if target:
                self.ensure_window_open(target)
        return self._get_desktop().dispatch(action, p)

    def ensure_window_open(self, target: str, wait_sec: float = 4.0) -> str:
        """Bring an existing window or browser tab matching target to front, or launch it cleanly."""
        import time

        from ultron.node.desktop import bring_hwnd_to_front, find_window

        q = (target or "").strip()
        if not q:
            return ""
        hwnd, title = find_window(q)
        if hwnd:
            bring_hwnd_to_front(hwnd)
            return f"Switched to {title[:60]}."

        key = q.lower()
        alias_map = {"antigravity ide": "antigravity", "vs code": "code", "vscode": "code", "visual studio code": "code"}
        app_key = alias_map.get(key, key)
        if app_key in _WIN_APPS:
            launch_msg = self.open_app(app_key)
            deadline = time.monotonic() + max(0.5, wait_sec)
            while time.monotonic() < deadline:
                time.sleep(0.25)
                hwnd, title = find_window(q)
                if hwnd:
                    bring_hwnd_to_front(hwnd)
                    return f"Opened {title[:60]}."
            return launch_msg

        # Try switching to an open browser tab (e.g. ChatGPT / Claude / Gmail) if no top-level window matched
        use_pw, existing_hwnd = self._should_use_playwright()
        if existing_hwnd:
            ok, label = self._get_desktop()._native_switch_tab(existing_hwnd, query=key)
            if ok:
                return f"Switched to {label[:50]}."
        return self.focus_window(q)

    def shutdown(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def _endpoint_volume(self):
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        speakers = AudioUtilities.GetSpeakers()
        if hasattr(speakers, "EndpointVolume"):
            return speakers.EndpointVolume
        interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))

    def get_system_info(self) -> Dict[str, Any]:
        cpu = psutil.cpu_percent(interval=0.2)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(os.path.abspath(os.sep))
        battery = psutil.sensors_battery()
        return {
            "cpu_percent": cpu,
            "memory_percent": mem.percent,
            "disk_percent": disk.percent,
            "battery_percent": round(battery.percent, 1) if battery else None,
            "power_plugged": bool(battery.power_plugged) if battery else None,
            "boot_time": datetime.fromtimestamp(psutil.boot_time()).strftime("%Y-%m-%d %H:%M:%S"),
        }

    def get_volume(self) -> int:
        with _com_scope():
            vol = self._endpoint_volume()
            return int(round(vol.GetMasterVolumeLevelScalar() * 100))

    def set_volume(self, level: int) -> str:
        clamped = max(0, min(100, int(level)))
        with _com_scope():
            vol = self._endpoint_volume()
            vol.SetMasterVolumeLevelScalar(clamped / 100.0, None)
            if clamped > 0:
                vol.SetMute(0, None)
        return f"Volume set to {clamped}%."

    def adjust_volume(self, delta: int) -> str:
        with _com_scope():
            vol = self._endpoint_volume()
            cur = int(round(vol.GetMasterVolumeLevelScalar() * 100))
            nxt = max(0, min(100, cur + int(delta)))
            vol.SetMasterVolumeLevelScalar(nxt / 100.0, None)
            if nxt > 0:
                vol.SetMute(0, None)
        return f"Volume adjusted to {nxt}%."

    def mute(self, mute: bool = True) -> str:
        with _com_scope():
            vol = self._endpoint_volume()
            vol.SetMute(1 if mute else 0, None)
        return "Volume muted." if mute else "Volume unmuted."

    def open_app(self, app_name: str) -> str:
        from ultron.node.desktop import bring_hwnd_to_front, find_window

        raw_name = app_name.strip()
        key = raw_name.lower()
        if key in {"antigravity ide", "antigravity"}:
            key = "antigravity"
        elif key in {"vs code", "vscode", "visual studio code"}:
            key = "code"

        if key in {"chrome", "edge"} and self.managed_browser:
            hwnd, title = find_window("chrome" if key == "chrome" else "msedge")
            if hwnd:
                bring_hwnd_to_front(hwnd)
                return f"Switched to {title[:60]}."
            try:
                self._get_browser().dispatch("open", {"url": "https://www.google.com"})
                return f"Launched {app_name}."
            except Exception:
                pass

        hwnd, title = find_window(raw_name)
        if not hwnd and key != raw_name.lower():
            hwnd, title = find_window(key)
        if hwnd:
            bring_hwnd_to_front(hwnd)
            return f"Switched to {title[:60]}."

        candidates = _WIN_APPS.get(key)
        if not candidates:
            return f"Application '{app_name}' is not in the allowed launcher list."

        for candidate in candidates:
            expanded = os.path.expandvars(candidate)
            if expanded.endswith(":"):
                os.startfile(expanded)  # URI scheme like ms-settings:
                return f"Opened {app_name}."
            if Path(expanded).exists():
                subprocess.Popen([expanded], shell=False)
                return f"Launched {app_name}."
            found = shutil.which(expanded)
            if found:
                subprocess.Popen([found], shell=False)
                return f"Launched {app_name}."
        return f"Could not find executable for '{app_name}'."

    def open_url(self, url: str) -> str:
        from ultron.node.browser import friendly_site_name, normalize_url_or_query

        cleaned = normalize_url_or_query(url)
        if self.managed_browser:
            use_pw, existing_hwnd = self._should_use_playwright()
            if not use_pw and existing_hwnd:
                try:
                    res = self._get_desktop().native_browser_action(existing_hwnd, "open", {"url": cleaned})
                    return str(res.get("friendly") or f"Opened {friendly_site_name(cleaned)}.")
                except Exception:
                    pass
            elif use_pw:
                try:
                    res = self._get_browser().dispatch("open", {"url": cleaned})
                    return str(res.get("friendly") or f"Opened {friendly_site_name(cleaned)}.")
                except Exception:
                    pass
        webbrowser.open_new_tab(cleaned)
        return f"Opened {friendly_site_name(cleaned)}."

    def focus_window(self, target: str) -> str:
        res = self._get_desktop().window_action(target, op="focus")
        msg = str(res.get("message", f"Focused {target}."))
        if "No visible window" in msg:
            # If user asked to focus a website tab (e.g. YouTube) inside Chrome, switch tab cleanly
            use_pw, existing_hwnd = self._should_use_playwright()
            if use_pw:
                tab_res = self._get_browser().dispatch("switch_tab", {"query": target})
                if "Switched" in str(tab_res.get("message", "")):
                    return f"Switched to {target} tab."
            elif existing_hwnd:
                ok, label = self._get_desktop()._native_switch_tab(existing_hwnd, query=target)
                if ok:
                    return f"Switched to {label[:45]}."
        return msg

    def search_in_tab(self, query: str, site: str = "", autoplay: bool = False) -> str:
        q = query.strip()
        if not q:
            return "Specify a search query."

        use_pw, existing_hwnd = self._should_use_playwright()
        if use_pw:
            res = self._get_browser().dispatch("search_in_tab", {"query": q, "site": site, "autoplay": autoplay})
            return str(res.get("message") or res.get("friendly") or f"Searched for {q}.")
        if existing_hwnd:
            res = self._get_desktop().native_browser_action(
                existing_hwnd, "search_in_tab", {"query": q, "site": site, "autoplay": autoplay}
            )
            return str(res.get("message") or res.get("friendly") or f"Searched for {q}.")

        if site.lower() == "youtube":
            if autoplay:
                from ultron.node.browser import resolve_youtube_top_video

                webbrowser.open_new_tab(resolve_youtube_top_video(q))
                return f"Now playing {q} on YouTube."
            webbrowser.open_new_tab(f"https://www.youtube.com/results?search_query={urllib.parse.quote(q)}")
            return f"Opened YouTube search for {q}."
        webbrowser.open_new_tab(f"https://www.google.com/search?q={urllib.parse.quote(q)}")
        return f"Searched Google for {q}."

    def close_app(self, app_name: str) -> str:
        target = app_name.strip().lower().removesuffix(".exe")
        if not target or len(target) < 2:
            return "Specify a valid application name."
        my_pid = os.getpid()
        closed = 0
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if proc.info["pid"] == my_pid:
                    continue
                pname = (proc.info["name"] or "").lower().removesuffix(".exe")
                if pname == target:
                    proc.terminate()
                    closed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return f"Closed {closed} '{app_name}' process(es)." if closed else f"No running process named '{app_name}' found."

    def take_screenshot(self) -> str:
        import pyautogui

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = self.screenshots_dir / f"screenshot_{ts}.png"
        pyautogui.screenshot().save(str(out))
        return f"Screenshot saved to {out}."

    def get_clipboard(self) -> str:
        import pyperclip

        txt = pyperclip.paste()
        return f"Clipboard: {txt}" if txt else "Clipboard is empty."

    def set_clipboard(self, text: str) -> str:
        import pyperclip

        pyperclip.copy(text)
        return "Copied text to clipboard."

    def lock_system(self) -> str:
        import ctypes

        ctypes.windll.user32.LockWorkStation()
        return "Workstation locked."

    def sleep_system(self) -> str:
        subprocess.run(
            ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            check=False,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "Putting system to sleep."

    def shutdown_system(self, delay: int = 60) -> str:
        subprocess.run(
            ["shutdown", "/s", "/t", str(max(5, delay))],
            check=False,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return f"Scheduled shutdown in {max(5, delay)} seconds. Say 'cancel shutdown' to abort."

    def restart_system(self, delay: int = 60) -> str:
        subprocess.run(
            ["shutdown", "/r", "/t", str(max(5, delay))],
            check=False,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return f"Scheduled restart in {max(5, delay)} seconds. Say 'cancel shutdown' to abort."

    def cancel_shutdown(self) -> str:
        subprocess.run(
            ["shutdown", "/a"],
            check=False,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "Cancelled scheduled shutdown or restart."
