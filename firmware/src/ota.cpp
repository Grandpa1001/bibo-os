#include "ota.h"

#include <M5Unified.h>
#include <Update.h>
#include <esp_ota_ops.h>

#include "audio.h"

namespace ota {
namespace {

// Ponizej tego nie zaczynamy na baterii: wgrywanie to kilkadziesiat sekund radia i zapisu do flashu,
// a przerwane w polowie oznacza tylko stracony czas - ale lepiej go nie tracic na resztkach.
constexpr int MIN_BATTERY_PCT = 50;

String wantedVersion;
String wantedMd5;
size_t wantedSize = 0;
size_t written = 0;
bool running = false;
const char* failure = nullptr;

}  // namespace

void offered(const String& version, size_t size, const String& md5) {
  if (running) return;  // w srodku wgrywania nie zmieniamy celu
  wantedVersion = version;
  wantedSize = size;
  wantedMd5 = md5;
  written = 0;
  failure = nullptr;
  log_i("OTA: przekaznik oferuje %s (%u B)", version.c_str(), unsigned(size));
}

bool pending() { return !running && wantedSize > 0; }

bool allowed(bool idle) {
  if (!idle) return false;
  if (audio::onUsbPower()) return true;
  return M5.Power.getBatteryLevel() >= MIN_BATTERY_PCT;
}

bool start() {
  if (running || wantedSize == 0) return false;
  if (!Update.begin(wantedSize)) {
    failure = "nie ma miejsca";
    log_e("OTA: Update.begin odmowil (%u B)", unsigned(wantedSize));
    wantedSize = 0;
    return false;
  }
  if (wantedMd5.length() == 32) Update.setMD5(wantedMd5.c_str());  // sprawdzi sie samo przy end()
  running = true;
  written = 0;
  log_i("OTA: zaczynam wgrywanie %s", wantedVersion.c_str());
  return true;
}

bool active() { return running; }

bool feed(const uint8_t* msg, size_t len) {
  if (!running || len < 5) return false;
  uint32_t at;
  memcpy(&at, msg + 1, 4);
  if (at != written) {  // kawalki musza isc po kolei; dziura oznacza, ze cos wypadlo
    failure = "kawalki nie po kolei";
    log_e("OTA: kawalek z przesunieciem %u, a mam %u", unsigned(at), unsigned(written));
    abort();
    return false;
  }
  const size_t bytes = len - 5;
  if (Update.write(const_cast<uint8_t*>(msg + 5), bytes) != bytes) {
    failure = "blad zapisu";
    log_e("OTA: zapis sie nie udal na %u B", unsigned(written));
    abort();
    return false;
  }
  written += bytes;
  return true;
}

int progress() { return wantedSize ? int(written * 100 / wantedSize) : 0; }

bool complete() { return running && written >= wantedSize; }

bool finish() {
  if (!running) return false;
  if (!Update.end(true)) {
    failure = Update.errorString();
    log_e("OTA: Update.end nie przeszlo: %s", failure);
    running = false;
    wantedSize = 0;
    return false;
  }
  log_i("OTA: wgrane, restartuje w nowa wersje");
  return true;  // wolajacy ma jeszcze powiadomic przekaznik, zanim zrestartuje
}

void abort() {
  if (running) Update.abort();
  running = false;
  wantedSize = 0;
  written = 0;
}

const char* error() { return failure ? failure : "?"; }

String version() { return wantedVersion; }

void confirmRunning() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  esp_ota_img_states_t state;
  if (esp_ota_get_state_partition(running, &state) != ESP_OK || state != ESP_OTA_IMG_PENDING_VERIFY) return;
  esp_ota_mark_app_valid_cancel_rollback();
  log_i("OTA: nowa wersja zatwierdzona po polaczeniu z przekaznikiem");
}

}  // namespace ota

// Arduino zatwierdza nowa wersje od razu przy starcie, zanim ruszy nasz kod - wtedy awaria w setup()
// albo w rysowaniu zostawilaby Sticka w petli restartow do wgrania kablem. Odkladamy to do
// ota::confirmRunning(). Uwaga: glebokie uspienie przed zatwierdzeniem tez cofa wersje.
extern "C" bool verifyRollbackLater() { return true; }
