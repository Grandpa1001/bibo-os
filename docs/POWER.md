# Energia

Jak Bibo oszczędza baterię, ile mniej więcej pobiera i jak to zmierzyć.

Bateria StickS3 ma 250 mAh, z czego około **225 mAh** jest do wykorzystania. Układ zasilania (M5PM1)
podaje napięcie baterii, ale nie prąd. Dlatego liczby poniżej to **szacunki**: oparte na pomiarach
M5Stack, dokumentacji układów i napięciu z buildów pomiarowych. Ostatnie pełne szacowanie pochodzi
z firmware'u 0.8 (jeszcze z czasów Kaia, na tym samym sprzęcie). Pomiar w obecnej wersji jest wciąż
do zrobienia (patrz [Pomiar](#pomiar)).

## Jak Bibo oszczędza

| Mechanizm | Gdzie | Efekt |
| --- | --- | --- |
| Usypianie po kolei: po 8 s Chillin', po 20 s sen przy 10% jasności, po 45 s głęboki sen | `main.cpp` (`SLEEPY_AFTER_MS`, `DEEP_SLEEP_AFTER_MS`, `BRIGHTNESS_SLEEP`) | krótki ogon po odpowiedzi, który wcześniej zjadał >80% energii pytania |
| Na USB bez głębokiego snu: po 45 s gaśnie ekran, Stick zostaje połączony | `SCREEN_OFF_AFTER_MS` | odpowiada od razu |
| CPU 240 MHz tylko przy słuchaniu, myśleniu i mówieniu, poza tym 80 MHz | `CPU_MHZ_BUSY`, `CPU_MHZ_IDLE` | około −15 mA w spoczynku |
| Drzemka Wi-Fi (`MAX_MODEM`), gdy nie płynie dźwięk | `main.cpp` | radio śpi między beaconami |
| Ekran rysowany tylko przy zmianie (20 kl./s przy animacji dźwięku, 4 kl./s poza nią) | `face.cpp` | czas rysowania 50% → 8% (zmierzone w 0.8) |
| Wzmacniacz i kodek ES8311 włączone tylko przy mówieniu i słuchaniu, z 20 s zapasu w rozmowie | `audio.cpp`, `SPEAKER_HOLD_MS` | −4 do −5 mA w spoczynku |
| Głęboki sen odcina szynę L3B (ekran, podświetlenie, mikrofon, kodek, wzmacniacz) | `PM1_L3B_BIT` | ~2 mA → ~0,15 mA |
| Budzenie z timera tylko na chwilę (10 s bez dotyku, 25 s na połączenie) i najwyżej 12 razy z rzędu | `TIMER_WAKE_*`, `MAX_UNTOUCHED_TIMER_WAKES` | przekaźnik nie wyczerpie baterii budzeniem |
| Odpowiedź dłuższa niż 3 min bez naciśnięcia jest przerywana, a przekaźnik ignorowany przez minutę | `MAX_REPLY_MS`, `REPLY_COOLDOWN_MS` | strumień napisów nie trzyma Sticka na nogach |

Szyfrowanie (TLS 1.2 ECDHE-PSK) prawie nic nie kosztuje: uzgodnienie po wybudzeniu trwa ~0,2 s
(~0,008 mAh), a AES i SHA-256 liczy sprzęt (~0,1 ms na pakiet 20 ms). Uzgodnienie idzie przy 240 MHz,
bo przy 80 MHz trwa ~2,7× dłużej.

## Szacunki (firmware 0.8)

| Stan | Pobór |
| --- | --- |
| Spoczynek, ekran z postacią | ~28 mA |
| Słuchanie | ~150 mA |
| Mówienie | ~240 mA |
| Głęboki sen (L3B odcięte) | ~0,15 mA |
| Wyłączenie przez PM1 (budzenie przyciskiem) | 0,014 mA |

| Użycie | Na jednym ładowaniu |
| --- | --- |
| Energia jednego pytania | ~1,6 mAh (64% to sama rozmowa) |
| 10 pytań dziennie | ~11 dni |
| 20 pytań dziennie | ~6 dni |
| Ekran z postacią bez przerwy | ~8 h |

Od 0.8 doszły rzeczy, które mogą te liczby zmienić: sen przy 10% jasności zamiast zgaszonego ekranu,
animowana postać Agenta IT i kaskada z dłuższą mową. Dlatego warto zrobić pomiar.

**Szyny zasilania StickS3** (pomiary M5Stack przy 4,2 V): L0 — tylko M5PM1, zawsze; L1 — IMU
(52 µA); L2/L3A — ESP32-S3 i przyciski (102 µA w głębokim śnie, 36,7 mA w pracy); L3B — ekran,
podświetlenie, mikrofon, kodek i wzmacniacz, przełączana przez GPIO2 układu PM1.

## Pomiar

Firmware wydaniowy nie wysyła telemetrii. Do pomiaru służą dwa buildy:

| Build | Co robi |
| --- | --- |
| `sticks3_telemetry` | działa normalnie, a co 30 s wysyła napięcie baterii, stan, jasność, oszczędzanie Wi-Fi, MHz CPU, tempo pętli i czas rysowania; po każdym śnie także napięcie i czas snu |
| `sticks3_powertest` | to samo, ale nigdy się nie przyciemnia ani nie zasypia, żeby utrzymać jeden stan |

Przekaźnik zapisuje raporty do `relay/data/power.csv`, a `bibo-power` (na serwerze:
`cd ~/bibo-relay && uv run bibo-power`) dopasowuje spadek napięcia na spokojnych odcinkach
i przelicza go na mA według krzywej LiPo (około ±20% przy oknach powyżej 20 minut). Liczą się tylko
odcinki bez kabla: na USB napięcie pokazuje ładowarkę, nie baterię.

> **Znany problem:** osobne środowiska `sticks3_telemetry` i `sticks3_powertest` pobierają własne
> biblioteki, a `m5stack/M5GFX @ 0.2.30` nie jest już w rejestrze PlatformIO. Do czasu naprawy
> buduj zwykłe `sticks3` z flagami:
>
> ```bash
> cd firmware && PLATFORMIO_BUILD_FLAGS="-DBIBO_TELEMETRY" ../.venv-pio/bin/pio run -e sticks3 -t upload
> ```
>
> (dla trybu powertest dodaj `-DBIBO_POWER_TEST`).

Scenariusze:

1. **Głęboki sen przez noc:** build z telemetrią, pełne naładowanie, odłączyć i zostawić; po 45 s
   zaśnie. Rano nacisnąć boczny przycisk — log przekaźnika poda `woke after … h asleep … (~x mA)`.
2. **Spoczynek:** tryb powertest, odłączyć, 45 minut na ekranie z postacią, potem podłączyć
   i uruchomić `bibo-power`.
3. **Prawdziwe użycie:** build z telemetrią, pełne naładowanie, zwykłe używanie do wyczerpania.

Po pomiarze wgraj z powrotem build wydaniowy albo poczekaj na następne OTA.
