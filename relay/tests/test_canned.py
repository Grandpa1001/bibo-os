"""Nagrane zapowiedzi: co Bibo mowi, gdy polecenie sie wlecze."""

import asyncio

from bibo_relay import canned


def test_wolne_polecenia_maja_co_powiedziec():
    assert canned.line_for("tv_power", {"state": "on"}).slug == "tv-budze"
    assert canned.line_for("tv_power", {"state": "off"}).slug == "tv-wylaczam"
    assert canned.line_for("tv_app", {"app": "netflix"}).slug == "tv-wlaczam"
    assert canned.line_for("tv_youtube", {"query": "lofi"}).slug == "yt-szukam"


def test_tv_power_bez_argumentu_zaklada_wlaczanie():
    """Model potrafi pominac argument; wlaczanie jest tym dlugim, wiec na nie stawiamy."""
    assert canned.line_for("tv_power").slug == "tv-budze"


def test_reszta_narzedzi_nie_gada():
    for name in ("save_note", "list_notes", "ask_agent", "check_inbox", "remind"):
        assert canned.line_for(name) is None, name


def test_przy_kilku_narzedziach_zapowiada_jedno():
    class FC:
        def __init__(self, name, args=None):
            self.name, self.args = name, args or {}

    assert canned.first_line([FC("save_note"), FC("tv_app", {"app": "max"})]).slug == "tv-wlaczam"
    assert canned.first_line([FC("save_note"), FC("list_notes")]) is None


def test_zapowiedz_nagrywa_sie_raz(tmp_path, monkeypatch):
    """Drugie wywolanie ma czytac z dysku, nie placic za synteze."""
    syntez = {"ile": 0}

    async def fake_speak(client, model, voice, text, style=None, loudness=0.6):
        syntez["ile"] += 1
        yield b"\x01\x02" * 100

    monkeypatch.setattr(canned.cascade, "speak", fake_speak)
    glos = canned.Voice(None, "model", "voice", None, 0.6, tmp_path)
    line = canned.LINES["tv_app"]

    pierwszy = asyncio.run(glos.pcm(line))
    assert syntez["ile"] == 1
    assert (tmp_path / "zapowiedzi" / "tv-wlaczam.pcm").exists()

    swiezy_glos = canned.Voice(None, "model", "voice", None, 0.6, tmp_path)  # jak po restarcie
    assert asyncio.run(swiezy_glos.pcm(line)) == pierwszy
    assert syntez["ile"] == 1, "nagranie z dysku ma wystarczyc"


def test_polegla_synteza_nie_blokuje_polecenia(tmp_path, monkeypatch):
    """Zapowiedz to uprzejmosc, nie warunek: brak glosu nie moze wstrzymac wlaczenia telewizora."""
    async def padnij(*a, **kw):
        raise RuntimeError("TTS padl")
        yield b""  # pragma: no cover

    monkeypatch.setattr(canned.cascade, "speak", padnij)
    glos = canned.Voice(None, "model", "voice", None, 0.6, tmp_path)
    assert asyncio.run(glos.pcm(canned.LINES["tv_youtube"])) == b""


def test_zapowiedz_czeka_krocej_niz_trwa_polecenie():
    """Gdyby prog byl wyzszy niz zwykle polecenie, zapowiedzi nie uslyszalby nikt."""
    assert 0.5 <= canned.AFTER_S <= 3


def test_ogon_krotszy_niz_okno_nie_wywala_syntezy():
    """Znalezione na zywym TTS: wypowiedz, ktorej dlugosc nie dzieli sie na okna, szla w calosci do kosza.

    Gemini oddaje zwykle cale 20 ms ramki, czyli dokladnie jedno okno kompresora - ale nie zawsze.
    Przy 5 ms ogonie `reshape` leciał ValueError, `speak()` przerywalo sie na ostatnim kawalku,
    a sesja mowila "Zabrakło mi głosu" zamiast odpowiedzi.
    """
    from bibo_relay.cascade import Mastering

    m = Mastering()
    pelne = m.feed(b"\x10\x27" * 480 * 3)      # trzy pelne okna
    ogon = m.feed(b"\x10\x27" * 240)           # pol okna: zostaje w zapasie
    assert len(pelne) == 480 * 3 * 2 and ogon == b""
    domkniecie = m.finish()                     # tu wczesniej bylo ValueError
    assert len(domkniecie) > 240 * 2            # ogon plus cisza na koniec
