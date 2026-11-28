"""Tests for app.webhook (Svix verification, /health, /webhook, /tick, idempotency, catch-up)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from app.config import Config
from app.db import Database
from app.llm import FakeLLM
from app.mail import FakeMail
from app.webhook import create_webhook_server, verify_svix_signature


def _make_svix_headers(secret: str, raw_body: bytes, *, svix_id: str = "msg_test123", ts: int | None = None) -> dict[str, str]:
    timestamp = str(int(time.time()) if ts is None else ts)
    key = base64.b64decode(secret[len("whsec_") :]) if secret.startswith("whsec_") else secret.encode("utf-8")
    signed = f"{svix_id}.{timestamp}.".encode("utf-8") + raw_body
    sig = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode("ascii")
    return {
        "svix-id": svix_id,
        "svix-timestamp": timestamp,
        "svix-signature": f"v1,{sig}",
        "Content-Type": "application/json",
    }


class WebhookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = "whsec_" + base64.b64encode(b"super-secret-signing-key-32bytes").decode("ascii")
        self.cfg = Config(
            mode="fake",
            allowed_senders=("alice@example.com",),
            db_path=Path(":memory:"),
            persona_path=Path("PERSONA.md"),
            webhook_mode=True,
            webhook_port=0,
            webhook_secret=self.secret,
            debug=True,
        )
        self.db = Database(":memory:")
        self.llm = FakeLLM()
        self.mail = FakeMail()
        self.server, self.ctx = create_webhook_server(
            self.cfg, self.db, self.llm, self.mail, host="127.0.0.1", port=0
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.db.close()

    def _request(self, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None) -> tuple[int, str]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body if method == "POST" else None,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode("utf-8")

    def test_health_endpoint_and_catchup_followup(self) -> None:
        # Insert an unresolved entry whose follow-up is already due
        self.db.save_entry(
            message_id="m-old",
            sender="alice@example.com",
            received_at="2026-11-25T10:00:00+00:00",
            subject="Dentist",
            body="Nervous about dentist.",
            is_unresolved=True,
            followup_due="2026-11-26T10:00:00+00:00",
            is_crisis=False,
        )
        status, text = self._request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(text, "ok")
        self.assertEqual(len(self.mail.sent), 1)
        self.assertIn("Dentist", str(self.mail.sent[0]["body"]))

        # Second /health hit must not send the follow-up again
        self._request("GET", "/health")
        self.assertEqual(len(self.mail.sent), 1)

    def test_svix_signature_rejected_and_accepted_and_replay_ignored(self) -> None:
        payload = {
            "event_type": "message.received",
            "message": {
                "message_id": "m-wh-1",
                "from": "alice@example.com",
                "subject": "Printer jam",
                "text": "The office printer ate my report.",
                "timestamp": "2026-11-28T12:00:00+00:00",
            },
        }
        raw = json.dumps(payload).encode("utf-8")

        # Missing headers -> 401
        status, _ = self._request("POST", "/webhook", raw, {"Content-Type": "application/json"})
        self.assertEqual(status, 401)

        # Wrong secret -> 401
        bad_headers = _make_svix_headers("whsec_" + base64.b64encode(b"wrong").decode("ascii"), raw)
        status, _ = self._request("POST", "/webhook", raw, bad_headers)
        self.assertEqual(status, 401)

        # Expired timestamp -> rejected
        expired_headers = _make_svix_headers(self.secret, raw, ts=int(time.time()) - 1000)
        self.assertFalse(verify_svix_signature(self.secret, expired_headers, raw))

        # Valid signature -> 200 and reply is ALREADY sent synchronously before returning
        good_headers = _make_svix_headers(self.secret, raw)
        status, text = self._request("POST", "/webhook", raw, good_headers)
        self.assertEqual(status, 200)
        self.assertEqual(text, "ok")
        self.assertEqual(len(self.mail.sent), 1)
        self.assertIn("- Uncle Counsel", str(self.mail.sent[0]["body"]))

        # Replay of same message_id -> 200, but ignored (still only 1 reply)
        status, _ = self._request("POST", "/webhook", raw, good_headers)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.mail.sent), 1)

    def test_tick_requires_secret_and_runs_catchup(self) -> None:
        self.db.save_entry(
            message_id="m-tick",
            sender="alice@example.com",
            received_at="2026-11-25T10:00:00+00:00",
            subject="Lease renewal",
            body="Waiting on landlord.",
            is_unresolved=True,
            followup_due="2026-11-26T10:00:00+00:00",
            is_crisis=False,
        )
        status, _ = self._request("POST", "/tick", b"")
        self.assertEqual(status, 401)

        status, text = self._request(
            "POST", "/tick", b"", {"Authorization": f"Bearer {self.secret}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(text, "ok")
        self.assertEqual(len(self.mail.sent), 1)

    def test_failed_send_returns_500_leaves_unprocessed_and_retries_cleanly(self) -> None:
        from unittest import mock

        class FlakyMail(FakeMail):
            def __init__(self) -> None:
                super().__init__()
                self.fail_sends = True

            def send_reply(self, *, to_addr: str, subject: str, body: str, in_reply_to: str | None = None) -> None:
                if self.fail_sends:
                    raise RuntimeError("simulated SSLEOFError")
                super().send_reply(to_addr=to_addr, subject=subject, body=body, in_reply_to=in_reply_to)

        flaky_mail = FlakyMail()
        self.ctx.mail = flaky_mail

        payload = {
            "event_type": "message.received",
            "message": {
                "message_id": "m-flaky-1",
                "from": "alice@example.com",
                "subject": "Flaky test",
                "text": "Hope this retries.",
                "timestamp": "2026-11-28T12:00:00+00:00",
            },
        }
        raw = json.dumps(payload).encode("utf-8")
        headers = _make_svix_headers(self.secret, raw)

        # First attempt fails -> returns 500, message is NOT marked processed
        with mock.patch("app.llm.time.sleep", return_value=None):
            status, _ = self._request("POST", "/webhook", raw, headers)
        self.assertEqual(status, 500)
        self.assertFalse(self.db.has_message("m-flaky-1"))
        self.assertEqual(len(flaky_mail.sent), 0)

        # Retry succeeds -> returns 200, sends reply once, marks processed
        flaky_mail.fail_sends = False
        status, _ = self._request("POST", "/webhook", raw, headers)
        self.assertEqual(status, 200)
        self.assertTrue(self.db.has_message("m-flaky-1"))
        self.assertEqual(len(flaky_mail.sent), 1)

        # Duplicate retry after success does NOT double-reply
        status, _ = self._request("POST", "/webhook", raw, headers)
        self.assertEqual(status, 200)
        self.assertEqual(len(flaky_mail.sent), 1)

    def test_synchronous_request_waits_for_slow_llm_before_returning(self) -> None:
        class SlowLLM(FakeLLM):
            def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
                time.sleep(0.08)
                return super().generate(system_prompt, user_prompt, max_tokens=max_tokens)

        self.ctx.llm = SlowLLM()
        payload = {
            "event_type": "message.received",
            "message": {
                "message_id": "m-slow-1",
                "from": "alice@example.com",
                "subject": "Slow LLM",
                "text": "Testing sync.",
                "timestamp": "2026-11-28T12:00:00+00:00",
            },
        }
        raw = json.dumps(payload).encode("utf-8")
        headers = _make_svix_headers(self.secret, raw)
        t0 = time.monotonic()
        status, _ = self._request("POST", "/webhook", raw, headers)
        elapsed = time.monotonic() - t0
        self.assertEqual(status, 200)
        self.assertGreaterEqual(elapsed, 0.08)
        self.assertEqual(len(self.mail.sent), 1)


if __name__ == "__main__":
    unittest.main()
