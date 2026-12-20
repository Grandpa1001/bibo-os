"""Uszy -> mozg -> usta: trzy modele zamiast jednej sesji Live.

Live API oddaje tylko dzwiek, wiec nie da sie w nim wstawic znacznikow (<sigh>, <snort>) ani
narzucic stylu mowy. Kaskada rozbija ture na trzy wywolania, miedzy ktorymi przechodzi TEKST:

    gemini-transcribe-1        uszy   PCM z mikrofonu -> co powiedzial wlasciciel
    gemini-3.1-flash-lite      mozg   tekst + persona + narzedzia -> odpowiedz Bibo
    gemini-3.8-flash-lite-tts  usta   odpowiedz (ze znacznikami) -> PCM na glosnik

Kosztuje to jedna-dwie sekundy wiecej niz Live i mniej wiecej tyle samo pieniedzy (minuta mowy
z Flash-Lite TTS to 0,009 USD wobec 0,018 USD w Live), a daje znaczniki i styl.

Tu siedza same bezstanowe kawalki. Orkiestracja tury jest w session.py.
"""

import io
import logging
import re
import wave
from collections.abc import AsyncIterator

import numpy as np

from google import genai
from google.genai import types

log = logging.getLogger("bibo.cascade")

MIC_RATE = 16000      # co przysyla Stick
SPEAKER_RATE = 24000  # co gra Stick, i co oddaje TTS
SPEAKER_BYTES_PER_S = SPEAKER_RATE * 2  # PCM16 mono

# Znaczniki, ktore Gemini TTS odgrywa jako dzwiek. Model chce ich po angielsku nawet w polskim
# zdaniu ("If your transcript is in a non-English language, continue to use English inline tags").
# Na ekran nie ida - stad _TAG.
TAGS = (
    "laugh", "laughter", "chuckle", "chuckles", "giggle", "snicker", "cackle",
    "sigh", "sighs", "yawn", "groan", "exhales", "phew", "snort", "tsk", "pff",
    "hiss", "grr", "argh", "breath", "heavy breath", "pant",
    "short pause", "long pause", "whispering", "whispers",
    "cough", "throat-clearing", "sneeze", "grunt", "gasp",
    "cry", "sob", "whimper", "moan", "scream", "shriek", "shout", "cheer", "growl",
)
_TAG = re.compile(r"<\s*(" + "|".join(re.escape(t) for t in TAGS) + r")\s*>", re.IGNORECASE)


def strip_tags(text: str) -> str:
    """Co idzie na ekran: bez znacznikow, ktore sa instrukcja dla glosu, nie slowami."""
    return re.sub(r"\s{2,}", " ", _TAG.sub("", text)).strip()


def wav_from_pcm(pcm: bytes, rate: int = MIC_RATE) -> bytes:
    """Uszy biora plik, nie goly strumien: PCM16 mono -> WAV."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def pcm_from_wav(raw: bytes) -> bytes:
    """Gemini TTS oddaje WAV z naglowkiem RIFF; na Sticka idzie samo PCM 24 kHz mono 16 bit.

    Chunk "data" trzeba wziac na dlugosc, ktora sam deklaruje, bo nie jest ostatni: Gemini dokleja
    za nim C2PA, czyli metadane o pochodzeniu nagrania (ok. 7,7 kB). Branie wszystkiego do konca
    pliku wpuszczalo te metadane na glosnik jako ~160 ms probek - to byl ow trzask na koncu kazdej
    wypowiedzi, slyszalny tak samo w plikach na komputerze, bo siedzial w samych danych.
    """
    if raw[:4] != b"RIFF":
        return raw
    at = 12
    while at + 8 <= len(raw):
        cid = raw[at : at + 4]
        size = int.from_bytes(raw[at + 4 : at + 8], "little")
        if cid == b"data":
            return raw[at + 8 : at + 8 + size]
        at += 8 + size + (size & 1)  # chunki sa wyrownane do parzystej liczby bajtow
    return raw[44:]


async def transcribe(client: genai.Client, model: str, pcm: bytes, rate: int = MIC_RATE) -> str:
    """Uszy. Zwraca to, co uslyszal, albo pusty napis, gdy w nagraniu nie bylo mowy."""
    reply = await client.aio.models.generate_content(
        model=model,
        contents=[types.Content(parts=[
            types.Part(text="Transcribe this audio verbatim in Polish. Output only the words spoken."),
            types.Part(inline_data=types.Blob(mime_type="audio/wav", data=wav_from_pcm(pcm, rate))),
        ])],
        # Sam prompt NIE wystarcza: krotkie "co" wracalo jako hinduskie "\u0938\u094b", "halo" jako niemieckie
        # "Hallo", a na urzadzeniu polskie zdanie przyszlo jako hiszpanskie "\u00bfVes?". Jawna lista jezykow
        # zastepuje automatyczne rozpoznawanie - ten sam mechanizm, co input_audio_transcription w Live.
        config=types.GenerateContentConfig(
            audio_transcription_config=types.AudioTranscriptionConfig(language_codes=["pl-PL"])),
    )
    return (reply.text or "").strip()


class Mastering:
    """Kompresor glosnosci dla strumienia syntezy.

    Dawniej master() dostawalo cala wypowiedz naraz i liczylo obwiednie na gotowym materiale. Przy
    strumieniu material doplywa po 40 ms, wiec wzmocnienie trzeba prowadzic przez granice paczek -
    inaczej na kazdym styku bylby slyszalny skok. Stad wygladzanie jednobiegunowe: pamieta ostatnia
    wartosc i dochodzi do nowej, cokolwiek przyjdzie.
    """

    def __init__(self, loudness: float = 0.6, win_ms: int = 20, ceiling: float = 0.95,
                 smoothing: float = 0.3):
        lo = min(1.0, max(0.0, loudness))
        self._target = 0.20 + 0.30 * lo
        self._max_gain = 6.0 + 12.0 * lo
        self._win = int(SPEAKER_RATE * win_ms / 1000)
        self._ceiling = ceiling
        self._smoothing = smoothing
        self._gain = 1.0
        self._pending = np.zeros(0, dtype=np.float32)

    def feed(self, pcm: bytes) -> bytes:
        """Przyjmuje surowe PCM16, oddaje tyle przetworzonego, ile wypelnilo cale okna."""
        x = np.concatenate([self._pending, _as_float(pcm)])
        full = len(x) // self._win * self._win
        self._pending = x[full:]
        return self._apply(x[:full]) if full else b""

    def finish(self, fade_ms: int = 15, tail_ms: int = 80) -> bytes:
        """Domyka wypowiedz: reszta probek, wyciszenie i chwila ciszy dla kodeka Sticka."""
        y = _as_float(self._apply(self._pending))
        self._pending = np.zeros(0, dtype=np.float32)
        fade = min(int(SPEAKER_RATE * fade_ms / 1000), len(y))
        if fade:
            y[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        return _as_pcm(np.concatenate([y, np.zeros(int(SPEAKER_RATE * tail_ms / 1000), np.float32)]))

    def _apply(self, x: np.ndarray) -> bytes:
        if not len(x):
            return b""
        n = len(x) // self._win
        if not n:
            # Ogon krotszy niz jedno okno. Zdarza sie na samym koncu wypowiedzi, gdy Gemini utnie
            # ostatnia paczke w polowie okna: nie ma wtedy z czego liczyc obwiedni. Domykamy go
            # ostatnim znanym wzmocnieniem - wczesniej leciało ValueError z reshape i cała
            # wypowiedz szla do kosza ("Zabrakło mi głosu").
            return _as_pcm(np.tanh(x * self._gain / self._ceiling) * self._ceiling)
        env = np.sqrt((x.reshape(n, self._win) ** 2).mean(axis=1)).clip(1e-4)
        gains = np.empty(n, dtype=np.float32)
        for i, want in enumerate(np.clip(self._target / env, 0.0, self._max_gain)):
            self._gain += (want - self._gain) * self._smoothing
            gains[i] = self._gain
        curve = np.interp(np.arange(len(x)), (np.arange(n) + 0.5) * self._win, gains)
        return _as_pcm(np.tanh(x * curve / self._ceiling) * self._ceiling)


def _as_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def _as_pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


async def speak(client: genai.Client, model: str, voice: str, text: str,
                style: str | None = None, loudness: float = 0.6) -> AsyncIterator[bytes]:
    """Usta. Oddaje PCM16 mono 24 kHz kawalkami, w miare jak Gemini je syntetyzuje.

    Strumien zamiast jednej odpowiedzi skraca czas do pierwszego dzwieku z ~2,2 s do ~0,3 s. Przy
    okazji znika klopot z WAV-em: strumien idzie jako audio/l16, czyli samo PCM, wiec nie ma
    naglowka RIFF ani doklejonego za nim chunka C2PA (patrz pcm_from_wav).
    """
    part = types.Part(text=text)
    if style:
        # speech_metadata siedzi na Part, NIE na Content: na Content pydantic odrzuca je jako extra field.
        part.speech_metadata = types.SpeechMetadata(style=style)
    stream = await client.aio.models.generate_content_stream(
        model=model,
        contents=[types.Content(parts=[part])],
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))),
        ),
    )
    mastering = Mastering(loudness)
    async for chunk in stream:
        for candidate in chunk.candidates or []:
            for piece in candidate.content.parts or []:
                blob = piece.inline_data
                if blob and blob.data:
                    ready = mastering.feed(pcm_from_wav(blob.data))
                    if ready:
                        yield ready
    yield mastering.finish()


def brain_config(system_instruction: str, declarations: list[dict]) -> types.GenerateContentConfig:
    """Mozg dostaje persone i narzedzia. Wyszukiwarki Google tu nie ma - Flash-Lite jej nie wspiera,
    a Bibo i tak oddaje wszystko, co wymaga swiezych danych, Hermesowi przez ask_agent."""
    return types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        # Wywolania narzedzi obsluguje session.py, zeby karty trafialy na ekran i do zapisu rozmowy.
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def reply_text(reply) -> str:
    """Sam tekst odpowiedzi, z pominieciem czesci z wywolaniami narzedzi."""
    out = []
    for cand in reply.candidates or []:
        for part in (cand.content.parts if cand.content else None) or []:
            if part.text:
                out.append(part.text)
    return "".join(out).strip()


def function_calls(reply) -> list:
    calls = []
    for cand in reply.candidates or []:
        for part in (cand.content.parts if cand.content else None) or []:
            if part.function_call:
                calls.append(part.function_call)
    return calls
