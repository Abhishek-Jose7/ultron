"""MCP Client: mount external MCP servers (e.g., Hermes cua-driver, filesystem, GitHub) into JARVIS."""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Dict, List

from jarvis.hub.tools.base import ToolContext, ToolRegistry, ToolSpec
from jarvis.logging_setup import get_logger

log = get_logger("jarvis.mcp.client")


class MCPClientManager:
    """Connects to configured stdio MCP servers and registers their tools into ToolRegistry."""

    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self._stack = AsyncExitStack()
        self._sessions: Dict[str, Any] = {}

    async def start(self, registry: ToolRegistry) -> int:
        if not self.config_path.exists():
            return 0

        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("Invalid MCP config %s: %s", self.config_path, exc)
            return 0

        servers = raw.get("mcpServers", {})
        if not isinstance(servers, dict) or not servers:
            return 0

        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            log.warning("`mcp` package not installed; skipping external MCP servers.")
            return 0

        loaded = 0
        for server_name, cfg in servers.items():
            if cfg.get("disabled"):
                continue
            command = cfg.get("command")
            if not command:
                continue
            args = cfg.get("args") or []
            env = cfg.get("env")
            try:
                params = StdioServerParameters(command=command, args=args, env=env)
                read_stream, write_stream = await self._stack.enter_async_context(stdio_client(params))
                session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
                await session.initialize()
                self._sessions[server_name] = session

                tools_resp = await session.list_tools()
                for tool in tools_resp.tools:
                    prefixed = f"mcp_{server_name}_{tool.name}"
                    schema = tool.inputSchema or {"type": "object", "properties": {}}
                    registry.register(
                        ToolSpec(
                            name=prefixed,
                            description=f"[MCP:{server_name}] {tool.description or tool.name}",
                            parameters=schema,
                            handler=self._make_handler(server_name, tool.name),
                            category="mcp",
                            offline_safe=bool(cfg.get("offline_safe", True)),
                        )
                    )
                    loaded += 1
                log.info("Mounted %d MCP tools from '%s'", len(tools_resp.tools), server_name)
            except Exception as exc:
                log.warning("Failed to mount MCP server '%s': %s", server_name, exc)
        return loaded

    def _make_handler(self, server_name: str, remote_tool: str):
        async def _call(*, ctx: ToolContext, **kwargs: Any) -> str:
            session = self._sessions.get(server_name)
            if not session:
                return f"MCP server '{server_name}' is not connected."
            res = await session.call_tool(remote_tool, arguments=kwargs)
            parts: List[str] = []
            for block in getattr(res, "content", []) or []:
                text = getattr(block, "text", None)
                parts.append(text if text is not None else str(block))
            return "\n".join(parts) if parts else "MCP tool executed."

        return _call

    async def close(self) -> None:
        await self._stack.aclose()
        self._sessions.clear()
