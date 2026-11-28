"""In-loop scheduler for follow-up check-ins and weekly Closing Arguments."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.config import Config
from app.db import Database, utc_now_iso
from app.llm import LLMAdapter, retry_with_backoff
from app.mail import MailAdapter
from app.persona import (
    build_closing_argument_prompts,
    load_persona,
    strip_leading_subject_line,
)

logger = logging.getLogger("uncle_counsel.scheduler")


def compute_followup_due(cfg: Config, now: datetime | None = None) -> str:
    """Compute ISO-8601 UTC timestamp for a follow-up (1 minute in DEBUG mode)."""
    base = now or datetime.now(timezone.utc)
    delta = timedelta(minutes=1) if cfg.debug else timedelta(days=cfg.followup_days)
    return (base + delta).replace(microsecond=0).isoformat()


def run_due_followups(db: Database, mail: MailAdapter, now_iso: str | None = None) -> int:
    """Send follow-up emails for unresolved entries whose due time has passed."""
    now_str = now_iso or utc_now_iso()
    due_entries = db.get_due_followups(now_str)
    sent_count = 0

    for entry in due_entries:
        matter = entry.subject.strip() or "that pending situation"
        body = (
            f"Counsel here. Follow-up on the matter of {matter}. Status?\n\n"
            "Did we settle out of court, or do I need to draft another motion?\n\n"
            "- Uncle Counsel"
        )
        try:
            retry_with_backoff(
                lambda e=entry, b=body: mail.send_reply(
                    to_addr=e.sender,
                    subject=f"Re: {e.subject} [Follow-up]",
                    body=b,
                    in_reply_to=e.message_id,
                )
            )
            db.mark_followup_sent(entry.id, now_str)
            sent_count += 1
            logger.info("Sent follow-up for entry_id=%s", entry.id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to send follow-up for entry_id=%s: %s", entry.id, exc)

    return sent_count


def run_weekly_closing_argument(
    cfg: Config,
    db: Database,
    llm: LLMAdapter,
    mail: MailAdapter,
    now: datetime | None = None,
) -> bool:
    """Send the Sunday 'Closing Argument' summary once per ISO week."""
    current = now or datetime.now(timezone.utc)
    if current.weekday() != cfg.closing_argument_day or current.hour < cfg.closing_argument_hour:
        return False

    iso_year, iso_week, _ = current.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    if db.has_weekly_report(week_key):
        return False

    week_ago_iso = (current - timedelta(days=7)).replace(microsecond=0).isoformat()
    week_entries = [e for e in db.get_entries_since(week_ago_iso) if not e.is_crisis]
    if not week_entries:
        return False

    recipient = week_entries[-1].sender or (cfg.allowed_senders[0] if cfg.allowed_senders else "")
    if not recipient:
        return False

    persona_text = load_persona(cfg.persona_path)
    case_facts = db.get_case_file()
    sys_prompt, usr_prompt = build_closing_argument_prompts(
        persona_text=persona_text,
        case_facts=case_facts,
        week_entries=week_entries,
    )
    body = strip_leading_subject_line(
        retry_with_backoff(lambda: llm.generate(sys_prompt, usr_prompt, max_tokens=450))
    )
    retry_with_backoff(
        lambda: mail.send_reply(
            to_addr=recipient,
            subject=f"Closing Argument: Week {iso_week}",
            body=body,
        )
    )
    db.record_weekly_report(week_key, recipient, body)
    logger.info("Sent weekly Closing Argument for %s", week_key)
    return True
