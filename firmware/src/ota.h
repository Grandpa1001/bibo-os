// Aktualizacja firmware'u przez Wi-Fi. Plik przychodzi tym samym polaczeniem co mowa, kawalkami
// oznaczonymi bajtem KIND_OTA, i ladu je w nieuzywanym gniezdzie aplikacji (app0/app1). Dopiero
// gdy dojdzie w calosci i zgodzi sie suma kontrolna, ESP32 przestawia rozruch na nowa wersje -
// przerwane pobieranie nie rusza tej, ktora dziala.
#pragma once

#include <Arduino.h>

namespace ota {

constexpr uint8_t KIND_OTA = 0x03;  // 0x02 to mowa, patrz voice_codec.h

// Przekaznik oferuje wersje. Zapamietujemy ja, ale nic jeszcze nie zaczynamy.
void offered(const String& version, size_t size, const String& md5);

// Czy jest oferta, ktorej jeszcze nie wzielismy.
bool pending();

// Czy wypada teraz aktualizowac: na zasilaniu albo przy naladowanej baterii, i nie w trakcie mowy.
// Wgrywanie trwa kilkadziesiat sekund, wiec na resztce baterii lepiej poczekac do nastepnego razu.
bool allowed(bool idle);

// Zaczyna wgrywanie. Zwraca false, gdy nie da sie otworzyc gniazda.
bool start();

// Czy wgrywanie trwa - wtedy Stick nie zasypia i nie reaguje na przycisk.
bool active();

// Kawalek z przekaznika. Zwraca false, gdy cos nie gra (zla kolejnosc, blad zapisu).
bool feed(const uint8_t* msg, size_t len);

// Ile procent juz doszlo, do pokazania na ekranie.
int progress();

// Czy przyszlo wszystko.
bool complete();

// Domyka i restartuje Sticka. Nie wraca, gdy sie udalo.
bool finish();

// Co poszlo nie tak, do wyslania w ota_done.
const char* error();

// Porzuca zaczete wgrywanie (np. gdy polaczenie padlo w polowie).
void abort();

String version();

// Nowa wersja po aktualizacji jest "na probe": bootloader wroci do poprzedniej przy nastepnym
// starcie, jesli ta sie nie zatwierdzi. Wolac, gdy Stick dogadal sie z przekaznikiem - to dowod, ze
// wstaje, ma siec i mowi protokolem. Po zwyklym starcie nic nie robi.
void confirmRunning();

}  // namespace ota
