# tools/: synthetic video render and eval

**Everything here is SYNTHETIC video, analysed by a classical blob detector. It is not YOLO and it is not real footage.**

## Render

```
python3 tools/render_video.py --scenario S2 --seed 1            # footage/synthetic/S2.mp4 (+ .truth.json, .calib.json, .vehicles.json)
python3 tools/render_video.py --all                             # S1..S9 and H1..H6, in parallel
python3 tools/render_video.py --scenario S2 --size 480x270 --fps 10 --start 60 --duration 6 --out /tmp/short.mp4
```

Needs python3, numpy, PIL and ffmpeg (libx264). The picture is drawn from the simulator's own tracks: a pinhole
camera 30 m up, behind the traffic, pitched 30 degrees, 960x540 at 15 fps. A 120-200 s clip takes about 90-125 s
to render when nine render at once (about 8 ms per frame at 320x180 when alone). The same seed gives the same
frames (the test checks the decoded md5).

| file | tracked in git | content |
|---|---|---|
| `<clip>.mp4` | no (`*.mp4` is ignored) | the video |
| `<clip>.mp4.truth.json` | yes | scenario, seed, TRUE stall start from the simulator's `run_meta`, signal phases, expectation |
| `<clip>.mp4.calib.json` | yes | `image_points` and `site_points` for `run_video.py --calib`, from the same camera model |
| `<clip>.mp4.vehicles.json` | no | the vehicles actually drawn, site metres, every 0.5 s (used for recall) |
| `video_eval.md` | yes | the eval report |

## Routes (v1.4)

```
python3 tools/render_video.py --scenario R3_stalled_vehicle     # footage/synthetic/R3_stalled_vehicle.mp4 (+ .truth/.calib/.vehicles .json)
python3 tools/render_video.py --all-routes                      # every scenario of sim/routes.json
python3 vision/run_video.py --video footage/synthetic/R3_stalled_vehicle.mp4 --calib footage/synthetic/R3_stalled_vehicle.mp4.calib.json \
    --site site-hospital-b-03 --detector blob --footage-label SYNTHETIC --dry-run --no-pace
python3 tools/video_eval.py --routes                            # all route scenarios -> footage/synthetic/video_eval_routes.md
```

The renderer takes the scenario's site polygons and its route `layout` (copied onto the scenario by `ujaga.config.load`)
and derives the picture from them (`render_video.site_geometry`): the camera stands on the centre of the queue lane,
29 m behind the far end of `queue_zone` and 30 m up (same lens and pitch as site 1); the calibration rectangle is the queue
zone's x range over `access_zone.y0` to `queue_zone.y1`; road, kerbs, handover bay, zebra, signal pole and cross street
come from `handover_zone`, `crossing_zone` (name from `layout.crossing_zone_name`) and `junction_box`. A site without a
handover zone or crossing zone gets no bay or no zebra and no crossing pedestrians. Site 1 resolves to the exact numbers it
always had, so its clips are unchanged (the tests compare the numbers; a frame digest was identical before and after).
These layouts are representative demo layouts, not real places. Route clips are named by the full scenario id because
`R2` alone is ambiguous. `truth.json` and `calib.json` carry `site_id`; route truth files also carry `site_geometry`.

`vision/run_video.py --site <site_id>` (and `tracking_utils.load_site(path, site_id)`) read that site's zones from
`sim/routes.json` next to `--scenarios`; default is `site-demo-01`. With an explicit `--site` every event carries
`site_id`, and the server rejects it if that is not its active site. `video_eval.py --routes` starts each run's server on
that route (`cfg.for_site`). Uploaded real footage (`ujaga/videojobs.py`) keeps its single-calibration behaviour; routes do not apply.

The route eval is a transfer test: same blob detector, same thresholds, nothing retuned. See
`footage/synthetic/video_eval_routes.md` for the first-run result including misses and false alarms.

## Analyse

```
python3 vision/run_video.py --video footage/synthetic/S2.mp4 --calib footage/synthetic/S2.mp4.calib.json \
    --detector blob --footage-label SYNTHETIC --dry-run --no-pace
python3 tools/video_eval.py                    # S1..S9: render, analyse (4 at a time, real time), write footage/synthetic/video_eval.md
python3 tools/video_eval.py --reuse --scenarios S2,S9 --out /tmp/x.md
python3 tools/video_eval.py --holdout          # also the held-out H1..H6
```

`--detector auto` (default) uses YOLO when cv2 and ultralytics import, otherwise the blob detector when numpy,
ffmpeg and ffprobe exist (and says so: `YOLO is NOT being used`), otherwise exits 2 with the install hint.
`--detector yolo` without the packages exits 2. It never falls back. The log line for these runs is
`DETECTOR: blob (classical background subtraction, NOT YOLO, synthetic video)`, and the console tier stays T3 because
the label comes from `--footage-label SYNTHETIC`.

`video_eval.py` runs each clip in its own process with its own in-process server on an ephemeral port, paced in real
time, and compares what the engine concluded with `truth.json`. It takes about 9 minutes for S1..S9 (render 2 min,
analysis 3 batches of about 200 s). Run all ten at once and the machine falls behind real time (frames skipped,
UNVERIFIED from feed lag), which is why the default is `--parallel 4`.

Each row also carries a **fragmentation check**. Recall alone cannot see a stalled car whose track id the tracker keeps
changing, because every detection still matches some drawn vehicle. So the polls are also binned into 2 m cells outside
the crossing zone: a cell that held a stationary object for at least `obstruction_dwell_s` under more than one id, with
no single id lasting that long, is marked `FRAGMENTED` in the row and summarised under the table. It is a measurement of
the tracker, not a new pass/fail rule; the verdict still comes from `expect_video`.

### One clip: reconstruct, then judge

```
python3 tools/video_story.py footage/synthetic/R2_stalled_vehicle.mp4
python3 tools/video_story.py clip.mp4 --scenario S2_stalled_vehicle --json /tmp/story.json --verbose
```

`video_story.py` answers "what happened in this clip, and does it match the scenario" for a single file, with no
server and no real-time pacing. It runs the clip through `vision/run_video.py` with a sink instead of a POST, so the
detector and tracker are the live ones, then:

1. **Constructs the scene** from the event stream alone: every track id, where it entered and left, every stop with
   its zone and duration, the queue curve, and any camera outage. Nothing here comes from the simulator.
2. **Replays the same events** into an `ujaga.engine.Engine` whose clock is driven by the event timestamps, so it stays
   on the server's live code path (evaluation every 0.25 s) while running offline and deterministically.
3. **Judges** the engine's advisories, latency and peak state against `<clip>.truth.json`, or against `--scenario` in
   `sim/scenarios.json` with the same video adjustments `video_eval.py` uses.

It also separates the two kinds of failure: if the expectation says incident but the reconstruction shows no
stationary blockage, the note says the miss is upstream in detection, not in the engine. Exit code is 0 when the clip
matched, 1 when it did not, 2 on bad input. A 200 s clip takes about 30-45 s.

## What is proven, and what is not

Proven (see `footage/synthetic/video_eval.md` for the numbers):
- The path video file -> ffmpeg frames -> blob detector -> centroid tracker -> homography -> `run_video.py` pipeline ->
  engine works end to end on the nine scenario clips, and the log, the T3 tier and the SYNTHETIC label are right.
- Every row, miss and false alarm is listed as it came out. Nothing in the engine, the simulator or the detector was
  tuned to a clip.

Not proven:
- Anything about YOLO on this video. YOLO (cv2 + ultralytics) is not installed here and was never run.
- Accuracy on real roads, other cameras, night, rain, glare, shadows, heavy occlusion, pedestrians in the lane.
- Variable-frame-rate clips. `ffmpeg_source` assumes constant frame rate (`t = frame number / average fps`) and logs a
  warning when the average and nominal rates differ. It was never run on such a file.
- The blob detector's size filter and split prior were set while looking at these renders. On any other scene they are
  an unvalidated guess.

## Known weaknesses (found by the eval, not fixed on purpose)

- **S9 (short blockage) is MISSED.** The stalled car stands in the lane, passers drive within about 1 m of it, and in
  the oblique view their blobs merge with the stalled car's blob. The merged blob's centre jumps by metres, the stalled
  car's track dies, and a new id is born a moment later at the same spot. The engine needs about 30 s of one stationary
  id for the bypass path, so it never fires. The tracker refuses to hand an old id to a newcomer (docs/LOGIC_REVIEW.md
  'ID stitching'), so this is a detector and tracker limit under occlusion, and loosening it would bring the merge bug back.
  The eval now measures this instead of leaving it to prose: see the fragmentation check in the report, which flags any
  clip where a stationary object held its spot longer than the dwell limit under many track ids with no single id lasting
  that long (`R2_prolonged_lone_stall`: 158 s under 33 ids, longest single id 7 s).
- **S3 without `--signal-file` raises a false alarm** (queue path on a red wait). That is the documented behaviour when
  the red-light guard has no signal annotation; `run_video.py` warns about it.
- **A vehicle already standing still during the first 20 s is invisible** (it becomes background).
- Recall against the renderer's list is 0.82 to 0.96 per clip, with 0.2 to 0.4 extra tracked detections per 0.25 s poll
  that match no drawn vehicle (ghosts from shadows and split blobs). It includes about 1 s of tracker warm-up.
- The renderer is not a traffic model. In S9 passing cars are drawn right beside the stalled one, which is what makes the
  blobs merge. A real driver would give more room, or not.

## Real sample footage (not downloaded, not verified)

To try the pipeline on something real, with YOLO installed (`pip install ultralytics opencv-python`):

- Search terms: `static camera traffic intersection overhead`, `locked off shot traffic junction red light`,
  `car breakdown hazard lights traffic static camera`.
- Pick clips that are fixed (tripod or pole, not hand-held, no pan, no zoom), elevated, daylight, 720p or better, with a
  clear stretch of road you can mark four ground points on.
- **We did not verify any licence.** Read the licence on the exact page of each clip before you use, keep or show it, and
  keep the source URL next to the file. Do not commit downloaded footage (`*.mp4` is ignored on purpose).
- Upload it in the console as REAL or STAGED only, mark the four points, and treat the first run as a demo: look at
  `--dry-run` output (speeds, stationary flags) before trusting any advisory.
