"""SQLite persistence for diary entries, case file facts, and weekly reports."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class Entry:
    """A single diary email entry and Uncle Counsel's reply."""

    id: int
    message_id: str
    sender: str
    received_at: str
    subject: str
    body: str
    summary: str
    mood_tag: str
    topics: str
    uncle_reply: str
    is_unresolved: bool
    followup_due: str | None
    followup_sent_at: str | None
    is_crisis: bool


@dataclass(frozen=True)
class CaseFact:
    """A compact fact in the user's running case file."""

    id: int
    category: str
    key: str
    fact: str
    updated_at: str


class Database:
    """SQLite wrapper managing diary entries, case file, and weekly summaries."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT UNIQUE NOT NULL,
                    sender TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    mood_tag TEXT NOT NULL DEFAULT '',
                    topics TEXT NOT NULL DEFAULT '',
                    uncle_reply TEXT NOT NULL DEFAULT '',
                    is_unresolved INTEGER NOT NULL DEFAULT 0,
                    followup_due TEXT,
                    followup_sent_at TEXT,
                    is_crisis INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS case_file (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL,
                    fact TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(category, key)
                );

                CREATE TABLE IF NOT EXISTS weekly_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    week_key TEXT UNIQUE NOT NULL,
                    recipient TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    body TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> Entry:
        return Entry(
            id=row["id"],
            message_id=row["message_id"],
            sender=row["sender"],
            received_at=row["received_at"],
            subject=row["subject"],
            body=row["body"],
            summary=row["summary"],
            mood_tag=row["mood_tag"],
            topics=row["topics"],
            uncle_reply=row["uncle_reply"],
            is_unresolved=bool(row["is_unresolved"]),
            followup_due=row["followup_due"],
            followup_sent_at=row["followup_sent_at"],
            is_crisis=bool(row["is_crisis"]),
        )

    def has_message(self, message_id: str) -> bool:
        """Return True if a message_id has already been recorded."""
        cur = self.conn.execute(
            "SELECT 1 FROM entries WHERE message_id = ? LIMIT 1",
            (message_id,),
        )
        return cur.fetchone() is not None

    def save_entry(
        self,
        *,
        message_id: str,
        sender: str,
        received_at: str,
        subject: str,
        body: str,
        summary: str = "",
        mood_tag: str = "",
        topics: str = "",
        uncle_reply: str = "",
        is_unresolved: bool = False,
        followup_due: str | None = None,
        is_crisis: bool = False,
    ) -> int:
        """Insert a processed entry and return its row id."""
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO entries (
                    message_id, sender, received_at, subject, body,
                    summary, mood_tag, topics, uncle_reply,
                    is_unresolved, followup_due, is_crisis
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    sender.strip().lower(),
                    received_at,
                    subject,
                    body,
                    summary,
                    mood_tag,
                    topics,
                    uncle_reply,
                    int(is_unresolved),
                    followup_due,
                    int(is_crisis),
                ),
            )
            assert cur.lastrowid is not None
            return cur.lastrowid

    def get_recent_entries(self, limit: int = 5) -> list[Entry]:
        """Return the most recent entries in chronological order (oldest first)."""
        cur = self.conn.execute(
            "SELECT * FROM entries ORDER BY received_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        rows = cur.fetchall()
        return [self._row_to_entry(r) for r in reversed(rows)]

    def get_entries_since(self, since_iso: str) -> list[Entry]:
        """Return entries received at or after since_iso, ordered chronologically."""
        cur = self.conn.execute(
            "SELECT * FROM entries WHERE received_at >= ? ORDER BY received_at ASC, id ASC",
            (since_iso,),
        )
        return [self._row_to_entry(r) for r in cur.fetchall()]

    def get_due_followups(self, now_iso: str) -> list[Entry]:
        """Return unresolved entries whose follow-up is due and not yet sent."""
        cur = self.conn.execute(
            """
            SELECT * FROM entries
            WHERE is_unresolved = 1
              AND is_crisis = 0
              AND followup_due IS NOT NULL
              AND followup_sent_at IS NULL
              AND followup_due <= ?
            ORDER BY followup_due ASC, id ASC
            """,
            (now_iso,),
        )
        return [self._row_to_entry(r) for r in cur.fetchall()]

    def mark_followup_sent(self, entry_id: int, sent_at: str | None = None) -> None:
        """Mark an entry's follow-up as sent so it is never sent twice."""
        ts = sent_at or utc_now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE entries SET followup_sent_at = ? WHERE id = ?",
                (ts, entry_id),
            )

    def upsert_case_fact(self, category: str, key: str, fact: str) -> None:
        """Insert or update a compact fact in the user's case file."""
        cat = category.strip().lower() or "fact"
        norm_key = key.strip().lower()[:80]
        clean_fact = fact.strip()[:300]
        if not norm_key or not clean_fact:
            return
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO case_file (category, key, fact, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    fact = excluded.fact,
                    updated_at = excluded.updated_at
                """,
                (cat, norm_key, clean_fact, utc_now_iso()),
            )

    def get_case_file(self, limit: int = 25) -> list[CaseFact]:
        """Return the most recently updated case file facts."""
        cur = self.conn.execute(
            "SELECT * FROM case_file ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return [
            CaseFact(
                id=r["id"],
                category=r["category"],
                key=r["key"],
                fact=r["fact"],
                updated_at=r["updated_at"],
            )
            for r in cur.fetchall()
        ]

    def has_weekly_report(self, week_key: str) -> bool:
        """Return True if a Closing Argument was already sent for week_key."""
        cur = self.conn.execute(
            "SELECT 1 FROM weekly_reports WHERE week_key = ? LIMIT 1",
            (week_key,),
        )
        return cur.fetchone() is not None

    def record_weekly_report(self, week_key: str, recipient: str, body: str) -> None:
        """Record a sent weekly Closing Argument."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO weekly_reports (week_key, recipient, sent_at, body)
                VALUES (?, ?, ?, ?)
                """,
                (week_key, recipient.strip().lower(), utc_now_iso(), body),
            )
