// Bibo jako Agent IT: pikselowa postac w kapturze na ekranie 135x240 (pionowo), rysowana do bufora
// poza ekranem, zeby nie migalo. Postac i jej ruch liczy agent_scene.h; tu sa napisy i widoki.
//
// Widoki:
//   twarz     - postac 3x z obwodka i poswiata w kolorze stanu, pod nia napis i podpowiedz
//   mowienie  - ta sama postac z ustami od glosnosci, pod nia 3 ostatnie wiersze tego, co mowi
//   odpowiedz - mala postac w naglowku, karta narzedzia i caly zapis; przewijany bocznym przyciskiem
//               (wejscie w przewijanie w trakcie mowienia przelacza z widoku mowienia na ten)
#pragma once
#include <M5Unified.h>

// Connecting: szuka sieci albo przekaznika, zanim pierwszy raz sie polaczyl. Error: stracil go.
enum class Expr { Connecting, Idle, Listening, Sending, Thinking, Working, Happy, Error, Sleeping, Ota, Tired };

// Nad czym pracuje (zdarzenie "activity" z przekaznika): ikonka obok laptopa.
enum class Activity { None, Tv, Agent, Clock, Note, Search };  // ta sama kolejnosc co scene::Kind

// Ikonka na karcie, wedlug pola "icon" z przekaznika. Nieznana nazwa daje None (bez ikonki).
enum class Icon : int8_t { None = -1, Mic = 0 };

constexpr size_t CARD_LINES = 5;

struct Card {
  String title;
  String lines[CARD_LINES];
  size_t count = 0;
  Icon icon = Icon::None;
  bool happy = false;
  bool error = false;  // "Oops": chwila zlosci, zanim pokaze sie tresc
};

namespace face {

void begin();
void render();  // call every loop; throttles itself to ~30 fps

// Face view
void setExpr(Expr e);
void setLevel(float level);              // drives the sound waves while listening and the mouth while speaking
void setStatusText(const String& text);  // small hint under Bibo (e.g. "connecting wifi")
// onPower: kabel USB (komputer albo ladowarka); charging: bateria sie laduje. Przy kablu blyskawica obok
// procentow: zolta, gdy sie laduje, przygaszona, gdy pelna. Zmeczony przy < 15% i bez kabla.
void setBattery(int percent, bool onPower = false, bool charging = false);
void setInbox(int count);                // badge: updates waiting from the background brain
void setClock(int32_t offsetS);          // zegar w lewym gornym rogu: zegar systemowy juz ustawiony, to przesuniecie strefy
void surprise();                         // ~3 s zaskoczenia: nowa wiadomosc albo Bibo zaraz sam cos powie
void playIntro();                        // powitanie po zimnym starcie (~2,6 s), potem biezacy stan
void setProgress(int percent);           // pasek aktualizacji; -1 = brak
// Co robi w stanie Working: ikonka, napis, krok (np. "budze telewizor") i postep n z `of` (0 = nie wiadomo).
void setActivity(Activity kind, const String& label, const String& step, int n, int of);

// Reply view
void clearReply();
void setReplyCard(const Card& card);
void appendReplyText(const String& text);
bool hasReply();
void showReply(bool on);
bool replyVisible();
void setSpeaking(bool speaking);
void scrollReply();    // page down; wraps back to the top at the end
void replyFinished();  // Bibo stopped talking: jump back to the top unless the user has been scrolling

}  // namespace face
