"""Runtime configuration. All values come from env vars or a local .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

DEFAULT_WELCOME_GREETING = (
    "Hi, thanks for calling Northstar Studio! I can help you book an appointment "
    "or answer questions about a website or AI voice project. What can I help you with?"
)

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def load_dotenv(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines from a .env file. Missing or unreadable files give {}."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key.replace("_", "").isalnum():
            values[key] = value
    return values


def _text(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key)
    if value is None or not value.strip():
        return default
    return value.strip()


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = _text(env, key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = _text(env, key)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _text(env, key).lower()
    if raw in TRUE_VALUES:
        return True
    if raw in FALSE_VALUES:
        return False
    return default


@dataclass(frozen=True)
class Settings:
    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    public_base_url: str = ""
    business_name: str = "Northstar Studio"
    business_timezone: str = "America/New_York"
    database_path: str = "data/agent.db"
    faq_path: str = "data/faq.json"
    welcome_greeting: str = DEFAULT_WELCOME_GREETING
    relay_language: str = "en-US"
    relay_tts_provider: str = ""
    relay_voice: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 8.0
    llm_max_tokens: int = 220
    llm_max_retries: int = 2
    max_tool_rounds: int = 3
    turn_deadline_seconds: float = 14.0
    twilio_auth_token: str = ""
    validate_twilio_signature: bool = True
    booking_webhook_url: str = ""
    webhook_timeout_seconds: float = 5.0

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        dotenv_path: str | Path = ".env",
    ) -> "Settings":
        env: dict[str, str] = {}
        env.update(load_dotenv(Path(dotenv_path)))
        source = os.environ if environ is None else environ
        env.update({str(k): str(v) for k, v in source.items()})
        return cls(
            app_env=_text(env, "APP_ENV", "development"),
            host=_text(env, "HOST", "0.0.0.0"),
            port=_int(env, "PORT", 8000),
            log_level=_text(env, "LOG_LEVEL", "INFO").upper(),
            public_base_url=_text(env, "PUBLIC_BASE_URL", "").rstrip("/"),
            business_name=_text(env, "BUSINESS_NAME", "Northstar Studio"),
            business_timezone=_text(env, "BUSINESS_TIMEZONE", "America/New_York"),
            database_path=_text(env, "DATABASE_PATH", "data/agent.db"),
            faq_path=_text(env, "FAQ_PATH", "data/faq.json"),
            welcome_greeting=_text(env, "WELCOME_GREETING", DEFAULT_WELCOME_GREETING),
            relay_language=_text(env, "RELAY_LANGUAGE", "en-US"),
            relay_tts_provider=_text(env, "RELAY_TTS_PROVIDER", ""),
            relay_voice=_text(env, "RELAY_VOICE", ""),
            llm_api_key=_text(env, "LLM_API_KEY", ""),
            llm_base_url=_text(env, "LLM_BASE_URL", ""),
            llm_model=_text(env, "LLM_MODEL", "gpt-4o-mini"),
            llm_timeout_seconds=_float(env, "LLM_TIMEOUT_SECONDS", 8.0),
            llm_max_tokens=_int(env, "LLM_MAX_TOKENS", 220),
            llm_max_retries=_int(env, "LLM_MAX_RETRIES", 2),
            max_tool_rounds=_int(env, "MAX_TOOL_ROUNDS", 3),
            turn_deadline_seconds=_float(env, "TURN_DEADLINE_SECONDS", 14.0),
            twilio_auth_token=_text(env, "TWILIO_AUTH_TOKEN", ""),
            validate_twilio_signature=_bool(env, "VALIDATE_TWILIO_SIGNATURE", True),
            booking_webhook_url=_text(env, "BOOKING_WEBHOOK_URL", ""),
            webhook_timeout_seconds=_float(env, "WEBHOOK_TIMEOUT_SECONDS", 5.0),
        )

    def config_issues(self) -> list[str]:
        """Return blocking configuration problems (empty list means good to go)."""
        issues: list[str] = []
        if self.validate_twilio_signature and not self.twilio_auth_token:
            issues.append(
                "VALIDATE_TWILIO_SIGNATURE is true but TWILIO_AUTH_TOKEN is empty. "
                "Webhook requests will be rejected with HTTP 503."
            )
        if not self.llm_api_key:
            issues.append("LLM_API_KEY is empty. Calls get safe fallback speech only.")
        if self.port < 1 or self.port > 65535:
            issues.append("PORT must be between 1 and 65535.")
        if self.turn_deadline_seconds <= 0 or self.llm_timeout_seconds <= 0:
            issues.append("LLM_TIMEOUT_SECONDS and TURN_DEADLINE_SECONDS must be positive.")
        return issues
