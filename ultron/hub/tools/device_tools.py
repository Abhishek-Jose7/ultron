"""Multi-device discovery and remote OS RPC tools."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from ultron.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


async def list_devices(*, ctx: ToolContext) -> str:
    devices = ctx.registry.list_devices()
    if not devices:
        return "No device nodes are currently connected."
    lines = ["Connected ULTRON devices:"]
    for d in devices:
        caps = ", ".join(d.get("capabilities", [])) or "chat"
        lines.append(
            f"- {d['device_id']} ({d['name']} | {d['platform']} | location={d['location']} | caps={caps})"
        )
    return "\n".join(lines)


async def _invoke_node_rpc(
    action: str,
    params: Optional[Dict[str, Any]],
    target_device: str,
    ctx: ToolContext,
) -> str:
    node = ctx.registry.resolve_device(target_device or None, fallback_id=ctx.source_device_id)
    if not node:
        return (
            f"No online device matched '{target_device or ctx.source_device_id}' with OS control capabilities. "
            "Start `ultron` or `ultron-node` on that device first."
        )
    result = await ctx.registry.call_rpc(node.device_id, action, params or {})
    if isinstance(result, dict):
        return json.dumps(result, indent=2) if "cpu_percent" in result else str(result.get("message", result))
    return str(result)


async def control_device(
    action: str,
    target_device: str = "",
    params: Optional[Dict[str, Any]] = None,
    *,
    ctx: ToolContext,
) -> str:
    """Execute a safe OS capability on the target or originating device node."""
    allowed_safe = {
        "get_system_info",
        "get_volume",
        "set_volume",
        "adjust_volume",
        "mute",
        "unmute",
        "open_app",
        "open_url",
        "focus_window",
        "search_in_tab",
        "take_screenshot",
        "get_clipboard",
        "set_clipboard",
        "lock_system",
        "cancel_shutdown",
        "speak",
        "start_dictation",
    }
    if action not in allowed_safe:
        return f"Action '{action}' must use device_destructive_action, browser_use, or desktop_use."
    return await _invoke_node_rpc(action, params, target_device, ctx)


async def browser_use(
    action: str,
    url: str = "",
    element_id: Optional[int] = None,
    text: str = "",
    target: str = "",
    key: str = "",
    direction: Optional[str] = None,
    amount: Optional[int] = None,
    submit: bool = False,
    new_tab: bool = False,
    tab_index: Optional[int] = None,
    query: str = "",
    site: str = "",
    value: str = "",
    target_device: str = "",
    *,
    ctx: ToolContext,
) -> str:
    """Control a real interactive Chrome browser like a user (open, inspect DOM, click, type, scroll, tabs)."""
    payload_params: Dict[str, Any] = {
        "url": url,
        "element_id": element_id,
        "text": text,
        "target": target,
        "key": key,
        "direction": direction,
        "amount": amount,
        "submit": submit,
        "new_tab": new_tab,
        "tab_index": tab_index,
        "query": query,
        "site": site,
        "value": value,
    }
    cleaned = {k: v for k, v in payload_params.items() if v not in ("", None, False)}
    return await _invoke_node_rpc("browser_action", {"action": action, "params": cleaned}, target_device, ctx)


async def desktop_use(
    action: str,
    target_window: str = "",
    element_id: Optional[int] = None,
    name: str = "",
    text: str = "",
    keys: str = "",
    direction: Optional[str] = None,
    notches: Optional[int] = None,
    desktop_index: Optional[int] = None,
    x: Optional[int] = None,
    y: Optional[int] = None,
    to_x: Optional[int] = None,
    to_y: Optional[int] = None,
    op: str = "focus",
    press_enter: bool = False,
    clear_first: bool = False,
    include_ocr: bool = False,
    button: str = "left",
    clicks: int = 1,
    target_device: str = "",
    *,
    ctx: ToolContext,
) -> str:
    """Inspect active windows/UI controls/OCR and perform real mouse, keyboard, window, and Virtual Desktop actions."""
    payload_params: Dict[str, Any] = {
        "target_window": target_window,
        "target": target_window or name or direction,
        "element_id": element_id,
        "name": name,
        "text": text,
        "keys": keys,
        "direction": direction,
        "notches": notches,
        "desktop_index": desktop_index,
        "x": x,
        "y": y,
        "to_x": to_x,
        "to_y": to_y,
        "op": op,
        "press_enter": press_enter,
        "clear_first": clear_first,
        "include_ocr": include_ocr,
        "button": button,
        "clicks": clicks,
    }
    cleaned = {k: v for k, v in payload_params.items() if v not in ("", None, False)}
    return await _invoke_node_rpc("desktop_action", {"action": action, "params": cleaned}, target_device, ctx)


async def device_destructive_action(
    action: str,
    target_device: str = "",
    params: Optional[Dict[str, Any]] = None,
    *,
    ctx: ToolContext,
) -> str:
    """Execute destructive power or process termination actions (requires user confirmation)."""
    allowed_destructive = {"shutdown_system", "restart_system", "sleep_system", "close_app"}
    if action not in allowed_destructive:
        return f"Unsupported destructive action '{action}'."
    return await _invoke_node_rpc(action, params, target_device, ctx)


def register_device_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="list_devices",
            description="List all connected ULTRON device nodes, locations, platforms, and capabilities.",
            parameters={"type": "object", "properties": {}},
            handler=list_devices,
            category="device",
        )
    )
    registry.register(
        ToolSpec(
            name="control_device",
            description=(
                "Run an OS action on the active or named device node: "
                "get_system_info, get_volume, set_volume(level), adjust_volume(delta), mute, unmute, "
                "open_app(app_name), open_url(url), focus_window(target), "
                "search_in_tab(query, site='youtube'|''), "
                "take_screenshot, get_clipboard, set_clipboard(text), lock_system, cancel_shutdown, speak(text)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "get_system_info",
                            "get_volume",
                            "set_volume",
                            "adjust_volume",
                            "mute",
                            "unmute",
                            "open_app",
                            "open_url",
                            "focus_window",
                            "search_in_tab",
                            "take_screenshot",
                            "get_clipboard",
                            "set_clipboard",
                            "lock_system",
                            "cancel_shutdown",
                            "speak",
                            "start_dictation",
                        ],
                    },
                    "target_device": {
                        "type": "string",
                        "description": "Device ID, name, or location (leave blank for current/default PC)",
                    },
                    "params": {
                        "type": "object",
                        "description": "Action parameters e.g. {'level': 40}, {'app_name': 'vscode'}, {'url': 'https://youtube.com'}",
                    },
                },
                "required": ["action"],
            },
            handler=control_device,
            category="device",
        )
    )
    registry.register(
        ToolSpec(
            name="browser_use",
            description=(
                "Operate a real interactive Chrome browser like a human user. Every navigation/click/type/scroll "
                "returns the live URL, open tabs, page text excerpt, and numbered Interactive Elements [1]..[N]. "
                "Workflow: call open/inspect first to see element IDs [1]..[N], then call click(element_id=...), "
                "type(element_id=..., text=..., submit=True), press_key, scroll, switch_tab, etc."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "open",
                            "navigate",
                            "inspect",
                            "read_page",
                            "search_in_tab",
                            "click",
                            "type",
                            "press_key",
                            "scroll",
                            "back",
                            "forward",
                            "reload",
                            "select_option",
                            "hover",
                            "list_tabs",
                            "switch_tab",
                            "new_tab",
                            "close_tab",
                            "wait",
                        ],
                    },
                    "url": {"type": "string", "description": "URL, domain, or search phrase for open/navigate/new_tab."},
                    "element_id": {"type": "integer", "description": "Numeric element ID [N] from the latest page snapshot."},
                    "text": {"type": "string", "description": "Text to type, or visible button/link text when clicking by name."},
                    "target": {"type": "string", "description": "Placeholder or label hint for typing into a field."},
                    "key": {"type": "string", "description": "Key or combo for press_key e.g. 'Enter', 'Space', 'k', 'f', 'Escape', 'ctrl+l'."},
                    "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"]},
                    "amount": {"type": "integer", "description": "Scroll pixels (default 650)."},
                    "submit": {"type": "boolean", "description": "Press Enter after typing."},
                    "new_tab": {"type": "boolean", "description": "Force opening in a new tab."},
                    "tab_index": {"type": "integer", "description": "Zero-based tab index for switch_tab/close_tab/inspect."},
                    "query": {"type": "string", "description": "Search query for search_in_tab, or title/URL substring for switch_tab/close_tab."},
                    "site": {"type": "string", "description": "Optional site hint e.g. 'youtube' for search_in_tab."},
                    "value": {"type": "string", "description": "Option label/value for select_option."},
                    "target_device": {"type": "string"},
                },
                "required": ["action"],
            },
            handler=browser_use,
            category="device",
        )
    )
    registry.register(
        ToolSpec(
            name="desktop_use",
            description=(
                "Inspect and control ANY open Windows desktop application or screen like a user: "
                "list open windows, inspect UI Automation controls [1]..[N] (plus optional screen OCR), "
                "click UI elements or (x, y) coordinates, type Unicode text, press hotkeys/media keys "
                "(e.g. 'ctrl+c', 'alt+tab', 'playpause', 'space'), scroll, drag, or arrange/minimize/maximize windows."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "list_windows",
                            "inspect_screen",
                            "read_screen",
                            "click_ui",
                            "type_text",
                            "type_in_window",
                            "press_keys",
                            "scroll_ui",
                            "move_or_drag",
                            "window_action",
                            "switch_desktop",
                        ],
                    },
                    "target_window": {"type": "string", "description": "Window/app name/title OR desktop direction ('next','prev','other','new','overview')."},
                    "element_id": {"type": "integer", "description": "Control ID [N] returned by inspect_screen."},
                    "name": {"type": "string", "description": "Visible control label/button name for click_ui/type_text."},
                    "text": {"type": "string", "description": "Text to type."},
                    "keys": {"type": "string", "description": "Key or hotkey combo e.g. 'ctrl+s', 'alt+tab', 'playpause', 'nexttrack', 'enter'."},
                    "direction": {"type": "string", "enum": ["down", "up", "next", "prev", "other", "new", "overview"]},
                    "notches": {"type": "integer", "description": "Scroll wheel notches (default 5)."},
                    "desktop_index": {"type": "integer", "description": "1-based Windows Virtual Desktop number (e.g. 1, 2, 3) for switch_desktop."},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "to_x": {"type": "integer"},
                    "to_y": {"type": "integer"},
                    "op": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "snap_left", "snap_right"]},
                    "press_enter": {"type": "boolean"},
                    "clear_first": {"type": "boolean"},
                    "include_ocr": {"type": "boolean", "description": "Also read text on screen via Windows OCR."},
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {"type": "integer"},
                    "target_device": {"type": "string"},
                },
                "required": ["action"],
            },
            handler=desktop_use,
            category="device",
        )
    )
    registry.register(
        ToolSpec(
            name="device_destructive_action",
            description=(
                "Shutdown, restart, sleep a device, or close a running application. "
                "Always requires user confirmation."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["shutdown_system", "restart_system", "sleep_system", "close_app"],
                    },
                    "target_device": {"type": "string"},
                    "params": {"type": "object", "description": "e.g. {'app_name': 'notepad'} or {'delay': 60}"},
                },
                "required": ["action"],
            },
            handler=device_destructive_action,
            requires_confirmation=True,
            category="device",
        )
    )
