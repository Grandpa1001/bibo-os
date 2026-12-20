# Moduły dodatkowe

Dodatki, które można podpiąć do Bibo albo nie: agent Hermes, telewizor, położenie domu i kolejne
integracje. Bibo działa bez nich; reszta repozytorium (`firmware/`, `relay/`, `tools/`) to sam
system, taki sam dla każdego.

Docelowo ustawienia modułów trafią do osobnego portalu z logowaniem na konto: tam się je dodaje,
a przekaźnik je stamtąd czyta. Na razie leżą tutaj jako wzory i narzędzia, a wartości są w `.env`
przekaźnika (`relay/.env`).

W kodzie przekaźnika ustawienia modułów czyta jedno miejsce: `load_account()` w
`relay/bibo_relay/config.py`, które składa `Account` (dom, Hermes, telewizor). Reszta kodu sięga po
nie przez `settings.account`. Portal podmieni tylko `load_account()`.

**Zasada:** w gicie są tylko wzory, opisy i skrypty bez adresów. Klucze, tokeny, adresy IP i MAC
trafiają do `.env` albo do katalogów `local/`, które git pomija.

## Hermes (`hermes/`)

Agent w tle, zwykle w Dockerze na tym samym serwerze co przekaźnik. `<dane Hermesa>` to katalog
danych jego kontenera.

| Plik | W Hermesie | Co |
| --- | --- | --- |
| `SOUL.md` | `<dane Hermesa>/SOUL.md` | charakter Bibo, którym Hermes odpowiada |
| `config-mcp.yaml` | fragment `<dane Hermesa>/config.yaml` | serwer MCP przekaźnika: tylko `bibo_notify` i `bibo_profile_brief` |
| `skills/bibo-voice-assistant-backend/SKILL.md` | `<dane Hermesa>/skills/productivity/…` | jak Hermes obsługuje zadania Bibo: research, pytania o pamięć, przebieg pamięci po rozmowie |

Skill poprawia też sam Hermes (curator), więc wersja na serwerze może być nowsza. Przed zmianą tutaj
ściągnij ją z serwera. Po zmianie: skopiuj plik na serwer i zrestartuj kontener Hermesa.

Ustawienia w `.env` przekaźnika: `HERMES_URL`, `HERMES_API_KEY`, `BIBO_MCP_HOST`, `BIBO_MCP_PORT`,
`BIBO_MCP_TOKEN` (ten sam token w `.env` Hermesa).
W `.env` Hermesa także `TZ=Europe/Warsaw` (ta sama strefa co `BIBO_TZ`), żeby briefingi
i obserwacje odpalały się o polskiej godzinie; po zmianie `docker compose up -d`.

## Telewizor (`tv/`)

Telewizor LG w domowej sieci, sterowany przez SSAP. Stick tuneluje połączenie, a filmy na YouTube
idą przez Lounge API.

| Plik | Co |
| --- | --- |
| `tv_recon.py <ip>` | parowanie z telewizorem (pytanie na ekranie) i zrzut tego, co umie; klucz i zrzut lądują w `local/` |
| `dial_find.py <ip>` | bieżący adres DIAL (porty UPnP zmieniają się po restarcie), potrzebny do `bibo-yt screen` |
| `local/` | poza gitem: klucz, zrzut aplikacji, skrypty z rozpoznania z wpisanymi adresami |

Uruchamiaj z sieci domowej, np. `uv run --with websockets modules/tv/tv_recon.py <ip>`.

Ustawienia w `.env` przekaźnika: `BIBO_TV_HOST`, `BIBO_TV_MAC` (MAC interfejsu, którym telewizor
stoi w sieci), `BIBO_TV_KEY`, `BIBO_TV_VOLUME_MAX`, `BIBO_TV_YT_SCREEN_ID`. Stick dostaje adres
i MAC telewizora przez USB: `bibo-config {"tv": "<ip>", "tv_mac": "<mac>"}`.

## Dom

Położenie domu do pytań „u mnie”: `BIBO_HOME_NAME`, `BIBO_HOME_LAT` i `BIBO_HOME_LON` w `.env`
przekaźnika.
