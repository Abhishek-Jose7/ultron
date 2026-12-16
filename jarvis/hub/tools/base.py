"""Tool registry, context, confirmation metadata, and schema export."""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from jarvis.config import Settings
from jarvis.hub.memory import MemoryStore
from jarvis.logging_setup import get_logger

log = get_logger("jarvis.tools")


@dataclass
class ConfirmationRequest:
    id: str
    action_name: str
    summary: str
    device_id: str
    execute: Callable[[], Awaitable[str]]


@dataclass
class ToolContext:
    settings: Settings
    memory: MemoryStore
    registry: Any  # DeviceRegistry (avoid circular import)
    source_device_id: str = "local"
    session_id: str = "default"
    channel: str = "cli"
    subagent_runner: Optional[Callable[[str, Optional[List[str]]], Awaitable[str]]] = None
    extra: Dict[str, Any] = field(default_factory=dict)


ToolHandler = Callable[..., Any]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: ToolHandler
    requires_confirmation: bool = False
    category: str = "general"
    offline_safe: bool = True

    def to_openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Central registry of typed tools callable by Groq, Ollama, MCP, or Fast-Path."""

    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def list_tools(self, *, offline_only: bool = False, include_coding: bool = True) -> List[ToolSpec]:
        items = []
        for spec in self._tools.values():
            if offline_only and not spec.offline_safe:
                continue
            if not include_coding and spec.category == "coding":
                continue
            items.append(spec)
        return items

    def schemas(self, *, offline_only: bool = False, include_coding: bool = True) -> List[Dict[str, Any]]:
        return [
            t.to_openai_schema()
            for t in self.list_tools(offline_only=offline_only, include_coding=include_coding)
        ]

    async def invoke(
        self,
        name: str,
        arguments: Dict[str, Any],
        ctx: ToolContext,
        *,
        confirmed: bool = False,
    ) -> Dict[str, Any]:
        spec = self._tools.get(name)
        if not spec:
            return {"ok": False, "error": f"Unknown tool '{name}'"}

        if spec.requires_confirmation and not confirmed:
            return {
                "ok": False,
                "needs_confirmation": True,
                "tool": name,
                "arguments": arguments,
                "summary": f"Confirm running `{name}` with {json.dumps(arguments, ensure_ascii=False)}",
            }

        try:
            kwargs = dict(arguments or {})
            sig = inspect.signature(spec.handler)
            if "ctx" in sig.parameters:
                kwargs["ctx"] = ctx
            result = spec.handler(**kwargs)
            if inspect.isawaitable(result):
                result = await result
            return {"ok": True, "result": str(result)}
        except TypeError as exc:
            log.warning("Invalid tool arguments for %s: %s", name, exc)
            return {"ok": False, "error": f"Invalid arguments for {name}: {exc}"}
        except Exception as exc:
            log.exception("Tool %s failed", name)
            return {"ok": False, "error": f"{name} failed: {exc}"}
