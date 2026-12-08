# U-Jaga! build contract

Three tracks build in parallel against this file. Do not change it without telling the orchestrator. Read `docs/SCENARIO_SPEC.md`, `docs/BRIEF.md` and `sim/scenarios.json` first. Those define zones, states, guards, thresholds and the six scenarios.

## Ground rules
- **Core and server: Python standard library only.** No pip installs are possible in the sandbox (no network). Target Python 3.11+, verified on 3.14. Tests use `unittest`.
- **Web: static files, no build step, no CDN, no npm packages.** It must work offline on a venue laptop. Plain HTML, CSS, ES modules, inline SVG for the map.
- **Vision: may import `cv2`, `numpy`, `ultralytics` (not installable here).** Import them lazily and give a `--stub` mode that needs only the stdlib so it can be tested here.
- Never invent metrics. Everything from the simulator is SYNTHETIC and the UI must say so.
- No credentials in code or files.
- Each track edits only its own directories (below). Shared files are read-only.

## Ownership
| Track | Owns | Must not touch |
|---|---|---|
| A core + server | `ujaga/`, `tests/`, `run.py`, `README.md` | `web/`, `vision/` |
| B web | `web/` | `ujaga/`, `vision/`, `tests/` |
| C vision | `vision/` | `ujaga/`, `web/`, `tests/` (put vision tests in `vision/tests/`) |

## Server (track A). Default `http://127.0.0.1:8765`. `python3 run.py [--port N] [--no-sim]`
Serves `web/` as static files (`/` -> `web/index.html`, `/marshal` -> `web/marshal.html`, `/phone` -> `web/phone.html`) and `evidence/` at `/evidence/<file>`. CORS `*` for all `/api/*`.

| Method + path | Body | Returns |
|---|---|---|
| GET `/api/site` | | `{site:{zones,stop_line_y,road_graph}, config:{...}}` copied from `sim/scenarios.json` |
| GET `/api/scenarios` | | `[{id,stage,title,duration_s,demonstrates}]` |
| POST `/api/scenario/start` | `{scenario_id, speed?:1.0, seed?:1, jitter?:false}` | `{ok:true}`. Replays the scenario through the engine in a background thread at `speed` x real time |
| POST `/api/scenario/stop` | | `{ok:true}` and engine reset to NORMAL |
| GET `/api/state` | | snapshot (below) |
| GET `/api/stream` | | Server-Sent Events. Each message is `data: {"type":"snapshot","data":<snapshot>}` at about 5 Hz while anything changes, plus a heartbeat comment every 15 s |
| POST `/api/ingest` | one event or a list of events (below) | `{ok:true,accepted:n}`. For vision and phone sources. `received_ts` is stamped by the server |
| POST `/api/incident/<id>/action` | `{action}` where action is one of `confirm`, `dismiss`, `approve_diversion`, `dispatch_marshals`, `clear` | `{ok:true,incident:<incident>}` or `{ok:false,error}` with HTTP 409 on an illegal transition |
| GET `/api/marshal` | | `{active:bool, incident_id, location:{x,y,zone}, urgency, stand_points:[{x,y,label}], route:{polyline,turns}, brief}`. `active` is true only after `dispatch_marshals` |
| POST `/api/netprobe` | `{rtt_ms, uplink_mbps?, downlink_mbps?, network_label?}` | `{ok:true}`. Stored; shown in `metrics` |
| GET `/api/netprobe/ping` | | `{ts}` (tiny body, used by the phone page to measure RTT) |
| POST `/api/netprobe/upload` | raw bytes | `{bytes, ms}` (used to estimate uplink) |
| POST `/api/eval/run` | `{repeat?:20}` | eval result (below). Runs synchronously, fast, no sleeping |
| GET `/api/eval` | | last eval result or `null` |

### Events (ingest and internal). Times in seconds. Site coordinates in metres (see scenarios.json)
```json
{"type":"track_update","camera_id":"cam-1","ts":12.5,"track_id":17,"x":43.0,"y":50.2,"speed_kmh":0.4,"zone":"access_zone","source":"sim|video|phone"}
{"type":"signal_phase","ts":0,"phase":"green"}
{"type":"sensor_speed","ts":0,"sensor_id":"road-1","speed_kmh":31}
{"type":"pedestrians","ts":0,"zone":"crossing_zone","count":2}
{"type":"frame_ref","ts":0,"camera_id":"cam-1","uri":"/evidence/xyz.jpg"}
{"type":"camera_status","ts":0,"camera_id":"cam-1","age_ms":120}
```
`zone` may be omitted on ingest; the server derives it from x,y and the site polygons. `ts` is source time. Simulated runs use scenario time; live sources use epoch seconds. The engine measures input age as `engine_now - ts` where `engine_now` is the latest `ts` seen for sim, and wall clock for live sources.

### Snapshot
```json
{
  "ts": 75.0,
  "mode": "sim",
  "label": "SYNTHETIC",
  "scenario": {"id":"S2_stalled_vehicle","title":"...","t":75.0,"duration_s":150,"running":true,"speed":1.0},
  "approach": {"speed_kmh":9.0,"baseline_kmh":31,"queue_len":3,"signal":"green","pedestrians":3},
  "inputs": [{"id":"cam-1","kind":"camera","age_ms":120,"status":"fresh"},{"id":"road-1","kind":"sensor","age_ms":80,"status":"fresh"}],
  "vehicles": [{"track_id":17,"x":43.0,"y":50.2,"speed_kmh":0.0,"zone":"access_zone"}],
  "state": "NORMAL|WATCH|UNVERIFIED|INCIDENT|RESPONSE|CLEARED",
  "guard": null,
  "incident": null,
  "timeline": [{"t":75.0,"kind":"state","text":"Stationary vehicle in access_zone"}],
  "metrics": {"detection_latency_s":null,"false_advisories":0,"network_rtt_ms":null,"uplink_mbps":null,"network_label":null}
}
```
- `status` is `fresh`, `stale` (age above `config.stale_after_ms`) or `conflict`.
- `guard` is null or one of `signal_phase`, `dwell_and_queue`, `stale_or_conflict`, `crossing_risk`. It names the guard that last suppressed an advisory so the UI can say why nothing fired.
- `timeline` is the last 50 entries, oldest first. `kind` is one of `state`, `guard`, `alert`, `operator`, `diversion`, `system`.

### Incident
```json
{
  "id":"INC-001","state":"INCIDENT|RESPONSE|CLEARED","opened_t":95.0,"opened_by":"system",
  "urgency":"high","score":0.82,
  "factors":{"dwell":0.9,"queue":1.0,"crossing":0.4,"emergency_access":1.0},
  "zone":"access_zone","location":{"x":43.0,"y":50.0},
  "evidence":{"snapshot_uri":null,"telemetry":{"speed_series":[[70,31],[95,3]],"queue_series":[[70,2],[95,6]]}},
  "confirmed":false,
  "diversion":{"proposed":{"route":"east","nodes":["N_IN","E_IN","E_MID","E_J","DEST"],"polyline":[[43,100],[80,100]],"turns":["Head east on e1, 37 m"],"length_m":168},"rejected":[{"route":"west","reason":"ped_exposure on w3"}],"approved":false},
  "marshals_dispatched":false,
  "brief":"Short plain text: what, where, since when, evidence, suggested action. Never claims certainty it does not have."
}
```
Operator transitions: INCIDENT --confirm--> INCIDENT(confirmed) --approve_diversion--> RESPONSE --dispatch_marshals--> RESPONSE --clear--> CLEARED. `dismiss` is allowed from INCIDENT before confirm and returns the engine to NORMAL, logging a dismissed advisory. `approve_diversion` requires a proposed diversion. `dispatch_marshals` requires `approve_diversion` first. Illegal order returns 409.

### Eval result
```json
{"repeat":20,"label":"SYNTHETIC","scenarios":[{"id":"S2_stalled_vehicle","runs":20,"advisories":20,"expected_advisory":true,"detection_latency_s":{"min":0,"mean":0,"max":0},"false_advisories":0,"unverified_runs":0,"pass":true}],"totals":{"precision":1.0,"recall":1.0,"false_advisories":0,"detection_latency_s_mean":0}}
```
`pass` per scenario means it met `expect` in `scenarios.json` for every run. Latency is advisory time minus `ground_truth.incident_start_s`.

## Python API (track A). Only these names are public
```python
ujaga.config.load(path="sim/scenarios.json") -> Config           # .site .config .scenarios
ujaga.simulator.generate(scenario: dict, seed=1, jitter=False) -> Iterator[dict]   # events sorted by ts, 1 Hz track updates plus change events
ujaga.engine.Engine(config)                                       # .ingest(event: dict) -> None ; .snapshot() -> dict ; .action(incident_id, action) -> dict ; .reset()
ujaga.router.propose(site, blocked_edge_ids, ped_busy_edges, load) -> {"proposed":..., "rejected":[...]} | {"proposed":None,"rejected":[...]}
ujaga.evalharness.run(config, repeat=20) -> dict
```

## Console (track B). Files: `web/index.html`, `web/marshal.html`, `web/phone.html`, `web/app.css`, `web/js/*.js`
- Operator console `/`: header with the brand "U-Jaga!" and the SYNTHETIC label; scenario picker and start/stop with speed (1x, 5x); live map (inline SVG) drawing zones, road graph, vehicles, blocked lane highlight, proposed diversion polyline and rejected route with reason; state banner (NORMAL, WATCH, UNVERIFIED, INCIDENT, RESPONSE, CLEARED) with the active guard explained in words; input freshness tiles with ages; incident panel with urgency and the four factor bars, evidence (snapshot image if `snapshot_uri`, else a drawn telemetry sparkline of `speed_series` and `queue_series`), brief text, and buttons Confirm, Dismiss, Approve diversion, Dispatch marshals, Clear that enable only when legal; timeline list; metrics strip (detection latency, false advisories, network RTT, uplink); eval table with a "Run eval" button.
- Marshal page `/marshal`: mobile first (works at 320, 375, 414, 768 px). Polls `/api/marshal` every second. Shows "Standing by" until `active`, then urgency, location, an arrow-style route list from `route.turns`, stand points, and the brief. Large tap targets.
- Phone page `/phone`: measures RTT by timing 10 pings to `/api/netprobe/ping`, estimates uplink by timing a 512 KB POST to `/api/netprobe/upload`, lets the user type a network label (for example "U Mobile 5G" or "Wi-Fi"), then POSTs `/api/netprobe`. Optional "send camera frame" is out of scope.
- Design: ink-light neutral base, signal orange `#FF6A00` accent, status colours red (INCIDENT), amber (WATCH, UNVERIFIED), green (CLEARED, NORMAL). Monospace for timestamps. Every control has default, hover, focus, active and disabled states. No invented numbers anywhere. Visible keyboard focus. Reduced-motion respected.
- Must degrade gracefully when the server is down (clear "Disconnected" banner, auto-reconnect).
- Dev: `web/dev/mock-server.mjs` (Node, no dependencies) serves `web/` and fake `/api/*` from fixtures in `web/dev/fixtures/` so B can test without track A.

## Vision (track C). Files in `vision/`
- `vision/run_video.py --video PATH --calib calib.json [--server http://127.0.0.1:8765] [--fps 10] [--no-pace] [--stub] [--model yolo26n.pt] [--tracker bytetrack.yaml] [--evidence-dir evidence]`
  Reads frames, runs `model.track(frame, persist=True, tracker=...)` for vehicle classes, maps box bottom-centre to site metres with the homography from `calib.json`, computes speed from displacement over a smoothing window, and POSTs `track_update` events (and `frame_ref` events when it saves an evidence JPEG) to `/api/ingest`. Paces to real time unless `--no-pace`.
- `vision/calibrate.py --video PATH --out calib.json`: shows the first frame, user clicks 4 ground points then types the matching site metres, writes `calib.json` `{"image_points":[[x,y]x4],"site_points":[[x,y]x4]}`.
- `vision/homography.py`: pure-Python 4-point homography (8x8 solve) with tests, so `--stub` and tests need no numpy.
- `vision/stub_source.py`: generates fake detections (moving boxes, one that stops) so the whole path to `/api/ingest` can be tested without cv2 or a model.
- `vision/evidence.py`: ring buffer of recent frames, saves an annotated JPEG snapshot and a short clip when asked (needs cv2; lazy import).
- Stationarity: treat a vehicle as stationary when its smoothed displacement over `N` seconds is below a small threshold, not just by track id, because ids switch inside dense queues.
- Must print a clear message and exit 2 if cv2 or ultralytics are missing and `--stub` is not set.
- Tests: `python3 -m unittest discover -s vision/tests` using only the stdlib.
