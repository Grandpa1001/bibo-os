#!/usr/bin/env python3
"""Ustaw Wi-Fi i konfigurację Sticka po USB, bez przeglądarki.

Firmware Bibo przyjmuje Wi-Fi tylko przez Improv Wi-Fi (binarne ramki po serialu), a resztę przez
linie `bibo-config {json}` (od firmware'u 0.19). Protokół Improv przeniesiony
z dawnego flashera w przeglądarce (`docs/flash/improv.js`, usunięty).

Hasło Wi-Fi jest wczytywane przez getpass, więc nie pojawia się na ekranie ani w historii powłoki,
i nie jest nigdzie zapisywane — leci wprost do urządzenia.

    uv run --with pyserial tools/provision_stick.py --port /dev/cu.usbmodem101 wifi
    uv run --with pyserial tools/provision_stick.py --port /dev/cu.usbmodem101 get
    uv run --with pyserial tools/provision_stick.py --port /dev/cu.usbmodem101 config '{"relay": ""}'
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time

try:
    import serial  # pyserial
except ImportError:
    sys.exit("Brak pyserial. Uruchom: uv run --with pyserial tools/provision_stick.py ...")

HEADER = b"IMPROV"
VERSION = 1
TYPE_STATE, TYPE_ERROR, TYPE_RPC, TYPE_RESULT = 0x01, 0x02, 0x03, 0x04
CMD_WIFI_SETTINGS, CMD_GET_STATE, CMD_GET_INFO = 0x01, 0x02, 0x03

STATE = {0x02: "gotowy do konfiguracji", 0x03: "łączy się", 0x04: "połączony"}
ERROR = {0x00: None, 0x01: "nieprawidłowe żądanie", 0x02: "nieznane żądanie",
         0x03: "nie udało się połączyć z tą siecią", 0xFE: "przekroczony czas", 0xFF: "nieznany błąd"}


def rpc(command: int, strings: list[str] = []) -> bytes:
    payload = bytearray()
    for s in strings:
        b = s.encode()
        payload.append(len(b))
        payload += b
    data = bytes([command, len(payload)]) + bytes(payload)
    frame = bytearray(HEADER) + bytes([VERSION, TYPE_RPC, len(data)]) + data
    frame.append(sum(frame) & 0xFF)
    return bytes(frame)


def frames(buf: bytearray) -> list[tuple[int, bytes]]:
    """Wyjmij z bufora kompletne ramki Improv; resztę zostaw w buforze."""
    out: list[tuple[int, bytes]] = []
    i = 0
    while i < len(buf):
        if buf[i] != HEADER[0]:
            i += 1
            continue
        if len(buf) - i < len(HEADER) + 4:
            break
        if bytes(buf[i:i + len(HEADER)]) != HEADER:
            i += 1
            continue
        length = buf[i + 8]
        if len(buf) - i < 10 + length:
            break
        frame = bytes(buf[i:i + 10 + length])
        if sum(frame[:9 + length]) & 0xFF == frame[9 + length]:
            out.append((frame[7], frame[9:9 + length]))
        i += 10 + length
    del buf[:i]
    return out


def result_strings(data: bytes) -> list[str]:
    # data[0] to numer komendy, data[1] to długość ładunku; napisy zaczynają się dopiero od data[2].
    # Pominięcie tylko pierwszego bajtu brało długość ładunku za długość napisu i zwracało wszystko
    # zlepione w jeden ciąg.
    out, i = [], 2
    while i < len(data):
        n = data[i]
        out.append(data[i + 1:i + 1 + n].decode(errors="replace"))
        i += 1 + n
    return out


def pump(ser: serial.Serial, buf: bytearray, seconds: float) -> list[tuple[int, bytes]]:
    got: list[tuple[int, bytes]] = []
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        chunk = ser.read(256)
        if chunk:
            buf += chunk
            got += frames(buf)
        else:
            time.sleep(0.05)
    return got


def describe(kind: int, data: bytes) -> str:
    if kind == TYPE_STATE:
        return f"stan: {STATE.get(data[0], hex(data[0]))}"
    if kind == TYPE_ERROR:
        return f"BŁĄD: {ERROR.get(data[0], hex(data[0]))}"
    if kind == TYPE_RESULT:
        return "wynik: " + ", ".join(result_strings(data))
    return f"ramka typu {kind}: {data!r}"


def cmd_wifi(ser: serial.Serial) -> int:
    buf = bytearray()
    ser.write(rpc(CMD_GET_INFO))
    for kind, data in pump(ser, buf, 2.0):
        print("  ", describe(kind, data))
    ser.write(rpc(CMD_GET_STATE))
    seen = pump(ser, buf, 2.0)
    for kind, data in seen:
        print("  ", describe(kind, data))
    if not seen:
        print("Urządzenie nie odpowiedziało na Improv. Czy firmware Bibo jest wgrany i działa?")
        return 1

    ssid = input("Nazwa sieci Wi-Fi (SSID): ").strip()
    if not ssid:
        return 1
    password = getpass.getpass("Hasło (nie będzie widoczne): ")
    print(f"Wysyłam ustawienia i czekam, aż Stick się połączy z '{ssid}'...")
    ser.write(rpc(CMD_WIFI_SETTINGS, [ssid, password]))

    until = time.monotonic() + 45
    while time.monotonic() < until:
        for kind, data in pump(ser, buf, 1.0):
            print("  ", describe(kind, data))
            if kind == TYPE_STATE and data[0] == 0x04:
                print("Połączony. Stick zapisał tę sieć.")
                return 0
            if kind == TYPE_ERROR and data[0] != 0x00:
                return 2
    print("Minął czas oczekiwania. Stick zapisuje sieć tylko po udanym połączeniu.")
    return 3


PREFIX = "bibo-config"


def cmd_config(ser: serial.Serial, payload: str) -> int:
    ser.write(f"{PREFIX} {payload}\n".encode())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        line = ser.readline().decode(errors="replace").strip()
        if not line:
            continue
        print("  ", line)
        if line.startswith(PREFIX):
            try:
                print(json.dumps(json.loads(line[len(PREFIX):].strip()), indent=2, ensure_ascii=False))
            except ValueError:
                pass
            return 0
    print(f"Brak odpowiedzi na {PREFIX}.")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("action", choices=["wifi", "get", "config"])
    ap.add_argument("payload", nargs="?", default=None)
    a = ap.parse_args()

    with serial.Serial(a.port, a.baud, timeout=0.2) as ser:
        time.sleep(0.3)
        ser.reset_input_buffer()
        if a.action == "wifi":
            return cmd_wifi(ser)
        if a.action == "get":
            return cmd_config(ser, '{"get": true}')
        if not a.payload:
            ap.error("config wymaga argumentu z JSON-em")
        return cmd_config(ser, a.payload)


if __name__ == "__main__":
    sys.exit(main())
