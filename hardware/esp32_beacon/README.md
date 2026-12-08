# U-Jaga! ESP32 beacon

A light that shows the engine state to a room. It polls the read-only beacon listener and draws a colour and a pattern on a WS2812 (NeoPixel) strip or ring. An optional buzzer follows the `buzzer` field.

**Status: the sketch has not been compiled, flashed or tested on hardware.** It was reviewed by reading only (braces and parentheses balanced, functions declared before use, only `begin`, `clear`, `Color`, `setPixelColor` and `show` used from NeoPixel, no `String` objects, no `delay()` in the buzzer path; I had no library headers to check against). Expect to fix small build errors on the first compile. The browser page `/beacon` is the zero-hardware fallback and has a tested NO LINK rule (`node web/dev/beacon_test.mjs`).

**A visual aid, not a safety-rated warning device.** It shows state to a room. It does not alert an ambulance, control traffic or barriers, or switch anything on mains.

## Parts
| Part | Notes |
|---|---|
| ESP32 dev board | Any ESP32 dev kit with Wi-Fi. Arduino-ESP32 core 2.x or 3.x |
| WS2812 / NeoPixel ring or strip | 12-pixel ring is the default in the sketch (`LED_COUNT`) |
| 330 ohm resistor | In series with the data line |
| 470 to 1000 uF capacitor, 6.3 V or more | Across the strip's 5 V and GND, close to the strip |
| Active buzzer, 3.3 V logic compatible (optional) | Driven by one GPIO. For a bigger buzzer use a transistor, not the pin directly |
| USB cable and 5 V supply | A ring from a laptop USB port is fine. A long strip needs its own 5 V supply |
| Phone hotspot or a Wi-Fi network you control | The listener has no login, so use a network you trust |

## Wiring
```
ESP32 GPIO5  --[330 ohm]--> strip DIN
ESP32 GND    -------------> strip GND  ---+--- supply GND   (common ground is required)
5 V supply   -------------> strip 5V  ---+--- capacitor across 5V and GND
ESP32 GPIO4  -------------> buzzer +      (buzzer - to GND). Set BUZZER_PIN to -1 if you have none
```
Typical guidance for these strips, not verified for your exact parts. Check the data sheet of what you bought.

## Power budget
- A WS2812 pixel can draw about 60 mA at full white (typical figure). A 12-pixel ring is about 0.7 A at full white.
- The sketch caps output at `MAX_BRIGHTNESS` (160 of 255), about 63 percent, so the ring stays near 0.5 A worst case. This is an estimate, not a measurement. Measure with your supply.
- Do not power a long strip from the ESP32 board pins. Give it its own 5 V supply and tie the grounds together.
- No mains anywhere in this project. If you later add a relay and a stack light, use a rated module and have a qualified person do the mains wiring.

## Set the URL and Wi-Fi
Open `esp32_beacon.ino` and edit the placeholders at the top:
```cpp
static const char*    WIFI_SSID   = "YOUR_WIFI";
static const char*    WIFI_PASS   = "YOUR_PASSWORD";
static const char*    BEACON_HOST = "192.168.1.50";   // the laptop's LAN IP, an IP address, not a name
static const uint16_t BEACON_PORT = 8766;
```
- Never commit real credentials. Keep the edited copy out of git.
- The listener rejects a `Host` header that is not an IP address, `localhost` or `.local`, so use the laptop's IP.
- Install the library in the Arduino IDE: Library Manager, "Adafruit NeoPixel". Select your ESP32 board and flash.
- `DEBUG_SERIAL` is 0. Set it to 1 to see one line per poll at 115200 baud.

## Run the server so the light can reach it
```
python3 run.py --beacon-host 0.0.0.0 --beacon-port 8766
```
`0.0.0.0` makes the read-only listener reachable from other machines on the network. It only serves the beacon JSON and the beacon page, and answers GET only. The main console stays on `127.0.0.1:8765`. Use `--beacon-host 127.0.0.1` (the default) when nothing but this laptop needs it.

## Check it with curl before touching hardware
```
curl -s http://192.168.1.50:8766/api/beacon          # the command the light will read
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://192.168.1.50:8766/api/beacon     # expect 405
curl -s -o /dev/null -w "%{http_code}\n" http://192.168.1.50:8766/api/state               # expect 404
curl -s -o /dev/null -w "%{http_code}\n" -H "Host: evil.example" http://192.168.1.50:8766/api/beacon   # expect 421
```
A good answer looks like:
```json
{"seq":3,"state":"INCIDENT","severity":"high","pattern":"flash_fast","color":[255,0,0],"brightness":200,"buzzer":"off","escalated":false,"text":"Access lane blocked 24 s, 6 queued","server_time":1765200000.12,"ttl_ms":3000}
```
Force a pattern for 5 seconds to check the light (from the laptop only):
```
curl -s -X POST http://127.0.0.1:8765/api/beacon/test -H "Content-Type: application/json" -d '{"state":"INCIDENT"}'
```
Allowed states: `NORMAL WATCH UNVERIFIED UNSTABLE FEED_LOST FEED_LOST_INCIDENT INCIDENT INCIDENT_ESCALATED RESPONSE CLEARED`. `GET /api/beacon/policy` on the main port shows the whole table.

## What the light shows
| Signal | Colour | Pattern | Buzzer |
|---|---|---|---|
| NORMAL | green | steady, dim | off |
| WATCH | amber | slow pulse | off |
| UNVERIFIED, UNSTABLE | amber | double blink | off |
| FEED LOST | red and amber | alternate, 2 Hz | one beep every 10 s |
| INCIDENT | red | fast flash, 2 Hz | off |
| INCIDENT not handled for 60 s | red | fast flash, full brightness | one beep every 2 s |
| RESPONSE | cyan | moving light | off |
| CLEARED | green | three bright blinks, then steady | one short beep |
| NO LINK (the light itself) | white and violet | slow alternate, 0.5 Hz | off |

All of this comes from `sim/alert_policy.json`, which holds assumptions you can edit. The fast flash runs at 2 flashes per second, under the 3 flashes per second that accessibility guidance (WCAG 2.3.1) gives as the limit for people sensitive to flashing. Even so, do not point any flashing light at an audience who did not agree to it, and keep the demo light out of direct view. The browser page has a "Flashing: off" switch and honours `prefers-reduced-motion`; the LED has no such switch, so put it on a switch or unplug it if anyone is uncomfortable.

## Fail-safe
If no valid command arrives within `ttl_ms` (3 s by default, clamped to 1 to 10 s), the light shows NO LINK. That also holds before the first command, and when Wi-Fi drops, the laptop sleeps, or the server stops. A response that is a byte-for-byte repeat of the previous one (a cache or proxy) does not count as a valid command. The sketch reconnects Wi-Fi every 10 s on its own.

## Demo checklist (rehearse twice)
1. Light on the table, laptop on the phone hotspot, ESP32 on the same hotspot. Start `run.py --beacon-host 0.0.0.0`.
2. Power the light. It must show NO LINK (white and violet) until the first answer, then green.
3. `curl` the test endpoint for `INCIDENT_ESCALATED` and `CLEARED`. Confirm flash, beeps and the three blinks.
4. Start scenario S2 from the console. Watch amber, red, then cyan after approve and dispatch, then green after clear.
5. Turn the hotspot off. Within about 3 s the light must go to NO LINK. If it stays green, stop and fix it: that is the one failure that matters.
6. Turn the hotspot back on. It should recover without a reset.
7. Measure latency from a state change to the light with a phone camera and a stopwatch before quoting a number. The bound is one poll (500 ms) plus Wi-Fi.

## Not verified
Compile, flash, LED timing, buzzer, Wi-Fi reconnect, power draw, and every figure in the power section.
