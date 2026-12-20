"""Turn the user's own words for a day ("tomorrow", "Saturday") into a date on the relay.

Gemini is unreliable at date arithmetic (it sent tomorrow's date for "today"), so tools take the day as
spoken and the relay resolves it against the local clock.
"""

import re
from datetime import date, timedelta

from .registry import ToolError

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Bibo: użytkownik mówi po polsku, więc Gemini przekaże polskie słowo. Rdzenie, nie całe wyrazy, bo nazwa
# dnia bywa odmieniona: "w sobotę", "na piątek", "do środy". Kolejność musi odpowiadać WEEKDAYS.
WEEKDAY_STEMS_PL = ["poniedzia[łl]", "wtor", "[śs]rod", "czwart", "pi[ąa]t", "sobot", "niedziel"]

DAY_PARAM = {
    "type": "STRING",
    "description": 'Which day, in the user\'s own words, Polish included: "dziś", "jutro", "pojutrze", '
    '"w sobotę", "w przyszły poniedziałek", "za trzy dni", or "today", "tomorrow", "saturday". '
    "Omit for today. Do not convert it to a date yourself.",
}


def resolve_day(day: str | None, today: date) -> date:
    if not day:
        return today
    d = day.strip().lower()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):  # tolerate a model that still sends ISO dates
        return date.fromisoformat(d)
    # Word boundaries matter: "sunday afternoon" contains "day after", "today" contains "day".
    # Kolejność ma znaczenie i po polsku: "pojutrze" zawiera "jutr", więc musi być sprawdzone pierwsze.
    if re.search(r"\bday after\b", d) or "overmorrow" in d or re.search(r"\bpojutrz", d):
        return today + timedelta(days=2)
    if re.match(r"(tomorrow|tmr)\b", d) or re.search(r"\bjutr(?:o|a|em)?\b", d):
        return today + timedelta(days=1)
    for i, (name, stem) in enumerate(zip(WEEKDAYS, WEEKDAY_STEMS_PL, strict=True)):
        if re.search(rf"\b{name}\b", d) or re.search(rf"\b{stem}", d):
            delta = (i - today.weekday()) % 7
            if delta == 0 and re.search(r"\bnext\b|\bprzysz[łl]|\bnast[ęe]pn", d):
                delta = 7
            return today + timedelta(days=delta)
    if re.match(r"(today|tonight|now|right now|this|later)\b", d) or \
            re.search(r"\bdzi[śs]\b|\bdzisiaj\b|\bteraz\b|\bdzi[śs] wieczorem\b|\bwieczorem\b|\bdzien\b", d):
        return today
    m = re.search(r"in (\d+) days?|za (\d+) dni", d)
    if m:
        return today + timedelta(days=int(m.group(1) or m.group(2)))
    raise ToolError(f"Nie wiem, który dzień znaczy '{day}'.")


# Skróty bez ogonków: font Sticka rysuje ASCII, a "śr" wyszłoby jako "?r".
WEEKDAY_SHORT_PL = ["pon", "wt", "sr", "czw", "pt", "sob", "nd"]


def describe_day(target: date, today: date) -> str:
    """'dzis', 'jutro' albo 'sob 27.9', na tytuły kart. Tylko ASCII — tyle rysuje font Sticka."""
    delta = (target - today).days
    if delta == 0:
        return "dzis"
    if delta == 1:
        return "jutro"
    return f"{WEEKDAY_SHORT_PL[target.weekday()]} {target.day}.{target.month}"
