# Monitor biletów – „Kraków narodowej sztuce, czyli tryumf miernoty”

Skrypt co ~10 minut sprawdza stronę Teatru im. J. Słowackiego w Krakowie. Gdy na
którykolwiek termin spektaklu pojawią się bilety, wysyła powiadomienie z datą,
godziną i bezpośrednim linkiem do zakupu (`bilety.teatrwkrakowie.pl/kup-bilet/...`).

## Jak to działa

Strona teatru jest renderowana po stronie serwera, więc wystarcza `requests` +
`BeautifulSoup`. Monitor korzysta z dwóch źródeł i łączy wyniki:

1. **Strona spektaklu** (`/spektakl/krakow-narodowej-sztuce-czyli-tryumf-miernoty`) –
   sekcja „Najbliższe terminy” ze wszystkimi nadchodzącymi datami.
2. **Repertuar** (`/repertuar`) – bieżący miesiąc z HTML oraz kolejne miesiące
   z endpointu `/ajax/pl/repertoireList`, którego używa sama strona. Zapytania są
   filtrowane po ID spektaklu, więc każde ma tylko kilka KB.

Status terminu ustalany jest na podstawie przycisku biletów:

| Na stronie | Status |
|---|---|
| aktywny link `bilety.teatrwkrakowie.pl/kup-bilet/...` (także „Ostatnie miejsca”) | `available` → powiadomienie |
| `btn-disabled` / „Wyprzedane” / „Brak biletów” | `sold_out` |
| inne | `unknown` (nie zmienia stanu powiadomień) |

**Weryfikacja w systemie sprzedaży** (`VERIFY_SEATS=true`, domyślnie). Strona teatru
potrafi pokazywać „Ostatnie miejsca” i aktywny przycisk, choć w systemie biletowym
nie ma już nic do kupienia. Dlatego dla każdego terminu `available` monitor otwiera
stronę `/kup-bilet/...`, odczytuje `currentRepertoireId` i pobiera mapę sali
z `/sbLocationService/forSale.json?id=<id>`. Miejsce można kupić tylko wtedy, gdy ma
pole `sale`. Przy 0 wolnych miejscach termin dostaje status `sold_out`, a powiadomienie
zawiera liczbę wolnych miejsc. Jeśli weryfikacja się nie powiedzie, status zostaje
`available` (lepsze zbędne powiadomienie niż przegapione bilety).

Jeśli serwer zacznie blokować zwykłe zapytania (403/429) albo zmieni się struktura
HTML, a zainstalowany jest Playwright, monitor sam ponowi sprawdzenie w headless
Chromium (`USE_PLAYWRIGHT=auto`).

**Brak spamu.** W `state.json` zapisywany jest status każdego terminu i czas wysłania
powiadomienia. O tym samym terminie dostaniesz kolejną wiadomość tylko wtedy, gdy
w międzyczasie znów był „wyprzedany”. Jeśli wysyłka się nie uda, monitor ponowi ją
przy następnym sprawdzeniu.

**Awarie.** Pojedynczy błąd (brak internetu, 5xx, timeout) jest logowany, a pętla
działa dalej. Zapytania HTTP są ponawiane z wykładniczym odstępem. Po
`ALERT_AFTER_FAILURES` kolejnych nieudanych sprawdzeniach (domyślnie 6, czyli ok. 1 h)
dostaniesz jednorazowy alert, a po powrocie do działania wiadomość „znów działa”.

## Struktura projektu

```
teatr/
├── ticket_monitor/
│   ├── __main__.py      # CLI: python -m ticket_monitor [--once] [--test-notification] [-v]
│   ├── app.py           # pętla, pojedyncze sprawdzenie, logowanie
│   ├── config.py        # konfiguracja z .env
│   ├── fetchers.py      # HTTP (requests + retry) i Playwright (fallback)
│   ├── scraper.py       # parsowanie strony spektaklu i repertuaru
│   ├── models.py        # Performance, TicketStatus, scalanie wyników
│   ├── state.py         # state.json (atomowy zapis)
│   ├── messages.py      # treść powiadomień
│   ├── notifiers.py     # Telegram, Discord, e-mail, pulpit
│   └── errors.py
├── tests/               # pytest
├── .github/workflows/monitor.yml
├── requirements.txt               # requests, beautifulsoup4, python-dotenv
├── requirements-playwright.txt    # opcjonalnie
├── requirements-dev.txt           # pytest
└── .env.example
```

## 1. Instalacja (Python 3.9+)

```bash
cd teatr
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# opcjonalnie – fallback przez przeglądarkę:
pip install -r requirements-playwright.txt && playwright install chromium

cp .env.example .env
```

## 2. Konfiguracja powiadomień

W `.env` ustaw `NOTIFY_CHANNELS`: jeden lub kilka kanałów po przecinku, np.
`telegram,desktop`.

### Telegram (zalecany: działa na telefonie i w GitHub Actions)
1. W Telegramie napisz do **@BotFather**, wyślij `/newbot` i skopiuj token do
   `TELEGRAM_BOT_TOKEN`.
2. Napisz cokolwiek do swojego nowego bota (inaczej bot nie może do Ciebie pisać).
3. Otwórz `https://api.telegram.org/bot<TOKEN>/getUpdates` i skopiuj wartość
   `"chat":{"id": ...}` do `TELEGRAM_CHAT_ID`.

### Discord
Ustawienia kanału → Integracje → Webhooki → Nowy webhook → Kopiuj URL →
`DISCORD_WEBHOOK_URL`.

### E-mail (SMTP)
Dla Gmaila: `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_SECURITY=starttls`,
`SMTP_USER` = Twój adres, `SMTP_PASSWORD` = **hasło aplikacji** (Konto Google →
Bezpieczeństwo → Weryfikacja dwuetapowa → Hasła aplikacji), `SMTP_TO` = odbiorcy
po przecinku (puste = wysyłka na własny adres).

### Powiadomienie na pulpicie
`NOTIFY_CHANNELS=desktop`: na macOS przez `osascript`, na Linuksie przez
`notify-send`, na Windows wymaga `pip install plyer`. Działa tylko lokalnie.

Sprawdź konfigurację:

```bash
python -m ticket_monitor --test-notification
```

## 3. Uruchomienie lokalne

```bash
python -m ticket_monitor --once -v   # jedno sprawdzenie ze szczegółowym logiem
python -m ticket_monitor             # praca ciągła: co 10 min ± 30 s (Ctrl+C kończy)
```

Logi trafiają na konsolę i do `monitor.log` (rotacja co 1 MB, 3 kopie).

Praca w tle:

```bash
# najprościej
nohup .venv/bin/python -m ticket_monitor > /dev/null 2>&1 &

# albo cron (np. co 10 minut, jedno sprawdzenie na przebieg)
*/10 * * * * cd /ścieżka/do/teatr && .venv/bin/python -m ticket_monitor --once >/dev/null 2>&1
```

Na serwerze z Linuksem możesz użyć usługi systemd z
`ExecStart=/ścieżka/do/teatr/.venv/bin/python -m ticket_monitor`, `WorkingDirectory=`
ustawionym na katalog projektu i `Restart=always`.

## 4. GitHub Actions (za darmo, 24/7)

Workflow `.github/workflows/monitor.yml` uruchamia `--once` co 10 minut.
`state.json` jest przenoszony między przebiegami przez cache Actions, więc w repo
nie powstają commity.

1. Utwórz repozytorium na GitHubie i wypchnij projekt (`.env` jest w `.gitignore`).
2. **Settings → Secrets and variables → Actions → Secrets:** dodaj
   `TELEGRAM_BOT_TOKEN` i `TELEGRAM_CHAT_ID` (lub `DISCORD_WEBHOOK_URL` / `SMTP_*`).
3. Jeśli nie używasz Telegrama: **Variables** → `NOTIFY_CHANNELS`, np. `discord`.
4. **Actions → Monitor biletów → Run workflow**, żeby sprawdzić pierwszy przebieg.

Ograniczenia GitHub Actions:
- **Minuty:** w repozytorium **publicznym** Actions są bez limitu. W **prywatnym**
  darmowy limit to 2000 min/mies., a każdy przebieg liczy się jako ≥1 min:
  co 10 min daje to ~4300 min/mies. Dla repozytorium prywatnego ustaw cron
  `*/30 * * * *`. Sekrety i stan nie są widoczne publicznie także w publicznym repo.
- Harmonogram bywa opóźniony o kilka–kilkanaście minut.
- W repozytorium publicznym GitHub wyłącza zaplanowane workflowy po 60 dniach bez
  aktywności w repo. Dostaniesz maila, a włączysz je jednym kliknięciem.

## Testy

```bash
pip install -r requirements-dev.txt
pytest -q
```

## Wszystkie ustawienia (`.env`)

| Zmienna | Domyślnie | Opis |
|---|---|---|
| `SHOW_TITLE` | Kraków narodowej sztuce, czyli tryumf miernoty | porównywany bez wielkości liter, polskich znaków, spacji i przecinków |
| `SHOW_URL` / `REPERTOIRE_URL` | adresy teatru | `none` wyłącza źródło |
| `CHECK_INTERVAL_MINUTES` / `JITTER_SECONDS` | 10 / 30 | odstęp między sprawdzeniami |
| `REQUEST_TIMEOUT` | 20 | timeout zapytania (s) |
| `USE_PLAYWRIGHT` | auto | `auto` / `never` / `always` |
| `STATE_FILE` / `LOG_FILE` / `LOG_LEVEL` | state.json / monitor.log / INFO | ścieżki względne liczone od katalogu projektu |
| `ALERT_AFTER_FAILURES` | 6 | alert o awarii po N kolejnych błędach (0 = wyłączony) |
| `NOTIFY_CHANNELS` | telegram | `telegram`, `discord`, `email`, `desktop`, `none` |
