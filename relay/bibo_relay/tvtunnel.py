"""Druga strona tunelu ze Sticka (firmware/src/tvlink.cpp).

Przekaznik stoi na VPS i do domowej sieci nie dosiega - jedynym naszym urzadzeniem w tej sieci jest
Stick. Wiec polaczenie z telewizorem otwiera Stick, a tutaj dostajemy jego koniec jako zwykle
gniazdo: takie samo, jakie `LgTv` dostaje w LAN. Cala rozmowa (TLS, SSAP) idzie po naszej stronie,
Stick przenosi bajty i nie wie, o czym sa.

Ramki, obie strony (patrz tvlink.h):
    przekaznik -> Stick   {"type":"tv_open","id":n,"port":3001} | {"type":"tv_close","id":n}
                          {"type":"tv_wake","seconds":30}
                          binarnie: 0x04 + id + bajty do telewizora
    Stick -> przekaznik   {"type":"tv_open","id":n} | {"type":"tv_error","id":n,"error":...}
                          {"type":"tv_closed","id":n} | {"type":"tv_woke","packets":n}
                          binarnie: 0x04 + id + bajty od telewizora

Stick trzyma jeden tunel na raz (po co mu wiecej), wiec otwarcie drugiego zamyka pierwszy. Dlatego
`reachable()` nie sprawdza niczego, gdy tunel juz stoi - inaczej samo pytanie "czy telewizor zyje"
zrywaloby trwajaca rozmowe.
"""

import asyncio
import contextlib
import logging
import time
from socket import socket as Socket
from socket import socketpair
from typing import Awaitable, Callable

from .lgtv import READY_PORT, SSAP_PORT, TvError

log = logging.getLogger("bibo.tvtunnel")

KIND_TV = 0x04
OPEN_TIMEOUT_S = 6        # Stick czeka na telewizor 1,5 s; reszta to droga przez internet
WAKE_PROBE_EVERY_S = 3
WAKE_MAX_S = 60


class StickSilent(TvError):
    """Stick nie odpowiedzial na prosbe o tunel: usnal albo stracil siec.

    To jest co innego niz spiacy telewizor i Bibo ma to mowic inaczej. Telewizor moze miec sie
    swietnie - tylko nikt nie ma jak go o to zapytac.
    """


class TvTunnel:
    """Tunel do telewizora przez jednego Sticka. Jedna sesja urzadzenia, jeden tunel."""

    def __init__(self, send_text: Callable[[dict], Awaitable[None]],
                 send_bin: Callable[[bytes], Awaitable[None]], device: str = "") -> None:
        self._send_text = send_text
        self._send_bin = send_bin
        self.device = device
        self._last_id = 0
        self._opening: dict[int, asyncio.Future] = {}
        self._socks: dict[int, Socket] = {}
        self._pumps: dict[int, asyncio.Task] = {}

    # ---- to, czego uzywaja narzedzia (ten sam zestaw co LanTransport) ------

    async def socket(self, port: int = SSAP_PORT) -> Socket:
        """Prosi Sticka o polaczenie i oddaje jego koniec. Zamkniecie gniazda zamyka tunel."""
        tid = self._next_id()
        ours, theirs = socketpair()
        ours.setblocking(False)
        loop = asyncio.get_running_loop()
        self._opening[tid] = loop.create_future()
        await self._send_text({"type": "tv_open", "id": tid, "port": port})
        try:
            error = await asyncio.wait_for(self._opening[tid], OPEN_TIMEOUT_S)
        except asyncio.TimeoutError:
            self._opening.pop(tid, None)
            ours.close()
            theirs.close()
            raise StickSilent("Stick nie odpowiada")
        finally:
            self._opening.pop(tid, None)
        if error:
            ours.close()
            theirs.close()
            raise TvError(error)
        self._socks[tid] = ours
        self._pumps[tid] = asyncio.create_task(self._pump(tid, ours))
        return theirs

    async def reachable(self) -> bool:
        """Czy telewizor stoi. Z VPS-a widac to tylko tak: sprobowac sie polaczyc."""
        if self._socks:
            return True  # tunel juz stoi, wiec telewizor na pewno odpowiada
        try:
            probe = await self.socket(READY_PORT)
        except StickSilent:
            raise  # nie udawajmy, ze to telewizor spi: to Sticka nie ma
        except TvError:
            return False
        probe.close()  # pompa zobaczy koniec i poprosi Sticka o zamkniecie
        return True

    async def wake(self, timeout_s: int = 20) -> float | None:
        """Kaze Stickowi slac serie pakietow i czeka, az telewizor zacznie odpowiadac."""
        if await self.reachable():
            return 0.0
        start = time.monotonic()
        await self._send_text({"type": "tv_wake", "seconds": min(max(timeout_s, 5), WAKE_MAX_S)})
        while time.monotonic() - start < timeout_s:
            await asyncio.sleep(WAKE_PROBE_EVERY_S)
            if await self.reachable():
                took = time.monotonic() - start
                log.info("[%s] telewizor wstal po %.1f s", self.device, took)
                return took
        return None

    # ---- to, co wola sesja urzadzenia -------------------------------------

    async def on_text(self, m: dict) -> bool:
        """Bierze komunikat, jesli jest o telewizorze. Zwraca, czy byl nasz."""
        kind = m.get("type", "")
        if kind == "tv_woke":
            log.info("[%s] Stick wyslal %s pakietow budzika", self.device, m.get("packets"))
            return True
        if kind not in ("tv_open", "tv_error", "tv_closed"):
            return False
        tid = int(m.get("id") or 0)
        if kind in ("tv_open", "tv_error"):
            waiting = self._opening.get(tid)
            if waiting is not None and not waiting.done():
                waiting.set_result(m.get("error") if kind == "tv_error" else None)
            elif kind == "tv_error":
                log.info("[%s] tunel %d: %s", self.device, tid, m.get("error"))
        else:
            await self._close(tid, tell_device=False)  # Stick juz zamknal
        return True

    async def on_binary(self, payload: bytes) -> bool:
        """Bajty od telewizora. Zwraca, czy ramka byla nasza (a nie mowa)."""
        if len(payload) < 2 or payload[0] != KIND_TV:
            return False
        sock = self._socks.get(payload[1])
        if sock is None:
            return True  # ramka z tunelu, ktorego juz nie ma: wyrzucamy, nie wstrzykujemy
        try:
            await asyncio.get_running_loop().sock_sendall(sock, payload[2:])
        except OSError:
            await self._close(payload[1], tell_device=True)
        return True

    async def close_all(self) -> None:
        for tid in list(self._socks):
            await self._close(tid, tell_device=False)

    # ---- srodki ------------------------------------------------------------

    def _next_id(self) -> int:
        self._last_id = self._last_id % 255 + 1  # 0 zostawiamy na komunikaty bez tunelu
        return self._last_id

    async def _pump(self, tid: int, sock: Socket) -> None:
        """Bajty od przekaznika do Sticka, po 4 KB, az ktoras ze stron zamknie."""
        loop = asyncio.get_running_loop()
        try:
            while True:
                data = await loop.sock_recv(sock, 4096)
                if not data:
                    break
                await self._send_bin(bytes([KIND_TV, tid]) + data)
        except (OSError, ConnectionError):
            pass
        except asyncio.CancelledError:
            raise
        finally:
            with contextlib.suppress(Exception):
                await self._close(tid, tell_device=True)

    async def _close(self, tid: int, tell_device: bool) -> None:
        sock = self._socks.pop(tid, None)
        pump = self._pumps.pop(tid, None)
        if sock is not None:
            sock.close()
        if tell_device:
            with contextlib.suppress(Exception):
                await self._send_text({"type": "tv_close", "id": tid})
        if pump is not None and pump is not asyncio.current_task():
            pump.cancel()
