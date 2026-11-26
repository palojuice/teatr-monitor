"""Parsowanie strony spektaklu i repertuaru Teatru im. J. Słowackiego.

Struktura strony (stan na 11.2026, HTML renderowany po stronie serwera):

* /spektakl/<slug> – sekcja "Najbliższe terminy": ``.dates-wrap .date`` z miesiącem
  (bez roku), dniem, godziną i ``.tickets-dropdown`` z przyciskiem biletów.
* /repertuar – bieżący miesiąc: ``div.block`` z tytułem w ``h2``, datą w ``id`` bloku,
  godziną w ``p.time[data-instance]`` i biletami w ``[data-instance-tickets]``.
  Kolejne miesiące doładowywane są przez POST na ``/ajax/pl/repertoireList``
  (JSON z polem ``template``), który można filtrować po ID spektaklu.
* Bilety dostępne: ``<a class="btn btn-tickets" href="https://bilety.teatrwkrakowie.pl/kup-bilet/...">``.
  Wyprzedane: ``<div class="btn btn-disabled">`` + tekst "Wyprzedane".
* UWAGA: strona teatru potrafi pokazywać "Ostatnie miejsca" i aktywny przycisk, choć
  w systemie sprzedaży nie ma już żadnego wolnego miejsca. Dlatego dla terminów
  "dostępnych" sprawdzamy system biletowy: strona /kup-bilet/... zawiera
  ``currentRepertoireId``, a ``/sbLocationService/forSale.json?id=<id>`` zwraca mapę
  sali – miejsce można kupić tylko wtedy, gdy ma pole ``sale``.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import date
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .config import Config
from .errors import BlockedError, ScraperError, StructureError
from .fetchers import Fetcher, HttpFetcher, PlaywrightFetcher, playwright_available
from .models import (
    TICKET_HOST,
    Performance,
    TicketStatus,
    is_ticket_url,
    merge_performances,
    normalize_text,
    now_local,
)

log = logging.getLogger(__name__)

SOLD_OUT_MARKERS = ("wyprzedan", "brak bilet", "brak miejsc")
DISABLED_CLASSES = {"btn-disabled", "pointer-none", "disabled"}
DEFAULT_AJAX_PATH = "/ajax/pl/repertoireList"
FOR_SALE_PATH = "/sbLocationService/forSale.json"

_REPERTOIRE_ID_RE = re.compile(r"currentRepertoireId\s*=\s*['\"]?(\d+)")

_TIME_RE = re.compile(r"\b(\d{1,2})[:.](\d{2})\b")
_BLOCK_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})$")
_URL_DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})")

_MONTH_FORMS = {
    1: ("styczeń", "stycznia", "sty"),
    2: ("luty", "lutego", "lut"),
    3: ("marzec", "marca", "mar"),
    4: ("kwiecień", "kwietnia", "kwi"),
    5: ("maj", "maja"),
    6: ("czerwiec", "czerwca", "cze"),
    7: ("lipiec", "lipca", "lip"),
    8: ("sierpień", "sierpnia", "sie"),
    9: ("wrzesień", "września", "wrz"),
    10: ("październik", "października", "paź"),
    11: ("listopad", "listopada", "lis"),
    12: ("grudzień", "grudnia", "gru"),
}
_MONTHS = {normalize_text(form): num for num, forms in _MONTH_FORMS.items() for form in forms}


# --------------------------------------------------------------------------- pomocnicze


def _text(el: Optional[Tag]) -> str:
    return " ".join(el.stripped_strings) if el is not None else ""


def parse_month(text: str) -> Optional[int]:
    """"Listopad 2026" / "listopada" / "lis" -> 11."""
    for word in text.split():
        num = _MONTHS.get(normalize_text(word))
        if num:
            return num
    return None


def parse_time(text: str) -> Optional[str]:
    m = _TIME_RE.search(text)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def classify_tickets(container: Optional[Tag], base_url: str) -> Tuple[TicketStatus, Optional[str], Optional[str]]:
    """Ustala status biletów na podstawie fragmentu HTML z przyciskiem.

    Zwraca (status, link_do_zakupu, dodatkowa_informacja).
    """
    if container is None:
        return TicketStatus.UNKNOWN, None, None

    ticket_url: Optional[str] = None
    external_url: Optional[str] = None
    for a in container.find_all("a", href=True):
        classes = set(a.get("class") or [])
        if classes & DISABLED_CLASSES or a.get("aria-disabled") == "true":
            continue
        href = a["href"].strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        url = urljoin(base_url, href)
        host = (urlparse(url).hostname or "").lower()
        if host == TICKET_HOST or host.endswith("." + TICKET_HOST):
            ticket_url = url
            break
        # aktywny przycisk biletów prowadzący do innego systemu sprzedaży (np. spektakl gościnny)
        if "btn-tickets" in classes and external_url is None and host and not host.endswith("teatrwkrakowie.pl"):
            external_url = url

    info_el = container.select_one(".btn-info, .btn-last-places")
    info = _text(info_el) or None

    if ticket_url or external_url:
        return TicketStatus.AVAILABLE, ticket_url or external_url, info

    text = _text(container).casefold()
    if any(marker in text for marker in SOLD_OUT_MARKERS) or container.select_one(".btn-disabled"):
        return TicketStatus.SOLD_OUT, None, info or "Wyprzedane"

    return TicketStatus.UNKNOWN, None, info


# --------------------------------------------------------------------------- strona spektaklu


def parse_show_page(html: str, title: str, base_url: str, today: date) -> List[Performance]:
    """Terminy z sekcji "Najbliższe terminy" na stronie spektaklu."""
    soup = BeautifulSoup(html, "html.parser")
    title_norm = normalize_text(title)

    heading = soup.select_one("h1")
    page_title = normalize_text(_text(heading) + " " + _text(soup.title))
    if title_norm not in page_title and title_norm not in normalize_text(soup.get_text(" ")):
        raise StructureError(f"Na stronie spektaklu nie znaleziono tytułu „{title}” – zmienił się adres lub układ strony")

    items = soup.select(".dates-wrap .date") or soup.select(".calendar .date[data-month]")
    if not items:
        log.warning(
            "Strona spektaklu nie zawiera listy terminów (.dates-wrap .date) – "
            "brak zaplanowanych terminów albo zmieniła się struktura strony"
        )
        return []

    performances: List[Performance] = []
    for item in items:
        month = parse_month(item.get("data-month") or _text(item.select_one(".date-month")))
        day_raw = re.sub(r"\D", "", _text(item.select_one(".date-number")))
        hour = parse_time(_text(item.select_one(".time")))
        if not month or not day_raw:
            log.debug("Pominięto nieczytelny termin: %s", _text(item)[:120])
            continue

        status, url, info = classify_tickets(item.select_one(".tickets-dropdown") or item, base_url)

        # Rok nie jest podany – bierzemy go z linku do biletów, a jeśli go nie ma,
        # zakładamy, że miesiąc wcześniejszy niż bieżący oznacza przyszły rok.
        year = today.year + (1 if month < today.month else 0)
        m = _URL_DATE_RE.search(url or "")
        if m and int(m.group(2)) == month:
            year = int(m.group(1))
        try:
            perf_date = date(year, month, int(day_raw))
        except ValueError:
            log.debug("Niepoprawna data: %s-%s-%s", year, month, day_raw)
            continue
        performances.append(Performance(perf_date, hour, status, url, info, {"spektakl"}))

    if not performances:
        raise StructureError(f"Znaleziono {len(items)} elementów terminów, ale nie udało się odczytać żadnej daty")
    return performances


# --------------------------------------------------------------------------- repertuar


def _block_date(block: Tag) -> Optional[date]:
    m = _BLOCK_DATE_RE.search(block.get("id") or "")
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    # zapasowo: nagłówek dnia ("27" + "Listopad 2026")
    day_wrap = block.find_parent(class_="day-wrap")
    if day_wrap is not None:
        day = re.sub(r"\D", "", _text(day_wrap.select_one(".day-number")))
        month_year = _text(day_wrap.select_one(".month-year"))
        month = parse_month(month_year)
        year = re.search(r"\b(20\d{2})\b", month_year)
        if day and month and year:
            try:
                return date(int(year.group(1)), month, int(day))
            except ValueError:
                pass
    return None


def parse_repertoire_html(html: str, title: str, base_url: str) -> List[Performance]:
    """Terminy danego spektaklu z HTML repertuaru (strona lub fragment z AJAX)."""
    soup = BeautifulSoup(html, "html.parser")
    title_norm = normalize_text(title)
    performances: List[Performance] = []

    for block in soup.select("div.block"):
        heading = block.select_one("h2") or block.select_one("h3")
        if heading is None or normalize_text(_text(heading)) != title_norm:
            continue
        perf_date = _block_date(block)
        if perf_date is None:
            log.warning("Repertuar: nie udało się odczytać daty bloku %s", block.get("id"))
            continue

        time_els = block.select("p.time") or block.select(".column-time .time")
        if not time_els:
            status, url, info = classify_tickets(block.select_one(".tickets"), base_url)
            performances.append(Performance(perf_date, None, status, url, info, {"repertuar"}))
            continue

        for time_el in time_els:
            instance = time_el.get("data-instance")
            container = block.find(attrs={"data-instance-tickets": instance}) if instance else None
            if container is None:
                container = block.select_one(".tickets")
            status, url, info = classify_tickets(container, base_url)
            performances.append(
                Performance(perf_date, parse_time(_text(time_el)), status, url, info, {"repertuar"})
            )
    return performances


def parse_repertoire_meta(html: str, title: str) -> Tuple[str, List[str], List[str]]:
    """Zwraca (ścieżka endpointu AJAX, lista miesięcy YYYY-MM-DD, ID spektaklu w filtrach)."""
    soup = BeautifulSoup(html, "html.parser")
    title_norm = normalize_text(title)

    list_url = soup.select_one("input.listUrl")
    ajax_path = (list_url.get("value") if list_url else None) or DEFAULT_AJAX_PATH

    months: List[str] = []
    for el in soup.select(".month-picker [data-date], #mobile-month-picker-select option[data-date]"):
        value = el.get("data-date", "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and value not in months:
            months.append(value)

    event_ids: List[str] = []
    for opt in soup.select("option[data-value]"):
        value = opt.get("data-value", "")
        if value.isdigit() and normalize_text(_text(opt)) == title_norm and value not in event_ids:
            event_ids.append(value)
    for link in soup.select("div.block h2 a[data-urlclick]"):
        value = link.get("data-urlclick", "")
        if value.isdigit() and normalize_text(_text(link)) == title_norm and value not in event_ids:
            event_ids.append(value)

    return ajax_path, months, event_ids


def ajax_payload(event_id: Optional[str], start_date: str) -> Dict[str, str]:
    """Parametry takie same, jakie wysyła skrypt strony (jQuery serializuje obiekt filters)."""
    return {
        "filters[0][type]": "type",
        "filters[0][value]": "current",
        "filters[1][type]": "EventType",
        "filters[1][value]": "all",
        "filters[2][type]": "Event",
        "filters[2][value]": event_id or "all",
        "filters[3][type]": "search",
        "filters[3][value]": "",
        "startDate": start_date,
    }


# --------------------------------------------------------------------------- system sprzedaży


def parse_repertoire_id(html: str) -> str:
    m = _REPERTOIRE_ID_RE.search(html)
    if not m:
        raise StructureError("na stronie zakupu nie znaleziono identyfikatora terminu (currentRepertoireId)")
    return m.group(1)


def count_free_seats(data: object) -> int:
    """Liczba miejsc w sprzedaży na podstawie forSale.json (miejsca z polem ``sale``)."""
    location = data.get("location") if isinstance(data, dict) else None
    shapes = location.get("shapes") if isinstance(location, dict) else None
    if not isinstance(shapes, list):
        raise StructureError("forSale.json nie zawiera location.shapes")
    total = 0
    for shape in shapes:
        if not isinstance(shape, dict) or str(shape.get("isPlace")) != "1":
            continue
        sale = shape.get("sale")
        if not sale:
            continue
        try:  # pole ma literówkę w API ("avaiable"); miejsca stojące mogą mieć > 1
            count = int(sale.get("avaiablePlaces", sale.get("availablePlaces", 1)))
        except (AttributeError, TypeError, ValueError):
            count = 1
        total += max(count, 1)
    return total


# --------------------------------------------------------------------------- scraper


class TicketScraper:
    """Zbiera terminy spektaklu ze wszystkich skonfigurowanych źródeł."""

    def __init__(self, config: Config, pause_range: Tuple[float, float] = (0.7, 1.8)):
        self.config = config
        self.pause_range = pause_range

    def check(self) -> List[Performance]:
        mode = self.config.use_playwright
        if mode == "always":
            return self._collect(PlaywrightFetcher(self.config.request_timeout + 10))
        try:
            return self._collect(HttpFetcher(self.config.request_timeout))
        except (BlockedError, StructureError) as exc:
            if mode != "auto":
                raise
            if not playwright_available():
                log.warning(
                    "Zwykłe zapytanie HTTP nie wystarczyło, a Playwright nie jest zainstalowany "
                    "(pip install -r requirements-playwright.txt && playwright install chromium)"
                )
                raise
            log.warning("Zwykłe HTTP zawiodło (%s) – ponawiam przez Playwright (headless Chromium)", exc)
            return self._collect(PlaywrightFetcher(self.config.request_timeout + 10))

    # -- wewnętrzne

    def _collect(self, fetcher: Fetcher) -> List[Performance]:
        sources = []
        if self.config.show_url:
            sources.append(("strona spektaklu", self._from_show_page))
        if self.config.repertoire_url:
            sources.append(("repertuar", self._from_repertoire))

        results: List[Performance] = []
        errors: List[ScraperError] = []
        succeeded = 0
        try:
            for name, collect in sources:
                try:
                    found = collect(fetcher)
                except ScraperError as exc:
                    log.warning("Źródło „%s” niedostępne: %s", name, exc)
                    errors.append(exc)
                    continue
                succeeded += 1
                log.debug("Źródło „%s” (%s): %d terminów", name, fetcher.name, len(found))
                results.extend(found)

            if succeeded == 0:
                # preferujemy błędy, przy których warto spróbować Playwrighta
                raise next((e for e in errors if isinstance(e, (BlockedError, StructureError))), errors[0])
            performances = merge_performances(results)
            if self.config.verify_seats:
                self._verify_seats(fetcher, performances)
            return performances
        finally:
            fetcher.close()

    def _verify_seats(self, fetcher: Fetcher, performances: List[Performance]) -> None:
        """Sprawdza w systemie sprzedaży, czy "dostępne" terminy mają naprawdę wolne miejsca."""
        for p in performances:
            if p.status is not TicketStatus.AVAILABLE or not is_ticket_url(p.ticket_url):
                continue
            self._pause()
            try:
                repertoire_id = parse_repertoire_id(fetcher.get(p.ticket_url))
                api_url = f"{urljoin(p.ticket_url, FOR_SALE_PATH)}?id={repertoire_id}"
                seats = count_free_seats(json.loads(fetcher.get_api(api_url)))
            except (ScraperError, ValueError) as exc:
                # w razie wątpliwości lepiej powiadomić niż przegapić bilety
                log.warning("Nie udało się sprawdzić wolnych miejsc dla %s (%s) – zostawiam status 'dostępne'", p.key, exc)
                continue
            p.free_seats = seats
            if seats == 0:
                log.info(
                    "%s: strona teatru pokazuje „%s”, ale w systemie sprzedaży nie ma wolnych miejsc",
                    p.key,
                    p.info or "Kup bilet",
                )
                p.status = TicketStatus.SOLD_OUT
                p.info = "Brak wolnych miejsc w systemie sprzedaży"

    def _pause(self) -> None:
        time.sleep(random.uniform(*self.pause_range))

    def _from_show_page(self, fetcher: Fetcher) -> List[Performance]:
        url = self.config.show_url
        html = fetcher.get(url)
        return parse_show_page(html, self.config.show_title, url, now_local().date())

    def _from_repertoire(self, fetcher: Fetcher) -> List[Performance]:
        url = self.config.repertoire_url
        title = self.config.show_title
        html = fetcher.get(url)
        if "class=\"block\"" not in html and "listUrl" not in html:
            raise StructureError("Strona repertuaru nie zawiera oczekiwanych elementów (div.block / listUrl)")

        performances = parse_repertoire_html(html, title, url)
        ajax_path, months, event_ids = parse_repertoire_meta(html, title)
        if not months:
            log.warning("Repertuar: nie znaleziono listy miesięcy – sprawdzam tylko bieżącą stronę")
            return performances

        if event_ids:
            filters: List[Optional[str]] = list(event_ids)
        else:
            log.info("Repertuar: brak ID spektaklu w filtrach – pobieram pełne miesiące (więcej danych)")
            filters = [None]

        ajax_url = urljoin(url, ajax_path)
        for month in months:
            for event_id in filters:
                self._pause()
                try:
                    body = fetcher.post_form(ajax_url, ajax_payload(event_id, month))
                    template = json.loads(body).get("template")
                    if not isinstance(template, str):
                        raise StructureError("odpowiedź AJAX nie zawiera pola 'template'")
                except (ScraperError, ValueError, AttributeError) as exc:
                    log.warning("Repertuar: nie udało się pobrać miesiąca %s: %s", month, exc)
                    continue
                performances.extend(parse_repertoire_html(template, title, url))
        return performances
