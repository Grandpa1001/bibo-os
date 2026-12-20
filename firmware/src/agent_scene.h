// Scena Agenta IT: postac z agent_sprites.h na kratce 45 x 80 (na ekranie 3 x 3 px), z ruchem
// dorabianym w kodzie - oddech, mrugniecie, usta od glosnosci, znaki (?, Zz, !!), obwodka i poswiata
// w kolorze stanu, ikonka tego, nad czym Bibo pracuje.
//
// Bez Arduino i bez ekranu: wynik to dwie warstwy kolorow RGB565 (0 = pusto), ktore face.cpp kopiuje
// na plotno.
//
// Wzorzec ruchu: dawny prototyp design/agent-it.html (ten sam algorytm w JavaScripcie).
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

#include "agent_sprites.h"

namespace scene {

constexpr int GW = 45, GH = 80, CS = 3;
constexpr int GROUND = 56;  // rzad stop: postac konczy sie ok. 171 px, nizej sa napisy

constexpr uint16_t rgb(uint32_t c) {
  return uint16_t((((c >> 19) & 0x1F) << 11) | (((c >> 10) & 0x3F) << 5) | ((c >> 3) & 0x1F));
}
constexpr uint16_t BG = rgb(0x0f0f25);
constexpr uint16_t FX = rgb(0xb9a8ee);   // dymki, fale Wi-Fi, ramki ikonek
constexpr uint16_t RIM = rgb(0x3a4178);  // obwodka w spoczynku: bez niej granat bluzy znika w tle

// Co widac na ekranie. To nie jest tryb z main.cpp: face skleja go z trybu, odpowiedzi i czasu.
// News: nowa wiadomosc od Hermesa albo Bibo zaraz sam cos powie (inbox, nudge).
enum class View : uint8_t { Start, Connecting, Idle, Listening, Sending, Thinking, Working, Speaking, Happy, Error, Sleeping, Ota, Tired, News };
// Nad czym pracuje (zdarzenie "activity" z przekaznika): ikonka obok laptopa.
enum class Kind : uint8_t { None, Tv, Agent, Clock, Note, Search };

inline uint16_t stateColor(View v) {
  switch (v) {
    case View::Start: return rgb(0xfed135);
    case View::Connecting: return rgb(0x8e96c4);
    case View::Idle: return rgb(0x7e92ce);
    case View::Listening:
    case View::Sending: return rgb(0x34d6c8);
    case View::Thinking: return rgb(0xb9a8ee);
    case View::Working: return rgb(0xfed135);
    case View::Speaking: return rgb(0xa8bbe8);
    case View::Happy: return rgb(0xff9fb8);
    case View::Error: return rgb(0xff6b81);
    case View::Sleeping: return rgb(0x2a2e4e);
    case View::Ota: return rgb(0x7ee0a1);
    case View::Tired: return rgb(0xff9b3d);
    case View::News: return rgb(0xfed135);
  }
  return FX;
}

// Stany, w ktorych cos sie dzieje: ramka ekranu, poswiata i obwodka w kolorze stanu.
inline bool active(View v) {
  return v == View::Listening || v == View::Sending || v == View::Thinking || v == View::Working ||
         v == View::Speaking || v == View::Ota || v == View::Error || v == View::News;
}

// Ile ms miedzy klatkami: plynnie, gdy cos sie dzieje; 4 kl./s w spoczynku (prad).
inline uint32_t frameMs(View v) {
  switch (v) {
    case View::Listening:
    case View::Speaking: return 50;  // usta i fale ida za dzwiekiem
    case View::Idle:
    case View::Connecting:
    case View::Sleeping:
    case View::Error:
    case View::Tired: return 250;
    default: return 83;  // ~12 kl./s
  }
}

inline uint16_t mix(uint16_t a, uint16_t b, float k) {
  auto ch = [k](int x, int y) { return int(x + (y - x) * k + 0.5f); };
  const int r = ch((a >> 11) & 0x1F, (b >> 11) & 0x1F), g = ch((a >> 5) & 0x3F, (b >> 5) & 0x3F), bl = ch(a & 0x1F, b & 0x1F);
  return uint16_t((r << 11) | (g << 5) | bl);
}

// Pozy, ktore przychodza same z czasem: znudzony po 8 s (zasypia main.cpp po 20 s), zamyslony po 5 s myslenia, wsciekly po
// 3 min klopotu. Widac, ze Bibo zyje i dalej pracuje, a nie sie zawiesil.
constexpr uint32_t CHILL_AFTER_MS = 8000, LONG_THINK_MS = 5000, ANGRY_AFTER_MS = 180000;

inline agent::PoseId poseFor(View v, uint32_t sinceMs, uint32_t tMs) {
  using agent::PoseId;
  switch (v) {
    case View::Start: return (tMs / 300) % 2 ? PoseId::Witaj2 : PoseId::Witaj;
    case View::Connecting: return PoseId::Spokojny;
    case View::Idle: return sinceMs > CHILL_AFTER_MS ? PoseId::Chillin : PoseId::Spokojny;
    case View::Listening: return PoseId::Slucham;
    case View::Sending: return PoseId::DoRoboty;
    case View::Thinking: return sinceMs > LONG_THINK_MS ? PoseId::Zamyslony : PoseId::Mysle;
    case View::Working: return PoseId::Pracuje;
    case View::Speaking: return PoseId::Mowie;
    case View::Happy: return PoseId::Zadowolony;
    case View::Error: return sinceMs > ANGRY_AFTER_MS ? PoseId::Wkurzony : PoseId::Zly;
    case View::Sleeping: return PoseId::Spi;
    case View::Ota: return PoseId::Zaskoczony;
    case View::Tired: return PoseId::Zmeczony;
    case View::News: return PoseId::Zaskoczony;
  }
  return PoseId::Spokojny;
}

struct In {
  View view = View::Idle;
  uint32_t t = 0;      // ms od startu: zegar animacji
  uint32_t since = 0;  // ms w tym widoku
  float level = 0;     // 0..1: mikrofon przy sluchaniu, glosnik przy mowieniu
  bool blink = false;  // oczy zamkniete w tej klatce
  Kind kind = Kind::None;
  int step = 0, steps = 0;  // krok pracy, np. 1 z 3 przy budzeniu telewizora (0 = nie wiadomo)
};

struct Out {
  uint16_t fx[GW * GH];    // pod postacia: obwodka, poswiata, ikonki
  uint16_t body[GW * GH];  // postac i jej znaki
  agent::PoseId pose;
  int headY;  // srodek glowy w kratkach (dymki, fale)
};

namespace detail {

inline void put(uint16_t* L, float fx_, float fy_, uint16_t c) {
  const int x = int(lroundf(fx_)), y = int(lroundf(fy_));
  if (c && x >= 0 && y >= 0 && x < GW && y < GH) L[y * GW + x] = c;
}
inline void puti(uint16_t* L, int x, int y, uint16_t c) {
  if (c && x >= 0 && y >= 0 && x < GW && y < GH) L[y * GW + x] = c;
}
inline void ellipse(uint16_t* L, float cx, float cy, float rx, float ry, uint16_t c) {
  for (int y = int(floorf(cy - ry)); y <= int(ceilf(cy + ry)); y++)
    for (int x = int(floorf(cx - rx)); x <= int(ceilf(cx + rx)); x++) {
      const float nx = (x + 0.5f - cx) / rx, ny = (y + 0.5f - cy) / ry;
      if (nx * nx + ny * ny <= 1) puti(L, x, y, c);
    }
}
inline uint8_t pixel(const agent::Pose& P, int x, int y) {
  const uint8_t b = P.px[y * ((P.w + 1) / 2) + x / 2];
  return (x & 1) ? (b & 0x0F) : (b >> 4);
}
inline float easeOut(float k) {
  k = k < 0 ? 0 : k > 1 ? 1 : k;
  return 1 - (1 - k) * (1 - k) * (1 - k);
}

// Ikonka zadania w prawym gornym rogu (kratki 34..44 x 5..13).
inline void taskIcon(uint16_t* L, Kind kind, int step, int steps, float t) {
  const int ft = int(t * 4);
  switch (kind) {
    case Kind::Tv: {
      // krok 1: ciemny ekran z dioda, 2: sniezy (wstaje), ostatni: gra
      const bool done = steps > 0 && step >= steps;
      const int s = done ? 3 : step <= 1 ? 1 : 2;
      for (int x = 35; x <= 43; x++) { puti(L, x, 6, FX); puti(L, x, 12, FX); }
      for (int y = 6; y <= 12; y++) { puti(L, 35, y, FX); puti(L, 43, y, FX); }
      puti(L, 38, 13, FX); puti(L, 40, 13, FX);
      for (int y = 7; y <= 11; y++)
        for (int x = 36; x <= 42; x++) {
          uint16_t c = rgb(0x141833);
          if (s == 3) c = (x + y + ft) % 5 == 0 ? rgb(0xff9fb8) : rgb(0x6fd3ff);
          if (s == 2 && (x * 7 + y * 3 + int(t * 12)) % 4 == 0) c = rgb(0x3b4373);
          puti(L, x, y, c);
        }
      if (s == 3) { puti(L, 39, 8, 0xFFFF); puti(L, 39, 9, 0xFFFF); puti(L, 39, 10, 0xFFFF); puti(L, 40, 9, 0xFFFF); }
      if (s == 1) puti(L, 42, 11, rgb(0xff5d73));
      break;
    }
    case Kind::Agent: {  // dymek z kropkami: Bibo pyta Hermesa
      for (int x = 35; x <= 43; x++) { puti(L, x, 6, FX); puti(L, x, 11, FX); }
      for (int y = 6; y <= 11; y++) { puti(L, 35, y, FX); puti(L, 43, y, FX); }
      puti(L, 36, 12, FX); puti(L, 35, 13, FX);
      for (int k = 0; k < 3; k++)
        if (k <= ft % 4 - 1 || ft % 4 == 0) puti(L, 37 + k * 2, 9, ft % 4 == 0 ? rgb(0x3b4373) : rgb(0x62c8f0));
      break;
    }
    case Kind::Clock: {
      for (float a = 0; a < 6.28f; a += 0.3f) put(L, 39 + cosf(a) * 3.4f, 9 + sinf(a) * 3.4f, FX);
      const float a = t * 2;
      for (int i = 1; i <= 2; i++) put(L, 39 + cosf(a) * i, 9 + sinf(a) * i, rgb(0xfed135));
      puti(L, 39, 8, FX); puti(L, 39, 9, FX);
      break;
    }
    case Kind::Note: {  // kartka, na ktorej przybywa linijek
      for (int y = 5; y <= 13; y++) for (int x = 36; x <= 42; x++) puti(L, x, y, rgb(0xeef0f8));
      const int n = int(t * 2) % 4;
      for (int k = 0; k < n; k++) for (int x = 37; x <= (k == n - 1 ? 39 : 41); x++) puti(L, x, 7 + k * 2, rgb(0x56557f));
      break;
    }
    case Kind::Search: {  // lupa krazy
      const float cx = 38.5f + sinf(t * 1.7f) * 1.5f, cy = 8.5f;
      for (float a = 0; a < 6.28f; a += 0.3f) put(L, cx + cosf(a) * 2.6f, cy + sinf(a) * 2.6f, FX);
      ellipse(L, cx, cy, 1.6f, 1.6f, rgb(0xc8d6f2));
      put(L, cx + 2.5f, cy + 2.5f, FX); put(L, cx + 3.5f, cy + 3.5f, FX);
      break;
    }
    case Kind::None: break;
  }
}

}  // namespace detail

inline void compose(const In& in, Out& out) {
  using namespace detail;
  memset(out.fx, 0, sizeof(out.fx));
  memset(out.body, 0, sizeof(out.body));
  const float t = in.t / 1000.0f, tS = in.since / 1000.0f, lvl = in.level;
  const View v = in.view;
  const agent::PoseId id = poseFor(v, in.since, in.t);
  const agent::Pose& P = agent::POSES[int(id)];
  out.pose = id;

  int ox = (GW - P.cx2) / 2, oy = GROUND - P.bottom;
  if (v == View::Start) oy += int(lroundf((1 - easeOut(tS / 0.7f)) * 45));
  if (v == View::Happy) oy -= int(lroundf(fabsf(sinf(tS * 6)) * 2.4f * fmaxf(0, 1 - tS / 2.2f)));
  if (v == View::Sending) oy -= int(t * 8) % 2;

  int breath = 0;
  if (v == View::Sleeping || v == View::Tired) breath = sinf(t * 1.2f) > 0.3f ? 1 : 0;
  else if (v == View::Idle || v == View::Thinking || v == View::Listening || v == View::Connecting || v == View::Error)
    breath = int(t * 1.6f) % 2;

  // znaki oderwane od postaci: kazda poza rusza nimi po swojemu
  int fdx = 0, fdy = 0;
  bool fshow = true;
  using agent::PoseId;
  switch (id) {
    case PoseId::Spi:
    case PoseId::Zmeczony: {
      const float f = fmodf(t * 0.8f, 1.0f);
      fdx = int(lroundf(f * 2)); fdy = -int(lroundf(f * 4)); fshow = f < 0.85f;
      break;
    }
    case PoseId::Mysle:
    case PoseId::Zaskoczony: fdy = int(lroundf(sinf(t * 5) * 0.8f)); break;
    case PoseId::Zly: fshow = int(t * 3) % 3 != 0; break;
    case PoseId::Wkurzony: fshow = int(t * 6) % 2 == 0; break;
    case PoseId::Slucham: fshow = lvl > 0.15f; fdx = lvl > 0.55f ? 1 : 0; break;
    case PoseId::Mowie: fshow = lvl > 0.3f; break;
    case PoseId::Witaj:
    case PoseId::Witaj2:
    case PoseId::Zadowolony: fshow = int(t * 4) % 2 == 0; break;
    default: break;
  }

  // postac; wiersze do `split` oddychaja (o kratke w dol)
  auto rowY = [&](int y) { return oy + y + (y <= P.split ? breath : 0); };
  for (int y = 0; y < P.h; y++)
    for (int x = 0; x < P.w; x++) {
      const uint8_t c = pixel(P, x, y);
      if (c) puti(out.body, ox + x, rowY(y), agent::PALETTE[c]);
    }
  if (in.blink)
    for (int i = 0; i < P.eyesN; i++) {
      const agent::Cell& e = P.eyes[i];
      puti(out.body, ox + e.x, rowY(e.y), agent::PALETTE[e.c ? agent::C_OUTLINE : agent::C_SKIN]);
    }
  if (id == PoseId::Mowie && P.mx0 != 255) {  // usta w trzech stopniach
    if (lvl < 0.15f) {
      for (int y = P.my0; y <= P.my1; y++)
        for (int x = P.mx0; x <= P.mx1; x++)
          if (pixel(P, x, y) == agent::C_ORANGE) puti(out.body, ox + x, rowY(y), agent::PALETTE[agent::C_SKIN]);
      for (int x = P.mx0; x <= P.mx1; x++) puti(out.body, ox + x, rowY(P.my0), agent::PALETTE[agent::C_LIP]);
    } else if (lvl > 0.7f) {
      for (int x = P.mx0; x <= P.mx1; x++)
        puti(out.body, ox + x, rowY(P.my1) + 1, agent::PALETTE[x == P.mx0 || x == P.mx1 ? agent::C_LIP : agent::C_ORANGE]);
    }
  }
  if (fshow)
    for (int i = 0; i < P.fxN; i++) puti(out.body, ox + P.fx[i].x + fdx, oy + P.fx[i].y + fdy, agent::PALETTE[P.fx[i].c]);

  // obwodka: puste kratki przy postaci
  const bool lit = active(v) || v == View::Happy;
  // Spiacy tez dostaje zwykla obwodke: ekran jest wtedy na 10% jasnosci i ciemniejsza by zniknela.
  const uint16_t rim = lit ? mix(BG, stateColor(v), 0.6f) : RIM;
  for (int y = 0; y < GH; y++)
    for (int x = 0; x < GW; x++) {
      if (out.body[y * GW + x]) continue;
      const bool near = (x > 0 && out.body[y * GW + x - 1]) || (x < GW - 1 && out.body[y * GW + x + 1]) ||
                        (y > 0 && out.body[(y - 1) * GW + x]) || (y < GH - 1 && out.body[(y + 1) * GW + x]);
      if (near) out.fx[y * GW + x] = rim;
    }

  // poswiata wokol glowy
  out.headY = oy + P.top + 12;
  if (lit) {
    const float r = 16 + (v == View::Listening ? lvl * 4 : sinf(t * 3));
    const uint16_t c = mix(BG, stateColor(v), 0.35f);
    for (int y = 0; y < GH; y++)
      for (int x = 0; x < GW; x++) {
        if ((x + y) % 2 || out.body[y * GW + x]) continue;
        const float d = hypotf(x + 0.5f - 22.5f, (y + 0.5f - out.headY) * 1.1f);
        if (d < r && d > r - 2.2f) out.fx[y * GW + x] = c;
      }
  }

  if (v == View::Connecting) {  // fale Wi-Fi rosna nad kapturem
    const int n = int(t * 2.5f) % 4;
    const float cy = oy + P.top + 1;
    for (int k = 0; k < n; k++) {
      const float r = 3 + k * 2.5f;
      for (float a = -2.5f; a <= -0.64f; a += 0.18f) put(out.fx, 22.5f + cosf(a) * r, cy + sinf(a) * r, mix(BG, FX, 1 - k * 0.25f));
    }
  }
  if (v == View::Working) {
    taskIcon(out.fx, in.kind, in.step, in.steps, t);
    if (in.kind != Kind::None && !(in.steps > 0 && in.step >= in.steps)) {  // iskry od laptopa do ikonki
      const float ax = ox + P.w - 6, ay = oy + P.bottom - 12;
      const uint16_t sc = in.kind == Kind::Tv ? rgb(0xff5d73) : FX;
      for (int k = 0; k < 3; k++) {
        const float f = fmodf(t * 1.6f + k / 3.0f, 1.0f);
        put(out.fx, ax + (38 - ax) * f, ay + (14 - ay) * f, mix(BG, sc, 1 - f * 0.6f));
      }
    }
  }
  if (v == View::Ota) {  // zielona strzalka splywa do glowy
    const float f = fmodf(t * 1.2f, 1.0f);
    const int x = 22, y = int(lroundf(5 + (oy + P.top - 9 - 5) * f));
    const uint16_t c = rgb(0x7ee0a1);
    for (int j = 0; j < 4; j++) { puti(out.fx, x, y + j, c); puti(out.fx, x + 1, y + j, c); }
    const int8_t head[][2] = {{-2, 3}, {-1, 4}, {0, 5}, {1, 5}, {2, 4}, {3, 3}};
    for (auto& h : head) puti(out.fx, x + h[0], y + h[1], c);
  }
}

}  // namespace scene
