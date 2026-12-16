"""Tests for workspace-jailed coding tools and Hermes-compatible SKILL.md management."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.config import Settings
from jarvis.hub.memory import MemoryStore
from jarvis.hub.registry import DeviceRegistry
from jarvis.hub.tools import build_tool_registry
from jarvis.hub.tools.base import ToolContext


def _ctx(tmp_path: Path) -> tuple[ToolContext, object]:
    settings = Settings(
        base_dir=tmp_path,
        jarvis_auth_token="tok",
        coding_workspace=str(tmp_path),
    ).ensure_initialized()
    mem = MemoryStore(settings.db_path)
    reg = DeviceRegistry()
    tools = build_tool_registry(settings)
    return ToolContext(settings=settings, memory=mem, registry=reg), tools


@pytest.mark.asyncio
async def test_coding_tools_workspace_jail_and_confirmation(tmp_path: Path):
    ctx, tools = _ctx(tmp_path)

    # Path traversal blocked
    bad = await tools.invoke("code_read_file", {"path": "../outside.txt"}, ctx)
    assert bad["ok"] is False
    assert "escapes coding workspace" in bad["error"]

    # Write requires confirmation
    unconfirmed = await tools.invoke("code_write_file", {"path": "hello.py", "content": "x = 1\n"}, ctx)
    assert unconfirmed["needs_confirmation"] is True

    confirmed = await tools.invoke(
        "code_write_file", {"path": "hello.py", "content": "x = 1\n"}, ctx, confirmed=True
    )
    assert confirmed["ok"] is True

    listed = await tools.invoke("code_list_files", {"pattern": "*.py"}, ctx)
    assert "hello.py" in listed["result"]

    edited = await tools.invoke(
        "code_edit_file",
        {"path": "hello.py", "target_text": "x = 1", "replacement": "x = 42"},
        ctx,
        confirmed=True,
    )
    assert edited["ok"] is True

    read = await tools.invoke("code_read_file", {"path": "hello.py"}, ctx)
    assert "1: x = 42" in read["result"]

    found = await tools.invoke("code_search", {"pattern": "42"}, ctx)
    assert "hello.py:1:" in found["result"]


@pytest.mark.asyncio
async def test_hermes_skill_roundtrip(tmp_path: Path):
    ctx, tools = _ctx(tmp_path)
    saved = await tools.invoke(
        "save_skill",
        {
            "name": "daily-standup",
            "description": "Summarize git diff and calendar events",
            "instructions": "1. Run code_inspect_repo git_status.\n2. Run get_calendar_events.",
        },
        ctx,
    )
    assert saved["ok"] is True

    listed = await tools.invoke("list_skills", {}, ctx)
    assert "daily-standup" in listed["result"]

    content = await tools.invoke("read_skill", {"name": "daily-standup"}, ctx)
    assert "Summarize git diff" in content["result"]
