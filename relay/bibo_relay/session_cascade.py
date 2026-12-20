"""Potok kaskady: uszy -> mozg -> usta, trzy modele z tekstem miedzy nimi (BIBO_PIPELINE=cascade).

Czesc BiboSession (session.py), wydzielona dla czytelnosci: stan rozmowy, wysylanie do Sticka
i narzedzia sa w session.py, tu tylko przebieg tury. Bezstanowe kawalki (transkrypcja, synteza,
mastering) sa w cascade.py.
"""

import logging
import time
from datetime import datetime

from google.genai import types

from . import cascade, tools
from .persona import system_prompt
from .screen import screen_text

log = logging.getLogger("bibo.session")


class CascadePipeline:
    def _ensure_chat(self):
        """Mozg trzyma historie rozmowy tak, jak robila to sesja Live."""
        if self._chat is not None and self.hub and not self._transcript \
                and self.hub.brief() != self._brief_at_open:
            # Ten sam powod co w _ensure_live: zapis pamieci konczy sie PO rozmowie, wiec rozmowe
            # otwarta zaraz potem trzeba zalozyc od nowa, zeby niosla swiezy wyciag.
            log.info("[%s] memory brief changed: reopening with it", self.device)
            self._close_chat()
        if self._chat is None:
            self._chat = self.client.aio.chats.create(
                model=self.settings.brain_model,
                config=cascade.brain_config(
                    system_prompt(self.settings, datetime.now(), self._waiting_count(),
                                  self.hub.brief() if self.hub else None),
                    tools.declarations(self.hub is not None),
                ),
            )
            self._brief_at_open = self.hub.brief() if self.hub else None
            log.info("[%s] kaskada: rozmowa otwarta (%s)", self.device, self.settings.brain_model)
        return self._chat

    def _close_chat(self) -> None:
        if self._chat is not None:
            self._chat = None
            log.info("[%s] kaskada: rozmowa zamknieta", self.device)
        self._hand_to_memory()

    async def _cascade_turn(self, pcm: bytes) -> None:
        """Jedno przycisniecie przycisku, od nagrania do mowy."""
        async with self._turn_lock:
            utterance_id = self._utterance_id
            try:
                heard = await cascade.transcribe(self.client, self.settings.stt_model, pcm, cascade.MIC_RATE)
            except Exception:
                log.exception("[%s] kaskada: uszy nie odpowiedzialy", self.device)
                await self._error("Nie dosłyszałem")
                return
            if utterance_id != self._utterance_id:
                return  # w miedzyczasie powiedzial cos innego
            if not heard:
                log.info("[%s] kaskada: w nagraniu nie bylo mowy (%.1fs)", self.device, len(pcm) / (cascade.MIC_RATE * 2))
                await self._send({"type": "state", "state": "idle"})
                await self._send({"type": "turn_complete"})
                return
            log.info("[%s] you: %s", self.device, heard)
            self._transcript.append(f"Owner: {heard}")
            self._last_activity = time.monotonic()
            await self._cascade_answer(heard, utterance_id)

    async def _cascade_answer(self, prompt: str, utterance_id: int) -> None:
        """Mozg: odpowiedz, po drodze obsluguj narzedzia; potem usta."""
        self._model_busy = True
        try:
            chat = self._ensure_chat()
            reply = await chat.send_message(prompt)
            for _ in range(3):  # tyle rund narzedzi wystarcza; wiecej znaczy, ze model sie zapetlil
                calls = cascade.function_calls(reply)
                if not calls:
                    break
                if self._delivering:
                    # Tura, ktora przekazuje cudzy tekst (Hermes, sieć), nie ma prawa nic zrobic.
                    log.warning("[%s] ignoring %s during an update", self.device,
                                ", ".join(fc.name for fc in calls))
                    reply = await chat.send_message([types.Part(function_response=types.FunctionResponse(
                        name=fc.name, response={"error": "Tools are off while passing on an update."}))
                        for fc in calls])
                    continue
                await self._send({"type": "state", "state": "thinking"})
                results = await self._call_tools(calls, utterance_id)
                self._confirmed = False
                self._acted = self._acted or any(
                    fc.name in tools.ACTION_TOOLS and "error" not in r.data
                    for fc, r in zip(calls, results, strict=True))
                for fc, r in zip(calls, results, strict=True):
                    args = ", ".join(f"{k}={v}" for k, v in (fc.args or {}).items())
                    self._transcript.append(f"[Bibo used {fc.name}({args})]")
                    failed = isinstance(r.data, dict) and "error" in r.data
                    log.info("[%s] tool %s(%s) -> %s", self.device, fc.name, args,
                             f"error: {r.data['error']}" if failed else "ok")
                    if r.card:
                        await self._send_card(r.card)
                reply = await chat.send_message([
                    types.Part(function_response=types.FunctionResponse(name=fc.name, response=r.data))
                    for fc, r in zip(calls, results, strict=True)])
            said = cascade.reply_text(reply)
            if not said:
                log.warning("[%s] kaskada: mozg nie dal tekstu", self.device)
                await self._error("Zaciąłem się")
                return
            await self._cascade_speak(said, utterance_id)
        except Exception:
            log.exception("[%s] kaskada: tura przerwana", self.device)
            await self._error("Coś poszło nie tak")
        finally:
            self._model_busy = False
            self._drop_turn = False

    async def _cascade_speak(self, said: str, utterance_id: int) -> None:
        """Usta: dzwiek i napis ida razem, kawalek po kawalku, w miare jak synteza splywa."""
        screen = cascade.strip_tags(said)
        if utterance_id != self._utterance_id or self._ptt:
            return  # juz mowi cos nowego
        sent = 0
        try:
            async for pcm in cascade.speak(self.client, self.settings.tts_model, self.settings.voice,
                                           said, self.settings.tts_style, self.settings.tts_loudness):
                if utterance_id != self._utterance_id or self._ptt or self._drop_turn:
                    log.info("[%s] kaskada: mowa porzucona, wlasciciel mowi", self.device)
                    return
                if not sent and screen:
                    # Napis rusza razem z pierwszym kawalkiem dzwieku, nie wczesniej.
                    await self._send({"type": "caption", "delta": screen_text(screen)})
                await self._send_audio(pcm)
                sent += len(pcm)
        except Exception:
            log.exception("[%s] kaskada: usta nie odpowiedzialy", self.device)
            await self._error("Zabrakło mi głosu")
            return
        log.info("[%s] bibo (%.1fs audio): %s", self.device, sent / cascade.SPEAKER_BYTES_PER_S, said)
        self._transcript.append(
            f"{'Bibo (passing on a background result)' if self._delivering else 'Bibo'}: {screen}")
        if self._opus_down:
            await self._send_audio(b"", final=True)
        self._audio_bytes = sent
        if self._acted and not self._delivering:
            self._confirmed = True
        await self._send({"type": "turn_complete"})
        self._audio_bytes = 0
        if self._delivering:
            delivered, self._delivering = self._delivering, []
            await self.hub.mark_delivered(delivered)
        await self._deliver_next()
