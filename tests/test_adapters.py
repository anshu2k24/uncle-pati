"""Tests for local and REST adapters with mocked HTTP requests."""

from __future__ import annotations

import unittest
from unittest import mock

from app.llm import GeminiRESTAdapter, OllamaRESTAdapter
from app.mail import AgentMailAdapter


class AdapterTests(unittest.TestCase):
    def test_gemini_adapter_sends_expected_payload(self) -> None:
        fake_resp = mock.MagicMock()
        fake_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Sustained. - Uncle Counsel"}]}}]
        }
        with mock.patch("app.llm.requests.post", return_value=fake_resp) as post_mock:
            llm = GeminiRESTAdapter(
                base_url="https://generativelanguage.googleapis.com",
                model="gemini-2.5-flash",
                api_key="test-key",
            )
            out = llm.generate("sys", "usr")
        self.assertEqual(out, "Sustained. - Uncle Counsel")
        _, kwargs = post_mock.call_args
        self.assertEqual(kwargs["params"], {"key": "test-key"})

    def test_ollama_adapter_without_key_omits_auth_header(self) -> None:
        fake_resp = mock.MagicMock()
        fake_resp.json.return_value = {"message": {"content": "NO"}}
        with mock.patch("app.llm.requests.post", return_value=fake_resp) as post_mock:
            llm = OllamaRESTAdapter(
                base_url="https://api.sprites.dev/v1/gateway/ollama/conn-1",
                model="llama3.2",
                api_key=None,
            )
            self.assertFalse(llm.classify_crisis("I spilled coffee."))
        _, kwargs = post_mock.call_args
        self.assertNotIn("Authorization", kwargs["headers"])

    def test_agentmail_adapter_poll_and_reply(self) -> None:
        get_resp = mock.MagicMock()
        get_resp.json.return_value = {
            "messages": [
                {
                    "message_id": "m-1",
                    "from": "user@example.com",
                    "subject": "Help",
                    "text": "Bad day",
                    "labels": ["received"],
                },
                {
                    "message_id": "m-sent",
                    "from": "uncle@agentmail.to",
                    "subject": "Re: Help",
                    "text": "Old reply",
                    "labels": ["sent"],
                },
            ]
        }
        post_resp = mock.MagicMock()

        mail = AgentMailAdapter(
            base_url="https://api.agentmail.to",
            inbox_id="uncle@agentmail.to",
            api_key="am-key",
        )
        with mock.patch("app.mail.requests.get", return_value=get_resp):
            unread = mail.poll_unread()
        self.assertEqual(len(unread), 1)
        self.assertEqual(unread[0].message_id, "m-1")

        with mock.patch("app.mail.requests.post", return_value=post_resp) as post_mock:
            mail.send_reply(to_addr="user@example.com", subject="Re: Help", body="Reply", in_reply_to="m-1")
        args, _ = post_mock.call_args
        self.assertTrue(args[0].endswith("/v0/inboxes/uncle@agentmail.to/messages/m-1/reply"))

    def test_sprite_mode_factories_omit_api_keys(self) -> None:
        from app.config import Config
        from app.llm import GeminiRESTAdapter, create_llm_adapter
        from app.mail import AgentMailAdapter, create_mail_adapter

        cfg = Config(
            mode="sprite",
            llm_provider="gemini",
            agentmail_inbox_id="uncle@agentmail.to",
            sprite_llm_connector_url="https://api.sprites.dev/v1/gateway/gemini/conn-llm",
            sprite_mail_connector_url="https://api.sprites.dev/v1/gateway/agentmail/conn-mail",
        )
        cfg.validate()
        llm = create_llm_adapter(cfg)
        mail = create_mail_adapter(cfg)
        self.assertIsInstance(llm, GeminiRESTAdapter)
        self.assertIsNone(llm.api_key)
        self.assertIsInstance(mail, AgentMailAdapter)
        self.assertIsNone(mail.api_key)


if __name__ == "__main__":
    unittest.main()
