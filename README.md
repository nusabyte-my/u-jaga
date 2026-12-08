# U-Jaga!

**Spot it. Prove it. Clear it.**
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
| Test where the signal can mislead | Six replayable scenarios, including a red light, a drop-off and a stale camera, that must *not* raise an incident |

## How it works

```
 camera / phone / simulator
        │  track_update events (JSON)
        ▼
 ┌──────────────┐    ┌───────────────┐    ┌──────────────┐
 │  Perception  │───▶│   Detector    │───▶│    Router    │
 │ YOLO+tracker │    │ rules + guards│    │ safe detour  │
 └──────────────┘    │ urgency score │    └──────────────┘
                     └───────────────┘
                             │ snapshot (SSE)
              ┌──────────────┼──────────────┐
              ▼              ▼              ▼
        Operator console  Marshal page   Phone 5G probe
```

1. **Monitor.** Vehicle positions and speeds arrive as timestamped events, in site metres. The console shows normal flow as calm: approach speed against baseline, queue length, signal phase, crossing status.
2. **Detect.** A rule-based detector watches the access zone. All three conditions must hold before an incident is raised: speed below a fraction of baseline, a vehicle stopped in the access zone longer than the dwell time, and a queue at or above the minimum. Every input's age is checked; a stale or conflicting source marks the situation **UNVERIFIED** and asks the operator instead of guessing.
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
| `ujaga/` | Core: simulator, detection engine, diversion router, geometry, config. Python standard library only |
| `web/` | Operator console, marshal page and phone 5G probe. Static HTML/CSS/ES modules, no build step, works offline |
| `vision/` | Fixed-camera video pipeline: homography calibration, tracking utilities, evidence ring buffer, YOLO adapter with a stdlib `--stub` mode |
| `sim/scenarios.json` | Site zones, road graph and the six demo scenarios |
| `docs/` | Brief, PRD, MVP plan, scenario spec, build contract and brand guide |
| `vision/tests/` | Unit tests for the vision pipeline |

## Getting started

Requires Python 3.11+. The core, web console and vision stub need only the standard library.

```bash
# vision pipeline on synthetic tracks, no camera needed
python3 vision/run_video.py --stub --no-pace --dry-run

# run the vision test suite
python3 -m unittest discover -s vision/tests -v
```

Real video needs extra packages (not required for the stub or tests):

```bash
pip install ultralytics opencv-python
```

See [`vision/README.md`](vision/README.md) for calibration, real-footage and server-posting instructions.

> **Status.** The core engine, web console and vision pipeline are built and unit-tested. The server entry point (`run.py`) and the end-to-end integration run are still in progress, so there is not yet a single command that starts the full demo. Progress is tracked in [`docs/MVP_PLAN.md`](docs/MVP_PLAN.md).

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
