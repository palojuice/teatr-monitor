"""Trwały stan w pliku JSON: znane terminy, wysłane powiadomienia, licznik błędów."""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List

from .models import Performance, TicketStatus

log = logging.getLogger(__name__)

STATE_VERSION = 1


def _empty_state() -> Dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "last_check": None,
        "performances": {},
        "health": {"consecutive_failures": 0, "failure_alert_sent": False, "last_error": None},
    }


class StateStore:
    """Przykładowy wpis w ``performances``::

        "2027-01-27 18:00": {
            "status": "available",           # available | sold_out | unknown
            "ticket_url": "https://bilety.teatrwkrakowie.pl/kup-bilet/...",
            "notified_at": "2027-01-10T12:00:00+01:00",   # null = można powiadomić
            ...
        }

    Reguła: powiadamiamy o terminie dostępnym, dla którego ``notified_at`` jest puste.
    ``notified_at`` jest zerowane, gdy termin znów będzie "wyprzedany" – dzięki temu
    przejście wyprzedane -> dostępne wywoła kolejne powiadomienie, a status
    "unknown" (np. chwilowy problem z parsowaniem) niczego nie resetuje.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = self._load()

    # -- zapis / odczyt

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return _empty_state()
        try:
            with self.path.open(encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict) or not isinstance(raw.get("performances", {}), dict):
                raise ValueError("nieoczekiwany format")
        except (OSError, ValueError) as exc:
            backup = self.path.with_name(self.path.name + ".corrupt")
            log.error("Nie można odczytać %s (%s) – kopia w %s, zaczynam od pustego stanu", self.path, exc, backup)
            try:
                self.path.replace(backup)
            except OSError:
                pass
            return _empty_state()
        state = _empty_state()
        state.update(raw)
        state["health"] = {**_empty_state()["health"], **(raw.get("health") or {})}
        return state

    def save(self) -> None:
        """Zapis atomowy (plik tymczasowy + rename), odporny na przerwanie w trakcie."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    # -- terminy

    @property
    def performances(self) -> Dict[str, Dict[str, Any]]:
        return self.data["performances"]

    def pending_notifications(self, performances: Iterable[Performance]) -> List[Performance]:
        return [
            p
            for p in performances
            if p.status is TicketStatus.AVAILABLE and not self.performances.get(p.key, {}).get("notified_at")
        ]

    def update(self, performances: Iterable[Performance], notified_keys: Iterable[str], now: datetime) -> None:
        stamp = now.isoformat(timespec="seconds")
        notified = set(notified_keys)
        for p in performances:
            entry = self.performances.setdefault(p.key, {"first_seen": stamp, "notified_at": None})
            previous = entry.get("status")
            if previous and previous != p.status.value:
                log.info("Zmiana statusu %s: %s -> %s", p.key, previous, p.status.value)
                entry["status_changed_at"] = stamp
            entry.update(
                status=p.status.value, ticket_url=p.ticket_url, info=p.info, free_seats=p.free_seats, last_seen=stamp
            )
            if p.status is TicketStatus.SOLD_OUT:
                entry["notified_at"] = None
            if p.key in notified:
                entry["notified_at"] = stamp
        self.data["last_check"] = stamp

    def prune(self, today: date) -> None:
        """Usuwa terminy, które już się odbyły."""
        for key in list(self.performances):
            try:
                day = date.fromisoformat(key[:10])
            except ValueError:
                continue
            if day < today:
                del self.performances[key]

    # -- licznik błędów

    @property
    def health(self) -> Dict[str, Any]:
        return self.data["health"]

    def record_failure(self, error: str) -> int:
        self.health["consecutive_failures"] += 1
        self.health["last_error"] = error
        return self.health["consecutive_failures"]

    def record_success(self) -> bool:
        """Zeruje licznik błędów; zwraca True, jeśli wcześniej wysłano alert o awarii."""
        was_alerted = bool(self.health.get("failure_alert_sent"))
        self.health.update(consecutive_failures=0, failure_alert_sent=False, last_error=None)
        return was_alerted
