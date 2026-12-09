# Plan review: quick wins, stack, database, optimisation

Written Tue 8 Dec 2026, evening. Everything marked "measured" was run on this machine. Everything synthetic stays labelled synthetic.

## 1. Where we are against the plan
| Plan item | Plan said | Reality now |
|---|---|---|
| Core, console and vision built | Tue evening | **Done.** the core and vision suites pass (`./dev.sh test`). End-to-end checks pass, including a live stub feed with STALE then FEED LOST |
| Integration run | Wed 9:00 to 11:00 | **Done early** |
| Eval numbers | Wed evening | **Have them.** 9 scenarios x 20 jittered runs, three arms. U-Jaga! 60/60 recall, mean latency about 25 s. Zone timer 59/60 at about 41 s. Global timer 20/60 at about 99 s. All arms 0 false alerts (timers are calibrated on the same scripted normal scenarios). All synthetic |
| JEBAT v9.0.0 in workspace | Original ask | **Done.** `.jebat/INSTALL.md`, version 9.0.0, commit `bc667d6` |

The risk has moved. Code is no longer the main risk. The remaining risks are real footage, the 5G measurement, the deck and the rehearsal.

## 2. Gaps found in our own plan
1. **The eval is self-graded.** The simulator and detector were written together, so 100% recall shows the rules behave as designed. It does not show accuracy on real roads. Say so in the pitch, and add at least one real or staged clip through the video path so one number is not synthetic.
2. **The real video path has never run.** `cv2` and `ultralytics` are not installable in the build sandbox. Expect small fixes on its first run on your laptop. This is the highest-value thing to try tonight.
3. **UNVERIFIED has no operator action.** PRD user story 4 says the operator confirms. The console shows the banner and stale inputs only. Either add a small "mark verified or dismiss" action, or reword the story to "the system holds back and asks for a human". The honest, cheap option is rewording.
4. **Urgency sits exactly on a band edge.** In S2 and S6 the score is 0.70 when the advisory opens, which is the boundary of "high". It rises as dwell grows, so the final urgency is high in all 300 runs. For a steadier first impression, normalise dwell slightly faster or weight the crossing a little more, then re-run the eval and report the new numbers.
5. **Sustainability has no sourced number.** The PRD gives a formula only. Keep it that way unless someone finds a source for idle fuel rate.
6. **The deck does not exist yet.** It is 5% of the score by itself, but the demo story depends on it.
7. **Live and simulated data cannot mix.** The server returns 409 when live events arrive during a simulation. That is correct, but the demo must stop the scenario before starting the video feed. Put it in the rehearsal script.

## 3. Quick wins, in order
| # | Win | Time | Why |
|---|---|---|---|
| 1 | Run the video path on one real or staged clip (`pip install ultralytics opencv-python`, calibrate, run) | 1 to 2 h | Turns a simulated claim into a real one. Biggest credibility gain |
| 2 | Open `/phone` on a U Mobile 5G phone, then again on Wi-Fi, save both results | 15 min | The only real 5G number we can honestly show |
| 3 | Dark restyle per `docs/DESIGN.md` (in progress) | done by morning | Looks like a control room, passes accessibility checks |
| 4 | Deck slides 1 to 3 and 9 tonight | 1 h | Unblocks the story |
| 5 | Record the 3-minute backup demo from the console at 5x | 20 min | Insurance against venue Wi-Fi or a crash |
| 6 | One start command: `python3 run.py` (already works offline) plus optional `docker compose up -d db` | done | Anyone on the team can run it |
| 7 | Add `DATABASE_URL` history view (in progress) | small | Shows incident history persists, optional |

## 4. Stack, final recommendation
| Layer | Choice | Why |
|---|---|---|
| Core and API | Python standard library (`http.server`, SSE, threads) | Zero installs, offline-proof, passes its tests. A venue laptop needs only Python |
| Detector and router | Our own rule engine, own Dijkstra | Explainable, measurable, no hallucination |
| Vision | Ultralytics YOLO with ByteTrack, OpenCV | Current documented tracking API, runs on CPU with the nano model |
| Database | **PostgreSQL 18** (schema tested, optional, falls back to memory) | Durable incident and audit history, constraints enforce the operator order |
| Web | Static HTML, CSS, ES modules, inline SVG | No build step, nothing to break at the finale |
| Video transport (roadmap) | MediaMTX with RTSP and WebRTC/WHIP | Fits a 24/7 camera. Not needed for the demo |
| Tencent | CodeBuddy for building (keep prompt screenshots), Hunyuan optional | Meets the tool requirement, LLM never decides |

**Why not FastAPI or Next.js now:** neither adds anything the judges can see in 40 hours, and each adds installs and failure points. The HTTP contract in `docs/CONTRACT.md` maps one to one, so a later move to FastAPI is mechanical. State this as a deliberate choice in the pitch.

## 5. Database (PostgreSQL)
Schema is in `db/migrations/001_init.up.sql` with a matching `.down.sql`. Tested on Postgres 18.7 by `db/test_migration.sh`: up, constraint checks, down, up again.
- **Tables:** sites, incidents, incident_events (timeline plus audit), evidence (pointers and sha256), eval_runs, eval_results, netprobes.
- **Integrity in the database, not just the app:** one live incident per site (unique partial index), approve needs confirm, dispatch needs approve, closed state needs a close time, scores between 0 and 1.
- **Privacy by design:** no raw tracks, plates, faces or video stored. Only per-incident telemetry and evidence file pointers.
- **Never blocks detection:** writes go through a background queue. If Postgres is down, the server falls back to memory and says so once. The demo cannot be killed by the database.
- **Local run:** `docker compose up -d db`, then `psql "$DATABASE_URL" -f db/migrations/001_init.up.sql`. The compose credentials are for local development only.
- **Not run:** the Python `psycopg` wiring, since the driver cannot be installed in the build sandbox. The SQL itself is tested against a real Postgres.

## 6. Optimisation: measure first
Measured on this machine, SYNTHETIC S2 at 5x:
| Thing | Measured | Verdict |
|---|---|---|
| Snapshot size | about 0.9 KB | Fine. No diffing needed |
| SSE stream | 5.2 messages/s, 5.8 KB/s | Fine, including on a phone link |
| Eval: 9 scenarios x 20 runs, three arms | 0.64 s for 6 scenarios; the three-arm eval took about 17 s for a 300-run pass | Fine |
| Ingest on loopback | about 52,000 events/s | Server is not the bottleneck |

So optimise elsewhere:
1. **Vision frame rate.** Use the nano model, process about 10 fps, skip frames when behind, and lower the input size if CPU fps drops under about 8. Measure fps on the real clip before changing anything. Exporting the model to ONNX is an option if CPU is too slow; test it before relying on it.
2. **Send events, not video.** The pipeline already sends small JSON events and saves evidence only on a trigger. Report the measured payload sizes in the deck as the 5G bandwidth argument.
3. **Stationary check from displacement, not track ID.** Already implemented, along with ID stitching. It also cuts false dwell resets inside queues.
4. **Demo reliability beats speed.** Pre-warm the server, run on the laptop that will be used at the finale, keep the console offline-capable, rehearse twice, keep the backup video one click away.
5. **Do not optimise yet:** the engine, the SSE rate, the database indexes. Nothing measured says they matter.

## 7. How to keep it simple
- One incident at a time (enforced by the database).
- One issue: obstructed access. Speeding and wrong-way stay on the roadmap slide.
- One command to run, no build step, no cloud dependency.
- Three pages: console, marshal, phone.
- Five colours with five meanings. No decoration that carries no information.
- Say plainly what is simulated, what is measured and what is a concept.

## 8. ClearLane review: what we adopted and what we did not
Source: `docs/research/phase1-decision.md` (merged byte-for-byte from the `clearlane-phase1` branch). Contract: `docs/CONTRACT_v1.1.md`.

| Idea | Decision | Why |
|---|---|---|
| Baseline timer arms (zone timer, global timer) in the eval | **Adopted** | Answers "isn't this just a timer?" and makes our self-graded eval fairer. Thresholds calibrated on normal-only seeds |
| STALE at 3 s and FEED LOST at 10 s, never green while stale | **Adopted** | Cheap and honest. Also the 5G reliability story |
| Alert age on every incident | **Adopted** | A delayed old alert must never look live |
| Handover zone H that never alerts | **Adopted** | A camera cannot tell a transfer from a stall |
| Bypass path (stalled lead vehicle, lane clear, others steering around) | **Adopted** | Our queue rule would miss an early stall |
| Clip uplink test, p50 and p95, 5G vs Wi-Fi | **Adopted** | Gives the 5G score a measured number |
| Evidence tiers T1, T2, T3 | **Adopted** | Maps to REAL, STAGED, SYNTHETIC. Never mix tiers in one number |
| Hospital ETD as the lead example | **Adopted as framing** | Named operator. Engine stays generic. Policy citation must be verified first |
| Separate event schema, endpoints and workstreams | **Not adopted** | Would fork our contract with about a day left |
| Dropping diversion routing | **Not adopted** | The brief names the pedestrian-crossing reroute trap. Our diversion check covers it |
| A second brand name (ClearLane) | **Not adopted as a product name** | One brand: U-Jaga! |
| Shadow-mode pilot as the "next step" | **Adopted for the roadmap slide** | Honest way to find real frequency and false-alert rate |

Things in the research we have not verified: the MOH policy text, the news items, dataset licences, and the organiser deck page references. Open each source before it goes on a slide.

## 9. Tonight's checklist
- [ ] Install `ultralytics` and `opencv-python` on the laptop, run `vision/run_video.py --stub` first, then one real clip.
- [ ] Record three fixed-view clips (`docs/FOOTAGE_BRIEF.md`). Label REAL or STAGED.
- [ ] Run `/phone` and the clip uplink test on the U Mobile 5G phone and on Wi-Fi, with labels. Screenshot each.
- [ ] Draft slides 1 to 3 and 8.
- [ ] Pick the Draft Owner.
- [ ] Write the Wed 11:00 mentor questions from `docs/PRD.md` section 14.
