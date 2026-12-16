"""Tests for SQLite WAL + FTS5 memory, calendar, reminders, contacts, and legacy DB migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ultron.hub.memory import MemoryStore


def test_memory_notes_fts_and_interactions(tmp_path: Path):
    mem = MemoryStore(tmp_path / "ultron.db")
    mem.save_note("WiFi Password", "Guest network password is blue-falcon-42", tags="home,network")
    mem.store_interaction(
        "What is the WiFi password?",
        "Your guest WiFi password is blue-falcon-42.",
        session_id="s1",
        device_id="win-pc",
        channel="web",
    )

    notes = mem.search_notes("falcon")
    assert len(notes) == 1
    assert "blue-falcon-42" in notes[0]["content"]

    hits = mem.search_interactions("WiFi")
    assert len(hits) == 1
    assert hits[0]["session_id"] == "s1"

    assert mem.delete_note("WiFi Password") is True
    assert mem.search_notes("falcon") == []


def test_calendar_no_duplicate_ids_and_reminder_sync(tmp_path: Path):
    mem = MemoryStore(tmp_path / "ultron.db")
    e1 = mem.add_calendar_event("Standup", "2099-05-10", "09:00", "Daily sync")
    e2 = mem.add_calendar_event("Dentist", "2099-05-11", "14:00")
    assert e1["id"] != e2["id"]

    removed = mem.remove_calendar_event(event_id=e1["id"])
    assert removed is not None
    e3 = mem.add_calendar_event("Flight", "2099-05-12", "18:30")
    # Deleting e1 must never cause e3 to collide with e2's ID
    assert e3["id"] > e2["id"]

    # Deleting e1 also deleted its linked reminder; e2 and e3 remain
    reminders = mem.list_reminders()
    titles = {r["title"] for r in reminders}
    assert titles == {"Dentist", "Flight"}


def test_due_reminders_and_contacts(tmp_path: Path):
    mem = MemoryStore(tmp_path / "ultron.db")
    rid = mem.add_reminder("Call Mom", "2000-01-01T08:00:00", target_device_id="phone")
    due = mem.get_due_reminders("2026-01-01T00:00:00")
    assert len(due) == 1 and due[0]["id"] == rid

    mem.mark_reminder_notified(rid)
    assert mem.get_due_reminders("2026-01-01T00:00:00") == []

    mem.upsert_contact("mom", "Mother", email="mom@example.com", whatsapp_number="+15550001111")
    c = mem.get_contact("MOM")
    assert c is not None and c["email"] == "mom@example.com"


def test_legacy_v1_database_migration(tmp_path: Path):
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "CREATE TABLE interactions (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, user_input TEXT, response TEXT, context TEXT)"
    )
    conn.execute("INSERT INTO interactions (timestamp, user_input, response) VALUES ('2025-05-09', 'hello', 'hi there')")
    conn.execute("CREATE TABLE preferences (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT, key TEXT, value TEXT, UNIQUE(category, key))")
    conn.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, description TEXT, due_date TEXT, is_completed INTEGER DEFAULT 0, created_at TEXT)")
    conn.commit()
    conn.close()

    mem = MemoryStore(db_file)
    recent = mem.get_recent_interactions(limit=5)
    assert len(recent) == 1
    assert recent[0]["user_input"] == "hello"
    hits = mem.search_interactions("hello")
    assert len(hits) == 1
