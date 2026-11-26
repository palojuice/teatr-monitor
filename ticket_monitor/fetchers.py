"""Pobieranie stron: zwykłe HTTP (requests) lub przeglądarka headless (Playwright)."""
from __future__ import annotations

import importlib.util
import logging
from typing import Dict, Protocol
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .errors import BlockedError, FetchError

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.6",
}
AJAX_HEADERS = {
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}


def playwright_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def _check_status(status: int, url: str) -> None:
    if status in (401, 403):
        raise BlockedError(f"HTTP {status} – serwer odmówił dostępu do {url} (możliwa blokada botów)")
    if status == 429:
        raise BlockedError(f"HTTP 429 – zbyt wiele zapytań do {url}, serwer prosi o zwolnienie tempa")
    if status >= 500:
        raise FetchError(f"HTTP {status} – błąd serwera teatru ({url})")
    if status >= 400:
        raise FetchError(f"HTTP {status} dla {url} (czy adres jest nadal aktualny?)")


class HttpFetcher:
    """requests + automatyczne ponawianie (połączenie, 429, 5xx) z wykładniczym odstępem."""

    name = "http"

    def __init__(self, timeout: float = 20):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(BASE_HEADERS)
        retry = Retry(
            total=3,
            connect=3,
            read=2,
            status=3,
            backoff_factor=2,  # 0s, 4s, 8s...
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    def get(self, url: str) -> str:
        return self._request("GET", url)

    def get_api(self, url: str) -> str:
        """GET endpointu zwracającego JSON (bez renderowania strony)."""
        return self._request("GET", url, headers=AJAX_HEADERS)

    def post_form(self, url: str, data: Dict[str, str]) -> str:
        return self._request("POST", url, data=data, headers=AJAX_HEADERS)

    def _request(self, method: str, url: str, **kwargs) -> str:
        host = urlparse(url).hostname
        try:
            resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.Timeout:
            raise FetchError(f"Przekroczono limit czasu ({self.timeout:.0f}s) przy pobieraniu {url}") from None
        except requests.ConnectionError as exc:
            raise FetchError(
                f"Brak połączenia z {host} – sprawdź internet/DNS ({exc.__class__.__name__})"
            ) from None
        except requests.RequestException as exc:
            raise FetchError(f"Błąd zapytania {method} {url}: {exc}") from None
        _check_status(resp.status_code, url)
        if "charset" not in resp.headers.get("Content-Type", "").lower():
            resp.encoding = "utf-8"
        log.debug("%s %s -> %s (%d B)", method, url, resp.status_code, len(resp.content))
        return resp.text

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "HttpFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class PlaywrightFetcher:
    """Headless Chromium – używany, gdy strona wymaga JavaScriptu lub blokuje zwykłe zapytania."""

    name = "playwright"

    def __init__(self, timeout: float = 30):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise FetchError(
                "Playwright nie jest zainstalowany: pip install -r requirements-playwright.txt "
                "&& playwright install chromium"
            ) from None
        self.timeout_ms = int(timeout * 1000)
        self._pw = None
        self._browser = None
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(
                user_agent=USER_AGENT, locale="pl-PL", extra_http_headers={"Accept-Language": "pl-PL,pl;q=0.9"}
            )
            self._page = self._context.new_page()
        except Exception as exc:
            self.close()
            raise FetchError(f"Nie udało się uruchomić przeglądarki Playwright: {exc}") from None

    def get(self, url: str) -> str:
        from playwright.sync_api import Error as PlaywrightError

        try:
            resp = self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            try:  # daj stronie chwilę na ewentualne doładowanie treści przez JS
                self._page.wait_for_load_state("networkidle", timeout=10_000)
            except PlaywrightError:
                pass
        except PlaywrightError as exc:
            raise FetchError(f"Playwright: nie udało się otworzyć {url}: {exc}") from None
        if resp is not None:
            _check_status(resp.status, url)
        return self._page.content()

    def get_api(self, url: str) -> str:
        from playwright.sync_api import Error as PlaywrightError

        try:
            resp = self._context.request.get(url, headers=AJAX_HEADERS, timeout=self.timeout_ms)
        except PlaywrightError as exc:
            raise FetchError(f"Playwright: błąd zapytania GET {url}: {exc}") from None
        _check_status(resp.status, url)
        return resp.text()

    def post_form(self, url: str, data: Dict[str, str]) -> str:
        from playwright.sync_api import Error as PlaywrightError

        try:
            resp = self._context.request.post(url, form=data, headers=AJAX_HEADERS, timeout=self.timeout_ms)
        except PlaywrightError as exc:
            raise FetchError(f"Playwright: błąd zapytania POST {url}: {exc}") from None
        _check_status(resp.status, url)
        return resp.text()

    def close(self) -> None:
        for closer in (getattr(self._browser, "close", None), getattr(self._pw, "stop", None)):
            if closer:
                try:
                    closer()
                except Exception:  # sprzątanie – ignorujemy błędy
                    pass
        self._browser = self._pw = None

    def __enter__(self) -> "PlaywrightFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Fetcher(Protocol):
    """Wspólny interfejs HttpFetcher / PlaywrightFetcher."""

    name: str

    def get(self, url: str) -> str: ...

    def get_api(self, url: str) -> str: ...

    def post_form(self, url: str, data: Dict[str, str]) -> str: ...

    def close(self) -> None: ...
