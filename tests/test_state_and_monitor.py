from datetime import date, datetime
from types import SimpleNamespace

from ticket_monitor.app import Monitor
from ticket_monitor.errors import FetchError, NotificationError
from ticket_monitor.models import Performance, TicketStatus
from ticket_monitor.notifiers import Notifier
from ticket_monitor.state import StateStore

D = date(2030, 1, 27)
NOW = datetime(2030, 1, 1, 12, 0)


def perf(status, url=None):
    return Performance(D, "18:00", status, url)


class FakeScraper:
    def __init__(self, *results):
        self.results = list(results)

    def check(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeNotifier(Notifier):
    name = "fake"

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send(self, message):
        if self.fail:
            raise NotificationError("nie działa")
        self.sent.append(message)


def config(tmp_path, alert_after=2):
    return SimpleNamespace(
        show_title="Spektakl",
        show_url="https://example.org/spektakl",
        repertoire_url=None,
        alert_after_failures=alert_after,
        check_interval_minutes=10,
        jitter_seconds=30,
    )


def test_state_notifies_once_and_rearms_after_sold_out(tmp_path):
    state = StateStore(tmp_path / "state.json")
    available = [perf(TicketStatus.AVAILABLE, "https://bilety.teatrwkrakowie.pl/x")]

    assert len(state.pending_notifications(available)) == 1
    state.update(available, [available[0].key], NOW)
    assert state.pending_notifications(available) == []

    # chwilowy status "unknown" nie resetuje powiadomienia
    state.update([perf(TicketStatus.UNKNOWN)], [], NOW)
    assert state.pending_notifications(available) == []

    # wyprzedane -> dostępne = nowe powiadomienie
    state.update([perf(TicketStatus.SOLD_OUT)], [], NOW)
    assert len(state.pending_notifications(available)) == 1


def test_state_survives_restart_and_corruption(tmp_path):
    path = tmp_path / "state.json"
    state = StateStore(path)
    p = perf(TicketStatus.AVAILABLE)
    state.update([p], [p.key], NOW)
    state.save()
    assert StateStore(path).pending_notifications([p]) == []

    path.write_text("{ to nie jest json", encoding="utf-8")
    assert StateStore(path).performances == {}
    assert (tmp_path / "state.json.corrupt").exists()


def test_prune_removes_past_performances(tmp_path):
    state = StateStore(tmp_path / "state.json")
    state.update([perf(TicketStatus.SOLD_OUT)], [], NOW)
    state.prune(date(2030, 1, 28))
    assert state.performances == {}


def test_monitor_sends_once(tmp_path):
    p = perf(TicketStatus.AVAILABLE, "https://bilety.teatrwkrakowie.pl/x")
    notifier = FakeNotifier()
    monitor = Monitor(config(tmp_path), FakeScraper([p], [p]), StateStore(tmp_path / "s.json"), [notifier])
    assert monitor.run_once() and monitor.run_once()
    assert len(notifier.sent) == 1
    assert "https://bilety.teatrwkrakowie.pl/x" in notifier.sent[0].text


def test_monitor_retries_when_notification_fails(tmp_path):
    p = perf(TicketStatus.AVAILABLE, "https://bilety.teatrwkrakowie.pl/x")
    state = StateStore(tmp_path / "s.json")
    Monitor(config(tmp_path), FakeScraper([p]), state, [FakeNotifier(fail=True)]).run_once()
    assert len(state.pending_notifications([p])) == 1


def test_monitor_survives_errors_and_alerts_once(tmp_path):
    notifier = FakeNotifier()
    scraper = FakeScraper(FetchError("brak sieci"), RuntimeError("bum"), FetchError("brak sieci"), [])
    monitor = Monitor(config(tmp_path, alert_after=2), scraper, StateStore(tmp_path / "s.json"), [notifier])
    assert monitor.run_once() is False
    assert monitor.run_once() is False  # nieoczekiwany wyjątek też nie wychodzi na zewnątrz
    assert monitor.run_once() is False
    assert [m.title for m in notifier.sent] == ["⚠️ Monitor biletów: problem ze sprawdzaniem"]
    assert monitor.run_once() is True
    assert notifier.sent[-1].title.startswith("✅")
