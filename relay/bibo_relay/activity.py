"""Co Bibo robi, gdy narzedzie sie wlecze: rodzaj (do ikonki na Sticku) i krotki napis.

Stick bez tego pokazuje mine "mysle" i przy budzeniu telewizora (~30 s), i przy pytaniu do
Hermesa, i przy zwyklym zawahaniu modelu. Z `activity` rysuje Agenta przy laptopie z ikonka
telewizora, dymka, zegarka, kartki albo lupy. (Firmware zna jeszcze ikonke pogody, ale przekaznik
jej nie wysyla, odkad nie ma narzedzi pogodowych.)

Wysylane razem z zapowiedzia (`canned.AFTER_S`), wiec szybkie polecenia nic nie zmieniaja na
ekranie. Kroki telewizora (budze -> lacze) Stick zna sam, z `tv_wake` i `tv_open`.
"""

from .canned import line_for
from .screen import screen_text

KINDS: dict[str, str] = {
    "tv_power": "tv", "tv_app": "tv", "tv_youtube": "tv", "tv_sound": "tv", "tv_playback": "tv",
    "ask_agent": "agent", "check_inbox": "agent", "recall": "agent",
    "remind": "clock", "schedule_briefing": "clock", "watch_for": "clock",
    "cancel_scheduled": "clock", "list_scheduled": "clock",
    "save_note": "note", "list_notes": "note", "start_trip": "note", "end_trip": "note",
}

# Napis pod postacia, gdy zapowiedz nie podaje swojego tytulu.
LABELS: dict[str, str] = {
    "tv": "Telewizor",
    "agent": "Pytam Hermesa",
    "clock": "Ustawiam",
    "note": "Notuję",
    "search": "Szukam",
}

NONE = {"type": "activity", "kind": "none"}


def kind_for(name: str) -> str:
    """Reszta narzedzi to szukanie."""
    return KINDS.get(name, "search")


def for_calls(calls) -> dict:
    """Zdarzenie dla wolnej tury. Przy kilku narzedziach liczy sie pierwsze, ktore ma zapowiedz
    (to ono jest slychac), a bez zapowiedzi - pierwsze w ogole."""
    calls = list(calls)
    chosen, line = calls[0], None
    for fc in calls:
        line = line_for(fc.name, dict(fc.args or {}))
        if line is not None:
            chosen = fc
            break
    kind = kind_for(chosen.name)
    event = {"type": "activity", "kind": kind, "label": screen_text(line.title if line else LABELS[kind])}
    if line is not None:
        event["step"] = screen_text(line.screen)
    return event
