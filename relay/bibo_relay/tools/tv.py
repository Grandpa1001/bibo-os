"""Telewizor w rekach Bibo: zasilanie, aplikacje, glosnosc, odtwarzanie, film z frazy na YouTube.

Narzedzia sa waskie z rozmyslu. Model dostaje osiem nazw aplikacji do wyboru, a nie dowolne
`appId`; glosnosc ma sufit; ustawien telewizora, kanalow, wejsc HDMI i powiadomien na ekranie nie
ma tu wcale, choc klucz parowania dawalby do nich prawo. Ograniczenie siedzi po naszej stronie, bo
uprawnien parowania nie da sie zawezic bez ponownego klikania pilotem.

Polaczenie otwieramy na czas jednego polecenia (logowanie kluczem to ~0,4 s) i zamykamy. Przy serii
polecen w jednej turze placimy to kilka razy, ale za to nie trzymamy otwartego gniazda do
urzadzenia, ktore moze zniknac z sieci w kazdej chwili.

TV-5 podmieni tu jedna rzecz: `_connect` dostanie gniazdo z tunelu przez Sticka zamiast z LAN.
Reszta zostaje bez zmian, bo `LgTv` nie wie, skad ma polaczenie.
"""

import asyncio
import functools
import logging

from ..lgtv import APPS, LanTransport, LgTv, TvError
from ..youtube import Cast, YouTubeError, search
from .registry import ToolContext, ToolError, ToolResult, card, tool

log = logging.getLogger("bibo.tools.tv")

# Nazwy, ktorymi wlasciciel nazywa aplikacje - to one ida do modelu jako lista do wyboru.
APP_NAMES = sorted({names[0] for names in APPS.values()})
WAKE_WAIT_S = 20        # dluzej nie czekamy w turze rozmowy; telewizor wstaje okolo 25 s
APP_SETTLE_S = 8        # tyle YouTube potrzebuje, zanim przyjmie film


# Jeden telewizor, jeden Stick, jeden tunel: Stick trzyma tylko jedno polaczenie, wiec drugie
# polecenie w tej samej chwili zamykaloby pierwszemu rozmowe w polowie zdania.
_JEDEN_NA_RAZ = asyncio.Lock()


def _telewizor(limit_s: float = 12):
    """Narzedzia telewizora: jedno na raz, z gornym czasem i z bledem powiedzianym po ludzku.

    Trzy rzeczy, kazda wyniesiona z proby na zywym sprzecie:

    Po pierwsze `TvError` bez tego wpada w `registry.call` do worka "failed unexpectedly" - Bibo
    mowi wtedy, ze cos nie wyszlo, i nie mowi co. To jest dokladnie ta cisza, ktorej nie chcemy.

    Po drugie gorny czas. Zerwany tunel potrafil zjesc 20 s na skladaniu sie kolejnych limitow
    (polaczenie, logowanie, pytanie), a tura rozmowy na Sticku ma 30 s na wszystko razem z mowa.
    Lepiej powiedziec "nie odpowiada" po kilku sekundach niz milczec przez pol minuty.

    Po trzecie kolejka: Stick trzyma jeden tunel, wiec drugie polecenie w tej samej chwili
    zamykaloby pierwszemu rozmowe w polowie zdania.
    """
    def decorate(fn):
        @functools.wraps(fn)
        async def wrapped(ctx: ToolContext, **kwargs):
            async with _JEDEN_NA_RAZ:
                try:
                    async with asyncio.timeout(limit_s):
                        return await fn(ctx, **kwargs)
                except TimeoutError as e:
                    raise ToolError("telewizor nie odpowiada") from e
                except (TvError, YouTubeError) as e:
                    raise ToolError(str(e)) from e
        return wrapped
    return decorate


def _transport(ctx: ToolContext):
    """Droga do telewizora: tunel przez Sticka, a gdy go nie ma - wprost z tej maszyny.

    Obie maja te same trzy metody (`socket`, `reachable`, `wake`), wiec nizej nie ma ani jednego
    "jesli tunel". Na VPS tunel jest jedyna droga; na Macu w domowej sieci dziala i jedna, i druga.
    """
    if ctx.tunnel is not None:
        return ctx.tunnel
    s = ctx.settings.account
    if not s.tv_host:
        raise ToolError("nie mam skonfigurowanego telewizora")
    return LanTransport(s.tv_host, s.tv_mac)


def _tv(ctx: ToolContext, transport) -> LgTv:
    s = ctx.settings.account
    if not s.tv_host or not s.tv_key:
        raise ToolError("nie mam skonfigurowanego telewizora")
    return LgTv(host=s.tv_host, key=s.tv_key, port=s.tv_port, mac=s.tv_mac,
                volume_max=s.tv_volume_max,
                open_socket=lambda: transport.socket(s.tv_port))


async def _wymaga_wlaczonego(transport) -> None:
    if not await transport.reachable():
        raise ToolError("telewizor jest wylaczony")


@tool(
    "tv_power",
    "Turn the living-room TV on or off. Turning on takes about half a minute: the TV is woken over "
    "Wi-Fi and only then starts answering.",
    {"state": {"type": "STRING", "enum": ["on", "off"], "description": "on or off"}},
    required=["state"],
)
@_telewizor(WAKE_WAIT_S + 8)
async def tv_power(ctx: ToolContext, state: str) -> ToolResult:
    transport = _transport(ctx)

    if state == "on":
        if await transport.reachable():
            return ToolResult({"state": "on", "note": "juz byl wlaczony"}, card("Telewizor", ["juz gra"]))
        took = await transport.wake(WAKE_WAIT_S)
        if took is None:
            # Pakiety poszly, telewizor zwykle wstaje okolo 25 s - to nie jest blad, tylko czekanie.
            return ToolResult({"state": "waking", "note": "jeszcze wstaje"},
                              card("Telewizor", ["wstaje..."]))
        return ToolResult({"state": "on", "seconds": round(took, 1)},
                          card("Telewizor", ["wlaczony"]))

    if not await transport.reachable():
        return ToolResult({"state": "off", "note": "juz byl wylaczony"}, card("Telewizor", ["juz spi"]))
    async with _tv(ctx, transport) as tv:
        await tv.power_off()
    return ToolResult({"state": "off"}, card("Telewizor", ["wylaczony"]))


@tool(
    "tv_app",
    "Open an app on the TV. Only these apps, by these names. This opens the app; it cannot pick a "
    "film or an episode inside it (use tv_youtube for a specific YouTube video).",
    {"app": {"type": "STRING", "enum": APP_NAMES, "description": "which app to open"}},
    required=["app"],
)
@_telewizor(12)
async def tv_app(ctx: ToolContext, app: str) -> ToolResult:
    transport = _transport(ctx)
    await _wymaga_wlaczonego(transport)
    async with _tv(ctx, transport) as tv:
        app_id = await tv.launch(app)
    return ToolResult({"app": app, "app_id": app_id}, card("Telewizor", [app]))


@tool(
    "tv_sound",
    "Change the TV volume or mute it. 'set' needs level; the relay caps how loud it will go.",
    {
        "action": {"type": "STRING", "enum": ["louder", "quieter", "mute", "unmute", "set"],
                   "description": "what to do with the sound"},
        "level": {"type": "INTEGER", "description": "Only with 'set': the volume to set."},
    },
    required=["action"],
)
@_telewizor(12)
async def tv_sound(ctx: ToolContext, action: str, level: int | None = None) -> ToolResult:
    transport = _transport(ctx)
    await _wymaga_wlaczonego(transport)
    async with _tv(ctx, transport) as tv:
        if action == "set":
            if level is None:
                raise ToolError("nie wiem, jak glosno")
            now = await tv.set_volume(level)
        elif action in ("louder", "quieter"):
            now = await tv.volume_step(3 if action == "louder" else -3)
        else:
            await tv.set_mute(action == "mute")
            return ToolResult({"mute": action == "mute"},
                              card("Telewizor", ["wyciszony" if action == "mute" else "dzwiek wraca"]))
    capped = action == "set" and level is not None and now < level
    return ToolResult({"volume": now, "capped": capped},
                      card("Telewizor", [f"glosnosc {now}" + (" (sufit)" if capped else "")]))


@tool(
    "tv_playback",
    "Play, pause or stop what is on the TV right now. Works on whatever app is in front.",
    {"action": {"type": "STRING", "enum": ["play", "pause", "stop"], "description": "playback control"}},
    required=["action"],
)
@_telewizor(12)
async def tv_playback(ctx: ToolContext, action: str) -> ToolResult:
    transport = _transport(ctx)
    await _wymaga_wlaczonego(transport)
    async with _tv(ctx, transport) as tv:
        await tv.media(action)
    pl = {"play": "gra", "pause": "pauza", "stop": "stop"}[action]
    return ToolResult({"action": action}, card("Telewizor", [pl]))


@tool(
    "tv_youtube",
    "Play a specific video on the TV's YouTube from a search phrase, e.g. 'lofi hip hop radio'. "
    "Opens YouTube first if needed. Only YouTube can do this; other apps can only be opened.",
    {"query": {"type": "STRING", "description": "What to find on YouTube, in the owner's own words."}},
    required=["query"],
)
@_telewizor(APP_SETTLE_S + 20)
async def tv_youtube(ctx: ToolContext, query: str) -> ToolResult:
    transport = _transport(ctx)
    await _wymaga_wlaczonego(transport)
    s = ctx.settings
    if not s.account.tv_yt_screen_id:
        raise ToolError("nie mam podpietego YouTube na telewizorze")

    try:
        best = (await search(query, ctx.http, limit=1))[0]
        async with _tv(ctx, transport) as tv:
            fg = (await tv.request("ssap://com.webos.applicationManager/getForegroundAppInfo")).get("appId")
            if fg != "youtube.leanback.v4":
                # Sesja Lounge zyje tylko przy dzialajacej aplikacji, wiec najpierw ja otwieramy.
                await tv.launch("youtube")
                await asyncio.sleep(APP_SETTLE_S)
        async with Cast(s.account.tv_yt_screen_id, s.data_dir / "yt_lounge.json") as cast:
            await cast.play(best.id)
    except YouTubeError as e:
        raise ToolError(str(e)) from e

    log.info("YouTube na telewizorze: %s (%s)", best.title, best.id)
    return ToolResult({"video_id": best.id, "title": best.title, "live": best.live},
                      card("YouTube", [best.title[:26]]))
