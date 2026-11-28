"""Main entrypoint, polling loop, and --simulate CLI for Uncle Counsel."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from app.config import Config, load_config, normalize_sender
from app.db import Database, utc_now_iso
from app.llm import LLMAdapter, create_llm_adapter, retry_with_backoff
from app.mail import InboundEmail, MailAdapter, create_mail_adapter
from app.persona import (
    build_extraction_prompts,
    build_reply_prompts,
    load_persona,
    strip_leading_subject_line,
)
from app.safety import (
    build_crisis_reply,
    detect_crisis,
    detect_grief,
    strip_quoted_and_signature,
)
from app.scheduler import compute_followup_due, run_due_followups, run_weekly_closing_argument

logger = logging.getLogger("uncle_counsel")


def configure_logging(log_file: Path, *, console: bool = False) -> None:
    """Configure file logging (never log full email bodies at INFO level)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(log_file, encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _parse_extraction_json(raw: str) -> dict[str, Any]:
    """Parse JSON returned by the extraction step, tolerating markdown fences."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(line for line in lines if not line.strip().startswith("```")).strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    return {
        "summary": "Client sent a diary entry.",
        "mood_tag": "mixed",
        "topics": "general",
        "is_unresolved": False,
        "facts": [],
    }


def process_email(
    cfg: Config,
    db: Database,
    llm: LLMAdapter,
    mail: MailAdapter,
    email: InboundEmail,
    *,
    enforce_allowlist: bool = True,
) -> str | None:
    """Process one inbound email idempotently and return the sent reply (or None if skipped)."""
    if db.has_message(email.message_id):
        logger.info("Skipping duplicate message_id=%s", email.message_id)
        return None

    sender = normalize_sender(email.sender)
    allowed = tuple(normalize_sender(a) for a in cfg.allowed_senders if normalize_sender(a))
    if enforce_allowlist and allowed and sender not in allowed:
        logger.info(
            "Ignoring unauthorized sender=%r (allowlist=%s) for message_id=%s",
            sender,
            list(allowed),
            email.message_id,
        )
        mail.mark_processed(email.message_id)
        return None

    clean_body = strip_quoted_and_signature(email.body)
    if not clean_body:
        logger.info("Skipping empty body for message_id=%s", email.message_id)
        mail.mark_processed(email.message_id)
        return None

    is_crisis = detect_crisis(clean_body, llm_classifier=llm.classify_crisis)

    if is_crisis:
        reply = build_crisis_reply(cfg.crisis_resources)
        t_send = time.monotonic()
        retry_with_backoff(
            lambda: mail.send_reply(
                to_addr=sender,
                subject=f"Re: {email.subject}",
                body=reply,
                in_reply_to=email.message_id,
            )
        )
        logger.info("Reply sent in %.2fs for message_id=%s", time.monotonic() - t_send, email.message_id)
        db.save_entry(
            message_id=email.message_id,
            sender=sender,
            received_at=email.received_at,
            subject=email.subject,
            body=clean_body,
            summary="Crisis support response sent.",
            mood_tag="crisis",
            topics="safety",
            uncle_reply=reply,
            is_unresolved=False,
            followup_due=None,
            is_crisis=True,
        )
        mail.mark_processed(email.message_id)
        logger.info("Processed crisis message_id=%s", email.message_id)
        return reply

    is_grief = detect_grief(clean_body)

    # 1. Extract compact metadata + case file facts
    ext_sys, ext_usr = build_extraction_prompts(email.subject, clean_body)
    ext_raw = retry_with_backoff(lambda: llm.generate(ext_sys, ext_usr, max_tokens=250))
    extracted = _parse_extraction_json(ext_raw)

    summary = str(extracted.get("summary", ""))[:300]
    mood_tag = str(extracted.get("mood_tag", ""))[:40]
    topics = str(extracted.get("topics", ""))[:120]
    is_unresolved = bool(extracted.get("is_unresolved", False))
    followup_due = compute_followup_due(cfg) if is_unresolved else None

    # 2. Generate Uncle Counsel's reply with memory
    persona_text = load_persona(cfg.persona_path)
    case_facts = db.get_case_file()
    recent_entries = db.get_recent_entries(limit=5)
    sys_prompt, usr_prompt = build_reply_prompts(
        persona_text=persona_text,
        case_facts=case_facts,
        recent_entries=recent_entries,
        subject=email.subject,
        entry_body=clean_body,
        is_grief=is_grief,
    )
    t_gen = time.monotonic()
    reply = strip_leading_subject_line(
        retry_with_backoff(lambda: llm.generate(sys_prompt, usr_prompt, max_tokens=450))
    )
    logger.info("Reply generated in %.2fs for message_id=%s", time.monotonic() - t_gen, email.message_id)

    # 3. Send reply FIRST; only persist/mark processed after send succeeds
    t_send = time.monotonic()
    retry_with_backoff(
        lambda: mail.send_reply(
            to_addr=sender,
            subject=f"Re: {email.subject}",
            body=reply,
            in_reply_to=email.message_id,
        )
    )
    logger.info("Reply sent in %.2fs for message_id=%s", time.monotonic() - t_send, email.message_id)

    # 4. Persist entry, update case file, and mark processed
    db.save_entry(
        message_id=email.message_id,
        sender=sender,
        received_at=email.received_at,
        subject=email.subject,
        body=clean_body,
        summary=summary,
        mood_tag=mood_tag,
        topics=topics,
        uncle_reply=reply,
        is_unresolved=is_unresolved,
        followup_due=followup_due,
        is_crisis=False,
    )
    for item in extracted.get("facts", []) or []:
        if isinstance(item, dict) and item.get("key") and item.get("fact"):
            db.upsert_case_fact(
                str(item.get("category", "fact")),
                str(item["key"]),
                str(item["fact"]),
            )
    mail.mark_processed(email.message_id)
    logger.info(
        "Processed message_id=%s mood=%s unresolved=%s grief=%s",
        email.message_id,
        mood_tag,
        is_unresolved,
        is_grief,
    )
    return reply


def run_once(cfg: Config, db: Database, llm: LLMAdapter, mail: MailAdapter) -> None:
    """Run one poll + follow-up + weekly closing argument cycle."""
    inbound = retry_with_backoff(mail.poll_unread)
    for email in inbound:
        process_email(cfg, db, llm, mail, email, enforce_allowlist=True)
    run_due_followups(db, mail)
    run_weekly_closing_argument(cfg, db, llm, mail)


def run_loop(cfg: Config) -> None:
    """Long-running polling loop for the Sprite service."""
    configure_logging(cfg.log_file, console=True)
    db = Database(cfg.db_path)
    llm = create_llm_adapter(cfg)
    mail = create_mail_adapter(cfg)
    running = True

    def _stop(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("Uncle Counsel started in mode=%s poll=%ss", cfg.mode, cfg.poll_interval_seconds)
    try:
        while running:
            try:
                run_once(cfg, db, llm, mail)
            except Exception as exc:  # noqa: BLE001
                logger.error("Error in poll cycle: %s", exc)
            for _ in range(cfg.poll_interval_seconds):
                if not running:
                    break
                time.sleep(1)
    finally:
        db.close()
        logger.info("Uncle Counsel stopped.")


def simulate_entry(cfg: Config, text: str, subject: str = "Diary Entry") -> str:
    """Run the full pipeline on a simulated entry and return Uncle Counsel's reply."""
    db = Database(cfg.db_path)
    llm = create_llm_adapter(cfg)
    mail = create_mail_adapter(cfg)
    sender = cfg.allowed_senders[0] if cfg.allowed_senders else "client@example.com"
    email = InboundEmail(
        message_id=f"sim-{uuid.uuid4().hex[:12]}",
        sender=sender,
        subject=subject,
        body=text,
        received_at=utc_now_iso(),
    )
    try:
        reply = process_email(cfg, db, llm, mail, email, enforce_allowlist=False)
        return reply or ""
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Uncle Counsel email diary agent")
    parser.add_argument("--simulate", type=str, help="Run the full pipeline offline on a text entry")
    parser.add_argument("--subject", type=str, default="Diary Entry", help="Subject for --simulate")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.simulate is not None:
        reply = simulate_entry(cfg, args.simulate, subject=args.subject)
        print(reply)
        return 0

    if cfg.webhook_mode:
        from app.webhook import run_webhook_server

        run_webhook_server(cfg)
        return 0

    run_loop(cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
