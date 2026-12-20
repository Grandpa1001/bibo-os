import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from bibo_relay import tools
from bibo_relay.config import Account, Settings
from bibo_relay.tools import registry

SETTINGS = Settings(
    gemini_api_key="x", device_token="t", model="gemini-3.8-live", voice="Algenib",
    host="127.0.0.1", port=8765, data_dir=Path("."), notes_dir=Path("."), idle_close_s=300,
    account=Account(home_name="Warszawa", home_lat=52.2297, home_lon=21.0122),
)


@pytest.fixture
def ctx(tmp_path):
    s = replace(SETTINGS, data_dir=tmp_path, notes_dir=tmp_path / "notes")
    store = tools.NotesStore(tmp_path / "bibo.db", s.notes_dir)
    return tools.ToolContext(settings=s, http=httpx.AsyncClient(), notes=store)


def test_declarations_are_well_formed():
    decls = {d["name"]: d for d in tools.declarations()}
    assert {"save_note", "list_notes", "start_trip", "end_trip"} <= decls.keys()
    # Bibo nie ma narzędzi do danych: pogoda idzie przez wyszukiwanie albo do Hermesa.
    assert not {"get_weather", "get_sun_times", "get_tides", "find_parking"} & decls.keys()
    for d in decls.values():
        assert d["description"] and d["parameters"]["type"] == "OBJECT"
        for req in d["parameters"].get("required", []):
            assert req in d["parameters"]["properties"]


def test_live_config_validates():
    from bibo_relay.session import BiboSession

    session = BiboSession.__new__(BiboSession)
    session.settings = SETTINGS
    session.hub = None
    cfg = session._live_config()
    assert cfg.realtime_input_config.automatic_activity_detection.disabled is True
    assert len(cfg.tools[1].function_declarations) == len(tools.declarations(with_agent=False))  # no Hermes


def test_card_truncates():
    c = tools.card("A very long title that will not fit", ["x" * 40] * 8)
    assert len(c["title"]) == registry.CARD_TITLE_CHARS
    assert len(c["lines"]) == registry.CARD_MAX_LINES
    assert all(len(line) == registry.CARD_LINE_CHARS for line in c["lines"])


def test_short_time():
    assert registry.short_time(datetime(2026, 9, 24, 0, 5)) == "0:05"
    assert registry.short_time(datetime(2026, 9, 24, 16, 12)) == "16:12"


def test_call_filters_unknown_args_and_reports_errors(ctx):
    r = asyncio.run(tools.call("list_notes", {"trip": "Nope", "bogus": 1}, ctx))
    assert "error" in r.data and r.card
    r = asyncio.run(tools.call("no_such_tool", {}, ctx))
    assert "error" in r.data


def test_notes_roundtrip(ctx):
    asyncio.run(tools.call("start_trip", {"name": "Pigeon Point Oct"}, ctx))
    r = asyncio.run(tools.call("save_note", {"text": "f/11 1/4s 10-stop ND at the lighthouse", "tags": ["Long Exposure"]}, ctx))
    assert r.data["trip"] == "Pigeon Point Oct" and r.data["notes_in_trip"] == 1
    md = ctx.notes.markdown_path("Pigeon Point Oct").read_text()
    assert md.startswith("# Pigeon Point Oct") and "10-stop ND" in md and "#long-exposure" in md
    r = asyncio.run(tools.call("end_trip", {}, ctx))
    assert r.data["notes"] == 1
    r = asyncio.run(tools.call("save_note", {"text": "buy more leader line"}, ctx))
    assert r.data["trip"] == "Inbox"


def test_screen_text_keeps_polish_folds_the_rest():
    """Stick rysuje ASCII plus dziewięć polskich liter: te mają dojść nietknięte, reszta złożona.

    Ogonki dorysowuje firmware (firmware/src/pltext.cpp), więc przekaźnik ich już nie ścina.
    """
    from bibo_relay.screen import screen_text

    assert screen_text("It’s 68°F at Año Nuevo — nice…") == "It's 68F at Ano Nuevo - nice..."
    # Polskie litery przechodzą bez zmian, razem z wielkimi.
    assert screen_text("Słucham? Co mogę dla ciebie zrobić?") == "Słucham? Co mogę dla ciebie zrobić?"
    assert screen_text("Łódź, Wrocław, Gdańsk, Kraków") == "Łódź, Wrocław, Gdańsk, Kraków"
    assert screen_text("ŁÓDŹ ŻÓŁW ŹDŹBŁO") == "ŁÓDŹ ŻÓŁW ŹDŹBŁO"
    # Litera, której Stick nie umie, dalej idzie jako podstawa albo znika: nie udajemy, że ją ma.
    assert screen_text("Ø, đ, ß, 日本") == "O, d, ss, "
    # Długość się nie zmienia: każda polska litera zostaje jedną literą, nie dwuznakiem.
    for s in ("zażółć gęślą jaźń", "ZAŻÓŁĆ GĘŚLĄ JAŹŃ"):
        assert screen_text(s) == s


def test_note_card_is_happy_camera(ctx):
    r = asyncio.run(tools.call("save_note", {"text": "golden hour at Pigeon Point"}, ctx))
    assert "icon" not in r.card and r.card["mood"] == "happy"


def test_resolve_day():
    from datetime import date

    from bibo_relay.tools.days import describe_day, resolve_day

    thu = date(2026, 9, 24)
    assert resolve_day(None, thu) == thu
    assert resolve_day("tonight", thu) == thu
    assert resolve_day("tomorrow morning", thu) == date(2026, 9, 25)
    assert resolve_day("day after tomorrow", thu) == date(2026, 9, 26)
    assert resolve_day("Saturday", thu) == date(2026, 9, 26)
    assert resolve_day("thursday", thu) == thu
    assert resolve_day("next Thursday", thu) == date(2026, 10, 1)
    assert resolve_day("2026-09-30", thu) == date(2026, 9, 30)
    with pytest.raises(tools.ToolError):
        resolve_day("whenever", thu)
    # Polskie słowa, w formach odmienionych, bo tak je przekaże Gemini.
    assert resolve_day("jutro", thu) == date(2026, 9, 25)
    assert resolve_day("pojutrze", thu) == date(2026, 9, 26)       # zawiera "jutr", nie może dać +1
    assert resolve_day("w sobotę", thu) == date(2026, 9, 26)
    assert resolve_day("na piątek", thu) == date(2026, 9, 25)
    assert resolve_day("do środy", thu) == date(2026, 9, 30)
    assert resolve_day("dziś", thu) == thu
    assert resolve_day("dzisiaj wieczorem", thu) == thu
    assert resolve_day("czwartek", thu) == thu
    assert resolve_day("w przyszły czwartek", thu) == date(2026, 10, 1)
    assert resolve_day("za 3 dni", thu) == date(2026, 9, 27)
    with pytest.raises(tools.ToolError):
        resolve_day("kiedykolwiek", thu)
    # Tytuły kart po polsku i bez ogonków — font Sticka rysuje tylko ASCII.
    assert describe_day(thu, thu) == "dzis"
    assert describe_day(date(2026, 9, 25), thu) == "jutro"
    assert describe_day(date(2026, 9, 26), thu) == "sob 26.9"
    assert describe_day(date(2026, 9, 26), thu).isascii()
    # Regressions: substrings used to win ("sun-day after-noon", "to-day after-noon", "this saturday").
    assert resolve_day("sunday afternoon", thu) == date(2026, 9, 27)
    assert resolve_day("today afternoon", thu) == thu
    assert resolve_day("this saturday", thu) == date(2026, 9, 26)
    assert resolve_day("this evening", thu) == thu


def test_resolve_day_understands_polish():
    from datetime import date

    from bibo_relay.tools.days import resolve_day
    thu = date(2026, 9, 24)
    assert resolve_day("w sobotę", thu) == date(2026, 9, 26)
    assert resolve_day("pojutrze", thu) == date(2026, 9, 26)
    assert resolve_day("w przyszły czwartek", thu) == date(2026, 10, 1)


def test_power_estimates(tmp_path):
    from bibo_relay.power import PowerLog, Segment, mah_between, sleep_estimate_ma, soc

    assert soc(4200) == 100 and soc(3000) == 0 and 45 < soc(3830) < 50
    assert abs(mah_between(4200, 3270) - 250) < 1e-6
    assert sleep_estimate_ma(600, 3900, 3890) is None                    # under an hour: too short
    assert 0 < sleep_estimate_ma(8 * 3600, 3950, 3930) < 2               # 20 mV overnight ~ 1 mA
    seg = Segment(("d", "idle", "90", "True"), [i * 60 for i in range(31)], [3950 - i for i in range(31)])
    minutes, ma = seg.estimate()
    assert minutes == 30 and 15 < ma < 25                                # 30 mV in 30 min near 3.93 V = ~19 mA
    PowerLog(tmp_path).write("bibo-1", "report", {"mode": "idle", "mv": 3900, "bogus": 1})
    assert (tmp_path / "power.csv").read_text().splitlines()[0].startswith("ts,device,kind,mode")
    # A device can't inject formulas, override the timestamp or crash the writer.
    clean = PowerLog(tmp_path).write("bibo-1", "report", {"mode": "=HYPERLINK(x)", "ts": "0", "device": "x",
                                                        "kind": "y", "mv": "3900; rm", "rssi": float("nan")})
    assert clean == {"mode": "HYPERLINKx"}
    assert "=" not in (tmp_path / "power.csv").read_text()


def test_opus_bundle_roundtrip():
    from bibo_relay import opus

    packets = [bytes([i]) * (50 + i) for i in range(120)]
    messages = opus.bundle(packets)
    assert len(messages) > 1 and all(m[0] == opus.KIND_OPUS and len(m) <= opus.MAX_BUNDLE_BYTES for m in messages)
    assert [p for m in messages for p in opus.unbundle(m)] == packets
    assert opus.unbundle(bytes([opus.KIND_OPUS, 200, 0, 1, 2])) == []  # truncated: dropped, no crash


def test_opus_codec_roundtrip():
    import numpy as np

    from bibo_relay import opus

    enc, dec = opus.Encoder(16000, 24000), opus.Decoder(16000)
    tone = (np.sin(2 * np.pi * 440 * np.arange(16000) / 16000) * 8000).astype(np.int16).tobytes()
    packets = enc.encode(tone[:15000]) + enc.encode(tone[15000:]) + enc.flush()
    assert len(packets) == 50                                   # 1 s in 20 ms packets
    assert sum(map(len, packets)) * 8 < 40000                   # ~24 kbit/s, vs 256 kbit/s PCM
    pcm = b"".join(dec.decode(p) for p in packets)
    assert abs(len(pcm) // 2 - 16000) < 800                     # back to ~1 s at 16 kHz
    dec.decode(b"\xff\x00garbage")                             # corrupt packets never raise


def test_psk_link_round_trip_and_rejections():
    """The encrypted Stick link: the right key talks; a wrong key, an unknown device or plain TCP never
    reach the WebSocket handler."""
    import ssl as ssl_mod

    import pytest
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from bibo_relay import tls

    good = bytes(range(32))
    ctx = tls.server_context({"bibo-test": good})
    reached = []

    async def handler(ws):
        reached.append(ws.request.path)
        await ws.send(await ws.recv())

    async def go():
        async with serve(handler, "127.0.0.1", 0, ssl=ctx) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"wss://127.0.0.1:{port}/ws", ssl=tls.client_context("bibo-test", good)) as ws:
                cipher = ws.transport.get_extra_info("ssl_object").cipher()[0]
                await ws.send("hi")
                assert await ws.recv() == "hi"
            for identity, key in (("bibo-test", bytes(32)), ("stranger", good)):
                with pytest.raises((ssl_mod.SSLError, OSError, EOFError)):
                    async with connect(f"wss://127.0.0.1:{port}/ws", ssl=tls.client_context(identity, key),
                                       open_timeout=5):
                        pass
            with pytest.raises(Exception):  # plain ws:// to the TLS port
                async with connect(f"ws://127.0.0.1:{port}/ws", open_timeout=5):
                    pass
            return cipher

    cipher = asyncio.run(go())
    assert cipher.startswith("ECDHE-PSK") and reached == ["/ws"]


def test_psk_parsing():
    import pytest

    from bibo_relay import tls

    key = "ab" * 32
    assert tls.parse_psks(f"bibo-4514:{key}, bibo-sim:{key}") == {"bibo-4514": bytes.fromhex(key),
                                                               "bibo-sim": bytes.fromhex(key)}
    assert tls.parse_psks("") == {}
    for bad in (f"bibo:{'ab' * 16}", "bibo:nothex", f"bad name:{key}", f":{key}"):
        with pytest.raises(ValueError):
            tls.parse_psks(bad)


def test_token_only_needed_without_tls():
    """A Stick on the encrypted link is identified by its key: no shared token. Plain ws:// still needs it."""
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from bibo_relay import tls
    from bibo_relay.server import device_authorized

    key = bytes(range(32))
    results = {}

    def handler_for(name):
        async def handler(ws):
            results[name] = device_authorized(ws, "Bearer right-token")
            await ws.close()
        return handler

    async def go():
        async with serve(handler_for("tls, no token"), "127.0.0.1", 0, ssl=tls.server_context({"bibo-t": key})) as s:
            port = s.sockets[0].getsockname()[1]
            async with connect(f"wss://127.0.0.1:{port}/ws", ssl=tls.client_context("bibo-t", key)) as ws:
                await ws.wait_closed()
        for name, header in (("plain, no token", {}), ("plain, wrong token", {"Authorization": "Bearer nope"}),
                             ("plain, right token", {"Authorization": "Bearer right-token"})):
            async with serve(handler_for(name), "127.0.0.1", 0) as s:
                port = s.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}/ws", additional_headers=header) as ws:
                    await ws.wait_closed()

    asyncio.run(go())
    assert results == {"tls, no token": True, "plain, no token": False, "plain, wrong token": False,
                       "plain, right token": True}


def test_device_token_is_optional(monkeypatch):
    """A relay whose Sticks all paired needs no token: plain ws:// then admits nobody, even a blank header."""
    from bibo_relay import config
    from bibo_relay.server import device_authorized

    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.delenv("BIBO_DEVICE_TOKEN", raising=False)
    assert config.load_settings().device_token is None
    monkeypatch.setenv("BIBO_DEVICE_TOKEN", "change-me")
    with pytest.raises(SystemExit):
        config.load_settings()

    class PlainWs:  # no TLS on the transport
        transport = type("T", (), {"get_extra_info": staticmethod(lambda name: None)})()
        request = type("R", (), {"headers": {"Authorization": ""}})()

    assert device_authorized(PlainWs(), None) is False


def test_relay_announcement_record():
    """What a Stick looking for `_bibo._tcp` gets: the LAN address, the encrypted port, tls=1 and the path."""
    import socket

    from bibo_relay.discovery import SERVICE, service_info

    info = service_info("192.168.1.50", 8443, True, "0.13.0", hostname="homeserver.lan")
    assert info.type == SERVICE == "_bibo._tcp.local."
    assert info.name == "Bibo relay on homeserver._bibo._tcp.local." and info.server == "homeserver.local."
    assert info.port == 8443 and info.addresses == [socket.inet_aton("192.168.1.50")]
    assert info.properties == {b"v": b"0.13.0", b"tls": b"1", b"path": b"/ws"}
    assert service_info("10.0.0.2", 8765, False, "x").properties[b"tls"] == b"0"


def test_account_settings_come_from_one_place():
    """Ustawienia konta (dom, Hermes, telewizor) czyta tylko load_account; reszta siedzi w Settings."""
    from bibo_relay.config import load_account

    a = load_account({"BIBO_HOME_LAT": "52.2", "BIBO_HOME_LON": "21.0", "BIBO_TV_HOST": "192.168.1.50",
                      "HERMES_URL": "http://hermes:8642"})
    assert (a.home_lat, a.home_lon, a.tv_host, a.hermes_url) == (52.2, 21.0, "192.168.1.50", "http://hermes:8642")
    assert load_account({}) == Account()
    with pytest.raises(SystemExit):
        load_account({"BIBO_MCP_TOKEN": "za-krotki"})


def test_time_is_polish_even_on_a_utc_server():
    """Serwer stoi w UTC, a godziny w rozmowie, na kartach i na zegarze Sticka maja byc polskie."""
    import os
    import time as _time
    from datetime import datetime, timezone

    from bibo_relay.config import apply_timezone
    from bibo_relay.session import clock_message

    old = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC"
        _time.tzset()
        apply_timezone("Europe/Warsaw")
        winter = datetime(2026, 12, 20, 16, 8, tzinfo=timezone.utc).timestamp()
        summer = datetime(2026, 7, 1, 16, 8, tzinfo=timezone.utc).timestamp()
        assert datetime.fromtimestamp(winter).strftime("%H:%M") == "17:08"
        assert clock_message(winter) == {"type": "clock", "epoch": int(winter), "offset_s": 3600}
        assert clock_message(summer)["offset_s"] == 7200
        with pytest.raises(SystemExit):
            apply_timezone("Mars/Olympus")
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        _time.tzset()
