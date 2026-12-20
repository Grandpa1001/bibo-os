"""Tekst dla ekranu Sticka.

Stick rysuje ASCII plus dziewiec polskich liter - ogonki dorysowuje sam, patrz
firmware/src/pltext.cpp. Wszystko inne trzeba tu sprowadzic do ASCII, zeby nie wyszly puste
prostokaty: typografie mapujemy, akcenty rozkladamy ("Ano Nuevo" zamiast "Año Nuevo").
"""

import unicodedata

_ASCII = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
                        "—": "-", "…": "...", "°": "", " ": " ",
                        "ø": "o", "Ø": "O", "đ": "d",
                        "æ": "ae", "Æ": "AE", "ß": "ss"})

# Te dziewiec liter i ich wielkie odpowiedniki Stick umie narysowac, wiec ida do niego bez zmian.
_POLSKIE = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")


def screen_text(text: str) -> str:
    out = []
    for ch in text.translate(_ASCII):
        out.append(ch if ch in _POLSKIE
                   else unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode())
    return "".join(out)
