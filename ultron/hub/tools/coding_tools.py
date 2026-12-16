"""Hermes-style workspace-jailed coding-agent tools and subagent delegation."""

from __future__ import annotations

import asyncio
import fnmatch
import re
import subprocess
from pathlib import Path
from typing import List, Optional

from ultron.hub.tools.base import ToolContext, ToolRegistry, ToolSpec

_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "models", "logs"}


def _resolve_workspace_path(raw_path: str, ctx: ToolContext) -> Path:
    root = ctx.settings.resolved_coding_workspace
    candidate = Path(raw_path)
    target = (candidate if candidate.is_absolute() else (root / candidate)).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Access denied: '{raw_path}' escapes coding workspace '{root}'.")
    return target


def code_list_files(path: str = ".", pattern: str = "*", limit: int = 100, *, ctx: ToolContext) -> str:
    root = ctx.settings.resolved_coding_workspace
    target = _resolve_workspace_path(path, ctx)
    if not target.exists():
        return f"Path not found: {path}"
    if target.is_file():
        return str(target.relative_to(root))

    matches: List[str] = []
    for item in target.rglob("*"):
        rel = item.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if item.is_file() and fnmatch.fnmatch(item.name, pattern):
            matches.append(rel.as_posix())
            if len(matches) >= max(1, min(limit, 300)):
                break
    return "\n".join(matches) if matches else f"No files matching '{pattern}' under '{path}'."


def code_read_file(path: str, start_line: int = 1, end_line: int = 200, *, ctx: ToolContext) -> str:
    target = _resolve_workspace_path(path, ctx)
    if not target.is_file():
        return f"File not found: {path}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, start_line)
    end = min(len(lines), max(start, end_line))
    excerpt = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
    header = f"--- {path} (lines {start}-{end} of {len(lines)}) ---"
    return header + "\n" + "\n".join(excerpt)


def code_write_file(path: str, content: str, *, ctx: ToolContext) -> str:
    target = _resolve_workspace_path(path, ctx)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} chars to {path}."


def code_edit_file(path: str, target_text: str, replacement: str, *, ctx: ToolContext) -> str:
    target = _resolve_workspace_path(path, ctx)
    if not target.is_file():
        return f"File not found: {path}"
    original = target.read_text(encoding="utf-8")
    count = original.count(target_text)
    if count == 0:
        return f"Target snippet not found in {path}."
    if count > 1:
        return f"Target snippet matched {count} times in {path}; provide more surrounding context."
    target.write_text(original.replace(target_text, replacement, 1), encoding="utf-8")
    return f"Updated {path} cleanly."


def code_search(pattern: str, path: str = ".", max_hits: int = 50, *, ctx: ToolContext) -> str:
    root = ctx.settings.resolved_coding_workspace
    target = _resolve_workspace_path(path, ctx)
    regex = re.compile(pattern, re.IGNORECASE)
    hits: List[str] = []

    files = [target] if target.is_file() else target.rglob("*")
    for f in files:
        if not f.is_file():
            continue
        rel = f.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if f.stat().st_size > 512_000:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            continue
        for idx, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                hits.append(f"{rel.as_posix()}:{idx}: {line.strip()[:160]}")
                if len(hits) >= max(1, min(max_hits, 100)):
                    return "\n".join(hits)
    return "\n".join(hits) if hits else f"No matches for '{pattern}'."


async def code_inspect_repo(command: str = "git_status", args: str = "", *, ctx: ToolContext) -> str:
    """Run safe, read-only repository inspection or test suite without shell=True."""
    root = ctx.settings.resolved_coding_workspace
    extra = [a for a in args.split() if a] if args.strip() else []
    cmd_map = {
        "git_status": ["git", "status", "--short"],
        "git_diff": ["git", "diff", "--stat", *extra],
        "git_log": ["git", "log", "-n", "10", "--oneline"],
        "pytest": ["pytest", "-q", *extra],
        "ruff": ["ruff", "check", *extra],
    }
    argv = cmd_map.get(command)
    if not argv:
        return f"Unsupported inspect command '{command}'. Choose one of: {', '.join(cmd_map)}."

    def _run() -> str:
        proc = subprocess.run(
            argv,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return f"exit={proc.returncode}\n{out[:4000]}"

    return await asyncio.to_thread(_run)


async def code_run_shell(command: str, timeout: int = 30, *, ctx: ToolContext) -> str:
    """Run an arbitrary command in the coding workspace (requires confirmation)."""
    root = ctx.settings.resolved_coding_workspace

    def _run() -> str:
        proc = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=max(1, min(timeout, 120)),
            shell=True,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return f"exit={proc.returncode}\n{out[:4000]}"

    return await asyncio.to_thread(_run)


async def delegate_coding_task(
    task: str,
    focus_files: Optional[List[str]] = None,
    *,
    ctx: ToolContext,
) -> str:
    if not ctx.subagent_runner:
        return "Subagent runner is not attached in this context."
    return await ctx.subagent_runner(task, focus_files)


def register_coding_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="code_list_files",
            description="List files inside the configured coding workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "default": "."},
                    "pattern": {"type": "string", "default": "*"},
                    "limit": {"type": "integer", "default": 100},
                },
            },
            handler=code_list_files,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_read_file",
            description="Read line ranges of a file inside the coding workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "default": 1},
                    "end_line": {"type": "integer", "default": 200},
                },
                "required": ["path"],
            },
            handler=code_read_file,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_write_file",
            description="Create or overwrite a file in the coding workspace. Requires confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            handler=code_write_file,
            requires_confirmation=True,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_edit_file",
            description="Replace a unique snippet inside a coding workspace file. Requires confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "target_text": {"type": "string"},
                    "replacement": {"type": "string"},
                },
                "required": ["path", "target_text", "replacement"],
            },
            handler=code_edit_file,
            requires_confirmation=True,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_search",
            description="Search code/text inside the coding workspace using a regex.",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "default": "."},
                    "max_hits": {"type": "integer", "default": 50},
                },
                "required": ["pattern"],
            },
            handler=code_search,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_inspect_repo",
            description="Run read-only git inspection (git_status, git_diff, git_log), pytest, or ruff safely.",
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": ["git_status", "git_diff", "git_log", "pytest", "ruff"],
                        "default": "git_status",
                    },
                    "args": {"type": "string", "default": ""},
                },
            },
            handler=code_inspect_repo,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="code_run_shell",
            description="Run an arbitrary shell command inside the coding workspace. Requires confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout": {"type": "integer", "default": 30},
                },
                "required": ["command"],
            },
            handler=code_run_shell,
            requires_confirmation=True,
            category="coding",
        )
    )
    registry.register(
        ToolSpec(
            name="delegate_coding_task",
            description="Spawn an isolated coding subagent to investigate or implement a focused code task.",
            parameters={
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "focus_files": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["task"],
            },
            handler=delegate_coding_task,
            category="coding",
        )
    )
