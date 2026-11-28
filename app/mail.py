"""Email adapter interface and fake implementation (local & sprite added in Steps 5-6)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.config import Config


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


def create_mail_adapter(cfg: Config) -> MailAdapter:
    """Instantiate the configured Mail adapter."""
    if cfg.mode == "fake":
        return FakeMail()
    raise NotImplementedError(f"Mail mode {cfg.mode!r} will be implemented in later steps.")
