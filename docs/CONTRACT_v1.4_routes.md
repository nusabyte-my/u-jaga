# CONTRACT v1.4: multiple routes (sites), multiple scenarios per route

Status: draft for build. Everything produced under this contract is SYNTHETIC (tier T3).
Layouts are representative demo layouts, not real places. No threshold is retuned for any route.

## Why
The demo showed one road (hospital ETD approach). Judges ask "does it work anywhere else?".
v1.4 adds more routes, each with its own geometry, road graph, ped exposure and scenarios,
and reports how the unchanged rules behave on them. It is a transfer test, not a tuning pass.

## Honest framing (binding on docs, UI copy and the eval report)
- Thresholds in `sim/scenarios.json` `config` are frozen. Route scenarios were authored after the freeze.
- Each route's baseline timers are calibrated on that route's own normal-only runs (same recipe as site 1).
- Report the first-run result per route, including misses and false alerts. Never edit `expect` or config to make a route pass.
  If a route scenario's `expect` turns out to be wrong by design (not by outcome), fix it only with a one-line note in the scenario `_note`.
- The generator is ours, so a pass shows the rules behave as specified on that layout. It is not accuracy on real roads.

## Data

`sim/scenarios.json` is unchanged and stays the default site `site-demo-01` (golden digests S1 to S9 must not change).

New file `sim/routes.json`:

```json
{
  "_note": "SYNTHETIC. Routes added in v1.4. Config comes from scenarios.json and is not overridden here.",
  "routes": [
    {
      "id": "site-mall-bay-02",
      "name": "Representative mall loading-bay service road (demo layout, not a real mall)",
      "short": "Mall bay",
      "kind": "service_road",
      "site":   { "id": "...", "name": "...", "units": "...", "zones": {...}, "stop_line_y": 0, "road_graph": {...} },
      "layout": { ... see Layout ... },
      "scenarios": [ { "id": "R2_S2_stalled_vehicle", ...same fields as scenarios.json scenarios... } ]
    }
  ]
}
```

Rules for a route `site`:
- Same zone ROLE names as site 1 where they apply: `queue_zone`, `access_zone`, `handover_zone`, `crossing_zone`, `junction_box`.
  `handover_zone` and `crossing_zone` are optional; the engine must not assume they exist.
  `access_zone.critical_access` is true only for a real emergency-access lane (hospital routes). Mall and hub routes set it false or omit it.
- Zone polygons are axis-aligned rectangles in metres, +y is north, the monitored approach flows south (-y). Do not overlap zones except where site 1 does.
- `road_graph` has a main edge `main` from the monitored entry node to the junction node, at least one alternative path with at least 2 edges, and `ped_exposure` set on edges that pass a pedestrian zone.
  Node and edge ids may differ from site 1. Code must not hard-code `N_IN`, `J`, `DEST` or `main`; read them from the graph (the router already takes `site` and `blocked`).
- Each route has its own `id`. Scenario ids are `R<n>_<name>` and unique across all files.

### Layout (replaces the hard-coded constants in `ujaga/simulator.py`)
Every key is optional; a missing key falls back to the existing module constant, so site 1 output stays byte-identical.

```
site_id, camera_id, sensor_id
lane_x                 centre x of the approach lane
queue_y_bottom         stop line y (queue starts above it)
queue_y_top            far end of the queue
stall_y                stalled vehicle y, inside access_zone
stop_line_vehicle_y    lead vehicle waiting at red
handover_xy            [x, y] of the vehicle standing in the handover bay
follower_y             [y, y] of vehicles queued behind it
bypass_start_y, bypass_end_y, bypass_offset_m, bypass_swing_m, bypass_speed_kmh
zone_breaks            {"access_bottom_y": 44, "crossing_bottom_y": 38}   (used by the y -> zone mapping)
gate_edge_zone         name of the pedestrian zone fed by `school_gate_ped_busy_on_edge` (default "school_gate")
crossing_zone_name     default "crossing_zone"
```

The loader copies the route `layout` and `site_id` into every scenario of that route as `scenario["layout"]` and `scenario["site_id"]`,
so `simulator.generate_timed(scenario, ...)` needs no new argument. Scenarios of site 1 get `site_id` = `site-demo-01` and no `layout`.

## Routes to author (4 new, 5 total with site 1)

| id | short | kind | what makes it different |
|----|-------|------|--------------------------|
| site-demo-01 | Hospital A | emergency_approach | existing |
| site-hospital-b-03 | Hospital B | emergency_approach | wider approach, two alternative paths, one passes a school gate, critical access true, longer queue room |
| site-mall-bay-02 | Mall bay | service_road | shorter approach, loading bay (handover) is normal and long, no crossing, critical access false, one alternative path |
| site-hub-dropoff-04 | Transit hub | dropoff_kerb | long legitimate drop-offs, heavy pedestrians, handover zone large, tests false-alert resistance |
| site-junction-05 | Junction arm | signalised_arm | no handover zone, long red phases, queue spill-back, crossing right at the stop line |

Each new route needs these scenarios (ids `R<n>_...`, `n` = 2..5 in the order of the table above, so hospital B is R3, mall R2, hub R4, junction R5):
1. `normal_flow` (no incident, used for baseline calibration; same role as S1)
2. `stalled_vehicle` (true incident; same role as S2)
3. `red_light_pause` (no incident; same role as S3)
4. `dropoff_pause` (no incident; a legitimate stop inside the handover or kerb area; for the junction route use a legitimate stop at the stop line)
5. `short_blockage` (vehicle stops about 15 s, others steer around; no incident; same role as S9)
6. `stale_or_conflicting_feed` (same role as S5) OR `diversion_crossing_risk` (same role as S6). Do at least one of each across the whole set.
7. `prolonged_lone_stall` (same role as S10, 160 s)
Hub and junction also get `queue_leader_waits` (same role as S8). 7 or 8 scenarios per route, 29 total.
Use the same scenario field names and `expect` shapes as `sim/scenarios.json`. Copy a site 1 scenario and change geometry-dependent numbers only.
All these route scenarios are non-heldout; mark them `"group": "transfer"`.

## Code changes (core)

`ujaga/config.py`
- `Config.sites`: dict `site_id -> route meta` (`id`, `name`, `short`, `kind`, `site`, `layout`). Includes `site-demo-01`.
- `Config.scenarios` stays the site 1 list only (existing tests rely on it). New `Config.all_scenarios` has everything. `Config.scenario(id)` searches all.
- `Config.for_site(site_id)` returns a Config whose `site` and `scenarios` belong to that site (`config` shared). Unknown id raises `ValueError`.
- `load()` reads `sim/routes.json` if it exists next to `scenarios.json`. A missing file means site 1 only. Validate: unique ids, zone polygons are 4-point rectangles, route has `main`-style entry edge, every scenario has the fields site 1 scenarios require.

`ujaga/simulator.py`: read constants from `scenario.get("layout")` with module constants as defaults; `SITE_ID`, `CAMERA_ID`, `SENSOR_ID` from layout. `_zone_for_y` takes breaks from layout. Existing golden digests for S1 to S9 and S10 must not change.

`ujaga/engine.py` and `ujaga/router.py`: remove any site 1 constant (node names, `main` edge, x range 38..48, the `school_gate` literal) in favour of site data. Missing optional zones (`handover_zone`, `crossing_zone`) must not raise.
Urgency `emergency_access` component uses `access_zone.critical_access` of the active site (already so: verify).

`ujaga/evalharness.py`, `ujaga/baselines.py`: `run(cfg, repeat=..., site_id=None)`; `site_id=None` is site 1 (unchanged output). `run_routes(cfg, repeat)` returns `{"sites": {site_id: result}, "summary": [...]}`, with each route calibrated on its own normal runs. Result shape per route is the existing shape plus `site_id`, `short`, `kind`.

`ujaga/server.py`
- `GET /api/sites` -> `{"default": "site-demo-01", "active": "...", "sites": [{"id","name","short","kind","scenario_count","critical_access"}]}`
- `GET /api/site` unchanged shape, plus optional `?site_id=`; with no argument it returns the ACTIVE site; response gains `"site_id"` at top level.
- `GET /api/scenarios` entries gain `site_id`, `site_short`, `group` ("regression" | "heldout" | "transfer"). Order: site 1 first, unchanged.
- `POST /api/scenario/start` {scenario_id, ...}: if the scenario belongs to another site the server switches the active site first (fresh engine state, same effect as stop plus reset), then starts. The response and `/api/state` snapshot carry `site_id`. Switching while a replay is running stops it first. Beacon, SSE and storage keep working across a switch.
- `POST /api/eval/run` body may carry `"site_id": "<id>"` or `"all"`. `all` returns the `run_routes` shape. Same repeat cap (50), and "all" is capped at repeat 10 to bound the time.
- `GET /api/eval` returns the last result of whichever kind was run.
- Ingest from a real camera is unchanged: it goes to the active site. Events carrying a different `site_id` than the active one are rejected with a clear 400 (do not silently mix sites).

Storage (memory and postgres): incidents already carry `site_id`; verify nothing assumes `site-demo-01`.

## Web
- A route selector (select or segmented list) near the scenario picker. Choosing a route filters the scenario list to that route and, on start, the map redraws from `/api/site` (the map is already generic; fix any assumption of `main`, `N_IN`, `access_zone` existing).
- Scenario list is grouped by route, with a group label (Regression, Held-out, Transfer) and the existing SYNTHETIC label. No new metrics invented.
- The eval panel can run "this route" or "all routes" and shows the per-route summary table with the freeze note: "Thresholds frozen on Hospital A; other routes are a transfer test."
- Marshal and phone pages use `/api/site` of the active site; no hard-coded geometry.
- All 8 component states for any new control (default, hover, focus-visible, active, disabled, loading, error, empty). Touch targets at least 44 px. Respect `prefers-reduced-motion`.

## Video
- `tools/render_video.py --scenario <id>` renders any route scenario from the route's `site` polygons and `layout`. Output goes to `footage/synthetic/` as now (mp4 is gitignored).
- `vision/tracking_utils.py` and `tools/video_eval.py` take the zones of the scenario's site.
- Uploaded real footage (`ujaga/videojobs.py`) keeps its current single-calibration behaviour; routes do not apply. State that in `docs/CONTRACT_v1.4_routes.md` under Limits once confirmed.

## Tests
- Counts are derived from config, never hard-coded.
- New: `tests/test_routes.py` (loader validation, `for_site`, simulator determinism per route, site 1 digests unchanged, engine runs every route scenario without exceptions, server `/api/sites`, site switch on start, cross-site ingest rejected, eval `run_routes` shape).
- `tools/e2e.py` counts scenarios from both files.
- Node: `web/dev/check.mjs --mock` gains route checks; `web/dev/mock-server.mjs` serves `/api/sites` and a second site.

## Limits (state in docs, deck text and the UI)
- SYNTHETIC layouts, our own generator, thresholds frozen on Hospital A.
- First-run results are recorded as they come, including failures. They are not a claim of accuracy.
- Uploaded real footage is single-calibration.
- No real road, camera, 5G or driver behaviour is represented.


## Results (first run)

See `docs/ROUTES_RESULTS.md`. Summary: all 30 route scenarios met their `expect` on the first run, U-Jaga! raised 0 false alerts on the route normal runs,
and the global timer missed half the stall runs on the Transit hub (its calibrated T is 129 s). Nothing was retuned. A clean pass was expected from our own generator and is not evidence of accuracy.

## Implementation notes
- 30 route scenarios were authored (the plan said 29): Hospital B has no stale-feed scenario, Mall bay and Transit hub have one, Transit hub and Junction arm add `queue_leader_waits`.
- `short_blockage` on routes is a no-incident scenario (vehicle stops about 15 s and others steer around). Hospital A's S9 is an incident scenario; the roles differ on purpose and the table in `ROUTES_RESULTS.md` should not be compared row-for-row with S9.
- Uploaded real footage (`ujaga/videojobs.py`) keeps its single calibration; routes do not apply to it.
