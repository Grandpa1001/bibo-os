"""Aktualizacja firmware'u przez Wi-Fi (OTA).

Firmware jedzie tym samym polaczeniem, co mowa: WebSocket po TLS-PSK. Dzieki temu nie otwieramy
zadnego nowego portu ani endpointu HTTP - urzadzenie jest juz uwierzytelnione kluczem, ktory zna
tylko ono i przekaznik, a kto nie zna klucza, nie dogada sie z serwerem w ogole.

Stick ma dwa gniazda na aplikacje (app0 i app1 w default_8MB.csv), wiec nowa wersja laduje w tym
nieuzywanym. Dopiero gdy w calosci dojdzie i zgodzi sie suma kontrolna, otadata wskazuje ja jako
rozruchowa. Przerwane pobieranie nie rusza dzialajacej wersji - najwyzej pojdzie na marne.

Wersja do wydania to po prostu plik .bin w katalogu BIBO_FIRMWARE_DIR, nazwany bibo-<wersja>.bin.
Przekaznik oferuje to, co tam lezy, gdy rozni sie od wersji urzadzenia - takze wstecz, bo cofniecie
do poprzedniej wersji jest potrzebne rownie czesto jak podbicie.

Wyjatek: wersja, z ktorej Stick sam sie wycofal. Nowy firmware zatwierdza sie dopiero po pierwszym
polaczeniu z przekaznikiem; jesli do niego nie dojdzie (np. pada przy starcie), bootloader wraca do
poprzedniej. Bez pamieci przekaznik zaproponowalby te sama wersje znowu i Stick krecilby sie w kolko:
pobranie, awaria, powrot. Pamiec jest w procesie - restart przekaznika daje wersji jeszcze jedna szanse.
"""

import hashlib
import logging
import pathlib
import re
import struct

log = logging.getLogger("bibo.ota")

KIND_OTA = 0x03  # pierwszy bajt wiadomosci binarnej; 0x02 to mowa (opus.KIND_OPUS)
CHUNK = 4096     # tyle samo, ile najwieksza paczka mowy, wiec Stick nie potrzebuje wiekszego bufora
_NAME = re.compile(r"^bibo-(\d+\.\d+\.\d+)\.bin$")


class Firmware:
    """Plik firmware'u gotowy do wyslania: wersja z nazwy, suma kontrolna policzona raz."""

    def __init__(self, path: pathlib.Path, version: str):
        self.path = path
        self.version = version
        self.data = path.read_bytes()
        self.md5 = hashlib.md5(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)

    def offer(self) -> dict:
        return {"type": "ota_offer", "version": self.version, "size": self.size, "md5": self.md5}

    def chunks(self):
        """Kawalki gotowe do wyslania: [0x03][przesuniecie:4][dane]. Przesuniecie jest w kazdym,
        zeby Stick mogl sprawdzic, czy nic nie wypadlo z kolejnosci, zamiast ufac samej kolejnosci."""
        for at in range(0, len(self.data), CHUNK):
            yield bytes([KIND_OTA]) + struct.pack("<I", at) + self.data[at : at + CHUNK]


def available(folder: str | None) -> Firmware | None:
    """Najnowszy plik firmware'u w katalogu, albo None, gdy katalogu nie ma lub jest pusty."""
    if not folder:
        return None
    base = pathlib.Path(folder).expanduser()
    if not base.is_dir():
        log.debug("katalog firmware'u %s nie istnieje", base)
        return None
    found = []
    for item in base.iterdir():
        match = _NAME.match(item.name)
        if match and item.is_file():
            found.append((_as_tuple(match.group(1)), match.group(1), item))
    if not found:
        return None
    _, version, path = max(found)
    return Firmware(path, version)


def _as_tuple(version: str) -> tuple:
    return tuple(int(part) for part in version.split("."))


def differs(device_version: str | None, firmware: Firmware | None) -> bool:
    """Czy w ogole jest co wysylac. Rozna wersja wystarczy - takze nizsza, zeby dalo sie cofnac."""
    if firmware is None:
        return False
    return (device_version or "").strip() != firmware.version


_installed: dict[str, str] = {}      # urzadzenie -> wersja, ktora potwierdzilo wgranie (ota_done ok)
_refused: dict[str, set[str]] = {}   # urzadzenie -> wersje, z ktorych sie wycofalo


def installed(device: str, version: str) -> None:
    """Stick potwierdzil wgranie i idzie na restart. Sprawdzimy to przy jego nastepnym hello."""
    _installed[device] = version


def rolled_back(device: str, device_version: str | None) -> str | None:
    """Wola sie przy kazdym hello. Zwraca wersje, z ktorej Stick wlasnie sie wycofal (i odtad jej
    nie proponujemy), albo None, gdy wszystko w porzadku."""
    expected = _installed.pop(device, None)
    if expected is None or (device_version or "").strip() == expected:
        return None
    _refused.setdefault(device, set()).add(expected)
    return expected


def refused(device: str, firmware: Firmware | None) -> bool:
    return firmware is not None and firmware.version in _refused.get(device, set())
