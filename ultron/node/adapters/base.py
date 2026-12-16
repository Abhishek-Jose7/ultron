"""Abstract OS adapter defining capabilities exposed by any device node."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List


class PlatformAdapter(ABC):
    capabilities: List[str] = ["sysinfo", "clipboard", "open_url"]

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.screenshots_dir = self.data_dir / "screenshots"
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)

    @abstractmethod
    def get_system_info(self) -> Dict[str, Any]: ...

    @abstractmethod
    def get_volume(self) -> int: ...

    @abstractmethod
    def set_volume(self, level: int) -> str: ...

    @abstractmethod
    def adjust_volume(self, delta: int) -> str: ...

    @abstractmethod
    def mute(self, mute: bool = True) -> str: ...

    @abstractmethod
    def open_app(self, app_name: str) -> str: ...

    @abstractmethod
    def open_url(self, url: str) -> str: ...

    @abstractmethod
    def focus_window(self, target: str) -> str: ...

    @abstractmethod
    def search_in_tab(self, query: str, site: str = "", autoplay: bool = False) -> str: ...

    @abstractmethod
    def close_app(self, app_name: str) -> str: ...

    @abstractmethod
    def take_screenshot(self) -> str: ...

    @abstractmethod
    def get_clipboard(self) -> str: ...

    @abstractmethod
    def set_clipboard(self, text: str) -> str: ...

    @abstractmethod
    def lock_system(self) -> str: ...

    @abstractmethod
    def sleep_system(self) -> str: ...

    @abstractmethod
    def shutdown_system(self, delay: int = 60) -> str: ...

    @abstractmethod
    def restart_system(self, delay: int = 60) -> str: ...

    @abstractmethod
    def cancel_shutdown(self) -> str: ...

    def browser_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return {"message": f"Interactive browser control ('{action}') is not available on this device."}

    def desktop_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return {"message": f"Desktop UI control ('{action}') is not available on this device."}

    def shutdown(self) -> None:
        return None

    def dispatch(self, action: str, params: Dict[str, Any]) -> Any:
        if action == "get_system_info":
            return self.get_system_info()
        if action == "get_volume":
            return {"volume": self.get_volume(), "message": f"Volume is at {self.get_volume()}%."}
        if action == "set_volume":
            return {"message": self.set_volume(int(params.get("level", 50)))}
        if action == "adjust_volume":
            return {"message": self.adjust_volume(int(params.get("delta", 10)))}
        if action == "mute":
            return {"message": self.mute(True)}
        if action == "unmute":
            return {"message": self.mute(False)}
        if action == "open_app":
            return {"message": self.open_app(str(params.get("app_name", "")))}
        if action == "open_url":
            return {"message": self.open_url(str(params.get("url", "")))}
        if action == "focus_window":
            return {"message": self.focus_window(str(params.get("target", "")))}
        if action == "search_in_tab":
            return {
                "message": self.search_in_tab(
                    str(params.get("query", "")),
                    str(params.get("site", "")),
                    autoplay=bool(params.get("autoplay", False)),
                )
            }
        if action == "close_app":
            return {"message": self.close_app(str(params.get("app_name", "")))}
        if action == "take_screenshot":
            return {"message": self.take_screenshot()}
        if action == "get_clipboard":
            return {"message": self.get_clipboard()}
        if action == "set_clipboard":
            return {"message": self.set_clipboard(str(params.get("text", "")))}
        if action == "lock_system":
            return {"message": self.lock_system()}
        if action == "sleep_system":
            return {"message": self.sleep_system()}
        if action == "shutdown_system":
            return {"message": self.shutdown_system(int(params.get("delay", 60)))}
        if action == "restart_system":
            return {"message": self.restart_system(int(params.get("delay", 60)))}
        if action == "cancel_shutdown":
            return {"message": self.cancel_shutdown()}
        if action == "browser_action":
            return self.browser_action(str(params.get("action", "inspect")), params.get("params") or {})
        if action == "desktop_action":
            return self.desktop_action(str(params.get("action", "inspect_screen")), params.get("params") or {})
        raise ValueError(f"Unsupported node RPC action: {action}")
