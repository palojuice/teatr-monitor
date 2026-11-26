from datetime import date

import pytest

from ticket_monitor.errors import StructureError
from ticket_monitor.models import Performance, TicketStatus, merge_performances, normalize_text
from ticket_monitor.scraper import (
    classify_tickets,
    parse_repertoire_html,
    parse_repertoire_meta,
    parse_show_page,
)
from bs4 import BeautifulSoup

TITLE = "Kraków narodowej sztuce, czyli tryumf miernoty"
BASE = "https://teatrwkrakowie.pl/repertuar"

SOLD_OUT_BTN = '<div class="btn-info"><div>Wyprzedane</div></div><div href="" target="_blank" class="btn btn-disabled">Bilet do teatru</div>'
AVAILABLE_BTN = (
    '<div class="btn-info"><div>Ostatnie miejsca</div></div>'
    '<a href="https://bilety.teatrwkrakowie.pl/kup-bilet/krakow-2027-01-27-18-00" target="_blank" class="btn btn-tickets ">Bilet do teatru</a>'
)


def _date_item(month, day, hour, tickets):
    return f"""
    <div class="date" data-month="{month}">
      <span class="item date-month"><span>{month}</span></span>
      <div class="date-item-wrap tickets-trigger">
        <span class="item date-label">czw</span>
        <span class="item date-number">{day}</span>
        <span class="item time"> {hour} </span>
      </div>
      <div class="tickets-dropdown">{tickets}</div>
    </div>"""


def show_page(*items):
    return f"""<html><head><title>{TITLE} - Teatr</title></head><body>
    <h1>Kraków narodowej sztuce, czyli tryumf miernoty</h1>
    <div class="calendar"><div class="calendar-inner"><div class="dates-wrap more-events tickets">
    {''.join(items)}
    </div></div></div></body></html>"""


def block(day_iso, hour, tickets, title=TITLE, instance="8935"):
    return f"""
    <div class="block" id="Krakw-narodowej-sztuce-czyli-tryumf-miernoty-{day_iso}">
      <div class="column column-content"><div class="column-wrap">
        <div class="column column-time"><p class="time repertoire-date-tab active" data-instance="{instance}">{hour}</p></div>
        <h2 class="upper h3"><a class="underline reversed" href="/spektakl/x" data-urlclick="1075">{title}</a></h2>
      </div>
      <div class="flex-wrap"><div class="tickets"><div data-instance-tickets="{instance}"><div>{tickets}</div></div></div></div>
      </div>
    </div>"""


def test_normalize_text_ignores_case_diacritics_and_punctuation():
    assert normalize_text("KRAKÓW  narodowej sztuce czyli Tryumf-miernoty!") == normalize_text(TITLE)
    assert normalize_text("Łódź") == "lodz"


@pytest.mark.parametrize(
    "html, expected_status, expected_url",
    [
        (SOLD_OUT_BTN, TicketStatus.SOLD_OUT, None),
        (AVAILABLE_BTN, TicketStatus.AVAILABLE, "https://bilety.teatrwkrakowie.pl/kup-bilet/krakow-2027-01-27-18-00"),
        ('<a href="#" class="btn btn-tickets pointer-none">Wyprzedane</a>', TicketStatus.SOLD_OUT, None),
        ('<div class="btn">Brak biletów</div>', TicketStatus.SOLD_OUT, None),
        ('<a href="/repertuar/x" class="btn btn-tickets">Bilety</a>', TicketStatus.UNKNOWN, None),
        ('<a href="https://bilety.cogiteon.pl/rez" class="btn btn-tickets">Bilet</a>', TicketStatus.AVAILABLE, "https://bilety.cogiteon.pl/rez"),
    ],
)
def test_classify_tickets(html, expected_status, expected_url):
    container = BeautifulSoup(f"<div>{html}</div>", "html.parser").div
    status, url, _info = classify_tickets(container, BASE)
    assert status is expected_status
    assert url == expected_url


def test_parse_show_page_infers_year_and_status():
    html = show_page(
        _date_item("listopad", "26", "19:00", SOLD_OUT_BTN),
        _date_item("styczeń", "27", "18:00", AVAILABLE_BTN),
    )
    perfs = parse_show_page(html, TITLE, "https://teatrwkrakowie.pl/spektakl/x", today=date(2026, 11, 26))
    assert [(p.key, p.status) for p in perfs] == [
        ("2026-11-26 19:00", TicketStatus.SOLD_OUT),
        ("2027-01-27 18:00", TicketStatus.AVAILABLE),
    ]
    assert perfs[1].info == "Ostatnie miejsca"


def test_parse_show_page_without_title_is_structure_error():
    with pytest.raises(StructureError):
        parse_show_page("<html><h1>Inny spektakl</h1></html>", TITLE, BASE, today=date(2026, 11, 26))


def test_parse_show_page_without_dates_returns_empty():
    assert parse_show_page(f"<html><h1>{TITLE}</h1></html>", TITLE, BASE, today=date(2026, 11, 26)) == []


def test_parse_repertoire_filters_by_title_and_reads_instance_tickets():
    html = (
        block("2026-11-26", "19:00", SOLD_OUT_BTN)
        + block("2026-11-27", "19:00", AVAILABLE_BTN, instance="9000")
        + block("2026-11-27", "11:00", AVAILABLE_BTN, title="Układ scalony", instance="9001")
    )
    perfs = parse_repertoire_html(html, TITLE, BASE)
    assert [(p.key, p.status) for p in perfs] == [
        ("2026-11-26 19:00", TicketStatus.SOLD_OUT),
        ("2026-11-27 19:00", TicketStatus.AVAILABLE),
    ]


def test_parse_repertoire_meta():
    html = f"""
    <div class="month-picker"><a data-date="2026-11-26">Listopad</a><a data-date="2026-12-01">Grudzień</a></div>
    <select id="mobile-spectacles-select"><option data-value="all">Wszystko</option>
      <option data-value="1075">{TITLE}</option><option data-value="1">Dziady</option></select>
    <input type="hidden" class="listUrl" value="/ajax/pl/repertoireList" />"""
    ajax, months, ids = parse_repertoire_meta(html, TITLE)
    assert ajax == "/ajax/pl/repertoireList"
    assert months == ["2026-11-26", "2026-12-01"]
    assert ids == ["1075"]


def test_merge_prefers_available_and_ticket_url():
    d = date(2027, 1, 27)
    merged = merge_performances(
        [
            Performance(d, "18:00", TicketStatus.SOLD_OUT, None, "Wyprzedane", {"spektakl"}),
            Performance(d, "18:00", TicketStatus.AVAILABLE, "https://bilety.teatrwkrakowie.pl/kup-bilet/a", None, {"repertuar"}),
        ]
    )
    assert len(merged) == 1
    assert merged[0].status is TicketStatus.AVAILABLE
    assert merged[0].ticket_url.endswith("/kup-bilet/a")
    assert merged[0].sources == {"spektakl", "repertuar"}
