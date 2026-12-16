"""CLI entry points: `ultron`, `ultron-hub`, `ultron-node`, `ultron-widget`, `ultron-cli`, `ultron-shortcuts`."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from ultron.config import Settings, get_settings
from ultron.hub.app import create_app
from ultron.logging_setup import get_logger, setup_logging
from ultron.node.client import DeviceNodeClient


async def _serve_hub_and_node(
    settings: Settings,
    *,
    no_voice: bool = False,
    call_mode: bool = False,
    server_holder: dict | None = None,
) -> None:
    log = get_logger("ultron.cli")
    app = create_app(settings)

    config = uvicorn.Config(
        app,
        host=settings.ultron_host,
        port=settings.ultron_port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    if server_holder is not None:
        server_holder["server"] = server
    node = DeviceNodeClient(settings, enable_voice=not no_voice, call_mode=call_mode)

    log.info("HUD / PWA URL: http://127.0.0.1:%d/?token=%s", settings.ultron_port, settings.ultron_auth_token)

    async def _start_node_delayed():
        await asyncio.sleep(0.8)
        await node.run()

    node_task = asyncio.create_task(_start_node_delayed(), name="ultron-local-node")
    try:
        await server.serve()
    finally:
        node.stop()
        node_task.cancel()
        try:
            await node_task
        except asyncio.CancelledError:
            pass


def _acquire_single_instance_mutex(name: str = "Local\\ULTRON_Edge_Widget_Mutex"):
    """Return (mutex_handle, already_running) cleanly on Win32 to prevent duplicate processes."""
    if sys.platform != "win32":
        return None, False
    try:
        import win32api
        import win32event
        import winerror

        handle = win32event.CreateMutex(None, False, name)
        already = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
        return handle, already
    except Exception:
        return None, False


def main_all() -> None:
    parser = argparse.ArgumentParser(
        description="Run ULTRON Edge/Local Node + Floating Crimson Orb & Windows Taskbar Tray."
    )
    parser.add_argument("--local", action="store_true", help="Force local FastAPI Hub instead of ULTRON_HUB_URL.")
    parser.add_argument("--no-voice", action="store_true", help="Disable local microphone capture.")
    parser.add_argument("--call", action="store_true", help="Continuous hands-free call mode without wake word.")
    parser.add_argument("--wake-only", action="store_true", help="Require wake word instead of continuous hands-free mode.")
    parser.add_argument("--no-widget", action="store_true", help="Run headless without launching the floating desktop HUD.")
    parser.add_argument(
        "--hud",
        action="store_true",
        help="Start expanded into full ULTRON HUD panel (default: pure circular Orb).",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Start silently minimized in the Windows Taskbar Tray (click tray icon to activate).",
    )
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)
    port_file = settings.data_dir / "widget_ctrl.port"

    use_widget = settings.show_widget and not args.no_widget
    _mutex_handle = None
    if use_widget:
        from ultron.widget.hud import try_activate_existing_instance

        _mutex_handle, already_running = _acquire_single_instance_mutex()
        if already_running:
            if args.tray:
                return
            deadline = time.monotonic() + 4.5
            while time.monotonic() < deadline:
                if try_activate_existing_instance(port_file, command="SHOW_HUD" if args.hud else "ACTIVATE"):
                    return
                time.sleep(0.15)
            return

    hands_free = args.call or (use_widget and not args.tray and not args.wake_only)
    use_edge = bool(settings.ultron_hub_url.strip()) and not args.local
    if use_edge:
        node = DeviceNodeClient(
            settings,
            hub_ws_url=settings.resolved_hub_ws_url,
            enable_voice=not args.no_voice,
            call_mode=hands_free,
        )
        if not use_widget:
            try:
                asyncio.run(node.run())
            except KeyboardInterrupt:
                pass
            return

        bg_thread = threading.Thread(
            target=lambda: asyncio.run(node.run()),
            name="ultron-edge-node-runtime",
            daemon=True,
        )
        bg_thread.start()

        from ultron.widget.hud import launch_widget

        try:
            launch_widget(
                settings.resolved_hub_http_url,
                settings.ultron_auth_token,
                start_mode="hud" if args.hud else "orb",
                start_hidden=args.tray,
                control_port_file=port_file,
                on_listen=node.trigger_listen_now,
                on_closed=node.stop,
            )
        except KeyboardInterrupt:
            node.stop()
        bg_thread.join(timeout=3.0)
        return

    if not use_widget:
        try:
            asyncio.run(_serve_hub_and_node(settings, no_voice=args.no_voice, call_mode=hands_free))
        except KeyboardInterrupt:
            pass
        return

    holder: dict = {}
    bg_thread = threading.Thread(
        target=lambda: asyncio.run(
            _serve_hub_and_node(settings, no_voice=args.no_voice, call_mode=hands_free, server_holder=holder)
        ),
        name="ultron-hub-runtime",
        daemon=True,
    )
    bg_thread.start()

    def _shutdown() -> None:
        srv = holder.get("server")
        if srv is not None:
            srv.should_exit = True

    from ultron.widget.hud import launch_widget

    host = "127.0.0.1" if settings.ultron_host in {"0.0.0.0", "::"} else settings.ultron_host
    hub_url = f"http://{host}:{settings.ultron_port}"
    try:
        launch_widget(
            hub_url,
            settings.ultron_auth_token,
            start_mode="hud" if args.hud else "orb",
            start_hidden=args.tray,
            control_port_file=port_file,
            on_closed=_shutdown,
        )
    except KeyboardInterrupt:
        _shutdown()
    bg_thread.join(timeout=3.0)


def main_widget() -> None:
    parser = argparse.ArgumentParser(description="Launch the floating ULTRON HUD Widget connected to a Hub.")
    parser.add_argument("--hub", default="", help="Hub HTTP URL e.g. http://127.0.0.1:8765")
    parser.add_argument("--hud", action="store_true", help="Start expanded as full ULTRON HUD panel (default: pure circular Orb).")
    parser.add_argument("--tray", action="store_true", help="Start hidden in Windows Taskbar Tray.")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)
    hub_url = (args.hub or settings.resolved_hub_http_url).rstrip("/")

    from ultron.widget.hud import launch_widget

    launch_widget(
        hub_url,
        settings.ultron_auth_token,
        start_mode="hud" if args.hud else "orb",
        start_hidden=args.tray,
        control_port_file=settings.data_dir / "widget_ctrl.port",
    )


def main_hub() -> None:
    settings = get_settings()
    app = create_app(settings)
    print(f"ULTRON Hub PWA: http://127.0.0.1:{settings.ultron_port}/?token={settings.ultron_auth_token}")
    uvicorn.run(app, host=settings.ultron_host, port=settings.ultron_port)


def main_node() -> None:
    parser = argparse.ArgumentParser(description="Connect this device as a ULTRON satellite node.")
    parser.add_argument("--hub", default="", help="WebSocket URL e.g. ws://192.168.1.10:8765/ws")
    parser.add_argument("--no-voice", action="store_true", help="Run OS RPC adapter only without microphone.")
    parser.add_argument("--call", action="store_true", help="Continuous hands-free call mode without wake word.")
    args = parser.parse_args()
    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)
    ws_url = args.hub or settings.resolved_hub_ws_url
    node = DeviceNodeClient(settings, hub_ws_url=ws_url, enable_voice=not args.no_voice, call_mode=args.call)
    try:
        asyncio.run(node.run())
    except KeyboardInterrupt:
        pass


def main_chat() -> None:
    settings = get_settings()
    base = settings.resolved_hub_http_url
    headers = {"Authorization": f"Bearer {settings.ultron_auth_token}"}

    print("ULTRON CLI — type message or /devices, /offline, /online, /quit")
    with httpx.Client(timeout=30.0) as client:
        while True:
            try:
                line = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in {"/quit", "/exit", "exit"}:
                break
            if line == "/devices":
                r = client.get(f"{base}/api/devices", headers=headers)
                print(r.json())
                continue
            if line == "/offline":
                line = "offline mode"
            elif line == "/online":
                line = "online mode"

            try:
                r = client.post(
                    f"{base}/api/chat",
                    headers=headers,
                    json={"message": line, "device_id": settings.resolved_device_id, "channel": "cli"},
                )
                data = r.json()
                print(f"ultron [{data.get('engine')}]> {data.get('text')}")
                if data.get("pending_confirmation"):
                    ans = input("confirm (yes/no)> ").strip().lower()
                    c = client.post(
                        f"{base}/api/confirm",
                        headers=headers,
                        json={
                            "confirm_id": data["pending_confirmation"]["id"],
                            "approved": ans in {"y", "yes", "confirm"},
                        },
                    )
                    print(f"ultron> {c.json().get('text')}")
            except Exception as exc:
                print(f"error: {exc} (is `ultron` or `ultron-hub` running?)", file=sys.stderr)


def main_shortcuts() -> None:
    """Create Windows Start Menu, Desktop, and optional Startup Tray shortcuts for 1-click ULTRON activation."""
    if sys.platform != "win32":
        print("Windows shortcuts are only supported on win32.", file=sys.stderr)
        sys.exit(1)

    parser = argparse.ArgumentParser(description="Install Windows shortcuts and optional Startup Tray entry for ULTRON.")
    parser.add_argument("--startup", action="store_true", help="Install silent ULTRON Tray auto-start at Windows login.")
    parser.add_argument("--remove-startup", action="store_true", help="Remove ULTRON Tray auto-start from Startup.")
    args = parser.parse_args()

    import win32com.client

    settings = get_settings()
    root = settings.base_dir
    pyw = Path(sys.executable).parent / "pythonw.exe"
    target = str(pyw if pyw.exists() else Path(sys.executable))
    ico = root / "ultron" / "web" / "ultron.ico"
    shell = win32com.client.Dispatch("WScript.Shell")

    def _write_lnk(lnk_path: Path, cmd_args: str, desc: str) -> None:
        lnk_path.parent.mkdir(parents=True, exist_ok=True)
        sc = shell.CreateShortcut(str(lnk_path))
        sc.TargetPath = target
        sc.Arguments = cmd_args
        sc.WorkingDirectory = str(root)
        sc.Description = desc
        if ico.exists():
            sc.IconLocation = f"{ico},0"
        sc.Save()

    appdata = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    start_menu = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "ULTRON.lnk"
    startup_lnk = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "ULTRON Tray.lnk"
    desktop_lnk = Path(shell.SpecialFolders("Desktop")) / "ULTRON.lnk"

    _write_lnk(start_menu, "-m ultron.cli", "Launch or Activate ULTRON Orb & Voice Node")
    _write_lnk(desktop_lnk, "-m ultron.cli", "Launch or Activate ULTRON Orb & Voice Node")
    print(f"Created Start Menu shortcut: {start_menu}")
    print(f"Created Desktop shortcut: {desktop_lnk}")

    if args.remove_startup and startup_lnk.exists():
        startup_lnk.unlink()
        print(f"Removed Startup entry: {startup_lnk}")
    elif args.startup:
        _write_lnk(startup_lnk, "-m ultron.cli --tray", "Start ULTRON silently in the Windows Taskbar Tray")
        print(f"Created Startup Tray entry: {startup_lnk}")


if __name__ == "__main__":
    main_all()
