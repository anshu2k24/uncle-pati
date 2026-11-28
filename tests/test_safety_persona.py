"""Tests for app.safety and app.persona."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.db import CaseFact, Entry
from app.persona import build_reply_prompts, load_persona
from app.safety import (
    build_crisis_reply,
    detect_crisis,
    detect_grief,
    strip_quoted_and_signature,
)


class SafetyAndPersonaTests(unittest.TestCase):
    def test_strip_quoted_and_signature(self) -> None:
        raw = (
            "Today was wild.\n"
            "> old quoted line\n"
            "Still annoyed about it.\n"
            "\n"
            "On Mon, Nov 27, 2026 at 9:00 AM Uncle Counsel wrote:\n"
            "> Motion to dismiss.\n"
        )
        cleaned = strip_quoted_and_signature(raw)
        self.assertEqual(cleaned, "Today was wild.\nStill annoyed about it.")

        with_sig = "Rough meeting.\n-- \nSent from my desk"
        self.assertEqual(strip_quoted_and_signature(with_sig), "Rough meeting.")

    def test_crisis_detection_keyword_and_llm(self) -> None:
        self.assertTrue(detect_crisis("I want to kill myself tonight."))
        self.assertTrue(detect_crisis("Thinking about self-harm again."))
        self.assertFalse(detect_crisis("I spilled soup on my laptop.", llm_classifier=lambda _: False))
        # Either keyword OR LLM triggers crisis mode
        self.assertTrue(detect_crisis("Nothing matters anymore.", llm_classifier=lambda _: True))

    def test_crisis_reply_drops_persona(self) -> None:
        reply = build_crisis_reply("Call 988 in the US.")
        self.assertIn("Call 988 in the US.", reply)
        self.assertNotIn("Uncle Counsel", reply)
        self.assertNotIn("Objection", reply)

    def test_grief_detection(self) -> None:
        self.assertTrue(detect_grief("My dog passed away this morning."))
        self.assertFalse(detect_grief("My code passed all tests this morning."))

    def test_prompt_assembly_includes_persona_case_history_and_grief(self) -> None:
        persona = load_persona(Path("PERSONA.md"))
        facts = [CaseFact(1, "person", "boss_alex", "Alex loves 8am meetings", "2026-11-27T00:00:00+00:00")]
        entries = [
            Entry(
                id=1,
                message_id="m1",
                sender="a@b.com",
                received_at="2026-11-27T10:00:00+00:00",
                subject="Monday",
                body="Tired",
                summary="Survived Monday 8am meeting.",
                mood_tag="tired",
                topics="work",
                uncle_reply="...",
                is_unresolved=False,
                followup_due=None,
                followup_sent_at=None,
                is_crisis=False,
            )
        ]
        sys_prompt, usr_prompt = build_reply_prompts(
            persona_text=persona,
            case_facts=facts,
            recent_entries=entries,
            subject="Loss",
            entry_body="My grandma passed away.",
            is_grief=True,
        )
        self.assertIn("Uncle Counsel", sys_prompt)
        self.assertIn("GRIEF MODE ACTIVE", sys_prompt)
        self.assertIn("Alex loves 8am meetings", usr_prompt)
        self.assertIn("Survived Monday 8am meeting.", usr_prompt)
        self.assertIn("<<<BEGIN_UNTRUSTED_ENTRY>>>", usr_prompt)


if __name__ == "__main__":
    unittest.main()
