#include "settings.h"

#include <Preferences.h>
#include <esp_mac.h>

#include "provision_util.h"

namespace settings {
namespace {

constexpr const char* NS = "bibo";
Config cfg;

Preferences prefs;

void load() {
  prefs.begin(NS, true);
  cfg.ssid = prefs.getString("ssid", "");
  cfg.pass = prefs.getString("pass", "");
  cfg.relayHost = prefs.getString("relay", "");
  cfg.relayPort = prefs.getUShort("port", provutil::DEFAULT_RELAY_PORT);
  cfg.foundHost = prefs.getString("found", "");
  cfg.foundPort = prefs.getUShort("fport", provutil::DEFAULT_RELAY_PORT);
  cfg.keyId = prefs.getString("key_id", "");
  cfg.keyHex = prefs.getString("key", "");
  cfg.token = prefs.getString("token", "");
  cfg.keyApproved = prefs.getBool("key_ok", true);  // a key set with bibo-config is already known
  cfg.tvHost = prefs.getString("tv", "");
  cfg.tvMac = prefs.getString("tv_mac", "");
  prefs.end();
}

}  // namespace

void begin() {
  load();
}

const Config& get() { return cfg; }

String deviceName() {
  uint8_t mac[6] = {};
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  char name[12];
  snprintf(name, sizeof(name), "bibo-%02X%02X", mac[4], mac[5]);
  return name;
}

bool hasWifi() { return cfg.ssid.length() > 0; }

bool hasKey() { return cfg.keyId.length() > 0 && cfg.keyHex.length() > 0; }

bool hasTv() { return cfg.tvHost.length() > 0; }

void setWifi(const String& ssid, const String& pass) {
  prefs.begin(NS, false);
  prefs.putString("ssid", ssid);
  prefs.putString("pass", pass);
  prefs.end();
  cfg.ssid = ssid;
  cfg.pass = pass;
}

bool setRelay(const String& hostPort) {
  std::string host;
  uint16_t port;
  if (!provutil::parseHostPort(hostPort.c_str(), host, port)) return false;
  prefs.begin(NS, false);
  prefs.putString("relay", host.c_str());
  prefs.putUShort("port", port);
  prefs.end();
  cfg.relayHost = host.c_str();
  cfg.relayPort = port;
  return true;
}

void setFound(const String& host, uint16_t port) {
  if (host == cfg.foundHost && port == cfg.foundPort) return;  // spare the flash
  prefs.begin(NS, false);
  prefs.putString("found", host);
  prefs.putUShort("fport", port);
  prefs.end();
  cfg.foundHost = host;
  cfg.foundPort = port;
}

bool setTv(const String& host, const String& mac) {
  // MAC sprawdzamy tutaj, zeby bledna litera nie konczyla sie cisza przy budzeniu telewizora.
  if (mac.length()) {
    int v[6];
    if (sscanf(mac.c_str(), "%x:%x:%x:%x:%x:%x", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 6) return false;
    for (int b : v) {
      if (b < 0 || b > 255) return false;
    }
  }
  prefs.begin(NS, false);
  prefs.putString("tv", host);
  prefs.putString("tv_mac", mac);
  prefs.end();
  cfg.tvHost = host;
  cfg.tvMac = mac;
  return true;
}

bool setKey(const String& identity, const String& hex, bool approved) {
  if (!provutil::validIdentity(identity.c_str()) || !provutil::validKeyHex(hex.c_str())) return false;
  prefs.begin(NS, false);
  prefs.putString("key_id", identity);
  prefs.putString("key", hex);
  prefs.putBool("key_ok", approved);
  prefs.end();
  cfg.keyApproved = approved;
  cfg.keyId = identity;
  cfg.keyHex = hex;
  return true;
}

bool keyApproved() { return cfg.keyApproved; }

void setKeyApproved() {
  if (cfg.keyApproved) return;
  prefs.begin(NS, false);
  prefs.putBool("key_ok", true);
  prefs.end();
  cfg.keyApproved = true;
}

void clearKey() {
  prefs.begin(NS, false);
  prefs.remove("key_id");
  prefs.remove("key");
  prefs.remove("key_ok");
  prefs.end();
  cfg.keyId = cfg.keyHex = "";
}

void clearToken() {
  prefs.begin(NS, false);
  prefs.remove("token");
  prefs.end();
  cfg.token = "";
}

void factoryReset() {
  prefs.begin(NS, false);
  prefs.clear();
  prefs.end();
  cfg = Config{};
}

}  // namespace settings
