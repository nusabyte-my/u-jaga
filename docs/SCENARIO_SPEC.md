# U-Jaga! Scenario spec, detector, states, routing

Data lives in `sim/scenarios.json`. This file defines how it is used. Numbers from the brief: 31 km/h baseline, 9 km/h during the incident, six vehicles queued. Every other threshold is an ASSUMPTION to tune on the eval harness. All results are synthetic and must be labelled so.

## Zones (from the three scene images)
| Zone | Image label | Meaning |
|---|---|---|
| `queue_zone` | 01 Spillback | Upstream approach where the queue builds |
| `access_zone` | 02 Blocked lane | Critical access lane that must stay open |
| `crossing_zone` | 03 Crossing | Pedestrian and emergency crossing |
| `junction_box` | n/a | Junction itself |

## Event schema (one schema for simulator, video pipeline and phone)
```json
{ "type": "track_update", "site_id": "site-demo-01", "camera_id": "cam-1",
  "ts": 1765000000.123, "received_ts": 1765000000.201,
  "track_id": 17, "x": 43.0, "y": 50.2, "speed_kmh": 0.4, "zone": "access_zone",
  "source": "sim|video|phone" }
{ "type": "signal_phase", "ts": 0, "phase": "green|red" }
{ "type": "sensor_speed", "ts": 0, "sensor_id": "road-1", "speed_kmh": 31 }
{ "type": "pedestrians", "ts": 0, "zone": "crossing_zone", "count": 2 }
{ "type": "frame_ref", "ts": 0, "camera_id": "cam-1", "uri": "evidence/<id>.jpg" }
```
Input age = `now - ts`. Show it on every tile. Network delay = `received_ts - ts`.

## States
`NORMAL -> WATCH -> INCIDENT -> RESPONSE -> CLEARED`, plus the side state `UNVERIFIED`.

| State | Enter when | Notifies marshals |
|---|---|---|
| NORMAL | Speeds near baseline, lanes free | No |
| WATCH | A vehicle is stationary in `access_zone` but guards say it may be routine (drop-off, red phase) | No |
| UNVERIFIED | Input older than `stale_after_ms`, or camera and roadside sensor conflict by more than `sensor_conflict_kmh` | No. Operator must confirm |
| INCIDENT | All three hold: approach speed < `slowdown_ratio` x baseline for `slowdown_min_s`; a stationary track in `access_zone` for `obstruction_dwell_s`; queue >= `queue_min_vehicles` | Operator sees advisory |
| RESPONSE | Operator confirms, approves diversion, dispatches marshals | Yes |
| CLEARED | Operator confirms clearance on site, lane reopened | Timeline updated |

## Guards (the false-alarm story)
1. **Signal phase.** Stationary vehicles at the stop line during red never count toward obstruction.
2. **Dwell plus queue.** Stationary under `dropoff_max_dwell_s` with queue below `queue_min_vehicles` stays in WATCH.
3. **Staleness and conflict.** Mark UNVERIFIED, show ages, require a human before any advisory.
4. **Crossing and capacity.** A diversion is rejected if any edge has `ped_exposure` that is busy, or utilisation above `diversion_max_utilisation`.

## Urgency (explainable, shown with its factors)
`score = 0.3*dwell + 0.3*queue + 0.2*crossing + 0.2*emergency_access`, each factor normalised 0 to 1. Bands: low < 0.4, medium < 0.7, high otherwise. The console lists each factor so the operator sees why.

## Diversion routing
1. Build a graph from `site.road_graph`.
2. Remove the blocked edge (`main`).
3. For each alternative edge, drop it if its `ped_exposure` zone is busy or its utilisation exceeds the limit. Record the reason.
4. Run shortest path (Dijkstra, e.g. NetworkX) on what remains. Propose that route.
5. Output: a polyline for the map, turn-by-turn text for marshals, and "stand here" points.
6. Nothing is sent to marshals until an operator approves.

## Demo order (matches the brief)
S1 normal -> S2 stalled vehicle -> S6 diversion with rejected crossing route -> S3, S4, S5 as the false-alarm tests.

## Eval harness
Run each scenario 20 times with jitter. Report detection latency (alert time minus true start), false advisories, precision, recall and UNVERIFIED rate. Targets: S2 and S6 advisory within 30 s of stall start; zero advisories on S1, S3, S4, S5.

## Video mode (recorded footage as input)
Same event schema, same rules. Video only replaces the simulator as the source of `track_update` events.

Pipeline: file -> frames paced at real time (about 10 fps, so latency is honest) -> YOLO + ByteTrack -> zone test -> `track_update` events -> detector -> alert JSON + annotated snapshot + 6 s clip (3 s before, 3 s after, from a ring buffer) -> incident brief text.

Two kinds of footage, treated differently:
| Footage | Use | Why |
|---|---|---|
| **Fixed camera** (CCTV style, overpass, pedestrian bridge, toy-car tabletop) | Primary. Zones are fixed polygons drawn once | Zone and dwell logic only work if the view does not move |
| **Dashcam** (moving) | Secondary "mobile sensor" mode | Zones move with the car. Rule: stationary vehicle ahead in the ego lane while the ego car slows, geotagged with GPS. No fixed-zone logic |

Calibration: click 4 ground points to get a homography to site metres. Prefer baseline-relative speed (current vs learned approach speed) so calibration error cancels. Show km/h as approximate.

Clip-to-scenario mapping (label every clip REAL, STAGED or SYNTHETIC):
| Scenario | Source |
|---|---|
| S1 normal flow | Any fixed-camera traffic clip |
| S2 stalled vehicle | Own staged footage (toy cars, or a permitted private car park), or a fixed-camera clip with a real breakdown |
| S3 red-light pause | Fixed-camera clip of a signalised junction; signal phase from a manual annotation file |
| S4 drop-off | Fixed-camera clip near an entrance |
| S5 stale sensor, S6 diversion crossing risk | Simulator only (footage cannot show these) |

Footage licensing: use your own recordings where possible. Check the licence of any public dataset or video before showing it at the finale.

Known failure modes to state honestly: ID switches inside a dense queue (use centroid displacement over N seconds for stationarity, not one track ID), occlusion, night and rain.
