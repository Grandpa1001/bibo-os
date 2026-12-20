// Per-device settings, stored in NVS (flash that survives reflashing; a full erase or a factory reset
// clears it). The firmware binary itself holds no secrets, so one build serves every Stick.
//
// Set up over USB (see provision.h): Wi-Fi via Improv (the web flasher page), the rest with a
// `bibo-config` line.
#pragma once
#include <Arduino.h>

namespace settings {

struct Config {
  String ssid, pass;          // home Wi-Fi
  String relayHost;           // the relay's address, set by hand; empty means "find it on the network"
  uint16_t relayPort = 8443;  // its TLS-PSK port
  String foundHost;           // the relay found on the network (mDNS `_bibo._tcp`); a manual address wins
  uint16_t foundPort = 8443;
  String keyId, keyHex;       // this Stick's TLS-PSK identity and 32-byte key (64 hex characters)
  String token;               // legacy shared token: only for a relay without device keys (plain ws://)
  bool keyApproved = true;    // false for a freshly paired key until the relay first accepts it
  String tvHost;              // telewizor w domowej sieci; pusty = Stick nie ma czego tunelowac
  String tvMac;               // jego MAC do budzenia - interfejsu, ktorym stoi w sieci (np. Wi-Fi)
};

void begin();               // load
const Config& get();
String deviceName();        // "bibo-xxxx" from the MAC, the same on every boot

bool hasWifi();
bool hasKey();
bool hasTv();

void setWifi(const String& ssid, const String& pass);
bool setRelay(const String& hostPort);                    // "host" or "host:port"; "" clears it
void setFound(const String& host, uint16_t port);         // remember the relay found on the network
// approved=false for a key from pairing: it isn't known to work until the relay accepts it once.
bool setKey(const String& identity, const String& hex, bool approved = true);  // false if malformed
bool keyApproved();         // the relay has accepted this key at least once
void setKeyApproved();
// Telewizor: host moze byc pusty ("zapomnij"), MAC musi byc szescioma bajtami po dwukropkach.
bool setTv(const String& host, const String& mac);
void clearKey();            // forget the device key (a pairing the relay never approved)
void clearToken();          // forget the legacy shared token
void factoryReset();        // erase everything

}  // namespace settings
