"""Tool registry assembly for ULTRON Hub."""

from __future__ import annotations

from ultron.config import Settings
from ultron.hub.tools.base import ToolRegistry
from ultron.hub.tools.calendar_tools import register_calendar_tools
from ultron.hub.tools.coding_tools import register_coding_tools
from ultron.hub.tools.cognitive_tools import register_cognitive_tools
from ultron.hub.tools.device_tools import register_device_tools
from ultron.hub.tools.email_tools import register_email_tools
from ultron.hub.tools.memory_tools import register_memory_tools
from ultron.hub.tools.skill_tools import register_skill_tools
from ultron.hub.tools.web_tools import register_web_tools


def build_tool_registry(settings: Settings) -> ToolRegistry:
    """Create and populate the complete ULTRON tool registry."""
    registry = ToolRegistry()
    register_memory_tools(registry)
    register_cognitive_tools(registry)
    register_calendar_tools(registry)
    register_web_tools(registry)
    register_email_tools(registry)
    register_device_tools(registry)
    register_skill_tools(registry)
    if settings.enable_coding_tools:
        register_coding_tools(registry)
    return registry
