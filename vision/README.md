# U-Jaga! vision (track C)

Turns fixed-camera video into the same `track_update` events the simulator produces, and POSTs them to the server's `/api/ingest`. The detector and the console do not know whether an event came from the simulator or from video.

## What is real and what is stub

| Part | Status here |
|---|---|
| `homography.py` (4-point image to site metres, own 8x8 solver) | Real, pure Python, unit tested |
| `tracking_utils.py` (speed, stationary decision, zones, queue count, id stitching) | Real, pure Python, unit tested |
| `run_video.py` event building, pacing, HTTP posting with retry, `--dry-run`, signal file, `camera_status` | Real, unit tested against a local receiver |
| `evidence.py` ring buffer and recorder logic | Real, tested with fake frames and a fake writer |
| `calibrate.py --no-gui` | Real, tested |
| `stub_source.py` (`--stub`) | SYNTHETIC. Scripted vehicles, no image, no model |
| YOLO + ByteTrack path (`YoloTracker`), `cv2.VideoCapture` reading, JPEG and MP4 writing, calibration GUI | **Written, never executed.** `cv2`, `numpy` and `ultralytics` are not installable in the build sandbox. Expect to fix small things on first run |

Nothing here has been measured on real footage. Do not quote accuracy or latency numbers from the stub.

**Untested on real footage.** The timestamp chooser (`choose_frame_time`), the frame-skipping guard, the clock sync and the id-stitch fix are unit tested with fake clocks, a stdlib receiver and scripted tracks. The `cv2` reading path that feeds them (`CAP_PROP_POS_MSEC` behaviour per backend, whether it reports the current or the next frame), real YOLO output and real variable-frame-rate clips have not been run. The stub has jittered boxes but no missed detections, occlusion or id swaps (except `--stub-id-switch`), so green stub tests say nothing about homography noise or real tracker behaviour. Before a demo, run one real clip with `--dry-run` and read the stationary and speed output.

## Install (real video only; not run in the sandbox)

```
pip install ultralytics opencv-python
```

`--stub` and the tests need only Python 3.11+ and the standard library. Without `--stub`, `run_video.py` checks for `cv2`, `numpy` and `ultralytics` first and exits with code 2 and this install line if any is missing.

## Try it without a camera

```
python3 vision/run_video.py --stub --no-pace --dry-run          # events as JSON lines on stdout
python3 vision/run_video.py --stub --server http://127.0.0.1:8765   # real time, posts to the server
python3 vision/run_video.py --stub --stub-id-switch --no-pace --dry-run   # stalled car changes tracker id at 20 s
python3 -m unittest discover -s vision/tests -v
```

The stub drives one car through and parks a second one in `access_zone` at about 9 s. Four more cars queue behind it in `queue_zone`. After `obstruction_dwell_s` (20 s) a stationary-vehicle evidence trigger is logged. The stub has no pixels, so it writes no JPEG and sends no `frame_ref`.

## Run on real footage

```
python3 vision/run_video.py --video clip.mp4 --calib calib.json --footage-label STAGED \
    --server http://127.0.0.1:8765 --evidence-dir evidence [--signal-file signal.json]
```

- Frames are paced to real time (`--fps 10` by default, frames skipped to match). `--no-pace` runs flat out and is for testing only: event `ts` values then run ahead of the wall clock and the server will see negative input age.
- **Clock sync.** Events are stamped `ts = t0 + seconds into the clip`. When posting, the runner first does one `GET {server}/api/netprobe/ping`, estimates the server's clock offset as `server_ts - (t_send + rtt/2)`, logs the offset and round-trip time, and shifts `t0` by it, so events are in the server's clock. It warns when the offset is above 2 s. If the ping fails it says so and uses this machine's clock (it never aborts). `--no-sync-clock` turns it off. It is skipped for `--dry-run` unless you pass `--sync-clock`, and an explicit `--t0` is never shifted. One ping gives an estimate good to about half the round trip, not NTP-grade accuracy.
- `t0` is the wall clock at start (override with `--t0`). With pacing on, `ts` tracks the wall clock.
- **Catch-up.** If inference is slower than real time, the lag behind the paced schedule is `camera_status.age_ms`. When it passes `--max-lag-s` (default 1.0) the runner reads and discards frames until the lag is under half of that, logs one line per burst with the count, and adds `frames skipped N` to the end of the `done:` line. `--max-lag-s 0` turns this off. Skipping keeps the feed live but gives the tracker gaps, which hurts association of fast vehicles. A smaller model, a GPU or a lower `--fps` is the real fix.
- **Variable frame rate.** For video files the frame time comes from the capture's millisecond position (`CAP_PROP_POS_MSEC`) when it is a finite number later than the previous frame, otherwise `frame index / fps`. Phone clips with a variable rate then keep correct speeds and dwell times.
- `--signal-file signal.json`: `[[0,"green"],[30,"red"],[60,"green"]]`, seconds from the start of the clip. You annotate it by hand while watching the clip. One `signal_phase` event is sent when each time passes. **Without it the red-light guard is off.** The runner prints a one-time warning, because on a signalised junction every red-light wait can then be reported as a false incident. (`--auto` replaces this with phase inference, see below.)

## Autodetection mode (--auto)

```
python3 vision/run_video.py --auto --video clip.mp4 --server http://127.0.0.1:8765
```

No `--calib`, no `--signal-file`. A probe pass runs the chosen detector over the clip at `--probe-fps` (default 2) and fits the scene from the vehicle motion, then the normal pipeline runs with the fitted calibration:

- **Scale**: metres-per-pixel = 1.8 m / median car-box width. One global scale; perspective ignored.
- **Direction**: principal axis of the track displacements = the way traffic travels, mapped onto the site's -y axis.
- **Anchor**: the vehicle that stays stopped longest marks the obstructed stop area; it is mapped onto the centre of the site's critical-access zone, so every server zone rule keeps working unchanged. No stopped vehicle: the scene centroid is anchored instead (fit logged as `[no-stop]`).
- **Signal**: while frames are processed the phase is inferred from stop-and-go — at least 2 vehicles stationary for 2 s = `red`; a vehicle that had been stopped in this red phase accelerating = `green`. Any stopped traffic reads as red (a congestion queue or a parked car looks the same as a red light): the red-light guard then suppresses obstruction alerts in those windows, which is the point and its honest limit.

An explicit `--calib` or `--signal-file` always wins over the inference. Honest limits: the calibration is approximate (assumed car width, one global scale, the probe reads the clip a second time), it needs at least a few moving vehicles to fit at all, and it refuses (exit 2) when the clip shows no usable vehicle motion. The web upload flow can opt in with `"auto_calib": true` in the analyse body; marked 4-point calibration stays the accurate path.
- `--site <site_id>` (v1.4): use the zones of another site, read from `sim/routes.json` next to `--scenarios` (default `site-demo-01`, which is `sim/scenarios.json` itself). Every event then carries `site_id`, and the server answers 400 if that is not its active site. Unknown id: exit 2. Only the synthetic route clips use this; uploaded footage keeps one calibration.
- `--classes car,bus` or `--all-classes` overrides the vehicle filter (default `car, motorcycle, bus, truck`, matched by name against the model's `names`).
- `--evidence-dir` should be the directory the server serves at `/evidence/` (default `evidence`, relative to where you run it, so run from the repo root next to `run.py`).
- If the server is down, the runner prints one clear message, buffers up to 5000 events, keeps retrying on each batch, and says when it reconnects. Events that sit in the buffer for a long time will arrive stale and the server will mark them so.

What a run sends:

```json
{"type":"track_update","camera_id":"cam-1","ts":1765000019.0,"track_id":2,"x":43.01,"y":49.98,"speed_kmh":0.0,"zone":"access_zone","source":"video"}
{"type":"camera_status","ts":1765000019.0,"camera_id":"cam-1","age_ms":42}
{"type":"signal_phase","ts":1765000030.0,"phase":"red"}
{"type":"frame_ref","ts":1765000028.7,"camera_id":"cam-1","uri":"/evidence/access_zone-2-1765000028700-1.jpg"}
```

`frame_ref` is sent when a vehicle has been stationary in the critical-access zone for `obstruction_dwell_s` (read from `sim/scenarios.json`). A 6 s clip (3 s before, 3 s after) is written next to the JPEG with the same name and `.mp4`. Snapshots are stamped with the footage label.

## Calibrate in 2 minutes

1. Pick a frame from the fixed camera. Choose 4 points on the ground (road paint corners, kerb corners) spread as wide as possible, forming a quad around the area you care about.
2. Run `python3 vision/calibrate.py --video clip.mp4 --out calib.json`. Click the 4 points in order around the quad (for example far-left, far-right, near-right, near-left). `u` undoes, Enter finishes.
3. Type the site coordinates in metres for each point, in the same order. Use the numbers on the site map (`sim/scenarios.json`: the access lane is x 38 to 48, y 44 to 56). If you have a tape measure, measure two distances on site and assign coordinates from those.
4. The tool refuses collinear or crossed points and prints a round-trip check.

No display? Use `--no-gui`:

```
python3 vision/calibrate.py --no-gui --out calib.json \
  --image-points "595,160;685,160;1090,700;190,700" --site-points "38,100;48,100;48,38;38,38"
```

`vision/sample_calib.json` is an invented calibration for the stub (a 1280x720 view of the approach, y 38 to 100). It is not for real footage. Keep detections inside the calibrated quad: the homography is meaningless beyond it, and detections more than 15 m outside the site zones are dropped.

## Getting footage safely

- Prefer your own recordings: toy cars on a tabletop with a fixed phone, or a permitted private car park or your own driveway. Fixed camera, no panning, no zoom change, stable mount.
- Check the licence of any public clip or dataset before you show it at the finale. If you cannot confirm it, do not use it.
- Do not film people or number plates you are not allowed to. Blur or avoid them.
- Label every clip **REAL**, **STAGED** or **SYNTHETIC** in the deck and in `--footage-label`. The pitch should say which scenario used which clip. S5 and S6 are simulator-only.
- Dashcam footage is a different mode (moving camera, no fixed zones) and is not handled here.

## How it decides things

- **Position.** Box bottom-centre, through the homography, to site metres. Zone comes from the polygons in `sim/scenarios.json` (a point on a shared edge goes to the zone listed first, so y=56 is `queue_zone`).
- **Speed.** Net displacement over a 1.5 s window divided by elapsed time, in km/h. No event is sent for a track until it has about 1 s of history.
- **Stationary.** Decided from position, not id: every position in the last 3 s lies within 1 m of their mean (`--stationary-seconds`, `--stationary-radius-m`). A stationary vehicle reports `speed_kmh: 0.0`, so jitter cannot cross the server's stationary threshold.
- **ID switches.** A new tracker id may inherit the stable id and dwell time of a stationary track that vanished less than 3 s before it appeared, if it is within 2 m of where that track was last seen. The hand-over is deferred: the newcomer is held back (no `track_update`) until it has been stationary for a full 3 s window, and it keeps a fresh id if the old raw id reappears first, if it moves faster than 3 km/h, or if it is not stationary. So a stalled car missed for one frame, or a car overtaking it, cannot take its id. Cost: a genuine id switch reports about 3 s late. Still a heuristic: two stationary cars within 2 m of each other can be confused, and a car stationary for a window right next to a missing stalled car looks the same as an id switch.
- **Queue.** The helper counts vehicles in `queue_zone` below 5 km/h. The server computes its own queue length; ours is only logged at the end of a run.

## Honest failure modes

- **ID switches in queues.** ByteTrack swaps or drops ids when boxes overlap. Stationarity uses displacement, and the stitcher above covers one common case, but a dwell timer can still reset.
- **Occlusion.** A stalled car hidden behind a bus loses its track. Camera height and angle matter more than model size.
- **Night, rain, glare, lens dirt.** Detection recall drops. The default weights are COCO-trained and untested on this scene.
- **Speed is approximate.** One camera, a flat-ground assumption, bounding-box bottom-centre as the ground point, and coarse resolution far from the camera (the sample calibration has about 1 m per pixel at the far end). Treat km/h as indicative. Prefer **baseline-relative** comparisons: the current approach speed against the speed learned on the same camera in free flow, so a scale error in the calibration cancels. The console's slowdown rule is already ratio-based.
- **Frame skipping.** With `persist=True` the tracker expects consecutive frames. When the source is faster than `--fps` some frames are skipped, which is fine at 10 fps but degrades association for fast vehicles. Catch-up skipping (`--max-lag-s`) does the same on purpose when inference is too slow.
- **Real time.** If inference is slower than the paced schedule, frames are skipped to stay within `--max-lag-s`, so `camera_status.age_ms` stays near that limit instead of growing. Use a smaller model, a GPU, or a lower `--fps`.
- **Signalised junctions.** Without `--signal-file` the red-light guard is off (see above). Annotating the phases by hand is the only source of signal state here.
- **Clock sync is an estimate.** One ping, symmetric-path assumption. An asymmetric 5G uplink skews it by up to half the round trip. If the ping fails, events carry this machine's clock, and the server rejects `ts` more than 5 s ahead.
- **Clip format.** The clip writer tries `avc1` then `mp4v`. `mp4v` may not play inside a browser `<video>`; the snapshot JPEG always works.
- **Memory.** The ring buffer holds about 3 s of full-resolution frames (30 frames at 10 fps). At 1080p that is roughly 190 MB.

## Files

```
vision/run_video.py       CLI: video or stub -> events -> /api/ingest
vision/auto_scene.py      --auto: scene fit from traffic + signal phase inference
vision/calibrate.py       make calib.json (GUI or --no-gui)
vision/homography.py      pure-Python 4-point homography
vision/tracking_utils.py  speed, stationary, zones, queue, id stitching
vision/stub_source.py     fake detections (SYNTHETIC)
vision/evidence.py        ring buffer, snapshot and clip
vision/sample_calib.json  invented calibration for the stub
vision/tests/             unittest suite, stdlib only
```
