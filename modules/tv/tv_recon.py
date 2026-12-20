"""Rozpoznanie telewizora LG przez SSAP: parowanie i zrzut tego, co umie.

    python tv_recon.py <ip> [--port 3000] [--key-file klucz.txt]

Przy pierwszym uruchomieniu telewizor pokazuje pytanie - trzeba je przyjac pilotem. Klucz laduje
w pliku i przy kolejnych uruchomieniach nie ma juz zadnego pytania. Klucz i zrzut (tv_dump.json)
laduja w local/, ktore jest poza gitem; klucz idzie do BIBO_TV_KEY w .env przekaznika.
"""

import argparse
import asyncio
import json
import pathlib
import ssl
import sys

import websockets

# Kanoniczny manifest, ten sam, ktorego uzywaja wszystkie biblioteki (aiowebostv/handshake.py).
SIGNATURE = (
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
    "signatures": [{"signature": SIGNATURE, "signatureVersion": 1}],
    "signed": {
        "appId": "com.lge.test",
        "created": "20140509",
        "localizedAppNames": {"": "LG Remote App", "ko-KR": "리모컨 앱", "zxx-XX": "ЛГ Rэмotэ AПП"},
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

# Tylko odczyty - rozpoznanie niczego nie przestawia w telewizorze.
QUERIES = [
    ("aplikacje", "ssap://com.webos.applicationManager/listLaunchPoints"),
    ("dzwiek", "ssap://audio/getStatus"),
    ("zasilanie", "ssap://com.webos.service.tvpower/power/getPowerState"),
    ("wejscia", "ssap://tv/getExternalInputList"),
    ("uslugi", "ssap://api/getServiceList"),
    ("na wierzchu", "ssap://com.webos.applicationManager/getForegroundAppInfo"),
]


async def recon(ip: str, port: int, key_file: pathlib.Path, wait_s: int) -> int:
    url = f"{'wss' if port == 3001 else 'ws'}://{ip}:{port}"
    kwargs = {"max_size": 8 * 1024 * 1024, "ping_interval": None}
    if port == 3001:
        ctx = ssl.create_default_context()  # telewizor ma certyfikat sam sobie wystawiony
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        kwargs["ssl"] = ctx

    print(f"-> lacze sie z {url}")
    async with websockets.connect(url, **kwargs) as ws:
        key = key_file.read_text().strip() if key_file.exists() else None
        payload = {"forcePairing": False, "pairingType": "PROMPT", "manifest": MANIFEST}
        if key:
            payload["client-key"] = key
            print("-> mam juz klucz, loguje sie nim")
        else:
            print(f"-> PRZYJMIJ PYTANIE NA TELEWIZORZE (czekam do {wait_s} s)")
        await ws.send(json.dumps({"type": "register", "id": "register_0", "payload": payload}))

        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=wait_s)
            msg = json.loads(raw)
            if msg.get("type") == "response" and msg.get("payload", {}).get("pairingType") == "PROMPT":
                continue  # "czekam na przyjecie"
            if msg.get("type") == "registered":
                new = msg["payload"]["client-key"]
                if new != key:
                    key_file.write_text(new + "\n")
                    key_file.chmod(0o600)
                    print(f"-> sparowane, klucz zapisany w {key_file} ({new[:4]}...{new[-4:]})")
                else:
                    print("-> zalogowane starym kluczem")
                break
            if msg.get("type") == "error":
                print(f"!! telewizor odmowil: {msg.get('error')}")
                return 1

        out = {}
        for n, (label, uri) in enumerate(QUERIES, start=1):
            await ws.send(json.dumps({"type": "request", "id": f"q{n}", "uri": uri}))
            try:
                reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            except asyncio.TimeoutError:
                print(f"!! {label}: brak odpowiedzi")
                continue
            out[label] = reply.get("payload", reply)
            print(f"-> {label}: ok")

    dump = key_file.parent / "tv_dump.json"
    dump.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(f"\nzrzut: {dump}")

    apps = out.get("aplikacje", {}).get("launchPoints", [])
    print(f"\n{len(apps)} aplikacji:\n")
    for a in sorted(apps, key=lambda x: (x.get("title") or "").lower()):
        print(f"  {a.get('title', '?'):<28} {a.get('id', '?')}")
    audio = out.get("dzwiek", {})
    print(f"\nglosnosc: {audio.get('volume')}  wyciszenie: {audio.get('mute')}")
    print(f"zasilanie: {out.get('zasilanie', {}).get('state')}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ip")
    ap.add_argument("--port", type=int, default=3000)
    ap.add_argument("--key-file", type=pathlib.Path,
                    default=pathlib.Path(__file__).parent / "local" / "tv_client_key.txt")
    ap.add_argument("--wait", type=int, default=90)
    args = ap.parse_args()
    try:
        return asyncio.run(recon(args.ip, args.port, args.key_file, args.wait))
    except asyncio.TimeoutError:
        print("!! telewizor nie odpowiedzial w czasie (pytanie nieprzyjete?)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
