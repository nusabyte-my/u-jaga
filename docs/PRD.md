# U-Jaga! Product Requirements Document

**Hackathon:** AI NXT 2026 (U Mobile EIP x KrackedDevs x Tencent Cloud), Challenge 02: Safer Urban Mobility and Incident Detection
**Status:** MVP built and tested, including the ClearLane adoptions (contract v1.1). Updated Tue 8 Dec 2026, night. Remaining: real video clip, real 5G measurement, deck, backup video.
**Lead use case:** the approach lane to a hospital emergency department (ETD). Adopted from the ClearLane research in `docs/research/phase1-decision.md`. The engine stays generic (junctions, entrances, transport hubs). The hospital gives us a named operator and a concrete rule to point at.
**Tagline:** Spot it. Verify it. Clear it. (Malay closer: *Jaga simpang, jaga nyawa.*)
**Rule for every number in this document:** targets are ASSUMPTIONS until measured by our eval harness. Anything from the simulator is SYNTHETIC and labelled so on screen and in the deck.

---

## 1. Summary
U-Jaga! watches a junction, entrance or transport-hub approach over a 5G link, detects an obstructed access lane, and gives a security or traffic team a verified, location-specific alert with evidence. It then proposes a safe diversion and coordinates ground marshals from one console. It is built to avoid crying wolf: red lights, drop-offs and stale or conflicting sensors are explicitly handled.

**Lead example, hospital ETD approach lane.** A security post needs to know when a vehicle is genuinely blocking the emergency approach, not when someone is handing over a patient or waiting in a queue. A plain stop timer either flags those legitimate stops, or is set long enough to stay quiet and then reacts late to a real blockage. U-Jaga! is measured against exactly that timer (section 9).

## 2. Problem
From the brief: speeding, wrong-way movement or vehicles blocking critical access can go unnoticed until an incident escalates around building entrances, internal roads and transport hubs. Teams need timely information to recognise the situation and decide on a response. Two things go wrong in practice:
1. **Late or no detection.** Nobody is watching every approach all the time.
2. **Alert fatigue.** Systems that fire on every slowdown get ignored, so real hazards are missed.

**Why a plain timer is not enough.** A stop timer is the commodity answer. At a hospital approach, a private car briefly stopping with a patient is legitimate, and so is a vehicle waiting in a queue. A short timer flags those stops. A timer long enough to stay quiet reacts late to a real blockage. We test this trade-off directly against a tuned zone timer and a global timer (section 9).

**Policy anchor (to verify before it goes on a slide).** The ClearLane research cites the Ministry of Health's General Hospital Operational Policy 2025, section 4.4.4, which makes the hospital responsible for keeping the ETD road for emergency vehicles. The same research notes that no public Malaysian data measures how often the approach is blocked. State that gap openly in the pitch. See `docs/research/phase1-decision.md`.

## 3. Users
| User | Need | What U-Jaga! gives them |
|---|---|---|
| **Control-room operator** (site security or traffic) | Know quickly if it is real, how urgent, where | Alert with evidence, urgency and the reasons for it, one-click actions |
| **Ground marshal** | Know where to stand and where to send traffic | Mobile page: location, route, stand points, brief |
| **Site manager** (secondary) | Proof that incidents were handled safely | Incident timeline and measured detection and false-alarm numbers |

## 4. Goals and non-goals
**Goals (MVP, by Thu 10 Dec, 12:00 noon)**
- Detect one issue end to end: **obstructed access** (a stalled vehicle blocking a lane), the case shown in the brief's three scene images.
- Keep false alarms low and show the proof (3 guard scenarios).
- Propose a diversion that checks pedestrian crossing and capacity before recommending it.
- Show a clear AI role and a clear, honestly labelled 5G role.
- Run a repeatable demo that works with no internet dependency.

**Non-goals (say so openly in the pitch)**
- No claim of production readiness or a live U Mobile network integration.
- No licence-plate recognition, no face recognition, no identity storage.
- No automatic traffic-signal control. A human approves every advisory and diversion.
- Speeding and wrong-way detection are roadmap, not MVP.

## 5. User stories
1. As an operator, I see normal traffic as calm so I am not distracted.
2. As an operator, when a lane is truly blocked I get one alert with location, evidence, urgency and why it was scored that way.
3. As an operator, when it is only a red light or a drop-off, I get no advisory and I can see why.
4. As an operator, when a camera feed is stale or disagrees with a sensor, the system says UNVERIFIED and asks me, instead of guessing.
5. As an operator, I get a proposed diversion that has already checked the pedestrian crossing and capacity, and I approve it before anyone is told.
6. As a marshal, after dispatch I get my location, a numbered route and where to stand on my phone.
7. As a site manager, I can see the incident timeline and the measured latency and false-alarm results.

## 6. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| F1 | Ingest events (simulated, video-derived, phone) in one schema | Must |
| F2 | Zone model: queue zone (spillback), access zone (blocked lane), crossing zone | Must |
| F3 | State machine: NORMAL, WATCH, UNVERIFIED, INCIDENT, RESPONSE, CLEARED | Must |
| F4 | Obstruction detection: all of slowdown vs baseline, stationary vehicle in access zone beyond dwell, queue at or above minimum | Must |
| F5 | Guards: signal phase, dwell and queue, stale or conflicting input, crossing risk | Must |
| F6 | Explainable urgency score with its four factors shown | Must |
| F7 | Diversion routing over a road graph, rejecting edges with busy pedestrian exposure or over capacity, recording the reason | Must |
| F8 | Operator actions in legal order: confirm, approve diversion, dispatch marshals, clear. Dismiss before confirm | Must |
| F9 | Operator console: live map, state banner, evidence, timeline, metrics | Must |
| F10 | Marshal mobile page, usable at 320 to 768 px | Must |
| F11 | Eval harness: 9 scenarios x 20 jittered runs, reports latency, false advisories, precision, recall, per arm (U-Jaga!, zone timer, global timer) | Must |
| F12 | Phone network probe: RTT and uplink measured on the real link, labelled with the network name | Should |
| F13 | Video mode: fixed-camera footage through YOLO tracking and homography into the same schema, with snapshot and clip evidence | Should |
| F14 | Plain-text incident brief that states what is known and unknown | Should |
| F15 | Optional LLM-written brief with a template fallback | Could |
| F16 | Dashcam "mobile sensor" mode | Could (roadmap slide) |
| F17 | Handover zone H: shown on the map and in WATCH, never raises an advisory (a camera cannot tell a patient transfer from a stall) | Must |
| F18 | Feed health: STALE after 3 s, FEED LOST after 10 s, never shown as NORMAL or green while stale or lost | Must |
| F19 | Alert age shown on every incident so a delayed old alert never looks live | Should |
| F20 | Eval compares U-Jaga! with a zone timer and a global timer, thresholds calibrated on normal runs only, ties reported honestly | Must |
| F21 | Bypass path: early detection of a stalled lead vehicle with the lane clear ahead and other vehicles steering around it, before a queue forms | Should |
| F22 | Clip uplink test on the phone page: repeated uploads, p50 and p95 and failures, per network label | Should |
| F23 | Evidence tier on every screen: T3 simulation, T2 staged test, T1 real footage | Must |

## 7. How AI is used (15% of score)
- **Perception:** an object detector and tracker finds and follows vehicles in video (YOLO with ByteTrack).
- **Decision support:** a rule-based detector plus an explainable urgency score turns tracks into an advisory. Detection is rule-based on purpose so it is measurable and cannot hallucinate.
- **Guards as reasoning:** the system compares consecutive signal cycles, dwell time, input freshness and sensor agreement before it speaks.
- **Routing:** shortest safe path with constraints (pedestrian exposure, capacity).
- **Language (optional):** an LLM may draft the brief text. It never decides whether an incident exists.

## 8. How 5G is used (15% of score), real vs mocked
| Capability | Status | Why 5G matters |
|---|---|---|
| Phone on a real U Mobile 5G SIM sends data to the server | **Real** if a teammate has a SIM and phone | Low-latency, high-uplink link from a movable camera with no cabling |
| RTT and uplink measured on that link, compared with Wi-Fi or 4G | **Real**, measured by the phone page | Gives a measured latency number instead of a claim |
| A 3 to 5 MB evidence clip uploaded repeatedly (p50, p95, failures), once on 5G and once on Wi-Fi or 4G | **Real**, if two runs with different network labels are done | The clip is the one thing that needs real uplink. Say "consumer 5G phone, not enterprise ULTRA5G" if that is what it is |
| Every alert shows its age; a stale feed shows STALE then FEED LOST | **Real**, built | Shows what happens when the link drops, which is when 5G reliability matters |
| Edge detection sends events and short clips, not continuous video | **Real** design, measured as payload size | Saves uplink, which 5G capacity is best spent on evidence |
| Priority uplink for incident evidence (network slice or quality-on-demand style request) | **Mock**, labelled "simulated" | Shows where 5G-Advanced adds value. We found no public U Mobile developer API |
| Always-on camera on mains power with a 5G router at a temporary or remote site | **Concept** (deployment plan, not built) | Fast placement where trenching fibre is slow: construction zones, event sites, building entrances |

## 9. Success metrics (all measured by the eval harness, SYNTHETIC)
| Metric | Target (ASSUMPTION) | How measured |
|---|---|---|
| Detection latency, stalled vehicle (S2, S6) | Within 30 s of the vehicle stopping | Alert time minus true start, 20 jittered runs |
| False advisories on S1, S3, S4, S5 | 0 | Advisories on non-incident scenarios |
| Recall on incident scenarios | 100% of runs | Advisories issued vs incidents |
| Unsafe diversion proposed in S6 | 0 | Rejected-route check |
| U-Jaga! vs zone timer and global timer | No target. Report recall, false alerts per normal run and delay for each arm. If a timer ties or wins, say so | Same 20 jittered runs, timers calibrated on separate normal-only seeds |
| Handover and queue-leader scenarios (S7, S8) | 0 advisories | Advisories on non-incident scenarios |
| Short blockage with a clear lane (S9) | Advisory raised through the bypass path | Alert time minus true start |
| Network RTT on the phone page | Reported as measured, no target | Phone probe, labelled with network name |
| Clip upload p50 and p95 on 5G vs Wi-Fi | Reported as measured, no target | Phone clip uplink test, two runs with different labels |

If a target is missed, we report the real number. We do not tune the story to the target.

## 10. Sustainability angle (judging gives extra weight)
Faster clearance means less queue idling. Edge detection means events and clips instead of continuous video, which lowers bandwidth and energy. We express the benefit as a formula with sourced inputs, not a headline number: `idle minutes avoided per incident x vehicles queued x idling fuel rate`. The fuel rate must be sourced before the pitch or shown as an explicit assumption. Do not state a litres or CO2 figure unsourced.

## 11. Privacy and safety
- No plates, faces or identity data are stored. Evidence is a still and a short clip per incident only. A clip can still show faces and plates, so blur them in any evidence that leaves the site and in the deck. Staged clips are shot with consent.
- Human in the loop: no advisory goes to marshals without operator action. No automatic signal control.
- Unverified input is shown as unverified, never as fact.
- Before any real deployment: check Malaysia's PDPA obligations, signage and retention policy.

## 12. Risks
| Risk | Impact | Mitigation |
|---|---|---|
| Real video tracking is noisy (ID switches, occlusion) | Missed or wrong alerts | Stationarity from centroid displacement over seconds, not track ID. Simulator is the guaranteed demo path |
| No 5G SIM or phone available | 5G score weaker | Label the 5G part honestly as simulated, show the design and measured Wi-Fi baseline |
| Venue network fails at the finale | Demo dies | Fully offline static console, local server, recorded backup video of the demo |
| Over-claiming | Loses trust with judges | Every number labelled synthetic or measured. State what is mocked |
| Time (about 40 h to deadline) | Unfinished features | Cut lines in `MVP_PLAN.md`. Simulator path first |
| Footage licensing | Disqualification risk | Own footage preferred. Label REAL, STAGED or SYNTHETIC |
| A tuned zone timer ties or beats us | Weakens the "not just a timer" claim | Report it. Narrow the claim to queue and handover handling, stale-feed honesty and the response flow. Do not retune on the test seeds |
| Hospital policy and news claims unverified | Credibility | Open and read each source before it appears on a slide. Remove any claim we cannot source |
| Real handover times unknown (may run minutes) | Over-claiming | H never alerts. Sharp claim limited to the approach lane |
| Submission needs a URL or recording with no sign-in barrier (per the research notes, unconfirmed) | Cannot be reviewed | Record the demo video, host it unlisted. Optional hosted replay. Confirm on Discord |
| Evidence is self-graded (we wrote the simulator and detector) | Judges discount it | Say so. Run at least one real or staged clip through the video path. Never mix tiers in one number |

## 13. Rubric mapping
| Criterion (weight) | Where U-Jaga! scores |
|---|---|
| Working prototype and demo (35%) | Live console, 4-step demo sequence from the brief, offline, repeatable |
| Problem-solution fit (20%) | One user, one issue, the three scene stages, guards for the brief's own "where the signal can mislead" cases |
| AI use (15%) | Tracking, explainable urgency, guards, constrained routing |
| 5G integration (15%) | Measured real link, edge-event design, honest mock of priority uplink, 24/7 camera concept |
| Benefit and sustainability (10%) | Measured eval numbers, idle-time formula, bandwidth saving |
| Presentation (5%) | Demo-first story, one clear message |

## 14. Open questions
Answered by the ClearLane research (from the organiser's deck and FAQ as quoted there; confirm on Discord because we have not read the deck ourselves):
- Pitch format: Top 10 pitch live, 5 minutes plus 3 minutes of Q&A.
- WorkBuddy or CodeBuddy proof: required, 1 to 3 prompt screenshots, keys and emails blurred.
- Simulations may be used for the 5G slide if labelled.
- Submission: one Draft Owner, title 3 to 50 characters, 1 to 6 screenshots, links, 8 to 10 slide deck, and a prototype URL or recording with no sign-in barrier.

Still open (ask mentors Wed 9 Dec, 11:00 to 13:00):
1. What 5G evidence do judges expect, and is any EIP sandbox, edge or slicing access available to teams?
2. Where is the slide deck uploaded, since the form reportedly shows no deck field?
3. Is a recorded demo link acceptable as the prototype link, or is a hosted URL needed?
4. Is staged footage (including toy cars) acceptable if clearly labelled?
5. Is a consumer 5G phone hotspot acceptable evidence, labelled as not enterprise ULTRA5G?
