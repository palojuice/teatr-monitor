"""Wyjątki używane w aplikacji."""


class MonitorError(Exception):
    """Bazowy wyjątek aplikacji."""


class ConfigError(MonitorError):
    """Błędna lub niepełna konfiguracja (.env)."""


class ScraperError(MonitorError):
    """Nie udało się pobrać lub odczytać danych ze strony teatru."""


class FetchError(ScraperError):
    """Błąd sieci / HTTP (brak internetu, timeout, 5xx...)."""


class BlockedError(FetchError):
    """Serwer odmówił dostępu (401/403/429) – możliwa blokada botów."""


class StructureError(ScraperError):
    """Strona nie ma oczekiwanej struktury HTML (prawdopodobnie zmieniła się)."""


class NotificationError(MonitorError):
    """Nie udało się wysłać powiadomienia."""
