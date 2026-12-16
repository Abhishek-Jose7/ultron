"""CLI entry points: `ultron`, `ultron-hub`, `ultron-node`, `ultron-widget`, `ultron-cli`."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading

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


def main_all() -> None:
    parser = argparse.ArgumentParser(description="Run ULTRON Hub + local Voice/OS node + Floating Stark HUD Widget.")
    parser.add_argument("--no-voice", action="store_true", help="Disable local microphone capture.")
    parser.add_argument("--call", action="store_true", help="Continuous hands-free call mode without wake word.")
    parser.add_argument("--no-widget", action="store_true", help="Run headless without launching the floating desktop HUD.")
    parser.add_argument("--hud", action="store_true", help="Start desktop widget expanded into full Stark HUD panel (default: pure circular Orb).")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)

    use_widget = settings.show_widget and not args.no_widget
    if not use_widget:
        try:
            asyncio.run(_serve_hub_and_node(settings, no_voice=args.no_voice, call_mode=args.call))
        except KeyboardInterrupt:
            pass
        return

    holder: dict = {}
    bg_thread = threading.Thread(
        target=lambda: asyncio.run(
            _serve_hub_and_node(settings, no_voice=args.no_voice, call_mode=args.call, server_holder=holder)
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
            on_closed=_shutdown,
        )
    except KeyboardInterrupt:
        _shutdown()
    bg_thread.join(timeout=3.0)


def main_widget() -> None:
    parser = argparse.ArgumentParser(description="Launch the floating Tony Stark HUD Widget connected to a Hub.")
    parser.add_argument("--hub", default="", help="Hub HTTP URL e.g. http://127.0.0.1:8765")
    parser.add_argument("--hud", action="store_true", help="Start expanded as full Stark HUD panel (default: pure circular Orb).")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.logs_dir, level=settings.log_level, debug=settings.debug)
    hub_url = (args.hub or settings.resolved_hub_http_url).rstrip("/")

    from ultron.widget.hud import launch_widget

    launch_widget(hub_url, settings.ultron_auth_token, start_mode="hud" if args.hud else "orb")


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
