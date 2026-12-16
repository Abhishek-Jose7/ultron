"""Windows Desktop UI Automation, WinRT OCR, window management, and real input controller."""

from __future__ import annotations

import base64
import json
import subprocess
import tempfile
import threading
import time
import urllib.parse
import winreg
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from ultron.logging_setup import get_logger
from ultron.node.browser import friendly_site_name, normalize_url_or_query

log = get_logger("ultron.desktop")

_INTERACTIVE_UIA_TYPES = {
    "ButtonControl",
    "EditControl",
    "DocumentControl",
    "ComboBoxControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "MenuItemControl",
    "TabItemControl",
    "ListItemControl",
    "TreeItemControl",
    "HyperlinkControl",
    "SliderControl",
    "SplitButtonControl",
}

_WINDOW_ALIASES: Dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "vscode": "visual studio code",
    "vs code": "visual studio code",
    "code": "visual studio code",
    "antigravity": "antigravity",
    "antigravity ide": "antigravity",
    "cursor": "cursor",
    "discord": "discord",
    "explorer": "explorer",
    "file explorer": "explorer",
}

_KEY_MAP: Dict[str, str] = {
    "control": "ctrl",
    "ctrl": "ctrl",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
    "win": "win",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "return": "enter",
    "enter": "enter",
    "esc": "escape",
    "escape": "escape",
    "spacebar": "space",
    "space": "space",
    "del": "delete",
    "delete": "delete",
    "bs": "backspace",
    "backspace": "backspace",
    "pgup": "pageup",
    "pageup": "pageup",
    "pgdn": "pagedown",
    "pagedown": "pagedown",
    "arrowup": "up",
    "up": "up",
    "arrowdown": "down",
    "down": "down",
    "arrowleft": "left",
    "left": "left",
    "arrowright": "right",
    "right": "right",
}

_BLOCKED_HOTKEYS = {
    ("ctrl", "alt", "delete"),
    ("ctrl", "alt", "del"),
}


def list_open_windows() -> List[Dict[str, Any]]:
    """Return visible top-level windows with process name and geometry."""
    import win32gui
    import win32process

    windows: List[Dict[str, Any]] = []

    def _enum(hwnd: int, _: Any) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if (right - left) < 60 or (bottom - top) < 40:
                return
        except Exception:
            return
        proc = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc = psutil.Process(pid).name().removesuffix(".exe").lower()
        except Exception:
            pass
        windows.append({"hwnd": hwnd, "title": title, "process": proc, "rect": (left, top, right, bottom)})

    win32gui.EnumWindows(_enum, None)
    return windows


def find_window(target: str) -> Tuple[Optional[int], str]:
    """Find best visible window matching process or title substring."""
    q = (target or "").strip().lower()
    if not q:
        return None, ""
    needle = _WINDOW_ALIASES.get(q, q)
    for w in list_open_windows():
        if needle in w["title"].lower() or needle in w["process"]:
            return w["hwnd"], w["title"]
    return None, ""


def bring_hwnd_to_front(hwnd: int) -> None:
    """Restore if minimized and bring a Win32 window to the foreground."""
    import pyautogui
    import win32con
    import win32gui

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pyautogui.press("alt")
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass


def get_virtual_desktop_info() -> Tuple[int, int]:
    """Return (total_desktops, current_1based_index) on Windows 10/11 via registry."""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops",
        )
        ids, _ = winreg.QueryValueEx(key, "VirtualDesktopIDs")
        cur, _ = winreg.QueryValueEx(key, "CurrentVirtualDesktop")
        chunks = [ids[i : i + 16] for i in range(0, len(ids), 16)]
        total = max(1, len(chunks))
        cur_idx = chunks.index(cur) + 1 if cur in chunks else 1
        return total, cur_idx
    except Exception:
        return 1, 1


def find_existing_browser_hwnd() -> Tuple[Optional[int], str]:
    """Locate an already-open desktop browser window (Chrome -> Edge -> Brave -> Firefox)."""
    for needle in ("chrome", "msedge", "brave", "firefox"):
        hwnd, title = find_window(needle)
        if hwnd:
            return hwnd, title
    return None, ""


def run_windows_ocr_boxes(image_path: Path, offset_x: int = 0, offset_y: int = 0) -> Dict[str, Any]:
    """Extract screen text and clickable line centers from an image using Windows WinRT OCR."""
    ps_script = f"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
function Await($op, [Type]$t) {{ $asTask.MakeGenericMethod($t).Invoke($null, @($op)).GetAwaiter().GetResult() }}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(image_path).replace("'", "''")}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$items = @()
foreach ($ln in $res.Lines) {{
    $txt = ($ln.Text -as [string]).Trim()
    if (-not $txt -or $ln.Words.Count -eq 0) {{ continue }}
    $w0 = $ln.Words[0].BoundingRect
    $w1 = $ln.Words[$ln.Words.Count - 1].BoundingRect
    $x0 = [double]$w0.X
    $y0 = [double]$w0.Y
    $x1 = [double]$w1.X + [double]$w1.Width
    $y1 = [double]$w0.Y + [double]$w0.Height
    $items += @{{ text = $txt; x = [int](($x0 + $x1) / 2); y = [int](($y0 + $y1) / 2) }}
}}
@{{ text = (($res.Lines | ForEach-Object {{ $_.Text }}) -join "`n"); lines = $items }} | ConvertTo-Json -Depth 4 -Compress
"""
    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=12,
        shell=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return {"text": "", "lines": []}
    try:
        raw = json.loads(proc.stdout.strip())
        raw_lines = raw.get("lines") or []
        if isinstance(raw_lines, dict):
            raw_lines = [raw_lines]
        lines = [
            {
                "text": str(item.get("text", "")).strip(),
                "x": int(item.get("x", 0)) + offset_x,
                "y": int(item.get("y", 0)) + offset_y,
            }
            for item in raw_lines
            if str(item.get("text", "")).strip()
        ]
        return {"text": str(raw.get("text") or "").strip(), "lines": lines}
    except Exception:
        return {"text": (proc.stdout or "").strip(), "lines": []}


def run_windows_ocr(image_path: Path) -> str:
    """Extract readable screen text from an image using built-in Windows WinRT OCR."""
    return run_windows_ocr_boxes(image_path).get("text", "")


class DesktopController:
    """Provides UIA element indexing, OCR reading, window controls, and real mouse/keyboard input."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._elements: Dict[int, Dict[str, Any]] = {}

    def dispatch(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        act = (action or "inspect_screen").strip().lower()
        p = params or {}

        if act == "list_windows":
            return self.list_windows()
        if act in {"inspect", "inspect_screen", "read_screen"}:
            return self.inspect_screen(
                target_window=str(p.get("target_window", "") or p.get("window", "")),
                include_ocr=bool(p.get("include_ocr", act == "read_screen")),
            )
        if act in {"click", "click_ui"}:
            return self.click_ui(
                element_id=p.get("element_id"),
                name=str(p.get("name", "") or p.get("text", "")),
                x=p.get("x"),
                y=p.get("y"),
                button=str(p.get("button", "left")),
                clicks=int(p.get("clicks", 1)),
            )
        if act in {"type", "type_text"}:
            return self.type_text(
                text=str(p.get("text", "")),
                element_id=p.get("element_id"),
                target_name=str(p.get("name", "") or p.get("target", "")),
                press_enter=bool(p.get("press_enter", False) or p.get("submit", False)),
                clear_first=bool(p.get("clear_first", False) or p.get("clear", False)),
            )
        if act == "type_in_window":
            return self.type_in_window(
                target_window=str(p.get("target_window", "") or p.get("target", "")),
                text=str(p.get("text", "")),
                press_enter=bool(p.get("press_enter", True) if "press_enter" in p else p.get("submit", True)),
                clear_first=bool(p.get("clear_first", False) or p.get("clear", False)),
                focus_input=bool(p.get("focus_input", True)),
            )
        if act in {"press_keys", "hotkey", "press_key"}:
            return self.press_keys(p.get("keys") or p.get("key") or "")
        if act in {"scroll", "scroll_ui"}:
            return self.scroll_ui(
                direction=str(p.get("direction", "down")),
                notches=int(p.get("notches", p.get("amount", 5))),
                x=p.get("x"),
                y=p.get("y"),
            )
        if act == "move_or_drag":
            return self.move_or_drag(
                x=int(p["x"]),
                y=int(p["y"]),
                to_x=int(p["to_x"]) if p.get("to_x") is not None else None,
                to_y=int(p["to_y"]) if p.get("to_y") is not None else None,
                duration=float(p.get("duration", 0.2)),
            )
        if act == "window_action":
            return self.window_action(
                target=str(p.get("target", "")),
                op=str(p.get("op", "focus")),
            )
        if act == "switch_desktop":
            return self.switch_desktop(
                target=str(p.get("target", "") or p.get("direction", "next") or "next"),
                desktop_index=p.get("desktop_index"),
            )
        raise ValueError(f"Unsupported desktop action: {action}")

    def list_windows(self) -> Dict[str, Any]:
        wins = list_open_windows()
        if not wins:
            return {"windows": [], "message": "No visible desktop windows found."}
        lines = ["Open Windows:"]
        compact = []
        for idx, w in enumerate(wins[:20], 1):
            proc = w["process"] or "app"
            lines.append(f"[{idx}] ({proc}) {w['title'][:70]}")
            compact.append({"id": idx, "process": proc, "title": w["title"]})
        return {"windows": compact, "message": "\n".join(lines)}

    def window_action(self, target: str, op: str = "focus") -> Dict[str, Any]:
        import pyautogui
        import win32con
        import win32gui

        op_low = (op or "focus").strip().lower()
        hwnd, title = find_window(target)
        if not hwnd:
            return {"message": f"No visible window matching '{target}' was found."}

        if op_low == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
            return {"message": f"Minimized {title[:60]}."}
        if op_low == "maximize":
            bring_hwnd_to_front(hwnd)
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            return {"message": f"Maximized {title[:60]}."}
        if op_low == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            bring_hwnd_to_front(hwnd)
            return {"message": f"Restored {title[:60]}."}
        if op_low in {"snap_left", "snap_right"}:
            bring_hwnd_to_front(hwnd)
            time.sleep(0.1)
            pyautogui.hotkey("win", "left" if op_low == "snap_left" else "right")
            return {"message": f"Snapped {title[:60]} to the {op_low.split('_')[1]}."}

        bring_hwnd_to_front(hwnd)
        return {"message": f"Switched to {title[:60]}."}

    def _capture_foreground_uia(self, hwnd: Optional[int] = None) -> tuple[str, List[Dict[str, Any]]]:
        import pyautogui
        import uiautomation as auto
        import win32gui

        sw, sh = pyautogui.size()
        elements: List[Dict[str, Any]] = []
        fg_title = ""

        with auto.UIAutomationInitializerInThread():
            target_hwnd = hwnd or win32gui.GetForegroundWindow()
            root = auto.ControlFromHandle(target_hwnd) if target_hwnd else auto.GetForegroundControl()
            if root is None:
                return "", []
            fg_title = (root.Name or win32gui.GetWindowText(target_hwnd) or "").strip()

            q: deque[tuple[Any, int]] = deque([(root, 0)])
            visited = 0
            deadline = time.monotonic() + 0.65
            seen_coords: set[tuple[int, int]] = set()

            while q and visited < 280 and len(elements) < 50 and time.monotonic() < deadline:
                ctrl, depth = q.popleft()
                visited += 1
                ctype = getattr(ctrl, "ControlTypeName", "") or ""
                cname = (getattr(ctrl, "Name", "") or "").replace("\n", " ").strip()

                if ctype in _INTERACTIVE_UIA_TYPES and cname:
                    try:
                        r = ctrl.BoundingRectangle
                        if r and r.width() >= 8 and r.height() >= 8:
                            cx = int((r.left + r.right) // 2)
                            cy = int((r.top + r.bottom) // 2)
                            coord_key = (cx // 12, cy // 12)
                            if 0 <= cx < sw and 0 <= cy < sh and coord_key not in seen_coords:
                                seen_coords.add(coord_key)
                                eid = len(elements) + 1
                                short_type = ctype.removesuffix("Control")
                                elements.append(
                                    {
                                        "id": eid,
                                        "type": short_type,
                                        "name": cname[:75],
                                        "x": cx,
                                        "y": cy,
                                    }
                                )
                    except Exception:
                        pass

                if depth < 7:
                    try:
                        for child in ctrl.GetChildren():
                            q.append((child, depth + 1))
                    except Exception:
                        pass

        return fg_title, elements

    def inspect_screen(self, target_window: str = "", include_ocr: bool = False) -> Dict[str, Any]:
        hwnd = None
        if target_window.strip():
            hwnd, _ = find_window(target_window)
            if not hwnd:
                return {"message": f"No visible window matching '{target_window}' was found."}
            bring_hwnd_to_front(hwnd)
            time.sleep(0.2)

        fg_title, elements = self._capture_foreground_uia(hwnd=hwnd)
        with self._lock:
            self._elements = {el["id"]: el for el in elements}

        parts = [f"Active Window: {fg_title or '(none)'}"]
        if elements:
            parts.append("Interactive Desktop Controls:")
            for el in elements:
                parts.append(f"[{el['id']}] {el['type']} \"{el['name']}\" @ ({el['x']}, {el['y']})")
        else:
            parts.append("Interactive Desktop Controls: (none exposed via UIA)")

        ocr_data = {"text": "", "lines": []}
        if include_ocr or (fg_title and len(elements) < 3):
            ocr_data = self._ocr_foreground_region(hwnd)
            if ocr_data.get("lines"):
                next_id = len(elements) + 1
                for item in ocr_data["lines"][:35]:
                    el = {"id": next_id, "type": "Text", "name": item["text"][:75], "x": item["x"], "y": item["y"]}
                    elements.append(el)
                    parts.append(f"[{el['id']}] Text \"{el['name']}\" @ ({el['x']}, {el['y']})")
                    next_id += 1
                with self._lock:
                    self._elements = {el["id"]: el for el in elements}
            if ocr_data.get("text"):
                parts.append("Screen Text (OCR):\n" + ocr_data["text"][:1200])

        return {
            "window": fg_title,
            "elements": elements,
            "ocr_text": (ocr_data.get("text") or "")[:1200],
            "message": "\n".join(parts),
        }

    def _ocr_foreground_region(self, hwnd: Optional[int] = None, content_offset_y: int = 0) -> Dict[str, Any]:
        import pyautogui
        import win32gui

        target = hwnd or win32gui.GetForegroundWindow()
        tmp_path = Path(tempfile.gettempdir()) / f"jarvis_ocr_{threading.get_ident()}.png"
        try:
            region = None
            ox, oy = 0, 0
            if target:
                try:
                    left, top, right, bottom = win32gui.GetWindowRect(target)
                    top_adj = top + max(0, content_offset_y)
                    w, h = right - left, bottom - top_adj
                    if w >= 60 and h >= 60:
                        ox, oy = max(0, left), max(0, top_adj)
                        region = (ox, oy, w, h)
                except Exception:
                    pass
            img = pyautogui.screenshot(region=region) if region else pyautogui.screenshot()
            img.save(str(tmp_path))
            return run_windows_ocr_boxes(tmp_path, offset_x=ox, offset_y=oy)
        except Exception as exc:
            log.debug("Screen OCR failed: %s", exc)
            return {"text": "", "lines": []}
        finally:
            tmp_path.unlink(missing_ok=True)

    def _resolve_target_coords(
        self,
        element_id: Optional[int],
        name: str,
        x: Optional[Any],
        y: Optional[Any],
    ) -> Tuple[int, int, str]:
        if element_id is not None:
            eid = int(element_id)
            with self._lock:
                el = self._elements.get(eid)
            if el:
                return int(el["x"]), int(el["y"]), f"[{eid}] {el['name']}"
            if not name and (x is None or y is None):
                raise RuntimeError(f"Desktop element [{eid}] not found. Call inspect_screen first.")

        if name.strip():
            fg_title, elements = self._capture_foreground_uia()
            with self._lock:
                self._elements = {e["id"]: e for e in elements}
            q = name.strip().lower()
            for el in elements:
                if q in el["name"].lower():
                    return int(el["x"]), int(el["y"]), el["name"]
            if x is None or y is None:
                raise RuntimeError(f"No UI control matching '{name}' found in {fg_title or 'active window'}.")

        if x is not None and y is not None:
            return int(x), int(y), f"({int(x)}, {int(y)})"
        raise RuntimeError("Specify element_id, control name, or (x, y) coordinates.")

    def click_ui(
        self,
        *,
        element_id: Optional[int] = None,
        name: str = "",
        x: Optional[Any] = None,
        y: Optional[Any] = None,
        button: str = "left",
        clicks: int = 1,
    ) -> Dict[str, Any]:
        import pyautogui

        cx, cy, label = self._resolve_target_coords(element_id, name, x, y)
        btn = button if button in {"left", "right", "middle"} else "left"
        pyautogui.click(x=cx, y=cy, clicks=max(1, min(3, clicks)), button=btn)
        time.sleep(0.2)
        return {"x": cx, "y": cy, "message": f"Clicked {label}."}

    def move_or_drag(
        self,
        *,
        x: int,
        y: int,
        to_x: Optional[int] = None,
        to_y: Optional[int] = None,
        duration: float = 0.2,
    ) -> Dict[str, Any]:
        import pyautogui

        dur = max(0.05, min(2.0, duration))
        pyautogui.moveTo(x, y, duration=dur)
        if to_x is not None and to_y is not None:
            pyautogui.dragTo(to_x, to_y, duration=max(0.2, dur), button="left")
            return {"message": f"Dragged from ({x}, {y}) to ({to_x}, {to_y})."}
        return {"message": f"Moved pointer to ({x}, {y})."}

    def type_text(
        self,
        text: str,
        *,
        element_id: Optional[int] = None,
        target_name: str = "",
        press_enter: bool = False,
        clear_first: bool = False,
    ) -> Dict[str, Any]:
        import pyautogui
        import pyperclip

        if element_id is not None or target_name.strip():
            self.click_ui(element_id=element_id, name=target_name)
            time.sleep(0.1)

        if clear_first:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)
            pyautogui.press("backspace")

        try:
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
        except Exception:
            pyautogui.write(text, interval=0.015)

        if press_enter:
            time.sleep(0.08)
            pyautogui.press("enter")
        return {"message": f"Typed {len(text)} character(s){' and pressed Enter' if press_enter else ''}."}

    def _ensure_editable_focus(self, hwnd: Optional[int] = None) -> None:
        """Keep existing input focus if already in an editor/prompt box, else click the best prompt input."""
        try:
            import pyautogui
            import uiautomation as auto
            import win32gui
            import win32process

            target_hwnd = hwnd or win32gui.GetForegroundWindow()
            if not target_hwnd:
                return
            _, target_pid = win32process.GetWindowThreadProcessId(target_hwnd)
            w_left, w_top, w_right, w_bottom = win32gui.GetWindowRect(target_hwnd)
            mid_y = (w_top + w_bottom) // 2

            with auto.UIAutomationInitializerInThread():
                try:
                    focused = auto.GetFocusedControl()
                    if focused is not None:
                        ftype = getattr(focused, "ControlTypeName", "") or ""
                        fpid = getattr(focused, "ProcessId", 0) or 0
                        if fpid == target_pid and ftype in {"EditControl", "DocumentControl"}:
                            return
                except Exception:
                    pass

                root = auto.ControlFromHandle(target_hwnd)
                if root is None:
                    return
                candidates: List[tuple[int, int, int]] = []
                q: deque[tuple[Any, int]] = deque([(root, 0)])
                visited = 0
                deadline = time.monotonic() + 0.55
                prompt_words = ("ask", "prompt", "message", "chat", "type", "command", "search", "instruct")
                while q and visited < 320 and time.monotonic() < deadline:
                    ctrl, depth = q.popleft()
                    visited += 1
                    ctype = getattr(ctrl, "ControlTypeName", "") or ""
                    if ctype in {"EditControl", "DocumentControl"}:
                        try:
                            r = ctrl.BoundingRectangle
                            if r and r.width() >= 90 and r.height() >= 20:
                                cx = int((r.left + r.right) // 2)
                                cy = int((r.top + r.bottom) // 2)
                                if w_left <= cx <= w_right and w_top <= cy <= w_bottom:
                                    cname = (getattr(ctrl, "Name", "") or "").lower()
                                    score = 20 if ctype == "EditControl" else 5
                                    if any(pw in cname for pw in prompt_words):
                                        score += 50
                                    if cy >= mid_y:
                                        score += 15
                                    candidates.append((score, cx, cy))
                        except Exception:
                            pass
                    if depth < 8:
                        try:
                            for child in ctrl.GetChildren():
                                q.append((child, depth + 1))
                        except Exception:
                            pass
                if candidates:
                    candidates.sort(key=lambda item: (item[0], item[2]), reverse=True)
                    _, cx, cy = candidates[0]
                    pyautogui.click(x=cx, y=cy)
                    time.sleep(0.14)
        except Exception as exc:
            log.debug("Editable focus probe skipped: %s", exc)

    def type_in_window(
        self,
        *,
        target_window: str = "",
        text: str = "",
        press_enter: bool = True,
        clear_first: bool = False,
        focus_input: bool = True,
    ) -> Dict[str, Any]:
        """Bring target window to front, focus its input field if needed, paste dictated text, and optionally press Enter."""
        import pyautogui
        import pyperclip
        import win32gui

        payload = str(text or "").strip()
        if not payload:
            return {"message": "No text provided to type."}

        hwnd = None
        win_label = target_window.strip()
        if win_label:
            hwnd, title = find_window(win_label)
            if not hwnd:
                return {"message": f"No visible window matching '{win_label}' was found."}
            bring_hwnd_to_front(hwnd)
            time.sleep(0.24)
            win_label = title[:60] or win_label
        else:
            hwnd = win32gui.GetForegroundWindow()
            win_label = (win32gui.GetWindowText(hwnd) or "the active window")[:60] if hwnd else "the active window"

        if focus_input:
            self._ensure_editable_focus(hwnd)

        if clear_first:
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.05)
            pyautogui.press("backspace")

        prev_clip = None
        try:
            prev_clip = pyperclip.paste()
        except Exception:
            prev_clip = None

        try:
            pyperclip.copy(payload)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.1)
        except Exception:
            pyautogui.write(payload, interval=0.012)
        finally:
            if prev_clip is not None:
                try:
                    time.sleep(0.06)
                    pyperclip.copy(prev_clip)
                except Exception:
                    pass

        if press_enter:
            time.sleep(0.1)
            pyautogui.press("enter")

        return {
            "window": win_label,
            "typed_chars": len(payload),
            "entered": press_enter,
            "message": f"Typed prompt into {win_label}{' and pressed Enter' if press_enter else ''}.",
        }

    def press_keys(self, keys: Any) -> Dict[str, Any]:
        import pyautogui

        if isinstance(keys, str):
            raw_parts = [p.strip().lower() for p in keys.replace(" ", "").split("+") if p.strip()]
        elif isinstance(keys, list):
            raw_parts = [str(p).strip().lower() for p in keys if str(p).strip()]
        else:
            raw_parts = []
        if not raw_parts:
            raise ValueError("Specify key or shortcut e.g. 'space', 'enter', 'ctrl+c', 'alt+tab'.")

        mapped = tuple(_KEY_MAP.get(k, k) for k in raw_parts)
        if mapped in _BLOCKED_HOTKEYS:
            raise PermissionError(f"Blocked unsafe system hotkey: {'+'.join(mapped)}")

        if len(mapped) == 1:
            pyautogui.press(mapped[0])
        else:
            pyautogui.hotkey(*mapped)
        return {"message": f"Pressed {'+'.join(mapped)}."}

    def scroll_ui(
        self,
        *,
        direction: str = "down",
        notches: int = 5,
        x: Optional[Any] = None,
        y: Optional[Any] = None,
    ) -> Dict[str, Any]:
        import pyautogui
        import win32gui

        dir_low = (direction or "down").strip().lower()
        wheel_delta = max(1, min(30, abs(int(notches)))) * 120
        signed = wheel_delta if dir_low in {"up", "page_up"} else -wheel_delta

        tx, ty = (int(x), int(y)) if (x is not None and y is not None) else (None, None)
        if tx is None or ty is None:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                try:
                    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                    tx, ty = (left + right) // 2, (top + bottom) // 2
                except Exception:
                    pass
        pyautogui.scroll(signed, x=tx, y=ty)
        return {"message": f"Scrolled {dir_low}."}

    def switch_desktop(self, target: str = "next", desktop_index: Optional[Any] = None) -> Dict[str, Any]:
        """Switch between Windows Virtual Desktops, create a new desktop, or open Task View."""
        import pyautogui

        total, cur = get_virtual_desktop_info()
        t_low = (target or "next").strip().lower()

        if desktop_index is not None:
            want = max(1, int(desktop_index))
            delta = want - cur
            if delta == 0:
                return {"message": f"Already on Desktop {cur} of {total}."}
            key_dir = "right" if delta > 0 else "left"
            for _ in range(min(8, abs(delta))):
                pyautogui.hotkey("win", "ctrl", key_dir)
                time.sleep(0.15)
            return {"message": f"Switched to Desktop {want}."}

        if t_low in {"new", "create"}:
            pyautogui.hotkey("win", "ctrl", "d")
            return {"message": "Created and switched to a new desktop."}
        if t_low in {"close", "remove"}:
            pyautogui.hotkey("win", "ctrl", "f4")
            return {"message": "Closed current virtual desktop."}
        if t_low in {"overview", "task_view", "task view", "all"}:
            pyautogui.hotkey("win", "tab")
            return {"message": "Opened Task View."}
        if t_low == "other":
            direction = "left" if cur > 1 else "right"
            pyautogui.hotkey("win", "ctrl", direction)
            return {"message": f"Switched to Desktop {1 if cur > 1 else 2}."}
        if t_low in {"prev", "previous", "left", "back"}:
            pyautogui.hotkey("win", "ctrl", "left")
            return {"message": f"Switched to previous desktop (now Desktop {max(1, cur - 1)})."}

        # Default: next / right
        if total == 2 and cur == 2 and t_low in {"swap", "switch"}:
            pyautogui.hotkey("win", "ctrl", "left")
            return {"message": "Switched to Desktop 1."}
        pyautogui.hotkey("win", "ctrl", "right")
        return {"message": f"Switched to next desktop (Desktop {min(max(total, cur + 1), cur + 1)})."}

    # --- Native Existing-Chrome / Edge Window Automation (when user already has a browser open) ---

    def _enumerate_browser_tabs_uia(self, hwnd: int) -> List[Dict[str, Any]]:
        import pyautogui
        import uiautomation as auto

        sw, sh = pyautogui.size()
        tabs: List[Dict[str, Any]] = []
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return []
            q: deque[tuple[Any, int]] = deque([(root, 0)])
            visited = 0
            deadline = time.monotonic() + 0.35
            while q and visited < 160 and len(tabs) < 25 and time.monotonic() < deadline:
                ctrl, depth = q.popleft()
                visited += 1
                ctype = getattr(ctrl, "ControlTypeName", "") or ""
                cname = (getattr(ctrl, "Name", "") or "").strip()
                if ctype == "TabItemControl" and cname:
                    try:
                        r = ctrl.BoundingRectangle
                        if r and r.width() >= 10 and r.height() >= 8:
                            cx = int((r.left + r.right) // 2)
                            cy = int((r.top + r.bottom) // 2)
                            if 0 <= cx < sw and 0 <= cy < sh:
                                tabs.append({"index": len(tabs), "title": cname[:68], "x": cx, "y": cy})
                                continue
                    except Exception:
                        pass
                if depth < 6:
                    try:
                        for ch in ctrl.GetChildren():
                            q.append((ch, depth + 1))
                    except Exception:
                        pass
        return tabs

    def _native_switch_tab(self, hwnd: int, tab_index: Optional[Any] = None, query: str = "") -> tuple[bool, str]:
        import pyautogui
        import win32gui

        bring_hwnd_to_front(hwnd)
        time.sleep(0.18)

        tabs = self._enumerate_browser_tabs_uia(hwnd)
        q = (query or "").strip().lower()

        if tab_index is not None:
            idx = int(tab_index)
            if 0 <= idx < len(tabs):
                pyautogui.click(tabs[idx]["x"], tabs[idx]["y"])
                time.sleep(0.18)
                return True, tabs[idx]["title"]
            if 0 <= idx <= 7:
                pyautogui.hotkey("ctrl", str(idx + 1))
                time.sleep(0.18)
                return True, (win32gui.GetWindowText(hwnd) or f"tab {idx + 1}")

        if q:
            for t in tabs:
                if q in t["title"].lower():
                    pyautogui.click(t["x"], t["y"])
                    time.sleep(0.18)
                    return True, t["title"]
            # Fallback: cycle Ctrl+Tab comparing window title if UIA tab strip wasn't matched
            cur_title = (win32gui.GetWindowText(hwnd) or "").lower()
            if q in cur_title:
                return True, win32gui.GetWindowText(hwnd) or q
            for _ in range(min(12, max(6, len(tabs) + 2))):
                pyautogui.hotkey("ctrl", "tab")
                time.sleep(0.14)
                cur_title = (win32gui.GetWindowText(hwnd) or "").lower()
                if q in cur_title:
                    return True, win32gui.GetWindowText(hwnd) or q
            return False, ""

        # No index or query -> advance to next tab cleanly
        pyautogui.hotkey("ctrl", "tab")
        time.sleep(0.18)
        return True, (win32gui.GetWindowText(hwnd) or "next tab")

    def native_browser_inspect(self, hwnd: int, *, prefix: str = "", read_full: bool = False) -> Dict[str, Any]:
        import win32gui

        bring_hwnd_to_front(hwnd)
        time.sleep(0.15)
        title = (win32gui.GetWindowText(hwnd) or "Browser").strip()
        tabs = self._enumerate_browser_tabs_uia(hwnd)

        # Collect UIA web/page elements + clickable WinRT OCR lines in content region
        _, uia_els = self._capture_foreground_uia(hwnd=hwnd)
        filtered = [e for e in uia_els if e["type"] != "TabItem"]
        ocr_data = self._ocr_foreground_region(hwnd, content_offset_y=115)

        merged: List[Dict[str, Any]] = []
        seen_names: set[str] = set()
        for el in filtered[:20]:
            norm = el["name"].lower()
            if norm not in seen_names:
                seen_names.add(norm)
                el_copy = dict(el)
                el_copy["id"] = len(merged) + 1
                merged.append(el_copy)

        for item in (ocr_data.get("lines") or [])[:25]:
            if len(merged) >= 32:
                break
            norm = item["text"].lower()
            if len(norm) < 2 or norm in seen_names:
                continue
            seen_names.add(norm)
            merged.append(
                {
                    "id": len(merged) + 1,
                    "type": "Link/Text",
                    "name": item["text"][:78],
                    "x": item["x"],
                    "y": item["y"],
                }
            )

        with self._lock:
            self._elements = {el["id"]: el for el in merged}

        parts = []
        if prefix:
            parts.append(prefix)
        parts.append(f"Window: {title}")
        if tabs:
            tab_str = " | ".join(
                f"[{t['index']}{'*' if t['title'].lower() in title.lower() else ' '}] {t['title'][:36]}"
                for t in tabs[:10]
            )
            parts.append(f"Open Tabs: {tab_str}")
        if merged:
            parts.append("Interactive Elements (Browser):")
            for el in merged:
                parts.append(f"[{el['id']}] {el['type']} \"{el['name']}\" @ ({el['x']}, {el['y']})")
        max_ocr = 2400 if read_full else 450
        if ocr_data.get("text"):
            parts.append("Visible Page Text:\n" + ocr_data["text"][:max_ocr])

        return {
            "window": title,
            "tabs": tabs,
            "elements": merged,
            "message": "\n".join(parts),
        }

    def native_browser_action(self, hwnd: int, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Operate directly inside the user's already-open Chrome/Edge window (no second browser)."""
        import pyautogui
        import pyperclip
        import win32gui

        act = (action or "inspect").strip().lower()
        p = params or {}

        if act == "list_tabs":
            tabs = self._enumerate_browser_tabs_uia(hwnd)
            if not tabs:
                return {"tabs": [], "message": f"Active Browser Window: {win32gui.GetWindowText(hwnd)}"}
            lines = ["Open Browser Tabs:"] + [f"[{t['index']}] {t['title']}" for t in tabs]
            return {"tabs": tabs, "message": "\n".join(lines)}

        if act == "switch_tab":
            ok, label = self._native_switch_tab(hwnd, tab_index=p.get("tab_index"), query=str(p.get("query", "")))
            if not ok:
                return {"message": f"No open tab matching '{p.get('query', '')}' was found."}
            return self.native_browser_inspect(hwnd, prefix=f"Switched to {label[:45]} tab.")

        if act == "close_tab":
            q = str(p.get("query", "")).strip()
            tidx = p.get("tab_index")
            if q or tidx is not None:
                ok, label = self._native_switch_tab(hwnd, tab_index=tidx, query=q)
                if not ok:
                    return {"message": f"No open '{q}' tab found in browser."}
            else:
                bring_hwnd_to_front(hwnd)
                time.sleep(0.15)
                label = (win32gui.GetWindowText(hwnd) or "current").split(" - ")[0]
            pyautogui.hotkey("ctrl", "w")
            time.sleep(0.18)
            friendly_lbl = label.split(" - ")[0][:40] if label else "current"
            return {"message": f"Closed {friendly_lbl} tab."}

        if act in {"open", "navigate", "goto", "new_tab"}:
            url = normalize_url_or_query(str(p.get("url", "")))
            site = friendly_site_name(url)
            parsed = urllib.parse.urlparse(url)
            is_root = act == "open" and parsed.path in {"", "/"} and not parsed.query
            if is_root and not p.get("new_tab") and site:
                ok, label = self._native_switch_tab(hwnd, query=site.lower())
                if ok:
                    return {"friendly": f"Switched to {site}.", "message": f"Switched to existing {label[:45]} tab."}
            bring_hwnd_to_front(hwnd)
            time.sleep(0.18)
            if act in {"open", "new_tab"} or p.get("new_tab"):
                pyautogui.hotkey("ctrl", "t")
                time.sleep(0.18)
            else:
                pyautogui.hotkey("ctrl", "l")
                time.sleep(0.12)
            if p.get("url"):
                pyperclip.copy(url)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.06)
                pyautogui.press("enter")
                time.sleep(0.75)
                return self.native_browser_inspect(hwnd, prefix=f"Opened {site}.")
            return {"friendly": "Opened new tab.", "message": "Opened a new browser tab."}

        if act == "search_in_tab":
            query = str(p.get("query", "")).strip()
            site = str(p.get("site", "")).strip().lower()
            if not query:
                return {"message": "Specify a search query."}
            bring_hwnd_to_front(hwnd)
            time.sleep(0.18)
            if site == "youtube":
                if p.get("autoplay"):
                    from ultron.node.browser import resolve_youtube_top_video

                    video_url = resolve_youtube_top_video(query)
                    ok, _ = self._native_switch_tab(hwnd, query="youtube")
                    if not ok:
                        pyautogui.hotkey("ctrl", "t")
                        time.sleep(0.18)
                    pyautogui.hotkey("ctrl", "l")
                    time.sleep(0.12)
                    pyperclip.copy(video_url)
                    pyautogui.hotkey("ctrl", "v")
                    time.sleep(0.06)
                    pyautogui.press("enter")
                    return {"friendly": f"Playing {query} on YouTube.", "message": f"Now playing {query} on YouTube."}
                ok, _ = self._native_switch_tab(hwnd, query="youtube")
                if ok:
                    pyautogui.press("/")
                    time.sleep(0.15)
                    pyautogui.hotkey("ctrl", "a")
                    pyperclip.copy(query)
                    pyautogui.hotkey("ctrl", "v")
                    time.sleep(0.08)
                    pyautogui.press("enter")
                    time.sleep(0.85)
                    return self.native_browser_inspect(hwnd, prefix=f"Searched YouTube for {query}.")
                # No YouTube tab open yet: open inside current tab
                pyautogui.hotkey("ctrl", "l")
                time.sleep(0.12)
                pyperclip.copy(f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}")
                pyautogui.hotkey("ctrl", "v")
                pyautogui.press("enter")
                time.sleep(0.85)
                return self.native_browser_inspect(hwnd, prefix=f"Searched YouTube for {query}.")

            pyautogui.hotkey("ctrl", "l")
            time.sleep(0.12)
            pyperclip.copy(f"https://www.google.com/search?q={urllib.parse.quote(query)}")
            pyautogui.hotkey("ctrl", "v")
            pyautogui.press("enter")
            time.sleep(0.75)
            return self.native_browser_inspect(hwnd, prefix=f"Searched for {query}.")

        if act in {"inspect", "read_page"}:
            return self.native_browser_inspect(hwnd, read_full=(act == "read_page"))

        if act == "click":
            bring_hwnd_to_front(hwnd)
            eid = p.get("element_id")
            text = str(p.get("text", "") or p.get("target", ""))
            with self._lock:
                has_cache = bool(self._elements)
            if not has_cache:
                self.native_browser_inspect(hwnd)
            res = self.click_ui(
                element_id=eid,
                name=text,
                button=str(p.get("button", "left")),
                clicks=2 if p.get("double_click") else 1,
            )
            time.sleep(0.65)
            return self.native_browser_inspect(hwnd, prefix=res["message"])

        if act == "type":
            bring_hwnd_to_front(hwnd)
            txt = str(p.get("text", ""))
            eid = p.get("element_id")
            target = str(p.get("target", ""))
            submit = bool(p.get("submit", False))
            if eid is None and not target and "youtube" in (win32gui.GetWindowText(hwnd) or "").lower():
                pyautogui.press("/")
                time.sleep(0.12)
                clear = True
            else:
                clear = bool(p.get("clear", True))
            self.type_text(
                txt,
                element_id=eid,
                target_name=target,
                press_enter=submit,
                clear_first=clear,
            )
            time.sleep(0.6 if submit else 0.2)
            return self.native_browser_inspect(hwnd, prefix="Typed text.")

        if act == "press_key":
            bring_hwnd_to_front(hwnd)
            time.sleep(0.12)
            key = str(p.get("key", "enter"))
            res = self.press_keys(key)
            time.sleep(0.25)
            return self.native_browser_inspect(hwnd, prefix=res["message"])

        if act == "scroll":
            bring_hwnd_to_front(hwnd)
            time.sleep(0.12)
            direction = str(p.get("direction", "down")).lower().strip()
            if direction == "top":
                pyautogui.hotkey("ctrl", "home")
            elif direction == "bottom":
                pyautogui.hotkey("ctrl", "end")
            else:
                notches = max(3, min(20, abs(int(p.get("amount", 650))) // 100))
                self.scroll_ui(direction=direction, notches=notches)
            time.sleep(0.25)
            return self.native_browser_inspect(hwnd, prefix=f"Scrolled {direction}.")

        if act == "back":
            bring_hwnd_to_front(hwnd)
            pyautogui.hotkey("alt", "left")
            time.sleep(0.55)
            return self.native_browser_inspect(hwnd, prefix="Navigated back.")

        if act == "forward":
            bring_hwnd_to_front(hwnd)
            pyautogui.hotkey("alt", "right")
            time.sleep(0.55)
            return self.native_browser_inspect(hwnd, prefix="Navigated forward.")

        if act in {"reload", "refresh"}:
            bring_hwnd_to_front(hwnd)
            pyautogui.hotkey("ctrl", "r")
            time.sleep(0.65)
            return self.native_browser_inspect(hwnd, prefix="Reloaded page.")

        return self.native_browser_inspect(hwnd)
