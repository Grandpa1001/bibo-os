"""Nagrane zapowiedzi: jedno zdanie na start wolnego polecenia, nagrane raz i trzymane na dysku.

Z zywego uzycia: po "wlacz telewizor" Bibo milknie na pol minuty - mina myslacego, zero slow. Z
zewnatrz nie da sie odroznic "wlasnie to robi" od "zaciol sie".

Zapowiedzi NIE pisze mozg. To staly tekst z tabeli nizej, bo z gory wiadomo, co moze sie wydarzyc:
zadnej tury modelu, zadnych tokenow na cos, co i tak brzmi za kazdym razem tak samo. Synteza idzie
raz w zyciu - gotowe PCM lezy w `data/zapowiedzi/` i przy kolejnych razach tylko sie je czyta.

Zapowiedz leci dopiero wtedy, gdy polecenie naprawde sie wlecze (`AFTER_S`). Szybkie "glosniej"
konczy sie, zanim ktokolwiek zdazy sie zaniepokoic - i wtedy Bibo nie gada dwa razy o jednej
rzeczy.
"""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from . import cascade

log = logging.getLogger("bibo.announce")

# Po tylu sekundach bez odpowiedzi narzedzia Bibo mowi, co robi. Polecenia przez tunel do telewizora
# schodza zwykle w ulamku sekundy; dluzej znaczy, ze telewizor spi albo aplikacja wstaje.
AFTER_S = 1.5


@dataclass(frozen=True)
class Line:
    """Jedna zapowiedz: co mowi, co pokazuje na ekranie i pod jaka nazwa lezy nagranie."""

    slug: str
    text: str
    title: str
    screen: str

    def card(self) -> dict:
        return {"title": self.title, "lines": [self.screen]}


_BUDZE = Line("tv-budze", "Budzę telewizor, chwilkę to potrwa.", "Telewizor", "budzę...")
_WYLACZAM = Line("tv-wylaczam", "Wyłączam telewizor.", "Telewizor", "wyłączam...")
_WLACZAM = Line("tv-wlaczam", "Już włączam, chwilka.", "Telewizor", "włączam...")
_YOUTUBE = Line("yt-szukam", "Szukam i puszczam na telewizorze.", "YouTube", "szukam...")
_ROBI_SIE = Line("juz-sie-robi", "Już się robi.", "Telewizor", "chwilka...")

LINES: dict[str, Line] = {
    "tv_power:on": _BUDZE,
    "tv_power:off": _WYLACZAM,
    "tv_app": _WLACZAM,
    "tv_youtube": _YOUTUBE,
    "tv_sound": _ROBI_SIE,
    "tv_playback": _ROBI_SIE,
}


def line_for(name: str, args: dict | None = None) -> Line | None:
    """Zapowiedz dla tego wywolania, albo None, gdy nie ma czego zapowiadac."""
    if name == "tv_power":
        return LINES.get(f"tv_power:{(args or {}).get('state', 'on')}")
    return LINES.get(name)


def first_line(calls) -> Line | None:
    """Przy kilku narzedziach naraz zapowiadamy jedno - to pierwsze, ktore ma co powiedziec."""
    for fc in calls:
        line = line_for(fc.name, dict(fc.args or {}))
        if line is not None:
            return line
    return None


class Voice:
    """Nagrane zapowiedzi. Pierwszy raz synteza, potem odczyt z dysku."""

    def __init__(self, client, model: str, voice: str, style: str | None, loudness: float,
                 data_dir: Path) -> None:
        self._client = client
        self._model, self._voice, self._style, self._loudness = model, voice, style, loudness
        self._dir = data_dir / "zapowiedzi"
        self._mem: dict[str, bytes] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def pcm(self, line: Line) -> bytes:
        """PCM16 24 kHz gotowe na glosnik Sticka. Pusty napis, gdy synteza padla - mowa to nie powod,
        zeby polecenie sie nie wykonalo."""
        if line.slug in self._mem:
            return self._mem[line.slug]
        lock = self._locks.setdefault(line.slug, asyncio.Lock())
        async with lock:
            if line.slug in self._mem:
                return self._mem[line.slug]
            path = self._dir / f"{line.slug}.pcm"
            if path.exists():
                self._mem[line.slug] = path.read_bytes()
                return self._mem[line.slug]
            try:
                pcm = b"".join([chunk async for chunk in cascade.speak(
                    self._client, self._model, self._voice, line.text, self._style, self._loudness)])
            except Exception:
                log.exception("zapowiedz '%s': synteza nie wyszla", line.slug)
                return b""
            self._dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(pcm)
            tmp.replace(path)  # podmiana jednym ruchem: dwa procesy nie zobacza polowy nagrania
            self._mem[line.slug] = pcm
            log.info("zapowiedz '%s' nagrana raz na zawsze (%d kB)", line.slug, len(pcm) // 1024)
            return pcm

    async def warm(self) -> None:
        """Nagrywa, czego brakuje, przy starcie - zeby pierwsze "wlacz telewizor" nie czekalo na synteze."""
        for line in dict.fromkeys(LINES.values()):
            await self.pcm(line)
