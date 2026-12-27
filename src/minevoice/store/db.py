"""SQLite persistence: conversation history, FTS5 long-term facts, reminders, and audit log."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from minevoice.paths import AppPaths, get_paths


@dataclass(frozen=True, slots=True)
class StoredMessage:
    """Single conversation turn stored in SQLite."""

    id: int
    session_id: str
    role: str
    content: str
    tool_calls_json: str | None
    tool_call_id: str | None
    created_at: float


@dataclass(frozen=True, slots=True)
class StoredFact:
    """Long-term user memory fact indexed by FTS5."""

    id: int
    fact: str
    tags: str
    created_at: float


@dataclass(frozen=True, slots=True)
class StoredReminder:
    """Scheduled reminder record."""

    id: str
    text: str
    trigger_at: float
    cron_expr: str | None
    is_recurring: bool
    status: str
    created_at: float


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Audit log entry for tool execution."""

    id: int
    tool_name: str
    args_json: str
    risk: str
    approved: bool
    status: str
    output_summary: str
    created_at: float


class MineVoiceDB:
    """Thread-safe SQLite store with FTS5 memory search."""

    def __init__(self, db_path: Path | None = None, *, paths: AppPaths | None = None) -> None:
        active_paths = paths or get_paths()
        self.db_path = db_path or active_paths.db_file
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        """Close the SQLite connection cleanly."""
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_calls_json TEXT,
                    tool_call_id TEXT,
                    is_summary INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fact TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                    fact,
                    tags,
                    content='facts',
                    content_rowid='id',
                    tokenize='unicode61'
                );

                CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
                    INSERT INTO facts_fts(rowid, fact, tags) VALUES (new.id, new.fact, new.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
                    INSERT INTO facts_fts(facts_fts, rowid, fact, tags)
                    VALUES ('delete', old.id, old.fact, old.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE ON facts BEGIN
                    INSERT INTO facts_fts(facts_fts, rowid, fact, tags)
                    VALUES ('delete', old.id, old.fact, old.tags);
                    INSERT INTO facts_fts(rowid, fact, tags) VALUES (new.id, new.fact, new.tags);
                END;

                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    trigger_at REAL NOT NULL,
                    cron_expr TEXT,
                    is_recurring INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    approved INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    output_summary TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_time ON audit(created_at DESC);
                """
            )
            self._conn.commit()

    # ---- Messages & conversation continuity ----

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        is_summary: bool = False,
    ) -> int:
        """Append a message turn to SQLite and return row id."""
        tc_json = json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO messages (session_id, role, content, tool_calls_json, tool_call_id, is_summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, role, content, tc_json, tool_call_id, int(is_summary), time.time()),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def get_messages(self, session_id: str, *, limit: int = 40) -> list[StoredMessage]:
        """Fetch the most recent messages for a session in chronological order."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, session_id, role, content, tool_calls_json, tool_call_id, created_at
                FROM messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        return [
            StoredMessage(
                id=int(r["id"]),
                session_id=str(r["session_id"]),
                role=str(r["role"]),
                content=str(r["content"]),
                tool_calls_json=r["tool_calls_json"],
                tool_call_id=r["tool_call_id"],
                created_at=float(r["created_at"]),
            )
            for r in reversed(rows)
        ]

    def latest_session_id(self) -> str | None:
        """Return the most recently active session_id if any."""
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id FROM messages ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return str(row["session_id"]) if row else None

    def compact_session(
        self,
        session_id: str,
        *,
        max_messages: int = 30,
        keep_recent: int = 12,
        summarizer: Any = None,
    ) -> bool:
        """Summarize older messages in a long conversation into one compact summary row."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content, tool_calls_json FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
            if len(rows) <= max_messages or len(rows) <= keep_recent:
                return False

            split_idx = len(rows) - keep_recent
            while split_idx > 0 and str(rows[split_idx]["role"]) == "tool":
                split_idx -= 1
            if split_idx <= 0:
                return False

            to_summarize = rows[:split_idx]
            ids_to_delete = [int(r["id"]) for r in to_summarize]
            transcript = "\n".join(
                f"{r['role']}: {str(r['content'])[:240]}" for r in to_summarize if r["content"]
            )
            if summarizer is not None:
                summary_text = str(summarizer(transcript))
            else:
                lines = [line for line in transcript.splitlines() if line.strip()]
                summary_text = "خلاصه‌ی گفتگوی قبلی:\n" + "\n".join(lines[-8:])

            placeholders = ",".join("?" for _ in ids_to_delete)
            self._conn.execute(f"DELETE FROM messages WHERE id IN ({placeholders})", ids_to_delete)
            self._conn.execute(
                """
                INSERT INTO messages (session_id, role, content, is_summary, created_at)
                VALUES (?, 'system', ?, 1, ?)
                """,
                (session_id, summary_text, time.time()),
            )
            self._conn.commit()
            return True

    # ---- Long-term facts (FTS5) ----

    def add_fact(self, fact: str, tags: str = "") -> int:
        """Store a long-term fact in SQLite + FTS5."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO facts (fact, tags, created_at) VALUES (?, ?, ?)",
                (fact.strip(), tags.strip(), time.time()),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def search_facts(self, query: str, *, limit: int = 5) -> list[StoredFact]:
        """Search long-term facts using FTS5 with safe LIKE fallback."""
        cleaned = query.strip()
        if not cleaned:
            return self.list_facts(limit=limit)
        with self._lock:
            tokens = [tok.replace('"', "") for tok in cleaned.split() if tok.strip()]
            fts_query = " OR ".join(f'"{tok}"*' for tok in tokens[:8])
            rows: list[sqlite3.Row] = []
            if fts_query:
                try:
                    rows = self._conn.execute(
                        """
                        SELECT f.id, f.fact, f.tags, f.created_at
                        FROM facts_fts
                        JOIN facts f ON f.id = facts_fts.rowid
                        WHERE facts_fts MATCH ?
                        ORDER BY bm25(facts_fts)
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                rows = self._conn.execute(
                    """
                    SELECT id, fact, tags, created_at
                    FROM facts
                    WHERE fact LIKE ? OR tags LIKE ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (f"%{cleaned}%", f"%{cleaned}%", limit),
                ).fetchall()
        return [
            StoredFact(
                id=int(r["id"]),
                fact=str(r["fact"]),
                tags=str(r["tags"]),
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def list_facts(self, *, limit: int = 25) -> list[StoredFact]:
        """List stored long-term facts newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, fact, tags, created_at FROM facts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            StoredFact(
                id=int(r["id"]),
                fact=str(r["fact"]),
                tags=str(r["tags"]),
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def delete_fact(self, fact_id: int) -> bool:
        """Delete a stored fact by id."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Reminders ----

    def upsert_reminder(
        self,
        reminder_id: str,
        text: str,
        trigger_at: float,
        *,
        cron_expr: str | None = None,
        is_recurring: bool = False,
        status: str = "pending",
    ) -> None:
        """Insert or update a reminder."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO reminders (id, text, trigger_at, cron_expr, is_recurring, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    text = excluded.text,
                    trigger_at = excluded.trigger_at,
                    cron_expr = excluded.cron_expr,
                    is_recurring = excluded.is_recurring,
                    status = excluded.status
                """,
                (
                    reminder_id,
                    text,
                    trigger_at,
                    cron_expr,
                    int(is_recurring),
                    status,
                    time.time(),
                ),
            )
            self._conn.commit()

    def list_reminders(self, *, status: str | None = "pending") -> list[StoredReminder]:
        """List reminders filtered by status (or all if status is None)."""
        with self._lock:
            if status is None:
                rows = self._conn.execute(
                    "SELECT * FROM reminders ORDER BY trigger_at ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM reminders WHERE status = ? ORDER BY trigger_at ASC",
                    (status,),
                ).fetchall()
        return [
            StoredReminder(
                id=str(r["id"]),
                text=str(r["text"]),
                trigger_at=float(r["trigger_at"]),
                cron_expr=r["cron_expr"],
                is_recurring=bool(r["is_recurring"]),
                status=str(r["status"]),
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def mark_reminder_status(self, reminder_id: str, status: str) -> bool:
        """Update reminder status ('pending', 'fired', 'cancelled')."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE reminders SET status = ? WHERE id = ?",
                (status, reminder_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Audit log ----

    def log_audit(
        self,
        *,
        tool_name: str,
        args: dict[str, Any] | str,
        risk: str,
        approved: bool,
        status: str,
        output_summary: str,
    ) -> int:
        """Record every tool invocation in the audit table."""
        args_json = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO audit (tool_name, args_json, risk, approved, status, output_summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tool_name,
                    args_json[:2000],
                    risk,
                    int(approved),
                    status,
                    output_summary[:2000],
                    time.time(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_audit(self, *, limit: int = 100) -> list[AuditEntry]:
        """Return recent audit entries newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            AuditEntry(
                id=int(r["id"]),
                tool_name=str(r["tool_name"]),
                args_json=str(r["args_json"]),
                risk=str(r["risk"]),
                approved=bool(r["approved"]),
                status=str(r["status"]),
                output_summary=str(r["output_summary"]),
                created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def clear_audit(self) -> int:
        """Delete all audit log records and return count removed."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM audit")
            self._conn.commit()
            return cur.rowcount
