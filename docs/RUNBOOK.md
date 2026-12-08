# U-Jaga!

AI + 5G incident detection and response console for AI NXT 2026, Challenge 02 (Safer Urban Mobility). "jaga" means to guard.
The chosen issue is **obstructed access**: a stalled vehicle blocking a critical access lane while a queue builds behind it.

**Everything the simulator produces is SYNTHETIC.** The only figures taken from the brief are the 31 km/h baseline, the 9 km/h slowdown and the six queued vehicles. Every other number is an assumption listed below.

## Run

Python 3.11+ (checked on 3.14). Standard library only, no install step.

```
python3 run.py                  # http://127.0.0.1:8765, replays S1 (normal flow) at launch
python3 run.py --no-sim         # start idle; use the console or POST /api/scenario/start
python3 run.py --port 9000 --host 0.0.0.0 --scenario S2_stalled_vehicle
```

The server binds `127.0.0.1` by default. `--host 0.0.0.0` exposes it to the LAN (needed for the phone page); there is no authentication, so use it on a trusted network only.

Pages: `/` operator console, `/marshal` marshal view, `/phone` network probe (all from `web/`). Evidence images are served from `evidence/` at `/evidence/<file>`.

## Test

```
python3 -m unittest discover -s tests -v
```

Covers geometry, simulator determinism, each guard, all nine scenarios against `expect` (plain and jittered), router rejection of the west route in S6, operator action legality, eval totals, and an HTTP smoke test on an ephemeral port.

Eval harness from the shell:

```
python3 -c "import json; from ujaga import config, evalharness; print(json.dumps(evalharness.run(config.load(), 20), indent=1))"
```

or `POST /api/eval/run {"repeat":20}`.

## Endpoints

| Method + path | Body | Returns |
|---|---|---|
| GET `/api/site` | | `{site, config}` copied from `sim/scenarios.json` |
| GET `/api/scenarios` | | `[{id, stage, title, duration_s, demonstrates}]` |
| POST `/api/scenario/start` | `{scenario_id, speed?, seed?, jitter?}` | `{ok:true}`; replays on a background thread at `speed` x real time |
| POST `/api/scenario/stop` | | `{ok:true}`; engine reset |
| GET `/api/state` | | snapshot |
| GET `/api/stream` | | SSE, `data: {"type":"snapshot","data":...}` at up to 5 Hz when something changes, heartbeat comment every 15 s |
| POST `/api/ingest` | one event or a list | `{ok:true, accepted:n}`; 409 while a scenario replay is running. The first ingest switches the engine to `mode:"live"` |
| POST `/api/incident/<id>/action` | `{action}` | `{ok:true, incident}`; 400 unknown action, 404 unknown incident, 409 illegal transition |
| GET `/api/marshal` | | `{active, incident_id, location, urgency, stand_points, route, brief}`; `active` only after `dispatch_marshals` |
| POST `/api/netprobe` | `{rtt_ms, uplink_mbps?, downlink_mbps?, network_label?}` | `{ok:true}` |
| GET `/api/netprobe/ping` | | `{ts}` |
| POST `/api/netprobe/upload` | raw bytes | `{bytes, ms}` |
| POST `/api/eval/run` | `{repeat?:20}` | eval result (1 to 200 repeats) |
| GET `/api/eval` | | last eval result or `null` |

Operator actions: `confirm`, `dismiss`, `approve_diversion`, `dispatch_marshals`, `clear`.
`INCIDENT -confirm-> INCIDENT(confirmed) -approve_diversion-> RESPONSE -dispatch_marshals-> RESPONSE -clear-> CLEARED`.
`dismiss` is legal only before `confirm` and returns the engine to NORMAL (counted in `metrics.false_advisories`).

## How detection works

States: NORMAL, WATCH, UNVERIFIED, INCIDENT, RESPONSE, CLEARED (`docs/SCENARIO_SPEC.md`).
An advisory (INCIDENT) needs all three at once:

1. approach speed below `slowdown_ratio` x `baseline_speed_kmh` for `slowdown_min_s`,
2. a stationary track in `access_zone` for `obstruction_dwell_s`,
3. a queue of at least `queue_min_vehicles` tracks in `queue_zone`.

Guards that stop it firing:

| Guard | Effect |
|---|---|
| `signal_phase` | A stationary vehicle at the stop line (`y >= stop_line_y - stop_line_tolerance_m`) while the signal is red is never counted. Dwell restarts at the next green. |
| `dwell_and_queue` | Stationary in the access lane but queue or slowdown conditions not met: WATCH, no advisory. |
| `stale_or_conflict` | Any input older than `stale_after_ms`, or camera approach speed vs roadside sensor differing by more than `sensor_conflict_kmh`: UNVERIFIED, no advisory. |
| `crossing_risk` | A diversion route is rejected when a pedestrian-exposed edge is busy (`crossing_ped_busy` people) or its utilisation exceeds `diversion_max_utilisation`. |

Urgency score = 0.3 dwell + 0.3 queue + 0.2 crossing + 0.2 emergency_access (weights and bands in `config`). Factors: dwell/(2 x `obstruction_dwell_s`), queue/(`queue_min_vehicles`+2), pedestrians/`crossing_ped_busy`, and 1.0 when the blocked zone is `critical_access`. All four are in `incident.factors`.

Diversion: Dijkstra over `site.road_graph` (own implementation), blocked edges are those crossing the blocked zone polygon. The shortest path is checked edge by edge; a route that fails is recorded under `rejected` (with its polyline) and the search continues. If nothing remains, `proposed` is null, the brief says to hold and marshal on site, and `dispatch_marshals` is allowed from a confirmed INCIDENT without `approve_diversion`.

## Real vs simulated

| Item | Status |
|---|---|
| Vehicle tracks, speeds, signal, pedestrians, camera/sensor ages | SYNTHETIC, generated by `ujaga/simulator.py` from `sim/scenarios.json` |
| Detection rules, guards, urgency, routing | Real code, running on synthetic or ingested events. Thresholds are assumptions |
| Eval numbers | SYNTHETIC. The simulator and detector were written together, so they show the rules behave as designed, not accuracy on real roads |
| `/api/ingest` events from `vision/` or phone | Whatever the source is (real, staged or synthetic). The snapshot label becomes `LIVE INGEST (source not verified)` |
| Network RTT / uplink from `/phone` | Measured by the browser against this server; it is a LAN or Wi-Fi measurement unless the phone is on a 5G network. No carrier API is used or implied |

## Assumptions (all in `sim/scenarios.json` `config`, or `EXTRA_DEFAULTS` in `ujaga/config.py`)

- From the brief: `baseline_speed_kmh` 31, 9 km/h during the incident, six queued vehicles.
- Tunable, from scenarios.json: `slowdown_ratio`, `slowdown_min_s`, `stationary_speed_kmh`, `obstruction_dwell_s`, `dropoff_max_dwell_s`, `queue_min_vehicles`, `stale_after_ms`, `sensor_conflict_kmh`, `diversion_max_utilisation`, `crossing_ped_busy`, `urgency_weights`, `urgency_bands`.
- Added by this code (override by adding the same key to `config`): `track_window_s` 0.5, `watch_min_dwell_s` 3, `stop_line_tolerance_m` 4, `guard_hold_s` 10, `urgency_dwell_full_factor` 2, `urgency_queue_full_extra` 2, `diverted_veh_min_per_queued` 1 (diverted demand in vehicles/min = queued vehicles x this), `telemetry_window_s` 45.
- Queue length = tracks currently inside `queue_zone`. Approach speed = mean speed of those tracks, else the roadside sensor.
- A camera that sends `camera_status` heartbeats is judged by the reported frame age. A camera that only sends `track_update` is judged by time since its last track, and counts as stale (UNVERIFIED) only when a stationary vehicle is pending in the access lane, so an empty road does not raise it. Sources should send `camera_status` about once a second.
- Live mode uses the server wall clock, so source clocks must be roughly in sync, otherwise input age is wrong.
- `expect.state` in scenarios.json is checked as the highest state reached in the run (S4 reaches WATCH, then the vehicle leaves and the state returns to NORMAL). For S6 a scripted operator confirms, approves and dispatches after the replay, and the harness also checks RESPONSE was not reached before that.

## Layout

```
ujaga/config.py       load scenarios.json
ujaga/geometry.py     point-in-polygon, zone lookup, segment tests
ujaga/simulator.py    scenario -> events (seeded, optional jitter)
ujaga/engine.py       state machine, guards, urgency, incident, operator actions
ujaga/router.py       Dijkstra diversion with pedestrian and capacity checks
ujaga/evalharness.py  repeat runs, latency, precision, recall
ujaga/server.py       HTTP, SSE, static files, replay thread
run.py                entry point
tests/                unittest suite
```
