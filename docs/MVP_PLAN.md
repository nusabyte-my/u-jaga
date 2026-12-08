# U-Jaga! MVP plan, progress tracker and pitch outline

Deadline: **Thu 10 Dec 2026, 12:00 noon MYT** (one Draft Owner locks the submission). Top 10 pitch live from 1:00 PM at EIP Hub.
Last updated: Tue 8 Dec, evening. Update the Status column as work lands.

## 1. Scope cut lines
| Level | What | Rule |
|---|---|---|
| **MUST (demo cannot ship without)** | Simulator, detector with guards, six scenarios, console, diversion routing with rejected route, operator actions, marshal page, eval table | Finish first. This is the guaranteed demo |
| **SHOULD** | Phone 5G probe with measured RTT and uplink, real video path (fixed camera clip), evidence snapshot, incident brief | Do if MUST is green by Wed afternoon |
| **COULD** | LLM-written brief, dashcam mode, mascot, 24/7 camera mock-up slide | Only after SHOULD. Dashcam stays on the roadmap slide |
| **WON'T (MVP)** | Speeding, wrong-way, plate recognition, signal control, live U Mobile API | Say so in the pitch |

## 2. Team roles (up to 5 people, adjust to your team)
| Role | Owns | Name |
|---|---|---|
| Lead and Draft Owner | Submission, scope calls, mentor questions, final freeze | |
| Core and backend | Simulator, engine, router, server, eval | |
| Frontend | Console, marshal page, phone page | |
| Vision and field | Footage, calibration, real video path, 5G SIM measurements | |
| Pitch and design | Deck, demo script, backup video, brand | |

## 3. Timeline (MYT)
| When | Goal | Done when |
|---|---|---|
| **Tue 8 Dec, evening** | Foundations: contract, spec, scenarios, core, console, vision stub | Simulator runs S1 to S6 and the console shows all states |
| **Tue night** | Record footage: flowing traffic, red-light queue, stopped car (3 short fixed-view clips) | Clips saved and labelled REAL or STAGED |
| **Wed 9 Dec, 9:00 to 11:00** | Run everything together. Fix integration bugs. Get a v0 you can show | End-to-end demo runs on one laptop |
| **Wed 11:00 to 13:00** | **Mentoring.** Bring v0. Ask the open questions in the PRD | Answers recorded, scope adjusted |
| **Wed afternoon** | Real 5G measurement from the phone. Real video path on your clips. Evidence snapshots | Phone probe result saved with network label |
| **Wed evening** | Eval harness final run (20 runs per scenario). Freeze thresholds. Draft the deck | Eval table captured. Deck v1 |
| **Thu 10 Dec, 7:00 to 9:30** | Rehearse the demo twice end to end. Record the backup demo video. Fix only blockers | Backup video saved. Demo rehearsed twice |
| **Thu 9:30 to 10:30** | Check in at EIP Hub. Feature freeze at 10:30 | No new code after 10:30 |
| **Thu by 11:30** | **Submit** prototype, deck and any WorkBuddy or CodeBuddy proof. Draft Owner locks it | Submission confirmed. Do not wait for noon |
| **Thu 1:00 to 3:00 PM** | Top 10 live pitches, if shortlisted | |

## 4. Progress tracker
Legend: Not started, In progress, Built (unit-tested here), Verified (run end to end), Blocked.

| # | Work item | Owner | Status | Notes |
|---|---|---|---|---|
| 1 | Brief, rubric, scene images captured (`docs/BRIEF.md`) | | Verified | |
| 2 | Scenario spec and data (`docs/SCENARIO_SPEC.md`, `sim/scenarios.json`) | | Built | JSON parses. Thresholds are assumptions |
| 3 | Build contract (`docs/CONTRACT.md`) | | Built | Shared by all three build tracks |
| 4 | Core: simulator, engine, router, eval, server | | In progress | Track A. Python standard library only |
| 5 | Operator console, marshal page, phone page | | In progress | Track B. Offline static files |
| 6 | Vision: calibration, homography, stub, YOLO adapter, evidence | | In progress | Track C. Real YOLO path cannot be run in the build sandbox, so it needs a test on your laptop |
| 7 | Integration run: server + console + scenarios | | Not started | Needs items 4 and 5 |
| 8 | Fixed-view footage recorded (3 clips) | | Not started | Needs a person with a phone |
| 9 | Real video path run on your footage | | Not started | Needs item 8 and `pip install ultralytics opencv-python` |
| 10 | Phone 5G probe on a real U Mobile SIM | | Not started | Needs SIM and phone |
| 11 | Eval harness final run, numbers captured | | Not started | Needs item 4 |
| 12 | Deck v1 | | Not started | Outline in section 6 |
| 13 | Backup demo video | | Not started | Record after item 7 works |
| 14 | WorkBuddy or CodeBuddy proof screenshots | | Not started | Confirm requirement with mentors |
| 15 | Submission locked by Draft Owner | | Not started | Target Thu 11:30 |

## 5. Demo script (about 3 minutes, matches the brief's 4-step sequence)
1. **Normal movement (S1).** "31 km/h, lanes clear, crossing clear. Nothing fires." Show the calm state.
2. **Safety event (S2).** Start the stalled-vehicle scenario at 5x if time is short. Point to speed dropping and the queue growing. The alert arrives with location, evidence, urgency and the four factor bars.
3. **Verify and coordinate (S6).** Operator confirms. The system proposes a diversion and shows the **west route rejected because of a busy school gate**, east route proposed. Approve, dispatch, open the marshal page on a phone, then clear.
4. **False-alarm guard.** Run S3 (red light), S4 (drop-off), S5 (stale camera). Show the banner explaining why nothing fired, and UNVERIFIED asking for a human.
5. **Proof.** Show the eval table (SYNTHETIC) and the phone's measured RTT and uplink on the real network, with its label.

Backup plan: if anything breaks live, play the recorded video and say so. Do not improvise numbers.

## 6. Pitch slide outline (one idea per slide, demo-first)
Assumes about 5 minutes. Adjust once mentors confirm the length.

| # | Slide | Content | Rubric |
|---|---|---|---|
| 1 | **Cover** | U-Jaga! and "Spot it. Verify it. Clear it." Team names | Presentation |
| 2 | **The problem** | One stalled vehicle, a lane lost, six cars queued, and nobody knows. Use the brief's scenario | Problem fit 20% |
| 3 | **Who it helps** | Operator, marshal, site manager. One line each | Problem fit |
| 4 | **Live demo** | Run the demo script. Spend most of the time here | Demo 35% |
| 5 | **How the AI works** | Track vehicles, score urgency with visible factors, guards, constrained routing. Detection is rule-based on purpose | AI 15% |
| 6 | **Where 5G fits** | The real vs mock table: measured phone link, edge events not video, simulated priority uplink, 24/7 camera concept | 5G 15% |
| 7 | **We tested where it can mislead** | Red light, drop-off, stale sensor, unsafe diversion. Eval table, labelled SYNTHETIC | Problem fit, AI |
| 8 | **Impact and sustainability** | Less idling, less video bandwidth. Show the formula and state assumptions plainly | Benefit 10% |
| 9 | **Progress and roadmap** | Done today (list from the tracker). Next: real 24/7 5G camera pilot at an EIP site, speeding and wrong-way, sensor fusion. Ask: EIP Launchpad | Benefit, Presentation |
| 10 | **Close** | "Jaga simpang, jaga nyawa." Contact | Presentation |

## 7. "Progress and idea" slide content (slide 9)
**Built this week:** scenario engine with guards, explainable urgency, diversion routing with pedestrian check, operator console, marshal page, eval harness, phone 5G probe, video pipeline.
**Honest limits:** simulator data is synthetic, real-network 5G is measured on one phone, priority uplink is simulated, no live U Mobile API.
**Next 30 days (proposal):**
1. Pilot one 24/7 camera at an EIP site: PoE IP camera, 5G router, UPS, edge box.
2. Add speeding and wrong-way detection on the same pipeline.
3. Measure real false-alarm rate over a week of live footage.
4. Add priority-uplink evidence upload if the network exposes a quality-on-demand or slice interface.
**Ask:** EIP Launchpad incubation and access to the network team.

## 8. Definition of done for submission
- [ ] `python3 run.py` starts the server. Console loads at the local address with no internet.
- [ ] All six scenarios run and the eval table shows results with the SYNTHETIC label.
- [ ] Demo rehearsed twice end to end on the laptop used at the finale.
- [ ] Backup video recorded.
- [ ] Deck exported to PDF and a copy saved offline.
- [ ] Every number in the deck is either measured by the harness or phone, or labelled as an assumption.
- [ ] Mocked parts are labelled "simulated" in the UI and the deck.
- [ ] Footage licence and labels checked.
- [ ] Proof of WorkBuddy or CodeBuddy use attached if required.
- [ ] Draft Owner submitted before 11:30 on Thu 10 Dec.

## 9. Risks to watch daily
| Risk | Check |
|---|---|
| Integration surprises | Run all three tracks together by Wed 11:00 |
| No 5G SIM | Ask the team tonight who has one |
| Real video noisy | Keep the simulator path as the main demo |
| Late deck | Draft slides 1 to 3 and 9 tonight while code builds |
