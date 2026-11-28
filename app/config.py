"""Configuration loading and validation for Uncle Counsel."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path

VALID_MODES = ("fake", "local", "sprite")
VALID_LLM_PROVIDERS = ("gemini", "ollama")

DEFAULT_CRISIS_RESOURCES = (
    "If you are in immediate danger, call your local emergency number "
    "(e.g., 911 in the US/Canada, 999 in the UK, 112 in the EU). "
    "In the US, call or text 988 for the Suicide & Crisis Lifeline. "
    "Outside the US, find local support at https://findahelpline.com/"
)


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a .env file into os.environ if not already set."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(value: str | None, default: int, name: str) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc


def normalize_sender(raw: str) -> str:
    """Extract and normalize an email address from a From header or address string."""
    _, addr = parseaddr(raw.strip())
    return (addr or raw).strip().lower()


def _parse_senders(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(
        normalized
        for part in value.split(",")
        if (normalized := normalize_sender(part))
    )


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration for Uncle Counsel."""

    mode: str = "fake"
    allowed_senders: tuple[str, ...] = field(default_factory=tuple)
    db_path: Path = Path("./data/uncle_counsel.db")
    log_file: Path = Path("./data/uncle_counsel.log")
    persona_path: Path = Path("./PERSONA.md")

    poll_interval_seconds: int = 45
    followup_days: int = 2
    closing_argument_day: int = 6  # 0=Monday .. 6=Sunday
    closing_argument_hour: int = 19
    debug: bool = False

    crisis_resources: str = DEFAULT_CRISIS_RESOURCES

    # Local mode settings (development only)
    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_max_output_tokens: int = 2048
    gemini_thinking_budget: int = 0
    ollama_api_key: str = ""
    ollama_model: str = "llama3.2"
    agentmail_api_key: str = ""
    agentmail_inbox_id: str = ""

    # Sprite mode settings (Fly.io connectors)
    sprite_llm_connector_url: str = ""
    sprite_mail_connector_url: str = ""

    # Webhook server settings (production on Sprite)
    webhook_mode: bool = False
    webhook_port: int = 8080
    webhook_secret: str = ""

    def validate(self) -> None:
        """Validate configuration invariants."""
        if self.mode not in VALID_MODES:
            raise ValueError(f"MODE must be one of {VALID_MODES}, got {self.mode!r}")
        if self.llm_provider not in VALID_LLM_PROVIDERS:
            raise ValueError(
                f"LLM_PROVIDER must be one of {VALID_LLM_PROVIDERS}, got {self.llm_provider!r}"
            )
        if self.poll_interval_seconds < 1:
            raise ValueError("POLL_INTERVAL_SECONDS must be >= 1")
        if self.followup_days < 0:
            raise ValueError("FOLLOWUP_DAYS must be >= 0")

        if self.mode == "local":
            if self.llm_provider == "gemini" and not self.gemini_api_key:
                raise ValueError("GEMINI_API_KEY is required in local mode with LLM_PROVIDER=gemini")
            if self.llm_provider == "ollama" and not self.ollama_api_key:
                raise ValueError("OLLAMA_API_KEY is required in local mode with LLM_PROVIDER=ollama")

        if self.mode == "sprite":
            if not self.sprite_llm_connector_url:
                raise ValueError("SPRITE_LLM_CONNECTOR_URL is required in sprite mode")
            if not self.sprite_mail_connector_url:
                raise ValueError("SPRITE_MAIL_CONNECTOR_URL is required in sprite mode")
            if not self.agentmail_inbox_id:
                raise ValueError("AGENTMAIL_INBOX_ID is required in sprite mode")

        if self.webhook_mode and not self.webhook_secret:
            raise ValueError("WEBHOOK_SECRET is required when WEBHOOK_MODE=true")


def load_config(env_file: str | Path | None = ".env") -> Config:
    """Load Config from optional .env file and environment variables."""
    if env_file is not None:
        _load_dotenv(Path(env_file))

    cfg = Config(
        mode=os.environ.get("MODE", "fake").strip().lower(),
        allowed_senders=_parse_senders(os.environ.get("ALLOWED_SENDERS")),
        db_path=Path(os.environ.get("DB_PATH", "./data/uncle_counsel.db")),
        log_file=Path(os.environ.get("LOG_FILE", "./data/uncle_counsel.log")),
        persona_path=Path(os.environ.get("PERSONA_PATH", "./PERSONA.md")),
        poll_interval_seconds=_parse_int(
            os.environ.get("POLL_INTERVAL_SECONDS"), 45, "POLL_INTERVAL_SECONDS"
        ),
        followup_days=_parse_int(os.environ.get("FOLLOWUP_DAYS"), 2, "FOLLOWUP_DAYS"),
        closing_argument_day=_parse_int(
            os.environ.get("CLOSING_ARGUMENT_DAY"), 6, "CLOSING_ARGUMENT_DAY"
        ),
        closing_argument_hour=_parse_int(
            os.environ.get("CLOSING_ARGUMENT_HOUR"), 19, "CLOSING_ARGUMENT_HOUR"
        ),
        debug=_parse_bool(os.environ.get("DEBUG"), default=False),
        crisis_resources=os.environ.get("CRISIS_RESOURCES", DEFAULT_CRISIS_RESOURCES).strip()
        or DEFAULT_CRISIS_RESOURCES,
        llm_provider=os.environ.get("LLM_PROVIDER", "gemini").strip().lower(),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        gemini_max_output_tokens=_parse_int(
            os.environ.get("GEMINI_MAX_OUTPUT_TOKENS"), 2048, "GEMINI_MAX_OUTPUT_TOKENS"
        ),
        gemini_thinking_budget=_parse_int(
            os.environ.get("GEMINI_THINKING_BUDGET"), 0, "GEMINI_THINKING_BUDGET"
        ),
        ollama_api_key=os.environ.get("OLLAMA_API_KEY", "").strip(),
        ollama_model=os.environ.get("OLLAMA_MODEL", "llama3.2").strip(),
        agentmail_api_key=os.environ.get("AGENTMAIL_API_KEY", "").strip(),
        agentmail_inbox_id=os.environ.get("AGENTMAIL_INBOX_ID", "").strip(),
        sprite_llm_connector_url=os.environ.get("SPRITE_LLM_CONNECTOR_URL", "").strip(),
        sprite_mail_connector_url=os.environ.get("SPRITE_MAIL_CONNECTOR_URL", "").strip(),
        webhook_mode=_parse_bool(os.environ.get("WEBHOOK_MODE"), default=False),
        webhook_port=_parse_int(os.environ.get("WEBHOOK_PORT"), 8080, "WEBHOOK_PORT"),
        webhook_secret=os.environ.get("WEBHOOK_SECRET", "").strip(),
    )
    cfg.validate()
    return cfg
