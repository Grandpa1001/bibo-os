"""Telewizor LG w sieci domowej: wlaczanie, aplikacje, glosnosc, odtwarzanie.

Sterujemy protokolem SSAP (WebSocket na porcie 3001, certyfikat telewizor wystawia sobie sam, wiec
go nie sprawdzamy - polaczenie i tak nie wychodzi poza LAN). Telewizor zna nas po kluczu z
parowania: raz przyjete pytanie na ekranie starcza na zawsze.

Wlaczenia SSAP nie potrafi, bo wylaczony webOS nie ma sieci. Budzi go magic packet - ale SERIA, nie
jeden: uklad Wi-Fi w standby nasluchuje w rytm beaconow, a punkt dostepowy buforuje rozgloszenia do
najblizszego DTIM, wiec pojedynczy pakiet przepada. Na UK6750PLD seria co 1,5 s stawia telewizor po
okolo 25 s (sprawdzone 17 grudnia 2026).

GNIAZDO PRZYCHODZI Z ZEWNATRZ. Klient nie laczy sie sam, tylko dostaje gotowe polaczenie przez
`open_socket`. Dzis to zwykle gniazdo z LAN (przekaznik na Macu), docelowo koniec tunelu przez
Sticka, bo przekaznik stoi na VPS i do telewizora nie dosiega. Ta sama klasa obsluguje oba
przypadki bez zmian.

Czego tu nie ma swiadomie: ustawien telewizora, instalowania aplikacji, kanalow, wejsc HDMI
i powiadomien na ekranie. Klucz parowania daje do tego prawo, ale Bibo nie dostaje do tego drogi.
"""

import asyncio
import contextlib
import json
import logging
import socket
import ssl
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import connect

log = logging.getLogger("bibo.lgtv")

SSAP_PORT = 3001
WAKE_PORTS = (9, 7)
WAKE_EVERY_S = 1.5
WAKE_TIMEOUT_S = 60
# Cale nawiazanie polaczenia, z TLS wlacznie. `open_timeout` websocketsa nie obejmuje uscisku TLS,
# wiec po zerwanym tunelu potrafi wisiec bez konca - a wtedy ratuje dopiero limit calego narzedzia.
CONNECT_TIMEOUT_S = 6
CLOSE_TIMEOUT_S = 2
READY_PORT = 3000          # otwiera sie, gdy webOS wstal i przyjmuje polaczenia

# Aplikacje, ktore wolno uruchomic, i jak je nazywa wlasciciel. Identyfikatory sa z
# `listLaunchPoints` tego egzemplarza (17 grudnia 2026), ale aplikacje firm trzecich bywaja
# przebudowywane (Max byl kiedys `hbomax`), wiec przy starcie sprawdzamy je z telewizorem.
APPS: dict[str, tuple[str, ...]] = {
    "netflix": ("netflix",),
    "youtube.leanback.v4": ("youtube", "yt"),
    "com.wbd.stream": ("max", "hbo", "hbo max", "hbomax"),
    "com.accedo.videa.tvn": ("player", "player.pl", "tvn"),
    "com.disney.disneyplus-prod": ("disney", "disney+", "disney plus"),
    "canalplus": ("canal", "canal+", "canal plus"),
    "pl.tvp.vod.smarttv": ("tvp", "tvp vod", "tvp go"),
    "spotify-beehive": ("spotify",),
}

# Kanoniczny manifest parowania (ten sam, ktorego uzywaja wszystkie biblioteki). Uprawnienia sa
# zamrazane w chwili parowania, wiec zawezenie tej listy wymaga ponownego parowania pilotem.
_SIGNATURE = (
    "eyJhbGdvcml0aG0iOiJSU0EtU0hBMjU2Iiwia2V5SWQiOiJ0ZXN0LXNpZ25pbm"
    "ctY2VydCIsInNpZ25hdHVyZVZlcnNpb24iOjF9.hrVRgjCwXVvE2OOSpDZ58hR"
    "+59aFNwYDyjQgKk3auukd7pcegmE2CzPCa0bJ0ZsRAcKkCTJrWo5iDzNhMBWRy"
    "aMOv5zWSrthlf7G128qvIlpMT0YNY+n/FaOHE73uLrS/g7swl3/qH/BGFG2Hu4"
    "RlL48eb3lLKqTt2xKHdCs6Cd4RMfJPYnzgvI4BNrFUKsjkcu+WD4OO2A27Pq1n"
    "50cMchmcaXadJhGrOqH5YmHdOCj5NSHzJYrsW0HPlpuAx/ECMeIZYDh6RMqaFM"
    "2DXzdKX9NmmyqzJ3o/0lkk/N97gfVRLW5hA29yeAwaCViZNCP8iC9aO0q9fQoj"
    "oa7NQnAtw=="
)
MANIFEST = {
    "appVersion": "1.1",
    "manifestVersion": 1,
    "permissions": [
        "LAUNCH", "LAUNCH_WEBAPP", "APP_TO_APP", "CLOSE", "TEST_OPEN", "TEST_PROTECTED",
        "CONTROL_AUDIO", "CONTROL_DISPLAY", "CONTROL_INPUT_JOYSTICK",
        "CONTROL_INPUT_MEDIA_RECORDING", "CONTROL_INPUT_MEDIA_PLAYBACK", "CONTROL_INPUT_TV",
        "CONTROL_POWER", "CONTROL_TV_SCREEN", "READ_APP_STATUS", "READ_CURRENT_CHANNEL",
        "READ_INPUT_DEVICE_LIST", "READ_NETWORK_STATE", "READ_RUNNING_APPS",
        "READ_TV_CHANNEL_LIST", "WRITE_NOTIFICATION_TOAST", "READ_POWER_STATE",
        "READ_COUNTRY_INFO", "CONTROL_INPUT_TEXT", "CONTROL_MOUSE_AND_KEYBOARD",
        "READ_INSTALLED_APPS", "READ_SETTINGS",
    ],
    "signatures": [{"signature": _SIGNATURE, "signatureVersion": 1}],
    "signed": {
        "appId": "com.lge.test",
        "created": "20140509",
        "localizedAppNames": {"": "LG Remote App"},
        "localizedVendorNames": {"": "LG Electronics"},
        "permissions": [
            "TEST_SECURE", "CONTROL_INPUT_TEXT", "CONTROL_MOUSE_AND_KEYBOARD",
            "READ_INSTALLED_APPS", "READ_LGE_SDX", "READ_NOTIFICATIONS", "SEARCH",
            "WRITE_SETTINGS", "WRITE_NOTIFICATION_ALERT", "CONTROL_POWER",
            "READ_CURRENT_CHANNEL", "READ_RUNNING_APPS", "READ_UPDATE_INFO",
            "UPDATE_FROM_REMOTE_APP", "READ_LGE_TV_INPUT_EVENTS", "READ_TV_CURRENT_TIME",
        ],
        "serial": "2f930e2d2cfe083771f68e4fe7bb07",
        "vendorId": "com.lge",
    },
}


class TvError(Exception):
    """Blad, ktory wolno powiedziec na glos: telewizor nie odpowiada, nie ma takiej aplikacji."""


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "").replace("-", "")) * 16


def _reachable(host: str, port: int = READY_PORT, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_on(host: str) -> bool:
    """Czy telewizor w ogole odpowiada. W standby nie odpowiada ani na to, ani na ping."""
    return bool(host) and _reachable(host)


async def wake(host: str, mac: str, timeout_s: int = WAKE_TIMEOUT_S) -> float | None:
    """Budzi telewizor seria pakietow. Zwraca, ile to trwalo, albo None, gdy nie wstal.

    Serie wysylamy do konca, bo jeden pakiet gubi sie w uspionym ukladzie Wi-Fi. Przerywamy, gdy
    port 3000 odpowie - wtedy webOS juz stoi i przyjmie SSAP.
    """
    if _reachable(host):
        return 0.0
    packet = magic_packet(mac)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    start = time.monotonic()
    try:
        while time.monotonic() - start < timeout_s:
            for dest in ("255.255.255.255", _broadcast_of(host), host):
                for port in WAKE_PORTS:
                    try:
                        sock.sendto(packet, (dest, port))
                    except OSError:
                        pass
            await asyncio.sleep(WAKE_EVERY_S)
            if _reachable(host):
                took = time.monotonic() - start
                log.info("telewizor wstal po %.1f s", took)
                return took
    finally:
        sock.close()
    log.warning("telewizor nie wstal w %d s", timeout_s)
    return None


def _broadcast_of(host: str) -> str:
    """Rozgloszenie podsieci /24 - tam, gdzie nie dojdzie pakiet globalny."""
    parts = host.split(".")
    return ".".join(parts[:3] + ["255"]) if len(parts) == 4 else "255.255.255.255"


def _tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False          # certyfikat telewizor wystawia sobie sam
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@dataclass
class LgTv:
    """Jedno polaczenie SSAP. Trzymane otwarte przez serie polecen, bo kazde kosztuje wtedy ~50 ms."""

    host: str
    key: str
    port: int = SSAP_PORT
    mac: str | None = None
    volume_max: int = 25
    # Gniazdo z zewnatrz: dzis LAN, jutro tunel przez Sticka. None = polacz sie sam.
    open_socket: Callable[[], Awaitable[socket.socket]] | None = None
    _ws: Any = field(default=None, repr=False)
    _n: int = field(default=0, repr=False)
    _apps: dict[str, str] = field(default_factory=dict, repr=False)

    async def __aenter__(self) -> "LgTv":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def connect(self) -> None:
        sock = await self.open_socket() if self.open_socket else None
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                self._ws = await connect(f"wss://{self.host}:{self.port}", ssl=_tls(),
                                         sock=sock, ping_interval=None, max_size=4 * 1024 * 1024,
                                         open_timeout=5)
        except TimeoutError as e:
            raise TvError("telewizor nie odpowiada") from e
        except OSError as e:
            raise TvError("nie mam polaczenia z telewizorem") from e
        await self._ws.send(json.dumps({"type": "register", "id": "register_0", "payload": {
            "forcePairing": False, "pairingType": "PROMPT", "client-key": self.key,
            "manifest": MANIFEST}}))
        while True:
            try:
                # Osiem sekund, nie dwadziescia: tura rozmowy na Sticku ma 30 s na wszystko, a przy
                # zerwanym tunelu i tak nie doczekamy sie niczego.
                msg = json.loads(await asyncio.wait_for(self._ws.recv(), timeout=6))
            except (asyncio.TimeoutError, OSError) as e:
                raise TvError("telewizor nie odpowiedzial na logowanie") from e
            if msg.get("type") == "registered":
                return
            if msg.get("type") == "error":
                raise TvError(f"telewizor odrzucil klucz: {msg.get('error')}")

    async def close(self) -> None:
        """Zamyka sesje, nie czekajac w nieskonczonosc na pozegnanie.

        Zwykle zamkniecie WebSocketa czeka, az druga strona odpowie ramka close - a przy zerwanym
        tunelu nie ma komu. Zmierzone: to wlasnie te drugie szesc sekund, ktore zjadaly ture rozmowy
        po tym, jak polecenie juz padlo.
        """
        if self._ws is None:
            return
        ws, self._ws = self._ws, None
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_S):
                await ws.close()
        except (TimeoutError, OSError):
            with contextlib.suppress(Exception):
                ws.transport.abort()  # nie ma na co czekac: zrywamy gniazdo i tyle

    async def request(self, uri: str, payload: dict | None = None, timeout: float = 6) -> dict:
        """Jedno pytanie i jedna odpowiedz. Odpowiedzi rozpoznajemy po id, nie po kolejnosci."""
        if self._ws is None:
            raise TvError("polaczenie nie jest otwarte")
        self._n += 1
        rid = f"r{self._n}"
        req: dict[str, Any] = {"type": "request", "id": rid, "uri": uri}
        if payload:
            req["payload"] = payload
        await self._ws.send(json.dumps(req))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                msg = json.loads(await asyncio.wait_for(self._ws.recv(), timeout=end - time.monotonic()))
            except (asyncio.TimeoutError, OSError):
                break
            if msg.get("id") == rid:
                body = msg.get("payload") or {}
                if body.get("returnValue") is False:
                    raise TvError(body.get("errorText") or "telewizor odmowil")
                return body
        raise TvError("telewizor nie odpowiedzial")

    # ---- stan -------------------------------------------------------------

    async def status(self) -> dict:
        audio = await self.request("ssap://audio/getStatus")
        fg = await self.request("ssap://com.webos.applicationManager/getForegroundAppInfo")
        return {"volume": audio.get("volume"), "mute": audio.get("mute"),
                "app": fg.get("appId"), "app_name": self.name_of(fg.get("appId", ""))}

    async def launch_points(self) -> dict[str, str]:
        """appId -> tytul, prosto z telewizora. Raz na polaczenie wystarczy."""
        if not self._apps:
            body = await self.request("ssap://com.webos.applicationManager/listLaunchPoints")
            self._apps = {a["id"]: a.get("title", "") for a in body.get("launchPoints", [])
                          if a.get("id")}
        return self._apps

    def name_of(self, app_id: str) -> str:
        for known, names in APPS.items():
            if known == app_id:
                return names[0]
        return app_id

    # ---- polecenia --------------------------------------------------------

    async def power_off(self) -> None:
        await self.request("ssap://system/turnOff")

    async def launch(self, what: str) -> str:
        """Uruchamia aplikacje z bialej listy. `what` to nazwa po ludzku, nie appId."""
        app_id = resolve(what)
        if app_id is None:
            raise TvError(f"nie znam aplikacji '{what}'")
        installed = await self.launch_points()
        if app_id not in installed:
            # Przebudowana aplikacja moze miec inny identyfikator; szukamy po tytule.
            wanted = resolve_title(what)
            app_id = next((i for i, t in installed.items() if wanted and wanted in t.lower()), None)
            if app_id is None:
                raise TvError(f"'{what}' nie jest zainstalowana na telewizorze")
        await self.request("ssap://system.launcher/launch", {"id": app_id})
        return app_id

    async def set_volume(self, level: int) -> int:
        """Ustawia glosnosc, przycinajac do sufitu. Sufit jest po to, zeby Bibo nie podkrecil na maksa."""
        level = max(0, min(int(level), self.volume_max))
        await self.request("ssap://audio/setVolume", {"volume": level})
        return level

    async def volume_step(self, delta: int) -> int:
        """Ciszej/glosniej o kilka kresek, z poszanowaniem sufitu."""
        now = (await self.request("ssap://audio/getStatus")).get("volume", 0)
        return await self.set_volume(now + delta)

    async def set_mute(self, mute: bool) -> None:
        await self.request("ssap://audio/setMute", {"mute": bool(mute)})

    async def media(self, what: str) -> None:
        if what not in ("play", "pause", "stop"):
            raise TvError(f"nieznane polecenie odtwarzania: {what}")
        await self.request(f"ssap://media.controls/{what}")


def resolve(what: str) -> str | None:
    """Nazwa po ludzku -> appId z bialej listy. Nieznana nazwa daje None, nie zgadujemy."""
    needle = (what or "").strip().lower()
    for app_id, names in APPS.items():
        if needle == app_id or needle in names:
            return app_id
    for app_id, names in APPS.items():
        if any(needle and (needle in n or n in needle) for n in names):
            return app_id
    return None


def resolve_title(what: str) -> str | None:
    app_id = resolve(what)
    return APPS[app_id][0] if app_id else None


async def open_lan_socket(host: str, port: int = SSAP_PORT) -> socket.socket:
    """Zwykle polaczenie z LAN - przekaznik na Macu. Na VPS zastepuje je tunel przez Sticka."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setblocking(False)
    await loop.sock_connect(sock, (host, port))
    return sock


class LanTransport:
    """Droga do telewizora wprost z tej maszyny - gdy przekaznik stoi w tej samej sieci co telewizor.

    Ma te same trzy metody co `TvTunnel`, wiec narzedzia nie wiedza, ktorej drogi uzywaja. To jest
    cala sztuczka tego kroku: przeniesienie na Sticka nie zmienia w nich ani linijki.
    """

    def __init__(self, host: str, mac: str | None = None) -> None:
        self.host = host
        self.mac = mac

    async def socket(self, port: int = SSAP_PORT) -> socket.socket:
        try:
            return await open_lan_socket(self.host, port)
        except OSError as e:
            raise TvError("nie mam polaczenia z telewizorem") from e

    async def reachable(self) -> bool:
        return is_on(self.host)

    async def wake(self, timeout_s: int = 20) -> float | None:
        if not self.mac:
            raise TvError("nie wiem, jak obudzic telewizor")
        return await wake(self.host, self.mac, timeout_s=timeout_s)


def main() -> int:
    """Rece do sprawdzania bez Bibo: `bibo-tv status`, `bibo-tv app netflix`, `bibo-tv vol 10`."""
    import argparse

    from .config import load_settings

    ap = argparse.ArgumentParser(description="Sterowanie telewizorem LG")
    ap.add_argument("command", choices=["status", "apps", "app", "vol", "up", "down", "mute",
                                        "unmute", "play", "pause", "stop", "on", "off"])
    ap.add_argument("arg", nargs="?")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    s = load_settings().account
    if not s.tv_host or not s.tv_key:
        print("brakuje BIBO_TV_HOST albo BIBO_TV_KEY w .env")
        return 2

    async def run() -> int:
        if args.command == "on":
            if not s.tv_mac:
                print("brakuje BIBO_TV_MAC"); return 2
            took = await wake(s.tv_host, s.tv_mac)
            print(f"wstal po {took:.1f} s" if took is not None else "nie wstal")
            return 0 if took is not None else 1

        # Przez LanTransport, nie wprost: inaczej spiacy telewizor konczy sie sladem wyjatku
        # zamiast zdaniem.
        lan = LanTransport(s.tv_host, s.tv_mac)
        tv = LgTv(host=s.tv_host, key=s.tv_key, port=s.tv_port, mac=s.tv_mac,
                  volume_max=s.tv_volume_max, open_socket=lambda: lan.socket(s.tv_port))
        async with tv:
            if args.command == "status":
                print(json.dumps(await tv.status(), ensure_ascii=False))
            elif args.command == "apps":
                for app_id, title in sorted((await tv.launch_points()).items(), key=lambda x: x[1]):
                    mark = "*" if app_id in APPS else " "
                    print(f" {mark} {title:<30} {app_id}")
            elif args.command == "app":
                print(f"uruchomione: {await tv.launch(args.arg or '')}")
            elif args.command == "vol":
                print(f"glosnosc: {await tv.set_volume(int(args.arg or 0))}")
            elif args.command in ("up", "down"):
                step = int(args.arg or 2) * (1 if args.command == "up" else -1)
                print(f"glosnosc: {await tv.volume_step(step)}")
            elif args.command in ("mute", "unmute"):
                await tv.set_mute(args.command == "mute")
                print("ok")
            elif args.command in ("play", "pause", "stop"):
                await tv.media(args.command)
                print("ok")
            elif args.command == "off":
                await tv.power_off()
                print("wylaczony")
        return 0

    try:
        return asyncio.run(run())
    except TvError as e:
        print(f"nie poszlo: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
