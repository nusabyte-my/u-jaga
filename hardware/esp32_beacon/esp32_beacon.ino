// U-Jaga! ESP32 beacon (docs/LED_ALERT_WORKFLOW.md).
//
// STATUS: NOT COMPILED, NOT FLASHED, NOT TESTED ON HARDWARE. It was only reviewed by reading it.
// Expect to fix small build errors on first compile. Board: any ESP32 dev kit (Arduino-ESP32 core 2.x or 3.x).
// Library: Adafruit NeoPixel. Nothing else to install.
//
// What it does: polls the READ-ONLY beacon listener (GET /api/beacon, default port 8766) every 500 ms and shows the
// colour and pattern the server asks for on a WS2812 strip or ring. A buzzer is optional.
//
// FAIL-SAFE: if no valid command has arrived within ttl_ms (default 3000), the light shows NO LINK (white and
// violet, slow alternate, no buzzer). It never keeps showing green when the server, the laptop or the Wi-Fi is gone.
// Before the first valid command it also shows NO LINK.
//
// A visual aid for a room. Not a safety-rated warning device. Do not use it to control traffic, barriers or mains.
// Do not commit real Wi-Fi credentials: the two values below are placeholders.

#include <WiFi.h>
#include <Adafruit_NeoPixel.h>
#include <math.h>
#include <string.h>

// ---------------------------------------------------------------- settings you edit
static const char*    WIFI_SSID   = "YOUR_WIFI";        // placeholder. Use your own hotspot.
static const char*    WIFI_PASS   = "YOUR_PASSWORD";    // placeholder. Never commit the real one.
static const char*    BEACON_HOST = "192.168.1.50";     // the laptop's LAN IP (an IP, not a name). Placeholder.
static const uint16_t BEACON_PORT = 8766;               // run.py --beacon-port
static const char*    BEACON_PATH = "/api/beacon";

#define LED_PIN        5       // data pin, through about 330 ohm to the strip
#define LED_COUNT      12      // 12-pixel ring is fine from USB; a long strip needs its own 5 V supply
#define BUZZER_PIN     4       // optional ACTIVE buzzer (drives HIGH = on). Set to -1 if there is none.
#define MAX_BRIGHTNESS 160     // hard cap, 0..255. A 12-pixel ring at 160 draws roughly 0.5 A worst case (estimate).
#define DEBUG_SERIAL   0       // 1 prints one line per poll result at 115200 baud. Off by default.

// ---------------------------------------------------------------- constants
#define POLL_INTERVAL_MS   500
#define CONNECT_TIMEOUT_MS 800
#define READ_DEADLINE_MS   800
#define TTL_DEFAULT_MS     3000
#define TTL_MIN_MS         1000
#define TTL_MAX_MS         10000
#define WIFI_RETRY_MS      10000
#define RAW_CAP            1536    // status line + headers + JSON body

#if DEBUG_SERIAL
  #define DBG(...) Serial.printf(__VA_ARGS__)
#else
  #define DBG(...) ((void)0)
#endif

enum Pattern : uint8_t { P_STEADY, P_PULSE, P_DOUBLE, P_FLASH, P_ALTERNATE, P_CHASE, P_BLINK3 };
enum Buzz : uint8_t { B_OFF, B_SHORT, B_EVERY_10S, B_EVERY_2S };

struct Command {
  uint32_t seq;
  uint16_t ttl;
  uint8_t  pattern;
  uint8_t  buzzer;
  uint8_t  r, g, b;
  uint8_t  brightness;
};

Adafruit_NeoPixel strip(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);

// Shared between the poll task (core 0) and loop() (core 1). Always touched inside the critical section.
static portMUX_TYPE g_mux = portMUX_INITIALIZER_UNLOCKED;
static Command  g_cmd = {0, TTL_DEFAULT_MS, P_STEADY, B_OFF, 0, 0, 0, 1};
static bool     g_have = false;
static uint32_t g_lastOkMs = 0;

// Used only by loop()
static uint32_t g_seqSeen = 0;
static uint8_t  g_patternSeen = 255;
static bool     g_wasAlive = false;
static uint32_t g_patternStart = 0;
static bool     g_oneShot = false;
static uint32_t g_lastBeepAt = 0;
static uint32_t g_buzzOffAt = 0;
static bool     g_buzzOn = false;
static uint32_t g_lastWifiTry = 0;

// ---------------------------------------------------------------- tiny JSON field readers (no heap)
// The server sends compact JSON with fixed keys. Text never contains a double quote, so a key in quotes cannot
// appear inside a value.
static const char* valueOf(const char* body, const char* key) {
  char needle[24];
  snprintf(needle, sizeof(needle), "\"%s\"", key);
  const char* p = strstr(body, needle);
  if (!p) return nullptr;
  p += strlen(needle);
  while (*p == ' ') p++;
  if (*p != ':') return nullptr;
  p++;
  while (*p == ' ') p++;
  return p;
}

static bool intOf(const char* body, const char* key, long& out) {
  const char* p = valueOf(body, key);
  if (!p) return false;
  char* end = nullptr;
  long v = strtol(p, &end, 10);
  if (end == p) return false;
  out = v;
  return true;
}

static bool strOf(const char* body, const char* key, char* out, size_t cap) {
  const char* p = valueOf(body, key);
  if (!p || *p != '"') return false;
  p++;
  size_t i = 0;
  while (*p && *p != '"' && i + 1 < cap) out[i++] = *p++;
  if (*p != '"') return false;
  out[i] = 0;
  return true;
}

static bool rgbOf(const char* body, uint8_t& r, uint8_t& g, uint8_t& b) {
  const char* p = valueOf(body, "color");
  if (!p || *p != '[') return false;
  p++;
  long v[3];
  for (int i = 0; i < 3; i++) {
    char* end = nullptr;
    v[i] = strtol(p, &end, 10);
    if (end == p || v[i] < 0 || v[i] > 255) return false;
    p = end;
    while (*p == ' ') p++;
    if (i < 2) {
      if (*p != ',') return false;
      p++;
    }
  }
  r = (uint8_t)v[0]; g = (uint8_t)v[1]; b = (uint8_t)v[2];
  return true;
}

static uint32_t fnv1a(const char* s) {
  uint32_t h = 2166136261u;
  while (*s) { h ^= (uint8_t)*s++; h *= 16777619u; }
  return h;
}

// Returns true only for a complete, valid command. Anything else must not refresh the link timer.
static bool parseCommand(const char* body, Command& out) {
  long seq, bright, ttl;
  char pat[24], buz[24];
  if (!intOf(body, "seq", seq) || seq < 0) return false;
  if (!intOf(body, "brightness", bright) || bright < 1 || bright > 255) return false;
  if (!strOf(body, "pattern", pat, sizeof(pat)) || !strOf(body, "buzzer", buz, sizeof(buz))) return false;
  if (!rgbOf(body, out.r, out.g, out.b)) return false;
  if (!intOf(body, "ttl_ms", ttl) || ttl <= 0) ttl = TTL_DEFAULT_MS;
  if (ttl < TTL_MIN_MS) ttl = TTL_MIN_MS;
  if (ttl > TTL_MAX_MS) ttl = TTL_MAX_MS;

  if      (!strcmp(pat, "steady"))             out.pattern = P_STEADY;
  else if (!strcmp(pat, "pulse_slow"))         out.pattern = P_PULSE;
  else if (!strcmp(pat, "blink_double"))       out.pattern = P_DOUBLE;
  else if (!strcmp(pat, "flash_fast"))         out.pattern = P_FLASH;
  else if (!strcmp(pat, "alternate"))          out.pattern = P_ALTERNATE;
  else if (!strcmp(pat, "chase"))              out.pattern = P_CHASE;
  else if (!strcmp(pat, "blink3_then_steady")) out.pattern = P_BLINK3;
  else return false;                                   // unknown pattern: not a valid command

  if      (!strcmp(buz, "off"))            out.buzzer = B_OFF;
  else if (!strcmp(buz, "beep_short"))     out.buzzer = B_SHORT;
  else if (!strcmp(buz, "beep_every_10s")) out.buzzer = B_EVERY_10S;
  else if (!strcmp(buz, "beep_every_2s"))  out.buzzer = B_EVERY_2S;
  else return false;

  out.seq = (uint32_t)seq;
  out.brightness = (uint8_t)bright;
  out.ttl = (uint16_t)ttl;
  return true;
}

// ---------------------------------------------------------------- polling (runs in its own task, so a slow or dead
// server never freezes the light)
static char g_raw[RAW_CAP];   // only the poll task uses this

static bool fetchRaw() {
  WiFiClient client;
  if (!client.connect(BEACON_HOST, BEACON_PORT, CONNECT_TIMEOUT_MS)) return false;
  client.print("GET ");
  client.print(BEACON_PATH);
  client.print(" HTTP/1.0\r\nHost: ");
  client.print(BEACON_HOST);
  client.print(':');
  client.print(BEACON_PORT);
  client.print("\r\nConnection: close\r\nUser-Agent: ujaga-beacon\r\n\r\n");
  size_t n = 0;
  uint32_t deadline = millis() + READ_DEADLINE_MS;
  while ((int32_t)(deadline - millis()) > 0 && n < RAW_CAP - 1) {
    int avail = client.available();
    if (avail > 0) {
      size_t room = RAW_CAP - 1 - n;
      int got = client.read((uint8_t*)(g_raw + n), (size_t)avail < room ? (size_t)avail : room);
      if (got > 0) n += (size_t)got;
    } else if (!client.connected()) {
      break;                                           // server closed: the response is complete
    } else {
      vTaskDelay(1);
    }
  }
  client.stop();
  g_raw[n] = 0;
  return n > 12;
}

static void pollOnce() {
  static uint32_t lastHash = 0;
  if (WiFi.status() != WL_CONNECTED) return;
  if (!fetchRaw()) { DBG("poll: no answer\n"); return; }
  if (strncmp(g_raw, "HTTP/1.", 7) != 0 || strncmp(g_raw + 9, "200", 3) != 0) { DBG("poll: bad status\n"); return; }
  const char* body = strstr(g_raw, "\r\n\r\n");
  if (!body) return;
  body += 4;
  uint32_t h = fnv1a(body);
  if (h == lastHash) { DBG("poll: identical body, ignored\n"); return; }   // a replayed or cached answer proves nothing
  Command c;
  if (!parseCommand(body, c)) { DBG("poll: invalid command\n"); return; }
  lastHash = h;
  portENTER_CRITICAL(&g_mux);
  g_cmd = c;
  g_have = true;
  g_lastOkMs = millis();
  portEXIT_CRITICAL(&g_mux);
  DBG("poll: seq %lu pattern %u\n", (unsigned long)c.seq, (unsigned)c.pattern);
}

static void pollTask(void*) {
  for (;;) {
    pollOnce();
    vTaskDelay(pdMS_TO_TICKS(POLL_INTERVAL_MS));
  }
}

// ---------------------------------------------------------------- drawing
static uint8_t scaled(uint8_t v, uint16_t level) { return (uint8_t)(((uint16_t)v * level) / 255); }

// level is 0..255 of the command's brightness; the cap is applied here so nothing can exceed MAX_BRIGHTNESS.
static void fillAll(uint8_t r, uint8_t g, uint8_t b, uint16_t level) {
  uint16_t capped = (uint16_t)(((uint32_t)level * MAX_BRIGHTNESS) / 255);
  uint32_t col = strip.Color(scaled(r, capped), scaled(g, capped), scaled(b, capped));
  for (int i = 0; i < LED_COUNT; i++) strip.setPixelColor(i, col);
  strip.show();
}

static void drawNoLink(uint32_t now) {
  if ((now / 1000) % 2 == 0) fillAll(255, 255, 255, 150);   // 0.5 Hz: one second white
  else                       fillAll(120, 0, 200, 150);     // one second violet
}

static void drawCommand(const Command& c, uint32_t t) {   // t = ms since this pattern started
  switch (c.pattern) {
    case P_PULSE: {
      float k = (sinf(2.0f * PI * (float)t / 1000.0f - PI / 2.0f) + 1.0f) / 2.0f;
      fillAll(c.r, c.g, c.b, (uint16_t)((float)c.brightness * (0.15f + 0.85f * k)));
      break;
    }
    case P_DOUBLE: {
      uint32_t m = t % 1000;
      if (m < 120 || (m >= 240 && m < 360)) fillAll(c.r, c.g, c.b, c.brightness);
      else fillAll(0, 0, 0, 0);
      break;
    }
    case P_FLASH:
      if ((t / 250) % 2 == 0) fillAll(c.r, c.g, c.b, c.brightness);   // 2 flashes/s, below the 3/s photosensitivity limit
      else fillAll(0, 0, 0, 0);
      break;
    case P_ALTERNATE:
      if ((t / 250) % 2 == 0) fillAll(255, 0, 0, c.brightness);
      else fillAll(255, 170, 0, c.brightness);
      break;
    case P_CHASE: {
      uint16_t capped = (uint16_t)(((uint32_t)c.brightness * MAX_BRIGHTNESS) / 255);
      uint32_t lit = strip.Color(scaled(c.r, capped), scaled(c.g, capped), scaled(c.b, capped));
      uint32_t dim = strip.Color(scaled(c.r, capped / 8), scaled(c.g, capped / 8), scaled(c.b, capped / 8));
      uint32_t at = (t / 80) % LED_COUNT;
      for (int i = 0; i < LED_COUNT; i++) strip.setPixelColor(i, (uint32_t)i == at ? lit : dim);
      strip.show();
      break;
    }
    case P_BLINK3:                                   // three bright blinks, then steady
      if (t < 1200) {
        if ((t / 200) % 2 == 0) fillAll(c.r, c.g, c.b, 255);
        else fillAll(0, 0, 0, 0);
      } else {
        fillAll(c.r, c.g, c.b, c.brightness);
      }
      break;
    default:
      fillAll(c.r, c.g, c.b, c.brightness);
      break;
  }
}

// ---------------------------------------------------------------- buzzer (never blocks)
static void buzzStart(uint32_t now, uint16_t ms) {
  if (BUZZER_PIN < 0) return;
  digitalWrite(BUZZER_PIN, HIGH);
  g_buzzOn = true;
  g_buzzOffAt = now + ms;
}

static void buzzService(bool alive, const Command& c, uint32_t now) {
  if (BUZZER_PIN < 0) return;
  if (g_buzzOn && (int32_t)(now - g_buzzOffAt) >= 0) {
    digitalWrite(BUZZER_PIN, LOW);
    g_buzzOn = false;
  }
  if (!alive) {                                      // NO LINK is silent
    g_oneShot = false;
    if (g_buzzOn) { digitalWrite(BUZZER_PIN, LOW); g_buzzOn = false; }
    return;
  }
  if (c.buzzer == B_SHORT) {
    if (g_oneShot) { g_oneShot = false; buzzStart(now, 150); }
    return;
  }
  uint32_t gap = (c.buzzer == B_EVERY_2S) ? 2000u : (c.buzzer == B_EVERY_10S ? 10000u : 0u);
  if (gap && (uint32_t)(now - g_lastBeepAt) >= gap) {
    g_lastBeepAt = now;
    buzzStart(now, c.buzzer == B_EVERY_2S ? 120 : 200);
  }
}

// ---------------------------------------------------------------- Wi-Fi
static void wifiService(uint32_t now) {
  if (WiFi.status() == WL_CONNECTED) return;
  if ((uint32_t)(now - g_lastWifiTry) < WIFI_RETRY_MS) return;
  g_lastWifiTry = now;
  DBG("wifi: reconnecting\n");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASS);
}

// ---------------------------------------------------------------- Arduino entry points
void setup() {
#if DEBUG_SERIAL
  Serial.begin(115200);
#endif
  if (BUZZER_PIN >= 0) {
    pinMode(BUZZER_PIN, OUTPUT);
    digitalWrite(BUZZER_PIN, LOW);
  }
  strip.begin();
  strip.clear();
  strip.show();
  WiFi.mode(WIFI_STA);
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  g_lastWifiTry = millis();
  xTaskCreatePinnedToCore(pollTask, "ujaga_poll", 6144, nullptr, 1, nullptr, 0);
}

void loop() {
  uint32_t now = millis();
  wifiService(now);

  Command c;
  bool have;
  uint32_t lastOk;
  portENTER_CRITICAL(&g_mux);
  c = g_cmd;
  have = g_have;
  lastOk = g_lastOkMs;
  portEXIT_CRITICAL(&g_mux);

  bool alive = have && (uint32_t)(now - lastOk) <= c.ttl;   // fail-safe: no valid command in ttl means NO LINK

  if (alive && (!g_wasAlive || c.seq != g_seqSeen || c.pattern != g_patternSeen)) {
    g_patternStart = now;                            // restart the pattern clock on a new command or after a gap
    if (!g_wasAlive || c.seq != g_seqSeen) {
      g_oneShot = (c.buzzer == B_SHORT);
      uint32_t gap = (c.buzzer == B_EVERY_2S) ? 2000u : (c.buzzer == B_EVERY_10S ? 10000u : 0u);
      g_lastBeepAt = now - gap;                      // periodic beep sounds right away, then every gap
    }
    g_seqSeen = c.seq;
    g_patternSeen = c.pattern;
  }
  g_wasAlive = alive;

  if (alive) drawCommand(c, now - g_patternStart);
  else       drawNoLink(now);
  buzzService(alive, c, now);
  delay(20);
}
