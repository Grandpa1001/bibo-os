"""Bridges one Stick WebSocket to one Gemini Live session.

Device -> relay
    text   {"type": "hello", "device": str, "battery": int, "fw": str, "codecs"?: ["opus"],
            "wake"?: "timer" | "button", "sleep"?: {...}}
    text   {"type": "power", ...}   measurement firmware only (docs/POWER.md): logged to data/power.csv
    text   {"type": "ptt_start"}            button A pressed (also barges in on Bibo speaking)
    binary mic audio, only between ptt_start and ptt_end:
           with "opus" in hello: 0x02 + Opus bundle, 16 kHz mono 20 ms packets (see opus.py)
           otherwise: raw PCM16 mono 16 kHz (older firmware, bibo-sim)
    text   {"type": "ptt_end"}              button A released
    text   {"type": "tv_open"|"tv_error"|"tv_closed"|"tv_woke", ...}  tunel do telewizora (tvtunnel.py)
    binary 0x04 + id + bajty od telewizora
Relay -> device
    text   {"type": "state", "state": "idle" | "thinking"}
    text   {"type": "card", "title": str, "lines": [str], "icon"?: "mic",
            "mood"?: "happy" | "error"}
    text   {"type": "activity", "kind": "tv"|"agent"|"clock"|"note"|"search", "label": str,
            "step"?: str}   narzedzie trwa dluzej niz canned.AFTER_S (activity.py)
    text   {"type": "activity", "kind": "none"}  narzedzia skonczyly
    text   {"type": "caption", "delta": str} next words of what Bibo is saying (ASCII, for the screen)
    text   {"type": "interrupted"}           drop any queued speech
    text   {"type": "turn_complete"}
    text   {"type": "inbox", "count": int}   updates waiting from the background brain (badge)
    text   {"type": "schedule", "wake_in_s": int}  wake on a timer this far ahead (0 = no timer needed)
    text   {"type": "nudge"}                  a proactive update is about to be spoken: play the chime
    text   {"type": "clock", "epoch": int, "offset_s": int}  po hello: czas UTC i przesuniecie strefy
                                              (BIBO_TZ, z czasem letnim) dla zegara w rogu ekranu
    text   {"type": "tv_open"|"tv_close"|"tv_wake", ...}  tunel do telewizora (tvtunnel.py)
    binary Bibo's speech: 0x02 + Opus bundle at 24 kHz if the device asked for opus, else raw PCM16
           mono 24 kHz; <= DEVICE_FRAME bytes per message
    binary 0x04 + id + bajty do telewizora
"""

import asyncio
import contextlib
import json
import logging
import re
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import datetime
from typing import Any

from google import genai
from google.genai import types
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from . import activity, canned, opus, ota, tools
from .tvtunnel import TvTunnel
from .agent import InboxItem
from .power import PowerLog, sleep_estimate_ma
from .config import Settings
from .screen import screen_text
from .session_cascade import CascadePipeline
from .session_live import LivePipeline

log = logging.getLogger("bibo.session")

IN_RATE = 16000
# Presses shorter than this are taps, not questions: nothing is sent to Gemini.
MIN_UTTERANCE_BYTES = IN_RATE * 2 * 300 // 1000
DEVICE_FRAME = 4096
OPUS_DOWN_BITRATE = 32000  # Bibo's voice, 24 kHz mono; mic is encoded on the Stick

# One live connection per device: a reconnect replaces the old one instead of piling up Gemini sessions.
_ACTIVE: dict[str, "BiboSession"] = {}


def device_name(value) -> str:
    """The device's self-reported name, safe for logs and file names."""
    name = re.sub(r"[^\w-]", "", str(value or ""))[:32]
    return name or "?"


def _short(value) -> str:
    return re.sub(r"[^\w.%-]", "", str(value))[:16]


async def close_revoked(is_revoked) -> None:
    """Close the connections of devices that have been revoked (bibo-revoke)."""
    for name, session in list(_ACTIVE.items()):
        if is_revoked(name):
            log.info("[%s] revoked: closing its connection", name)
            await session.ws.close(4003, "revoked")


def clock_message(now: float | None = None) -> dict:
    """Czas dla zegara na Sticku: UTC i przesuniecie strefy przekaznika w tej chwili (z czasem letnim)."""
    t = time.time() if now is None else now
    offset = datetime.fromtimestamp(t).astimezone().utcoffset()
    return {"type": "clock", "epoch": int(t), "offset_s": int(offset.total_seconds()) if offset else 0}


class BiboSession(LivePipeline, CascadePipeline):
    """Jeden Stick na jednym WebSockecie. Potoki rozmowy sa w session_live.py i session_cascade.py."""

    def __init__(self, ws: ServerConnection, client: genai.Client, ctx: tools.ToolContext, settings: Settings):
        self.ws = ws
        self.client = client
        self.ctx = ctx
        self.settings = settings
        self.device = "?"
        self.power = PowerLog(settings.data_dir)
        self.hub = ctx.agent if ctx.agent and ctx.agent.enabled else None
        self.scheduler = ctx.scheduler if self.hub else None
        self._to_deliver: list[InboxItem] = []  # background results to speak when Bibo is free
        self._delivering: list[int] = []        # inbox ids injected into the current Gemini turn
        self._transcript: list[str] = []        # this Gemini conversation, handed to memory when it ends

        self._live: Any = None  # google.genai AsyncSession
        self._stack: AsyncExitStack | None = None
        self._recv_task: asyncio.Task | None = None

        self._ptt = False
        self._activity_open = False
        self._brief_at_open: str | None = None  # wyciąg pamięci, z którym wstała bieżąca sesja
        self._pending: list[bytes] = []
        self._pending_bytes = 0
        self._caption = ""
        self._heard = ""
        self._audio_bytes = 0
        self._utterance_id = 0  # per button press; lets late results see they're stale
        self._tasks: set[asyncio.Task] = set()
        self._opus_up: opus.Decoder | None = None    # set when the device's hello asks for Opus
        self._opus_down: opus.Encoder | None = None
        self._model_busy = False  # Gemini is mid-answer
        self._drop_turn = False   # user hushed it with a tap: discard until turn_complete
        self._acted = False       # an action tool succeeded since the owner last spoke
        self._confirmed = False   # ...and Bibo has already said so: any further turn is a repeat
        self._last_activity = time.monotonic()

        # Kaskada: uszy -> mozg -> usta.
        self._cascade = settings.pipeline == "cascade"
        self._mic_buf: list[bytes] = []   # cale nagranie jednego przycisniecia, PCM16 16 kHz
        self._mic_bytes = 0
        self._firmware: ota.Firmware | None = None
        self._chat: Any = None            # google.genai AsyncChat: historia rozmowy dla mozgu
        self._turn_lock = asyncio.Lock()  # jedna tura kaskady naraz
        self._tv: TvTunnel | None = None  # tunel do telewizora, gdy Stick zglosi, ze go ma
        self._canned = canned.Voice(client, settings.tts_model, settings.voice, settings.tts_style,
                                        settings.tts_loudness, settings.data_dir)

    # ---- device side -------------------------------------------------------

    async def run(self) -> None:
        idle = asyncio.create_task(self._idle_watchdog())
        try:
            async for msg in self.ws:
                self._last_activity = time.monotonic()
                try:
                    if isinstance(msg, bytes):
                        if self._tv is not None and await self._tv.on_binary(msg):
                            continue  # bajty od telewizora, nie mowa
                        if self._ptt:  # audio only counts while the button is held
                            await self._on_mic(self._decode_mic(msg))
                        continue
                    try:
                        control = json.loads(msg)
                    except ValueError:
                        control = None
                    if isinstance(control, dict):
                        await self._on_control(control)
                    else:
                        log.warning("[%s] ignoring malformed message", self.device)
                except ConnectionClosed:
                    raise
                except Exception:  # one bad message costs that message, not the connection
                    log.exception("[%s] message handling failed", self.device)
        except ConnectionClosed:
            pass
        finally:
            if _ACTIVE.get(self.device) is self:
                del _ACTIVE[self.device]
            if self._chat is not None:
                self._close_chat()
            if self.hub:
                self.hub.unsubscribe(self._on_inbox_item)
                self.hub.unwatch_count(self._on_inbox_count)
            if self.scheduler:
                self.scheduler.unwatch(self._on_schedule)
            if self._tv is not None:
                await self._tv.close_all()
            idle.cancel()
            for task in self._tasks:
                task.cancel()
            await self._close_live()
            log.info("[%s] device disconnected", self.device)

    async def _on_control(self, m: dict) -> None:
        """Rozdziela komunikaty sterujace ze Sticka. Obsluga kazdego rodzaju siedzi nizej."""
        kind = m.get("type")
        if kind == "hello":
            await self._on_hello(m)
        elif kind == "power":
            self.power.write(self.device, "report", m)
        elif kind == "ptt_start":
            await self._on_ptt_start()
        elif kind == "ptt_end":
            await self._on_ptt_end()
        elif kind == "ota_start":
            await self._on_ota_start()
        elif kind == "ota_done":
            log.info("[%s] OTA: %s", self.device,
                     "wgrane, Stick sie restartuje" if m.get("ok") else f"nie poszlo ({_short(m.get('error'))})")
            if m.get("ok") and self._firmware is not None:
                ota.installed(self.device, self._firmware.version)
        elif self._tv is not None and await self._tv.on_text(m):
            pass  # obsluzone w tvtunnel.py
        else:
            log.debug("[%s] ignoring %s", self.device, m)

    async def _on_hello(self, m: dict) -> None:
        """Stick sie przedstawia: zajmuje miejsce poprzedniego polaczenia i melduje, co zastal."""
        self.device = device_name(m.get("device"))
        old = _ACTIVE.get(self.device)
        if old is not None and old is not self:
            log.info("[%s] replaces its previous connection", self.device)
            self._tasks.add(asyncio.create_task(old.ws.close(4000, "replaced by a new connection")))
        _ACTIVE[self.device] = self
        if m.get("tv"):
            # Ten Stick ma w NVS adres telewizora, wiec narzedzia chodza przez niego, a nie wprost.
            self._tv = TvTunnel(self._send, self._send_frame, self.device)
            self.ctx = replace(self.ctx, tunnel=self._tv)
            # Widac w logu, bo inaczej nie da sie odroznic "tunel dziala" od "tunelu nie ma".
            log.info("[%s] telewizor pod reka: polecenia ida tunelem", self.device)
        if "opus" in (m.get("codecs") or []):
            self._opus_up = opus.Decoder(16000)
            self._opus_down = opus.Encoder(24000, OPUS_DOWN_BITRATE)
        # No reply needed: the device shows idle itself, and a "state: idle" here would knock it out of
        # Thinking when it replays speech captured while waking from deep sleep.
        log.info("[%s] hello fw=%s battery=%s%% audio=%s", self.device, _short(m.get("fw")), _short(m.get("battery")),
                 "opus" if self._opus_down else "pcm")
        await self._send(clock_message())  # starszy firmware nie zna "clock" i ja pomija
        if self.hub:
            self.hub.subscribe(self._on_inbox_item)
            self.hub.watch_count(self._on_inbox_count)
            await self._on_inbox_count(self.hub.count())
        if self.scheduler:
            self.scheduler.watch(self._on_schedule)
            if m.get("wake") == "timer":
                # It woke itself to deliver something: fire what's (nearly) due and say it all now.
                await self.scheduler.fire_due(within_s=60)  # these queue themselves as they fire
                self._queue_pending()
                log.info("[%s] timer wake: %d update(s) to deliver", self.device,
                         len(self._to_deliver) + len(self._delivering))
                await self._deliver_next()
            await self._on_schedule(self.scheduler.next_wake())
        if isinstance(m.get("sleep"), dict):
            sl = self.power.write(self.device, "sleep", m["sleep"])
            slept, before, after = sl.get("slept_s", 0), sl.get("mv_before", 0), sl.get("mv_after", 0)
            ma = sleep_estimate_ma(slept, before, after)
            log.info("[%s] woke after %.1f h asleep, %s -> %s mV%s", self.device, slept / 3600,
                     before, after, f" (~{ma:.2f} mA)" if ma is not None else "")
        await self._offer_update(m.get("fw"))

    async def _offer_update(self, device_version) -> None:
        """Mowi Stickowi, ze lezy dla niego inny firmware. Kiedy go wziac, decyduje juz on sam -
        zna stan baterii i wie, czy wlasnie nie jest w srodku rozmowy."""
        failed = ota.rolled_back(self.device, device_version)
        if failed:
            log.warning("[%s] OTA: Stick wrocil z %s do %s - tej wersji juz mu nie proponuje",
                        self.device, failed, _short(device_version))
        self._firmware = ota.available(self.settings.firmware_dir)
        if not ota.differs(device_version, self._firmware) or ota.refused(self.device, self._firmware):
            return
        log.info("[%s] OTA: mam %s, Stick ma %s - oferuje", self.device,
                 self._firmware.version, _short(device_version))
        await self._send(self._firmware.offer())

    async def _on_ota_start(self) -> None:
        """Stick jest gotow: wysylamy caly plik kawalkami. Mowy w tym czasie i tak nie ma."""
        if self._firmware is None:
            log.warning("[%s] OTA: Stick prosi o firmware, ktorego juz nie ma", self.device)
            return
        log.info("[%s] OTA: wysylam %s (%.0f kB)", self.device,
                 self._firmware.version, self._firmware.size / 1024)
        sent = 0
        try:
            for chunk in self._firmware.chunks():
                await self.ws.send(chunk)
                sent += len(chunk) - 5  # bez znacznika rodzaju i przesuniecia
        except ConnectionClosed:
            log.warning("[%s] OTA: polaczenie padlo po %.0f kB", self.device, sent / 1024)
            return
        log.info("[%s] OTA: wyslane w calosci, czekam na potwierdzenie", self.device)

    async def _on_ptt_start(self) -> None:
        """Przycisk wcisniety: zaczyna sie nowa tura, wszystko z poprzedniej jest juz nieaktualne."""
        self._ptt = True
        if self.hub:
            self.hub.touch(self._on_inbox_item)
        self._utterance_id += 1
        if self._opus_down:
            self._opus_down.reset()  # anything Bibo was still saying is stale
            self._opus_up = opus.Decoder(16000)
        self._acted = self._confirmed = False
        self._activity_open = False
        self._pending.clear()
        self._pending_bytes = 0
        if self._cascade:
            # Nie ma sesji do otwarcia: nagranie leci do uszu dopiero po puszczeniu przycisku.
            self._mic_buf.clear()
            self._mic_bytes = 0
            if self._model_busy:
                self._drop_turn = True  # to, co Bibo wlasnie mowi, jest juz nieaktualne
                await self._send({"type": "interrupted"})
        else:
            try:
                await self._ensure_live()  # connect now so it's ready by the time they finish talking
            except Exception:
                log.exception("[%s] couldn't open Gemini Live", self.device)
                await self._error("Can't reach Gemini")

    async def _on_ptt_end(self) -> None:
        """Przycisk puszczony: granica tury. Za krotkie nacisniecie to stukniecie, nie pytanie."""
        self._ptt = False
        if self._cascade:
            if self._mic_bytes >= MIN_UTTERANCE_BYTES:
                await self._send({"type": "state", "state": "thinking"})
                task = asyncio.create_task(self._cascade_turn(b"".join(self._mic_buf)))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                await self._send({"type": "state", "state": "idle"})
            self._mic_buf.clear()
            self._mic_bytes = 0
            return
        if self._activity_open and self._live:
            self._activity_open = False
            await self._send({"type": "state", "state": "thinking"})
            await self._safe_live(self._live.send_realtime_input(activity_end=types.ActivityEnd()))
        else:
            # A tap, too short to send. The device already stopped Bibo talking; if Gemini is still
            # generating, drop the rest of that answer instead of resuming it mid-sentence.
            if self._model_busy:
                self._drop_turn = True
            await self._send({"type": "state", "state": "idle"})

    async def _on_mic(self, chunk: bytes) -> None:
        if not self._ptt:
            return
        if self._cascade:
            # Caly strumien z mikrofonu czeka na puszczenie przycisku: uszy biora jedno nagranie,
            # nie strumien. Przycisk wyznacza granice tury, wiec nie ma czego zgadywac.
            self._mic_buf.append(chunk)
            self._mic_bytes += len(chunk)
            return
        if not self._live:
            return
        if self._activity_open:
            await self._safe_live(self._send_mic(chunk))
            return
        self._pending.append(chunk)
        self._pending_bytes += len(chunk)
        if self._pending_bytes >= MIN_UTTERANCE_BYTES:
            self._activity_open = True
            buffered, self._pending = self._pending, []
            await self._safe_live(self._start_utterance(buffered))

    async def _start_utterance(self, buffered: list[bytes]) -> None:
        # activity_start also interrupts Bibo if it's still talking.
        await self._live.send_realtime_input(activity_start=types.ActivityStart())
        await self._send_mic(b"".join(buffered))

    async def _send_mic(self, pcm: bytes) -> None:
        await self._live.send_realtime_input(audio=types.Blob(data=pcm, mime_type=f"audio/pcm;rate={IN_RATE}"))

    async def _send(self, obj: dict) -> None:
        with contextlib.suppress(ConnectionClosed):
            await self.ws.send(json.dumps(obj))

    async def _send_frame(self, frame: bytes) -> None:
        """Ramka binarna inna niz mowa - dzis tylko bajty do telewizora (0x04)."""
        with contextlib.suppress(ConnectionClosed):
            await self.ws.send(frame)

    def _decode_mic(self, msg: bytes) -> bytes:
        """Mic audio as PCM16 16 kHz, whatever the device sent."""
        if not self._opus_up:
            return msg
        if not msg or msg[0] != opus.KIND_OPUS:
            log.warning("[%s] unexpected binary frame kind", self.device)
            return b""
        return b"".join(self._opus_up.decode(p) for p in opus.unbundle(msg))

    async def _send_audio(self, pcm: bytes, final: bool = False) -> None:
        try:
            if self._opus_down:
                packets = self._opus_down.encode(pcm) + (self._opus_down.flush() if final else [])
                for message in opus.bundle(packets):
                    await self.ws.send(message)
                return
            for i in range(0, len(pcm), DEVICE_FRAME):
                await self.ws.send(pcm[i : i + DEVICE_FRAME])
        except ConnectionClosed:
            pass

    async def _error(self, text: str) -> None:
        await self._send({"type": "card", "title": "Oops", "lines": [text], "mood": "error"})
        await self._send({"type": "state", "state": "idle"})

    # ---- wspolne dla obu potokow -------------------------------------------

    def _hand_to_memory(self) -> None:
        """The conversation is over: let the background brain learn from it (only if the owner spoke)."""
        transcript, self._transcript = self._transcript, []
        if self.hub and any(line.startswith("Owner:") for line in transcript):
            self.hub.remember_conversation("\n".join(transcript))
            log.info("[%s] conversation (%d lines) handed to memory", self.device, len(transcript))

    async def _call_tools(self, calls, utterance_id: int, announce: bool = True) -> list:
        """Woła narzędzia, a gdy się wloką - pokazuje na ekranie, co robi, i mówi to po drodze.

        Ekran i zapowiedź ruszają dopiero po `canned.AFTER_S`, więc szybkie polecenie nie jest
        komentowane dwa razy. Tekst jest stały i nagrany raz (canned.py): mózg nie układa go od nowa.
        Ścieżka Live (`announce=False`) dostaje tylko ekran: głos ma tam swój model.
        """
        work = asyncio.gather(*(tools.call(fc.name, dict(fc.args or {}), self.ctx) for fc in calls))
        done, _ = await asyncio.wait({work}, timeout=canned.AFTER_S)
        if done:
            return await work
        await self._send(activity.for_calls(calls))
        try:
            if announce:
                await self._say_announcement(calls, utterance_id)
            return await work
        finally:
            await self._send(activity.NONE)

    async def _say_announcement(self, calls, utterance_id: int) -> None:
        line = canned.first_line(calls)
        if line is None or utterance_id != self._utterance_id or self._ptt:
            return
        pcm = await self._canned.pcm(line)
        if utterance_id != self._utterance_id or self._ptt or self._drop_turn:
            return  # wlasciciel zaczal mowic w miedzyczasie
        await self._send_card(line.card())
        if pcm:
            await self._send({"type": "caption", "delta": screen_text(line.text)})
            await self._send_audio(pcm, final=True)
            log.info("[%s] zapowiedz: %s", self.device, line.slug)

    # ---- background brain ---------------------------------------------------

    async def _on_inbox_count(self, count: int) -> None:
        """Keep the Stick's badge in step with the inbox, whichever way an update got read."""
        await self._send({"type": "inbox", "count": count})

    def _waiting_count(self) -> int | None:
        """Updates still waiting to be mentioned: not counting ones this session is about to speak."""
        if not self.hub:
            return None
        return max(0, self.hub.count() - len(self._delivering) - len(self._to_deliver))

    def _queue_pending(self) -> None:
        """Queue every waiting update for speaking, except ones already queued or being spoken."""
        taken = {i.id for i in self._to_deliver} | set(self._delivering)
        self._to_deliver += [i for i in self.hub.pending() if i.id not in taken]

    async def _on_schedule(self, wake) -> None:
        """Tell the Stick when to wake on its own next (it only matters once it deep-sleeps)."""
        wake_in = max(5, int((wake - datetime.now()).total_seconds())) if wake else 0
        await self._send({"type": "schedule", "wake_in_s": wake_in})

    async def _on_inbox_item(self, item: InboxItem) -> None:
        self._to_deliver.append(item)
        await self._deliver_next()

    async def _deliver_next(self) -> None:
        """Speak one waiting result, but never over the owner or over Bibo's own answer."""
        if self._ptt or self._model_busy or self._delivering:
            return
        # Check each one is still wanted right before saying it: a reminder cancelled after it was queued
        # (say, from another Stick) is withdrawn from the inbox, and must not be spoken.
        while self._to_deliver and not self.hub.is_pending(self._to_deliver[0].id):
            log.info("[%s] skipping update %s: no longer pending", self.device, self._to_deliver.pop(0).id)
        if not self._to_deliver:
            return
        item = self._to_deliver.pop(0)
        self._delivering = [item.id]
        await self._send({"type": "nudge"})  # chime: something Bibo wasn't asked for is coming
        if item.card:
            await self._send_card(item.card)
        nudge = ("[Background result for the owner, not something they just said. Tell them now in one or two "
                 f"short spoken sentences, as your own news: {item.speak}]")
        try:
            if self._cascade:
                self._last_activity = time.monotonic()
                log.info("[%s] delivering update %s", self.device, item.id)
                self._utterance_id += 1
                await self._cascade_answer(nudge, self._utterance_id)
                return
            await self._ensure_live()
            await self._live.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=nudge)]),
                turn_complete=True,
            )
            self._last_activity = time.monotonic()
            log.info("[%s] delivering update %s", self.device, item.id)
        except Exception:
            log.exception("[%s] couldn't deliver update %s; it stays in the inbox", self.device, item.id)
            self._delivering = []

    async def _send_card(self, card: dict) -> None:
        await self._send({
            **card,
            "type": "card",
            "title": screen_text(card["title"]),
            "lines": [screen_text(line) for line in card["lines"]],
        })

    async def _idle_watchdog(self) -> None:
        """Drop the Gemini session when unused: resets context and stops paying for a growing history."""
        while True:
            await asyncio.sleep(15)
            idle = not self._ptt and time.monotonic() - self._last_activity > self.settings.idle_close_s
            if self._live and idle:
                log.info("[%s] idle for %ss", self.device, self.settings.idle_close_s)
                await self._close_live()
            elif self._chat is not None and idle and not self._model_busy:
                # Historia rosnie z kazda tura i za kazdym razem idzie do modelu jako wejscie;
                # zamkniecie jej po ciszy zeruje ten rachunek i oddaje rozmowe pamieci.
                log.info("[%s] idle for %ss", self.device, self.settings.idle_close_s)
                self._close_chat()
