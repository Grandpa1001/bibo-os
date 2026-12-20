#include "pltext.h"

namespace pltext {
namespace {

enum class Mark : uint8_t { None, Acute, Ogonek, Stroke, Dot };

struct Letter {
  uint8_t b1, b2;  // dwubajtowa sekwencja UTF-8
  char base;       // litera lacinska, ktora rysuje czcionka
  Mark mark;
};

// Wszystkie polskie znaki sa w UTF-8 dwubajtowe, wiec starczy porownanie pary bajtow.
constexpr Letter LETTERS[] = {
    {0xC4, 0x84, 'A', Mark::Ogonek}, {0xC4, 0x85, 'a', Mark::Ogonek},  // Ą ą
    {0xC4, 0x86, 'C', Mark::Acute},  {0xC4, 0x87, 'c', Mark::Acute},   // Ć ć
    {0xC4, 0x98, 'E', Mark::Ogonek}, {0xC4, 0x99, 'e', Mark::Ogonek},  // Ę ę
    {0xC5, 0x81, 'L', Mark::Stroke}, {0xC5, 0x82, 'l', Mark::Stroke},  // Ł ł
    {0xC5, 0x83, 'N', Mark::Acute},  {0xC5, 0x84, 'n', Mark::Acute},   // Ń ń
    {0xC3, 0x93, 'O', Mark::Acute},  {0xC3, 0xB3, 'o', Mark::Acute},   // Ó ó
    {0xC5, 0x9A, 'S', Mark::Acute},  {0xC5, 0x9B, 's', Mark::Acute},   // Ś ś
    {0xC5, 0xB9, 'Z', Mark::Acute},  {0xC5, 0xBA, 'z', Mark::Acute},   // Ź ź
    {0xC5, 0xBB, 'Z', Mark::Dot},    {0xC5, 0xBC, 'z', Mark::Dot},     // Ż ż
};

const Letter* lookup(uint8_t b1, uint8_t b2) {
  for (const Letter& l : LETTERS)
    if (l.b1 == b1 && l.b2 == b2) return &l;
  return nullptr;
}

bool isUpper(char c) { return c >= 'A' && c <= 'Z'; }

// Rysuje sam znak diakrytyczny nad (albo pod) prostokatem litery.
// gx, gw - lewa krawedz i szerokosc litery; top, fh - gora i wysokosc wiersza.
void drawMark(M5Canvas& canvas, Mark mark, int32_t gx, int32_t gw, int32_t top, int32_t fh,
              bool upper, uint16_t color) {
  const int32_t t = fh >= 14 ? 2 : 1;          // grubosc kreski: dwa piksele przy wiekszej czcionce
  const int32_t cx = gx + gw / 2;              // srodek litery
  // Male litery maja wolne miejsce nad soba (od gory wiersza do wysokosci "x"), wielkie prawie nie:
  // dla wielkich znak ladzie w szczelinie miedzy wierszami.
  const int32_t above = upper ? top - t : top + fh / 4 - t;

  switch (mark) {
    case Mark::Acute:  // kreska w prawo do gory
      canvas.fillRect(cx - t, above + t, t, t, color);
      canvas.fillRect(cx, above, t, t, color);
      break;
    case Mark::Dot:
      canvas.fillRect(cx - t / 2, above, t, t, color);
      break;
    case Mark::Ogonek:  // haczyk pod litera, przy prawej krawedzi
      canvas.fillRect(gx + (gw * 2) / 3, top + fh - 2 * t, t, t, color);
      canvas.fillRect(gx + (gw * 2) / 3 + t, top + fh - t, t, t, color);
      break;
    case Mark::Stroke:  // ukosna kreska przez laske "l"
      canvas.drawLine(gx, top + fh / 2 + t, gx + gw, top + fh / 2 - t, color);
      if (t > 1) canvas.drawLine(gx, top + fh / 2 + t + 1, gx + gw, top + fh / 2 - t + 1, color);
      break;
    case Mark::None:
      break;
  }
}

}  // namespace

String fold(const String& utf8) {
  String out;
  out.reserve(utf8.length());
  for (int i = 0; i < int(utf8.length()); i++) {
    const uint8_t b = utf8[i];
    if (b < 0x80) {
      out += char(b);
      continue;
    }
    if (i + 1 < int(utf8.length())) {
      if (const Letter* l = lookup(b, uint8_t(utf8[i + 1]))) {
        out += l->base;
        i++;
        continue;
      }
    }
    // Czegos, czego nie znamy, nie udajemy: pomijamy caly znak wielobajtowy.
    while (i + 1 < int(utf8.length()) && (uint8_t(utf8[i + 1]) & 0xC0) == 0x80) i++;
  }
  return out;
}

int32_t width(M5Canvas& canvas, const String& utf8) { return canvas.textWidth(fold(utf8)); }

int prevBoundary(const String& utf8, int index) {
  while (index > 0 && (uint8_t(utf8[index]) & 0xC0) == 0x80) index--;
  return index;
}

int cutToWidth(M5Canvas& canvas, const String& utf8, int32_t maxWidth) {
  int cut = utf8.length();
  while (cut > 0 && canvas.textWidth(fold(utf8.substring(0, cut))) > maxWidth)
    cut = prevBoundary(utf8, cut - 1);
  return cut;
}

int32_t draw(M5Canvas& canvas, const String& utf8, int32_t x, int32_t y, uint16_t color) {
  const String ascii = fold(utf8);
  const int32_t w = canvas.drawString(ascii, x, y);
  // Nic do dorysowania: najczestszy przypadek, wychodzimy od razu.
  bool any = false;
  for (int i = 0; i < int(utf8.length()); i++)
    if (uint8_t(utf8[i]) >= 0x80) { any = true; break; }
  if (!any) return w;

  const int32_t fh = canvas.fontHeight();
  const auto datum = canvas.getTextDatum();
  const int32_t h = datum & 3;            // 0 w lewo, 1 do srodka, 2 w prawo
  const int32_t v = datum & ~3;           // 0 gora, 4 srodek, 8 dol
  const int32_t left = x - (h == 1 ? w / 2 : h == 2 ? w : 0);
  const int32_t top = y - (v == 4 ? fh / 2 : v >= 8 ? fh : 0);

  int ai = 0;  // pozycja w tekscie ASCII, bo to ona wyznacza piksele
  for (int i = 0; i < int(utf8.length()); i++) {
    const uint8_t b = utf8[i];
    if (b < 0x80) {
      ai++;
      continue;
    }
    const Letter* l = (i + 1 < int(utf8.length())) ? lookup(b, uint8_t(utf8[i + 1])) : nullptr;
    if (l) {
      const int32_t gx = left + canvas.textWidth(ascii.substring(0, ai));
      const int32_t gw = canvas.textWidth(String(l->base));
      drawMark(canvas, l->mark, gx, gw, top, fh, isUpper(l->base), color);
      ai++;
      i++;
    } else {
      while (i + 1 < int(utf8.length()) && (uint8_t(utf8[i + 1]) & 0xC0) == 0x80) i++;
    }
  }
  return w;
}

}  // namespace pltext
