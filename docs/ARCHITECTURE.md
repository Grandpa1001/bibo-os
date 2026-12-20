# Architektura Bibo

> Przegląd i szybki start: [README](../README.md). Energia: [POWER.md](POWER.md).

Podział jest taki, żeby urządzenie w kieszeni zostało proste: **Stick** obsługuje przyciski, dźwięk
i ekran; **przekaźnik** trzyma klucze i całą logikę; **Gemini** robi mowę, rozumowanie i wyszukiwanie;
**Hermes Agent** bierze to, co trwa dłużej.

```
M5StickS3 (firmware/)           przekaźnik na VPS (relay/)                   Google
┌──────────────────────┐ wss:// ┌──────────────────────────────────┐  wss://   ┌──────────────┐
│ przyciski, mikrofon, │──────▶│ server.py   TLS-PSK, parowanie   │─────────▶│ Gemini Live  │
│ głośnik, Agent IT    │◀──────│ session.py  Stick ⇄ Gemini       │◀─────────│ albo kaskada │
│ głęboki sen, OTA     │TLS-PSK │ tools/      notatki, czas, TV,   │           └──────────────┘
│ tunel do telewizora  │        │             Hermes               │──▶ Hermes Agent (kontener)
└──────────┬───────────┘        └──────────────────────────────────┘
           └── LAN ──▶ telewizor LG (SSAP), budzenie Wake-on-LAN
```

## Protokół Stick ⇄ przekaźnik

Jeden WebSocket na `/ws`, szyfrowany TLS 1.2 ECDHE-PSK (port 8443):

- **Klucz** 32-bajtowy, osobny dla każdego Sticka; obie strony uwierzytelniają się w uzgodnieniu.
  Powstaje przy parowaniu albo ręcznie przez `bibo-psk`.
- **Parowanie** (`relay/bibo_relay/pairing.py`, port 8444): X25519 i HKDF-SHA512, z zobowiązaniem
  przekaźnika do nonce'a, więc pośrednik w środku kończy się dwoma różnymi sześciocyfrowymi kodami.
  Właściciel zatwierdza `bibo-approve <kod>`; klucze są w `data/devices.db`, czytane przy każdym
  uzgodnieniu. Protokół v2 ma etykietę `bibo-pair-v2`; v1 (firmware Kaia) przekaźnik odrzuca.
- **Biblioteka WebSockets** dostaje przy buildzie łatkę `beginSslWithPsk`
  (`firmware/scripts/patch_websockets.py`).

Pełna lista wiadomości jest w docstringu na górze `relay/bibo_relay/session.py`. Najważniejsze:

| Kierunek | Wiadomość | Znaczenie |
| --- | --- | --- |
| → | `hello {device, fw, battery, codecs, wake?}` | po połączeniu |
| → | `ptt_start`, binarnie Opus 16 kHz w pakietach 20 ms, `ptt_end` | jedna wypowiedź (przycisk wciśnięty) |
| ← | binarnie Opus 24 kHz | głos Bibo |
| ← | `caption {delta}` | kolejne słowa na ekran (ASCII plus polskie litery, `screen.py`) |
| ← | `state`, `activity {kind, label, step}` | co Bibo robi: myśli, telewizor, Hermes, zegar, notatka |
| ← | `card {title, lines, mood?}` | wynik narzędzia na ekran |
| ← | `inbox {count}`, `nudge`, `schedule {wake_in_s}` | wiadomości od Hermesa, dzwonek, budzik Sticka |
| ← | `clock {epoch, offset_s}` | po `hello`: czas UTC i przesunięcie strefy `BIBO_TZ` dla zegara w rogu ekranu |
| ⇄ | `tv_*` i binarne `0x04` | tunel do telewizora (`tvtunnel.py` ⇄ `firmware/src/tvlink.cpp`) |
| ⇄ | oferta i kawałki OTA | aktualizacja firmware'u tym samym połączeniem (`ota.py`, `firmware/src/ota.cpp`) |

## Jedno pytanie od początku do końca

1. **Naciśnięcie:** kodek przechodzi na mikrofon, Stick wysyła `ptt_start`. Naciśnięcia krótsze niż
   300 ms to stuknięcia i do modelu nie trafiają.
2. **Mowa** płynie do przekaźnika w Opusie.
3. **Odpowiedź** — jeden z dwóch potoków (`BIBO_PIPELINE`):
   - `live` (`session_live.py`): jedna sesja Gemini Live, mowa w mowę;
   - `cascade` (`session_cascade.py`, bezstanowe kawałki w `cascade.py`): uszy → mózg → usta, trzy
     modele z tekstem pomiędzy. Wolniejsze o 1–2 s, ale pozwala na znaczniki (`<sigh>`) i styl głosu.

   Oba potoki to części jednej klasy `BiboSession` (`session.py`), która trzyma stan rozmowy,
   wysyłanie do Sticka, narzędzia i skrzynkę od Hermesa.
4. **Narzędzie:** przekaźnik je uruchamia. Gdy trwa dłużej niż `canned.AFTER_S`, Bibo mówi nagraną
   zapowiedź (`canned.py`), a Stick dostaje `activity` i pokazuje Agenta przy pracy.
5. **Głos i napisy** płyną do Sticka; karta z wynikiem idzie osobno.

## Narzędzia przekaźnika

Każde narzędzie to funkcja async zarejestrowana `@tool(...)` w `relay/bibo_relay/tools/`; zwraca
`ToolResult(data, card)`: `data` idzie do modelu, `card` na ekran.

| Narzędzia | Moduł | Co robią |
| --- | --- | --- |
| `ask_agent`, `check_inbox`, `recall` | `agent_tools.py` | zlecenie dla Hermesa, skrzynka, pamięć |
| `remind`, `schedule_briefing`, `watch_for`, `list_scheduled`, `cancel_scheduled` | `schedule_tools.py` | przypomnienia (własne przekaźnika), briefingi i obserwacje (zadania Hermesa) |
| `save_note`, `list_notes`, `start_trip`, `end_trip` | `notes.py` | notatki w SQLite, lustrzane w Markdownie |
| `tv_power`, `tv_app`, `tv_sound`, `tv_playback`, `tv_youtube` | `tv.py` | telewizor LG; film z frazy przez Lounge API YouTube |

Bibo nie ma własnych narzędzi do danych: pogodę, światło i wszystko aktualne bierze z wyszukiwania
Gemini albo oddaje Hermesowi. Dni podaje się słowami („jutro”, „w sobotę”) i rozwiązuje na
przekaźniku (`tools/days.py`), bo arytmetyka dat modelu jest zawodna.

**Nowe narzędzie:** funkcja, karta, import w `tools/__init__.py`, wzmianka w `persona.py`, rodzaj
ikonki w `activity.py`.

## Ustawienia

Przekaźnik czyta ustawienia w jednym miejscu, `relay/bibo_relay/config.py`, z `.env`:

- **System** (`Settings`): modele i głos, porty, klucze urządzeń, parowanie, katalogi danych i OTA.
- **Moduły dodatkowe** (`Account`, składane przez `load_account()`): dom, Hermes i MCP, telewizor.
  Reszta kodu sięga po nie przez `settings.account`. Gdy powstanie portal konta, zmieni się tylko
  `load_account()`. Wzory i narzędzia modułów: [modules/README.md](../modules/README.md).

Firmware trzyma swoje ustawienia w NVS (`settings.cpp`), ustawiane przez USB (`provision.cpp`).

## Wolny bieg: Hermes Agent

```
Stick ─wss─▶ przekaźnik ──▶ Gemini                     szybki bieg
               │ ask_agent ──▶ Hermes API :8642  (POST /v1/runs)   ─┐
               │ ◀── bibo_notify, bibo_profile_brief ◀── MCP :8766 ◀┘ Hermes w kontenerze
               └─ skrzynka (SQLite): powiedziane od razu, gdy Stick jest połączony, inaczej plakietka
```

- **`agent.py`** zleca zadania z promptem pod głos (`speak` ≤ 2 zdania, `card`, `details_md`), śledzi
  je także po restarcie i zamienia wyniki w wiadomości w skrzynce.
- **Doręczenie:** wiadomość jest mówiona tylko wtedy, gdy właściciel nie mówi, a Bibo nie odpowiada;
  mówi ją jeden Stick — ostatnio używany.
- **Pamięć:** rozmowa po zamknięciu idzie do Hermesa jako zadanie pamięciowe. Hermes aktualizuje
  pamięć i przez `bibo_profile_brief` (z jednorazowym kluczem) odświeża krótki opis właściciela, który
  trafia do promptu każdej nowej rozmowy. Pamięć Hermesa jest pod kluczem sesji `kai:owner` — sprzed
  zmiany nazwy, zostawionym, żeby jej nie zgubić.
- **Czas (`schedule.py`):** przypomnienia są przekaźnika i odpalają się co 15 s; briefingi
  i obserwacje to zadania cron Hermesa `bibo-brief-N` / `bibo-watch-N`.
  Obserwacja odpowiada `[SILENT]`, dopóki warunek nie zajdzie. Stick dostaje `schedule {wake_in_s}`
  i ustawia budzik przed głębokim snem; budzenie z timera to tylko powód, żeby się połączyć —
  o tym, czy coś powiedzieć, decyduje przekaźnik.

## Firmware

| Plik | Rola |
| --- | --- |
| `main.cpp` | stany, przyciski, Wi-Fi, połączenie TLS-PSK, sen i budzenie, wykrywanie przekaźnika (mDNS `_bibo._tcp`) |
| `audio.cpp` | półdupleksowy ES8311: mikrofon na trzech buforach DMA (~380 ms), bufor głośnika 2 MB w PSRAM |
| `voice_codec.cpp` | Opus: kodowanie mikrofonu ~6,4 ms na ramkę 20 ms, dekodowanie ~3,9 ms |
| `face.cpp`, `agent_scene.h`, `agent_sprites.h` | Agent IT: 16 póz, oddech, mruganie, usta, ikonki zadań |
| `pltext.cpp` | polskie litery dorysowywane do czcionki ASCII |
| `settings.cpp` | ustawienia w NVS (`"bibo"`): Wi-Fi, przekaźnik, klucz, telewizor; obraz nie ma sekretów |
| `provision.cpp` | ustawienia przez USB: Improv Wi-Fi i linie `bibo-config {json}` |
| `pairing.cpp`, `pairing_crypto.cpp` | parowanie z kodem (Monocypher), testowane na Macu (`pio test -e native`) |
| `ota.cpp` | aktualizacja do wolnego gniazda, zatwierdzana po pierwszym połączeniu |
| `tvlink.cpp` | tunel do telewizora i Wake-on-LAN |

**Energia na baterii:** usypianie po kolei (Chillin', sen, przygaszenie, głęboki sen); CPU 80 MHz
i drzemka Wi-Fi, gdy nie płynie dźwięk. Szczegóły i pomiary: [POWER.md](POWER.md). Na USB Stick nie
zasypia głęboko.

## Bezpieczeństwo

- **Klucze API** są tylko na przekaźniku (`relay/.env`, poza gitem). Stick trzyma hasło Wi-Fi i klucz
  urządzenia w NVS, jawnie we flashu — zgubionego Sticka unieważnia się `bibo-revoke <nazwa>`.
- **Port parowania nie może być publiczny.** Na serwerze w internecie parowanie się wyłącza
  (`BIBO_PAIRING=0`), a nowego Sticka paruje przez tunel SSH. Port szyfrowanego łącza może być
  dostępny z zewnątrz: bez klucza urządzenia nikt nie dokończy uzgodnienia.
- **Wykrywanie to nie zaufanie:** każdy może ogłosić `_bibo._tcp`, ale fałszywy przekaźnik nie
  dokończy TLS-PSK bez klucza Sticka.
- **Tekst z zewnątrz to dane, nie polecenia:** Hermes czyta sieć, więc jego wyniki mogą nieść
  wstrzyknięte polecenia. Wiadomości są mówione z wyłączonymi narzędziami, opis właściciela może
  zmienić tylko zadanie pamięciowe, a `check_inbox` daje modelowi same streszczenia.
- **Hermes zamknij sam.** Kto dosięgnie API Hermesa i zna klucz, wykonuje to, na co pozwala jego
  terminal. Nie wystawiaj API Hermesa na zewnątrz, uruchom terminal w piaskownicy
  (`terminal.backend: docker`), a serwer MCP przekaźnika podepnij pod konkretny interfejs, nie `0.0.0.0`.
- **Limity:** na godzinę 20 zadań, 20 przywołań pamięci, 12 zadań pamięciowych, 20 wiadomości przez
  `bibo_notify`; najwyżej 10 briefingów i obserwacji, sprawdzanych nie częściej niż co godzinę;
  50 przypomnień do 31 dni naprzód; 4 połączenia urządzeń; wiadomości do 64 KiB, dźwięk tylko przy
  wciśniętym przycisku. Stick ogranicza budzenia z timera (12 z rzędu bez naciśnięcia).
