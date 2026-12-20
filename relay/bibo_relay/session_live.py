"""Potok Live: jedna sesja Gemini Live, dzwiek -> dzwiek (BIBO_PIPELINE=live).

Czesc BiboSession (session.py), wydzielona dla czytelnosci: stan rozmowy, wysylanie do Sticka
i narzedzia sa w session.py, tu tylko otwieranie sesji Live i obsluga jej wiadomosci.
"""

import asyncio
import logging
from contextlib import AsyncExitStack
from datetime import datetime

from google.genai import types

from . import cascade, tools
from .persona import system_prompt
from .screen import screen_text

log = logging.getLogger("bibo.session")


class LivePipeline:
    def _live_config(self) -> types.LiveConnectConfig:
        return types.LiveConnectConfig.model_validate({
            "response_modalities": ["AUDIO"],
            "system_instruction": system_prompt(self.settings, datetime.now(), self._waiting_count(),
                                                self.hub.brief() if self.hub else None),
            # Rozmawiamy tylko po polsku. Bez tego model zgadywał język wejścia i krótkie „halo"
            # rozpoznał jako hiszpańskie „¿Qué?".
            "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": self.settings.voice}},
                              "language_code": "pl-PL"},
            "tools": [{"google_search": {}}, {"function_declarations": tools.declarations(self.hub is not None)}],
            # Słuchamy wyłącznie polskiego. Jawna lista języków zastępuje automatyczne rozpoznawanie
            # (pole `language_auto` to obiekt konfiguracji tego automatu, nie przełącznik — wyłącza się
            # je pomijając). Bez tego model brał polską mowę za niemiecką („Ich mag dich") i ukraińską.
            # Samo `speech_config.language_code` nie wystarcza: ono dotyczy głosu na wyjściu.
            "input_audio_transcription": {"language_codes": ["pl-PL"]},
            "output_audio_transcription": {"language_codes": ["pl-PL"]},
            # NIE dodawaj tu "enable_affective_dialog": gemini-3.8-live tego nie obsluguje i sesja
            # sie NIE OTWIERA ("1007 Emotion awareness is not supported for this model"), czyli Bibo
            # milknie calkowicie. Sprawdzone 14 grudnia 2026. Przez to pospiech wlasciciela Bibo
            # poznaje tylko ze slow, nie z tonu glosu.
            # Push-to-talk: the button marks turns, not Gemini's voice activity detection.
            "realtime_input_config": {"automatic_activity_detection": {"disabled": True}},
        })

    async def _ensure_live(self) -> None:
        if self._live is not None:
            # Wyciąg pamięci wchodzi do polecenia systemowego tylko przy otwarciu sesji, a zapis
            # pamięci kończy się kilka sekund PO zamknięciu rozmowy. Sesja otwarta zaraz potem niesie
            # więc wyciąg sprzed niej i Bibo nie wie tego, co dopiero co zapamiętał. Między rozmowami
            # (pusty zapis) otwieramy ją na nowo; w trakcie rozmowy nigdy, bo zamknięcie oddałoby
            # pamięci urwaną połowę.
            if self.hub and not self._transcript and self.hub.brief() != self._brief_at_open:
                log.info("[%s] memory brief changed: reopening with it", self.device)
                await self._close_live()
            else:
                return
        stack = AsyncExitStack()
        live = await stack.enter_async_context(
            self.client.aio.live.connect(model=self.settings.model, config=self._live_config())
        )
        self._live, self._stack = live, stack
        self._brief_at_open = self.hub.brief() if self.hub else None
        self._recv_task = asyncio.create_task(self._receive_loop(live))
        log.info("[%s] Gemini Live session opened (%s)", self.device, self.settings.model)

    async def _close_live(self) -> None:
        live, stack, task = self._live, self._stack, self._recv_task
        self._live = self._stack = self._recv_task = None
        self._activity_open = False
        if task and task is not asyncio.current_task():
            task.cancel()
        if stack:
            try:
                await stack.aclose()
            except Exception:
                log.debug("error closing Gemini session", exc_info=True)
        if live:
            log.info("[%s] Gemini Live session closed", self.device)
        self._hand_to_memory()

    async def _safe_live(self, coro) -> None:
        try:
            await coro
        except Exception:
            log.exception("[%s] Gemini send failed; will reconnect on next press", self.device)
            await self._close_live()
            await self._error("Lost Gemini, try again")

    async def _receive_loop(self, live) -> None:
        try:
            while True:
                got_any = False
                # receive() ends after each turn_complete, so keep re-entering it.
                async for msg in live.receive():
                    got_any = True
                    await self._on_live_message(live, msg)
                if not got_any:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] Gemini receive loop ended", self.device)
        if self._live is live:
            await self._close_live()

    async def _on_live_message(self, live, msg) -> None:
        if msg.go_away:
            log.info("[%s] Gemini will close this session soon (time left %s)", self.device, msg.go_away.time_left)

        if msg.tool_call:
            calls = msg.tool_call.function_calls or []
            if self._delivering:
                # A delivery turn passes on text from outside (Hermes, the web): it must not act. The owner
                # can ask for anything it suggests themselves.
                log.warning("[%s] ignoring %s during an update", self.device, ", ".join(fc.name for fc in calls))
                await live.send_tool_response(function_responses=[
                    types.FunctionResponse(id=fc.id, name=fc.name, response={
                        "error": "Tools are off while passing on an update. Just say the update."})
                    for fc in calls])
                return
            await self._send({"type": "state", "state": "thinking"})
            results = await self._call_tools(calls, self._utterance_id, announce=False)
            self._confirmed = False  # a new result deserves to be heard
            self._acted = self._acted or any(
                fc.name in tools.ACTION_TOOLS and "error" not in r.data for fc, r in zip(calls, results, strict=True))
            for fc, r in zip(calls, results, strict=True):
                args = ", ".join(f"{k}={v}" for k, v in (fc.args or {}).items())
                self._transcript.append(f"[Bibo used {fc.name}({args})]")
                # Bez tego nie widac w dzienniku, czy Bibo cokolwiek zlecil: wywolania narzedzi szly
                # tylko do zapisu rozmowy, wiec "czy to poszlo do Hermesa?" nie dalo sie sprawdzic.
                failed = isinstance(r.data, dict) and "error" in r.data
                log.info("[%s] tool %s(%s) -> %s", self.device, fc.name, args,
                         f"error: {r.data['error']}" if failed else "ok")
                if r.card:
                    await self._send_card(r.card)
            await live.send_tool_response(
                function_responses=[
                    types.FunctionResponse(id=fc.id, name=fc.name, response=r.data) for fc, r in zip(calls, results, strict=True)
                ]
            )

        sc = msg.server_content
        if not sc:
            return
        if sc.interrupted:
            await self._send({"type": "interrupted"})
        if sc.input_transcription and sc.input_transcription.text:
            self._heard += sc.input_transcription.text
        if sc.model_turn:
            if not self._model_busy and self._confirmed and not self._delivering and not self._ptt:
                # Gemini sometimes confirms an action twice (around the call, then again on the result).
                log.info("[%s] dropping a repeated confirmation", self.device)
                self._drop_turn = True
            self._model_busy = True
        # While the button is held, or after a hushing tap, anything Bibo was still saying is stale.
        mute = self._ptt or self._drop_turn
        if sc.model_turn and not mute:
            for part in sc.model_turn.parts or []:
                if part.inline_data and part.inline_data.data:
                    self._audio_bytes += len(part.inline_data.data)
                    await self._send_audio(part.inline_data.data)
        if sc.output_transcription and sc.output_transcription.text and not mute:
            delta = sc.output_transcription.text
            self._caption += delta
            await self._send({"type": "caption", "delta": screen_text(delta)})
        if sc.turn_complete:
            if self._heard.strip():
                log.info("[%s] you: %s", self.device, self._heard.strip())
                self._transcript.append(f"Owner: {self._heard.strip()}")
            if self._caption.strip():
                who = "Bibo (passing on a background result)" if self._delivering else "Bibo"
                self._transcript.append(f"{who}: {self._caption.strip()}")
            speech_s = self._audio_bytes / cascade.SPEAKER_BYTES_PER_S
            log.info("[%s] bibo (%.1fs audio): %s", self.device, speech_s, self._caption.strip() or "-")
            if self._caption.strip() and not self._audio_bytes:
                log.warning("[%s] turn had a transcript but no audio", self.device)
            self._model_busy = self._drop_turn = False
            spoke = self._audio_bytes > 0
            if spoke and self._acted and not self._delivering:
                self._confirmed = True
            self._heard = self._caption = ""
            self._audio_bytes = 0
            if self._opus_down:
                await self._send_audio(b"", final=True)  # the last partial Opus frame
            await self._send({"type": "turn_complete"})
            if self._delivering and spoke:
                delivered, self._delivering = self._delivering, []
                await self.hub.mark_delivered(delivered)  # the hub updates the badge
            await self._deliver_next()
