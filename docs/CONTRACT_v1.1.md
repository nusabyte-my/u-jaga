# U-Jaga! contract addendum v1.1 (ClearLane adoptions)

Additive only. Everything in `docs/CONTRACT.md` stays true. No existing field, endpoint or scenario expectation (S1 to S6) may change. Source of the ideas: `docs/research/phase1-decision.md`.

Two tracks build against this file at the same time. Do not change it; report ambiguities instead.

| Track | Owns | Must not touch |
|---|---|---|
| D core | `ujaga/`, `tests/`, `sim/scenarios.json` (additive edits only), `run.py` | `web/`, `vision/`, `docs/` |
| E web | `web/` | everything else |

## 1. Framing: hospital ETD approach lane
Same engine, concrete user. Display names only; ids and logic names stay.
- `site.name` (new): `"Representative hospital ETD approach (demo layout, not a real hospital)"`.
- Every zone may carry a `label` (new, optional, display only):
  - `access_zone` -> `"L  ETD approach lane"`
  - `handover_zone` -> `"H  Patient handover spot"` (new zone, below)
  - `queue_zone` -> `"B  Waiting queue"`
  - `crossing_zone` -> `"Pedestrian crossing"`
- New zone `handover_zone`, `role: "handover"`, `never_alerts: true`. A camera cannot tell a patient transfer from a stall, so H is shown on the map and in WATCH but never raises an advisory. Place it as a bay beside the approach lane, not overlapping `access_zone`. Add it to `site.zones` in `sim/scenarios.json`.
- Evidence tier on every snapshot (new): `tier`: `"T3"` for SYNTHETIC, `"T2"` for STAGED, `"T1"` for REAL. UI shows the word as well: "T3 simulation", "T2 staged test", "T1 real footage".

## 2. Feed health (STALE and FEED LOST)
Snapshot gets (new):
```json
"feed": {"status": "ok|stale|lost", "age_ms": 0, "since_s": null, "text": "Cannot confirm lane is clear"}
```
- `ok`: newest camera input age <= `config.stale_after_ms` (3000).
- `stale`: age above that, up to `config.feed_lost_after_ms` (new, 10000).
- `lost`: age above `feed_lost_after_ms`.
- While `stale` or `lost`, the engine state is **never NORMAL**: it is `UNVERIFIED` with `guard: "stale_or_conflict"`, `feed.text` set to `"Cannot confirm lane is clear"` (stale) or `"FEED LOST"` (lost). Any advisory raised in these states carries `incident.unverified: true`.
- Applies in sim (scenario S5 and any camera.stale_from_t) and in live ingest (no camera event within the thresholds). Idle server with no source must not claim a feed fault: `feed.status` is `"ok"` with `age_ms: null` and `text: null` when no source has ever connected.

## 3. Alert age
- `incident.age_s` (new): seconds since `opened_t` on the engine clock, refreshed in every snapshot while the incident is open.
- Every timeline entry already has `t`; add `age_s` is not needed there.

## 4. Baseline arms in the eval (the "isn't this just a timer?" answer)
Two commodity baselines run on the same event streams as U-Jaga!:
- `zone_timer`: raise an alert when any vehicle is stationary in `access_zone` for `T_L` seconds. `handover_zone` and `queue_zone` are silent.
- `global_timer`: raise an alert when any vehicle is stationary in **any** monitored zone (access, queue, handover) for `T_G` seconds.

Calibration rule (no peeking at the test set): compute each timer's limit from **normal-only calibration runs** as `max(observed normal stationary dwell) + margin`, margin from `config.baseline_margin_s` (new, default 5). Calibration seeds 1 to 10; reported test seeds 1000 to 1019 (as today). The incident scenarios are never used to set T. Report the calibrated T values.

`POST /api/eval/run` and `GET /api/eval` result gains (new, additive):
```json
"arms": {
  "ujaga":        {"label": "U-Jaga!",     "recall": 1.0, "false_alerts": 0, "false_alerts_per_normal_run": 0.0, "latency_s": {"min": 0, "mean": 0, "max": 0}},
  "zone_timer":   {"label": "Zone timer",  "T_s": 30.0, "recall": 1.0, "false_alerts": 0, "false_alerts_per_normal_run": 0.0, "latency_s": {"min": 0, "mean": 0, "max": 0}},
  "global_timer": {"label": "Global timer","T_s": 30.0, "recall": 1.0, "false_alerts": 0, "false_alerts_per_normal_run": 0.0, "latency_s": {"min": 0, "mean": 0, "max": 0}}
}
```
and each entry of `scenarios[]` gains `arms: {ujaga: {advisories, false_alerts, latency_s}, zone_timer: {...}, global_timer: {...}}`. Values above are shapes, not results. If a timer ties or beats U-Jaga! on a metric, the data says so. Do not tune to win, and do not hide a tie.

Also add `eval.note` (string, new): one honest sentence describing the result generated from the numbers (for example "Zone timer matches U-Jaga! on recall; it raised N false alerts on queue and handover scenarios"). It must be computed from the numbers, never hard-coded.

## 5. Three new scenarios (additive; S1 to S6 unchanged)
Added to `sim/scenarios.json` `scenarios[]`, listed after S6. Same parametric format.
| id | Stage | What happens | Expect |
|---|---|---|---|
| `S7_handover_long` | 4 | Vehicle stops at H for 90 s (legitimate patient handover), small queue, then leaves | No advisory. State WATCH with `guard: "handover_zone"` (new guard name). Never INCIDENT |
| `S8_queue_leader_waits` | 4 | Lead vehicle waits at H about 40 s while two vehicles queue behind it in the approach lane | No advisory from U-Jaga!. The tuned zone timer flags the queued vehicles if its T_L is shorter than the wait, which is the point of the comparison |
| `S9_short_blockage` | 2 | A vehicle stalls in the approach lane for about 45 s, lane ahead clear, 2 or more vehicles steer around it, queue stays below `queue_min_vehicles` | Advisory via the new bypass path (section 6), within `max_latency_s` of the stall |

Scenario file additions: `expect.guard` may be `"handover_zone"`. Track D chooses vehicle counts and timings so the scenarios mean what the table says, and documents them in `demonstrates`.

## 6. Bypass path (early detection)
Our current rule needs `queue >= queue_min_vehicles`, so an early stall with no queue is missed. Add a second route to INCIDENT:
- A stationary track in `access_zone` for at least `config.bypass_dwell_s` (new, start at 30), **and** the lane ahead is clear, **and** at least `config.bypass_min_vehicles` (new, 2) other tracks passed around it (moved through the access zone while it stood still) within the last `bypass_window_s` (new, 30).
- Existing guards still run first: red phase, handover zone, stale or conflicting input all suppress it.
- Incident gets `via: "queue" | "bypass"` (new field) and the brief says which evidence triggered it.
- Hard constraint: S4 (25 s drop-off with hazards) must stay quiet, and S3 must stay quiet. Do not use `hazard_lights` as the discriminator (a camera cannot reliably see them). If S4 would fire, raise `bypass_dwell_s`, and report the final value. All thresholds are assumptions, label them so.

## 7. Clip uplink probe (phone page)
`POST /api/netprobe` accepts optional extra fields and surfaces them in `snapshot.metrics` (new keys, null when absent):
```json
{"rtt_ms": 12.5, "uplink_mbps": 40, "network_label": "U Mobile 5G",
 "upload_p50_ms": 410, "upload_p95_ms": 620, "upload_runs": 20, "upload_failures": 0, "payload_kb": 3072}
```
Metrics keys: `upload_p50_ms`, `upload_p95_ms`, `upload_runs`, `upload_failures`, `payload_kb`. Existing netprobe behaviour and DB storage are unchanged; the extra fields are not stored in Postgres (no migration).
The existing `POST /api/netprobe/upload` is reused to send the payload. Cap accepted body size at 8 MB and return 413 above that.

## 8. UI requirements (Track E)
Build against fixtures in `web/dev/fixtures/` that you extend per this file. All new fields must be optional in the UI: if the server does not send them, nothing breaks and nothing is invented.
- **Header:** show `site.name` under the brand when present. Show the tier chip (`tier` plus its word).
- **Map:** draw `handover_zone` as a bay with its label and a small "never alerts" note. Use `zone.label` for zone names when present, else the existing names.
- **State banner:** for `feed.status` stale show amber "Cannot confirm lane is clear" with the age; for lost show red "FEED LOST". Never green while stale or lost. New guard text for `handover_zone`: "Patient handover spot: shown, never alerts. The guard judges intent."
- **Incident panel:** show "Alert age N s" from `incident.age_s`, updating live, and `via` ("Raised via queue" or "Raised via bypass: vehicles steering around"). If `incident.unverified`, show an "Unverified" tag.
- **Eval table:** add an arms comparison: one row per scenario, columns U-Jaga!, Zone timer, Global timer, each showing advisories and false alerts and latency; a totals row with recall, false alerts per normal run, and the calibrated T for each timer; render `eval.note` under it. Highlight nothing as a winner by colour alone; show text.
- **Phone page:** add "Clip uplink test": payload size selector (1, 3, 5 MB), runs selector (5, 10, 20), sequential uploads to `/api/netprobe/upload`, p50, p95, failures; then POST the new fields to `/api/netprobe`. Clearly say it measures the link from this phone to this server, and that Wi-Fi vs 5G needs two runs with different network labels. Keep the 44 px targets.
- Keep the dark design system in `docs/DESIGN.md`: eight states, icon + word + colour, no italic headings, no network assets. Re-run the anti-slop gate on the incident and eval screens and report the six scores.
- Do not edit `ujaga/` or the Python server. If the real server (`python3 run.py --no-sim --port 8791`) is already updated by Track D when you finish, cross-check against it; otherwise state that you only checked against the mock.
