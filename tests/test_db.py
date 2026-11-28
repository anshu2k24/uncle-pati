"""Tests for app.db using in-memory SQLite."""

from __future__ import annotations

import sqlite3
import unittest

from app.db import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = Database(":memory:")

    def tearDown(self) -> None:
        self.db.close()

    def test_save_entry_and_idempotency(self) -> None:
        self.assertFalse(self.db.has_message("msg-1"))
        row_id = self.db.save_entry(
            message_id="msg-1",
            sender="User@Example.com",
            received_at="2026-11-28T10:00:00+00:00",
            subject="Rough day",
            body="Spilled coffee on my keyboard.",
            summary="Spilled coffee on keyboard.",
            mood_tag="annoyed",
            topics="work,coffee",
            uncle_reply="Motion to ban mugs.",
        )
        self.assertGreater(row_id, 0)
        self.assertTrue(self.db.has_message("msg-1"))

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.save_entry(
                message_id="msg-1",
                sender="user@example.com",
                received_at="2026-11-28T10:00:00+00:00",
                subject="Dup",
                body="Dup",
            )

    def test_recent_entries_chronological_order(self) -> None:
        for i in range(1, 7):
            self.db.save_entry(
                message_id=f"msg-{i}",
                sender="user@example.com",
                received_at=f"2026-11-28T10:0{i}:00+00:00",
                subject=f"Entry {i}",
                body=f"Body {i}",
            )
        recent = self.db.get_recent_entries(limit=5)
        self.assertEqual([e.message_id for e in recent], ["msg-2", "msg-3", "msg-4", "msg-5", "msg-6"])

    def test_due_followups_and_crisis_exclusion(self) -> None:
        id1 = self.db.save_entry(
            message_id="msg-due",
            sender="user@example.com",
            received_at="2026-11-25T10:00:00+00:00",
            subject="Job interview",
            body="Waiting to hear back.",
            is_unresolved=True,
            followup_due="2026-11-27T10:00:00+00:00",
            is_crisis=False,
        )
        # Crisis entries must never trigger snarky follow-ups
        self.db.save_entry(
            message_id="msg-crisis",
            sender="user@example.com",
            received_at="2026-11-25T10:00:00+00:00",
            subject="Help",
            body="Crisis",
            is_unresolved=True,
            followup_due="2026-11-27T10:00:00+00:00",
            is_crisis=True,
        )
        due = self.db.get_due_followups("2026-11-28T00:00:00+00:00")
        self.assertEqual([e.id for e in due], [id1])

        self.db.mark_followup_sent(id1, "2026-11-28T00:01:00+00:00")
        self.assertEqual(self.db.get_due_followups("2026-11-28T00:02:00+00:00"), [])

    def test_case_file_upsert(self) -> None:
        self.db.upsert_case_fact("person", "boss_alex", "Alex is the micromanaging boss")
        self.db.upsert_case_fact("person", "boss_alex", "Alex apologized after the demo")
        facts = self.db.get_case_file()
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].fact, "Alex apologized after the demo")

    def test_weekly_report_tracking(self) -> None:
        self.assertFalse(self.db.has_weekly_report("2026-W48"))
        self.db.record_weekly_report("2026-W48", "user@example.com", "Case closed.")
        self.assertTrue(self.db.has_weekly_report("2026-W48"))


if __name__ == "__main__":
    unittest.main()
