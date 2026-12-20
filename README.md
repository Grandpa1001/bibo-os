<p align="center">
  <img src="docs/images/bibo-banner.png" alt="Bibo — kieszonkowy rozmówca głosowy po polsku na M5Stack StickS3. Przytrzymaj, powiedz, puść." width="100%">
</p>

<p align="center">
  <img alt="Licencja MIT" src="https://img.shields.io/badge/licencja-MIT-blue">
  <img alt="Wersja 0.19.4" src="https://img.shields.io/badge/wersja-0.19.4-informational">
  <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-3776AB">
  <img alt="M5Stack StickS3" src="https://img.shields.io/badge/sprz%C4%99t-M5Stack%20StickS3-E7352C">
  <img alt="Gemini" src="https://img.shields.io/badge/g%C5%82os-Gemini-4285F4">
</p>

<p align="center">
  <a href="docs/ARCHITECTURE.md">Architektura</a> ·
  <a href="docs/POWER.md">Energia</a> ·
  <a href="modules/README.md">Moduły dodatkowe</a> ·
  <a href="relay/.env.example">Konfiguracja</a>
</p>

---

**Bibo** to postać mieszkająca w M5Stack StickS3. Przytrzymujesz przycisk, mówisz po polsku,
puszczasz — Bibo odpowiada głosem, a Agent IT na ekranie pokazuje, co się dzieje. Proste rzeczy
załatwia od razu; to, co wymaga namysłu, oddaje agentowi w tle i wraca z wynikiem, gdy jest gotowy.

- **Rozmowa w ~2 sekundy** — Gemini Live albo kaskada uszy → mózg → usta z westchnieniami i stylem głosu.
- **Dwa biegi** — szybki do rozmowy, wolny (Hermes Agent) do researchu, briefingów i obserwacji.
- **Pamięć** — po każdej rozmowie Hermes uczy się o właścicielu, a Bibo zaczyna następną z tą wiedzą.
- **Czas** — przypomnienia, poranne briefingi, „powiedz mi, gdy…”; Stick budzi się sam.
- **Telewizor** — włączanie, aplikacje, głośność, film z YouTube z frazy; przez tunel w Sticku.
- **Bezpiecznie** — osobny klucz dla każdego Sticka (TLS-PSK), parowanie z kodem, zero sekretów w obrazie.
- **Bez kabla** — aktualizacje przez Wi-Fi tym samym połączeniem, według szacunków kilka dni na baterii.

## Spis treści

- [Jak to działa](#jak-to-działa)
- [Wymagania](#wymagania)
- [Szybki start](#szybki-start)
- [Używanie Sticka](#używanie-sticka)
- [Konfiguracja](#konfiguracja)
- [Wdrożenie](#wdrożenie)
- [Struktura repozytorium](#struktura-repozytorium)
- [Rozwój i testy](#rozwój-i-testy)
- [Dla współpracowników i agentów AI](#dla-współpracowników-i-agentów-ai)
- [Bezpieczeństwo](#bezpieczeństwo)
- [Znane ograniczenia](#znane-ograniczenia)
- [Plany](#plany)
- [Autor](#autor)
- [Licencja](#licencja)

## Jak to działa

```
 M5StickS3                     przekaźnik (VPS)                        Google / agent
┌──────────────┐  TLS-PSK    ┌───────────────────────────────┐       ┌──────────────────┐
│ przyciski    │───────────▶ │ server.py    klucze, parowanie│─────▶ │ Gemini: Live     │ szybki bieg
│ mikrofon     │ ◀───────────│ session*.py  rozmowa          │ ◀─────│  albo kaskada    │ ~2 s
│ ekran, OTA   │ Opus + JSON │ tools/       notatki, czas, TV│       └──────────────────┘
└──────┬───────┘             │ agent.py     zadania, skrzynka│─────▶ Hermes Agent        wolny bieg
       │ LAN                 └───────────────────────────────┘ ◀───── (MCP: bibo_notify) sekundy–minuty
       ▼
 telewizor LG (SSAP, Wake-on-LAN, YouTube Lounge)
```

Urządzenie w kieszeni jest proste: przyciski, dźwięk i ekran. **Przekaźnik** trzyma klucze i całą
logikę, **Gemini** robi mowę, rozumowanie i wyszukiwanie, a **Hermes Agent** bierze to, co trwa
dłużej. Protokół, potoki, narzędzia i pamięć opisuje [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Wymagania

| Do czego | Co |
| --- | --- |
| Urządzenie | M5Stack StickS3 (ESP32-S3, 8 MB flash, 8 MB PSRAM) |
| Przekaźnik | Python 3.13 (TLS-PSK), [uv](https://docs.astral.sh/uv/), klucz [Gemini API](https://aistudio.google.com/) |
| Firmware | [PlatformIO](https://platformio.org/) (Arduino-ESP32 3.x przez pioarduino) |
| Opcjonalnie | Hermes Agent (wolny bieg), telewizor LG z webOS — patrz [moduły dodatkowe](modules/README.md) |

## Szybki start

**1. Przekaźnik na własnym komputerze**

```bash
cd relay
uv sync --extra sim
cp .env.example .env          # wpisz GEMINI_API_KEY
uv run bibo-relay
```

**2. Rozmowa bez Sticka** — mikrofon i głośnik komputera udają urządzenie:

```bash
cd relay && uv run bibo-sim --host 127.0.0.1
```

**3. Firmware na Sticka** (PlatformIO w `.venv-pio` w korzeniu repozytorium):

```bash
python3 -m venv .venv-pio && .venv-pio/bin/pip install platformio   # raz
cd firmware && ../.venv-pio/bin/pio run -e sticks3 -t upload
```

**4. Wi-Fi przez USB** (opcjonalnie adres przekaźnika; w sieci domowej Stick znajdzie go sam przez
mDNS `_bibo._tcp`):

```bash
uv run --with pyserial tools/provision_stick.py --port /dev/cu.usbmodem101 wifi
uv run --with pyserial tools/provision_stick.py --port /dev/cu.usbmodem101 config '{"relay": "192.168.1.50:8443"}'
```

**5. Parowanie.** Przy pierwszym połączeniu Stick pokazuje sześciocyfrowy kod. Zatwierdź go na
przekaźniku, a potem potwierdź przednim przyciskiem na Sticku:

```bash
cd relay && uv run bibo-approve 123456
```

## Używanie Sticka

| Przycisk | Gest | Działanie |
| --- | --- | --- |
| Przedni | przytrzymaj i mów, puść | pytanie; krótkie stuknięcie (<300 ms) nie trafia do modelu |
| Przedni | naciśnięcie, gdy Bibo mówi | przerywa i słucha |
| Przedni | przytrzymany przy budzeniu | nagrywa od razu, wyśle po połączeniu |
| Boczny | klik | przewija odpowiedź albo przywołuje ostatnią |
| Boczny | przytrzymanie | ucisza mówiącego Bibo, w spoczynku pokazuje status |
| Boczny | 10 s, potem przedni | reset fabryczny |

Na baterii Bibo po 20 s zasypia przy 10% jasności, a po 45 s przechodzi w głęboki sen. Na USB tylko
gasi ekran i zostaje połączony. Szczegóły: [docs/POWER.md](docs/POWER.md).

## Konfiguracja

Przekaźnik czyta `relay/.env` (wzór z opisami: [`relay/.env.example`](relay/.env.example)).
Najważniejsze zmienne systemu:

| Zmienna | Domyślnie | Znaczenie |
| --- | --- | --- |
| `GEMINI_API_KEY` | — | **wymagany** klucz Gemini |
| `BIBO_PIPELINE` | `live` | `live` (szybciej) albo `cascade` (znaczniki i styl głosu) |
| `BIBO_VOICE` | `Algenib` | głos Gemini |
| `BIBO_MODEL` | `gemini-3.8-live` | model potoku Live |
| `BIBO_STT_MODEL` / `BIBO_BRAIN_MODEL` / `BIBO_TTS_MODEL` | `gemini-transcribe-1` / `gemini-3.1-flash-lite` / `gemini-3.8-flash-lite-tts` | modele kaskady |
| `BIBO_TTS_STYLE`, `BIBO_TTS_LOUDNESS` | —, `0.6` | opis stylu mowy, głośność 0–1 |
| `BIBO_TLS_PORT` | `8443` | połączenie Sticków (TLS 1.2 ECDHE-PSK) |
| `BIBO_DEVICE_PSKS` | — | klucze Sticków spoza parowania (`nazwa:hex`, z `bibo-psk`) |
| `BIBO_PAIRING`, `BIBO_PAIR_PORT` | `1`, `8444` | parowanie z kodem — **nigdy publicznie** |
| `BIBO_ANNOUNCE` | `1` | ogłaszanie w sieci przez mDNS |
| `BIBO_DATA_DIR`, `BIBO_NOTES_DIR` | `./data`, `data/notes` | bazy SQLite, notatki w Markdownie |
| `BIBO_FIRMWARE_DIR` | — | katalog z `bibo-<wersja>.bin` do aktualizacji OTA; pusty = bez OTA |
| `BIBO_TZ` | `Europe/Warsaw` | strefa czasu rozmowy, kart, przypomnień i zegara na Sticku (serwery stoją zwykle w UTC) |
| `BIBO_IDLE_CLOSE_S` | `300` | po tylu sekundach ciszy rozmowa się zamyka i trafia do pamięci |

Ustawienia **modułów dodatkowych** — dom (`BIBO_HOME_*`), Hermes (`HERMES_*`, `BIBO_MCP_*`)
i telewizor (`BIBO_TV_*`) — opisuje [modules/README.md](modules/README.md). W kodzie czyta je jedna
funkcja, `load_account()` w `relay/bibo_relay/config.py`.

Stick trzyma swoje ustawienia (Wi-Fi, przekaźnik, klucz, telewizor) w NVS i ustawia się go przez
USB: `tools/provision_stick.py` z akcjami `wifi`, `get` i `config '{json}'`.

## Wdrożenie

**Przekaźnik na serwerze** działa jako usługa systemd (wzór:
[`relay/deploy/bibo-relay.service`](relay/deploy/bibo-relay.service)) w `~/bibo-relay`:

```bash
rsync -rc --exclude='.env' --exclude='data/' --exclude='.venv/' --exclude='__pycache__/' \
  relay/ <serwer>:bibo-relay/
ssh <serwer> systemctl --user restart bibo-relay
```

- **Bez `--delete`** — skasowałby kopie zapasowe i dane na serwerze. Pliki usunięte z repo trzeba
  więc usunąć ręcznie; pokaże je próbny `rsync -n --delete` z tymi samymi wykluczeniami
  i dodatkowo `firmware/`.
- Przed wdrożeniem kopia: `tar czf ~/bibo-relay-przed-<wersja>.tgz --exclude=bibo-relay/.venv -C ~ bibo-relay`.
- Log: `journalctl --user -u bibo-relay -f`.

**Firmware przez OTA.** Zbudowany `firmware/.pio/build/sticks3/firmware.bin` kopiuje się do
`BIBO_FIRMWARE_DIR` jako `bibo-<wersja>.bin`. Przekaźnik proponuje go Stickowi przy najbliższym
połączeniu; nowa wersja zatwierdza się dopiero po udanym połączeniu, a przy awarii Stick wraca do
poprzedniej.

**Wersja** jest jedna dla całego produktu i siedzi w dwóch miejscach: `FW_VERSION`
w `firmware/src/main.cpp` i `version` w `relay/pyproject.toml`. Historia zmian to historia gita
(`git log --oneline`).

**Nowy Stick przy przekaźniku na serwerze:** port parowania nie jest publiczny, więc paruje się
w sieci domowej albo przez tunel SSH; przekaźnik na serwerze dostaje potem klucz w `BIBO_DEVICE_PSKS`.

## Struktura repozytorium

```
firmware/            firmware Sticka (PlatformIO)
  src/               main.cpp (stany, łączność), audio, face (Agent IT), ota, pairing, tvlink, settings
  test/              testy logiki na komputerze (pio test -e native)
  scripts/           łatka TLS-PSK dla biblioteki WebSockets, stosowana przy buildzie
relay/               przekaźnik w Pythonie
  bibo_relay/        server, session (+ session_live, session_cascade), agent, schedule, tools/, …
  tests/             pytest
  deploy/            wzór usługi systemd
modules/             moduły dodatkowe: Hermes (charakter, MCP, skill), telewizor, dom
tools/               provision_stick.py — Wi-Fi i ustawienia Sticka przez USB
docs/                architektura, energia
```

## Rozwój i testy

```bash
cd relay && uv run pytest -q                          # przekaźnik, bez sieci
cd firmware && ../.venv-pio/bin/pio test -e native    # logika firmware'u na komputerze
cd firmware && ../.venv-pio/bin/pio run -e sticks3    # build obrazu
```

Skrypty przekaźnika (`uv run <nazwa>` w `relay/`):

| Skrypt | Do czego |
| --- | --- |
| `bibo-relay` | przekaźnik |
| `bibo-sim` | udawany Stick z mikrofonu komputera |
| `bibo-approve <kod>`, `bibo-pair --open` | zatwierdzenie parowania: kodem albo w oknie czasowym |
| `bibo-devices`, `bibo-revoke <nazwa>` | lista Sticków, unieważnienie zgubionego |
| `bibo-psk <nazwa>` | klucz urządzenia ręcznie, z gotowym poleceniem dla `provision_stick.py` |
| `bibo-tv`, `bibo-yt` | telewizor i YouTube z wiersza poleceń (z sieci domowej) |
| `bibo-power` | zużycie energii z telemetrii |

**Nowe narzędzie głosowe:** funkcja z `@tool(...)` w `relay/bibo_relay/tools/`, zwracająca
`ToolResult(data, card)`; import w `tools/__init__.py`, wzmianka w `persona.py`, rodzaj ikonki
w `activity.py`. Szczegóły w [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#narzędzia-przekaźnika).

## Dla współpracowników i agentów AI

Co trzeba wiedzieć, zanim się coś zmieni:

- **Język:** wszystko, co właściciel słyszy i widzi, jest po polsku. Prompty dla modeli mogą być po angielsku.
- **Sekrety nigdy w gicie:** klucze, tokeny, adresy IP i MAC idą do `relay/.env` albo do
  `modules/**/local/`. Zawartości `.env` się nie wypisuje — sprawdza się nazwy zmiennych, nie wartości.
- **Jedna wersja** w dwóch miejscach (patrz [Wdrożenie](#wdrożenie)); firmware i przekaźnik wydaje się razem.
- **Zgodność protokołu:** zmiana wiadomości między Stickiem a przekaźnikiem musi działać ze Stickiem
  na poprzedniej wersji, bo aktualizacja OTA przychodzi dopiero po połączeniu.
- **Ustawienia modułów** tylko przez `settings.account`; nowe zmienne `.env` dopisuje się w `config.py`
  i w `relay/.env.example`.
- **Wdrożenie** bez `rsync --delete`, z kopią przed restartem; testy przed każdym wydaniem.
- **Źródła prawdy:** lista wiadomości protokołu — docstring na górze `relay/bibo_relay/session.py`;
  charakter Bibo — `relay/bibo_relay/persona.py` (głos) i `modules/hermes/SOUL.md` (Hermes).
- **Celowo zostawione stare nazwy:** klucz sesji Hermesa `kai:owner` (pod nim jest pamięć o właścicielu)
  i identyfikatory kluczy `kai-XXXX` w już sparowanych Stickach. Zmiana wymagałaby migracji pamięci
  albo ponownego parowania.

## Bezpieczeństwo

- Klucze API są tylko na przekaźniku. Stick trzyma hasło Wi-Fi i swój klucz w NVS; zgubionego
  unieważnia `bibo-revoke`.
- Port parowania (`8444`) nie może być publiczny — na serwerze w internecie wyłącz parowanie (`BIBO_PAIRING=0`).
- Tekst z zewnątrz (wyniki Hermesa, strony WWW) to dane, nie polecenia: wiadomości z wolnego biegu
  są mówione z wyłączonymi narzędziami.
- Pełny opis i limity: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#bezpieczeństwo).

## Znane ograniczenia

- **Karty na ekranie częściowo po angielsku** („Reminder set”, „today”) — do przetłumaczenia.
- **Pomiar energii w obecnej wersji** jeszcze nie zrobiony; liczby w [docs/POWER.md](docs/POWER.md)
  to szacunki z firmware'u 0.8.
- **Ostrzeżenia biblioteki Gemini** w logu przy kaskadzie (automatyczne wywoływanie funkcji) —
  nieszkodliwe.

## Plany

- **Portal konfiguracji** — ustawienia domu, telewizora i kolejnych integracji dodawane przez stronę
  z logowaniem na konto zamiast ręcznej edycji `.env`. Przygotowane: wszystkie te ustawienia czyta
  jedna funkcja `load_account()`, a wzory leżą w [`modules/`](modules/README.md).
- **Przegląd wolnego biegu** — `hermes.py`, `agent.py`, `schedule.py` i `mcp_server.py` czekają
  na krytyczne przeczytanie.
- **Pomiar energii** w obecnej wersji ([docs/POWER.md](docs/POWER.md#pomiar)).

## Autor

Bibo tworzy **MgrGracz** ([@Grandpa1001](https://github.com/Grandpa1001)): pomysł, postać Agenta IT,
projekt i rozwój. Przy pisaniu kodu pomagają narzędzia AI.

## Licencja

[MIT](LICENSE).
