"""Multi-device WebSocket registry, presence tracking, and remote RPC dispatcher."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from ultron.logging_setup import get_logger

log = get_logger("ultron.registry")


@dataclass
class DeviceConnection:
    device_id: str
    name: str
    platform: str
    location: str
    capabilities: List[str]
    websocket: WebSocket
    kind: str = "node"  # "node" (OS agent) or "ui" (PWA dashboard)
    connected_at: str = field(default_factory=lambda: datetime.now().isoformat())
    last_seen: str = field(default_factory=lambda: datetime.now().isoformat())
    stats: Dict[str, Any] = field(default_factory=dict)


class DeviceRegistry:
    """Tracks connected multi-device nodes & UI clients and routes remote RPC calls."""

    def __init__(self) -> None:
        self._devices: Dict[str, DeviceConnection] = {}
        self._pending_rpc: Dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()

    async def register(
        self,
        *,
        device_id: str,
        name: str,
        platform: str,
        location: str,
        capabilities: List[str],
        websocket: WebSocket,
        kind: str = "node",
    ) -> DeviceConnection:
        async with self._lock:
            conn = DeviceConnection(
                device_id=device_id,
                name=name or device_id,
                platform=platform or "unknown",
                location=location or "default",
                capabilities=list(capabilities or []),
                websocket=websocket,
                kind=kind,
            )
            self._devices[device_id] = conn
            log.info("Registered %s '%s' (%s @ %s) caps=%s", kind, device_id, platform, location, capabilities)
            return conn

    async def unregister(self, device_id: str) -> None:
        async with self._lock:
            removed = self._devices.pop(device_id, None)
            if removed:
                log.info("Disconnected device '%s'", device_id)

    def heartbeat(self, device_id: str, stats: Optional[Dict[str, Any]] = None) -> None:
        conn = self._devices.get(device_id)
        if conn:
            conn.last_seen = datetime.now().isoformat()
            if stats:
                conn.stats = stats

    def list_devices(self, *, include_ui: bool = False) -> List[Dict[str, Any]]:
        out = []
        for conn in self._devices.values():
            if not include_ui and conn.kind == "ui":
                continue
            out.append(
                {
                    "device_id": conn.device_id,
                    "name": conn.name,
                    "platform": conn.platform,
                    "location": conn.location,
                    "capabilities": conn.capabilities,
                    "kind": conn.kind,
                    "connected_at": conn.connected_at,
                    "last_seen": conn.last_seen,
                    "stats": conn.stats,
                }
            )
        return out

    def resolve_device(
        self, target: Optional[str] = None, fallback_id: Optional[str] = None
    ) -> Optional[DeviceConnection]:
        nodes = [c for c in self._devices.values() if c.kind == "node"]
        if not nodes:
            return None

        if target:
            q = target.strip().lower()
            for c in nodes:
                if c.device_id.lower() == q or c.name.lower() == q or c.location.lower() == q:
                    return c
            for c in nodes:
                if q in c.device_id.lower() or q in c.name.lower() or q in c.location.lower():
                    return c
            return None

        if fallback_id and fallback_id in self._devices and self._devices[fallback_id].kind == "node":
            return self._devices[fallback_id]
        # Prefer first OS node when triggered from Web PWA / Telegram / MCP
        return nodes[0]

    async def call_rpc(
        self,
        device_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 15.0,
    ) -> Any:
        conn = self._devices.get(device_id)
        if not conn:
            raise RuntimeError(f"Device '{device_id}' is not connected.")

        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_rpc[req_id] = fut

        try:
            await conn.websocket.send_json(
                {
                    "type": "rpc_request",
                    "req_id": req_id,
                    "action": action,
                    "params": params or {},
                }
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_rpc.pop(req_id, None)

    def complete_rpc(self, req_id: str, *, ok: bool, result: Any = None, error: str = "") -> None:
        fut = self._pending_rpc.get(req_id)
        if not fut or fut.done():
            return
        if ok:
            fut.set_result(result)
        else:
            fut.set_exception(RuntimeError(error or "Remote RPC error"))

    async def broadcast(
        self, event: Dict[str, Any], *, target_device_id: str = "", exclude_device_id: str = ""
    ) -> None:
        targets = (
            [self._devices[target_device_id]]
            if target_device_id and target_device_id in self._devices
            else list(self._devices.values())
        )
        for conn in list(targets):
            if exclude_device_id and conn.device_id == exclude_device_id:
                continue
            try:
                await conn.websocket.send_json(event)
            except Exception:
                pass
