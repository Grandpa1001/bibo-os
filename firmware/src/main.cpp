// Bibo: a pocket AI pal on the M5StickS3.
// Front button (A): hold to talk, release to send; pressing while Bibo talks interrupts it.
// Side button (B): click scrolls the reply (or reopens the last one); hold hushes Bibo, or shows status.
// All intelligence lives on the relay (see ../relay).

#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <mdns.h>
#include <M5Unified.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <driver/rtc_io.h>
#include <esp_heap_caps.h>
#include <esp_sleep.h>
#include <sys/time.h>

#include "audio.h"
#include "ota.h"
#include "face.h"
#include "pairing.h"
#include "provision.h"
#include "provision_util.h"
#include "settings.h"
#include "tvlink.h"
#include "voice_codec.h"
#include "wake_alarm.h"

// libopus (fixed point) keeps sizeable frames on the stack; Arduino's default 8 KB loop stack is too tight.
SET_LOOP_TASK_STACK_SIZE(16 * 1024);
static_assert(audio::MIC_CHUNK == voice::UP_FRAME, "each mic frame must be exactly one Opus frame");

static constexpr const char* FW_VERSION = "0.19.4";
static constexpr uint32_t THINKING_TIMEOUT_MS = 30000;
static constexpr uint32_t EMPTY_TURN_GRACE_MS = 2000;  // turn ended with nothing to show: wait for stragglers
static constexpr uint32_t REPLY_TIMEOUT_MS = 20000;
// Tor audio zostaje wlaczony tyle po odpowiedzi, zamiast gasnac po kazdym zdaniu: Speaker.end()
// odcina zasilanie wzmacniacza (M5Unified, PM1 0x11 bit 3), a w rozmowie zdania ida jedno po drugim.
static constexpr uint32_t SPEAKER_HOLD_MS = 20000;
static constexpr uint32_t DECODE_AHEAD_MS = 300;     // keep this much speech decoded ahead of the speaker
static constexpr int DECODE_PER_LOOP = 4;            // ~16 ms of decoding per loop pass, at most    // reply screen returns to the face after this idle time

// Power (see docs/POWER.md): most of each question's energy used to go to the idle tail after the
// answer, so the tail is short, the radio naps and the CPU slows down whenever nothing is happening,
// and deep sleep powers the screen/audio rail off. On USB Bibo never deep-sleeps, so it stays instant.
static constexpr uint8_t BRIGHTNESS_AWAKE = 90;
// Usypianie: po 8 s Chillin' (liczy face), po 20 s zasypia - poza "spi" przy 10% jasnosci, zeby
// bylo widac, ze spi, a prad szedl na podswietlenie oszczednie. 6% bylo za malo: granatowa postac
// znikala. Po 45 s gleboki sen na baterii; na USB gasnie ekran, a Stick zostaje polaczony.
static constexpr uint8_t BRIGHTNESS_SLEEP = 26;  // 10% z 255
static constexpr uint32_t SLEEPY_AFTER_MS = 20000;
static constexpr uint32_t SCREEN_OFF_AFTER_MS = 45000;  // na USB
static constexpr uint32_t DEEP_SLEEP_AFTER_MS = 45000;      // on battery
// Woken by its own timer (a reminder or briefing is due) and nobody touched it: sleep again soon.
static constexpr uint32_t TIMER_WAKE_IDLE_MS = 10000;
static constexpr uint32_t TIMER_WAKE_CONNECT_MS = 25000;   // give Wi-Fi and the relay this long first
// After this many timer wakes in a row with no button press, only a button wakes it: a misbehaving (or
// impersonated) relay can't keep waking it to drain the battery.
static constexpr uint8_t MAX_UNTOUCHED_TIMER_WAKES = 12;
static constexpr uint16_t RELAY_PLAIN_PORT = 8765;          // only for a relay without device keys
static constexpr uint16_t RELAY_PAIR_PORT = 8444;           // pairing a new Stick (relay/bibo_relay/pairing.py)
static constexpr uint32_t PAIR_RETRY_MS = 30000;            // after a failed or cancelled pairing
static constexpr uint32_t APPROVAL_WAIT_MS = 5 * 60000;     // paired but never approved: start over
static constexpr uint32_t CONFIRM_MIN_MS = 1500;            // a press sooner than this after the code isn't a "yes"
// Factory reset: hold the side button this long, then confirm with the front button.
static constexpr uint32_t RESET_HOLD_MS = 10000;
static constexpr uint32_t RESET_CONFIRM_MS = 15000;
// Nothing Bibo says runs this long. A reply that does, with no button press, is dropped and the relay is
// ignored for a minute, so a stream of captions can't keep the Stick awake.
static constexpr uint32_t MAX_REPLY_MS = 3 * 60 * 1000;
static constexpr uint32_t REPLY_COOLDOWN_MS = 60000;
static constexpr uint32_t CPU_MHZ_BUSY = 240;               // listening, thinking, speaking
static constexpr uint32_t CPU_MHZ_IDLE = 80;                // lowest speed Wi-Fi allows
// M5PM1 (I2C 0x6E): GPIO2 switches the L3B rail (LCD, backlight, mic, codec, amp).
static constexpr uint8_t PM1_ADDR = 0x6E, PM1_GPIO_OUT = 0x11, PM1_L3B_BIT = 1 << 2;

#ifdef BIBO_TELEMETRY
// Measurement builds only (env:sticks3_telemetry / sticks3_powertest): battery voltage and state go to
// the relay (relay/data/power.csv) so consumption per state can be estimated; see docs/POWER.md.
static constexpr uint32_t POWER_REPORT_MS = 30000;
#endif

// Buttons (active low), both RTC-capable so they can wake the chip from deep sleep.
static constexpr gpio_num_t PIN_BTN_A = GPIO_NUM_11;
static constexpr gpio_num_t PIN_BTN_B = GPIO_NUM_12;

// Waking with the front button held starts recording at once; speech is kept here until the relay is
// reachable, then sent as one utterance.
static constexpr uint32_t EARLY_TALK_MAX_MS = 15000;
static constexpr size_t EARLY_TALK_BYTES = audio::MIC_RATE * 2 * EARLY_TALK_MAX_MS / 1000;

// Survive deep sleep: skip the Wi-Fi scan and the mDNS lookup on wake.
RTC_DATA_ATTR static uint8_t cachedBssid[6];
RTC_DATA_ATTR static int32_t cachedChannel = 0;
RTC_DATA_ATTR static uint32_t cachedRelayIp = 0;
RTC_DATA_ATTR static uint8_t untouchedTimerWakes = 0;  // timer wakes in a row with no button press
// When to wake on our own (RTC clock, us; 0 = none). Kept across deep sleep: if a wake can't reach the
// relay, the alarm survives and is retried, instead of waiting for a button press (see wake_alarm.h).
RTC_DATA_ATTR static int64_t alarmAtUs = 0;
#ifdef BIBO_TELEMETRY
RTC_DATA_ATTR static int64_t sleptAtUs = 0;  // RTC wall clock keeps running through deep sleep
RTC_DATA_ATTR static int16_t sleptMv = 0;
#endif

enum class Mode { Offline, Idle, Listening, Thinking, Reply };

static WebSocketsClient ws;
static Mode mode = Mode::Offline;
static bool wsStarted = false;
static bool wsConnected = false;
static bool everConnected = false;
static bool wokeFromSleep = false;
static bool wokeByTimer = false;   // this boot came from the RTC timer, not a button
static bool touched = false;       // a button was pressed since boot
static uint32_t wsBeganAt = 0;
static uint32_t relayLastTry = 0;  // 0: try now
static bool usedDiscovered = false;  // connecting to the relay found on the network
static bool rediscover = false;      // ...which stopped answering: look again before the next try
static uint16_t foundPairPort = 0;   // the pairing port the relay announced (0: use the default)
static uint32_t pairRetryAt = 0;     // don't start pairing again before this
static bool pairCardShown = false;
static uint32_t pairedAt = 0;  // when the owner confirmed a code (or boot, for a key not yet accepted)

// The owner confirmed a code, but the relay hasn't accepted the key yet (kept across reboots in NVS).
static bool awaitingApproval() { return settings::hasKey() && !settings::keyApproved(); }
static bool resetArmed = false;    // asked "erase settings?", waiting for the front button
static uint32_t resetArmedAt = 0;
static bool resetHoldDone = false;
static bool usedRelayCache = false;
static bool connectedSinceBegin = false;
static uint32_t wifiBeganAt = 0;
static bool usedWifiCache = false;
static bool wifiCached = false;
static bool turnComplete = false;
static uint32_t turnCompleteAt = 0;
static uint32_t speakerOffAt = 0;  // 0 = nic nie czeka na wylaczenie toru audio
static bool hushed = false;  // user silenced this answer: drop the rest of it
static bool wasSpeaking = false;
static uint32_t modeSince = 0;
static uint32_t lastReplyActivity = 0;
static uint32_t lastInteraction = 0;
static uint32_t lastBatteryRead = 0;
static bool dimmed = false;
static bool sleepy = false;  // poza "spi" juz jest, ekran jeszcze jasny
static bool screenOff = false;
#ifdef BIBO_TELEMETRY
static uint8_t brightness = 0;
static int16_t wakeMv = 0;  // battery voltage at boot, before Wi-Fi loads it
static uint32_t lastPowerReport = 0;
static uint32_t loopCount = 0;
static uint32_t renderBusyUs = 0;
#endif
static bool busy = true;  // radio awake + fast CPU
static bool connectBoost = false;  // busy settings held only for a (re)connect
static constexpr uint32_t CONNECT_BOOST_MS = 10000;

static bool earlyTalk = false;       // capturing speech before the relay is connected
static bool earlyTalkEnded = false;  // ...and the button was already released
static uint32_t earlyTalkSince = 0;
static uint8_t* earlyBuf = nullptr;
static size_t earlyLen = 0;

// ---------------------------------------------------------------------------

// Busy: radio fully awake and CPU at full speed, for streaming audio. Otherwise the radio sleeps between
// access-point beacons (replies arrive a few hundred ms later, which only matters mid-conversation)
// and the CPU drops to 80 MHz.
static void setBusy(bool b) {
  if (b == busy) return;
  busy = b;
  setCpuFrequencyMhz(b ? CPU_MHZ_BUSY : CPU_MHZ_IDLE);
  WiFi.setSleep(b ? WIFI_PS_NONE : WIFI_PS_MAX_MODEM);
}

static void clearActivity();  // nizej, przy zdarzeniu "activity"

static void backlight(uint8_t level);

static void setMode(Mode m) {
  // Rozmowa (takze ta, ktora Bibo zaczyna sam) budzi ekran, a po niej usypianie liczy sie od nowa.
  if (m != Mode::Idle && m != Mode::Offline) {
    if (screenOff) {
      M5.Display.wakeup();
      backlight(BRIGHTNESS_AWAKE);
      screenOff = false;
    }
    if (dimmed) {
      backlight(BRIGHTNESS_AWAKE);
      dimmed = false;
    }
    sleepy = false;
  }
  mode = m;
  modeSince = millis();
  lastInteraction = modeSince;  // e.g. a reply timing out shouldn't dim or deep-sleep at once
  switch (m) {
    // Swiezo obudzony i jeszcze sie laczy: zaspany, a nie zepsuty. Klopot to dopiero utrata polaczenia.
    case Mode::Offline:
      face::setExpr(!everConnected ? (wokeFromSleep ? Expr::Sleeping : Expr::Connecting) : Expr::Error);
      break;
    case Mode::Idle:      face::setExpr(Expr::Idle); break;
    case Mode::Listening: face::setExpr(Expr::Listening); break;
    case Mode::Thinking:  face::setExpr(Expr::Thinking); break;
    case Mode::Reply:     lastReplyActivity = millis(); break;
  }
  face::showReply(m == Mode::Reply);
  if (m == Mode::Idle || m == Mode::Listening || m == Mode::Offline) clearActivity();
  // A reply screen reopened after the answer finished (or the status card) needs no radio.
  setBusy(m == Mode::Listening || m == Mode::Thinking || (m == Mode::Reply && !turnComplete));
}

static void backlight(uint8_t level) {
#ifdef BIBO_TELEMETRY
  brightness = level;
#endif
  M5.Display.setBrightness(level);
}

// The RTC clock: keeps counting through deep sleep (nothing sets it from the network, so it never jumps).
static int64_t rtcNowUs() {
  timeval tv;
  gettimeofday(&tv, nullptr);
  return int64_t(tv.tv_sec) * 1000000 + tv.tv_usec;
}

static uint32_t lastPressAt = 0;  // a real button press (lastInteraction also moves on mode changes)
static uint32_t replyStartedAt = 0;
static uint32_t replyCooldownUntil = 0;

static void wake() {
  untouchedTimerWakes = 0;
  lastPressAt = millis();
  lastInteraction = millis();
  touched = true;
  if (screenOff) {
    M5.Display.wakeup();
    backlight(BRIGHTNESS_AWAKE);
    screenOff = false;
  }
  if (dimmed) {
    backlight(BRIGHTNESS_AWAKE);
    dimmed = false;
  }
  if (sleepy) {
    sleepy = false;
    if (mode == Mode::Idle) face::setExpr(Expr::Idle);
  }
}

[[noreturn]] static void goToDeepSleep() {
  log_i("deep sleep");
  if (wsConnected) ws.disconnect();
#ifdef BIBO_TELEMETRY
  sleptMv = M5.Power.getBatteryVoltage();
  sleptAtUs = rtcNowUs();
#endif
  audio::powerDown();
  M5.Imu.sleep();
  backlight(0);
  M5.Display.sleep();
  M5.Display.waitDisplay();
  // LCD, backlight, codec and amp unpowered while asleep; M5GFX switches the rail back on at boot.
  M5.In_I2C.bitOff(PM1_ADDR, PM1_GPIO_OUT, PM1_L3B_BIT, 100000);
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);

  // A button still held would wake us straight back up.
  while (digitalRead(PIN_BTN_A) == LOW || digitalRead(PIN_BTN_B) == LOW) delay(10);

  const uint64_t mask = (1ULL << PIN_BTN_A) | (1ULL << PIN_BTN_B);
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 3, 0)
  esp_sleep_enable_ext1_wakeup_io(mask, ESP_EXT1_WAKEUP_ANY_LOW);
#else
  esp_sleep_enable_ext1_wakeup(mask, ESP_EXT1_WAKEUP_ANY_LOW);
#endif
  esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON);  // keeps the pull-ups alive
  for (gpio_num_t pin : {PIN_BTN_A, PIN_BTN_B}) {
    rtc_gpio_pullup_en(pin);
    rtc_gpio_pulldown_dis(pin);
  }
  // Something is due later (a reminder, a briefing, a watch check): wake on the RTC timer for it too.
  // The wake only means "reconnect and ask": the relay decides what, if anything, is still due.
  const int64_t sleepUs = wakealarm::sleepUs(alarmAtUs, rtcNowUs());
  if (sleepUs > 0 && untouchedTimerWakes < MAX_UNTOUCHED_TIMER_WAKES) {
    esp_sleep_enable_timer_wakeup(uint64_t(sleepUs));
    log_i("timer wake in %lld s", sleepUs / wakealarm::SECOND_US);
  }
  esp_deep_sleep_start();
}

static void powerSave(uint32_t now) {
#ifdef BIBO_POWER_TEST
  return;  // hold the current state for a measurement run (env:sticks3_powertest)
#endif
  if (mode != Mode::Idle && mode != Mode::Offline) return;
  if (earlyTalk || pairing::active() || awaitingApproval()) return;
  if (tvlink::busy()) return;  // tunel otwarty albo budzik leci
  const uint32_t idle = now - lastInteraction;
  if (!sleepy && idle > SLEEPY_AFTER_MS) {
    if (mode == Mode::Idle) face::setExpr(Expr::Sleeping);  // po przebudzeniu i tak wraca "gotowy"
    sleepy = true;
    backlight(BRIGHTNESS_SLEEP);
    dimmed = true;
  }
  if (audio::onUsbPower()) {
    if (!screenOff && idle > SCREEN_OFF_AFTER_MS) {
      backlight(0);
      M5.Display.sleep();
      screenOff = true;
    }
  } else {
    uint32_t sleepAfter = DEEP_SLEEP_AFTER_MS;
    if (wokeByTimer && !touched) sleepAfter = mode == Mode::Offline ? TIMER_WAKE_CONNECT_MS : TIMER_WAKE_IDLE_MS;
    if (idle > sleepAfter) goToDeepSleep();
  }
}

static Icon iconFromName(const char* name) {
  if (!strcmp(name, "mic")) return Icon::Mic;
  return Icon::None;  // nieznana nazwa: bez ikonki, zamiast czytac poza tablice
}

// Tunel do telewizora gada przez to samo gniazdo co mowa; tvlink nie zna WebSocketa.
static void tvSendBin(const uint8_t* data, size_t len) { ws.sendBIN(const_cast<uint8_t*>(data), len); }
static void tvSendTxt(const String& text) {
  String copy = text;  // sendTXT chce referencji bez const
  ws.sendTXT(copy);
}

static void sendType(const char* type) {
  JsonDocument doc;
  doc["type"] = type;
  String out;
  serializeJson(doc, out);
  ws.sendTXT(out);
}

// Mic frames go out as Opus (~24 kbit/s instead of 256 kbit/s of PCM): one 20 ms packet per message.
static void sendMic(const int16_t* samples, size_t count) {
  const size_t bytes = count * sizeof(int16_t);
  if (earlyTalk) {  // relay not reachable yet: keep raw PCM, encoded when it's replayed
    if (earlyBuf && earlyLen + bytes <= EARLY_TALK_BYTES) {
      memcpy(earlyBuf + earlyLen, samples, bytes);
      earlyLen += bytes;
    }
    return;
  }
  uint8_t msg[1 + voice::MAX_ENTRY];
  msg[0] = voice::KIND_OPUS;
  const size_t n = voice::encodeEntry(samples, msg + 1, sizeof(msg) - 1);
  if (n) ws.sendBIN(msg, n + 1);
}

static void playPcm(const int16_t* samples, size_t count) {
  audio::enqueue(reinterpret_cast<const uint8_t*>(samples), count * sizeof(int16_t));
}

static void discardMic(const int16_t*, size_t) {}

#ifdef BIBO_TELEMETRY
static const char* modeName(Mode m) {
  switch (m) {
    case Mode::Offline: return "offline";
    case Mode::Idle: return dimmed ? "idle_dim" : "idle";
    case Mode::Listening: return "listening";
    case Mode::Thinking: return "thinking";
    case Mode::Reply: return audio::playbackIdle() ? "reply" : "speaking";
  }
  return "?";
}

static void sendPowerReport(uint32_t now) {
  const uint32_t span = now - lastPowerReport;
  JsonDocument doc;
  doc["type"] = "power";
  doc["mv"] = M5.Power.getBatteryVoltage();
  doc["usb"] = audio::onUsbPower();
  doc["mode"] = modeName(mode);
  doc["bright"] = screenOff ? 0 : brightness;
  doc["wifi_ps"] = WiFi.getSleep();
  doc["rssi"] = WiFi.RSSI();
  doc["up_s"] = now / 1000;
  doc["loop_hz"] = span ? loopCount * 1000 / span : 0;
  doc["render_pct"] = span ? renderBusyUs / 10 / span : 0;  // % of time spent drawing
  doc["mhz"] = getCpuFrequencyMhz();
  doc["enc_us"] = voice::takeEncodeUs();  // avg per 20 ms frame; real time needs well under 20000
  doc["dec_us"] = voice::takeDecodeUs();
  doc["underruns"] = audio::takeUnderruns();  // speaker ran dry mid-answer
  String out;
  serializeJson(doc, out);
  ws.sendTXT(out);
  lastPowerReport = now;
  loopCount = 0;
  renderBusyUs = 0;
}
#endif

// Anything Bibo sends back (speech, words, a card) lands on the reply screen, whatever we were showing.
static void replyActivity() {
  const uint32_t now = millis();
  if (int32_t(now - replyCooldownUntil) < 0) return;  // a runaway reply was just cut off
  lastReplyActivity = now;
  if (mode != Mode::Reply) {
    replyStartedAt = now;
    setMode(Mode::Reply);
  }
}

static void showCard(const Card& c) {
  face::setReplyCard(c);
  replyActivity();
}

static void beginTurn() {
  voice::resetEncoder();
  voice::resetDecoder();
  voice::dropQueued();
  face::clearReply();
  hushed = false;
  turnComplete = false;
  wasSpeaking = false;
}

// ---- early talk (woken by holding the front button) ----------------------

static void startEarlyTalk() {
  if (!earlyBuf) earlyBuf = static_cast<uint8_t*>(heap_caps_malloc(EARLY_TALK_BYTES, MALLOC_CAP_SPIRAM));
  earlyLen = 0;
  earlyTalk = true;
  earlyTalkEnded = false;
  earlyTalkSince = millis();
  beginTurn();
  audio::startMic();
  face::setStatusText("");
  setMode(Mode::Listening);
}

// Relay just connected: replay what was said while we were waking up, then carry on live.
static void flushEarlyTalk() {
  earlyTalk = false;
  sendType("ptt_start");
  // Encode the buffered speech into bundles of 20 ms packets, each message under 4 KB.
  static uint8_t bundle[4096];
  size_t len = 1;
  bundle[0] = voice::KIND_OPUS;
  const size_t frameBytes = voice::UP_FRAME * sizeof(int16_t);
  for (size_t i = 0; i + frameBytes <= earlyLen; i += frameBytes) {
    if (len + voice::MAX_ENTRY > sizeof(bundle)) {
      ws.sendBIN(bundle, len);
      len = 1;
    }
    len += voice::encodeEntry(reinterpret_cast<const int16_t*>(earlyBuf + i), bundle + len, sizeof(bundle) - len);
  }
  if (len > 1) ws.sendBIN(bundle, len);
  earlyLen = 0;
  if (earlyTalkEnded) {
    sendType("ptt_end");
    setMode(Mode::Thinking);  // restart the timeout from now
    face::setExpr(Expr::Sending);
  }
}

static void abandonEarlyTalk() {
  if (mode == Mode::Listening) audio::stopMic(discardMic);
  earlyTalk = false;
  earlyLen = 0;
  setMode(Mode::Offline);
}

// ---- activity: co Bibo robi, gdy narzedzie sie wlecze ----------------------

// Przekaznik mowi, jakie narzedzie trwa (activity.py). Kroki telewizora znamy sami: budzenie to
// nasz tv_wake, a tunel otwarty po nim znaczy, ze telewizor wstal i polecenie wlasnie idzie.
static Activity actKind = Activity::None;
static String actLabel, actStep;
static uint8_t tvPhase = 0;  // 0 nic, 1 budze, 2 polaczony po budzeniu

static Activity activityFromName(const char* name) {
  if (!strcmp(name, "tv")) return Activity::Tv;
  if (!strcmp(name, "agent")) return Activity::Agent;
  if (!strcmp(name, "clock")) return Activity::Clock;
  if (!strcmp(name, "note")) return Activity::Note;
  if (!strcmp(name, "search")) return Activity::Search;
  return Activity::None;
}

static void showActivity() {
  if (actKind == Activity::Tv && tvPhase == 1) {
    face::setActivity(actKind, actLabel, "budzę telewizor", 1, 3);
  } else if (actKind == Activity::Tv && tvPhase == 2) {
    face::setActivity(actKind, actLabel, "wysyłam polecenie", 2, 3);
  } else {
    face::setActivity(actKind, actLabel, actStep, 0, 0);
  }
}

static void clearActivity() {
  actKind = Activity::None;
  actLabel = actStep = "";
  tvPhase = 0;
  face::setActivity(Activity::None, "", "", 0, 0);
}

// ---- relay messages --------------------------------------------------------

static void onRelayText(const uint8_t* payload, size_t length) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) return;
  const char* type = doc["type"] | "";

  if (!strcmp(type, "card")) {
    if (hushed || mode == Mode::Listening) return;
    Card c;
    c.title = doc["title"] | "";
    c.icon = iconFromName(doc["icon"] | "");
    c.happy = !strcmp(doc["mood"] | "", "happy");
    c.error = !strcmp(doc["mood"] | "", "error");
    for (JsonVariant line : doc["lines"].as<JsonArray>()) {
      if (c.count == CARD_LINES) break;
      c.lines[c.count++] = line.as<const char*>();
    }
    showCard(c);
  } else if (!strcmp(type, "clock")) {
    const int64_t epoch = doc["epoch"] | (int64_t)0;
    if (epoch > 1700000000) {
      timeval tv{(time_t)epoch, 0};
      settimeofday(&tv, nullptr);
      face::setClock(doc["offset_s"] | 0);
    }
  } else if (!strcmp(type, "caption")) {
    if (hushed || mode == Mode::Listening) return;
    face::appendReplyText(doc["delta"] | "");
    replyActivity();
  } else if (!strcmp(type, "schedule")) {
    alarmAtUs = wakealarm::alarmFromSchedule(doc["wake_in_s"] | 0, rtcNowUs());  // the relay's current truth
  } else if (!strcmp(type, "nudge")) {
    if (!hushed && mode != Mode::Listening) {
      audio::chime();  // Bibo is about to say something unasked
      face::surprise();
    }
  } else if (!strcmp(type, "inbox")) {
    static int lastInbox = 0;
    const int count = doc["count"] | 0;
    if (count > lastInbox) face::surprise();  // przybylo, nie tylko sie odczytalo
    lastInbox = count;
    face::setInbox(count);
  } else if (!strcmp(type, "activity")) {
    actKind = activityFromName(doc["kind"] | "none");
    if (actKind == Activity::None) {
      clearActivity();
    } else {
      actLabel = doc["label"] | "";
      actStep = doc["step"] | "";
      showActivity();
    }
  } else if (!strcmp(type, "interrupted")) {
    audio::clearPlayback();
    voice::dropQueued();
  } else if (!strcmp(type, "turn_complete")) {
    turnComplete = true;
    turnCompleteAt = millis();
  } else if (!strcmp(type, "state")) {
    // "idle" = the relay dropped the turn (a tap, or an error it already sent a card for).
    if (!strcmp(doc["state"] | "", "idle") && mode == Mode::Thinking) {
      setMode(face::hasReply() ? Mode::Reply : Mode::Idle);
    }
  } else if (!strcmp(type, "ota_offer")) {
    ota::offered(doc["version"] | "", doc["size"] | 0, doc["md5"] | "");
  } else if (!strcmp(type, "tv_open")) {
    if (tvPhase == 1) {
      tvPhase = 2;
      if (actKind == Activity::Tv) showActivity();
    }
    tvlink::open(doc["id"] | 0, doc["port"] | 3001);
  } else if (!strcmp(type, "tv_close")) {
    tvlink::close(doc["id"] | 0);
  } else if (!strcmp(type, "tv_wake")) {
    tvPhase = 1;
    if (actKind == Activity::Tv) showActivity();
    tvlink::wake(doc["seconds"] | 30);
  }
}

static void sendOtaDone(bool ok) {
  JsonDocument doc;
  doc["type"] = "ota_done";
  doc["ok"] = ok;
  if (!ok) doc["error"] = ota::error();
  String out;
  serializeJson(doc, out);
  ws.sendTXT(out);
}

// Aktualizacja: bierzemy ja, gdy Stick nic nie robi i ma z czego, a gotowa wersje domykamy restartem.
static void pollOta() {
  if (ota::pending() && ota::allowed(mode == Mode::Idle && !busy)) {
    if (ota::start()) {
      face::setStatusText("aktualizacja...");
      face::setProgress(0);
      sendType("ota_start");
    }
    return;
  }
  if (!ota::active()) {
    face::setProgress(-1);  // nieudana albo przerwana: pasek znika
    return;
  }
  face::setStatusText(String("aktualizacja ") + ota::progress() + "%");
  face::setProgress(ota::progress());
  if (ota::complete()) {
    const bool ok = ota::finish();
    sendOtaDone(ok);
    if (ok) {
      face::setStatusText("gotowe, restart");
      delay(300);  // niech potwierdzenie zdazy wyjsc, zanim zniknie polaczenie
      ESP.restart();
    }
  }
}

static void onWsEvent(WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED: {
      wsConnected = true;
      settings::setKeyApproved();  // a freshly paired key works: the relay approved it
      const bool firstConnect = !everConnected;  // the wake reason belongs to this boot's first hello
      everConnected = true;
      connectedSinceBegin = true;
      ota::confirmRunning();  // dogadal sie z przekaznikiem: wersja po aktualizacji zostaje
      JsonDocument hello;
      hello["type"] = "hello";
      hello["device"] = settings::deviceName();
      hello["fw"] = FW_VERSION;
      hello["battery"] = M5.Power.getBatteryLevel();
      if (firstConnect) hello["wake"] = wokeByTimer ? "timer" : (wokeFromSleep ? "button" : "boot");
      hello["codecs"].to<JsonArray>().add("opus");  // needs relay 0.9+
      if (tvlink::configured()) hello["tv"] = true;  // ten Stick ma telewizor pod reka
#ifdef BIBO_TELEMETRY
      if (wokeFromSleep && sleptAtUs && firstConnect) {  // one deep-sleep measurement per wake
        JsonObject sleep = hello["sleep"].to<JsonObject>();
        sleep["slept_s"] = (rtcNowUs() - sleptAtUs) / 1000000;
        sleep["mv_before"] = sleptMv;
        sleep["mv_after"] = wakeMv;
      }
#endif
      String out;
      serializeJson(hello, out);
      ws.sendTXT(out);
      face::setStatusText("");
      if (earlyTalk) {
        flushEarlyTalk();
      } else {
        setMode(Mode::Idle);
      }
      break;
    }
    case WStype_DISCONNECTED:
      if (!wsConnected) break;  // a failed connection attempt; keep retrying quietly
      log_w("relay disconnected");
      wsConnected = false;
      tvlink::dropAll();  // tunel bez przekaznika nie ma dokad prowadzic
      if (mode == Mode::Listening) audio::stopMic(discardMic);
      audio::clearPlayback();
      voice::dropQueued();
      face::setStatusText("szukam przekaźnika...");
      setMode(Mode::Offline);
      break;
    case WStype_TEXT:
      onRelayText(payload, length);
      break;
    case WStype_BIN:
      if (length && payload[0] == ota::KIND_OTA) {  // firmware, nie mowa
        if (!ota::feed(payload, length)) sendOtaDone(false);
        break;
      }
      if (length && payload[0] == tvlink::KIND_TV) {  // bajty do telewizora, nie mowa
        tvlink::feed(payload, length);
        break;
      }
      // Speech is played whenever it arrives, even after a card or a turn_complete: Gemini can finish a
      // tool-call turn first and speak the answer in the next one.
      if (hushed || mode == Mode::Listening || mode == Mode::Offline) break;
      setBusy(true);
      voice::queueMessage(payload, length);  // decoded just in time in loop()
      turnComplete = false;
      replyActivity();
      break;
    default:
      break;
  }
}

// ---- connectivity ----------------------------------------------------------

static void startWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  wifiBeganAt = millis();
  const auto& c = settings::get();
  if (!settings::hasWifi()) return;  // set up over USB first (provision.h)
  if (cachedChannel > 0) {
    WiFi.begin(c.ssid.c_str(), c.pass.c_str(), cachedChannel, cachedBssid);  // skips the channel scan
    usedWifiCache = true;
  } else {
    WiFi.begin(c.ssid.c_str(), c.pass.c_str());
  }
}

// Setup over USB changed the Wi-Fi or the relay settings.
static void onWifiChanged() {
  cachedChannel = 0;
  usedWifiCache = false;
  wifiCached = false;
}

static void onRelayChanged() {
  if (wsStarted) ws.disconnect();
  wsStarted = false;
  cachedRelayIp = 0;
  relayLastTry = 0;
}

static void startMdns() {
  static bool started = false;
  if (!started) started = MDNS.begin(settings::deviceName().c_str());
}

// Look for the relay on the network: it announces itself as `_bibo._tcp` (relay/bibo_relay/discovery.py).
// Blocks the loop for up to 1.5 s, so it only runs with no address at all, or after the one we had failed.
static bool discoverRelay() {
  startMdns();
  mdns_result_t* results = nullptr;
  if (mdns_query_ptr("_bibo", "_tcp", 1500, 4, &results) != ESP_OK || !results) {
    if (results) mdns_query_results_free(results);
    return false;
  }
  provutil::Announced found[4];
  size_t n = 0;
  for (mdns_result_t* r = results; r && n < 4; r = r->next) {
    provutil::Announced a{"", r->port, false};
    for (mdns_ip_addr_t* ip = r->addr; ip; ip = ip->next) {
      if (ip->addr.type == ESP_IPADDR_TYPE_V4) {
        a.ip = IPAddress(ip->addr.u_addr.ip4.addr).toString().c_str();
        break;
      }
    }
    for (size_t t = 0; t < r->txt_count; t++) {
      if (!r->txt[t].key || !r->txt[t].value) continue;
      if (!strcmp(r->txt[t].key, "tls")) a.tls = !strcmp(r->txt[t].value, "1");
      if (!strcmp(r->txt[t].key, "pair")) a.pairPort = uint16_t(atoi(r->txt[t].value));
    }
    found[n++] = a;
  }
  mdns_query_results_free(results);
  // The encrypted link, unless this Stick only has the legacy token for a plain relay.
  const int i = provutil::pickAnnounced(found, n, settings::hasKey() || settings::get().token.isEmpty());
  if (i < 0) return false;
  settings::setFound(found[i].ip.c_str(), found[i].port);  // remembered across sleep and power-off
  foundPairPort = found[i].pairPort;
  return true;
}

static void startRelayConnection() {
  const auto& c = settings::get();
  usedRelayCache = false;
  const bool needPairing = !settings::hasKey() && c.token.isEmpty();
  // No address set by hand: use the relay found on the network, looking for it if we have none yet or the
  // one we had stopped answering. A failed search keeps the old one: the relay may just be restarting.
  if (c.relayHost.isEmpty() && (c.foundHost.isEmpty() || rediscover)) {
    if (!earlyTalk) face::setStatusText("rozglądam się...");
    const bool found = discoverRelay();
    rediscover = false;
    if (!found && c.foundHost.isEmpty()) {
      if (!earlyTalk) face::setStatusText("nie ma przekaźnika");
      return;  // retried from loop()
    }
  }
  provutil::RelayTarget target;
  provutil::chooseRelay(c.relayHost.c_str(), c.relayPort, c.foundHost.c_str(), c.foundPort, target);
  String host = target.host.c_str();
  usedDiscovered = target.discovered;
  // A manual address on an old relay without device keys uses its plain port; announced records carry theirs.
  const uint16_t port = settings::hasKey() || target.discovered ? target.port : RELAY_PLAIN_PORT;
  if (host.endsWith(".local")) {
    if (cachedRelayIp) {
      host = IPAddress(cachedRelayIp).toString();
      usedRelayCache = true;
    } else {
      // Arduino's DNS doesn't do mDNS; ask explicitly.
      startMdns();
      // Blocks the loop (no redraw, no mic) while it waits, so keep it short and retry instead.
      IPAddress ip = MDNS.queryHost(host.substring(0, host.length() - 6), 1000);
      if (ip == IPAddress()) {
        if (!earlyTalk) face::setStatusText(String("nie znajduję ") + host);
        return;  // retried from loop()
      }
      cachedRelayIp = uint32_t(ip);
      host = ip.toString();
    }
  }
  if (needPairing) {
    // No key yet: agree one with the relay and let the owner confirm the code (pairing.h).
    if (!pairing::active() && millis() >= pairRetryAt) {
      face::setStatusText("paruję z przekaźnikiem...");
      pairing::start(host, target.discovered && foundPairPort ? foundPairPort : RELAY_PAIR_PORT);
    }
    return;
  }
  if (settings::hasKey()) {
    // Encrypted and mutually authenticated (TLS 1.2 ECDHE-PSK): an impostor on the Wi-Fi can't complete
    // the handshake, so the owner's speech never reaches it. The key itself identifies this Stick to the
    // relay, so no token is needed. ~0.2 s at 240 MHz.
    ws.beginSslWithPsk(host.c_str(), port, "/ws", c.keyId.c_str(), c.keyHex.c_str());
  } else {
    ws.begin(host, port, "/ws");  // an old relay without device keys: unencrypted
  }
  if (c.token.length()) ws.setExtraHeaders((String("Authorization: Bearer ") + c.token).c_str());
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(wokeFromSleep ? 1000 : 3000);
  ws.enableHeartbeat(30000, 5000, 2);  // the relay pings every 20 s too; no need to wake the radio more
  wsStarted = true;
  wsBeganAt = millis();
  if (!busy) {  // the handshake is CPU-bound and has round trips: full speed and an awake radio for it
    setCpuFrequencyMhz(CPU_MHZ_BUSY);
    WiFi.setSleep(WIFI_PS_NONE);
    connectBoost = true;
  }
  connectedSinceBegin = false;
  if (!earlyTalk) face::setStatusText(wokeFromSleep ? "budzę się..." : "szukam przekaźnika...");
}

static void maintainConnection() {
  const uint32_t now = millis();
  if (provision::busy()) return;  // Improv is trying a new Wi-Fi network
  if (!settings::hasWifi()) {
    if (mode != Mode::Offline) setMode(Mode::Offline);
    face::setStatusText(String("ustaw mnie: ") + settings::deviceName());
    return;
  }

  if (WiFi.status() != WL_CONNECTED) {
    if (usedWifiCache && now - wifiBeganAt > 5000) {  // access point moved: fall back to a full scan
      usedWifiCache = false;
      cachedChannel = 0;
      WiFi.disconnect();
      WiFi.begin(settings::get().ssid.c_str(), settings::get().pass.c_str());
    }
    if (!earlyTalk) {
      if (mode == Mode::Listening) audio::stopMic(discardMic);
      if (mode != Mode::Offline) setMode(Mode::Offline);
      face::setStatusText(wokeFromSleep && !everConnected ? "budzę się..." : "łączę się z siecią...");
    }
    return;
  }
  if (awaitingApproval() && !wsConnected) {
    if (now - pairedAt > APPROVAL_WAIT_MS) {  // nobody approved it: forget the key and pair again
      settings::clearKey();
      onRelayChanged();
      pairRetryAt = 0;
      face::setStatusText("odrzucony, paruję od nowa");
    } else {
      face::setStatusText("czekam na zatwierdzenie...");
    }
  }
  if (wsConnected && mode == Mode::Offline) {  // Wi-Fi blipped but the relay socket survived
    face::setStatusText("");
    setMode(Mode::Idle);
  }
  if (!wifiCached) {
    memcpy(cachedBssid, WiFi.BSSID(), 6);
    cachedChannel = WiFi.channel();
    wifiCached = true;
  }

  // The relay may have a new address since we cached it: drop the cache and look it up again.
  // The same for the relay found on the network: look for it again before the next try.
  if (wsStarted && !connectedSinceBegin && (usedRelayCache || usedDiscovered) && !awaitingApproval() &&
      now - wsBeganAt > 6000) {
    ws.disconnect();
    wsStarted = false;
    cachedRelayIp = 0;
    rediscover = usedDiscovered;
    relayLastTry = 0;
  }
  if (!wsStarted && (relayLastTry == 0 || now - relayLastTry > 5000)) {
    relayLastTry = now;
    startRelayConnection();
  }
}

// ---- buttons ---------------------------------------------------------------

static void showStatus() {
  Card c;
  c.title = "Stan Bibo";
  c.lines[c.count++] = settings::deviceName() + "  " + settings::get().relayHost;
  c.lines[c.count++] = String("WiFi ") + WiFi.localIP().toString() + " " + String(WiFi.RSSI()) + "dB";
  c.lines[c.count++] = String("Przekaźnik ") + (wsConnected ? "połączony" : "offline");
  c.lines[c.count++] = String("Bateria ") + String(M5.Power.getBatteryLevel()) + "%" +
                       (audio::onUsbPower() ? " on USB" : "") + "  fw " + FW_VERSION;
  face::clearReply();
  showCard(c);
}

// Hold the side button 10 s -> "Erase settings?"; the front button confirms, the side button cancels.
// Erases Wi-Fi, relay and device key (nothing else on the Stick holds data) and restarts in setup mode.
static bool handleFactoryReset() {
  if (M5.BtnB.wasReleased()) resetHoldDone = false;
  if (!resetArmed && !resetHoldDone && M5.BtnB.pressedFor(RESET_HOLD_MS)) {
    resetHoldDone = true;
    resetArmed = true;
    resetArmedAt = millis();
    Card c;
    c.title = "Skasować wszystko?";
    c.lines[c.count++] = "Kasuje sieć, przekaźnik";
    c.lines[c.count++] = "i klucz urządzenia.";
    c.lines[c.count++] = "Przedni przycisk: kasuj";
    c.lines[c.count++] = "Boczny przycisk: anuluj";
    face::clearReply();
    showCard(c);
    return true;
  }
  if (!resetArmed) return false;
  if (M5.BtnA.wasPressed()) {
    face::setStatusText("kasuję...");
    settings::factoryReset();
    delay(300);
    ESP.restart();
  }
  if (M5.BtnB.wasClicked() || millis() - resetArmedAt > RESET_CONFIRM_MS) {
    resetArmed = false;
    setMode(Mode::Idle);
  }
  return true;  // while asking, the buttons mean only yes or no
}

static void showPairCard() {
  const String code = pairing::code();
  Card c;
  c.title = "Parowanie";
  c.lines[c.count++] = String("Kod  ") + code.substring(0, 3) + " " + code.substring(3);
  c.lines[c.count++] = "Na przekaźniku wpisz:";
  c.lines[c.count++] = String("bibo-approve ") + code;
  c.lines[c.count++] = "potem przedni przycisk.";
  c.lines[c.count++] = "Boczny przycisk: anuluj";
  face::clearReply();
  showCard(c);
}

// Only after bibo-approve said "Approved" (the relay computed the same code) does the owner press the
// front button, and only then does the Stick keep the key: that protects the Stick from a fake relay.
static bool handlePairingButtons() {
  if (!pairing::showingCode()) return false;
  if ((screenOff || dimmed) && (M5.BtnA.wasPressed() || M5.BtnB.wasPressed())) {
    wake();  // just wake the screen: the owner hasn't seen the code yet
    return true;
  }
  if (M5.BtnA.wasPressed() && pairing::codeAgeMs() >= CONFIRM_MIN_MS) {
    pairCardShown = false;
    if (pairing::confirm()) {
      pairedAt = millis();
      onRelayChanged();
    }
    setMode(Mode::Offline);
  } else if (M5.BtnB.wasClicked()) {
    pairing::cancel();
    pairCardShown = false;
    pairRetryAt = millis() + PAIR_RETRY_MS;
    face::setStatusText("parowanie odwołane");
    setMode(Mode::Offline);
  }
  return true;
}

static void handleButtons() {
  if (handleFactoryReset()) return;
  if (handlePairingButtons()) return;
  // With the screen off, the side button only wakes Bibo (so it doesn't also scroll or open status).
  if (screenOff && M5.BtnB.wasPressed()) {
    wake();
    return;
  }
  if (M5.BtnA.wasPressed() || M5.BtnB.wasPressed()) wake();

  // Front: push to talk (also barges in while Bibo is talking).
  if (M5.BtnA.wasPressed() && wsConnected && mode != Mode::Listening) {
    beginTurn();
    audio::startMic();
    sendType("ptt_start");
    setMode(Mode::Listening);
  }
  if (M5.BtnA.wasReleased() && mode == Mode::Listening) {
    audio::stopMic(sendMic);
    if (earlyTalk) {
      earlyTalkEnded = true;  // sent as soon as the relay connects
    } else {
      sendType("ptt_end");
    }
    setMode(Mode::Thinking);
    face::setExpr(Expr::Sending);  // "do roboty!" przez chwile, potem samo przechodzi w myslenie
  }

  // Side: click = scroll, hold = hush while talking, otherwise status.
  if (M5.BtnB.wasHold()) {
    if (mode == Mode::Reply && !audio::playbackIdle()) {
      audio::clearPlayback();
      voice::dropQueued();
      hushed = true;
    } else if (mode != Mode::Listening) {
      showStatus();
    }
  } else if (M5.BtnB.wasClicked()) {
    if (mode == Mode::Reply) {
      face::scrollReply();
      lastReplyActivity = millis();
    } else if (mode == Mode::Idle && face::hasReply()) {
      setMode(Mode::Reply);  // bring back the last answer
    }
  }
}

// ---------------------------------------------------------------------------

void setup() {
  auto cfg = M5.config();
  cfg.fallback_board = m5::board_t::board_M5StickS3;
  M5.begin(cfg);
  Serial.begin(115200);

  M5.Power.setExtOutput(false);  // 5V boost for Grove/Hat/IR: unused, and it was left running
  M5.Imu.sleep();                // not used yet

#ifdef BIBO_TELEMETRY
  wakeMv = M5.Power.getBatteryVoltage();
#endif
  bool wokeToTalk = false;
  if (esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_EXT1) {
    wokeFromSleep = true;
    wokeToTalk = esp_sleep_get_ext1_wakeup_status() & (1ULL << PIN_BTN_A);
    untouchedTimerWakes = 0;
  } else if (esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_TIMER) {
    wokeFromSleep = wokeByTimer = true;
    if (untouchedTimerWakes < 255) untouchedTimerWakes++;
  }

  settings::begin();
  pairedAt = millis();  // a paired key not yet accepted gets the full approval wait from boot
  provision::begin(FW_VERSION, {onWifiChanged, onRelayChanged});
  tvlink::begin(tvSendBin, tvSendTxt);
  startWifi();
  face::begin();
  if (!wokeFromSleep) face::playIntro();  // powitanie tylko po wlaczeniu, nie po kazdej drzemce
  backlight(BRIGHTNESS_AWAKE);
  if (!audio::begin()) log_e("PSRAM allocation failed: check board_build.arduino.memory_type");
  if (!voice::begin()) log_e("Opus codec init failed");
  face::setBattery(M5.Power.getBatteryLevel(), audio::onUsbPower(), audio::batteryCharging());
  lastInteraction = millis();

  M5.update();
  if (wokeToTalk && M5.BtnA.isPressed()) {
    startEarlyTalk();
  } else {
    face::setStatusText(!settings::hasWifi() ? String("ustaw mnie: ") + settings::deviceName()
                        : wokeFromSleep       ? String("budzę się...")
                                              : String("łączę się z siecią..."));
    setMode(Mode::Offline);
  }
}

// Parowanie: kod na ekranie, dopoki wlasciciel nie zareaguje, i odstep przed kolejna proba.
static void pollPairing() {
  pairing::poll();
  if (pairing::showingCode()) {
    if (!pairCardShown) {
      wake();  // the screen may have gone dark while the exchange ran
      showPairCard();
      pairCardShown = true;
    }
    lastReplyActivity = millis();  // keep the code on screen until the owner acts (or it expires)
  } else if (pairCardShown) {      // expired
    pairCardShown = false;
    setMode(Mode::Offline);
  }
  static bool pairFailedBefore = false;
  if (pairing::failed() && !pairFailedBefore) {
    pairRetryAt = millis() + PAIR_RETRY_MS;
    face::setStatusText(String("parowanie: ") + pairing::error());
    if (usedDiscovered) rediscover = true;
  }
  pairFailedBefore = pairing::failed();
}

// Jeden krok kazdego trybu. Wydzielone z loop(), bo razem mialo ponad sto linii i trzydziesci
// rozgalezien - nie dalo sie przeczytac, co w ktorym stanie sie dzieje.

static void runListening() {
  audio::pollMic(sendMic);
  face::setLevel(audio::level());
}

static void runThinking(uint32_t now) {
  if (earlyTalk) return;  // still waiting for the relay; abandonEarlyTalk() handles the timeout
  if (turnComplete && now - turnCompleteAt > EMPTY_TURN_GRACE_MS) {
    setMode(Mode::Idle);  // nothing came back
  } else if (now - modeSince > THINKING_TIMEOUT_MS) {
    Card c;
    c.title = "Brak odpowiedzi";
    c.lines[c.count++] = "Przekaźnik zamilkł.";
    c.lines[c.count++] = "Spróbować jeszcze raz?";
    showCard(c);
  }
}

static void runReply(uint32_t now) {
  for (int i = 0; i < DECODE_PER_LOOP && audio::bufferedMs() < DECODE_AHEAD_MS; i++) {
    if (!voice::decodeNext(playPcm)) break;
  }
  audio::pollSpeaker(turnComplete && !voice::pending());
  const bool speaking = !audio::playbackIdle() || voice::pending();
  face::setSpeaking(speaking);
  face::setLevel(audio::level());
  if (speaking) {
    lastReplyActivity = now;
    wasSpeaking = true;
  } else if (wasSpeaking && turnComplete) {
    face::replyFinished();  // only at the real end, not a mid-answer buffer gap
    wasSpeaking = false;
    speakerOffAt = now + SPEAKER_HOLD_MS;
    setBusy(false);
  }
  if (!speaking && now - lastReplyActivity > REPLY_TIMEOUT_MS) {
    setMode(Mode::Idle);
  } else if (now - replyStartedAt > MAX_REPLY_MS && int32_t(lastPressAt - replyStartedAt) < 0) {
    log_w("reply ran %u s with no button press: dropping it", MAX_REPLY_MS / 1000);
    audio::clearPlayback();
    voice::dropQueued();
    replyCooldownUntil = now + REPLY_COOLDOWN_MS;
    setMode(Mode::Idle);
  }
}

void loop() {
  M5.update();
  provision::poll();  // setup over USB: Improv Wi-Fi and bibo-config lines
  pollPairing();
  maintainConnection();
  if (wsStarted) ws.loop();
  if (connectBoost && (wsConnected || millis() - wsBeganAt > CONNECT_BOOST_MS)) {
    connectBoost = false;
    if (!busy) {
      setCpuFrequencyMhz(CPU_MHZ_IDLE);
      WiFi.setSleep(WIFI_PS_MAX_MODEM);
    }
  }
  pollOta();
  tvlink::poll();  // bajty z telewizora i kolejny pakiet budzika
  if (ota::active()) { face::render(); delay(1); return; }  // nic innego sie teraz nie liczy
  handleButtons();

  uint32_t now = millis();
  if (speakerOffAt && int32_t(now - speakerOffAt) >= 0) {
    speakerOffAt = 0;
    audio::powerDown();
  }
  if (earlyTalk && now - earlyTalkSince > EARLY_TALK_MAX_MS) abandonEarlyTalk();

  switch (mode) {
    case Mode::Listening: runListening(); break;
    case Mode::Thinking:  runThinking(now); break;
    case Mode::Reply:     runReply(now); break;
    default:              face::setLevel(0); break;
  }

  if (now - lastBatteryRead > 5000) {  // wpiecie kabla widac po kilku sekundach
    lastBatteryRead = now;
    face::setBattery(M5.Power.getBatteryLevel(), audio::onUsbPower(), audio::batteryCharging());
    if (mode != Mode::Listening) audio::updateVolume();  // follows USB plug/unplug
  }
  powerSave(now);
#ifdef BIBO_TELEMETRY
  loopCount++;
  if (!screenOff) {
    const uint32_t t0 = micros();
    face::render();
    renderBusyUs += micros() - t0;
  }
  if (wsConnected && now - lastPowerReport >= POWER_REPORT_MS) sendPowerReport(now);
#else
  if (!screenOff) face::render();
#endif

  // Let FreeRTOS idle the CPU instead of spinning. Listening already blocks in the mic read; the
  // speaker has 150 ms of queued audio, so a few ms here never starves it.
  if (mode != Mode::Listening) delay(busy ? 2 : 10);
}
