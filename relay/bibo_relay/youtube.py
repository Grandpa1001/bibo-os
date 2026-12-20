"""YouTube na telewizorze: fraza -> identyfikator filmu -> rzucenie go na ekran.

Dwie rzeczy, ktorych SSAP nie potrafi, bo aplikacja YouTube na webOS 4.0 deklaruje
`handlesRelaunch: false` - czyli wprost odmawia przyjmowania tresci z zewnatrz (sprawdzone sescioma
sposobami 17 grudnia 2026, wszystkie odpowiadaly "ok" i otwieraly strone glowna).

Telefon radzi sobie inaczej i stad ta droga: nie wysyla filmu po sieci lokalnej, tylko zleca go
serwerom YouTube, a telewizor sam go stamtad bierze (Lounge API). Dlatego TA CZESC WYCHODZI POZA
SIEC LOKALNA - wlasciciel zgodzil sie na to swiadomie 17 grudnia, w odroznieniu od reszty
sterowania telewizorem, ktora zostaje w LAN.

Czego tu NIE ma: klucza do API YouTube i konta Google. Identyfikatory czytamy ze strony wynikow
wyszukiwania, a parowanie idzie przez `screenId`, ktory telewizor sam oglasza przez DIAL.

Ograniczenia, o ktorych warto pamietac:
- Lounge API jest nieoficjalne i moze padnac bez ostrzezenia. Wtedy zostaje samo otwieranie aplikacji.
- Sesja zyje, gdy na telewizorze DZIALA aplikacja YouTube. Najpierw wiec `lgtv.launch("youtube")`.
- `screenId` bierzemy raz (DIAL dziala tylko w LAN) i trzymamy w ustawieniach; przekaznik na VPS
  nie ma jak go odpytac.
"""

import asyncio
import json
import logging
import os
import re
import ssl
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import httpx
from pyytlounge import YtLoungeApi

log = logging.getLogger("bibo.youtube")

SEARCH_URL = "https://www.youtube.com/results?search_query="
# Przegladarkowy naglowek: bez niego strona wynikow odpowiada wersja bez `ytInitialData`.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "pl-PL,pl;q=0.9",
}
DEVICE_NAME = "Bibo"           # ta nazwa pokazuje sie na ekranie telewizora przy laczeniu
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")

# Swiezy venv na macOS nie ma sklepu certyfikatow, a aiohttp w srodku pyytlounge bierze domyslny
# kontekst i wywala sie na weryfikacji. Na Linuksie sklep jest, wiec to tylko podparcie.
if not ssl.create_default_context().get_ca_certs():  # pragma: no cover - zalezy od maszyny
    try:
        import certifi
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    except ImportError:
        log.warning("brak sklepu certyfikatow i brak certifi - polaczenie z YouTube moze padnac")


class YouTubeError(Exception):
    """Blad, ktory wolno powiedziec na glos."""


@dataclass
class Video:
    id: str
    title: str
    live: bool

    def __str__(self) -> str:
        return f"{'[na zywo] ' if self.live else ''}{self.title}"


async def search(query: str, http: httpx.AsyncClient, limit: int = 5) -> list[Video]:
    """Fraza -> lista filmow, prosto ze strony wynikow. Bez klucza do API i bez konta.

    Strona wiezie caly stan w jednym JSON-ie (`ytInitialData`), wiec nie parsujemy HTML-a, tylko
    przechodzimy ten slownik i zbieramy `videoRenderer`. Kolejnosc zostawiamy, jaka dal YouTube.
    """
    if not (query or "").strip():
        raise YouTubeError("nie wiem, czego szukac")
    try:
        r = await http.get(SEARCH_URL + urllib.parse.quote(query), headers=HEADERS,
                           timeout=15, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise YouTubeError("nie mam dostepu do YouTube") from e

    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text)
    if not m:
        raise YouTubeError("YouTube oddal strone, ktorej nie rozumiem")
    found: list[Video] = []
    _collect(json.loads(m.group(1)), found)
    if not found:
        raise YouTubeError(f"nic nie znalazlem na '{query}'")
    return found[:limit]


def _collect(node, out: list[Video]) -> None:
    if isinstance(node, dict):
        video = node.get("videoRenderer")
        if isinstance(video, dict) and video.get("videoId"):
            runs = (video.get("title") or {}).get("runs") or []
            out.append(Video(
                id=video["videoId"],
                title=(runs[0].get("text", "") if runs else "").strip(),
                live=any("LIVE" in json.dumps(b).upper() for b in (video.get("badges") or [])),
            ))
        for value in node.values():
            _collect(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect(item, out)


async def screen_id_from_dial(apps_url: str, http: httpx.AsyncClient) -> str | None:
    """`screenId` z DIAL - TYLKO z sieci lokalnej. Bierzemy go raz i zapisujemy w ustawieniach.

    Porty UPnP telewizora zmieniaja sie po restarcie, wiec `apps_url` trzeba znalezc przez SSDP
    (modules/tv/dial_find.py). Dlatego nie polegamy na tym w czasie dzialania.
    """
    try:
        r = await http.get(f"{apps_url}/YouTube", timeout=8)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    m = re.search(r"<screenId>([^<]+)</screenId>", r.text)
    return m.group(1) if m else None


class Cast:
    """Sesja z ekranem telewizora. Token z parowania trzymamy na dysku, zeby nie parowac za kazdym razem."""

    def __init__(self, screen_id: str, state_file: Path | None = None):
        self.screen_id = screen_id
        self.state_file = state_file
        self._api: YtLoungeApi | None = None

    async def __aenter__(self) -> "Cast":
        self._api = YtLoungeApi(DEVICE_NAME)
        await self._api.__aenter__()
        if self.state_file and self.state_file.exists():
            try:
                self._api.load_auth_state(json.loads(self.state_file.read_text()))
            except (ValueError, KeyError):
                log.info("zapisany token sesji jest do niczego, paruje od nowa")
        if not self._api.paired():
            if not await self._api.pair_with_screen_id(self.screen_id, DEVICE_NAME):
                raise YouTubeError("YouTube nie chce sparowac sie z telewizorem")
            self._save()
        if not await self._api.connect():
            # Zapisany token mogl wygasnac razem z sesja aplikacji na telewizorze.
            if not await self._api.pair_with_screen_id(self.screen_id, DEVICE_NAME):
                raise YouTubeError("nie moge podlaczyc sie do YouTube na telewizorze")
            self._save()
            if not await self._api.connect():
                raise YouTubeError("YouTube na telewizorze nie odpowiada - czy aplikacja dziala?")
        return self

    async def __aexit__(self, *exc) -> None:
        if self._api is not None:
            await self._api.__aexit__(*exc)
            self._api = None

    def _save(self) -> None:
        if not self.state_file or self._api is None:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(self._api.store_auth_state()))
        self.state_file.chmod(0o600)

    @property
    def api(self) -> YtLoungeApi:
        if self._api is None:
            raise YouTubeError("sesja nie jest otwarta")
        return self._api

    async def play(self, video_id: str) -> None:
        if not _ID.match(video_id):
            raise YouTubeError(f"'{video_id}' nie wyglada na identyfikator filmu")
        if not await self.api.play_video(video_id):
            raise YouTubeError("telewizor nie przyjal filmu")

    async def pause(self) -> None:
        await self.api.pause()

    async def resume(self) -> None:
        await self.api.play()

    async def skip_ad(self) -> None:
        await self.api.skip_ad()

    async def next(self) -> None:
        await self.api.next()


async def play_query(query: str, screen_id: str, http: httpx.AsyncClient,
                     state_file: Path | None = None) -> Video:
    """Cala droga: fraza -> identyfikator -> film na ekranie. Zwraca to, co poszlo na telewizor.

    Identyfikatorow NIE zgadujemy. Film bierze sie z wyszukiwania albo nie bierze wcale - zmyslone
    ID wyglada wiarygodnie i ani my, ani telewizor nie mamy jak wykryc pomylki.
    """
    best = (await search(query, http, limit=1))[0]
    async with Cast(screen_id, state_file) as cast:
        await cast.play(best.id)
    log.info("na telewizorze: %s (%s)", best.title, best.id)
    return best


def main() -> int:
    """Rece do sprawdzania: `bibo-yt szukaj lofi`, `bibo-yt graj lofi`, `bibo-yt pauza`."""
    import argparse

    from .config import load_settings

    ap = argparse.ArgumentParser(description="YouTube na telewizorze")
    ap.add_argument("command", choices=["szukaj", "graj", "pauza", "wznow", "dalej", "reklama",
                                        "screen"])
    ap.add_argument("arg", nargs="*")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    s = load_settings()
    query = " ".join(args.arg)
    state = s.data_dir / "yt_lounge.json"

    async def run() -> int:
        async with httpx.AsyncClient() as http:
            if args.command == "szukaj":
                for v in await search(query, http):
                    print(f"  {v.id}  {v}")
                return 0
            if args.command == "screen":
                # Pomocniczo, z sieci lokalnej: wyciagniecie screenId do wpisania w .env.
                url = query or ""
                sid = await screen_id_from_dial(url, http) if url else None
                print(sid or "nie znalazlem - podaj adres DIAL, np. http://192.168.1.50:36866/apps")
                return 0 if sid else 1

            if not s.account.tv_yt_screen_id:
                print("brakuje BIBO_TV_YT_SCREEN_ID w .env (weź go: bibo-yt screen <adres DIAL>)")
                return 2
            if args.command == "graj":
                target = query.strip()
                if _ID.match(target):
                    async with Cast(s.account.tv_yt_screen_id, state) as cast:
                        await cast.play(target)
                    print(f"gram {target}")
                else:
                    print(f"gram: {await play_query(target, s.account.tv_yt_screen_id, http, state)}")
                return 0
            async with Cast(s.account.tv_yt_screen_id, state) as cast:
                await {"pauza": cast.pause, "wznow": cast.resume, "dalej": cast.next,
                       "reklama": cast.skip_ad}[args.command]()
            print("ok")
            return 0

    try:
        return asyncio.run(run())
    except YouTubeError as e:
        print(f"nie poszlo: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
