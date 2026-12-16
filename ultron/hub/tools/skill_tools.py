"""Hermes-compatible SKILL.md skill loader, searcher, and self-authoring manager."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List

from ultron.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


def _parse_frontmatter(text: str) -> Dict[str, str]:
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not match:
        return {}
    meta: Dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta


def discover_skills(skills_dir: Path) -> List[Dict[str, str]]:
    if not skills_dir.exists():
        return []
    items: List[Dict[str, str]] = []
    for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8", errors="replace")
        meta = _parse_frontmatter(raw)
        name = meta.get("name") or skill_md.parent.name
        desc = meta.get("description") or "Reusable workflow skill"
        items.append({"name": name, "description": desc, "path": str(skill_md)})
    return items


def list_skills(*, ctx: ToolContext) -> str:
    skills = discover_skills(ctx.settings.skills_dir)
    if not skills:
        return "No saved SKILL.md skills yet. Use save_skill to record reusable workflows."
    lines = ["Available ULTRON/Hermes skills:"]
    for s in skills:
        lines.append(f"- {s['name']}: {s['description']}")
    return "\n".join(lines)


def read_skill(name: str, *, ctx: ToolContext) -> str:
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip().lower())
    skill_md = ctx.settings.skills_dir / safe_name / "SKILL.md"
    if not skill_md.is_file():
        return f"Skill '{name}' not found."
    return skill_md.read_text(encoding="utf-8", errors="replace")


def save_skill(name: str, description: str, instructions: str, *, ctx: ToolContext) -> str:
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name.strip().lower()).strip("-")
    if not safe_name:
        return "Skill name cannot be empty."
    folder = ctx.settings.skills_dir / safe_name
    folder.mkdir(parents=True, exist_ok=True)
    content = (
        f"---\nname: {safe_name}\ndescription: {description.strip()}\n---\n\n"
        f"# {safe_name}\n\n{instructions.strip()}\n"
    )
    (folder / "SKILL.md").write_text(content, encoding="utf-8")
    return f"Saved Hermes-compatible skill '{safe_name}' at skills/{safe_name}/SKILL.md."


def register_skill_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="list_skills",
            description="List saved Hermes-compatible SKILL.md workflows.",
            parameters={"type": "object", "properties": {}},
            handler=list_skills,
            category="skills",
        )
    )
    registry.register(
        ToolSpec(
            name="read_skill",
            description="Load full instructions for a saved skill.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            handler=read_skill,
            category="skills",
        )
    )
    registry.register(
        ToolSpec(
            name="save_skill",
            description="Persist a reusable multi-step workflow as a Hermes-compatible SKILL.md file.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "instructions": {"type": "string"},
                },
                "required": ["name", "description", "instructions"],
            },
            handler=save_skill,
            category="skills",
        )
    )
