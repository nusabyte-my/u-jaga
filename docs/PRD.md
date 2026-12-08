# U-Jaga! Product Requirements Document

**Hackathon:** AI NXT 2026 (U Mobile EIP x KrackedDevs x Tencent Cloud), Challenge 02: Safer Urban Mobility and Incident Detection
**Status:** MVP in build. Draft for team review, Tue 8 Dec 2026.
**Tagline:** Spot it. Verify it. Clear it. (Malay closer: *Jaga simpang, jaga nyawa.*)
**Rule for every number in this document:** targets are ASSUMPTIONS until measured by our eval harness. Anything from the simulator is SYNTHETIC and labelled so on screen and in the deck.

---

## 1. Summary
U-Jaga! watches a junction, entrance or transport-hub approach over a 5G link, detects an obstructed access lane, and gives a security or traffic team a verified, location-specific alert with evidence. It then proposes a safe diversion and coordinates ground marshals from one console. It is built to avoid crying wolf: red lights, drop-offs and stale or conflicting sensors are explicitly handled.

## 2. Problem
From the brief: speeding, wrong-way movement or vehicles blocking critical access can go unnoticed until an incident escalates around building entrances, internal roads and transport hubs. Teams need timely information to recognise the situation and decide on a response. Two things go wrong in practice:
1. **Late or no detection.** Nobody is watching every approach all the time.
2. **Alert fatigue.** Systems that fire on every slowdown get ignored, so real hazards are missed.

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
| F11 | Eval harness: 6 scenarios x 20 jittered runs, reports latency, false advisories, precision, recall | Must |
| F12 | Phone network probe: RTT and uplink measured on the real link, labelled with the network name | Should |
| F13 | Video mode: fixed-camera footage through YOLO tracking and homography into the same schema, with snapshot and clip evidence | Should |
| F14 | Plain-text incident brief that states what is known and unknown | Should |
| F15 | Optional LLM-written brief with a template fallback | Could |
| F16 | Dashcam "mobile sensor" mode | Could (roadmap slide) |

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
| Network RTT on the phone page | Reported as measured, no target | Phone probe, labelled with network name |

If a target is missed, we report the real number. We do not tune the story to the target.

## 10. Sustainability angle (judging gives extra weight)
Faster clearance means less queue idling. Edge detection means events and clips instead of continuous video, which lowers bandwidth and energy. We express the benefit as a formula with sourced inputs, not a headline number: `idle minutes avoided per incident x vehicles queued x idling fuel rate`. The fuel rate must be sourced before the pitch or shown as an explicit assumption. Do not state a litres or CO2 figure unsourced.

## 11. Privacy and safety
- No plates, faces or identity data are stored. Evidence is a still and a short clip per incident only.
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

## 13. Rubric mapping
| Criterion (weight) | Where U-Jaga! scores |
|---|---|
| Working prototype and demo (35%) | Live console, 4-step demo sequence from the brief, offline, repeatable |
| Problem-solution fit (20%) | One user, one issue, the three scene stages, guards for the brief's own "where the signal can mislead" cases |
| AI use (15%) | Tracking, explainable urgency, guards, constrained routing |
| 5G integration (15%) | Measured real link, edge-event design, honest mock of priority uplink, 24/7 camera concept |
| Benefit and sustainability (10%) | Measured eval numbers, idle-time formula, bandwidth saving |
| Presentation (5%) | Demo-first story, one clear message |

## 14. Open questions (ask mentors Wed 9 Dec, 11:00 to 13:00)
1. What 5G evidence do judges expect, and is any EIP sandbox, edge or slicing access available to teams?
2. How long is the live pitch, and is a live demo allowed on our own laptop?
3. Is a recorded fallback video acceptable in the pitch?
4. What exact proof of WorkBuddy or CodeBuddy use must be submitted?
5. Is staged footage acceptable if clearly labelled?
