"""MCP Server (`jarvis-mcp`): expose JARVIS multi-device RPC, memory, calendar, and chat to Hermes/Claude/IDEs."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

import httpx
from mcp.server.mcpserver import MCPServer

from jarvis.config import get_settings

mcp = MCPServer("jarvis-hub")


def _hub_url() -> str:
    s = get_settings()
    host = "127.0.0.1" if s.jarvis_host in {"0.0.0.0", "::"} else s.jarvis_host
    return f"http://{host}:{s.jarvis_port}"


def _headers() -> Dict[str, str]:
    s = get_settings()
    return {"Authorization": f"Bearer {s.jarvis_auth_token}"}


@mcp.tool()
async def jarvis_ask(message: str, device_id: str = "", session_id: str = "hermes-mcp") -> str:
    """Send a natural-language request to JARVIS Hub (uses Groq or offline fallback)."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{_hub_url()}/api/chat",
            headers=_headers(),
            json={"message": message, "device_id": device_id, "session_id": session_id, "channel": "mcp"},
        )
        resp.raise_for_status()
        return json.dumps(resp.json(), indent=2)


@mcp.tool()
async def jarvis_list_devices() -> str:
    """List all connected JARVIS multi-device nodes (Windows/Linux/macOS/Web)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{_hub_url()}/api/devices", headers=_headers())
        resp.raise_for_status()
        return json.dumps(resp.json(), indent=2)


@mcp.tool()
async def jarvis_control_device(
    action: str,
    target_device: str = "",
    params: Optional[Dict[str, Any]] = None,
    confirm: bool = False,
) -> str:
    """Trigger a remote OS action on a connected JARVIS device node."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{_hub_url()}/api/devices/rpc",
            headers=_headers(),
            json={
                "target_device": target_device,
                "action": action,
                "params": params or {},
                "confirm": confirm,
            },
        )
        resp.raise_for_status()
        return json.dumps(resp.json(), indent=2)


@mcp.tool()
async def jarvis_memory_search(query: str = "") -> str:
    """Search JARVIS SQLite FTS5 notes and past conversations."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{_hub_url()}/api/memory",
            headers=_headers(),
            params={"q": query},
        )
        resp.raise_for_status()
        return json.dumps(resp.json(), indent=2)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
