"""Memory, notes, preferences, contacts, and macro tools."""

from __future__ import annotations

from typing import Any, List, Optional

from jarvis.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


def save_note(title: str, content: str, tags: str = "", *, ctx: ToolContext) -> str:
    note_id = ctx.memory.save_note(title=title, content=content, tags=tags)
    return f"Saved note '{title}' (id={note_id})."


def search_memory(query: str = "", include_conversations: bool = True, *, ctx: ToolContext) -> str:
    notes = ctx.memory.search_notes(query=query, limit=5)
    convos = ctx.memory.search_interactions(query=query, limit=5) if (include_conversations and query) else []

    if not notes and not convos:
        return f"No saved notes or past conversations matched '{query}'."

    lines: List[str] = []
    if notes:
        lines.append("Saved notes:")
        for n in notes:
            tag_str = f" [{n['tags']}]" if n.get("tags") else ""
            lines.append(f"- {n['title']}{tag_str}: {n['content']}")
    if convos:
        lines.append("Matching past conversations:")
        for c in convos:
            lines.append(f"- ({c['timestamp'][:16]}) User: {c['user_input']} -> JARVIS: {c['response'][:160]}")
    return "\n".join(lines)


def set_preference(category: str, key: str, value: Any, *, ctx: ToolContext) -> str:
    ctx.memory.set_preference(category, key, value)
    return f"Preference saved: {category}.{key} = {value}"


def get_preference(category: str, key: str, *, ctx: ToolContext) -> str:
    val = ctx.memory.get_preference(category, key)
    if val is None:
        return f"No preference set for {category}.{key}."
    return f"{category}.{key} = {val}"


def save_contact(
    alias: str,
    name: str,
    email: str = "",
    phone: str = "",
    telegram_id: str = "",
    whatsapp_number: str = "",
    *,
    ctx: ToolContext,
) -> str:
    ctx.memory.upsert_contact(
        alias=alias,
        name=name,
        email=email,
        phone=phone,
        telegram_id=telegram_id,
        whatsapp_number=whatsapp_number,
    )
    return f"Saved contact '{alias}' ({name})."


def list_contacts(*, ctx: ToolContext) -> str:
    contacts = ctx.memory.list_contacts()
    if not contacts:
        return "No contacts saved yet."
    lines = ["Saved contacts:"]
    for c in contacts:
        parts = [c["name"]]
        if c.get("email"):
            parts.append(c["email"])
        if c.get("whatsapp_number"):
            parts.append(f"WA:{c['whatsapp_number']}")
        lines.append(f"- {c['alias']}: " + " | ".join(parts))
    return "\n".join(lines)


def teach_macro(phrase: str, tool_name: str, arguments: Optional[dict] = None, *, ctx: ToolContext) -> str:
    ctx.memory.save_macro(
        phrase=phrase,
        action_type="tool",
        action_data={"tool": tool_name, "arguments": arguments or {}},
    )
    return f"Learned macro '{phrase}' -> {tool_name}."


def register_memory_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="save_note",
            description="Save or update a persistent note or fact in long-term memory.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short unique title for the note"},
                    "content": {"type": "string", "description": "Details to remember"},
                    "tags": {"type": "string", "description": "Optional comma-separated tags"},
                },
                "required": ["title", "content"],
            },
            handler=save_note,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="search_memory",
            description="Search persistent notes and past conversation history (FTS5 offline search).",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords to search for (leave blank for latest notes)"},
                    "include_conversations": {"type": "boolean", "default": True},
                },
            },
            handler=search_memory,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="set_preference",
            description="Store a persistent user preference (e.g. default city, voice rate, preferred device).",
            parameters={
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["category", "key", "value"],
            },
            handler=set_preference,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="get_preference",
            description="Retrieve a stored user preference.",
            parameters={
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "key": {"type": "string"},
                },
                "required": ["category", "key"],
            },
            handler=get_preference,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="save_contact",
            description="Save or update a contact's email, phone, Telegram ID, or WhatsApp number.",
            parameters={
                "type": "object",
                "properties": {
                    "alias": {"type": "string", "description": "Short nickname like 'mom' or 'boss'"},
                    "name": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "telegram_id": {"type": "string"},
                    "whatsapp_number": {"type": "string"},
                },
                "required": ["alias", "name"],
            },
            handler=save_contact,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="list_contacts",
            description="List all saved contacts.",
            parameters={"type": "object", "properties": {}},
            handler=list_contacts,
            category="memory",
        )
    )
    registry.register(
        ToolSpec(
            name="teach_macro",
            description="Teach JARVIS a custom voice/text macro phrase mapped to a tool call.",
            parameters={
                "type": "object",
                "properties": {
                    "phrase": {"type": "string", "description": "Exact trigger phrase"},
                    "tool_name": {"type": "string", "description": "Registered tool name to execute"},
                    "arguments": {"type": "object", "description": "Arguments dict for the tool"},
                },
                "required": ["phrase", "tool_name"],
            },
            handler=teach_macro,
            category="memory",
        )
    )
