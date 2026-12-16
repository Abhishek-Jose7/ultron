"""Thread-safe SQLite persistence with WAL mode, FTS5 search, calendar, reminders, contacts, and macros."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


def _utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat()


class MemoryStore:
    """Thread-safe SQLite store supporting conversations, FTS5 search, notes, calendar, reminders, contacts, and macros."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                try:
                    import sqlite_vec

                    conn.enable_load_extension(True)
                    sqlite_vec.load(conn)
                    conn.enable_load_extension(False)
                except Exception:
                    pass
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            # Handle legacy v1 interactions table safely by adding missing columns if needed
            existing_tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS interactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    user_input TEXT NOT NULL,
                    response TEXT NOT NULL,
                    context TEXT,
                    session_id TEXT DEFAULT 'default',
                    device_id TEXT DEFAULT 'local',
                    channel TEXT DEFAULT 'voice',
                    tool_calls_json TEXT
                )
                """
            )
            if "interactions" in existing_tables:
                cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(interactions)").fetchall()
                }
                for col_name, col_def in (
                    ("session_id", "TEXT DEFAULT 'default'"),
                    ("device_id", "TEXT DEFAULT 'local'"),
                    ("channel", "TEXT DEFAULT 'voice'"),
                    ("tool_calls_json", "TEXT"),
                ):
                    if col_name not in cols:
                        conn.execute(f"ALTER TABLE interactions ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS interactions_fts USING fts5(
                    user_input,
                    response,
                    content='interactions',
                    content_rowid='id'
                )
                """
            )
            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS interactions_ai AFTER INSERT ON interactions BEGIN
                    INSERT INTO interactions_fts(rowid, user_input, response)
                    VALUES (new.id, new.user_input, new.response);
                END;
                CREATE TRIGGER IF NOT EXISTS interactions_ad AFTER DELETE ON interactions BEGIN
                    INSERT INTO interactions_fts(interactions_fts, rowid, user_input, response)
                    VALUES ('delete', old.id, old.user_input, old.response);
                END;
                """
            )
            # Backfill FTS index if docsize count lags behind raw interactions count
            docsize_count = conn.execute("SELECT COUNT(*) FROM interactions_fts_docsize").fetchone()[0]
            raw_count = conn.execute("SELECT COUNT(*) FROM interactions").fetchone()[0]
            if raw_count > 0 and docsize_count < raw_count:
                conn.execute("INSERT INTO interactions_fts(interactions_fts) VALUES('rebuild')")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(title)
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
                    title,
                    content,
                    tags,
                    content='notes',
                    content_rowid='id'
                )
                """
            )
            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
                    INSERT INTO notes_fts(rowid, title, content, tags)
                    VALUES (new.id, new.title, new.content, new.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags)
                    VALUES ('delete', old.id, old.title, old.content, old.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
                    INSERT INTO notes_fts(notes_fts, rowid, title, content, tags)
                    VALUES ('delete', old.id, old.title, old.content, old.tags);
                    INSERT INTO notes_fts(rowid, title, content, tags)
                    VALUES (new.id, new.title, new.content, new.tags);
                END;
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT,
                    UNIQUE(category, key)
                )
                """
            )
            if "preferences" in existing_tables:
                pref_cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(preferences)").fetchall()
                }
                if "updated_at" not in pref_cols:
                    conn.execute("ALTER TABLE preferences ADD COLUMN updated_at TEXT")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    due_date TEXT NOT NULL,
                    is_completed INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    target_device_id TEXT DEFAULT '',
                    channel TEXT DEFAULT 'all',
                    notified_at TEXT
                )
                """
            )
            if "reminders" in existing_tables:
                rem_cols = {
                    r["name"]
                    for r in conn.execute("PRAGMA table_info(reminders)").fetchall()
                }
                for col_name, col_def in (
                    ("target_device_id", "TEXT DEFAULT ''"),
                    ("channel", "TEXT DEFAULT 'all'"),
                    ("notified_at", "TEXT"),
                ):
                    if col_name not in rem_cols:
                        conn.execute(f"ALTER TABLE reminders ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS calendar_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    event_time TEXT,
                    description TEXT DEFAULT '',
                    reminder_id INTEGER,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(reminder_id) REFERENCES reminders(id) ON DELETE SET NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alias TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    email TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    telegram_id TEXT DEFAULT '',
                    whatsapp_number TEXT DEFAULT ''
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS learned_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command_phrase TEXT UNIQUE NOT NULL,
                    action_type TEXT NOT NULL,
                    action_data TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weather_cache (
                    location_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS episodic_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    summary TEXT NOT NULL,
                    source_type TEXT DEFAULT 'interaction',
                    importance REAL DEFAULT 5.0,
                    access_count INTEGER DEFAULT 0,
                    last_accessed_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    archived INTEGER DEFAULT 0,
                    embedding BLOB NOT NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS semantic_beliefs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    confidence REAL DEFAULT 0.9,
                    updated_at TEXT NOT NULL,
                    embedding BLOB NOT NULL,
                    UNIQUE(subject, key)
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kg_edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    src_entity TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    dst_entity TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    evidence TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(src_entity, relation, dst_entity)
                )
                """
            )

    # --- Interactions & Session History ---

    def store_interaction(
        self,
        user_input: str,
        response: str,
        *,
        session_id: str = "default",
        device_id: str = "local",
        channel: str = "voice",
        context: Optional[Dict[str, Any]] = None,
        tool_calls: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO interactions
                    (timestamp, user_input, response, context, session_id, device_id, channel, tool_calls_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _utc_now_iso(),
                    user_input,
                    response,
                    json.dumps(context) if context else None,
                    session_id,
                    device_id,
                    channel,
                    json.dumps(tool_calls) if tool_calls else None,
                ),
            )
            return int(cur.lastrowid)

    def get_recent_interactions(
        self, limit: int = 10, session_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if session_id:
                rows = conn.execute(
                    """
                    SELECT id, timestamp, user_input, response, session_id, device_id, channel
                    FROM interactions
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, timestamp, user_input, response, session_id, device_id, channel
                    FROM interactions
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def search_interactions(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        clean_query = " ".join(
            token for token in query.replace('"', " ").split() if token
        )
        if not clean_query:
            return []
        fts_expr = " OR ".join(f'"{tok}"*' for tok in clean_query.split()[:8])
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT i.id, i.timestamp, i.user_input, i.response, i.session_id, i.channel
                FROM interactions_fts f
                JOIN interactions i ON i.id = f.rowid
                WHERE interactions_fts MATCH ?
                ORDER BY bm25(interactions_fts)
                LIMIT ?
                """,
                (fts_expr, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Curated Notes / Long-Term Memory ---

    def save_note(self, title: str, content: str, tags: str = "") -> int:
        with self._connect() as conn:
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO notes (title, content, tags, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(title) DO UPDATE SET
                    content = excluded.content,
                    tags = excluded.tags,
                    updated_at = excluded.updated_at
                """,
                (title.strip(), content.strip(), tags.strip(), now),
            )
            row = conn.execute("SELECT id FROM notes WHERE title = ?", (title.strip(),)).fetchone()
            return int(row["id"])

    def search_notes(self, query: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if not query.strip():
                rows = conn.execute(
                    "SELECT id, title, content, tags, updated_at FROM notes ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]

            tokens = [t for t in query.replace('"', " ").split() if t]
            fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:8])
            rows = conn.execute(
                """
                SELECT n.id, n.title, n.content, n.tags, n.updated_at
                FROM notes_fts f
                JOIN notes n ON n.id = f.rowid
                WHERE notes_fts MATCH ?
                ORDER BY bm25(notes_fts)
                LIMIT ?
                """,
                (fts_expr, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_note(self, title: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM notes WHERE LOWER(title) = LOWER(?)", (title.strip(),))
            return cur.rowcount > 0

    # --- Preferences ---

    def set_preference(self, category: str, key: str, value: Any) -> None:
        serialized = value if isinstance(value, str) else json.dumps(value)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO preferences (category, key, value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (category.strip(), key.strip(), serialized, _utc_now_iso()),
            )

    def get_preference(self, category: str, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM preferences WHERE category = ? AND key = ?",
                (category.strip(), key.strip()),
            ).fetchone()
            if not row:
                return default
            raw = row["value"]
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return raw

    def list_preferences(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if category:
                rows = conn.execute(
                    "SELECT category, key, value, updated_at FROM preferences WHERE category = ? ORDER BY key",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT category, key, value, updated_at FROM preferences ORDER BY category, key"
                ).fetchall()
            return [dict(r) for r in rows]

    # --- Calendar & Unified Reminders ---

    def add_reminder(
        self,
        title: str,
        due_date: str,
        description: str = "",
        target_device_id: str = "",
        channel: str = "all",
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders
                    (title, description, due_date, is_completed, created_at, target_device_id, channel)
                VALUES (?, ?, ?, 0, ?, ?, ?)
                """,
                (title.strip(), description.strip(), due_date, _utc_now_iso(), target_device_id, channel),
            )
            return int(cur.lastrowid)

    def list_reminders(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if include_completed:
                rows = conn.execute(
                    "SELECT * FROM reminders ORDER BY due_date ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE is_completed = 0 ORDER BY due_date ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_due_reminders(self, now_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        cutoff = now_iso or datetime.now().isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE due_date <= ? AND is_completed = 0 AND notified_at IS NULL
                ORDER BY due_date ASC
                """,
                (cutoff,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_reminder_notified(self, reminder_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE reminders SET notified_at = ? WHERE id = ?",
                (_utc_now_iso(), reminder_id),
            )

    def complete_reminder(self, reminder_id: Optional[int] = None, title: Optional[str] = None) -> bool:
        with self._connect() as conn:
            if reminder_id is not None:
                cur = conn.execute(
                    "UPDATE reminders SET is_completed = 1 WHERE id = ?", (reminder_id,)
                )
                return cur.rowcount > 0
            if title:
                cur = conn.execute(
                    "UPDATE reminders SET is_completed = 1 WHERE LOWER(title) = LOWER(?) AND is_completed = 0",
                    (title.strip(),),
                )
                return cur.rowcount > 0
            return False

    def add_calendar_event(
        self,
        title: str,
        event_date: str,
        event_time: Optional[str] = None,
        description: str = "",
        create_reminder: bool = True,
    ) -> Dict[str, Any]:
        with self._connect() as conn:
            reminder_id: Optional[int] = None
            if create_reminder:
                due_iso = f"{event_date}T{event_time}:00" if event_time else f"{event_date}T09:00:00"
                r_cur = conn.execute(
                    """
                    INSERT INTO reminders (title, description, due_date, is_completed, created_at, channel)
                    VALUES (?, ?, ?, 0, ?, 'all')
                    """,
                    (title.strip(), description.strip(), due_iso, _utc_now_iso()),
                )
                reminder_id = int(r_cur.lastrowid)

            cur = conn.execute(
                """
                INSERT INTO calendar_events (title, event_date, event_time, description, reminder_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (title.strip(), event_date, event_time, description.strip(), reminder_id, _utc_now_iso()),
            )
            row = conn.execute(
                "SELECT * FROM calendar_events WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def get_calendar_events(
        self, event_date: Optional[str] = None, include_past: bool = False, limit: int = 20
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if event_date:
                rows = conn.execute(
                    """
                    SELECT * FROM calendar_events
                    WHERE event_date = ?
                    ORDER BY COALESCE(event_time, '99:99') ASC, id ASC
                    LIMIT ?
                    """,
                    (event_date, limit),
                ).fetchall()
            elif include_past:
                rows = conn.execute(
                    """
                    SELECT * FROM calendar_events
                    ORDER BY event_date ASC, COALESCE(event_time, '99:99') ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                today = datetime.now().strftime("%Y-%m-%d")
                rows = conn.execute(
                    """
                    SELECT * FROM calendar_events
                    WHERE event_date >= ?
                    ORDER BY event_date ASC, COALESCE(event_time, '99:99') ASC
                    LIMIT ?
                    """,
                    (today, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def remove_calendar_event(
        self,
        event_id: Optional[int] = None,
        title: Optional[str] = None,
        event_date: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = None
            if event_id is not None:
                row = conn.execute(
                    "SELECT * FROM calendar_events WHERE id = ?", (event_id,)
                ).fetchone()
            elif title and event_date:
                row = conn.execute(
                    "SELECT * FROM calendar_events WHERE LOWER(title) = LOWER(?) AND event_date = ? LIMIT 1",
                    (title.strip(), event_date),
                ).fetchone()
            elif title:
                row = conn.execute(
                    "SELECT * FROM calendar_events WHERE LOWER(title) = LOWER(?) LIMIT 1",
                    (title.strip(),),
                ).fetchone()
            if not row:
                return None
            removed = dict(row)
            if removed.get("reminder_id"):
                conn.execute("DELETE FROM reminders WHERE id = ?", (removed["reminder_id"],))
            conn.execute("DELETE FROM calendar_events WHERE id = ?", (removed["id"],))
            return removed

    # --- Contacts ---

    def upsert_contact(
        self,
        alias: str,
        name: str,
        email: str = "",
        phone: str = "",
        telegram_id: str = "",
        whatsapp_number: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO contacts (alias, name, email, phone, telegram_id, whatsapp_number)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    name = excluded.name,
                    email = COALESCE(NULLIF(excluded.email, ''), contacts.email),
                    phone = COALESCE(NULLIF(excluded.phone, ''), contacts.phone),
                    telegram_id = COALESCE(NULLIF(excluded.telegram_id, ''), contacts.telegram_id),
                    whatsapp_number = COALESCE(NULLIF(excluded.whatsapp_number, ''), contacts.whatsapp_number)
                """,
                (alias.strip().lower(), name.strip(), email.strip(), phone.strip(), telegram_id.strip(), whatsapp_number.strip()),
            )

    def get_contact(self, query: str) -> Optional[Dict[str, Any]]:
        q = query.strip().lower()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM contacts
                WHERE LOWER(alias) = ? OR LOWER(name) = ? OR LOWER(email) = ?
                LIMIT 1
                """,
                (q, q, q),
            ).fetchone()
            return dict(row) if row else None

    def list_contacts(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM contacts ORDER BY alias").fetchall()]

    # --- Learned Macros ---

    def save_macro(self, phrase: str, action_type: str, action_data: Any) -> None:
        payload = action_data if isinstance(action_data, str) else json.dumps(action_data)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO learned_commands (command_phrase, action_type, action_data, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(command_phrase) DO UPDATE SET
                    action_type = excluded.action_type,
                    action_data = excluded.action_data,
                    created_at = excluded.created_at
                """,
                (phrase.strip().lower(), action_type, payload, _utc_now_iso()),
            )

    def get_macro(self, phrase: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM learned_commands WHERE command_phrase = ?",
                (phrase.strip().lower(),),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            try:
                out["action_data"] = json.loads(out["action_data"])
            except (json.JSONDecodeError, TypeError):
                pass
            return out

    # --- Weather Offline Cache ---

    def cache_weather(self, location_key: str, payload: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO weather_cache (location_key, payload_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(location_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (location_key.strip().lower(), json.dumps(payload), _utc_now_iso()),
            )

    def get_cached_weather(self, location_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM weather_cache WHERE location_key = ?",
                (location_key.strip().lower(),),
            ).fetchone()
            if not row:
                return None
            return {
                "payload": json.loads(row["payload_json"]),
                "fetched_at": row["fetched_at"],
            }

    # --- Cognitive Episodic, Semantic Belief & Associative Graph Storage ---

    def add_episodic_memory(
        self,
        summary: str,
        embedding_blob: bytes,
        *,
        source_type: str = "interaction",
        importance: float = 5.0,
    ) -> int:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO episodic_memories
                    (summary, source_type, importance, access_count, last_accessed_at, created_at, archived, embedding)
                VALUES (?, ?, ?, 0, ?, ?, 0, ?)
                """,
                (summary.strip(), source_type, float(max(1.0, min(10.0, importance))), now, now, embedding_blob),
            )
            return int(cur.lastrowid)

    def list_episodic_memories(self, *, include_archived: bool = False, limit: int = 500) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if include_archived:
                rows = conn.execute(
                    "SELECT * FROM episodic_memories ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM episodic_memories WHERE archived = 0 ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def reinforce_episodes(self, episode_ids: List[int]) -> None:
        if not episode_ids:
            return
        now = _utc_now_iso()
        with self._connect() as conn:
            for eid in episode_ids:
                conn.execute(
                    """
                    UPDATE episodic_memories
                    SET access_count = access_count + 1, last_accessed_at = ?
                    WHERE id = ?
                    """,
                    (now, eid),
                )

    def archive_stale_episodes(self, cutoff_iso: str, max_importance: float = 2.5) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE episodic_memories
                SET archived = 1
                WHERE archived = 0 AND access_count = 0 AND importance <= ? AND created_at < ?
                """,
                (max_importance, cutoff_iso),
            )
            return int(cur.rowcount)

    def upsert_semantic_belief(
        self,
        subject: str,
        key: str,
        value: str,
        embedding_blob: bytes,
        *,
        confidence: float = 0.9,
    ) -> int:
        now = _utc_now_iso()
        subj = subject.strip().lower()
        k = key.strip().lower()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO semantic_beliefs (subject, key, value, confidence, updated_at, embedding)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(subject, key) DO UPDATE SET
                    value = excluded.value,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at,
                    embedding = excluded.embedding
                """,
                (subj, k, value.strip(), float(confidence), now, embedding_blob),
            )
            row = conn.execute(
                "SELECT id FROM semantic_beliefs WHERE subject = ? AND key = ?", (subj, k)
            ).fetchone()
            return int(row["id"])

    def list_semantic_beliefs(self, limit: int = 300) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM semantic_beliefs ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_kg_edge(
        self,
        src_entity: str,
        relation: str,
        dst_entity: str,
        *,
        weight: float = 1.0,
        evidence: str = "",
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kg_edges (src_entity, relation, dst_entity, weight, evidence, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(src_entity, relation, dst_entity) DO UPDATE SET
                    weight = MIN(10.0, kg_edges.weight + excluded.weight * 0.5),
                    evidence = COALESCE(NULLIF(excluded.evidence, ''), kg_edges.evidence),
                    updated_at = excluded.updated_at
                """,
                (
                    src_entity.strip().lower(),
                    relation.strip().lower().replace(" ", "_"),
                    dst_entity.strip().lower(),
                    float(weight),
                    evidence.strip(),
                    now,
                ),
            )

    def get_kg_neighbors(self, seed_entities: List[str], hops: int = 2, limit: int = 16) -> List[Dict[str, Any]]:
        seeds = {e.strip().lower() for e in seed_entities if e and e.strip()}
        if not seeds:
            return []
        seen_edges: Dict[int, Dict[str, Any]] = {}
        frontier = set(seeds)
        with self._connect() as conn:
            for _ in range(max(1, min(hops, 3))):
                if not frontier:
                    break
                placeholders = ",".join("?" for _ in frontier)
                params = list(frontier) + list(frontier) + [limit]
                rows = conn.execute(
                    f"""
                    SELECT * FROM kg_edges
                    WHERE src_entity IN ({placeholders}) OR dst_entity IN ({placeholders})
                    ORDER BY weight DESC, updated_at DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
                next_frontier: set[str] = set()
                for r in rows:
                    edge = dict(r)
                    seen_edges[edge["id"]] = edge
                    next_frontier.add(edge["src_entity"])
                    next_frontier.add(edge["dst_entity"])
                frontier = next_frontier - seeds
                seeds |= next_frontier
                if len(seen_edges) >= limit:
                    break
        return sorted(seen_edges.values(), key=lambda e: e["weight"], reverse=True)[:limit]

    def get_unconsolidated_interactions(self, after_id: int, limit: int = 40) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, user_input, response, session_id, device_id, channel
                FROM interactions
                WHERE id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (after_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
