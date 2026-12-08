# Auto alert and LED signal workflow

Wed 9 Dec, 00:30. Design for the alert channel that drives a physical light. Nothing here is built or tested on hardware yet. The firmware sketch is unverified.

## What it is
When the engine changes state, a **beacon** changes colour and pattern on its own, with no one clicking anything: a stack light or LED strip at the guard post, a phone or tablet in full-screen on the wall, or the on-screen beacon in the console. It is a signal for the room, not a replacement for the operator console. Humans still confirm, approve and dispatch.

Three beacons, one source of truth:
| Beacon | Hardware | Use |
|---|---|---|
| **Virtual** (`/beacon`) | Any phone, tablet or laptop in full-screen | Zero-hardware demo. Also the fallback if the LED fails |
| **ESP32 + LED** | ESP32 dev board, WS2812 (NeoPixel) strip or ring, optional buzzer | The physical light for the demo table and for a pilot |
| **Console beacon** | A strip in the operator console header | Shows exactly what the physical light shows |

## Workflow
```
 engine state change
        |
        v
 [Alert router]  decides severity, pattern, escalation, dedupe   (policy table in docs/AGENTS_DESIGN.md)
        |
        |-- GET /api/beacon  (read-only, own port, safe on a LAN) ---> ESP32 polls every 500 ms ---> LED + buzzer
        |-- /beacon page (SSE or poll) -----------------------------> phone / tablet full screen
        |-- console header strip -----------------------------------> operator
        '-- optional webhook POST (off by default) ------------------> any chat tool or relay
```
**Pull, not push.** The light polls the server. The light needs no open port, there is no pairing, and a dead link is detectable: if the light stops getting answers it knows and shows it.

### Fail-safe rule (the important one)
**The light must never show green or "normal" when it has not heard from the server recently.** If polls fail for more than 3 seconds, the beacon switches itself to NO LINK (white and violet slow alternate, no buzzer) until it hears again. This mirrors the console's rule that a stale feed is never NORMAL. A beacon that stays green after the server dies is worse than no beacon.

## State to signal table
Colour is never the only signal: each state also has its own flash rate, so the light works for colour-blind viewers and at a distance.
| Engine state | Colour | Pattern | Buzzer | Meaning for the room |
|---|---|---|---|---|
| NORMAL | Green | Steady, dim | Off | All clear |
| WATCH | Amber | Slow pulse (1 Hz fade) | Off | Something is being watched, no action needed |
| UNVERIFIED (stale feed) | Amber | Fast double blink | Off | Cannot confirm the lane is clear |
| FEED LOST | Red and amber | Alternate, 2 Hz | Short beep every 10 s | Do not trust the screen |
| INCIDENT (unconfirmed) | Red | Fast flash (2 Hz, under the 3 per second photosensitivity limit) | Off at first | An advisory needs a decision |
| INCIDENT, not handled for 60 s | Red | Fast flash plus full brightness | Beep every 2 s | Escalated: someone must act |
| RESPONSE | Cyan | Chase or slow flash (1 Hz) | Off | Marshals are on the way |
| CLEARED | Green | Three bright blinks, then steady | One short beep | Lane reopened |
| NO LINK (beacon only) | White and violet | Slow alternate (0.5 Hz) | Off | The light cannot reach the server |

All timings and the 60 s escalation are assumptions in a policy table that the Alert router reads. Make them editable.

## Alert router responsibilities
1. Map engine state, feed health and operator actions to a **beacon command** (below).
2. **Deduplicate:** one command per state change; repeated snapshots do not retrigger.
3. **Escalate:** an unacknowledged INCIDENT escalates after `escalate_after_s` (60). Acknowledgement is the operator confirming or dismissing in the console.
4. **Flap guard:** if the state changes more than 3 times in 30 s, show one steady "unstable" pattern (amber fast double blink) instead of strobing.
5. **Test mode:** a `POST /api/beacon/test {state}` (loopback only, operator console button) forces a pattern for 5 s so the physical light can be checked before the demo.
6. **Log:** every command is recorded with a timestamp for the audit trail.

## The beacon command (the contract between server and light)
`GET /api/beacon` on a dedicated, read-only listener. No authentication is possible on a plain LED, so the listener serves **only this route and the `/beacon` page** and cannot change anything.
```json
{
  "seq": 42,
  "state": "INCIDENT",
  "severity": "high",
  "pattern": "flash_fast",
  "color": [255, 0, 0],
  "brightness": 255,
  "buzzer": "off",
  "escalated": false,
  "text": "Access lane blocked 24 s, 6 queued",
  "server_time": 1765200000.12,
  "ttl_ms": 3000
}
```
- `pattern` is one of `steady`, `pulse_slow`, `blink_double`, `flash_fast`, `alternate`, `chase`, `blink3_then_steady`.
- `buzzer` is `off`, `beep_short`, `beep_every_10s`, `beep_every_2s`.
- `ttl_ms`: how long the light may keep showing this command without hearing again. After that it must go to NO LINK.
- `seq` increases on every change so a light can ignore duplicates.
- Never put names, plates or coordinates of people in `text`. It is short, plain and safe to show on a wall.

## Server pieces to build
| Piece | Where | Notes |
|---|---|---|
| Alert router with the policy table, dedupe, escalation and flap guard | `ujaga/alerts.py` | Reads engine snapshots from a background thread, so it does not edit `engine.py` |
| Read-only beacon listener on its own port | `ujaga/beacon_server.py` | `--beacon-port 8766 --beacon-host 0.0.0.0` (opt-in). Serves only `GET /api/beacon`, `GET /beacon` and the beacon page assets. The main API stays on loopback |
| Optional webhook channel | `ujaga/alerts.py` | Off by default. Fixed URL from an environment variable, short timeout, no retries storm, one failure warning |
| Beacon page | `web/beacon.html` (+ small js) | Full-screen colour and pattern, big text, no controls, polls `/api/beacon`, shows NO LINK on failure, wake-lock where supported |
| Console strip and Test button | `web/` | Shows the current command and the policy table |
| ESP32 firmware | `hardware/esp32_beacon/esp32_beacon.ino` | Below. Unverified |

## ESP32 firmware (sketch, unverified on hardware)
Board: any ESP32 dev kit. Library: Adafruit NeoPixel. The sketch polls the beacon URL, parses a few fields without a JSON library, and falls back to NO LINK after the TTL.
```cpp
#include <WiFi.h>
#include <HTTPClient.h>
#include <Adafruit_NeoPixel.h>

const char* WIFI_SSID = "YOUR_WIFI";          // use your own hotspot; do not commit real credentials
const char* WIFI_PASS = "YOUR_PASSWORD";
const char* BEACON_URL = "http://192.168.1.50:8766/api/beacon";  // laptop IP and beacon port

#define LED_PIN 5
#define LED_COUNT 12
#define BUZZER_PIN 4                           // optional active buzzer, set to -1 if none
Adafruit_NeoPixel strip(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);

String pattern = "no_link";
uint8_t r = 255, g = 255, b = 255, bright = 120;
String buzzer = "off";
unsigned long lastOk = 0;
unsigned long ttl = 3000;

static int findInt(const String& s, const char* key, int def) {
  int i = s.indexOf(String("\"") + key + "\"");
  if (i < 0) return def;
  i = s.indexOf(':', i);
  return i < 0 ? def : s.substring(i + 1).toInt();
}
static String findStr(const String& s, const char* key, const String& def) {
  int i = s.indexOf(String("\"") + key + "\"");
  if (i < 0) return def;
  i = s.indexOf('"', s.indexOf(':', i));
  int j = s.indexOf('"', i + 1);
  return (i < 0 || j < 0) ? def : s.substring(i + 1, j);
}

void fill(uint8_t R, uint8_t G, uint8_t B) {
  for (int k = 0; k < LED_COUNT; k++) strip.setPixelColor(k, strip.Color(R, G, B));
  strip.show();
}

void poll() {
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  http.setTimeout(800);
  http.begin(BEACON_URL);
  if (http.GET() == 200) {
    String body = http.getString();
    pattern = findStr(body, "pattern", "no_link");
    buzzer = findStr(body, "buzzer", "off");
    bright = (uint8_t)constrain(findInt(body, "brightness", 120), 20, 255);
    ttl = (unsigned long)findInt(body, "ttl_ms", 3000);
    // color is "color":[R,G,B]
    int c = body.indexOf("\"color\"");
    if (c >= 0) {
      int a = body.indexOf('[', c);
      r = body.substring(a + 1).toInt();
      int c1 = body.indexOf(',', a);
      g = body.substring(c1 + 1).toInt();
      int c2 = body.indexOf(',', c1 + 1);
      b = body.substring(c2 + 1).toInt();
    }
    lastOk = millis();
  }
  http.end();
}

void render() {
  unsigned long t = millis();
  bool dead = (t - lastOk) > ttl;                 // never show green when the link is dead
  strip.setBrightness(bright);
  if (dead) {                                     // NO LINK: white and violet, slow alternate
    ((t / 1000) % 2) ? fill(255, 255, 255) : fill(120, 0, 200);
    return;
  }
  if (pattern == "steady") fill(r, g, b);
  else if (pattern == "pulse_slow") { float k = (sin(t / 500.0) + 1) / 2; fill(r * k, g * k, b * k); }
  else if (pattern == "blink_double") { int p = t % 1000; (p < 120 || (p > 240 && p < 360)) ? fill(r, g, b) : fill(0, 0, 0); }
  else if (pattern == "flash_fast") { ((t / 250) % 2) ? fill(r, g, b) : fill(0, 0, 0); }
  else if (pattern == "alternate") { ((t / 250) % 2) ? fill(255, 0, 0) : fill(255, 170, 0); }
  else if (pattern == "chase") { strip.clear(); strip.setPixelColor((t / 80) % LED_COUNT, strip.Color(r, g, b)); strip.show(); }
  else fill(r, g, b);
}

void beep() {
  if (BUZZER_PIN < 0) return;
  static unsigned long last = 0;
  unsigned long gap = buzzer == "beep_every_2s" ? 2000 : buzzer == "beep_every_10s" ? 10000 : 0;
  if (buzzer == "beep_short" && millis() - last > 5000) gap = 1;
  if (gap && millis() - last > gap) { digitalWrite(BUZZER_PIN, HIGH); delay(80); digitalWrite(BUZZER_PIN, LOW); last = millis(); }
}

void setup() {
  if (BUZZER_PIN >= 0) pinMode(BUZZER_PIN, OUTPUT);
  strip.begin(); strip.setBrightness(120); strip.show();
  WiFi.begin(WIFI_SSID, WIFI_PASS);
}

void loop() {
  static unsigned long nextPoll = 0;
  if (millis() >= nextPoll) { poll(); nextPoll = millis() + 500; }
  render();
  beep();
  delay(10);
}
```
**Wiring and safety notes:**
- WS2812 data from a GPIO through a roughly 330 ohm resistor, 5 V supply sized for the strip (a 12-pixel ring is fine from USB, a long strip is not), common ground with the ESP32, and a large capacitor across the strip's supply. Typical guidance for these strips, not verified for your parts.
- A strip at full white can draw a lot of current. The sketch caps brightness. Do not power long strips from the board's pin.
- **This is a visual aid, not a safety-rated warning device.** Do not use it to control traffic, barriers or anything mains-powered. If you add a relay for a stack light, use a module rated for it and keep mains wiring to someone qualified.
- Do not commit Wi-Fi passwords. The beacon URL uses a LAN IP, so the beacon listener must be reachable only on a network you trust.

## Why a separate read-only port
The main server must stay loopback-only: it can upload files, start processes and drive incident actions. An LED cannot authenticate, so it gets its own listener that can only read one small JSON document and one page. Even if someone on the hotspot hits it, they can only see the current state, not change it.

## Build plan
| Step | Work | Verify |
|---|---|---|
| 1 | `alerts.py` router with the table, dedupe, escalation, flap guard; unit tests with a fake clock | Tests for every state and every transition |
| 2 | `beacon_server.py` read-only listener; `--beacon-port` and `--beacon-host` flags | Test that POST and any other path are 404 or 405, and the main API is not reachable on that port |
| 3 | `web/beacon.html` full-screen page and the console strip with a Test button | Screenshots at several sizes; NO LINK when the server is stopped |
| 4 | `hardware/esp32_beacon/esp32_beacon.ino` | Compile and flash on real hardware. We cannot do this in the sandbox |
| 5 | Demo checklist: light on the table, laptop on a phone hotspot, run S2, watch it go amber, red, cyan, green. Pull the Wi-Fi: the light goes NO LINK | Rehearse twice |

## Honest limits
- No hardware has been tested. The sketch has not been compiled.
- Latency from state change to light is at most one poll (500 ms) plus Wi-Fi, so "instant" is wrong. Measure it before quoting a number.
- A LED shows state, not evidence. The operator console remains the place to decide.
- Alerting a room is not alerting an ambulance. Do not imply it.
