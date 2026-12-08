# Footage brief: 3 test clips for U-Jaga!

For the teammate finding or filming video. Goal: three short clips from a **fixed camera** that let us test the real video path on real traffic. Deadline: tonight (Tue 8 Dec) if possible, latest Wed 9 Dec before 11:00 so we can test and bring results to mentoring.

**Best option: film them yourself.** Own footage has no licence risk and you control the scene. Search only if filming is not possible.

## The 3 clips
| # | File name | Scenario it tests | What the camera must see | Length |
|---|---|---|---|---|
| A | `A_flow_redlight.mp4` | S1 normal flow and S3 red-light pause | A signalised junction or crossing approach. Vehicles flow, stop at red, queue, clear on green. At least **2 full signal cycles** | 2 to 3 min |
| B | `B_stalled.mp4` | S2 stalled vehicle (the main demo) | One vehicle **stationary in a lane for at least 45 seconds** (hazard lights on is ideal), other vehicles slow, queue behind it or pass around it. Stall should start about 30 s into the clip | 90 s to 2 min |
| C | `C_dropoff.mp4` | S4 brief drop-off (false-alarm guard) | A vehicle stops 15 to 30 s at an entrance or kerb with hazard lights, people get out, it leaves. Queue stays small | 60 to 90 s |

If you can only get one clip, get **B**. If you can only get two, get B and A.

## Camera rules (these decide whether the clip is usable)
- **Fixed.** Tripod, rail, window ledge or bracket. No hand-held, no pan, no zoom, no auto-follow. A shaking camera breaks the zone and dwell logic.
- **Elevated, looking down at an angle.** A pedestrian bridge, first-floor window, car park deck or balcony, about 4 to 10 m up. Straight-on ground level hides vehicles behind each other.
- **Landscape, 1080p or 720p, 25 to 30 fps, MP4 (H.264).** A phone is fine. Turn off beauty filters, stabilisation that crops, and night mode.
- **Daylight, dry.** Avoid heavy rain, glare straight into the lens, and dusk. Night comes later.
- **See the road surface and its markings.** We calibrate from four points on the ground. Zebra crossing corners, lane arrows and stop lines work well.
- **Keep faces and number plates small.** Do not zoom in on people or plates. We store no plates or faces.

## Notes to write down while filming (5 minutes, saves hours later)
Save as `<clip name>.meta.json` next to each video, or just a text note:
```json
{
  "label": "REAL | STAGED | STOCK",
  "place": "e.g. pedestrian bridge over Jalan X, Kuala Lumpur",
  "camera_height_m": 6,
  "date_time": "2026-12-08 17:30",
  "signal_phases": [[0, "green"], [28, "red"], [58, "green"]],
  "stall_starts_s": 32,
  "ground_rectangle_m": {"across_road": 7.0, "along_road": 12.0},
  "licence_or_permission": "own recording | stock site name and URL | permission from owner"
}
```
- **signal_phases:** note with a stopwatch when the light changes, as seconds from the start of the clip. This feeds the signal-phase guard.
- **ground_rectangle_m:** pick a rectangle on the road surface you can see on screen (for example across the lane and 12 m along it). Measure it with a tape, a measuring wheel, or a known distance such as a standard lane width you are sure of. We map it to our zones.
- If you cannot measure, tell us anyway. We can still run baseline-relative detection, with speeds shown as approximate.

## Staging clip B and C safely (read this)
- **Never stop a vehicle on a public road for the clip.** Use a private car park, a private estate road, or a university or company car park, with the owner's permission, and a spotter watching for other vehicles.
- For clip B, a car with hazard lights on, parked in a through-lane of a quiet private area while 2 or 3 other cars slowly queue or pass, is enough. You do not need a crash.
- No dangerous driving, no wrong-way driving, no pedestrians in the path. If in doubt, use toy cars on a table (see below).
- **Toy-car fallback:** a printed road mat or tape on a table, 5 to 8 toy cars, phone on a stand about 40 cm above, looking down at an angle. Move cars as in each clip. Label it STAGED (toy). It looks small but it tests the pipeline and works as a live demo with the 5G phone.

## If filming is not possible: finding existing footage
Search terms to try:
- "static camera traffic junction red light queue" or "locked off shot traffic intersection"
- "car breakdown hazard lights road traffic static camera"
- "vehicle stopped in lane traffic queue CCTV style"
- "entrance drop-off car stops hazard lights static"

Places to look: stock sites (for example Pexels, Pixabay), Wikimedia Commons, Internet Archive, and YouTube with the Creative Commons filter.

**Licence check is mandatory.** I could not open Pexels's licence page from my build environment (it refused the request), so do not rely on my word for any site. Open the licence on the page you download from, confirm you may use it in a hackathon demo and a public pitch, and write the URL and licence in the `meta.json`. If you cannot confirm it, do not use it.

**Do not use:**
- News clips, crash compilations and "caught on CCTV" videos. They are usually copyrighted, and most show accidents, not stalls.
- Dashcam footage for these three tests. The camera moves, so fixed zones do not work. (Dashcam stays on the roadmap slide.)
- Live public camera streams, unless the operator's terms allow recording and reuse.
- Clips with a close-up of faces or plates.
- Anything watermarked, or with an unclear owner.

Academic datasets exist for traffic accidents, but many are collected from YouTube or news sites, so their licences are unclear and they show crashes, not stalled lanes. Do not use them for the pitch without checking the licence yourself.

## Delivery
1. Put the files in the repo folder `footage/` on your laptop. Video files are git-ignored (`*.mp4`), so they will not be pushed. Share them with the team by direct transfer or a drive link.
2. Send the `meta.json` notes with them (these are small and can be committed).
3. Tell the team which clip is which and whether each is REAL, STAGED or STOCK.

## 2-minute check before sending a clip
- [ ] Camera never moves for the whole clip.
- [ ] You can clearly see the road surface and at least 4 ground points.
- [ ] For B: the vehicle is clearly still for 45 s or more and at least 3 other vehicles are affected or pass it.
- [ ] For A: you saw at least 2 red phases and the queue cleared each time.
- [ ] For C: the stop is under 30 s and the queue stayed small.
- [ ] You wrote the label, place, camera height and the licence or permission.
