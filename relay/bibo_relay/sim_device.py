"""Pretend to be the Stick from your Mac: Enter to start talking, Enter to stop.

Z BIBO_TV_HOST w .env udaje tez Sticka z telewizorem pod reka: przepycha tunel do telewizora
(tvtunnel.py po stronie przekaznika, tvlink.cpp na prawdziwym Sticku), wiec cala droga da sie
sprawdzic przed wgraniem firmware'u.

    uv run --extra sim bibo-sim --host raspberrypi.local

Speaks the same WebSocket protocol as the firmware, so the relay can be tested end-to-end before flashing.
With BIBO_SIM_PSK=identity:hexkey (a key from bibo-psk, also listed in the relay's BIBO_DEVICE_PSKS) it uses the
encrypted link on BIBO_TLS_PORT, like a Stick.
"""

import argparse
import asyncio
import contextlib
import json
import os
import socket
import threading

import sounddevice as sd
from dotenv import load_dotenv

from websockets.asyncio.client import connect

from . import tls

IN_RATE, OUT_RATE, BLOCK = 16000, 24000, 512
KIND_TV = 0x04
TV_PORTS = (3000, 3001)   # tylko porty telewizora, tak jak w firmwarze


class TvDevice:
    """Urzadzeniowa strona tunelu do telewizora - to samo, co robi firmware/src/tvlink.cpp.

    Siedzi tu, a nie w tescie, bo symulator jest wlasnie po to: zeby przekaznik dalo sie sprawdzic
    w calosci, zanim cokolwiek pojdzie na Sticka. Przenosi bajty i nic o nich nie wie.
    """

    def __init__(self, host: str, mac: str, send_text, send_bin) -> None:
        self.host, self.mac = host, mac
        self._send_text, self._send_bin = send_text, send_bin
        self._writers: dict[int, asyncio.StreamWriter] = {}
        self._pumps: dict[int, asyncio.Task] = {}
        self._wake: asyncio.Task | None = None

    async def on_text(self, m: dict) -> bool:
        kind = m.get("type", "")
        if kind == "tv_open":
            await self._open(int(m.get("id") or 0), int(m.get("port") or 3001))
        elif kind == "tv_close":
            await self._close(int(m.get("id") or 0), tell=False)
        elif kind == "tv_wake":
            if self._wake is None or self._wake.done():
                self._wake = asyncio.create_task(self._burst(int(m.get("seconds") or 30)))
        else:
            return False
        return True

    async def on_binary(self, payload: bytes) -> bool:
        if len(payload) < 2 or payload[0] != KIND_TV:
            return False
        writer = self._writers.get(payload[1])
        if writer is not None:
            writer.write(payload[2:])
            await writer.drain()
        return True

    async def _open(self, tid: int, port: int) -> None:
        if port not in TV_PORTS:
            await self._send_text({"type": "tv_error", "id": tid, "error": "port spoza telewizora"})
            return
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, port), timeout=1.5)
        except (OSError, asyncio.TimeoutError):
            await self._send_text({"type": "tv_error", "id": tid, "error": "telewizor nie odpowiada"})
            return
        self._writers[tid] = writer
        self._pumps[tid] = asyncio.create_task(self._pump(tid, reader))
        await self._send_text({"type": "tv_open", "id": tid})

    async def _pump(self, tid: int, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                data = await reader.read(1024)
                if not data:
                    break
                await self._send_bin(bytes([KIND_TV, tid]) + data)
        except (OSError, asyncio.CancelledError):
            return
        await self._close(tid, tell=True)

    async def _close(self, tid: int, tell: bool) -> None:
        writer = self._writers.pop(tid, None)
        pump = self._pumps.pop(tid, None)
        if writer is not None:
            writer.close()
        if pump is not None and pump is not asyncio.current_task():
            pump.cancel()
        if tell:
            await self._send_text({"type": "tv_closed", "id": tid})

    async def _burst(self, seconds: int) -> None:
        """Seria magic packetow: pojedynczy ginie w uspionym radiu telewizora."""
        packet = b"\xff" * 6 + bytes.fromhex(self.mac.replace(":", "")) * 16
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sent = 0
        subnet = ".".join(self.host.split(".")[:3] + ["255"])
        try:
            for _ in range(max(1, int(seconds / 1.5))):
                for dest in ("255.255.255.255", subnet, self.host):
                    for port in (9, 7):
                        with contextlib.suppress(OSError):
                            sock.sendto(packet, (dest, port))
                            sent += 1
                await asyncio.sleep(1.5)
        finally:
            sock.close()
        await self._send_text({"type": "tv_woke", "packets": sent})

    async def close_all(self) -> None:
        for tid in list(self._writers):
            await self._close(tid, tell=False)
        if self._wake is not None:
            self._wake.cancel()


class Speaker:
    """Jitter-free playback of whatever PCM arrives, fed from the network thread."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream = sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", callback=self._fill)
        self._stream.start()

    def _fill(self, outdata, frames, _time, _status) -> None:
        n = frames * 2
        with self._lock:
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
        outdata[: len(chunk)] = chunk
        outdata[len(chunk) :] = b"\x00" * (n - len(chunk))

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._buf.extend(pcm)

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()


async def run(host: str, port: int, token: str, psk: str = "", tv: str = "", tv_mac: str = "") -> None:
    loop = asyncio.get_running_loop()
    mic_q: asyncio.Queue[bytes] = asyncio.Queue()
    speaker = Speaker()
    talking = False

    def on_mic(indata, _frames, _time, _status) -> None:
        if talking:
            loop.call_soon_threadsafe(mic_q.put_nowait, bytes(indata))

    mic = sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=on_mic)
    mic.start()

    tls_ctx = None
    if psk:  # the encrypted link, like a Stick with a device key
        identity, key = next(iter(tls.parse_psks(psk).items()))
        tls_ctx = tls.client_context(identity, key)
    uri = f"{'wss' if tls_ctx else 'ws'}://{host}:{port}/ws"
    async with connect(uri, additional_headers={"Authorization": f"Bearer {token}"}, max_size=2**20,
                       ssl=tls_ctx) as ws:
        async def send_text(obj: dict) -> None:
            await ws.send(json.dumps(obj))

        tunnel = TvDevice(tv, tv_mac, send_text, ws.send) if tv else None
        hello = {"type": "hello", "device": "bibo-sim", "fw": "sim", "battery": 100}
        if tunnel:
            hello["tv"] = True  # tak jak Stick z adresem telewizora w NVS
        await ws.send(json.dumps(hello))
        print(f"Connected to {uri}. Press Enter to talk, Enter again to send. Ctrl-C quits.")

        async def receive() -> None:
            async for msg in ws:
                if isinstance(msg, bytes):
                    if tunnel and await tunnel.on_binary(msg):
                        continue  # bajty do telewizora, nie mowa
                    if not talking:
                        speaker.feed(msg)
                    continue
                m = json.loads(msg)
                kind = m["type"]
                if tunnel and await tunnel.on_text(m):
                    continue
                if kind == "card":
                    print(f"\n┌ {m['title']}\n" + "\n".join(f"│ {line}" for line in m["lines"]) + "\n└")
                elif kind == "caption":
                    print(m["delta"], end="", flush=True)
                elif kind == "interrupted":
                    speaker.clear()
                elif kind == "state":
                    print(f"\n[{m['state']}]")
                elif kind == "turn_complete":
                    print("\n[done]")

        async def send_mic() -> None:
            while True:
                await ws.send(await mic_q.get())

        async def keyboard() -> None:
            nonlocal talking
            while True:
                await loop.run_in_executor(None, input)
                if not talking:
                    speaker.clear()  # barge in
                    await ws.send(json.dumps({"type": "ptt_start"}))
                    talking = True
                    print("[listening… press Enter to send]")
                else:
                    talking = False
                    await asyncio.sleep(0.05)  # let the last mic block flush
                    await ws.send(json.dumps({"type": "ptt_end"}))

        await asyncio.gather(receive(), send_mic(), keyboard())


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default="127.0.0.1")
    psk = os.environ.get("BIBO_SIM_PSK", "")
    p.add_argument("--port", type=int, default=int(os.environ.get("BIBO_TLS_PORT" if psk else "BIBO_PORT",
                                                                  "8443" if psk else "8765")))
    p.add_argument("--token", default=os.environ.get("BIBO_DEVICE_TOKEN", ""))
    p.add_argument("--mic", help="input device name or index (see --list-devices)")
    p.add_argument("--speaker", help="output device name or index")
    p.add_argument("--list-devices", action="store_true")
    args = p.parse_args()
    if args.list_devices:
        print(sd.query_devices())
        return
    as_device = lambda v: int(v) if v and v.isdigit() else v  # noqa: E731
    sd.default.device = (as_device(args.mic), as_device(args.speaker))
    try:
        # Telewizor bierzemy z tego samego .env co przekaznik: symulator udaje Sticka, ktory go ma.
        asyncio.run(run(args.host, args.port, args.token, psk,
                        os.environ.get("BIBO_TV_HOST", ""), os.environ.get("BIBO_TV_MAC", "")))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
