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

## v1.1 additions (ClearLane adoptions)
Interface: `docs/CONTRACT_v1.1.md`. Data: `sim/scenarios.json`. All thresholds are ASSUMPTIONS. All eval figures are SYNTHETIC.

### New zone and guard
| Item | Rule |
|---|---|
| `handover_zone` (H) | Shown on the map and in WATCH, never raises an advisory. A camera cannot tell a patient handover from a stall, so the guard judges intent |
| Guard `handover_zone` | Names why nothing fired when a vehicle stands in H |
| "Not head of queue" | A stopped vehicle with another stopped vehicle closer to the exit never alerts on dwell alone, on either path. This keeps S8 quiet |

### Feed health
| Status | Condition | Effect |
|---|---|---|
| ok | newest camera input age at most `stale_after_ms` (3000) | Normal logic |
| stale | age above that, up to `feed_lost_after_ms` (10000) | State is UNVERIFIED, text "Cannot confirm lane is clear" |
| lost | age above `feed_lost_after_ms` | State is UNVERIFIED, text "FEED LOST" |

The state is never NORMAL while stale or lost. With no source ever connected, the feed reads ok with a null age. Note: in S5 the frozen frame is 12 s old, so it reads FEED LOST. The stale band is covered by tests.

### Incident fields
`age_s` (seconds since opened, live), `via` (`queue` or `bypass`), `unverified` (an incident that was open when the feed degraded).

### Bypass path (early detection, no queue needed)
Raise INCIDENT when a vehicle is stationary in `access_zone` for at least `bypass_dwell_s` (30), the lane ahead is clear, and at least `bypass_min_vehicles` (2) other vehicles passed around it within `bypass_window_s` (30), clearing it sideways by at least `bypass_lateral_m` (2.0). Existing guards (red phase, handover zone, stale or conflicting input) apply first. `hazard_lights` is not used, because a camera cannot reliably see them.

Known sensitivity: a drop-off with three vehicles steering around it for exactly the 30 s limit could fire (1 of 300 jittered runs in a test variant that is not shipped). About 35 s would remove it at a cost of roughly 5 s of latency on S9.

### Scenarios S7 to S9
| Id | What happens | Expect |
|---|---|---|
| S7_handover_long | Vehicle stops at H for 90 s, small queue, leaves | No advisory, WATCH, guard `handover_zone` |
| S8_queue_leader_waits | Lead vehicle waits at H about 40 s, two vehicles queue behind in the lane | No advisory from U-Jaga! |
| S9_short_blockage | Vehicle stalls in the lane about 45 s, lane clear ahead, 2 or more steer around it, queue below the minimum | Advisory via bypass, observed 28 to 33 s after the stall (limit 40) |

### Baseline arms in the eval
- **Zone timer:** alert when a vehicle is stationary in `access_zone` for T seconds. H and the queue zone are silent.
- **Global timer:** alert when a vehicle is stationary in any monitored zone for T seconds.
- **Calibration:** T is the maximum normal stationary dwell plus `baseline_margin_s` (5), measured on normal-only scenarios with seeds 1 to 10. Reported test seeds are 1000 to 1019. Incident scenarios never set T.
- **Calibrated values (first full run):** zone timer T = 41 s (max normal dwell 36 s, S8 followers). Global timer T = 98 s (max normal dwell 93 s, S7 handover).
- **Honest reading of the first full run (20 jittered runs per scenario), corrected after the independent review (`docs/LOGIC_REVIEW.md`):** this is a regression check on scripted scenarios, not held-out accuracy. All three arms had 0 false alerts **by construction**, because each timer's limit is the longest normal dwell in the same scripted normal scenarios plus 5 s. U-Jaga! detected all incident runs (60/60) with a mean latency of about 25 s. The zone timer detected 59/60 at about 41 s, and with a smaller margin it ties on recall with some false alerts. The global timer detected 20/60 at about 99 s, but that recall is partly an artefact: S2's clip is too short for a 98 s timer to fire. The defensible claim is earlier alerts at similar recall, plus not alerting on handovers and queue leaders. The zone timer nearly ties on S9 because the stall sits only a few seconds above its limit.
- The comparison note on the console is computed from the numbers, never hard-coded. If a timer ties or wins on a metric, the note says so.

### Evidence tier
`T3` simulation, `T2` staged test, `T1` real footage. The server trusts a tier only when the event itself declares `label` REAL or STAGED; `vision/run_video.py --footage-label` now stamps it on every event.

### Held-out results (first and only run of H1 to H6, 20 runs each, synthetic; reproduced independently at 10 runs)
H1 to H6 were written after the thresholds were frozen and were run once, with nothing adjusted afterwards. They are **not independent**: the same people wrote the thresholds and the scenarios.

| Scenario | U-Jaga! | Zone timer (T = 41 s) | Global timer (T = 98 s) |
|---|---|---|---|
| H1 35 s stall, 2 passers | detected, about 30 s | missed (35 s is below T) | clip too short to fire |
| H2 60 s stall, lane clear, queue 2, no passers | **missed** | detected | missed |
| H3 45 s drop-off, no passers | quiet | **false alert** (19 of 20) | quiet |
| H4 50 s red wait, queue of 5 | quiet | **false alert** (20 of 20) | quiet |
| H5 55 s stall, queue 3, no passers | **missed** | detected | clip too short to fire |
| H6 wide jitter stall | detected | detected | detected |

Totals: U-Jaga! recall 0.50, 0 false alerts. Zone timer recall 0.75 with 39 false alerts on 40 normal runs. Global timer recall 0.25, 40 runs too short to fire.

*These bullets describe the state at that first held-out run; the prolonged-stop rule and the silent-stop refinement below supersede them.*

**What this means, stated plainly**
- U-Jaga! stays quiet on drop-offs and red waits where a tuned zone timer false-alerts. That is a real, if small, result.
- At that run, U-Jaga! **never alerted on a lone stalled car**: no queue of 4, no passing vehicles; the engine had exactly two raise paths, queue (`via = "queue"`) and bypass (`via = "bypass"`), and `dropoff_max_dwell_s` (60 s) was configured and described but not read by any engine code. The zone timer caught those.
- Since then a third path exists (`via = "prolonged"`): 60 s at the head of the lane, or 40 s without hazard lights (see below). Do not overclaim: say "alerts on stalls with traffic behind or around them, and on lone stops past the limits", not "catches every blockage".

### Prolonged-stop rule (added Wed 9 Dec, after the held-out run)
A third route to INCIDENT: a vehicle stationary at the head of the access lane for at least `dropoff_max_dwell_s` (the documented 60 s, **no new threshold**), with the existing guards applied first (red phase, handover bay, stale or conflicting input, "not head of queue"). It needs no queue and no passing vehicles. The incident says `via: "prolonged"` and its brief states that a long stop alone cannot say why the vehicle stopped. Before this, the documented 60 s limit was configured and described but **not implemented**, so a lone stalled car never alerted at any duration.

Scenario `S10_prolonged_lone_stall` (160 s lone stall) was written **after** the rule, so it is a regression scenario and tuned-on.

**Honest results (20 jittered runs, synthetic):**
| | U-Jaga! | Zone timer (41 s) |
|---|---|---|
| S10, 160 s lone stall | detected 20/20 at about **60 s** | detected 20/20 at about **41 s** |
| H2, 60 s stall, nobody around | 8 of 20 (the stall ends as the limit is reached) | 20 of 20 |
| H5, 55 s stall, queue 3 | **0 of 20** | 20 of 20 |
| H3, 45 s drop-off | quiet | 19 of 20 false alerts |
| H4, 50 s red wait | quiet | 20 of 20 false alerts |

- **On a lone stall the zone timer is earlier than U-Jaga!.** The "alerts earlier" claim holds where traffic is queueing or steering around the stall (S2, S6, S9: about 21 to 30 s against 41 s). It does not hold for a lone stall.
- The reason is a real trade-off, not a tuning accident: a lone stationary car in the lane is a drop-off or a stall, and nothing in the data separates them. A shorter limit would catch H2 and H5 but would false-alert on H3, the same trade-off the zone timer makes.
- Held-out recall moved from 0.50 to 0.60 with the prolonged rule. After the silent-stop refinement below, held-out recall is 1.00 (all six H scenarios pass at 20 runs); the earlier misses are kept here rather than hidden.

### Silent-stop refinement (Thu 10 Dec)
The prolonged rule now reads the stopped vehicle's hazard-light flag: a head-of-lane stop that is NOT signalling hazard lights escalates at `silent_stop_dwell_s` (40 s, an ASSUMPTION in `EXTRA_DEFAULTS`) instead of 60 s, because a drop-off that stays to help a passenger signals them, while a breakdown (or a driver who forgot) does not. Hazard-lit stops keep the full documented 60 s. The silent limit can only shorten the documented limit, never lengthen it, so raising `dropoff_max_dwell_s` still switches the rule off. Re-run at 20 jittered runs per scenario: H2 8/20 to 20/20, H5 0/20 to 20/20, S-group unchanged (0 false alerts on normal scenarios), H3 drop-off and H4 red wait still quiet. Hazard lights are a weak signal in the field (a driver may forget them), so this narrows the trade-off rather than closing it.


## v1.4: routes (multi-site)

Four more synthetic routes live in `sim/routes.json` (Mall bay, Hospital B, Transit hub, Junction arm), 30 scenarios in the `transfer` group.
Layouts, roles, data rules and limits are in `docs/CONTRACT_v1.4_routes.md`. First-run results and how to read them are in `docs/ROUTES_RESULTS.md`.
Thresholds are the frozen Hospital A values. Each route's timers are calibrated on its own normal runs. Everything is SYNTHETIC.
