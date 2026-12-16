"""Calendar and reminder tools backed by SQLite."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from dateutil import parser as date_parser

from jarvis.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


def _parse_date_str(raw: str) -> str:
    text = raw.strip().lower()
    today = datetime.now().date()
    if text in {"today", "tonight"}:
        return today.strftime("%Y-%m-%d")
    if text == "tomorrow":
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
    if text == "yesterday":
        return (today - timedelta(days=1)).strftime("%Y-%m-%d")
    dt = date_parser.parse(raw, fuzzy=True, default=datetime.now())
    return dt.date().strftime("%Y-%m-%d")


def _parse_time_str(raw: Optional[str]) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    dt = date_parser.parse(raw, fuzzy=True)
    return dt.strftime("%H:%M")


def _parse_due_datetime(raw: str) -> str:
    text = raw.strip().lower()
    now = datetime.now()
    if text.startswith("in "):
        # Handle "in 10 minutes", "in 2 hours", etc.
        parts = text[3:].split()
        if len(parts) >= 2 and parts[0].isdigit():
            qty = int(parts[0])
            unit = parts[1]
            if unit.startswith("min"):
                return (now + timedelta(minutes=qty)).strftime("%Y-%m-%dT%H:%M:%S")
            if unit.startswith("hour") or unit.startswith("hr"):
                return (now + timedelta(hours=qty)).strftime("%Y-%m-%dT%H:%M:%S")
            if unit.startswith("day"):
                return (now + timedelta(days=qty)).strftime("%Y-%m-%dT%H:%M:%S")
    if "tomorrow" in text:
        base = now + timedelta(days=1)
        cleaned = text.replace("tomorrow", "").strip()
        if cleaned:
            parsed = date_parser.parse(cleaned, fuzzy=True, default=base.replace(hour=9, minute=0, second=0))
            return parsed.strftime("%Y-%m-%dT%H:%M:%S")
        return base.replace(hour=9, minute=0, second=0).strftime("%Y-%m-%dT%H:%M:%S")
    parsed = date_parser.parse(raw, fuzzy=True, default=now.replace(second=0, microsecond=0))
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


def add_calendar_event(
    title: str,
    date: str,
    time: str = "",
    description: str = "",
    *,
    ctx: ToolContext,
) -> str:
    norm_date = _parse_date_str(date)
    norm_time = _parse_time_str(time)
    ev = ctx.memory.add_calendar_event(
        title=title,
        event_date=norm_date,
        event_time=norm_time,
        description=description,
        create_reminder=True,
    )
    when = f"{ev['event_date']}" + (f" at {ev['event_time']}" if ev.get("event_time") else "")
    return f"Added calendar event #{ev['id']}: '{ev['title']}' on {when}."


def get_calendar_events(date: str = "", include_past: bool = False, *, ctx: ToolContext) -> str:
    norm_date = _parse_date_str(date) if date.strip() else None
    events = ctx.memory.get_calendar_events(event_date=norm_date, include_past=include_past)
    if not events:
        return f"No calendar events found{' for ' + norm_date if norm_date else ''}."
    lines = [f"Calendar events{' for ' + norm_date if norm_date else ''}:"]
    for ev in events:
        t = f" at {ev['event_time']}" if ev.get("event_time") else ""
        desc = f" — {ev['description']}" if ev.get("description") else ""
        lines.append(f"- [#{ev['id']}] {ev['event_date']}{t}: {ev['title']}{desc}")
    return "\n".join(lines)


def remove_calendar_event(
    event_id: Optional[int] = None,
    title: str = "",
    date: str = "",
    *,
    ctx: ToolContext,
) -> str:
    norm_date = _parse_date_str(date) if date.strip() else None
    removed = ctx.memory.remove_calendar_event(
        event_id=event_id,
        title=title or None,
        event_date=norm_date,
    )
    if not removed:
        return "No matching calendar event was found."
    return f"Removed event #{removed['id']} ('{removed['title']}' on {removed['event_date']})."


def add_reminder(
    title: str,
    due: str,
    description: str = "",
    target_device: str = "",
    *,
    ctx: ToolContext,
) -> str:
    due_iso = _parse_due_datetime(due)
    rem_id = ctx.memory.add_reminder(
        title=title,
        due_date=due_iso,
        description=description,
        target_device_id=target_device or ctx.source_device_id,
        channel="all",
    )
    return f"Reminder #{rem_id} set: '{title}' at {due_iso.replace('T', ' ')}."


def list_reminders(include_completed: bool = False, *, ctx: ToolContext) -> str:
    items = ctx.memory.list_reminders(include_completed=include_completed)
    if not items:
        return "You have no active reminders."
    lines = ["Reminders:"]
    for r in items:
        status = "[done]" if r["is_completed"] else "[pending]"
        lines.append(f"- #{r['id']} {status} {r['title']} (due {r['due_date'].replace('T', ' ')})")
    return "\n".join(lines)


def complete_reminder(reminder_id: Optional[int] = None, title: str = "", *, ctx: ToolContext) -> str:
    ok = ctx.memory.complete_reminder(reminder_id=reminder_id, title=title or None)
    if not ok:
        return "Could not find a matching pending reminder."
    return "Marked reminder as completed."


def register_calendar_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="add_calendar_event",
            description="Schedule a calendar event (also creates an automatic reminder).",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "date": {"type": "string", "description": "Date like '2026-12-01', 'today', or 'tomorrow'"},
                    "time": {"type": "string", "description": "Optional time like '14:30' or '2:30 PM'"},
                    "description": {"type": "string"},
                },
                "required": ["title", "date"],
            },
            handler=add_calendar_event,
            category="calendar",
        )
    )
    registry.register(
        ToolSpec(
            name="get_calendar_events",
            description="List upcoming calendar events or events for a specific date.",
            parameters={
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Optional date filter ('today', 'tomorrow', 'YYYY-MM-DD')"},
                    "include_past": {"type": "boolean", "default": False},
                },
            },
            handler=get_calendar_events,
            category="calendar",
        )
    )
    registry.register(
        ToolSpec(
            name="remove_calendar_event",
            description="Delete a calendar event by ID or title.",
            parameters={
                "type": "object",
                "properties": {
                    "event_id": {"type": "integer"},
                    "title": {"type": "string"},
                    "date": {"type": "string"},
                },
            },
            handler=remove_calendar_event,
            category="calendar",
        )
    )
    registry.register(
        ToolSpec(
            name="add_reminder",
            description="Create a reminder that pushes alerts across connected devices.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "due": {"type": "string", "description": "Due time like 'in 15 minutes', 'tomorrow 9am', or ISO datetime"},
                    "description": {"type": "string"},
                    "target_device": {"type": "string", "description": "Optional device ID/name"},
                },
                "required": ["title", "due"],
            },
            handler=add_reminder,
            category="calendar",
        )
    )
    registry.register(
        ToolSpec(
            name="list_reminders",
            description="List pending or completed reminders.",
            parameters={
                "type": "object",
                "properties": {
                    "include_completed": {"type": "boolean", "default": False},
                },
            },
            handler=list_reminders,
            category="calendar",
        )
    )
    registry.register(
        ToolSpec(
            name="complete_reminder",
            description="Mark a reminder completed by ID or title.",
            parameters={
                "type": "object",
                "properties": {
                    "reminder_id": {"type": "integer"},
                    "title": {"type": "string"},
                },
            },
            handler=complete_reminder,
            category="calendar",
        )
    )
