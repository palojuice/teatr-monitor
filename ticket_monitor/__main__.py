"""Punkt wejścia: python -m ticket_monitor [--once] [--test-notification] [-v]"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from typing import List, Optional

from .app import Monitor, setup_logging
from .config import Config
from .errors import ConfigError
from .messages import test_message
from .notifiers import build_notifiers, send_all
from .scraper import TicketScraper
from .state import StateStore

log = logging.getLogger("ticket_monitor")


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m ticket_monitor",
        description="Monitor dostępności biletów w Teatrze im. J. Słowackiego w Krakowie.",
    )
    parser.add_argument("--once", action="store_true", help="wykonaj jedno sprawdzenie i zakończ (cron / GitHub Actions)")
    parser.add_argument("--test-notification", action="store_true", help="wyślij testowe powiadomienie i zakończ")
    parser.add_argument("-v", "--verbose", action="store_true", help="szczegółowe logi (DEBUG)")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Błąd konfiguracji: {exc}", file=sys.stderr)
        return 2

    setup_logging(config.log_file, "DEBUG" if args.verbose else config.log_level)
    try:
        notifiers = build_notifiers(config)
    except ConfigError as exc:
        log.error("Błąd konfiguracji powiadomień: %s", exc)
        return 2

    if args.test_notification:
        if not notifiers:
            log.error("Brak kanałów w NOTIFY_CHANNELS – nie ma czego testować")
            return 2
        return 0 if send_all(notifiers, test_message(config.show_title)) else 1

    monitor = Monitor(config, TicketScraper(config), StateStore(config.state_file), notifiers)

    if args.once:
        monitor.run_once()
        # Kod 0 także przy błędzie strony: o długotrwałych awariach informuje
        # ALERT_AFTER_FAILURES, a GitHub nie zasypuje maili o nieudanych przebiegach.
        return 0

    stop = threading.Event()

    def _graceful_stop(signum, _frame):
        log.info("Otrzymano sygnał %s – kończę po bieżącym sprawdzeniu", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, _graceful_stop)
    try:
        monitor.run_forever(stop)
    except KeyboardInterrupt:
        log.info("Zatrzymano (Ctrl+C)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
