"""Email adapter interface and implementations (fake, local; sprite added in Step 6)."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import requests

from app.config import Config, normalize_sender
from app.db import utc_now_iso

logger = logging.getLogger("uncle_counsel.mail")


@dataclass(frozen=True)
class InboundEmail:
    """Normalized inbound email message."""

    message_id: str
    sender: str
    subject: str
    body: str
    received_at: str


class MailAdapter(ABC):
    """Common interface for fake, local, and sprite AgentMail backends."""

    @abstractmethod
    def poll_unread(self) -> list[InboundEmail]:
        """Fetch unread inbound messages."""

    @abstractmethod
    def send_reply(
        self,
        *,
        to_addr: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
    ) -> None:
        """Send a plain-text email."""

    @abstractmethod
    def mark_processed(self, message_id: str) -> None:
        """Mark an inbound message as read/processed in the mailbox."""


class FakeMail(MailAdapter):
    """In-memory mail adapter for offline tests and --simulate."""

    def __init__(self, inbox: list[InboundEmail] | None = None) -> None:
        self.inbox: list[InboundEmail] = list(inbox or [])
        self.sent: list[dict[str, str | None]] = []
        self.processed_ids: set[str] = set()

    def poll_unread(self) -> list[InboundEmail]:
        return [m for m in self.inbox if m.message_id not in self.processed_ids]

    def send_reply(
        self,
        *,
        to_addr: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
    ) -> None:
        self.sent.append(
            {
                "to_addr": to_addr,
                "subject": subject,
                "body": body,
                "in_reply_to": in_reply_to,
            }
        )

    def mark_processed(self, message_id: str) -> None:
        self.processed_ids.add(message_id)


class AgentMailAdapter(MailAdapter):
    """AgentMail v0 REST adapter (used in local mode with API key, or sprite mode via gateway)."""

    def __init__(
        self,
        *,
        base_url: str,
        inbox_id: str,
        api_key: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.inbox_id = inbox_id
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _enc(segment: str) -> str:
        """Percent-encode a single URL path segment exactly once."""
        return quote(segment, safe="")

    @staticmethod
    def _check_response(resp: requests.Response, context: str) -> None:
        if not resp.ok:
            body_preview = (getattr(resp, "text", "") or "")[:300]
            logger.error(
                "AgentMail %s failed with status=%s body=%r",
                context,
                resp.status_code,
                body_preview,
            )
            resp.raise_for_status()

    def poll_unread(self) -> list[InboundEmail]:
        url = f"{self.base_url}/v0/inboxes/{self._enc(self.inbox_id)}/messages"
        resp = requests.get(
            url,
            headers=self._headers(),
            params={"limit": 20},
            timeout=self.timeout,
        )
        self._check_response(resp, "poll_unread")
        data = resp.json()
        raw_messages: list[dict[str, Any]] = data.get("messages") or data.get("items") or []

        results: list[InboundEmail] = []
        for msg in raw_messages:
            labels = set(msg.get("labels") or [])
            sender = normalize_sender(str(msg.get("from") or msg.get("sender") or ""))
            # Skip our own outbound messages or already-labeled processed messages
            if "sent" in labels or "processed" in labels or sender == self.inbox_id.lower():
                continue
            msg_id = str(msg.get("message_id") or msg.get("id") or "")
            if not msg_id:
                continue
            body = str(msg.get("text") or msg.get("extracted_text") or msg.get("body") or "")
            results.append(
                InboundEmail(
                    message_id=msg_id,
                    sender=sender,
                    subject=str(msg.get("subject") or "(no subject)"),
                    body=body,
                    received_at=str(msg.get("timestamp") or msg.get("created_at") or utc_now_iso()),
                )
            )
        return results

    def _send_new_message(
        self,
        *,
        to_addr: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
    ) -> None:
        url = f"{self.base_url}/v0/inboxes/{self._enc(self.inbox_id)}/messages/send"
        payload: dict[str, Any] = {"to": [to_addr], "subject": subject, "text": body}
        if in_reply_to:
            payload["headers"] = {
                "In-Reply-To": in_reply_to,
                "References": in_reply_to,
            }
        resp = requests.post(url, headers=self._headers(), json=payload, timeout=self.timeout)
        self._check_response(resp, "send")

    def send_reply(
        self,
        *,
        to_addr: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
    ) -> None:
        if in_reply_to:
            url = (
                f"{self.base_url}/v0/inboxes/{self._enc(self.inbox_id)}"
                f"/messages/{self._enc(in_reply_to)}/reply"
            )
            resp = requests.post(
                url,
                headers=self._headers(),
                json={"text": body},
                timeout=self.timeout,
            )
            if resp.ok:
                return
            body_preview = (getattr(resp, "text", "") or "")[:300]
            logger.error(
                "AgentMail reply failed with status=%s body=%r",
                resp.status_code,
                body_preview,
            )
            if resp.status_code in (403, 404):
                logger.warning(
                    "Falling back to AgentMail send endpoint after %s on /reply",
                    resp.status_code,
                )
                reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
                self._send_new_message(
                    to_addr=to_addr,
                    subject=reply_subject,
                    body=body,
                    in_reply_to=in_reply_to,
                )
                return
            resp.raise_for_status()
        else:
            self._send_new_message(to_addr=to_addr, subject=subject, body=body)

    def mark_processed(self, message_id: str) -> None:
        url = (
            f"{self.base_url}/v0/inboxes/{self._enc(self.inbox_id)}"
            f"/messages/{self._enc(message_id)}"
        )
        try:
            resp = requests.patch(
                url,
                headers=self._headers(),
                json={"add_labels": ["processed"]},
                timeout=self.timeout,
            )
            self._check_response(resp, "mark_processed")
        except Exception as exc:  # noqa: BLE001
            # SQLite message_id is the primary idempotency source of truth
            logger.debug("Could not label message_id=%s as processed: %s", message_id, exc)


def create_mail_adapter(cfg: Config) -> MailAdapter:
    """Instantiate the configured Mail adapter."""
    if cfg.mode == "fake":
        return FakeMail()
    if cfg.mode == "local":
        if not cfg.agentmail_api_key or not cfg.agentmail_inbox_id:
            raise ValueError("AGENTMAIL_API_KEY and AGENTMAIL_INBOX_ID are required in local mode")
        return AgentMailAdapter(
            base_url="https://api.agentmail.to",
            inbox_id=cfg.agentmail_inbox_id,
            api_key=cfg.agentmail_api_key,
        )
    if cfg.mode == "sprite":
        # Sprites Gateway URL format: https://api.sprites.dev/v1/gateway/agentmail/<connection_id>
        # No API key is sent; the gateway injects the AgentMail key for authorized Sprites.
        # TODO: Verify exact <connection_id> and Sprite access policy in Fly dashboard
        # (and check /.sprite/llm.txt inside the Sprite for any runtime updates).
        return AgentMailAdapter(
            base_url=cfg.sprite_mail_connector_url,
            inbox_id=cfg.agentmail_inbox_id,
            api_key=None,
        )
    raise ValueError(f"Unsupported MODE: {cfg.mode!r}")
