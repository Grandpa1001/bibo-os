// Polskie znaki na ekranie bez osobnej czcionki.
//
// Wszystkie czcionki w M5GFX konczą się na 0x7e (sprawdzone: DejaVu18 ma zakres 0x20..0x7e), a jedyne
// unicodowe, jakie biblioteka niesie, to japonskie efont-y po ~467 KB. Na ekran 240 x 135, gdzie cala
// postac jest pikselowa, prostsza i tansza jest inna droga: rysujemy lacinska podstawe litery istniejaca
// czcionka, a znak diakrytyczny DORYSOWUJEMY kilkoma pikselami.
//
// Dzieki temu uklad tekstu zostaje dokladnie taki, jaki byl (podstawy sa zwyklymi znakami ASCII, wiec
// szerokosci i zawijanie sie nie zmieniaja), a firmware nie rosnie ani o bajt.
#pragma once
#include <M5Unified.h>

namespace pltext {

// Tekst bez ogonkow: same podstawy ASCII. Do mierzenia i obcinania.
String fold(const String& utf8);

// Szerokosc w pikselach przy biezacej czcionce.
int32_t width(M5Canvas& canvas, const String& utf8);

// Rysuje tekst z ogonkami, honorujac biezacy datum i czcionke. Zwraca szerokosc.
// Kolor podaje wywolujacy: i tak ustawia go linijke wyzej, a zgadywanie go z TextStyle
// zawiodloby przy czarnym tekscie.
int32_t draw(M5Canvas& canvas, const String& utf8, int32_t x, int32_t y, uint16_t color);

// Najwieksza liczba BAJTOW nie dluzsza niz `maxWidth` pikseli, zawsze na granicy znaku:
// ciecie w srodku dwubajtowej litery daloby krzak zamiast "s".
int cutToWidth(M5Canvas& canvas, const String& utf8, int32_t maxWidth);

// Indeks poprzedniej granicy znaku, zeby obcinanie nie rozrywalo liter.
int prevBoundary(const String& utf8, int index);

}  // namespace pltext
