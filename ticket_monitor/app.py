"""Główna logika: pojedyncze sprawdzenie i pętla działająca w tle."""
from __future__ import annotations

import logging
import random
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import List

from .config import Config
from .errors import ScraperError
from .messages import available_message, failure_message, recovery_message
from .models import Performance, now_local
from .notifiers import Notifier, send_all
from .scraper import TicketScraper
from .state import StateStore

log = logging.getLogger(__name__)

MIN_DELAY_SECONDS = 60


def setup_logging(log_file: Path, level: str = "INFO") -> None:
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as exc:
        root.warning("Nie można pisać do pliku logu %s: %s – loguję tylko do konsoli", log_file, exc)

    for noisy in ("urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class Monitor:
    def __init__(self, config: Config, scraper: TicketScraper, state: StateStore, notifiers: List[Notifier]):
        self.config = config
        self.scraper = scraper
        self.state = state
        self.notifiers = notifiers

    def run_once(self) -> bool:
        """Jedno sprawdzenie. Nigdy nie rzuca wyjątku – zwraca True/False."""
        started = time.monotonic()
        log.info("Sprawdzam bilety na „%s”...", self.config.show_title)
        try:
            performances = self.scraper.check()
        except ScraperError as exc:
            log.error("Sprawdzenie nieudane: %s", exc)
            self._handle_failure(str(exc))
            return False
        except Exception as exc:
            log.exception("Nieoczekiwany błąd podczas sprawdzania")
            self._handle_failure(f"{exc.__class__.__name__}: {exc}")
            return False

        try:
            self._process(performances)
        except Exception:
            log.exception("Błąd podczas przetwarzania wyników")
            return False
        log.info("Sprawdzenie zakończone w %.1f s", time.monotonic() - started)
        return True

    def run_forever(self, stop: threading.Event) -> None:
        interval = self.config.check_interval_minutes * 60
        log.info(
            "Start monitora: co %.0f min (±%.0f s), kanały: %s",
            self.config.check_interval_minutes,
            self.config.jitter_seconds,
            ", ".join(n.name for n in self.notifiers) or "brak (tylko log)",
        )
        while not stop.is_set():
            try:
                self.run_once()
            except Exception:  # ostatnia linia obrony – pętla nie może się zatrzymać
                log.exception("Nieobsłużony błąd w pętli monitora")
            delay = max(MIN_DELAY_SECONDS, interval + random.uniform(-self.config.jitter_seconds, self.config.jitter_seconds))
            log.info("Następne sprawdzenie za %d min %02d s", delay // 60, delay % 60)
            stop.wait(delay)
        log.info("Monitor zatrzymany")

    # -- wewnętrzne

    def _process(self, performances: List[Performance]) -> None:
        if self.state.record_success():
            send_all(self.notifiers, recovery_message())

        if performances:
            log.info("Znalezione terminy (%d):", len(performances))
            for p in performances:
                log.info("  %s", p.describe())
        else:
            log.warning("Nie znaleziono żadnych terminów spektaklu")

        pending = self.state.pending_notifications(performances)
        notified: List[str] = []
        if pending:
            log.info("Nowe dostępne bilety: %s", ", ".join(p.key for p in pending))
            message = available_message(pending, self.config.show_title, self.config.show_url or self.config.repertoire_url)
            if send_all(self.notifiers, message):
                notified = [p.key for p in pending]
            else:
                log.error("Żaden kanał nie dostarczył powiadomienia – ponowię przy następnym sprawdzeniu")
        else:
            log.info("Brak nowych dostępnych biletów")

        self.state.update(performances, notified, now_local())
        self.state.prune(now_local().date())
        self._save_state()

    def _handle_failure(self, error: str) -> None:
        failures = self.state.record_failure(error)
        threshold = self.config.alert_after_failures
        if threshold > 0 and failures >= threshold and not self.state.health.get("failure_alert_sent"):
            if send_all(self.notifiers, failure_message(failures, error)):
                self.state.health["failure_alert_sent"] = True
        self._save_state()

    def _save_state(self) -> None:
        try:
            self.state.save()
        except OSError as exc:
            log.error("Nie udało się zapisać stanu do %s: %s", self.state.path, exc)
