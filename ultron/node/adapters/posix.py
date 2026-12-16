"""Cross-platform Linux/macOS OS adapter for satellite laptops and Raspberry Pis."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import webbrowser
from datetime import datetime
from typing import Any, Dict

import psutil

from ultron.node.adapters.base import PlatformAdapter

_POSIX_APPS = {
    "chrome": ["google-chrome", "chromium", "Google Chrome"],
    "firefox": ["firefox", "Firefox"],
    "code": ["code", "Visual Studio Code"],
    "terminal": ["x-terminal-emulator", "gnome-terminal", "Terminal"],
    "explorer": ["xdg-open", "open"],
}


class PosixAdapter(PlatformAdapter):
    capabilities = ["sysinfo", "volume", "apps", "open_url", "browser", "clipboard", "power"]

    def __init__(
        self,
        data_dir,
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

    def _get_browser(self):
        if self._browser is None:
            from ultron.node.browser import BrowserController

            self._browser = BrowserController(
                self.data_dir / "chrome_profile",
                channel=self.browser_channel,
                cdp_url=self.cdp_url,
            )
        return self._browser

    def browser_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._get_browser().dispatch(action, params)

    def shutdown(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def get_system_info(self) -> Dict[str, Any]:
        cpu = psutil.cpu_percent(interval=0.2)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        bat = psutil.sensors_battery()
        return {
            "cpu_percent": cpu,
            "memory_percent": mem.percent,
            "disk_percent": disk.percent,
            "battery_percent": round(bat.percent, 1) if bat else None,
            "power_plugged": bool(bat.power_plugged) if bat else None,
            "boot_time": datetime.fromtimestamp(psutil.boot_time()).strftime("%Y-%m-%d %H:%M:%S"),
        }

    def get_volume(self) -> int:
        if sys.platform == "darwin":
            out = subprocess.check_output(["osascript", "-e", "output volume of (get volume settings)"], text=True)
            return int(out.strip())
        if shutil.which("pactl"):
            out = subprocess.check_output(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], text=True)
            m = re.search(r"(\d+)%", out)
            return int(m.group(1)) if m else 50
        return 50

    def set_volume(self, level: int) -> str:
        lvl = max(0, min(100, int(level)))
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f"set volume output volume {lvl}"], check=False)
        elif shutil.which("pactl"):
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{lvl}%"], check=False)
        elif shutil.which("amixer"):
            subprocess.run(["amixer", "sset", "Master", f"{lvl}%"], check=False)
        else:
            return "No supported audio mixer (pactl/amixer/osascript) found."
        return f"Volume set to {lvl}%."

    def adjust_volume(self, delta: int) -> str:
        return self.set_volume(self.get_volume() + int(delta))

    def mute(self, mute: bool = True) -> str:
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f"set volume output muted {'true' if mute else 'false'}"], check=False)
        elif shutil.which("pactl"):
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if mute else "0"], check=False)
        else:
            return "Mute unavailable on this host."
        return "Volume muted." if mute else "Volume unmuted."

    def open_app(self, app_name: str) -> str:
        candidates = _POSIX_APPS.get(app_name.strip().lower(), [])
        for cand in candidates:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", cand])
                return f"Launched {app_name}."
            exe = shutil.which(cand)
            if exe:
                subprocess.Popen([exe])
                return f"Launched {app_name}."
        return f"Application '{app_name}' not available or not allowlisted."

    def open_url(self, url: str) -> str:
        cleaned = url.strip()
        if not cleaned.startswith(("http://", "https://")):
            cleaned = "https://" + cleaned
        webbrowser.open_new_tab(cleaned)
        return "Opened webpage."

    def focus_window(self, target: str) -> str:
        return f"Window switching for '{target}' is not yet supported on POSIX nodes."

    def search_in_tab(self, query: str, site: str = "", autoplay: bool = False) -> str:
        import urllib.parse

        if site.lower() == "youtube":
            if autoplay:
                from ultron.node.browser import resolve_youtube_top_video

                webbrowser.open_new_tab(resolve_youtube_top_video(query))
                return f"Now playing {query} on YouTube."
            webbrowser.open_new_tab(f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}")
            return f"Searched YouTube for {query}."
        webbrowser.open_new_tab(f"https://www.google.com/search?q={urllib.parse.quote(query)}")
        return f"Searched Google for {query}."

    def close_app(self, app_name: str) -> str:
        target = app_name.strip().lower()
        closed = 0
        for proc in psutil.process_iter(["pid", "name"]):
            if proc.info["pid"] == os.getpid():
                continue
            if (proc.info["name"] or "").lower() == target:
                proc.terminate()
                closed += 1
        return f"Closed {closed} '{app_name}' process(es)."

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
        return "Copied to clipboard."

    def lock_system(self) -> str:
        if sys.platform == "darwin":
            subprocess.run(["pmset", "displaysleepnow"], check=False)
            return "Display locked."
        if shutil.which("loginctl"):
            subprocess.run(["loginctl", "lock-session"], check=False)
            return "Session locked."
        return "Screen lock unsupported on this Linux session."

    def sleep_system(self) -> str:
        if sys.platform == "darwin":
            subprocess.run(["pmset", "sleepnow"], check=False)
        elif shutil.which("systemctl"):
            subprocess.run(["systemctl", "suspend"], check=False)
        return "Putting system to sleep."

    def shutdown_system(self, delay: int = 60) -> str:
        mins = max(1, delay // 60)
        subprocess.run(["shutdown", "-h", f"+{mins}"], check=False)
        return f"Scheduled shutdown in {mins} minute(s)."

    def restart_system(self, delay: int = 60) -> str:
        mins = max(1, delay // 60)
        subprocess.run(["shutdown", "-r", f"+{mins}"], check=False)
        return f"Scheduled restart in {mins} minute(s)."

    def cancel_shutdown(self) -> str:
        subprocess.run(["shutdown", "-c"], check=False)
        return "Cancelled scheduled shutdown."
