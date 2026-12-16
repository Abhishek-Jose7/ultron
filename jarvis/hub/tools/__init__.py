"""Tool registry assembly for JARVIS Hub."""

from __future__ import annotations

from jarvis.config import Settings
from jarvis.hub.tools.base import ToolRegistry
from jarvis.hub.tools.calendar_tools import register_calendar_tools
from jarvis.hub.tools.coding_tools import register_coding_tools
from jarvis.hub.tools.cognitive_tools import register_cognitive_tools
from jarvis.hub.tools.device_tools import register_device_tools
from jarvis.hub.tools.email_tools import register_email_tools
from jarvis.hub.tools.memory_tools import register_memory_tools
from jarvis.hub.tools.skill_tools import register_skill_tools
from jarvis.hub.tools.web_tools import register_web_tools


def build_tool_registry(settings: Settings) -> ToolRegistry:
    """Create and populate the complete JARVIS tool registry."""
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
