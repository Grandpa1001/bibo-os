import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

from . import tls

log = logging.getLogger("bibo.config")


@dataclass(frozen=True)
class Account:
    """Ustawienia modulow dodatkowych (dom, Hermes, telewizor; modules/README.md): to, co nalezy
    do wlasciciela, a nie do systemu Bibo. Dzis z .env; gdy powstanie portal konta, zmienia sie
    tylko load_account(), a reszta kodu czyta dalej settings.account."""

    # Dom, do pytan "u mnie". Bez wspolrzednych Bibo nie zgaduje, gdzie jest dom.
    home_name: str = "Home"
    home_lat: float | None = None
    home_lon: float | None = None
    # The background brain (Hermes) and the Bibo MCP server it calls back into. All optional: without them
    # the relay behaves as before.
    hermes_url: str | None = None
    hermes_api_key: str | None = None
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8766
    mcp_token: str | None = None
    # Telewizor LG w sieci domowej (SSAP). Pusty adres znaczy: Bibo nie ma telewizora.
    tv_host: str | None = None
    tv_port: int = 3001
    tv_mac: str | None = None          # do budzenia; na UK6750PLD trzeba MAC-a Wi-Fi
    tv_key: str | None = None          # klucz z parowania, wazny bezterminowo
    tv_volume_max: int = 25            # sufit glosnosci: Bibo nie podkreci na maksa o drugiej w nocy
    # Identyfikator ekranu YouTube (Lounge API). Bierzemy go raz z DIAL, bo DIAL dziala tylko
    # w LAN, a przekaznik stoi na VPS. Pusty znaczy: zadnych filmow z frazy, same aplikacje.
    tv_yt_screen_id: str | None = None


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    device_token: str | None  # only for plain ws://; None turns plain ws:// off
    model: str
    voice: str
    host: str
    port: int
    data_dir: Path
    notes_dir: Path
    idle_close_s: int
    # The encrypted link (TLS 1.2, ECDHE-PSK): one pre-shared key per device. With keys set, the plain ws://
    # listener is off unless BIBO_ALLOW_PLAIN_WS=1 (for old firmware or a simulator during a migration).
    device_psks: dict = field(default_factory=dict)
    tls_port: int = 8443
    allow_plain: bool = False  # BIBO_ALLOW_PLAIN_WS=1; the relay also allows it while no device has a key
    # Pairing a new Stick with a code (bibo_relay/pairing.py): plain WebSocket on its own port.
    pairing: bool = True
    pair_port: int = 8444
    # Announce the relay on the LAN (mDNS `_bibo._tcp`) so a Stick without a relay address can find it.
    announce: bool = True
    # Kaskada: "live" to jedna sesja Gemini Live (dzwiek->dzwiek, bez znacznikow), "cascade" to trzy
    # modele z tekstem miedzy nimi (uszy->mozg->usta), dzieki czemu Bibo moze wzdychac i prychac.
    # Przelacznik zostaje, bo Live wciaz jest szybsze o jakies dwie sekundy.
    pipeline: str = "live"
    stt_model: str = "gemini-transcribe-1"
    brain_model: str = "gemini-3.1-flash-lite"
    # Flash-Lite TTS: polowa ceny wyjscia Live za minute mowy, te same 30 glosow, plus znaczniki.
    tts_model: str = "gemini-3.8-flash-lite-tts"
    # Opis stylu dziala mocniej po polsku niz po angielsku (sprawdzone 15 grudnia 2026).
    tts_style: str | None = None
    # Glosnosc mowy, 0..1. 0 jest mniej wiecej tak cicho jak Live, 0.6 o jakies 5,5 dB glosniej,
    # 1 tak glosno, ze slychac juz kompresje. Sufitem jest boost() w firmware, nie ten mnoznik.
    tts_loudness: float = 0.6
    firmware_dir: str | None = None
    # Strefa czasu rozmowy, kart, przypomnien i zegara na Sticku (BIBO_TZ); patrz apply_timezone().
    timezone: str = "Europe/Warsaw"
    account: Account = field(default_factory=Account)


def _float_or_none(value: str | None) -> float | None:
    return float(value) if value else None


def load_account(env=os.environ) -> Account:
    """Ustawienia konta z .env. Jedyne miejsce, ktore zmieni sie przy portalu konta."""
    mcp_token = env.get("BIBO_MCP_TOKEN") or None
    if mcp_token and len(mcp_token) < 16:
        raise SystemExit("BIBO_MCP_TOKEN is too short; generate one with:\n"
                         "  python3 -c 'import secrets; print(secrets.token_urlsafe(24))'")
    return Account(
        home_name=env.get("BIBO_HOME_NAME", "Home"),
        home_lat=_float_or_none(env.get("BIBO_HOME_LAT")),
        home_lon=_float_or_none(env.get("BIBO_HOME_LON")),
        hermes_url=env.get("HERMES_URL") or None,
        hermes_api_key=env.get("HERMES_API_KEY") or None,
        # Hermes w kontenerze nie dosiega 127.0.0.1 hosta: potrzebuje adresu mostka dockera.
        # Domyslnie zostaje localhost, zeby nikogo nie zaskoczyc otwartym portem.
        mcp_host=env.get("BIBO_MCP_HOST", "127.0.0.1"),
        mcp_port=int(env.get("BIBO_MCP_PORT", "8766")),
        mcp_token=mcp_token,
        tv_host=env.get("BIBO_TV_HOST") or None,
        tv_port=int(env.get("BIBO_TV_PORT", "3001")),
        tv_mac=env.get("BIBO_TV_MAC") or None,
        tv_key=env.get("BIBO_TV_KEY") or None,
        tv_volume_max=int(env.get("BIBO_TV_VOLUME_MAX", "25")),
        tv_yt_screen_id=env.get("BIBO_TV_YT_SCREEN_ID") or None,
    )


def apply_timezone(name: str) -> str:
    """Ustawia strefe czasu procesu. Przekaznik liczy w czasie lokalnym (datetime.now()), a serwer stoi
    zwykle w UTC: bez tego godziny w rozmowie, na kartach i w przypomnieniach bylyby przesuniete."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise SystemExit(f"BIBO_TZ: unknown time zone {name!r} (e.g. Europe/Warsaw)") from None
    os.environ["TZ"] = name
    time.tzset()
    return name


def load_settings() -> Settings:
    load_dotenv()
    env = os.environ

    if not env.get("GEMINI_API_KEY"):
        raise SystemExit("Missing required setting: GEMINI_API_KEY (see .env.example)")

    # Optional: only Sticks on plain ws:// use it. Paired Sticks are identified by their key.
    device_token = env.get("BIBO_DEVICE_TOKEN") or None
    if device_token and (device_token == "change-me" or len(device_token) < 12):
        raise SystemExit("BIBO_DEVICE_TOKEN is the example value or too short; generate one with:\n"
                         "  python3 -c 'import secrets; print(secrets.token_urlsafe(18))'")

    try:
        device_psks = tls.parse_psks(env.get("BIBO_DEVICE_PSKS"))
    except ValueError as e:
        raise SystemExit(f"BIBO_DEVICE_PSKS: {e}") from None
    allow_plain = env.get("BIBO_ALLOW_PLAIN_WS", "0") == "1"

    data_dir = Path(env.get("BIBO_DATA_DIR", "./data")).expanduser()
    return Settings(
        gemini_api_key=env["GEMINI_API_KEY"],
        device_token=device_token,
        model=env.get("BIBO_MODEL", "gemini-3.8-live"),
        # Algenib = "Gravelly": chropawy, zmeczony. Puck, domyslny u Kaia, ma opis "Upbeat" -
        # dokladne przeciwienstwo charakteru Bibo. Gacrux ("Mature") to drugi kandydat.
        voice=env.get("BIBO_VOICE", "Algenib"),
        pipeline=(env.get("BIBO_PIPELINE") or "live").strip().lower(),
        stt_model=env.get("BIBO_STT_MODEL") or "gemini-transcribe-1",
        brain_model=env.get("BIBO_BRAIN_MODEL") or "gemini-3.1-flash-lite",
        tts_model=env.get("BIBO_TTS_MODEL") or "gemini-3.8-flash-lite-tts",
        tts_style=env.get("BIBO_TTS_STYLE") or None,
        tts_loudness=float(env.get("BIBO_TTS_LOUDNESS") or 0.6),
        # Katalog z plikami bibo-<wersja>.bin. Pusty znaczy: zadnych aktualizacji przez Wi-Fi.
        firmware_dir=env.get("BIBO_FIRMWARE_DIR") or None,
        host=env.get("BIBO_HOST", "0.0.0.0"),
        port=int(env.get("BIBO_PORT", "8765")),
        data_dir=data_dir,
        notes_dir=Path(env.get("BIBO_NOTES_DIR", str(data_dir / "notes"))).expanduser(),
        idle_close_s=int(env.get("BIBO_IDLE_CLOSE_S", "300")),
        device_psks=device_psks,
        tls_port=int(env.get("BIBO_TLS_PORT", "8443")),
        allow_plain=allow_plain,
        announce=env.get("BIBO_ANNOUNCE", "1") != "0",
        pairing=env.get("BIBO_PAIRING", "1") != "0",
        pair_port=int(env.get("BIBO_PAIR_PORT", "8444")),
        timezone=apply_timezone(env.get("BIBO_TZ") or Settings.timezone),
        account=load_account(env),
    )
