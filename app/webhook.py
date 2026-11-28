"""Stdlib HTTP webhook server and Svix signature verification for Uncle Counsel."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping

from app.config import Config, normalize_sender
from app.db import Database, utc_now_iso
from app.llm import LLMAdapter, create_llm_adapter
from app.mail import InboundEmail, MailAdapter, create_mail_adapter
from app.scheduler import run_due_followups, run_weekly_closing_argument

logger = logging.getLogger("uncle_counsel.webhook")


def _decode_svix_secret(secret: str) -> bytes:
    """Decode a Svix whsec_ base64 secret into raw HMAC key bytes."""
    if secret.startswith("whsec_"):
        return base64.b64decode(secret[len("whsec_") :])
    return secret.encode("utf-8")


def verify_svix_signature(
    secret: str,
    headers: Mapping[str, str],
    raw_body: bytes,
    *,
    now: int | None = None,
    tolerance_seconds: int = 300,
) -> bool:
    """Verify AgentMail's Svix webhook signature (svix-id, svix-timestamp, svix-signature)."""
    if not secret:
        return False

    lowered = {k.lower(): v for k, v in headers.items()}
    svix_id = lowered.get("svix-id") or lowered.get("webhook-id") or ""
    svix_ts = lowered.get("svix-timestamp") or lowered.get("webhook-timestamp") or ""
    svix_sig = lowered.get("svix-signature") or lowered.get("webhook-signature") or ""
    if not svix_id or not svix_ts or not svix_sig:
        return False

    try:
        ts_int = int(svix_ts)
    except ValueError:
        return False

    current_ts = int(time.time()) if now is None else now
    if abs(current_ts - ts_int) > tolerance_seconds:
        return False

    try:
        key_bytes = _decode_svix_secret(secret)
    except Exception:  # noqa: BLE001
        return False

    signed_content = f"{svix_id}.{svix_ts}.".encode("utf-8") + raw_body
    expected_b64 = base64.b64encode(
        hmac.new(key_bytes, signed_content, hashlib.sha256).digest()
    ).decode("ascii")

    for token in svix_sig.split():
        if token.startswith("v1,"):
            candidate = token[3:]
            if hmac.compare_digest(expected_b64, candidate):
                return True
    return False


def verify_tick_auth(secret: str, headers: Mapping[str, str], raw_body: bytes) -> bool:
    """Authorize POST /tick via Bearer/X-Webhook-Secret or Svix signature."""
    if not secret:
        return False
    lowered = {k.lower(): v for k, v in headers.items()}
    auth = lowered.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if hmac.compare_digest(token, secret):
            return True
    header_secret = lowered.get("x-webhook-secret", "").strip()
    if header_secret and hmac.compare_digest(header_secret, secret):
        return True
    return verify_svix_signature(secret, headers, raw_body)


def parse_agentmail_webhook(payload: dict[str, Any]) -> InboundEmail | None:
    """Extract an InboundEmail from an AgentMail message.received webhook payload."""
    event_type = payload.get("event_type") or payload.get("type")
    if event_type != "message.received":
        return None

    msg = payload.get("message") or payload.get("data") or {}
    if not isinstance(msg, dict):
        return None

    message_id = str(msg.get("message_id") or msg.get("id") or "").strip()
    sender = normalize_sender(str(msg.get("from") or msg.get("sender") or ""))
    if not message_id or not sender:
        return None

    body = str(msg.get("text") or msg.get("extracted_text") or msg.get("body") or "")
    subject = str(msg.get("subject") or "(no subject)")
    received_at = str(msg.get("timestamp") or msg.get("created_at") or utc_now_iso())
    return InboundEmail(
        message_id=message_id,
        sender=sender,
        subject=subject,
        body=body,
        received_at=received_at,
    )


class WebhookContext:
    """Shared state and background worker pool for the HTTP webhook server."""

    def __init__(
        self,
        cfg: Config,
        db: Database,
        llm: LLMAdapter,
        mail: MailAdapter,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.llm = llm
        self.mail = mail
        self.lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="uncle-worker")
        self.futures: list[Future[Any]] = []

    def submit(self, fn: Any, *args: Any) -> Future[Any]:
        """Submit background work and prune completed futures."""
        self.futures = [f for f in self.futures if not f.done()]
        fut = self.executor.submit(fn, *args)
        self.futures.append(fut)
        return fut

    def wait_for_idle(self, timeout: float = 5.0) -> None:
        """Wait for all queued background tasks to finish (useful in tests & shutdown)."""
        for fut in list(self.futures):
            fut.result(timeout=timeout)

    def run_catchup(self) -> None:
        """Send any due follow-ups and weekly Closing Argument on Sprite wake."""
        with self.lock:
            try:
                run_due_followups(self.db, self.mail)
                run_weekly_closing_argument(self.cfg, self.db, self.llm, self.mail)
            except Exception as exc:  # noqa: BLE001
                logger.error("Catch-up scheduler error: %s", exc)

    def handle_inbound_and_catchup(self, email: InboundEmail) -> None:
        """Process a verified inbound email and run catch-up scheduler."""
        from app.main import process_email

        with self.lock:
            try:
                process_email(self.cfg, self.db, self.llm, self.mail, email, enforce_allowlist=True)
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed processing webhook message_id=%s: %s", email.message_id, exc)
            try:
                run_due_followups(self.db, self.mail)
                run_weekly_closing_argument(self.cfg, self.db, self.llm, self.mail)
            except Exception as exc:  # noqa: BLE001
                logger.error("Catch-up scheduler error: %s", exc)


def make_handler(ctx: WebhookContext) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to WebhookContext."""

    class WebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.info("HTTP %s", format % args)

        def _send_text(self, status: int, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] == "/health":
                ctx.submit(ctx.run_catchup)
                self._send_text(HTTPStatus.OK, "ok")
                return
            self._send_text(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            raw_body = self._read_body()
            headers = {k: v for k, v in self.headers.items()}

            if path == "/tick":
                if not verify_tick_auth(ctx.cfg.webhook_secret, headers, raw_body):
                    self._send_text(HTTPStatus.UNAUTHORIZED, "unauthorized")
                    return
                ctx.submit(ctx.run_catchup)
                self._send_text(HTTPStatus.OK, "ok")
                return

            if path == "/webhook":
                if not verify_svix_signature(ctx.cfg.webhook_secret, headers, raw_body):
                    self._send_text(HTTPStatus.UNAUTHORIZED, "unauthorized")
                    return
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_text(HTTPStatus.BAD_REQUEST, "invalid json")
                    return

                email = parse_agentmail_webhook(payload)
                if email is not None:
                    ctx.submit(ctx.handle_inbound_and_catchup, email)
                else:
                    ctx.submit(ctx.run_catchup)
                self._send_text(HTTPStatus.OK, "ok")
                return

            self._send_text(HTTPStatus.NOT_FOUND, "not found")

    return WebhookHandler


def create_webhook_server(
    cfg: Config,
    db: Database,
    llm: LLMAdapter,
    mail: MailAdapter,
    *,
    host: str = "0.0.0.0",
    port: int | None = None,
) -> tuple[ThreadingHTTPServer, WebhookContext]:
    """Create a ThreadingHTTPServer and its WebhookContext."""
    ctx = WebhookContext(cfg, db, llm, mail)
    listen_port = cfg.webhook_port if port is None else port
    server = ThreadingHTTPServer((host, listen_port), make_handler(ctx))
    return server, ctx


def run_webhook_server(cfg: Config) -> None:
    """Start the HTTP webhook server and block until interrupted."""
    from app.main import configure_logging

    configure_logging(cfg.log_file, console=True)
    db = Database(cfg.db_path)
    llm = create_llm_adapter(cfg)
    mail = create_mail_adapter(cfg)
    server, ctx = create_webhook_server(cfg, db, llm, mail)
    logger.info(
        "Uncle Counsel webhook server listening on 0.0.0.0:%s (mode=%s)",
        cfg.webhook_port,
        cfg.mode,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        ctx.executor.shutdown(wait=True)
        db.close()
        logger.info("Uncle Counsel webhook server stopped.")
