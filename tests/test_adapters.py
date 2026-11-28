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
        self.assertTrue(args[0].endswith("/v0/inboxes/uncle%40agentmail.to/messages/m-1/reply"))

    def test_agentmail_percent_encodes_special_chars_once(self) -> None:
        post_resp = mock.MagicMock(ok=True, status_code=200)
        mail = AgentMailAdapter(
            base_url="https://api.sprites.dev/v1/gateway/agentmail/conn-1",
            inbox_id="uncle@agentmail.to",
        )
        raw_msg_id = "<CADJ6D3z8Fqaa6-rkW+bpDzeZb4=q1TWSm@mail.gmail.com>"
        with mock.patch("app.mail.requests.post", return_value=post_resp) as post_mock:
            mail.send_reply(
                to_addr="user@example.com",
                subject="Re: Help",
                body="Reply",
                in_reply_to=raw_msg_id,
            )
        url = post_mock.call_args.args[0]
        self.assertIn("/v0/inboxes/uncle%40agentmail.to/messages/", url)
        self.assertIn(
            "%3CCADJ6D3z8Fqaa6-rkW%2BbpDzeZb4%3Dq1TWSm%40mail.gmail.com%3E/reply",
            url,
        )
        self.assertNotIn("%25", url)

    def test_agentmail_reply_403_falls_back_to_send(self) -> None:
        resp_403 = mock.MagicMock(ok=False, status_code=403, text="Forbidden by gateway policy")
        resp_200 = mock.MagicMock(ok=True, status_code=200)
        mail = AgentMailAdapter(
            base_url="https://api.sprites.dev/v1/gateway/agentmail/conn-1",
            inbox_id="uncle@agentmail.to",
        )
        raw_msg_id = "<abc+123=xyz@mail.gmail.com>"
        with mock.patch("app.mail.requests.post", side_effect=[resp_403, resp_200]) as post_mock:
            with self.assertLogs("uncle_counsel.mail", level="ERROR") as logs:
                mail.send_reply(
                    to_addr="user@example.com",
                    subject="Bad Tuesday",
                    body="Sustained.",
                    in_reply_to=raw_msg_id,
                )
        self.assertEqual(post_mock.call_count, 2)
        fallback_url = post_mock.call_args_list[1].args[0]
        fallback_json = post_mock.call_args_list[1].kwargs["json"]
        self.assertTrue(fallback_url.endswith("/v0/inboxes/uncle%40agentmail.to/messages/send"))
        self.assertEqual(fallback_json["subject"], "Re: Bad Tuesday")
        self.assertEqual(fallback_json["headers"]["In-Reply-To"], raw_msg_id)
        self.assertEqual(fallback_json["headers"]["References"], raw_msg_id)
        self.assertTrue(any("403" in msg and "Forbidden by gateway policy" in msg for msg in logs.output))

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

    def test_gemini_max_tokens_retries_with_double_limit(self) -> None:
        resp_trunc = mock.MagicMock(status_code=200)
        resp_trunc.json.return_value = {
            "candidates": [
                {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "A motion has"}]}}
            ]
        }
        resp_ok = mock.MagicMock(status_code=200)
        resp_ok.json.return_value = {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": "Full ruling. - Uncle Counsel"}]}}
            ]
        }
        llm = GeminiRESTAdapter(base_url="https://example.com", model="gemini-2.5-flash")
        with mock.patch("app.llm.requests.post", side_effect=[resp_trunc, resp_ok]) as post_mock:
            with self.assertLogs("uncle_counsel.llm", level="WARNING"):
                out = llm.generate("sys", "usr")
        self.assertEqual(out, "Full ruling. - Uncle Counsel")
        first_cfg = post_mock.call_args_list[0].kwargs["json"]["generationConfig"]
        second_cfg = post_mock.call_args_list[1].kwargs["json"]["generationConfig"]
        self.assertEqual(first_cfg["maxOutputTokens"], 2048)
        self.assertEqual(first_cfg["thinkingConfig"], {"thinkingBudget": 0})
        self.assertEqual(second_cfg["maxOutputTokens"], 4096)

    def test_gemini_still_truncated_returns_safe_fallback(self) -> None:
        from app.llm import SAFE_PERSONA_FALLBACK

        resp_trunc = mock.MagicMock(status_code=200)
        resp_trunc.json.return_value = {
            "candidates": [
                {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "Cut off mid-"}]}}
            ]
        }
        llm = GeminiRESTAdapter(base_url="https://example.com", model="gemini-2.5-flash")
        with mock.patch("app.llm.requests.post", side_effect=[resp_trunc, resp_trunc]):
            with self.assertLogs("uncle_counsel.llm", level="WARNING"):
                out = llm.generate("sys", "usr")
        self.assertEqual(out, SAFE_PERSONA_FALLBACK)
        self.assertNotIn("Cut off mid-", out)

    def test_gemini_retries_without_thinking_config_on_400(self) -> None:
        resp_400 = mock.MagicMock(status_code=400)
        resp_ok = mock.MagicMock(status_code=200)
        resp_ok.json.return_value = {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": "Sustained. - Uncle Counsel"}]}}
            ]
        }
        llm = GeminiRESTAdapter(base_url="https://example.com", model="gemini-legacy")
        with mock.patch("app.llm.requests.post", side_effect=[resp_400, resp_ok]) as post_mock:
            with self.assertLogs("uncle_counsel.llm", level="WARNING"):
                out = llm.generate("sys", "usr")
        self.assertEqual(out, "Sustained. - Uncle Counsel")
        self.assertIn("thinkingConfig", post_mock.call_args_list[0].kwargs["json"]["generationConfig"])
        self.assertNotIn("thinkingConfig", post_mock.call_args_list[1].kwargs["json"]["generationConfig"])

    def test_connection_error_retries_and_uses_connection_close(self) -> None:
        import requests
        from app.llm import retry_with_backoff

        post_resp = mock.MagicMock()
        mail = AgentMailAdapter(
            base_url="https://api.agentmail.to",
            inbox_id="uncle@agentmail.to",
            api_key="am-key",
        )
        with mock.patch("app.llm.time.sleep", return_value=None):
            with mock.patch(
                "app.mail.requests.post",
                side_effect=[requests.exceptions.SSLError("SSLEOFError"), post_resp],
            ) as post_mock:
                retry_with_backoff(
                    lambda: mail.send_reply(
                        to_addr="alice@example.com",
                        subject="Re: Hi",
                        body="Ruling.",
                        in_reply_to="m-1",
                    )
                )
        self.assertEqual(post_mock.call_count, 2)
        self.assertEqual(post_mock.call_args.kwargs["headers"].get("Connection"), "close")


if __name__ == "__main__":
    unittest.main()
