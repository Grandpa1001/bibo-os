// Cienki tunel do telewizora w domowej sieci.
//
// Stick nie wie nic o protokole telewizora: przenosi bajty tam i z powrotem, a cala rozmowe (TLS,
// SSAP, cokolwiek przyjdzie pozniej) prowadzi przekaznik. Dzieki temu zmiana sposobu sterowania
// telewizorem nie wymaga nowego firmware'u - a kazdy nowy firmware kosztuje build i OTA.
//
// Dwie rzeczy Stick robi sam, bo nikt inny nie moze. Po pierwsze otwiera polaczenie: przekaznik
// stoi na VPS i do sieci domowej nie dosiega. Po drugie wysyla magic packety, bo wylaczony
// telewizor nie ma adresu IP, tylko nasluchujace radio.
//
// Adres telewizora siedzi w NVS, a nie w ramce od przekaznika, i tunel otwiera sie wylacznie pod
// ten adres i na porty telewizora. To jest zabezpieczenie, nie wygoda: inaczej tunel bylby
// uniwersalna droga z internetu do kazdego urzadzenia w domu.
#pragma once
#include <Arduino.h>

namespace tvlink {

constexpr uint8_t KIND_TV = 0x04;  // 0x02 to mowa, 0x03 firmware (patrz ota.h)

using SendBin = void (*)(const uint8_t*, size_t);
using SendTxt = void (*)(const String&);

void begin(SendBin bin, SendTxt txt);
bool configured();  // czy w NVS jest adres telewizora

void open(uint8_t id, uint16_t port);           // {"type":"tv_open","id":n,"port":3001}
void feed(const uint8_t* payload, size_t len);  // ramka 0x04 + id + bajty, od przekaznika do telewizora
void close(uint8_t id);                         // {"type":"tv_close","id":n}
void wake(uint16_t seconds);                    // {"type":"tv_wake","seconds":30}
void poll();                                    // w loop(): bajty z telewizora i kolejny pakiet budzika
bool busy();                                    // tunel otwarty albo budzik leci - nie czas na sen
void dropAll();                                 // zerwane polaczenie z przekaznikiem

}  // namespace tvlink
