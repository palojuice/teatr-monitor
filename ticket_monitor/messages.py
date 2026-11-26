"""Treść powiadomień (tekst zwykły + HTML)."""
from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import date
from typing import List, Optional

from .models import Performance

WEEKDAYS = ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela")
MONTHS_GENITIVE = (
    "", "stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca",
    "lipca", "sierpnia", "września", "października", "listopada", "grudnia",
)


@dataclass(frozen=True)
class Message:
    title: str
    text: str  # zwykły tekst (Discord, e-mail, pulpit)
    html: str  # HTML (Telegram, e-mail)


def format_date_pl(d: date) -> str:
    """date(2026, 11, 26) -> "czwartek, 26 listopada 2026"."""
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS_GENITIVE[d.month]} {d.year}"


def available_message(performances: List[Performance], show_title: str, fallback_url: Optional[str]) -> Message:
    count = len(performances)
    title = f"🎭 Bilety dostępne: {show_title}"
    lead = "Pojawiły się bilety na termin:" if count == 1 else f"Pojawiły się bilety na {count} terminy:"

    text_lines = [title, "", lead]
    html_lines = [f"<b>{html.escape(title)}</b>", "", html.escape(lead)]
    for p in performances:
        when = f"{format_date_pl(p.date)}, godz. {p.time or '?'}"
        details = [d for d in (p.info, p.seats_label()) if d]
        extra = f" – {', '.join(details)}" if details else ""
        url = p.ticket_url or fallback_url or ""
        text_lines += [f"• {when}{extra}", f"  Kup bilet: {url}"]
        html_lines.append(
            f"• <b>{html.escape(when)}</b>{html.escape(extra)}\n"
            f'  <a href="{html.escape(url, quote=True)}">Kup bilet</a>'
        )
    return Message(title, "\n".join(text_lines), "\n".join(html_lines))


def failure_message(failures: int, error: str) -> Message:
    title = "⚠️ Monitor biletów: problem ze sprawdzaniem"
    body = (
        f"Ostatnie {failures} sprawdzeń zakończyło się błędem.\n"
        f"Ostatni błąd: {error}\n"
        "Sprawdź monitor.log – możliwe, że zmieniła się struktura strony teatru."
    )
    return Message(title, f"{title}\n\n{body}", f"<b>{html.escape(title)}</b>\n\n{html.escape(body)}")


def recovery_message() -> Message:
    title = "✅ Monitor biletów znów działa"
    body = "Sprawdzanie strony teatru ponownie kończy się sukcesem."
    return Message(title, f"{title}\n\n{body}", f"<b>{html.escape(title)}</b>\n\n{html.escape(body)}")


def test_message(show_title: str) -> Message:
    title = "🔔 Test powiadomień – monitor biletów"
    body = f"Konfiguracja działa. Będę informować o biletach na „{show_title}”."
    return Message(title, f"{title}\n\n{body}", f"<b>{html.escape(title)}</b>\n\n{html.escape(body)}")
