# AI NXT 2026 · Team 15 · Challenge 02 — Phase 1 decision

Prepared 8 Dec 2026, 20:00 MYT. Research and ideation only: no app code, no installs in the project, nothing deployed or sent.
Evidence tiers used throughout, never blended: **T1** Malaysian public road footage · **T2** Malaysia-based staged test · **T3** simulation.
"Verified" below means I opened the primary source myself in this session.

---

## A. One-page verdict

**Project: ClearLane.** Keep the frontrunner, with a narrowed claim and a fairer test than the original sketch.

**Promise (one line):** ClearLane tells a hospital's security post when a vehicle is genuinely blocking the emergency (ETD) approach lane, not when someone is dropping off a patient or waiting in a queue, and gives the guard the evidence to decide whether to send someone to check, then close, in one flow.

**Why an operator cares.** MOH's *General Hospital Operational Policy 2025* §4.4.4 (PDF p.42) makes the hospital responsible for it: "The road leading to the ETD shall be exclusively designated for ambulances and public or private vehicles transporting emergency cases", with designated drop-off zones and "strict enforcement" against parking outside designated areas. The same clause makes a private car briefly stopping with a patient **legitimate**. A plain stop-timer either cries wolf on those stops and on queues, or is set long enough to stay quiet and then reacts late to a real blockage. The UK motorway audit (ORR, 18 Dec 2023, Annex B) had to filter "multiple alerts created by vehicles stopped in queuing traffic". That trade-off is the problem we test.

**The one human decision:** *Should someone check this approach now? → Send guard to check / Dismiss.* Closing is a confirmation once the lane has been clear for 10 s. No automatic dispatch or rerouting.

V1 alerts **only on prolonged occupation of the marked approach lane (L)**. The handover spot (H) is shown but never alerts. A camera cannot tell a patient transfer from a stalled car, so the guard judges intent. The zones are ours: MOH requires the exclusive ETD road but does not prescribe any geometry or dwell limit.

**Why it scores (official weights, FAQ #14 / deck p.14):**
- The organiser's own illustrative scenario is "a stalled vehicle obstructing critical access near a busy building entrance". Their listed misleading signals are a drop-off pause and a stale or conflicting input. ClearLane answers exactly these, with a measured comparison against a fair timer (fit 20%, AI 15%).
- The demo can be triggered live, on cue (demo 35%).
- 5G carries an HD evidence clip from a temporary camera node to a guard who is on the move. Normal-state traffic stays tiny, which is also our sustainability measure (5G 15%, benefit 10%).

**Primary dataset:** our own **T2 Malaysia-based staged fixed-camera recordings**, self-labelled with whole recordings held out for testing.
- Preferred: two real cars in a permitted, consented off-road compound.
- Fallback: a tabletop mock-up of a representative Selangor ETD approach.
- **T1 check already done:** MMU Clip #2 (DOI 10.17632/ynmympptmy.2, CC BY 4.0) ran through the detection→tracking→event path on CPU. It proves basic detection on Malaysian roads only.
- **T3 simulation:** only for network delay/dropout and stress cases, labelled as simulation.
- No labelled public Malaysian hospital-blockage dataset exists (none found; see B2).

**Key risks:**
1. **The context model may not beat a fairly tuned per-zone timer on our small staged set.** If so, we say so and the claim narrows to queue handling, stale-feed honesty and the response flow.
2. **The pretrained detector may fail on the mock-up** (toy cars, top-down view, hands in frame).
3. **Real ETD handover times are unknown.** Wheelchair or stretcher transfers may run for minutes, so ClearLane's sharp claim is limited to the **approach lane**. Stops at the handover point never alert in V1; they are only shown.

**First 30-minute go/no-go test (run after you approve):**
1. Lay out a printed approach lane and handover spot. Put a phone on a fixed stand at about 45° looking down. Use 2–3 die-cast cars, pushed with a thin stick so no hand enters the frame.
2. Record one full two-car sequence: car A stops mid-lane, car B queues behind it, A stays 90 s, B moves around it, A leaves.
3. Run the existing YOLOX probe plus a minimal tracker on it, then unplug the camera once.

- **GO (tabletop usable), all of these must hold:**
  - cars are detected at ≥0.4 confidence in ≥90% of fully visible frames
  - **A** keeps one track id while stopped
  - only A would trigger; B stays quiet
  - A leaving clears the event
  - the frozen feed never shows green
- **NO-GO:** try a larger car scale or a lower camera angle once. Otherwise switch to a real-car off-road shoot. If neither is possible by 9 Dec 10:00, fall back to the B3 fallback path and report the data blocker. In parallel, confirm whether a permitted compound and two cars are available on 9 Dec morning.

---

## B1. Three-idea scorecard (re-ranked under Malaysia-first)

Each criterion is scored 1–5 by me and weighted by the official rubric. Hard blockers are listed separately.

| Idea (one operator · one action · one incident · one data source) | Demo 35 | Fit 20 | AI 15 | 5G 15 | Benefit 10 | Pres 5 | **Weighted /100** |
|---|---|---|---|---|---|---|---|
| **1. ClearLane (hospital ETD approach lane).** Hospital security post · dispatch/dismiss · vehicle obstructing ETD approach lane · T2 staged recordings (+T1 check) | 4 | 4 | 3 | 3.5 | 3 | 4 | **73.5** |
| **2. HubLane (transit-hub feeder-bus bay).** Station or hub traffic marshal · dispatch/dismiss · vehicle blocking a feeder-bus bay, with priority raised by live Rapid KL GTFS-RT bus ETA · T2 staged + live data.gov.my feed | 4 | 3 | 3 | 3.5 | 3 | 3.5 | **69.0** |
| **3. BusStall (live bus feed).** Prasarana bus ops control · call driver / send replacement · bus stopped away from any stop on an active trip · data.gov.my GTFS-RT (live, CC BY 4.0) | 3 | 2.5 | 3.5 | 1.5 | 3 | 3 | **55.0** |
| *Ruled out early: WrongWay (one-way car-park ramp).* The AI is a direction rule (decorative) and there's no Malaysian evidence for the building context. | 4 | 2 | 2 | 3 | 2 | 3.5 | 58.5 |

**Hard blockers, shown separately:**
- **ClearLane:** no public Malaysian fixed-camera data, so all core evidence must be self-collected (T2). Real handover dwell is unknown. The detector on the mock-up is unproven until the go/no-go test.
- **HubLane:**
  - Same staged-data blocker.
  - The GTFS-RT positions we observed were a median 45–112 s old, refreshed every 30 s, with a 4 requests/min limit. That's fine for priority, useless for detection.
  - Filming a real station or mall needs owner permission.
  - "Blocked bus bay" is a weaker *safety* case than emergency access.
  - It adds a second live integration (more moving parts).
- **BusStall:**
  - No breakdown ground truth, so precision can't be measured.
  - Can't trigger an incident live.
  - 5G is decorative: buses already report over cellular every 30 s.
  - It's a weak fit for the building-centred framing (deck p.8, p.12).

**Is there a Malaysia-specific idea with better verified local data *and* a stronger live demo?** Better data, yes. A stronger demo, no.
- data.gov.my GTFS-RT is the only live, machine-readable, CC BY 4.0 Malaysian mobility source we verified. It has no incident labels and is too stale to detect anything, so it can't carry an incident-detection demo.
- LLM highway CCTV sits behind a reCAPTCHA (we won't bypass it). DBKL's KLCCC streams returned 403. Neither has reuse terms.
- Recommendation: stay with ClearLane. HubLane is the documented pivot if a judge-friendly transit-hub framing is preferred.

## B2. Source and data verification

| Source | Publisher | Exact path / command | Access I observed | License → public-demo use | Fields / units | What a "label" means | Verified by |
|---|---|---|---|---|---|---|---|
| MOH General Hospital Operational Policy 2025 §4.4.4 | Ministry of Health Malaysia | moh.gov.my/images/04-penerbitan/polisi/MOH_GUIDELINE_FINAL_BOOK_EBOOK_SINGLE_compressed.pdf#page=42 | curl got HTTP 403 (Akamai); opened normally in Chrome, read on screen. PDF p.42/153, printed p.34 | Government policy. Quote briefly with citation | Policy text | n/a. It's a requirement, **not** frequency evidence | Me |
| MMU clip index | Poh Ping Em, Multimedia University (Mendeley Data) | DOI 10.17632/tskd2pmy66.1 → lane_clip_annotations.csv (4,195 B) | Metadata via public API 200. File fetch behind Cloudflare for curl, so read in-browser | CC BY 4.0 → OK with attribution | 27 rows × 11 cols: clip_no, environment, road_type, traffic_level, lane markings, surface, frame counts, lane instances, video_filename, vehicle_dynamics | Per-clip lane-annotation counts. No vehicle boxes | Me |
| **MMU Clip #2 (T1)** | same | DOI 10.17632/ynmympptmy.2 → clip2.mp4, sha256 7c42212d…ffb8840 (matches publisher hash) | Downloaded via Chrome (4,445,026 B) | CC BY 4.0 → OK with attribution | H.264, 320×180, 30 fps, 3,296 frames, 110 s. Dashcam: Logitech C525 webcam on a Perodua Kancil. Daytime, urban, "heavy" traffic | None for vehicles | Me |
| MY-VID v2 (optional) | Lim, Teoh, Yap (Sunway University) via Zenodo | zenodo.org/api/records/17861464 → MY-VID_v2.0_2025-12-09.zip | API 200. One 2,637,612,140 B zip. Not downloaded | CC BY 4.0 | 8,832 JPG at 1920×1080. YOLO polygon labels in 6 JKR-based classes (agent read via range requests) | Vehicle class per object. No tracks, no events. Half the images are flips, which leak into the test split (agent) | License, size, title: me. Contents: agent |
| data.gov.my GTFS-Realtime | Prasarana / data.gov.my | `curl -L "https://api.data.gov.my/gtfs-realtime/vehicle-position/prasarana/?category=rapid-bus-kl"` | HTTP 200 protobuf, ~8.4 KB. Agent decoded 79 vehicles; median position age 45–112 s | CC BY 4.0 (official dev page, per agent) | trip_id, route_id, lat/lon, bearing, speed (units undocumented), timestamp (Unix s) | No incident labels | HTTP: me. Decode: agent |
| archive.data.gov.my crash stats | KKR, KPKT, PDRM, LLM | package_search?q=kemalangan | 200 | CC Attribution | Monthly, state or annual aggregates | Counts only, not detectable events | Agent |
| LLM CCTV / DBKL KLCCC | LLM, DBKL | llm.gov.my/awam/cctv1, klccc.dbkl.gov.my/cctv-images/ | reCAPTCHA / HLS 403 | No reuse terms → **not usable** | n/a | n/a | Agent |
| *Methodology only:* Overhead Traffic Anomalies | Starwit (Carmel, Indiana) via HF | ssweetigrid/overhead-traffic-anomalies → */testdata_anomaly-labels.csv | 200, not gated. 171.8 GB total; detections JSON 0.5–3.3 GB each (skipped) | **CC BY-NC-SA 4.0** → keep out of the public deliverable | object_id, start/end (Unix ms), label | Class 25 "broken down vehicle on street" = **1 row, 1 event, 1 scene** (RangelineSMedicalDr, 366 s) | Me (CSV count) |
| *Methodology only:* NGSIM Lankershim | US FHWA | data.transportation.gov/resource/8ect-6jqj.json?location=lankershim | 200 | CC BY-SA 3.0 | global_time (ms epoch), x/y (**feet**), v_vel (ft/s), lane_id, preceding/following | **No incident labels** | Me (fields) |
| *Methodology only:* AI City 2021 Track 4 | AI City Challenge | Google Drive "AICity21-Track4-Anomaly-Detection.zip" (~15 GB) | Not downloaded | **No license found** → don't use | video id, start s, end s | "crash or stalled vehicle", **not distinguished** | Agent |

## B3. Primary and fallback data plans

- **Primary (T2):** consented fixed-camera recordings of staged runs. One script per recording. Whole recordings are held out. Planned recordings:
  - normal flow ×3
  - legitimate handover at H, 10–120 s ×4
  - queue behind a waiting lead car ×3
  - stall in the approach lane ×4
  - long stop at H, 3–5 min, no alert expected ×2
  - stall that starts while queued ×2
  - live feed-cut test (on stage only)
- **Fallback (minimum credible):** the real Malaysian MMU Clip #2 shown in the actual replay as a detection tile (T1), plus clearly marked simulated ETD tracks for the stall, drop-off and queue scenarios (T3), run through the same decision code and the same dashboard. State plainly that fixed-camera obstruction detection was not tested on real footage.

## B4. Precedents: what each proves vs only claims

1. **UK ORR audit of National Highways stopped-vehicle detection** (18 Dec 2023, Annex B–C; verified).
   - Proves (measured on CCTV ground truth): 89% detected (target >80%), 6% false, 12.2 s mean time to alert, 92% within 20 s.
   - Queue-induced duplicate alerts had to be filtered. 85% of alerts were excluded as "unverified", which limits what the numbers prove.
   - **We borrow its KPIs and its verify-then-act workflow.**
2. **AI City Challenge 2021 Track 4 winner** (Zhao et al., CVPRW 2021; verified). F1 0.9524, onset RMSE 5.308 s, score 0.9355 on Iowa freeway video.
   - Proves stalled vehicles can be found and timed within seconds where a stop outside congestion is itself the anomaly.
   - Says nothing about places where stopping is normal, like a hospital drop-off.
3. **DBKL ITIS, Kuala Lumpur** (PIARC paper, 2006; verified).
   - A Malaysian operator workflow: automatic incident detection and CCTV, about 30 incidents a day (stopped vehicles listed first). "Using the CCTV for visual verification, the appropriate field response is dispatched."
   - Only claims, no accuracy figures. Shows **local operators already verify before dispatch**, which is our flow.
- **Not novel:** zone + dwell-timer alerts ship today (Axis Parking Violation Detection, Hikvision parking detection, Bosch idle-object; agent-sourced docs). Our differentiator must be a **measured false-alarm and delay advantage over a fair per-zone timer**, plus the response flow, not the map.

---

## Design of the winner (Phase 2 only after approval)

**Smallest architecture.**
1. **Camera or replay source** (recorded file, or live phone or webcam).
2. **Edge:** a pretrained COCO detector (ONNX on CPU; aim for a tiny or nano model at 416 px and ≥4 Hz) → tracker with a persistence window → feature windows.
3. **Feature windows (1 s):**
   - zone
   - dwell, which carries over to a new track appearing at the same spot so a missed frame doesn't reset it
   - speed (px/s)
   - head-of-queue flag
   - lane-ahead-clear flag
   - vehicles stopped behind
   - **bypass flow**: other tracks moving around this stopped vehicle (label-free; it separates obstruction from queue)
4. **Decision:** baseline arm and ClearLane arm, run side by side.
5. **Event + evidence:** snapshot, plus a 5 s clip on alert.
6. **Backend:** stamps receive time, tracks heartbeats.
7. **One dashboard screen + guard card** → Send guard to check / Dismiss → Close.

**Decision model (the simplest defensible).**
- **Baselines** (what a commercial VMS ships), both tuned on calibration recordings only:
  - **global timer:** one dwell limit for any stopped vehicle anywhere in the drawn area
  - **per-zone timer:** a dwell limit T_L on L only; H and B are silent, the same as ClearLane
- **ClearLane:** the same zones, but alerts only for a **head-of-queue** stopped vehicle with the lane ahead clear, or with others bypassing it.
  - Queued vehicles never alert on dwell alone.
  - **H never alerts in V1.** It is shown on the map only.
  - Thresholds are learned from calibration runs as **max of normal + margin** (with this n there is no percentile to estimate).
  - Honest framing: the detector and tracker are the AI. The decision layer is context rules with calibrated limits.
  - **Optional learned score** (Codex): a nearest-neighbour model over normal approach trajectories (dwell, lane-relative displacement, movement of vehicles ahead). Keep it only if it beats the per-zone timer on the held-out session.
- **No trained classifier** unless we reach ≥20 positive events across ≥4 recordings.
- **Optional, only if API access is confirmed by 9 Dec 10:00:** a vision-language check on the alert clip (doors open, people loading, hazard lights). It can only *add evidence or escalate*, never auto-dismiss.

**Minimal shared event schema (v1).**
```json
{
  "schema": "clearlane.event.v1",
  "type": "track | alert | heartbeat | ack | close",
  "event_id": "uuid",
  "event_time": "ISO-8601, edge clock (frame capture)",
  "receive_time": "ISO-8601, server clock (on arrival)",
  "evidence_tier": "T1 | T2 | T3",
  "source": {"recording_id": "rec07", "camera_id": "etd-cam-1", "scenario_id": "S1_stall_L"},
  "zone": "L | H | B | none",
  "track_id": "t42",
  "state": "moving | stopped | queued | obstruction",
  "dwell_s": 47.5, "speed_px_s": 0.4,
  "head_of_queue": true, "n_behind": 2, "bypassing": 1,
  "arm": "baseline | clearlane",
  "score": 0.93, "detector_conf": 0.71, "rule": "L: head & lane-ahead clear > 9.0 s (calib max+2s)",
  "model_version": "clearlane-0.1",
  "snapshot_ref": "snap/rec07_t42.jpg", "clip_ref": "clip/rec07_t42.mp4",
  "feed_age_s": 0.6
}
```
Anonymised track ids only. Evidence JPEGs and clips **blur faces and plates**, because an anonymous id does not anonymise the image. Staged clips are consented anyway.

Delivery delay:
- `receive_time − event_time` is valid only with a known clock offset.
- We report **sender-side round-trip time on one clock** as an upper bound on one-way delivery. It includes the return path and server handling.

**The one screen** (security post; the guard card mirrors the alert panel):
- **NORMAL:** green; feed age shown; live tracks on a representative Selangor ETD layout (zones L/H/B), labelled as such.
- **ALERT:**
  - evidence card: snapshot or clip, zone, dwell vs calibrated limit, queue and bypass context, confidence, time since stop
  - urgency
  - Send guard to check / Dismiss
- **STALE:**
  - amber when no heartbeat **or no new frame** for >3 s: "Cannot confirm lane is clear". It never shows green while stale.
  - red "FEED LOST" after >10 s
  - alerts raised in this state are marked *unverified*
- **RESOLVED:** timeline of stop → alert → ack → clear, with detection delay and delivery delay shown separately.

**Test protocol (core claim).**
- **Labels:** I label stop onset and departure from the video myself.
- **Onset definitions:**
  - L-stall: the moment the wheels stop with the lane ahead clear.
  - Stall while queued: the moment the vehicle ahead leaves and this one doesn't move.
  - Overstay: the stop at H.
- **Two labels per event:** the physical stop onset, and separately the first moment an independent reviewer would judge "worth a check".
- **Split:**
  - Calibrate on one recording session.
  - Test on a **separately recorded session**, with a different person driving or pushing and the camera re-placed.
  - Freeze thresholds and operating points before running test.
- **Scenarios include hard cases:**
  - a long legitimate stop (60–120 s)
  - a **short actionable blockage**
  - a waiting queue leader
  - an occluded departure
  - a deadlocked queue longer than T
  - a car straddling the zone line
- **Baselines:** report both a **global timer** and **per-zone timers**.
- **Usability check:** someone who did not stage the run uses the evidence card to decide.
- **Report per arm, per zone, as counts (k/n):**
  - blockage recall
  - duplicate alerts
  - false alerts per normal run and per actual minute of normal footage
  - onset→first-alert delay, median and max
  - comparison at matched recall and at matched false-alert count
- **If the baseline ties or wins:** publish that. Narrow the claim to queue handling, the stale state and the response flow. Do not retune on test.

| Tier | Arm | Recall (k/n) | False alerts / normal run | False alerts / h | Onset→alert median (max) |
|---|---|---|---|---|---|
| T2 staged | Per-zone timer | | | | |
| T2 staged | ClearLane | | | | |
| T3 sim | Delivery delay p50/p95 per network profile | | | | |
| T1 MMU Clip #2 | Detection only: 426 vehicle detections in 161/220 sampled frames; CPU median 411 ms/frame (YOLOX-S at 640); hand spot-check of 3 frames ≈4/9 visible vehicles found (small/far cars and a motorcycle missed) | n/a | n/a | n/a | n/a |

**5G (purposeful link, honestly labelled).**
- **The link:** a temporary camera + edge node on the ETD approach road, where we assume no network drop exists (an assumption to check per site), over 5G to the security post and to a guard on the move.
- **What 5G carries:** heartbeats and events (tiny), and **on alert a 5 s HD evidence clip (~2–5 MB) uplinked within seconds** so the guard can verify before dispatching.
- **Delays reported separately:** detection delay (stop → alert, on the edge) and delivery delay (alert → clip playable on the guard's device).
- **Real test, only if a teammate has a 5G phone:** upload the same clip 20× from a tethered laptop to a **second device** on 5G vs forced 4G, at the same spot and the same route. Report sender-side p50/p95 and failures. Label it "consumer 5G hotspot, not enterprise ULTRA5G". If both networks meet the target, say so.
- **Show loss and recovery:** every alert displays its **age**, so a delayed old alert arriving after reconnect is obvious and never looks live.
- **Otherwise:** throttled network profiles, labelled simulation.
- **No claims** of U Mobile deployment or measured 5G gains.
- **Caution:** the U Mobile slides (deck pp.19–25) are marked "Strictly private and confidential". Paraphrase the architecture; don't paste the slides.

**Sustainability proxy (measurable).**
- Uplink MB per camera-hour, event-driven vs continuously streaming the same camera (bitrate measured with ffprobe on our recording; event bytes counted by the backend).
- Guard false-alert load per normal-camera hour (actual minutes reported), baselines vs ClearLane, on T2.
- Ambulance-time saved is a **hypothesis only**. No number will be claimed.

---

## C. 60–90 s live demo script

Label on screen throughout: *"Malaysia-based staged test (T2) · representative Selangor ETD layout · not a real hospital"*.

| t | On screen | Say |
|---|---|---|
| 0–10 s | NORMAL. Live feed of the mock approach lane; feed age 0.4 s; two cars pass | "This is the security post's view of the ETD approach lane." |
| 10–25 s | Car stops at handover H for ~20 s, then leaves. No alert. A small counter shows the baseline timer arm | "Dropping off a patient is allowed under MOH policy. No alarm." |
| 25–35 s | Lead car waits at H; two cars queue behind in L. The baseline counter shows what the **tuned per-zone timer actually does** on this run: if its T_L is shorter than the queue wait, it flags the queued cars. ClearLane: 0 (queued, not head of queue) | "A timer short enough to be fast flags people waiting in a queue." |
| 35–55 s | Queue clears. One car stops mid-lane, lane ahead clear, others steer around it. **ALERT** after ClearLane's calibrated limit: evidence card with clip, "stopped N s, head of lane, 1 vehicle bypassing", urgency. If the timer's T_L is long enough to skip queues, show its later alert time beside ClearLane's | "This one is blocking the lane, and we didn't have to wait out a long timer to know it." |
| 55–68 s | Guard card on a phone: **Send guard to check**. Car is removed. "Lane clear 10 s → Close?" → Close. Timeline: stop → alert (N s) → ack (M s) → clear, with real values from this run | "One decision, logged with evidence." |
| 68–85 s | Unplug the camera (or freeze the stream). Within 3 s: **STALE, "Cannot confirm lane is clear"**, never green; at 10 s **FEED LOST** | "If the feed dies, we say so. We never show 'all clear' on old data." |
| 85–90 s | Results strip: staged held-out counts, per arm | "Measured on held-out staged runs, not a hospital." |

The backup is the same sequence pre-recorded (see D), plus replay mode on the public URL.

---

## D. Four parallel workstreams (proposed; roles not confirmed)

**Shared interface (agreed in the first hour):**
- event schema v1 (above)
- `POST /events`, `POST /heartbeat`, `GET /stream` (SSE), `POST /ack`, `POST /close`
- a hand-written fixture `fixtures/demo_run.jsonl`, so nobody waits on computer vision

| Workstream | First task | Output | Definition of done |
|---|---|---|---|
| **Orchestrator / data (you)** | 30-min go/no-go test; then staging script and label template; adapt the existing scratch probe into the edge pipeline | Edge pipeline (file or live → events + snapshot/clip); labels CSV; frozen split; one-command evaluation for baseline vs ClearLane per tier | Held-out metrics table regenerated by one command; 3 staged runs replay end-to-end in the dashboard |
| **UX/UI** | Wireframe of the one screen in 4 states, plus the guard card; representative Selangor ETD layout with zones | Specs and copy: tier labels, stale wording, urgency, button text | Frontend builds without questions. A non-team person reads an alert card and decides in under 10 s (hallway test, 2 people) |
| **Frontend** | Replay player that plays the fixture JSONL through all 4 states | Dashboard: replay + live (SSE), Check/Dismiss/Close, timeline, baseline counter, results strip | Plays 3 recorded runs and the stale test; public URL in replay mode with **no sign-in** |
| **Backend** | Ingest with receive-time stamping, heartbeat→feed-age, SSE fan-out, ack/close, append-only log | Service; network-profile switch (delay/jitter/drop, labelled simulation); byte counter for the sustainability proxy; delivery-delay log | Edge→backend→dashboard works live; STALE fires within 3 s of a lost heartbeat or a frozen frame |

**Half-day checkpoint: 9 Dec 10:00 MYT** (during the optional 9–11 AM mentoring session, deck p.13).
- Staged recordings done and labelled.
- One stall run replays end-to-end.
- STALE works.
- The baseline-vs-ClearLane table exists, even if numbers are still provisional.

**Scope cuts if late (in order):**
1. Live camera at the pitch → replay only.
2. Real 5G test → simulation only.
3. VLM check → drop.
4. Guard card → single screen.
5. Real-car shoot → tabletop only.

**Never cut:** tier labels, the STALE state, the baseline comparison.

**Freeze plan:**
- 9 Dec 15:00: metrics frozen.
- 18:00: deck draft.
- 20:00: record the demo video.
- 21:00: freeze.
- 10 Dec 09:00: draft owner fills the form.
- **11:00: Submit as final** (1 h buffer; drafts auto-freeze at 12:00).

**Fallback recording:**
- Record the full demo on 9 Dec by 20:00 as a screen capture with the camera view inset. Do two takes of the stale test.
- Upload unlisted to YouTube or Drive with no sign-in.
- Keep the local MP4 and 6 screenshots.
- This is the demo link if the live URL fails (deck p.16: "Keep a backup demo video or screenshots ready").

**Submission checklist** (participant guide PDF; deck p.16):
- [ ] One **Draft Owner**, chosen before anyone clicks "Draft & submit". Only they can edit or submit, and a draft can't be deleted.
- [ ] Title (3–50 characters), summary, and description (10–3,000 characters) covering the problem, AI, 5G and value.
- [ ] 1–6 screenshots (≤4 MB each); the first is the cover.
- [ ] **Mandatory WorkBuddy/CodeBuddy proof:** 1–3 screenshots of the prompts (≤4 MB), with keys and emails blurred. Capture them while building on 9 Dec. *(You're handling this.)*
- [ ] Links: live URL, GitHub, demo video. Up to 5 tech tags.
- [ ] 8–10 slide deck, PDF preferred. **Unclear:** the form shows no deck-upload field. Ask on Discord.
- [ ] Save the draft early → **Submit as final** before 12:00.

---

## E. Eight-slide pitch outline (deck p.15 structure)

1. **Team & challenge:** Team 15 · Challenge 02 · the one-line promise.
2. **Problem & users:**
   - MOH §4.4.4 requires an exclusive ETD road and enforcement.
   - The security post can't watch it all the time.
   - Legitimate emergency drop-offs and queues make naive timers cry wolf (ORR queue filter).
   - We have **no** data on how often this happens in Malaysia. Say so.
3. **Solution & user flow:** camera → AI → evidence card → *Send guard to check / Dismiss* → close.
4. **Meaningful AI:**
   - detector + tracker
   - queue, bypass and head-of-lane context, with limits calibrated from normal runs
   - what it decides, and why it beats a per-zone timer (or that it doesn't)
   - CodeBuddy/WorkBuddy usage
5. **Purposeful 5G:**
   - temporary camera node
   - HD evidence clip to a guard on the move
   - detection delay vs delivery delay
   - STALE handling
   - simulation labelled
6. **Working demo:** script C.
7. **Benefit & sustainability:**
   - T2 held-out table (counts)
   - guard false alerts per hour
   - uplink MB/h vs continuous streaming
   - ambulance benefit labelled a hypothesis
8. **Scale & next step:**
   - Adopter: hospital security and facilities teams.
   - Needs: camera, edge box, 5G CPE, per-site calibration.
   - Limits: night, rain, motorcycles, real handover times, PDPA.
   - **First real test:** a 2-week shadow-mode pilot at one ETD. ClearLane runs silently while a guard logs true obstructions, which measures frequency and false alerts before any alerting.

**Three hardest judge questions:**

1. *"Isn't this a parking-violation timer that Axis or Hikvision already sell?"*
   - Yes, zone+timer is commercial, and we compare against exactly that: a global timer and a per-zone timer, both tuned on the same calibration runs.
   - Our claim is only what the held-out staged table shows: fewer false alerts on queues and drop-offs and/or faster alerts on real approach-lane blockages, plus a stale-safe verify→dispatch→close flow.
   - If the table shows no gain, we say so on the slide.
2. *"Do Malaysian hospitals actually have this problem? Did any hospital ask for this?"*
   - No partnership, and no public data measures ETD lane obstruction in Malaysia.
   - What exists: MOH policy places the duty on hospitals (§4.4.4).
   - Kota Kinabalu City Hall (DBKK) fined a stall blocking the approach to Hospital Queen Elizabeth I's Emergency Department (Daily Express, 9 Jul 2026). Note that was a stall, not a vehicle.
   - Nationally, only 34.1% of critical ambulance responses met the 15-minute target in 2025 (The Star, 12 Oct 2026). That's not attributable to lane obstruction, and we won't imply it is.
   - The shadow-mode pilot is how we'd find out.
3. *"It's toy cars on a table. Why believe it works at a real ETD at night, in rain, with motorcycles?"*
   - It doesn't prove that.
   - T1 shows the detector runs on Malaysian road footage on CPU, but it missed small or far vehicles and a motorcycle at 320×180.
   - T2 tests only the decision logic against a timer under controlled conditions.
   - Night, rain, glare, occlusion by ambulances, real camera height and real handover times are untested. The pilot and per-site calibration come first.

**Risks not yet tested (state on slide 8):**
- detector on the mock-up (until go/no-go)
- motorcycles and night scenes
- real handover duration
- whether guards accept the flow
- real 5G performance (unless the hotspot test runs)
- PDPA review for CCTV analytics
- whether a fairly tuned timer simply matches us
- a queue leader stopped for a reason outside the camera's view

**No impact numbers are invented.** Every figure in the deck traces to a row in this document or to our own held-out test.

---

## Outside review (CLAUDE.md §5): plan challenge

**Gemini (`gemini-4-neon-xhigh`, plan mode, read-only).** It said the plan as first briefed scores "~2.2–2.5/5".

| Gemini finding | My verdict | Change made above |
|---|---|---|
| A single-zone timer baseline is a straw man; commercial VMS ships per-zone timers | **Agree** | Two baselines: a global timer and a per-zone T_L (Codex added the global one) |
| With drop-offs at 10–45 s and stalls at ≥180 s, a tuned timer gets zero drop-off false alerts, so the demo's "ghost counter" contradicts the spec | **Agree** | Added hard negatives: 60–120 s handovers, deadlocked queues longer than T, stalls while queued. The demo's baseline false alerts now come from the queue, which a per-zone timer really does flag |
| "p99" from 5–15 runs is fake | **Agree** | Now "max of normal + margin" |
| `receive_time − event_time` includes clock skew | **Agree** | Delivery delay is now sender-side RTT on one clock |
| A 50 KB snapshot doesn't need 5G (decorative) | **Agree** | 5G now carries a 5 s HD evidence clip on alert. Measure 5G vs forced 4G, or simulate with a label |
| YOLOX-S at 411 ms misses a 2 Hz budget; an IoU tracker breaks at 2 Hz | **Partly.** The 411 ms was YOLOX-S at 640 px on a 320×180 upscale, and dwell only needs stopped cars | Nano/tiny at 416 px, ≥4 Hz target, persistence window, dwell carries over at the same spot |
| Toy cars + hands break detection | **Agree it's the top risk** | Go/no-go test first; push cars with a stick; prefer a real-car consented off-road shoot |
| Real ETD handovers can take 2–10 min | **Plausible, unverified** | ClearLane's sharp claim is limited to approach lane L. H never alerts in V1 (Codex agreed independently). Real handover time is listed as untested |
| "Freeze is ~24 h away, not 40" | **Agree** | Freeze plan uses 9 Dec 21:00 |
| Pivot venue to a transit-hub / mall drop-off fused with GTFS-RT | **Disagree as the primary.** It loses MOH §4.4.4's operator duty and the safety framing, and adds a second live integration | Kept as idea #2 "HubLane" |
| Film real drop-off lanes from a pedestrian bridge | **Disagree.** Your rules require consented clips, and it raises PDPA and property-permission questions | Not adopted. Your call if you want it as T1 normal-behaviour data |
| Add a cloud VLM verifier (e.g. Tencent Hunyuan Vision) | **Optional only.** API access and credits are unconfirmed, and it's an extra dependency in a 24 h build | Flagged optional; it can escalate, never auto-dismiss |
| MMU dashcam evidence "looks like filler" | **Partly.** You required it; it's labelled detection-only, not the demo centrepiece | Kept in the evidence table, not the demo |

**Codex (`gpt-6.2-astra`).**
- The max-effort run timed out at the 540 s cap (exit 124, broken-pipe stream error) before answering. Its partial note: "a 60-second timer can ignore every scripted 10–45-second drop-off and still catch every three-minute stall". That's the same flaw Gemini found, now fixed above.
- It also claimed to find a Malaysian security-staff guide ("Urusan Trafik Di Jabatan Kecemasan"). Two searches didn't find it, so it's **unverified and not cited**.
- **Rerun at `xhigh`, from the brief only, completed (22k tokens). Verdict: "Pick A, narrowed to 'hospital security should check this approach now.'"**
  - It calls A's lead fragile: one point less on demo and 5G gives 3.33, just below BusStall's 3.35 in my original scoring.

| Codex finding | My verdict | Change made above |
|---|---|---|
| The go/no-go must test a full two-car sequence: the right car triggers, the follower stays quiet, departure clears, a frozen feed never shows green | **Agree** | Go/no-go rewritten |
| A camera can't know intent. A patient transfer and a stall look identical. Drop H alerting; the action is "check on site / dismiss" | **Agree** | H never alerts; the decision is "Send guard to check / Dismiss" |
| Scripted gaps can manufacture a win. Add a short actionable blockage and an occluded departure, hold out a separate session, report duplicates, use two onset labels, have a non-stager use the card | **Agree** | Test protocol updated |
| The detector is meaningful AI; the decision layer is mostly rules. Optional nearest-neighbour score, kept only if it beats per-zone timers | **Agree** | Framed honestly; optional |
| 5G purpose is plausible but the advantage is unmeasured. Use a real hotspot to a second device, forced-4G comparison, loss/recovery, delayed old alert | **Agree** | 5G plan updated, alert age shown |
| MOH doesn't prescribe H/L/B geometry; RTT includes the return path; JPEGs can expose faces and plates | **Agree** | Wording fixed; blur added |
| A queue leader's cause may be out of frame | **Agree** | Added to the untested risks |

## Rules: mandatory vs illustrative vs ours

- **Mandatory:**
  - Solve one problem inside Challenge 02 (FAQ #8, deck p.30).
  - Meaningful AI **and** a clear 5G role; "simply mentioning AI or 5G … is not enough" (FAQ #9, deck p.30).
  - Weights 35/20/15/15/10/5 (deck p.14, FAQ #14).
  - One entry, 8–10 slides (PDF preferred), prototype URL or recording with no sign-in barrier, backup video or screenshots (deck p.16).
  - Tencent tool proof (deck p.16; participant guide: required to save).
  - Draft Owner rule (guide).
  - Cut-off 10 Dec 12:00 MYT.
  - In-person finale.
  - Top 10 pitch 5 min + 3 min Q&A (deck p.16).
- **Explicitly allowed:** "label simulations" for the 5G slide (deck p.15).
- **Illustrative only:** the challenge page's scenario, exploration prompts ("prompts for exploration rather than a checklist"), prototype ideas (including "synthetic speeds…"), misleading-signal list and sample demo sequence.
- **Unclear or not published:** dataset, licence or IP rules; where the PDF deck is uploaded.
  - The landing page's hidden data also holds a different, apparently default rubric (30/25/20/15/10). The FAQ and the deck are the official text, so ignore it.
- **Ours:** everything in sections A–E above, including the tier labels, the per-zone timer baseline and the shadow-mode pilot.
