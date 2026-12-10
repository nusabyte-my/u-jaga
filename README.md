# U-Jaga!

**Spot it. Verify it. Clear it.**
*Jaga simpang, jaga nyawa.*

U-Jaga! watches a junction, building entrance or transport-hub approach over a 5G link, detects a stalled vehicle blocking critical access, and gives a site security or traffic team a verified, location-specific alert with evidence. It then proposes a safe diversion and dispatches ground marshals from one console.

It is built to avoid crying wolf: red lights, drop-offs and stale or conflicting sensors are handled explicitly, so routine congestion never becomes a false alarm.

> AI NXT 2026 hackathon submission — U Mobile EIP x KrackedDevs x Tencent Cloud
> **Track:** Challenge 02 / Vehicles / AI & 5G — [Safer Urban Mobility and Incident Detection](https://krackeddevs.com/ainxt/challenges/urban-mobility)

---

## The track

> How might we use AI and 5G to detect unsafe vehicle behaviour or traffic incidents and deliver timely, location-specific alerts that support safer vehicle movement and coordinated responses?

The brief asks teams to detect a selected vehicle-safety issue, turn vehicle and traffic data into actionable incident alerts, and give teams the location, circumstances and evidence to verify an incident and coordinate a response. U-Jaga! addresses the brief's illustrative scenario: **a stalled vehicle obstructs a critical lane**, speeds drop, a queue grows, and the team must separate a genuine hazard from an ordinary slowdown.

| Brief requirement | How U-Jaga! answers it |
|---|---|
| Detect a safety issue from relevant data | Obstructed-access detection from vehicle tracks: slowdown vs baseline, a vehicle stationary in the access zone beyond a dwell time, and a queue at or above a minimum length |
| Distinguish genuine concerns, minimise false alarms | Four guards: signal phase, dwell and queue, stale or conflicting inputs, and pedestrian-crossing risk on any proposed diversion |
| Give teams what they need to verify, assess and coordinate | Incident timeline, live site map, evidence snapshots, an explainable urgency score, and a marshal dispatch flow |
| Test where the signal can mislead | Nine replayable scenarios, including a red light, a drop-off, a long patient handover, a queue leader and a stale camera, that must *not* raise an incident |

## How it works

```mermaid
flowchart TD
    subgraph FEED["Input feeds"]
        CAM["Camera / video clip<br/>(real, staged or synthetic footage)"]
        SENS["Roadside sensor +<br/>signal phase"]
        STUB["Stub source<br/>(no cv2 needed)"]
    end

    CAM --> VP
    SENS --> ING
    STUB --> VP

    subgraph VISION["vision/ (run_video.py)"]
        VP["ffmpeg_source<br/>decode frames"] --> CH["camera_health<br/>dark / covered / frozen?"]
        CH -->|healthy| DET["blob_detector<br/>detections"]
        CH -->|unhealthy| HOLD["withhold detections<br/>feed age climbs to STALE / LOST"]
        DET --> TRK["centroid_tracker<br/>tracks per frame"]
        TRK --> HOM["homography<br/>pixels -> lane metres"]
        HOM --> EVT["events<br/>track_update, signal_phase,<br/>camera_status"]
    end

    EVT -->|"POST /api/ingest"| ING

    subgraph CORE["ujaga core"]
        ING["server.py<br/>ingest_batch"] --> ENG["engine.py<br/>per-tick evaluation"]
        ENG --> GUARDS{"guards<br/>red at stop line · not head of queue ·<br/>handover bay · stale/conflict · crossing"}
        GUARDS -->|"queue: dwell 20 s + queue 4 + slow 10 s"| INC
        GUARDS -->|"bypass: dwell 30 s + 2 passers in 30 s"| INC
        GUARDS -->|"prolonged: 60 s, or 40 s with no<br/>hazard lights, at head of lane"| INC
        GUARDS -->|guarded| SM
        INC["INCIDENT opened<br/>urgency score"] --> SM["state machine<br/>NORMAL -> WATCH -> UNVERIFIED<br/>-> INCIDENT -> RESPONSE -> CLEARED"]
        SM --> ROUTER["router.py<br/>Dijkstra diversion<br/>rejects busy / pedestrian risk"]
        SM --> ALERTS["alerts + marshal dispatch"]
    end

    subgraph OPS["Operations"]
        OP["Operator<br/>confirm / dismiss(reason) /<br/>approve diversion / clear"]
        MAR["Marshal<br/>en_route -> on_scene -> lane_clear"]
        DB[("storage<br/>Memory or Postgres")]
        HS["/api/hotspots<br/>incidents + dismissals per zone"]
    end

    SM --> OP
    ALERTS --> MAR
    OP --> DB
    MAR --> DB
    SM --> DB
    DB --> HS

    subgraph UI["web/"]
        CON["Console /,<br/>map, panels, hotspots"]
        MUI["Marshal page /marshal"]
        PUI["Phone page /phone<br/>5G probe"]
    end
    DB --> CON
    DB --> MUI
    PUI -->|"/api/netprobe"| ING
    CON -->|"/api/stream (SSE)"| ING

    subgraph EVALH["sim/ + evalharness.py"]
        SCN["scenarios.json<br/>S1-S10 regression, H1-H6 held-out"] --> SIM["simulator.py<br/>1 Hz ticks, jitter"]
        SIM --> ENG
        ENG -.->|replayed readings| EH["evalharness.py<br/>per-arm recall, false alerts, latency"]
        BAS["baselines.py<br/>zone timer / global timer"] --> EH
        EH --> TABLE["eval table + note"]
    end
```

1. **Monitor.** Vehicle positions and speeds arrive as timestamped events, in site metres. The console shows normal flow as calm: approach speed against baseline, queue length, signal phase, crossing status.
2. **Detect.** A rule-based detector watches the access zone. An incident is raised when a head-of-lane vehicle is stopped long enough: the queue rule needs a 20 s dwell, 4 queued vehicles and 10 s of slowed approach; the bypass rule needs a 30 s dwell and 2 vehicles steering around it; the lone-stop rule needs 60 s, or 40 s when the vehicle is not signalling hazard lights (a drop-off signals them, a breakdown usually does not). Every input's age is checked; a stale or conflicting source marks the situation **UNVERIFIED** and asks the operator instead of guessing.
3. **Coordinate.** The operator confirms the incident. The router proposes a detour over the site road graph and rejects any route with high pedestrian exposure or insufficient capacity, recording the reason. The operator approves, dispatches marshals, and clears the lane once safe.

### Incident states

`NORMAL → WATCH → INCIDENT → RESPONSE → CLEARED`, with `UNVERIFIED` as a side state when inputs are stale or disagree.

### Where AI is used

- **Perception.** An object detector and tracker (YOLO with ByteTrack) finds and follows vehicles in fixed-camera footage, mapped to site metres by a 4-point homography.
- **Decision support.** Detection is rule-based on purpose: it is measurable and cannot hallucinate an incident. An explainable urgency score shows its factors to the operator.
- **Routing.** Shortest safe path under pedestrian-exposure and capacity constraints.
- **Language (optional).** An LLM may draft the incident brief. It never decides whether an incident exists.

### Where 5G fits

- A phone on a real U Mobile 5G SIM acts as a movable sensor and sends events to the server over the mobile link.
- The phone page measures round-trip time and uplink on that link, labelled with the network name, so latency is a measured number and not a claim.
- Edge processing sends events and short evidence clips rather than continuous video, which is where uplink capacity is spent best.

## Repository layout

| Path | What it holds |
|---|---|
| `ujaga/` | Core: simulator, detection engine, diversion router, server, storage, geometry, config. Python standard library only |
| `web/` | Operator console, marshal page and phone 5G probe. Static HTML/CSS/ES modules, no build step, works offline |
| `vision/` | Fixed-camera video pipeline: homography calibration, tracking utilities, evidence ring buffer, YOLO adapter with a stdlib `--stub` mode |
| `sim/scenarios.json` | Site zones, road graph and the nine demo scenarios |
| `docs/` | Brief, PRD, MVP plan, scenario spec, build contract and brand guide |
| `run.py` | Server entry point. Serves the console and the API, replays scenarios |
| `tests/` | Unit tests for the core: engine, simulator, router, geometry, HTTP, actions, eval, storage |

## Getting started

Requires Python 3.11+. Everything below uses only the standard library.

### Run the demo

```bash
python3 run.py
```

Open http://127.0.0.1:8765 for the operator console. The server starts the baseline scenario (`S1_normal_flow`) at launch and replays it in real time; all data is synthetic and labelled so on screen.

```bash
python3 run.py --scenario S2_stalled_vehicle   # start on any scenario
python3 run.py --scenario S2_stalled_vehicle --port 9000 --host 0.0.0.0
python3 run.py --no-sim                         # wait for /api/scenario/start or /api/ingest
```

| Page | URL |
|---|---|
| Operator console | `/` |
| Marshal page | `/marshal` |
| Phone 5G probe | `/phone` |

Scenarios can also be started from the console or over the API:

```bash
curl -X POST http://127.0.0.1:8765/api/scenario/start -d '{"scenario_id":"S2_stalled_vehicle","speed":5}'
```

### Run the tests

```bash
python3 -m unittest discover -s tests -v          # core
python3 -m unittest discover -s vision/tests -v   # vision pipeline
```

### Vision pipeline without a camera

```bash
python3 vision/run_video.py --stub --no-pace --dry-run   # synthetic tracks as JSON lines
python3 vision/run_video.py --stub --server http://127.0.0.1:8765   # post to a running server
```

Real video needs extra packages (not required for the stub or tests):

```bash
pip install ultralytics opencv-python
```

See [`vision/README.md`](vision/README.md) for calibration and real-footage instructions.

### Scenarios

| ID | What it shows |
|---|---|
| `S1_normal_flow` | Baseline: 31 km/h, lanes and crossing clear. No alert |
| `S2_stalled_vehicle` | A stalled car blocks the access lane; speed drops, six vehicles queue; advisory with evidence and urgency |
| `S3_red_light_pause` | Guard: a red-light wait of six queued vehicles does not raise an incident |
| `S4_dropoff_pause` | Guard: a 25 s drop-off shows WATCH, no advisory |
| `S5_stale_conflicting_sensor` | Guard: a 12 s old camera disagrees with a roadside sensor; marked UNVERIFIED, human confirmation needed |
| `S6_diversion_crossing_risk` | Shortest detour passes a busy school gate and is rejected; a safe east route is proposed |
| `S7_handover_long` | Guard: a 90 s stop at the patient handover bay shows WATCH, never an advisory |
| `S8_queue_leader_waits` | Guard: a lead vehicle waits at the handover bay while two queue behind it; no advisory |
| `S9_short_blockage` | A 45 s stall with the lane clear and vehicles steering around it is caught through the bypass path |
| `S10_prolonged_lone_stall` | A 160 s lone stall, no queue, nobody passes; caught through the prolonged-stop path |
| `H1`-`H6` | Held-out scenarios, written after thresholds were frozen; reported separately with misses included |

The eval also scores two commodity baselines (a zone timer and a global timer, calibrated on normal runs only) against U-Jaga! on the same runs. All results are synthetic. Start the server with `./dev.sh` and press **Run eval** in the console.

> **Status.** Core, console, server, storage and vision pipeline are built and unit-tested (run `./dev.sh test` for the current count). Real-footage vision, the phone measurement on a live U Mobile 5G SIM, and the final eval run are still open. Progress is tracked in [`docs/MVP_PLAN.md`](docs/MVP_PLAN.md).

## What is real and what is synthetic

- Every number produced by the simulator is **SYNTHETIC** and is labelled so on screen and in the deck.
- Targets and thresholds are assumptions until measured by the eval harness. We do not quote accuracy or latency figures that have not been measured.
- No claim of production readiness or a live U Mobile network integration.
- No licence-plate recognition, no face recognition, no identity storage.
- No automatic traffic-signal control. A human approves every advisory and diversion.

## Non-goals for the MVP

Speeding and wrong-way detection are roadmap, not MVP. See the PRD for the full list.

## Team and docs

| Role | Owns |
|---|---|
| Lead and Draft Owner | Submission, scope calls, final freeze |
| Core and backend | Simulator, engine, router, server, eval |
| Frontend | Console, marshal page, phone page |
| Vision and field | Footage, calibration, real video path, 5G measurements |
| Pitch and design | Deck, demo script, brand |

- [Product requirements](docs/PRD.md)
- [MVP plan and demo script](docs/MVP_PLAN.md)
- [Scenario spec](docs/SCENARIO_SPEC.md)
- [Build contract](docs/CONTRACT.md)
- [Brand guide](docs/BRAND.md)
- [Brief and judging rubric](docs/BRIEF.md)

---

AI NXT 2026 · U Mobile EIP · KrackedDevs · Tencent Cloud
