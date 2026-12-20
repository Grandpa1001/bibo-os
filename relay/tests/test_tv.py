"""Logika sterowania telewizorem, ktora da sie sprawdzic bez telewizora."""

import asyncio

import pytest

from bibo_relay import lgtv, youtube


# ---- nazwy aplikacji -------------------------------------------------------

@pytest.mark.parametrize("said, app_id", [
    ("netflix", "netflix"),
    ("youtube", "youtube.leanback.v4"),
    ("yt", "youtube.leanback.v4"),
    ("max", "com.wbd.stream"),
    ("hbo max", "com.wbd.stream"),
    ("HBO Max", "com.wbd.stream"),
    ("player", "com.accedo.videa.tvn"),
    ("tvn", "com.accedo.videa.tvn"),
    ("disney+", "com.disney.disneyplus-prod"),
    ("canal+", "canalplus"),
    ("tvp vod", "pl.tvp.vod.smarttv"),
    ("spotify", "spotify-beehive"),
    ("  Spotify  ", "spotify-beehive"),
])
def test_nazwa_po_ludzku_daje_appid(said, app_id):
    assert lgtv.resolve(said) == app_id


@pytest.mark.parametrize("said", ["fortnite", "hdmi 1", "ustawienia", ""])
def test_nieznana_aplikacja_nie_jest_zgadywana(said):
    """Lepiej powiedziec 'nie znam', niz uruchomic cokolwiek innego."""
    assert lgtv.resolve(said) is None


def test_wejscia_hdmi_sa_poza_biala_lista():
    for app_id in lgtv.APPS:
        assert not app_id.startswith("com.webos.app.")


# ---- budzenie --------------------------------------------------------------

def test_magic_packet_ma_ksztalt_z_normy():
    packet = lgtv.magic_packet("00:11:22:33:44:55")
    assert len(packet) == 6 + 16 * 6
    assert packet[:6] == b"\xff" * 6
    assert packet[6:12] == bytes.fromhex("001122334455")
    assert packet[6:12] * 16 == packet[6:]


def test_magic_packet_przyjmuje_myslniki():
    assert lgtv.magic_packet("00-11-22-33-44-55") == lgtv.magic_packet("00:11:22:33:44:55")


def test_rozgloszenie_podsieci():
    assert lgtv._broadcast_of("192.168.1.50") == "192.168.1.255"
    assert lgtv._broadcast_of("10.0.0.5") == "10.0.0.255"
    assert lgtv._broadcast_of("nazwa.local") == "255.255.255.255"


# ---- sufit glosnosci -------------------------------------------------------

def test_sufit_glosnosci_przycina(monkeypatch):
    """Prosba o 80 ma skonczyc sie na suficie, a nie na 80."""
    tv = lgtv.LgTv(host="x", key="k", volume_max=25)
    wyslane = {}

    async def fake_request(uri, payload=None, timeout=10):
        wyslane["uri"], wyslane["payload"] = uri, payload
        return {"returnValue": True}

    monkeypatch.setattr(tv, "request", fake_request)
    assert asyncio.run(tv.set_volume(80)) == 25
    assert wyslane["payload"] == {"volume": 25}
    assert asyncio.run(tv.set_volume(-5)) == 0


# ---- wyszukiwanie na YouTube ----------------------------------------------

def test_zbieranie_filmow_ze_strony():
    data = {"contents": [
        {"videoRenderer": {"videoId": "rFZHOHl-L8A",
                           "title": {"runs": [{"text": "lofi hip hop radio"}]},
                           "badges": [{"metadataBadgeRenderer": {"label": "LIVE"}}]}},
        {"videoRenderer": {"videoId": "h6A6vlv0mU4",
                           "title": {"runs": [{"text": "O.S.T.R. - A.B.C."}]}}},
        {"nieinteresujace": {"videoId": "to nie jest film"}},
    ]}
    found: list[youtube.Video] = []
    youtube._collect(data, found)
    assert [v.id for v in found] == ["rFZHOHl-L8A", "h6A6vlv0mU4"]
    assert found[0].live is True
    assert found[1].live is False
    assert found[1].title == "O.S.T.R. - A.B.C."


def test_zmyslone_id_jest_odrzucane():
    """Identyfikatorow nie zgadujemy: zle ID ma odbic sie o straznika, zanim pojdzie na telewizor."""
    cast = youtube.Cast("screen")
    for bad in ["abc", "abcdefghij", "ma spacje x", "jfKfPfyJRdk!"]:
        with pytest.raises(youtube.YouTubeError):
            asyncio.run(cast.play(bad))


def test_ksztalt_identyfikatora():
    assert youtube._ID.match("rFZHOHl-L8A")
    assert youtube._ID.match("h6A6vlv0mU4")
    assert not youtube._ID.match("abc")
    assert not youtube._ID.match("rFZHOHl-L8Ax")


def test_zrzut_dial_daje_screen_id():
    import re
    xml = ("<service><name>youtube.leanback.v4</name><state>running</state>"
           "<additionalData><screenId>abc123</screenId></additionalData></service>")
    assert re.search(r"<screenId>([^<]+)</screenId>", xml).group(1) == "abc123"


# ---- narzedzia, ktore widzi model ------------------------------------------

def test_model_dostaje_osiem_aplikacji_do_wyboru():
    """Model wybiera z listy, a nie wpisuje dowolne appId - inaczej odpalilby ustawienia telewizora."""
    from bibo_relay.tools.tv import APP_NAMES
    assert len(APP_NAMES) == 8
    decl = next(d for d in _declarations() if d["name"] == "tv_app")
    assert decl["parameters"]["properties"]["app"]["enum"] == APP_NAMES


def test_narzedzia_telewizora_sa_zarejestrowane():
    names = {d["name"] for d in _declarations()}
    assert {"tv_power", "tv_app", "tv_sound", "tv_playback", "tv_youtube"} <= names


def test_narzedzia_telewizora_licza_sie_jako_dzialanie():
    """Bibo ma potwierdzic raz i krotko, a nie opowiadac, co wlasnie klika."""
    from bibo_relay.tools.registry import ACTION_TOOLS
    assert {"tv_power", "tv_app", "tv_sound", "tv_playback", "tv_youtube"} <= ACTION_TOOLS


def test_bez_telewizora_persona_o_nim_milczy():
    """Zeby Bibo nie obiecywal pilota, ktorego nie ma."""
    from dataclasses import replace
    from datetime import datetime

    from bibo_relay.persona import system_prompt

    from .test_tools import SETTINGS
    bez = replace(SETTINGS, account=replace(SETTINGS.account, tv_host=None))
    assert "TV in the living room" not in system_prompt(bez, datetime.now(), None, None)
    z_tv = replace(SETTINGS, account=replace(SETTINGS.account, tv_host="192.168.1.50", tv_key="k", tv_volume_max=25))
    tekst = system_prompt(z_tv, datetime.now(), None, None)
    assert "TV in the living room" in tekst
    assert "ceiling (25)" in tekst
    assert "tv_youtube" not in tekst          # bez screenId nie ma filmow z frazy


def _declarations():
    from bibo_relay import tools
    return tools.declarations(with_agent=False)


# ---- tunel przez Sticka ------------------------------------------------------

def test_tunel_numeruje_od_jedynki_i_omija_zero():
    """Zero zostaje na komunikaty bez tunelu (np. blad budzenia), wiec id nigdy nie jest zerem."""
    from bibo_relay.tvtunnel import TvTunnel
    t = TvTunnel(None, None)
    kolejne = [t._next_id() for _ in range(256)]
    assert kolejne[:3] == [1, 2, 3]
    assert kolejne[254] == 255
    assert kolejne[255] == 1  # po 255 wraca do jedynki
    assert 0 not in kolejne


def test_tunel_nie_bierze_cudzych_ramek():
    """Mowa (0x02) i firmware (0x03) maja isc swoja droga, nie do telewizora."""
    from bibo_relay.tvtunnel import TvTunnel
    t = TvTunnel(None, None)
    assert asyncio.run(t.on_binary(b"\x02dzwiek")) is False
    assert asyncio.run(t.on_binary(b"\x03firmware")) is False
    assert asyncio.run(t.on_binary(b"")) is False
    # Ramka telewizora z nieznanym id jest nasza, ale nie ma dokad trafic: wyrzucamy ja po cichu.
    assert asyncio.run(t.on_binary(b"\x04\x09bajty")) is True


def test_tunel_bierze_tylko_swoje_komunikaty():
    from bibo_relay.tvtunnel import TvTunnel
    t = TvTunnel(None, None)
    assert asyncio.run(t.on_text({"type": "tv_woke", "packets": 12})) is True
    assert asyncio.run(t.on_text({"type": "card", "title": "x"})) is False
    assert asyncio.run(t.on_text({"type": "ptt_start"})) is False


def test_tunel_przenosi_bajty_w_obie_strony():
    """Bez telewizora i bez Sticka: sprawdzamy sama pompe i ramkowanie."""
    from bibo_relay.tvtunnel import KIND_TV, TvTunnel

    async def go():
        do_urzadzenia: list = []
        tunnel: TvTunnel | None = None

        async def send_text(obj):
            do_urzadzenia.append(obj)
            if obj["type"] == "tv_open":  # udajemy Sticka, ktory polaczyl sie z telewizorem
                await tunnel.on_text({"type": "tv_open", "id": obj["id"]})

        async def send_bin(frame):
            do_urzadzenia.append(frame)

        tunnel = TvTunnel(send_text, send_bin, "test")
        sock = await tunnel.socket(3001)
        assert do_urzadzenia[0] == {"type": "tv_open", "id": 1, "port": 3001}

        # w dol: co wpiszemy w gniazdo, ma wyjsc jako 0x04 + id + bajty
        sock.send(b"halo telewizorze")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if any(isinstance(x, bytes) for x in do_urzadzenia):
                break
        ramka = next(x for x in do_urzadzenia if isinstance(x, bytes))
        assert ramka == bytes([KIND_TV, 1]) + b"halo telewizorze"

        # w gore: ramka od telewizora ma wyjsc z gniazda czystymi bajtami
        await tunnel.on_binary(bytes([KIND_TV, 1]) + b"odpowiedz")
        sock.settimeout(1)
        assert sock.recv(64) == b"odpowiedz"

        await tunnel.close_all()
        sock.close()

    asyncio.run(go())


def test_tunel_mowi_wprost_gdy_telewizor_nie_odpowiada():
    from bibo_relay.lgtv import TvError
    from bibo_relay.tvtunnel import TvTunnel

    async def go():
        tunnel: TvTunnel | None = None

        async def send_text(obj):
            await tunnel.on_text({"type": "tv_error", "id": obj["id"], "error": "telewizor nie odpowiada"})

        tunnel = TvTunnel(send_text, None, "test")
        assert await tunnel.reachable() is False
        with pytest.raises(TvError, match="nie odpowiada"):
            await tunnel.socket(3001)

    asyncio.run(go())


# ---- co Bibo mowi, gdy cos pada ---------------------------------------------

class _Transport:
    """Atrapa drogi do telewizora: udaje, ze odpowiada albo ze pada w zadanym miejscu."""

    def __init__(self, *, reachable=True, socket_error=None, wake_result=0.0, delay=0.0):
        self._reachable, self._socket_error = reachable, socket_error
        self._wake_result, self._delay = wake_result, delay
        self.rownoczesnie, self.szczyt = 0, 0

    async def socket(self, port=3001):
        self.rownoczesnie += 1
        self.szczyt = max(self.szczyt, self.rownoczesnie)
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
            from bibo_relay.lgtv import TvError
            raise TvError(self._socket_error or "atrapa nie ma gniazda")
        finally:
            self.rownoczesnie -= 1

    async def reachable(self):
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._reachable

    async def wake(self, timeout_s=20):
        return self._wake_result


def _ctx(tunnel, tmp_path):
    from dataclasses import replace

    import httpx

    from bibo_relay import tools

    from .test_tools import SETTINGS
    s = replace(SETTINGS, data_dir=tmp_path, notes_dir=tmp_path / "notes",
                account=replace(SETTINGS.account, tv_host="192.168.1.50", tv_key="klucz",
                                tv_mac="00:11:22:33:44:55", tv_volume_max=25))
    store = tools.NotesStore(tmp_path / "bibo.db", s.notes_dir)
    return tools.ToolContext(settings=s, http=httpx.AsyncClient(), notes=store, tunnel=tunnel)


def test_zerwane_polaczenie_mowi_co_poszlo_nie_tak(tmp_path):
    """Bez tego TvError wpada w worek 'failed unexpectedly' i Bibo nie mowi, co sie stalo."""
    from bibo_relay import tools
    r = asyncio.run(tools.call("tv_app", {"app": "netflix"},
                               _ctx(_Transport(socket_error="zerwalo polaczenie ze Stickiem"), tmp_path)))
    assert r.data["error"] == "zerwalo polaczenie ze Stickiem"
    assert r.card and "zerwalo" in r.card["lines"][0]  # na ekranie tez, nie tylko w glosie


def test_wylaczony_telewizor_odmawia_zanim_cokolwiek_sprobuje(tmp_path):
    from bibo_relay import tools
    ctx = _ctx(_Transport(reachable=False), tmp_path)
    for name, args in [("tv_app", {"app": "netflix"}), ("tv_sound", {"action": "louder"}),
                       ("tv_playback", {"action": "play"}), ("tv_youtube", {"query": "lofi"})]:
        r = asyncio.run(tools.call(name, args, ctx))
        assert r.data["error"] == "telewizor jest wylaczony", name


def test_wylaczanie_wylaczonego_nie_jest_bledem(tmp_path):
    """'Wylacz telewizor', gdy juz spi, to nie awaria - Bibo ma to po prostu powiedziec."""
    from bibo_relay import tools
    r = asyncio.run(tools.call("tv_power", {"state": "off"}, _ctx(_Transport(reachable=False), tmp_path)))
    assert r.data == {"state": "off", "note": "juz byl wylaczony"}


def test_telewizor_ktory_nie_wstal_to_nie_blad(tmp_path):
    """Po 20 s telewizor zwykle jeszcze wstaje: Bibo ma powiedziec 'chwila', a nie 'nie dalo sie'."""
    from bibo_relay import tools
    ctx = _ctx(_Transport(reachable=False, wake_result=None), tmp_path)
    r = asyncio.run(tools.call("tv_power", {"state": "on"}, ctx))
    assert r.data == {"state": "waking", "note": "jeszcze wstaje"}
    assert "error" not in r.data


def test_polecenia_ida_po_kolei(tmp_path):
    """Stick trzyma jeden tunel: dwa polecenia naraz zamykalyby sobie nawzajem rozmowe."""
    from bibo_relay import tools
    transport = _Transport(delay=0.05)
    ctx = _ctx(transport, tmp_path)

    async def razem():
        await asyncio.gather(
            tools.call("tv_sound", {"action": "louder"}, ctx),
            tools.call("tv_app", {"app": "netflix"}, ctx),
            tools.call("tv_playback", {"action": "play"}, ctx),
        )

    asyncio.run(razem())
    assert transport.szczyt == 1


def test_limity_mieszcza_sie_w_turze_rozmowy():
    """Najgorszy przypadek jednego polecenia musi zmiescic sie w limicie narzedzia, a ten w turze.

    Stick daje na cala ture 30 s (THINKING_TIMEOUT_MS), razem z mowa Bibo. Polecenie sklada sie z
    trzech czekan: polaczenie, pytanie i zamkniecie sesji. Zmierzone na zywo: 6 + 6 + 2 = 14 s przy
    zerwanym tunelu, zanim doszlo zamkniecie z limitem - stad ten test.
    """
    import inspect

    from bibo_relay import lgtv
    from bibo_relay.lgtv import LgTv

    pytanie = inspect.signature(LgTv.request).parameters["timeout"].default
    najgorszy = lgtv.CONNECT_TIMEOUT_S + pytanie + lgtv.CLOSE_TIMEOUT_S
    assert najgorszy <= 14, f"jedno polecenie moze trwac {najgorszy} s"
    assert lgtv.CLOSE_TIMEOUT_S <= 3, "zamkniecie ma byc krotkie: polecenie i tak juz padlo"


def test_milczacy_stick_to_nie_spiacy_telewizor():
    """Dwa rozne zdania, bo to dwie rozne sytuacje - telewizor moze miec sie swietnie."""
    from bibo_relay.tvtunnel import StickSilent, TvTunnel

    async def go():
        tunnel: TvTunnel | None = None

        async def milczenie(_obj):
            return  # Stick nie odpowiada nigdy

        tunnel = TvTunnel(milczenie, None, "test")
        from bibo_relay import tvtunnel
        tvtunnel.OPEN_TIMEOUT_S = 0.2  # zeby test nie trwal szesciu sekund
        with pytest.raises(StickSilent):
            await tunnel.reachable()

    asyncio.run(go())
