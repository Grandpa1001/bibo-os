#include "tvlink.h"

#include <ArduinoJson.h>
#include <WiFi.h>
#include <lwip/sockets.h>

#include "settings.h"

namespace tvlink {
namespace {

// Tylko porty telewizora: 3000 to SSAP bez szyfrowania, 3001 to SSAP po TLS.
constexpr uint16_t ALLOWED_PORTS[] = {3000, 3001};
// Telewizor w LAN odpowiada w kilkanascie milisekund. Wylaczony nie odpowie wcale, wiec czekamy
// krotko: ta sekunda i tak zatrzymuje petle Sticka.
constexpr uint32_t CONNECT_TIMEOUT_MS = 1500;
constexpr size_t CHUNK = 1024;              // tyle bajtow w jednej ramce do przekaznika
constexpr size_t MAX_PER_POLL = 8 * CHUNK;  // zeby pompa nie zaglodzila dzwieku
constexpr uint32_t WAKE_EVERY_MS = 1500;    // pojedynczy pakiet ginie w uspionym radiu telewizora
constexpr uint16_t WAKE_PORTS[] = {9, 7};
constexpr uint16_t WAKE_MAX_S = 60;

SendBin sendBin = nullptr;
SendTxt sendTxt = nullptr;

WiFiClient client;
uint8_t curId = 0;
bool tunnelOpen = false;

uint32_t wakeUntil = 0, nextPacket = 0;
uint16_t wakeSent = 0;

void event(const char* type, uint8_t id, const char* error = nullptr) {
  if (!sendTxt) return;
  JsonDocument doc;
  doc["type"] = type;
  doc["id"] = id;
  if (error) doc["error"] = error;
  String out;
  serializeJson(doc, out);
  sendTxt(out);
}

bool parseMac(const String& s, uint8_t out[6]) {
  int values[6];
  if (sscanf(s.c_str(), "%x:%x:%x:%x:%x:%x", &values[0], &values[1], &values[2], &values[3], &values[4],
             &values[5]) != 6) {
    return false;
  }
  for (int i = 0; i < 6; i++) {
    if (values[i] < 0 || values[i] > 255) return false;
    out[i] = static_cast<uint8_t>(values[i]);
  }
  return true;
}

void stopWake() {
  if (!wakeUntil) return;
  wakeUntil = 0;
  if (sendTxt) {
    JsonDocument doc;
    doc["type"] = "tv_woke";
    doc["packets"] = wakeSent;
    String out;
    serializeJson(doc, out);
    sendTxt(out);
  }
  wakeSent = 0;
}

void closeNow(bool tell) {
  if (!tunnelOpen) return;
  client.stop();
  tunnelOpen = false;
  if (tell) event("tv_closed", curId);
}

// Jeden magic packet, rozeslany wszedzie, gdzie moze trafic: na rozgloszenie globalne, na
// rozgloszenie podsieci (tam, gdzie router nie przepuszcza tego pierwszego) i prosto pod adres
// telewizora, bo jego wpis w tablicy ARP zwykle jeszcze zyje.
//
// Gniazdo bierzemy wprost z lwIP, a nie przez WiFiUDP, bo tamto nigdy nie ustawia SO_BROADCAST -
// a bez tego stos potrafi odrzucic wysylke na adres rozgloszeniowy i cala ta seria idzie w prozne.
void burst(const uint8_t mac[6]) {
  uint8_t packet[6 + 16 * 6];
  memset(packet, 0xff, 6);
  for (int i = 0; i < 16; i++) memcpy(packet + 6 + i * 6, mac, 6);

  const int sock = socket(AF_INET, SOCK_DGRAM, 0);
  if (sock < 0) return;
  const int yes = 1;
  setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof yes);

  const IPAddress local = WiFi.localIP(), mask = WiFi.subnetMask();
  const IPAddress subnet(local[0] | ~mask[0], local[1] | ~mask[1], local[2] | ~mask[2], local[3] | ~mask[3]);
  IPAddress tv;
  const bool haveTv = tv.fromString(settings::get().tvHost);
  const IPAddress targets[] = {IPAddress(255, 255, 255, 255), subnet, tv};

  for (uint16_t port : WAKE_PORTS) {
    for (size_t i = 0; i < (haveTv ? 3u : 2u); i++) {
      struct sockaddr_in dest = {};
      dest.sin_family = AF_INET;
      dest.sin_port = htons(port);
      dest.sin_addr.s_addr = static_cast<uint32_t>(targets[i]);
      if (sendto(sock, packet, sizeof packet, 0, reinterpret_cast<struct sockaddr*>(&dest), sizeof dest) > 0) {
        wakeSent++;
      }
    }
  }
  ::close(sock);
}

}  // namespace

void begin(SendBin bin, SendTxt txt) {
  sendBin = bin;
  sendTxt = txt;
}

bool configured() { return settings::get().tvHost.length() > 0; }

void open(uint8_t id, uint16_t port) {
  if (!configured()) {
    event("tv_error", id, "brak adresu telewizora");
    return;
  }
  bool allowed = false;
  for (uint16_t p : ALLOWED_PORTS) allowed = allowed || p == port;
  if (!allowed) {
    event("tv_error", id, "port spoza telewizora");
    return;
  }
  closeNow(false);  // jeden tunel na raz wystarczy, a stary i tak jest juz niczyj
  if (!client.connect(settings::get().tvHost.c_str(), port, CONNECT_TIMEOUT_MS)) {
    event("tv_error", id, "telewizor nie odpowiada");
    return;
  }
  client.setNoDelay(true);  // SSAP to krotkie zdania, nie strumien: czekanie na pelny pakiet tylko opoznia
  curId = id;
  tunnelOpen = true;
  stopWake();  // skoro telewizor odpowiada, budzik jest juz zbedny
  event("tv_open", id);
}

void feed(const uint8_t* payload, size_t len) {
  if (len < 2 || !tunnelOpen) return;
  if (payload[1] != curId) return;  // ramka z poprzedniego tunelu: lepiej wyrzucic niz wstrzyknac
  client.write(payload + 2, len - 2);
}

void close(uint8_t id) {
  if (tunnelOpen && id == curId) closeNow(true);
}

void wake(uint16_t seconds) {
  uint8_t mac[6];
  if (!parseMac(settings::get().tvMac, mac)) {
    event("tv_error", 0, "brak adresu MAC telewizora");
    return;
  }
  if (!seconds || seconds > WAKE_MAX_S) seconds = WAKE_MAX_S;
  wakeSent = 0;
  wakeUntil = millis() + uint32_t(seconds) * 1000;
  nextPacket = 0;  // pierwsza seria od razu
}

void poll() {
  const uint32_t now = millis();

  if (wakeUntil) {
    if (int32_t(now - wakeUntil) >= 0) {
      stopWake();
    } else if (!nextPacket || int32_t(now - nextPacket) >= 0) {
      uint8_t mac[6];
      if (parseMac(settings::get().tvMac, mac)) burst(mac);
      nextPacket = now + WAKE_EVERY_MS;
    }
  }

  if (!tunnelOpen) return;
  size_t moved = 0;
  uint8_t frame[2 + CHUNK];
  frame[0] = KIND_TV;
  frame[1] = curId;
  while (client.available() && moved < MAX_PER_POLL) {
    const int n = client.read(frame + 2, CHUNK);
    if (n <= 0) break;
    if (sendBin) sendBin(frame, size_t(n) + 2);
    moved += size_t(n);
  }
  // Telewizor zamyka polaczenie sam (wylaczenie, restart aplikacji) - przekaznik ma sie o tym dowiedziec.
  if (!client.connected() && !client.available()) closeNow(true);
}

bool busy() { return tunnelOpen || wakeUntil != 0; }

void dropAll() {
  closeNow(false);  // przekaznika nie ma, wiec nie ma komu tego powiedziec
  wakeUntil = 0;
  wakeSent = 0;
}

}  // namespace tvlink
