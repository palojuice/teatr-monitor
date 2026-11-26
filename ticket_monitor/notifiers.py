"""Kanały powiadomień: Telegram, Discord, e-mail (SMTP), powiadomienie systemowe."""
from __future__ import annotations

import logging
import platform
import shutil
import smtplib
import ssl
import subprocess
from email.message import EmailMessage
from typing import List

import requests

from .config import Config
from .errors import ConfigError, NotificationError
from .messages import Message

log = logging.getLogger(__name__)

HTTP_TIMEOUT = 15


def _redact(text: str, *secrets: str) -> str:
    """Usuwa tokeny/URL-e webhooków z komunikatów błędów, aby nie trafiły do logów."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


class Notifier:
    name = "base"

    def send(self, message: Message) -> None:  # pragma: no cover - interfejs
        raise NotImplementedError


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = chat_id

    def send(self, message: Message) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": message.html[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT)
        except requests.RequestException as exc:
            raise NotificationError(_redact(f"Telegram: błąd sieci: {exc}", self.token)) from None
        if not resp.ok:
            try:
                description = resp.json().get("description", resp.text)
            except ValueError:
                description = resp.text
            raise NotificationError(f"Telegram: HTTP {resp.status_code}: {_redact(description[:300], self.token)}")


class DiscordNotifier(Notifier):
    name = "discord"

    def __init__(self, webhook_url: str):
        self.webhook_url = webhook_url

    def send(self, message: Message) -> None:
        # <link> wyłącza duże podglądy linków w Discordzie
        prefix = "  Kup bilet: "
        content = "\n".join(
            f"{prefix}<{line[len(prefix):]}>" if line.startswith(prefix + "http") else line
            for line in message.text.splitlines()
        )
        try:
            resp = requests.post(self.webhook_url, json={"content": content[:2000]}, timeout=HTTP_TIMEOUT)
        except requests.RequestException as exc:
            raise NotificationError(_redact(f"Discord: błąd sieci: {exc}", self.webhook_url)) from None
        if resp.status_code >= 300:
            raise NotificationError(f"Discord: HTTP {resp.status_code}: {resp.text[:300]}")


class EmailNotifier(Notifier):
    name = "email"

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def send(self, message: Message) -> None:
        cfg = self.cfg
        msg = EmailMessage()
        msg["Subject"] = message.title
        msg["From"] = cfg.smtp_from
        msg["To"] = ", ".join(cfg.smtp_to)
        msg.set_content(message.text)
        msg.add_alternative(
            "<html><body style=\"font-family:sans-serif\">"
            + message.html.replace("\n", "<br>")
            + "</body></html>",
            subtype="html",
        )
        context = ssl.create_default_context()
        try:
            if cfg.smtp_security == "ssl":
                server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=HTTP_TIMEOUT, context=context)
            else:
                server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=HTTP_TIMEOUT)
            with server:
                if cfg.smtp_security == "starttls":
                    server.starttls(context=context)
                if cfg.smtp_user and cfg.smtp_password:
                    server.login(cfg.smtp_user, cfg.smtp_password)
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            raise NotificationError("E-mail: błędny login lub hasło SMTP (dla Gmaila użyj hasła aplikacji)") from None
        except (smtplib.SMTPException, OSError) as exc:
            raise NotificationError(_redact(f"E-mail: {exc.__class__.__name__}: {exc}", cfg.smtp_password)) from None


class DesktopNotifier(Notifier):
    name = "desktop"

    def send(self, message: Message) -> None:
        body = message.text.split("\n", 2)[-1].strip()  # bez powtórzonego tytułu
        system = platform.system()
        try:
            if system == "Darwin":
                def esc(s: str) -> str:
                    return s.replace("\\", "\\\\").replace('"', '\\"')

                script = f'display notification "{esc(body[:250])}" with title "{esc(message.title)}" sound name "Glass"'
                subprocess.run(["osascript", "-e", script], check=True, capture_output=True, timeout=10)
            elif system == "Linux" and shutil.which("notify-send"):
                subprocess.run(
                    ["notify-send", "-u", "critical", message.title, body], check=True, capture_output=True, timeout=10
                )
            else:
                try:
                    from plyer import notification  # opcjonalnie (np. Windows): pip install plyer
                except ImportError:
                    raise NotificationError(
                        f"Pulpit: brak obsługi powiadomień w systemie {system} (zainstaluj: pip install plyer)"
                    ) from None
                notification.notify(title=message.title, message=body[:256], timeout=30)
        except (subprocess.SubprocessError, OSError) as exc:
            raise NotificationError(f"Pulpit: {exc}") from None


def build_notifiers(cfg: Config) -> List[Notifier]:
    """Tworzy kanały z NOTIFY_CHANNELS i sprawdza, czy mają komplet ustawień."""
    notifiers: List[Notifier] = []
    for channel in cfg.notify_channels:
        if channel == "telegram":
            if not (cfg.telegram_bot_token and cfg.telegram_chat_id):
                raise ConfigError("Kanał telegram wymaga TELEGRAM_BOT_TOKEN i TELEGRAM_CHAT_ID")
            notifiers.append(TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id))
        elif channel == "discord":
            if not cfg.discord_webhook_url:
                raise ConfigError("Kanał discord wymaga DISCORD_WEBHOOK_URL")
            notifiers.append(DiscordNotifier(cfg.discord_webhook_url))
        elif channel == "email":
            missing = [
                name
                for name, value in (("SMTP_HOST", cfg.smtp_host), ("SMTP_FROM/SMTP_USER", cfg.smtp_from), ("SMTP_TO", cfg.smtp_to))
                if not value
            ]
            if missing:
                raise ConfigError(f"Kanał email wymaga: {', '.join(missing)}")
            notifiers.append(EmailNotifier(cfg))
        elif channel == "desktop":
            notifiers.append(DesktopNotifier())
    return notifiers


def send_all(notifiers: List[Notifier], message: Message) -> bool:
    """Wysyła wiadomość wszystkimi kanałami. True, jeśli przynajmniej jeden zadziałał."""
    if not notifiers:
        log.warning("Brak kanałów powiadomień (NOTIFY_CHANNELS) – treść tylko w logu:\n%s", message.text)
        return True
    delivered = 0
    for notifier in notifiers:
        try:
            notifier.send(message)
        except NotificationError as exc:
            log.error("Nie wysłano powiadomienia (%s): %s", notifier.name, exc)
        except Exception:  # nie pozwalamy, by błąd jednego kanału zatrzymał pozostałe
            log.exception("Nieoczekiwany błąd kanału %s", notifier.name)
        else:
            delivered += 1
            log.info("Wysłano powiadomienie: %s", notifier.name)
    return delivered > 0
