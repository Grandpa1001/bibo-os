#include "face.h"

#include "agent_scene.h"
#include "pltext.h"

#include <esp_attr.h>
#include <time.h>
#include <vector>

namespace face {
namespace {

constexpr int W = 135, H = 240;  // pionowo: przedni przycisk wypada pod postacia
constexpr int PANEL_Y = 176;     // pod stopami (rzad 56 kratki = 168 px): napisy

// ---- kolory ----------------------------------------------------------------------

constexpr uint16_t BG = scene::BG;
constexpr uint16_t TEXT = scene::rgb(0xf1f0fc);
constexpr uint16_t TEXT_SOFT = scene::rgb(0x8e96c4);
constexpr uint16_t DIM = scene::rgb(0x2a2e4e);    // tor paska, linie, wygaszone ikonki
constexpr uint16_t ACCENT = scene::rgb(0xfed135); // pigulka skrzynki
constexpr uint16_t ALERT = scene::rgb(0xff6b81);  // slaba bateria
constexpr uint16_t FX = scene::FX;

// 7x7 ikonki karty, rysowane po 2 px.
constexpr int ICON_COUNT = 1;
const char* const ICONS[ICON_COUNT][7] = {
    {"..ddd..", "..ddd..", "..ddd..", "d.ddd.d", ".d...d.", "..ddd..", "...d..."},  // mikrofon
};

// ---- stan ------------------------------------------------------------------------

M5Canvas canvas(&M5.Display);
scene::Out sceneOut;  // ~14 KB: dwie warstwy kratki 45 x 80

Expr expr = Expr::Connecting;
float level = 0, shownLevel = 0;
String statusText;
int battery = -1;
bool charging = false;      // na kablu USB
bool batteryFilling = false;  // bateria sie laduje (M5PM1)
uint32_t exprSince = 0;
uint32_t surpriseUntil = 0;
int inbox = 0;
// Przesuniecie strefy od przekaznika (BIBO_TZ). W pamieci RTC, bo zegar systemowy ESP32 chodzi tez
// w glebokim snie: po wybudzeniu godzina jest od razu, a przekaznik poprawia ja przy polaczeniu.
RTC_DATA_ATTR int32_t clockOffsetS = 0;
RTC_DATA_ATTR bool clockKnown = false;
int progress = -1;
uint32_t introUntil = 0;

Activity actKind = Activity::None;
String actLabel, actStep;
int actN = 0, actOf = 0;

struct Line {
  String text;
  bool fromCard;
};
Card replyCard;
bool replyHasCard = false;
uint32_t cardAt = 0;  // kiedy przyszla karta: radosc trwa chwile, potem zwykle mowienie
String replyText;
std::vector<Line> lines;
bool linesDirty = false;
bool replyOn = false;
bool speaking = false;
int top = 0;
bool userScrolled = false;

uint32_t lastFrame = 0, nextBlink = 0, blinkUntil = 0;
bool dirty = true;
bool shownBlink = false;
scene::View shownView = scene::View::Idle;
uint32_t viewSince = 0;

constexpr uint32_t INTRO_MS = 2600;
constexpr uint32_t HAPPY_MS = 2200;    // radosc albo zlosc po karcie, potem tresc
constexpr uint32_t SURPRISE_MS = 3000;
constexpr uint32_t SENDING_MS = 1000;  // "do roboty!" po puszczeniu przycisku, potem myslenie
constexpr int TIRED_BELOW = 15;        // % baterii

// ---- pomocnicze ------------------------------------------------------------------

void drawIcon(Icon icon, int x0, int y0, uint16_t color) {
  const char* const* rows = ICONS[int(icon)];
  for (int j = 0; j < 7; j++)
    for (int i = 0; i < 7; i++)
      if (rows[j][i] == 'd') canvas.fillRect(x0 + i * 2, y0 + j * 2, 2, 2, color);
}

// Warstwy sceny na plotno: kazda kratka s x s px, sasiednie kratki w tym samym kolorze jednym prostokatem.
void blitScene(int px, int py, int s, int gx0, int gy0, int gw, int gh) {
  for (int y = gy0; y < gy0 + gh; y++) {
    if (y < 0 || y >= scene::GH) continue;
    int runX = -1;
    uint16_t runC = 0;
    for (int x = gx0; x <= gx0 + gw; x++) {
      uint16_t c = 0;
      if (x >= 0 && x < scene::GW && x < gx0 + gw) {
        const int i = y * scene::GW + x;
        c = sceneOut.body[i] ? sceneOut.body[i] : sceneOut.fx[i];
      }
      if (c != runC || x == gx0 + gw) {
        if (runC) canvas.fillRect(px + (runX - gx0) * s, py + (y - gy0) * s, (x - runX) * s, s, runC);
        runX = x;
        runC = c;
      }
    }
  }
}

scene::Kind sceneKind(Activity a) { return scene::Kind(int(a)); }

// Co pokazac teraz: tryb z main.cpp plus to, co face wie sam (powitanie, aktualizacja, bateria, mowienie).
scene::View currentView(uint32_t now) {
  using scene::View;
  if (progress >= 0) return View::Ota;
  if (int32_t(introUntil - now) > 0) return View::Start;
  const bool working = actKind != Activity::None;
  if (replyOn) {
    if (replyHasCard && now - cardAt < HAPPY_MS) {
      if (replyCard.happy) return View::Happy;
      if (replyCard.error) return View::Error;
    }
    if (speaking) return View::Speaking;
    if (working) return View::Working;  // zapowiedz przebrzmiala, narzedzie dalej trwa
    if (int32_t(surpriseUntil - now) > 0) return View::News;
    return View::Idle;
  }
  if (int32_t(surpriseUntil - now) > 0 && expr != Expr::Listening) return View::News;
  switch (expr) {
    case Expr::Connecting: return View::Connecting;
    case Expr::Idle: return battery >= 0 && battery < TIRED_BELOW && !charging ? View::Tired : View::Idle;
    case Expr::Listening: return View::Listening;
    case Expr::Sending:
      if (working) return View::Working;
      return now - exprSince < SENDING_MS ? View::Sending : View::Thinking;
    case Expr::Thinking: return working ? View::Working : View::Thinking;
    case Expr::Working: return View::Working;
    case Expr::Happy: return View::Happy;
    case Expr::Error: return View::Error;
    case Expr::Sleeping: return View::Sleeping;
    case Expr::Ota: return View::Ota;
    case Expr::Tired: return View::Tired;
  }
  return View::Idle;
}

void drawBar() {
  if (battery >= 0) {
    canvas.setFont(&fonts::Font2);
    canvas.setTextDatum(top_right);
    const uint16_t c = battery < TIRED_BELOW + 5 && !charging ? ALERT : TEXT_SOFT;
    canvas.setTextColor(c);
    const String pct = String(battery) + "%";
    canvas.drawString(pct, W - 5, 3);
    if (charging) {  // blyskawica 7 x 12 px tuz przed procentami
      const int x = W - 5 - canvas.textWidth(pct) - 9, y = 4;
      const uint16_t bolt = batteryFilling ? ACCENT : scene::rgb(0x5d6390);  // pelna: jak TEXT_DIM
      canvas.fillTriangle(x + 4, y, x, y + 7, x + 4, y + 6, bolt);
      canvas.fillTriangle(x + 3, y + 5, x + 3, y + 12, x + 7, y + 5, bolt);
    }
  }
  const time_t utc = time(nullptr);
  if (clockKnown && utc > 1700000000) {  // przed pierwszym "clock" zegar systemowy stoi na 1970
    const time_t local = utc + clockOffsetS;
    tm t;
    gmtime_r(&local, &t);
    char hhmm[6];
    snprintf(hhmm, sizeof hhmm, "%d:%02d", t.tm_hour, t.tm_min);
    canvas.setFont(&fonts::Font2);
    canvas.setTextDatum(top_left);
    canvas.setTextColor(TEXT_SOFT);
    canvas.drawString(hhmm, inbox > 0 ? (inbox > 9 ? 31 : 25) : 5, 3);
  }
  if (inbox > 0) {
    canvas.fillSmoothRoundRect(5, 4, inbox > 9 ? 22 : 16, 14, 7, ACCENT);
    canvas.setFont(&fonts::Font0);
    canvas.setTextDatum(middle_center);
    canvas.setTextColor(BG);
    canvas.drawString(inbox > 9 ? String("9+") : String(inbox), inbox > 9 ? 16 : 13, 11);
  }
}

void drawProgress(int y, int n, int of, uint16_t color) {
  const int x0 = 14, w = W - 28;
  canvas.fillRoundRect(x0, y, w, 4, 2, DIM);
  if (of > 0 && n > 0) canvas.fillRoundRect(x0, y, max(4, w * min(n, of) / of), 4, 2, color);
}

// ---- zapis odpowiedzi ------------------------------------------------------------

constexpr int HEADER_H = 50;
constexpr int LINE_H = 18;
constexpr int BODY_Y = HEADER_H + 3;
constexpr int VISIBLE_LINES = (H - BODY_Y) / LINE_H;  // 10
constexpr int TEXT_X = 6;
constexpr int TEXT_W = W - TEXT_X - 10;  // miejsce na suwak
constexpr int HEAD_W = 29, HEAD_H = 24;  // glowa w naglowku: kratki, po 2 px (58 x 48)
constexpr int TITLE_X = 2 + HEAD_W * 2 + 4;
constexpr int SPEAK_LINES = 3;            // pod mowiaca postacia

void wrapInto(const String& text, bool fromCard) {
  String line;
  int start = 0;
  const int len = text.length();
  while (start < len) {
    int end = text.indexOf(' ', start);
    if (end < 0) end = len;
    String word = text.substring(start, end);
    start = end + 1;
    if (word.isEmpty()) continue;
    String candidate = line.isEmpty() ? word : line + " " + word;
    if (pltext::width(canvas, candidate) <= TEXT_W) {
      line = candidate;
      continue;
    }
    if (!line.isEmpty()) lines.push_back({line, fromCard});
    while (pltext::width(canvas, word) > TEXT_W) {  // slowo szersze niz ekran: tniemy na sile
      const int cut = pltext::cutToWidth(canvas, word, TEXT_W);
      if (cut <= 0) break;  // nie miesci sie nawet jeden znak: lepiej wyjsc niz sie zapetlic
      lines.push_back({word.substring(0, cut), fromCard});
      word = word.substring(cut);
    }
    line = word;
  }
  if (!line.isEmpty()) lines.push_back({line, fromCard});
}

int maxTop() { return max(0, int(lines.size()) - VISIBLE_LINES); }

void rebuildLines() {
  canvas.setFont(&fonts::Font2);
  lines.clear();
  if (replyHasCard) {
    for (size_t i = 0; i < replyCard.count; i++) wrapInto(replyCard.lines[i], true);
  }
  wrapInto(replyText, false);
  linesDirty = false;
  top = (speaking && !userScrolled) ? maxTop() : min(top, maxTop());
}

// ---- widoki ----------------------------------------------------------------------

scene::In sceneIn(scene::View v, uint32_t now) {
  scene::In in;
  in.view = v;
  in.t = now;
  in.since = now - viewSince;
  in.level = shownLevel;
  in.blink = now < blinkUntil && v != scene::View::Sleeping;
  in.kind = sceneKind(actKind);
  in.step = actN;
  in.steps = actOf;
  return in;
}

// Postac na caly ekran, pod nia napis albo ostatnie wiersze tego, co mowi.
// ---- panel pod postacia (wzor: drawChrome w design/agent-it.html, historia gita d560227) -------------------

constexpr int LABEL_Y = 190, SUB_Y = 211, EXTRA_Y = 228;  // srodki wierszy
constexpr uint16_t TEXT_DIM = scene::rgb(0x5d6390);
constexpr uint16_t CARD_BG = scene::rgb(0x1b1c3d);

// Wiersz wysrodkowany. Konczacy sie na "..." dostaje kropki, ktore sie dopisuja (1, 2, 3), a tekst
// stoi w miejscu: szerokosc liczona z trzema kropkami.
void centered(String s, const lgfx::IFont* font, int y, uint16_t color, uint32_t now) {
  if (!s.length()) return;
  canvas.setFont(font);
  if (pltext::width(canvas, s) > W - 10) {
    if (font != &fonts::Font2) return centered(s, &fonts::Font2, y, color, now);
    s = s.substring(0, pltext::cutToWidth(canvas, s, W - 10));
  }
  const int x0 = (W - pltext::width(canvas, s)) / 2;
  if (s.endsWith("...")) s = s.substring(0, s.length() - 3 + 1 + (now / 333) % 3);
  canvas.setTextDatum(middle_left);
  canvas.setTextColor(color);
  pltext::draw(canvas, s, x0, y, color);
}
void label(const String& s, uint32_t now, int y = LABEL_Y) { centered(s, &fonts::FreeSansBold9pt7b, y, TEXT, now); }
void sub(const String& s, uint32_t now, int y = SUB_Y, uint16_t c = TEXT_SOFT) { centered(s, &fonts::Font2, y, c, now); }

String seconds(uint32_t ms) { return String(ms / 1000 + 1) + " s"; }

void drawPanel(scene::View v, uint32_t now) {
  using scene::View;
  const uint32_t since = now - viewSince;
  const uint16_t sc = scene::stateColor(v);
  // Komunikat z main.cpp ("szukam przekaznika...", "budze sie...") jest wazniejszy niz podpowiedz.
  auto subOr = [&](const String& dflt, int y = SUB_Y, uint16_t c = TEXT_SOFT) { sub(statusText.length() ? statusText : dflt, now, y, c); };
  switch (v) {
    case View::Start: label("Cześć, tu Bibo", now); subOr("włączam się..."); break;
    case View::Connecting: label("Łączę się", now); subOr("szukam przekaźnika..."); break;
    case View::Idle: label("Gotowy", now); subOr("przytrzymaj i mów", SUB_Y, TEXT_DIM); break;
    case View::Listening: {
      label("Słucham", now, 186);
      constexpr int n = 11, bw = 5, gap = 3, x0 = (W - (n * bw + (n - 1) * gap)) / 2;
      const float t = now / 1000.0f;
      for (int i = 0; i < n; i++) {
        float k = shownLevel * (0.55f + 0.45f * sinf(i * 1.9f + t * 13));
        k = k < 0 ? 0 : k > 1 ? 1 : k;
        const int h = 3 + int(14 * k);
        canvas.fillRoundRect(x0 + i * (bw + gap), 207 - h / 2, bw, h, 2, sc);
      }
      sub("puść, żeby wysłać", now, 229, TEXT_DIM);
      break;
    }
    case View::Sending: {
      label("Wysyłam", now);
      const float k = fmodf(since / 1000.0f * 1.8f, 1.0f);
      canvas.fillRoundRect(22, 214, W - 44, 5, 2, DIM);
      canvas.fillRoundRect(22 + int((W - 44 - 30) * k), 214, 30, 5, 2, sc);
      break;
    }
    case View::Thinking:
      if (since > scene::LONG_THINK_MS) {
        label("Dalej myślę", now);
        sub("dłuższe pytanie · " + seconds(since), now);
      } else {
        label("Myślę", now);
        sub("chwilka...", now);
      }
      break;
    case View::Working: {
      label(actLabel.length() ? actLabel : String("Pracuję"), now);
      sub(actStep.length() ? actStep + " · " + seconds(since) : seconds(since), now);
      if (actOf > 0)  // kroki: zapalone kropki, ostatnia mruga
        for (int i = 0; i < actOf && i < 5; i++) {
          const bool on = i < actN - 1 || (i == actN - 1 && (now / 400) % 2 == 0);
          canvas.fillCircle(W / 2 - (actOf - 1) * 6 + i * 12, EXTRA_Y, 3, on ? sc : DIM);
        }
      break;
    }
    case View::Speaking: {
      if (linesDirty) rebuildLines();
      canvas.fillRoundRect(4, PANEL_Y + 2, W - 8, H - PANEL_Y - 6, 8, CARD_BG);
      canvas.setFont(&fonts::Font2);
      canvas.setTextDatum(top_left);
      const int first = max(0, int(lines.size()) - SPEAK_LINES);
      for (int i = first; i < int(lines.size()); i++) {
        const uint16_t c = i == int(lines.size()) - 1 ? TEXT : TEXT_SOFT;
        canvas.setTextColor(c);
        pltext::draw(canvas, lines[i].text, TEXT_X + 2, PANEL_Y + 6 + (i - first) * LINE_H, c);
      }
      break;
    }
    case View::Happy: label("Gotowe!", now); sub(replyHasCard ? replyCard.title : String(""), now); break;
    case View::Error:
      if (replyOn) {  // karta "Oops" z trescia (np. "Zabraklo mi glosu")
        label("Ups", now);
        sub(replyHasCard && replyCard.count ? replyCard.lines[0] : String("coś nie wyszło"), now);
      } else if (since > scene::ANGRY_AFTER_MS) {
        label("Dalej bez sieci", now);
        sub("sprawdź Wi-Fi · " + String(since / 60000) + " min", now);
      } else {
        label("Nie widzę przekaźnika", now);
        subOr("szukam...");
      }
      break;
    case View::Sleeping: subOr("naciśnij, żeby obudzić", 222, TEXT_DIM); break;
    case View::News: label("Nowa wiadomość", now); sub("zapytaj, co nowego", now); break;
    case View::Tired: label("Słaba bateria", now); sub(String(battery) + "% · podłącz ładowarkę", now); break;
    case View::Ota:
      label("Aktualizacja", now, 188);
      drawProgress(206, max(progress, 0), 100, sc);
      sub(String(max(progress, 0)) + "%", now, 226);
      break;
  }
}

// Postac na caly ekran, nad nia ramka w kolorze stanu, pod nia panel.
void drawFace(scene::View v, uint32_t now) {
  const uint32_t since = now - viewSince;
  const uint16_t sc = scene::stateColor(v);
  if (v == scene::View::Listening && since < 500) {  // fala od przycisku: zaczal sluchac
    const float k = since / 500.0f;
    const int r = 20 + int(k * 150), th = max(1, int(4 * (1 - k)));
    canvas.fillArc(W / 2, H + 6, r, r - th, 180, 360, scene::mix(BG, sc, 1 - k));
  }
  scene::compose(sceneIn(v, now), sceneOut);
  blitScene(0, 0, scene::CS, 0, 0, scene::GW, scene::GH);

  if (scene::active(v)) {  // ramka pulsuje; przy sluchaniu jasnieje z glosem
    const float a = v == scene::View::Listening ? 0.45f + shownLevel * 0.55f : 0.35f + 0.25f * sinf(now / 1000.0f * 4);
    const uint16_t c = scene::mix(BG, sc, a);
    for (int i = 0; i < 3; i++) canvas.drawRoundRect(i, i, W - 2 * i, H - 2 * i, 9 - i, c);
  }
  drawBar();
  drawPanel(v, now);
}

// Zapis: glowa postaci w naglowku (2x), tytul karty, wiersze i suwak.
void drawReply(scene::View v, uint32_t now) {
  if (linesDirty) rebuildLines();

  scene::compose(sceneIn(v, now), sceneOut);
  // Zblizenie: kaptur bez czubka, okulary i usta. Wysrodkowane na postaci, bo pozy nie sa symetryczne.
  const int headTop = sceneOut.headY - 7;
  int minX = scene::GW, maxX = -1;
  for (int y = headTop; y < headTop + HEAD_H; y++)
    for (int x = 0; x < scene::GW; x++)
      if (y >= 0 && y < scene::GH && sceneOut.body[y * scene::GW + x]) {
        minX = min(minX, x);
        maxX = max(maxX, x);
      }
  const int cropX = maxX >= 0 ? (minX + maxX + 1 - HEAD_W) / 2 : (scene::GW - HEAD_W) / 2;
  blitScene(2, 1, 2, cropX, headTop, HEAD_W, HEAD_H);

  String title = replyHasCard && replyCard.title.length() ? replyCard.title : String("Bibo");
  const bool hasIcon = replyHasCard && replyCard.icon != Icon::None;
  const int titleMax = W - TITLE_X - (hasIcon ? 22 : 4);
  canvas.setFont(&fonts::FreeSansBold9pt7b);
  if (pltext::width(canvas, title) > titleMax)
    title = title.substring(0, pltext::cutToWidth(canvas, title, titleMax));
  canvas.setTextDatum(middle_left);
  canvas.setTextColor(TEXT);
  pltext::draw(canvas, title, TITLE_X, HEADER_H / 2, TEXT);
  if (hasIcon) drawIcon(replyCard.icon, W - 18, HEADER_H / 2 - 7, FX);
  canvas.drawFastHLine(4, HEADER_H, W - 8, DIM);

  canvas.setFont(&fonts::Font2);
  canvas.setTextDatum(top_left);
  for (int i = 0; i < VISIBLE_LINES && top + i < int(lines.size()); i++) {
    const Line& l = lines[top + i];
    const uint16_t c = l.fromCard ? TEXT : TEXT_SOFT;
    canvas.setTextColor(c);
    pltext::draw(canvas, l.text, TEXT_X, BODY_Y + i * LINE_H, c);
  }

  if (int(lines.size()) > VISIBLE_LINES) {
    const int trackY = BODY_Y, trackH = H - BODY_Y - 3;
    const int thumbH = max(10, trackH * VISIBLE_LINES / int(lines.size()));
    const int thumbY = trackY + (trackH - thumbH) * top / max(1, maxTop());
    canvas.fillRoundRect(W - 5, trackY, 3, trackH, 1, DIM);
    canvas.fillRoundRect(W - 5, thumbY, 3, thumbH, 1, FX);
  }
}

}  // namespace

void begin() {
  M5.Display.setRotation(0);     // pionowo, przedni przycisk pod ekranem
  M5.Display.setBrightness(90);  // BRIGHTNESS_AWAKE in main.cpp
  canvas.setColorDepth(16);
  canvas.createSprite(W, H);
}

void setExpr(Expr e) {
  if (e != expr) exprSince = millis();
  dirty |= e != expr;
  expr = e;
}
void setLevel(float l) { level = l; }
void setStatusText(const String& text) {
  dirty |= text != statusText;
  statusText = text;
}
void setInbox(int count) {
  dirty |= count != inbox;
  inbox = count;
}
void setClock(int32_t offsetS) {
  dirty |= !clockKnown || offsetS != clockOffsetS;
  clockOffsetS = offsetS;
  clockKnown = true;
}

void setBattery(int percent, bool onPower, bool filling) {
  dirty |= percent != battery || onPower != charging || filling != batteryFilling;
  battery = percent;
  charging = onPower;
  batteryFilling = onPower && filling;
}
void surprise() {
  surpriseUntil = millis() + SURPRISE_MS;
  dirty = true;
}
void playIntro() {
  introUntil = millis() + INTRO_MS;
  dirty = true;
}
void setProgress(int percent) {
  dirty |= percent != progress;
  progress = percent;
}
void setActivity(Activity kind, const String& label, const String& step, int n, int of) {
  actKind = kind;
  actLabel = label;
  actStep = step;
  actN = n;
  actOf = of;
  dirty = true;
}

void clearReply() {
  replyHasCard = false;
  replyCard = Card{};
  replyText = "";
  lines.clear();
  top = 0;
  userScrolled = false;
  speaking = false;
  dirty = true;
}

void setReplyCard(const Card& card) {
  replyCard = card;
  replyHasCard = true;
  cardAt = millis();
  linesDirty = dirty = true;
}

void appendReplyText(const String& text) {
  // Mowione odpowiedzi maja kilkaset znakow. Limit chroni sterte przed rozpedzonym strumieniem
  // napisow i nie pozwala, zeby kazde ponowne zawijanie (cala tresc od nowa) robilo sie coraz wolniejsze.
  static constexpr size_t MAX_REPLY_CHARS = 2048;
  if (replyText.length() >= MAX_REPLY_CHARS) return;
  replyText += text.substring(0, MAX_REPLY_CHARS - replyText.length());
  linesDirty = dirty = true;
}

bool hasReply() { return replyHasCard || replyText.length() > 0; }
void showReply(bool on) {
  dirty |= on != replyOn;
  replyOn = on;
}
bool replyVisible() { return replyOn; }
void setSpeaking(bool s) {
  dirty |= s != speaking;
  speaking = s;
}

void scrollReply() {
  if (linesDirty) rebuildLines();
  userScrolled = true;
  top = (top >= maxTop()) ? 0 : min(top + VISIBLE_LINES - 1, maxTop());
  dirty = true;
}

void replyFinished() {
  speaking = false;
  if (!userScrolled) top = 0;
  dirty = true;
}

void render() {
  // Prad: rysujemy tylko, gdy cos sie zmienilo, mrugniecie zaczyna sie lub konczy albo ruch potrzebuje
  // nowej klatki (20 kl./s za dzwiekiem, ~12 w akcji, 4 w spoczynku). Pelna klatka to ~15 ms CPU i SPI.
  const uint32_t now = millis();
  bool blinkEdge = false;
  if (now >= nextBlink) {
    blinkUntil = now + 150;
    nextBlink = now + 2500 + esp_random() % 3500;
    blinkEdge = true;
  }
  blinkEdge |= (now < blinkUntil) != shownBlink;

  const scene::View v = currentView(now);
  if (v != shownView) {
    shownView = v;
    viewSince = now;
    dirty = true;
  }
  // W odpowiedzi postac wraca na caly ekran, gdy jest co pokazac (radosc, zlosc, mowienie, praca),
  // chyba ze wlasciciel przewija tekst. Wtedy zapis, a usta w naglowku wystarcza 12 kl./s.
  using scene::View;
  const bool faceInReply = !userScrolled && (v == View::Happy || v == View::Error || v == View::Speaking ||
                                             v == View::Working || v == View::News);
  const bool fullReply = replyOn && !faceInReply;
  const uint32_t interval = fullReply ? (speaking ? 83 : 250) : scene::frameMs(v);
  if (!dirty && !blinkEdge && now - lastFrame < interval) return;
  lastFrame = now;
  dirty = false;
  shownBlink = now < blinkUntil;
  shownLevel += (level - shownLevel) * 0.5f;

  canvas.fillSprite(BG);
  if (fullReply) {
    drawReply(v, now);
  } else {
    drawFace(v, now);
  }
  canvas.pushSprite(0, 0);
}

}  // namespace face
