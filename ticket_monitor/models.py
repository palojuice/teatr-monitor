"""Modele danych oraz funkcje pomocnicze (czas lokalny, normalizacja tekstu)."""
from __future__ import annotations

import enum
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional, Set

try:  # Python 3.9+: strefa czasowa teatru
    from zoneinfo import ZoneInfo

    _TZ = ZoneInfo("Europe/Warsaw")
except Exception:  # brak bazy stref czasowych (np. Windows bez tzdata)
    _TZ = None

TICKET_HOST = "bilety.teatrwkrakowie.pl"


def now_local() -> datetime:
    """Aktualny czas w Krakowie (lub lokalny czas systemu, gdy brak bazy stref)."""
    return datetime.now(_TZ) if _TZ else datetime.now().astimezone()


def normalize_text(text: str) -> str:
    """Sprowadza tekst do postaci porównywalnej: bez wielkości liter, polskich znaków,
    spacji i interpunkcji. "Kraków narodowej sztuce, czyli…" -> "krakownarodowejsztuceczyli…"."""
    text = text.replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^0-9a-z]+", "", text.casefold())


def is_ticket_url(url: Optional[str]) -> bool:
    return bool(url) and TICKET_HOST in url


class TicketStatus(str, enum.Enum):
    AVAILABLE = "available"
    SOLD_OUT = "sold_out"
    UNKNOWN = "unknown"


# Przy konflikcie między źródłami wygrywa status "bardziej optymistyczny":
# lepiej dostać jedno zbędne powiadomienie niż przegapić bilety.
_STATUS_RANK = {TicketStatus.UNKNOWN: 0, TicketStatus.SOLD_OUT: 1, TicketStatus.AVAILABLE: 2}


@dataclass
class Performance:
    """Pojedynczy termin spektaklu."""

    date: date
    time: Optional[str]  # "HH:MM"
    status: TicketStatus
    ticket_url: Optional[str] = None
    info: Optional[str] = None  # np. "Ostatnie miejsca", "Wyprzedane"
    sources: Set[str] = field(default_factory=set)
    free_seats: Optional[int] = None  # z systemu sprzedaży; None = nie sprawdzano

    @property
    def key(self) -> str:
        return f"{self.date.isoformat()} {self.time or '??:??'}"

    def describe(self) -> str:
        details = [d for d in (self.info, self.seats_label()) if d]
        extra = f" ({', '.join(details)})" if details else ""
        url = f" -> {self.ticket_url}" if self.ticket_url else ""
        return f"{self.key} | {self.status.value}{extra}{url}"

    def seats_label(self) -> Optional[str]:
        return f"wolne miejsca: {self.free_seats}" if self.free_seats else None


def merge_performances(items: Iterable[Performance]) -> List[Performance]:
    """Scala terminy z różnych źródeł (strona spektaklu + repertuar) po dacie i godzinie."""
    merged: Dict[str, Performance] = {}
    for p in items:
        cur = merged.get(p.key)
        if cur is None:
            merged[p.key] = Performance(p.date, p.time, p.status, p.ticket_url, p.info, set(p.sources))
            continue
        if _STATUS_RANK[p.status] > _STATUS_RANK[cur.status]:
            cur.status = p.status
            cur.ticket_url = p.ticket_url or cur.ticket_url
            cur.info = p.info or cur.info
        else:
            cur.info = cur.info or p.info
            # link do systemu biletowego teatru ma pierwszeństwo przed innymi
            if p.ticket_url and not is_ticket_url(cur.ticket_url) and (
                is_ticket_url(p.ticket_url) or not cur.ticket_url
            ):
                cur.ticket_url = p.ticket_url
        cur.sources |= p.sources
    return sorted(merged.values(), key=lambda x: (x.date, x.time or ""))
