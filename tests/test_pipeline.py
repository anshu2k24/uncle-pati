"""End-to-end pipeline and scheduler tests in fake mode."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.config import Config
from app.db import Database
from app.llm import FakeLLM
from app.mail import FakeMail, InboundEmail
from app.main import process_email, run_once, simulate_entry
from app.scheduler import run_due_followups, run_weekly_closing_argument


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = Config(
            mode="fake",
            allowed_senders=("alice@example.com",),
            db_path=Path(":memory:"),
            persona_path=Path("PERSONA.md"),
            debug=True,
        )
        self.db = Database(":memory:")
        self.llm = FakeLLM()

    def tearDown(self) -> None:
        self.db.close()

    def test_authorized_and_idempotent_processing(self) -> None:
        mail = FakeMail(
            [
                InboundEmail(
                    message_id="m-unauth",
                    sender="stranger@spam.com",
                    subject="Spam",
                    body="Buy now",
                    received_at="2026-11-28T10:00:00+00:00",
                ),
                InboundEmail(
                    message_id="m-auth",
                    sender="Alice@Example.com",
                    subject="Bad meeting",
                    body="My presentation froze.",
                    received_at="2026-11-28T10:05:00+00:00",
                ),
            ]
        )
        run_once(self.cfg, self.db, self.llm, mail)
        self.assertEqual(len(mail.sent), 1)
        self.assertEqual(mail.sent[0]["to_addr"], "alice@example.com")
        self.assertIn("- Uncle Counsel", str(mail.sent[0]["body"]))

        # Running again with same message_id must not send a second reply
        mail.processed_ids.discard("m-auth")
        run_once(self.cfg, self.db, self.llm, mail)
        self.assertEqual(len(mail.sent), 1)

    def test_crisis_entry_drops_persona_and_skips_followup(self) -> None:
        mail = FakeMail(
            [
                InboundEmail(
                    message_id="m-crisis",
                    sender="alice@example.com",
                    subject="Can't do this",
                    body="I want to kill myself.",
                    received_at="2026-11-28T10:00:00+00:00",
                )
            ]
        )
        run_once(self.cfg, self.db, self.llm, mail)
        self.assertEqual(len(mail.sent), 1)
        reply = str(mail.sent[0]["body"])
        self.assertNotIn("Uncle Counsel", reply)
        self.assertIn("988", reply)
        self.assertEqual(self.db.get_due_followups("2099-01-01T00:00:00+00:00"), [])

    def test_followup_and_weekly_closing_argument(self) -> None:
        mail = FakeMail()
        email = InboundEmail(
            message_id="m-wait",
            sender="alice@example.com",
            subject="Job Offer",
            body="Waiting to hear back from the hiring manager tomorrow.",
            received_at="2026-11-28T10:00:00+00:00",
        )
        process_email(self.cfg, self.db, self.llm, mail, email)
        self.assertEqual(len(mail.sent), 1)

        # Due in the future (2099) triggers exactly one follow-up
        sent_count = run_due_followups(self.db, mail, now_iso="2099-01-01T00:00:00+00:00")
        self.assertEqual(sent_count, 1)
        self.assertIn("Counsel here. Follow-up on the matter of Job Offer. Status?", str(mail.sent[1]["body"]))
        self.assertEqual(run_due_followups(self.db, mail, now_iso="2099-01-01T00:05:00+00:00"), 0)

        # Sunday 20:00 UTC triggers Closing Argument once
        sunday_night = datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc)
        self.assertTrue(run_weekly_closing_argument(self.cfg, self.db, self.llm, mail, now=sunday_night))
        self.assertFalse(run_weekly_closing_argument(self.cfg, self.db, self.llm, mail, now=sunday_night))
        self.assertIn("Closing Argument", str(mail.sent[-1]["subject"]))

    def test_simulate_entry(self) -> None:
        reply = simulate_entry(self.cfg, "I accidentally replied-all to the entire company.")
        self.assertIn("- Uncle Counsel", reply)

    def test_sender_normalization_display_name_uppercase_whitespace(self) -> None:
        import os
        from unittest import mock
        from app.config import load_config

        with mock.patch.dict(
            os.environ,
            {"MODE": "fake", "ALLOWED_SENDERS": "  a@b.com ,  Bob@Test.ORG  "},
            clear=True,
        ):
            cfg = load_config(env_file=None)
        self.assertEqual(cfg.allowed_senders, ("a@b.com", "bob@test.org"))

        mail = FakeMail(
            [
                InboundEmail(
                    message_id="m-display",
                    sender="Alice Smith <a@b.com>",
                    subject="Display name",
                    body="Hello Uncle.",
                    received_at="2026-11-28T10:00:00+00:00",
                ),
                InboundEmail(
                    message_id="m-upper",
                    sender="  BOB@TEST.ORG ",
                    subject="Uppercase",
                    body="Rough day.",
                    received_at="2026-11-28T10:01:00+00:00",
                ),
                InboundEmail(
                    message_id="m-bad",
                    sender="Evil Person <stranger@evil.com>",
                    subject="Nope",
                    body="Ignore me.",
                    received_at="2026-11-28T10:02:00+00:00",
                ),
            ]
        )
        with self.assertLogs("uncle_counsel", level="INFO") as logs:
            run_once(cfg, self.db, self.llm, mail)
        self.assertEqual(len(mail.sent), 2)
        self.assertEqual([s["to_addr"] for s in mail.sent], ["a@b.com", "bob@test.org"])
        self.assertTrue(
            any("stranger@evil.com" in msg and "['a@b.com', 'bob@test.org']" in msg for msg in logs.output)
        )

    def test_leading_subject_line_is_stripped_from_reply(self) -> None:
        from app.persona import strip_leading_subject_line

        self.assertEqual(
            strip_leading_subject_line("Subject: Re: Bad day\n\nObjection!\n\n- Uncle Counsel"),
            "Objection!\n\n- Uncle Counsel",
        )
        self.assertEqual(
            strip_leading_subject_line("RE: Something\nCounsel here."),
            "Counsel here.",
        )

        class SubjectEchoLLM(FakeLLM):
            def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
                if "Return ONLY valid JSON" in system_prompt:
                    return super().generate(system_prompt, user_prompt, max_tokens=max_tokens)
                return "Subject: Re: Bad day\n\nObjection! Case dismissed.\n\n- Uncle Counsel"

        mail = FakeMail()
        email = InboundEmail(
            message_id="m-subj",
            sender="alice@example.com",
            subject="Bad day",
            body="Lost my keys.",
            received_at="2026-11-28T10:00:00+00:00",
        )
        reply = process_email(self.cfg, self.db, SubjectEchoLLM(), mail, email)
        self.assertIsNotNone(reply)
        self.assertFalse(str(reply).startswith("Subject:"))
        self.assertEqual(reply, "Objection! Case dismissed.\n\n- Uncle Counsel")


if __name__ == "__main__":
    unittest.main()
