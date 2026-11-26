"""Konfiguracja wczytywana ze zmiennych środowiskowych / pliku .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from dotenv import load_dotenv

from .errors import ConfigError

PROJECT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_TITLE = "Kraków narodowej sztuce, czyli tryumf miernoty"
DEFAULT_SHOW_URL = "https://teatrwkrakowie.pl/spektakl/krakow-narodowej-sztuce-czyli-tryumf-miernoty"
DEFAULT_REPERTOIRE_URL = "https://teatrwkrakowie.pl/repertuar"

_DISABLED = {"", "none", "off", "false", "0", "-"}
VALID_CHANNELS = ("telegram", "discord", "email", "desktop")


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Zwraca wartość zmiennej; pusty string traktuje jak brak (tak podaje je np. GitHub Actions)."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_float(name: str, default: float, minimum: float = 0) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        value = float(raw.replace(",", "."))
    except ValueError:
        raise ConfigError(f"{name}={raw!r} nie jest liczbą") from None
    if value < minimum:
        raise ConfigError(f"{name} musi być >= {minimum} (jest {value})")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    if raw.lower() in ("1", "true", "yes", "tak", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "nie", "off"):
        return False
    raise ConfigError(f"{name}={raw!r} – oczekiwano true/false")


def _env_url(name: str, default: str) -> Optional[str]:
    """URL źródła; wartość "none"/"off" wyłącza źródło."""
    raw = os.getenv(name)
    if raw is not None and raw.strip().lower() in _DISABLED - {""}:
        return None
    return _env(name, default)


def _path(raw: str) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else PROJECT_DIR / path


@dataclass(frozen=True)
class Config:
    show_title: str
    show_url: Optional[str]
    repertoire_url: Optional[str]
    check_interval_minutes: float
    jitter_seconds: float
    request_timeout: float
    use_playwright: str  # auto | never | always
    verify_seats: bool
    state_file: Path
    log_file: Path
    log_level: str
    alert_after_failures: int
    notify_channels: Tuple[str, ...]
    # Telegram
    telegram_bot_token: Optional[str]
    telegram_chat_id: Optional[str]
    # Discord
    discord_webhook_url: Optional[str]
    # E-mail
    smtp_host: Optional[str]
    smtp_port: int
    smtp_user: Optional[str]
    smtp_password: Optional[str]
    smtp_from: Optional[str]
    smtp_to: Tuple[str, ...]
    smtp_security: str  # starttls | ssl | none

    @classmethod
    def from_env(cls, env_file: Optional[Path] = None) -> "Config":
        load_dotenv(env_file or PROJECT_DIR / ".env", override=False)

        use_playwright = (_env("USE_PLAYWRIGHT", "auto") or "auto").lower()
        if use_playwright not in ("auto", "never", "always"):
            raise ConfigError("USE_PLAYWRIGHT musi mieć wartość auto, never lub always")

        raw_channels = (_env("NOTIFY_CHANNELS", "telegram") or "").lower()
        channels = tuple(
            c.strip() for c in raw_channels.replace(";", ",").split(",") if c.strip() and c.strip() not in _DISABLED
        )
        unknown = [c for c in channels if c not in VALID_CHANNELS]
        if unknown:
            raise ConfigError(
                f"Nieznane kanały w NOTIFY_CHANNELS: {', '.join(unknown)} (dostępne: {', '.join(VALID_CHANNELS)})"
            )

        smtp_security = (_env("SMTP_SECURITY", "starttls") or "starttls").lower()
        if smtp_security not in ("starttls", "ssl", "none"):
            raise ConfigError("SMTP_SECURITY musi mieć wartość starttls, ssl lub none")

        show_url = _env_url("SHOW_URL", DEFAULT_SHOW_URL)
        repertoire_url = _env_url("REPERTOIRE_URL", DEFAULT_REPERTOIRE_URL)
        if not show_url and not repertoire_url:
            raise ConfigError("Wyłączono oba źródła (SHOW_URL i REPERTOIRE_URL) – nie ma czego sprawdzać")

        smtp_from = _env("SMTP_FROM") or _env("SMTP_USER")
        smtp_to = tuple(a.strip() for a in (_env("SMTP_TO") or "").split(",") if a.strip())
        if not smtp_to and smtp_from:
            smtp_to = (smtp_from,)  # domyślnie powiadomienie na własną skrzynkę

        return cls(
            show_title=_env("SHOW_TITLE", DEFAULT_TITLE),
            show_url=show_url,
            repertoire_url=repertoire_url,
            check_interval_minutes=_env_float("CHECK_INTERVAL_MINUTES", 10, minimum=1),
            jitter_seconds=_env_float("JITTER_SECONDS", 30),
            request_timeout=_env_float("REQUEST_TIMEOUT", 20, minimum=1),
            use_playwright=use_playwright,
            verify_seats=_env_bool("VERIFY_SEATS", True),
            state_file=_path(_env("STATE_FILE", "state.json")),
            log_file=_path(_env("LOG_FILE", "monitor.log")),
            log_level=(_env("LOG_LEVEL", "INFO") or "INFO").upper(),
            alert_after_failures=int(_env_float("ALERT_AFTER_FAILURES", 6)),
            notify_channels=channels,
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
            discord_webhook_url=_env("DISCORD_WEBHOOK_URL"),
            smtp_host=_env("SMTP_HOST"),
            smtp_port=int(_env_float("SMTP_PORT", 465 if smtp_security == "ssl" else 587, minimum=1)),
            smtp_user=_env("SMTP_USER"),
            smtp_password=_env("SMTP_PASSWORD"),
            smtp_from=smtp_from,
            smtp_to=smtp_to,
            smtp_security=smtp_security,
        )
