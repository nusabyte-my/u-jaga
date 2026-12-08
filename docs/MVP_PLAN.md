# U-Jaga! MVP plan, progress tracker and pitch outline

**Deadline:** Thu 10 Dec 2026, 12:00 noon MYT (hard stop). One Draft Owner locks the submission. Plan to submit by **11:00**.
**Top 10 pitch:** live from 1:00 PM at EIP Hub. Format per the ClearLane research notes: **5 minutes plus 3 minutes Q&A**. Confirm on Discord, we have not read the organiser deck ourselves.
Last updated: Tue 8 Dec, 8:40 PM. Update the Status column as work lands.

## 1. Scope cut lines
| Level | What | Rule |
|---|---|---|
| **MUST** | Simulator, detector with guards, 9 scenarios, console, diversion routing with rejected route, operator actions, marshal page, eval with timer baselines, feed-health states, tier labels | Built (see tracker). Keep it green |
| **SHOULD** | Real video path on one clip, phone probe and clip uplink test on a real 5G SIM, bypass path, evidence snapshot, incident brief, Postgres history | Do tomorrow morning |
| **COULD** | LLM-written brief, dashcam mode, hosted replay URL, mascot | Only after SHOULD |
| **WON'T (MVP)** | Speeding, wrong-way, plate recognition, signal control, live U Mobile API, automatic dispatch | Say so in the pitch |

## 2. Team roles (up to 5 people, adjust to your team)
| Role | Owns | Name |
|---|---|---|
| Lead and Draft Owner | Submission form, scope calls, mentor questions, freeze | |
| Core and backend | Simulator, engine, router, server, eval, Postgres | |
| Frontend | Console, marshal page, phone page | |
| Vision and field | Footage, calibration, real video path, 5G measurements | |
| Pitch and design | Deck, demo script, backup video, brand | |

Choose the Draft Owner **before** anyone presses "Draft & submit". Only that person can edit or submit, and a draft cannot be deleted.

## 3. Timeline (MYT). Freeze earlier than we first planned
| When | Goal | Done when |
|---|---|---|
| **Tue 8 Dec, night** | v1.1 build lands (core and web). Record footage. Draft slides 1 to 3 and 8 | `python3 run.py` shows the new states and the eval comparison |
| **Wed 9 Dec, 8:00 to 11:00** | Real video path on your clip. Phone probe and clip uplink on the 5G SIM and on Wi-Fi. Screenshot results with labels | Two saved uplink runs. One clip run through YOLO |
| **Wed 11:00 to 13:00** | **Mentoring.** Bring the build. Ask the open questions in `docs/PRD.md` section 14 | Answers written down |
| **Wed 13:00 to 15:00** | Fix what the mentors flagged | |
| **Wed 15:00** | **Metrics freeze.** Run the final eval (20 runs per scenario, three arms) and save the output. No threshold changes after this | `docs/eval_final.md` or a saved screenshot |
| **Wed 15:00 to 18:00** | Deck draft. WorkBuddy or CodeBuddy proof screenshots. Cover screenshots | Deck v1 |
| **Wed 18:00** | **Rehearse** the demo twice, timed to the 5-minute format | |
| **Wed 20:00** | **Record the backup demo video** (screen capture with narration). Do two takes of the feed-lost moment. Upload unlisted, no sign-in | Link works in a private window |
| **Wed 21:00** | **Feature freeze.** Only blockers after this | Tag the commit `submission-candidate` |
| **Thu 10 Dec, 7:00 to 9:00** | Final rehearsal. Check the demo laptop, power, cables, offline run | |
| **Thu 9:00** | Draft Owner fills the form and **saves the draft early** | Draft saved |
| **Thu by 11:00** | **Submit as final.** Drafts auto-freeze at 12:00. Do not wait for it | Confirmation seen |
| **Thu 1:00 to 3:00 PM** | Top 10 live pitches, if shortlisted | |

## 4. Progress tracker
Legend: Not started, In progress, Built (unit-tested here), Verified (run end to end), Blocked.

| # | Work item | Owner | Status | Notes |
|---|---|---|---|---|
| 1 | Brief, rubric, scene images (`docs/BRIEF.md`) | | Verified | |
| 2 | Scenario spec and data | | Verified | S1 to S9 built and replayed. Thresholds are assumptions |
| 3 | Core: simulator, engine, router, eval, server | | Verified | 170 tests, end-to-end check, live stub run |
| 4 | Operator console, marshal page, phone page, dark theme | | Verified | Screenshots checked at 320 to 1280 px. Keyboard focus and screen reader not tested |
| 5 | Vision pipeline (stub path) | | Built | 89 tests, stub streamed live to the server. **Real YOLO path never run**, needs your laptop |
| 6 | Postgres storage | | Built | SQL tested on real Postgres 18. psycopg wiring never run |
| 7 | Research merged (`docs/research/phase1-decision.md`) | | Verified | Byte-identical to the `clearlane-phase1` branch file |
| 8 | v1.1 core: handover zone, feed health, alert age, timer arms, bypass path, S7 to S9 | | Verified | `docs/CONTRACT_v1.1.md`. Timers tie us on false alerts, we win on speed and short blockages (synthetic) |
| 9 | v1.1 web: feed-lost banner, alert age, arms table, clip uplink test | | Verified (Firefox only) | Crawled against the real server. Real phone, 5G, keyboard-only and screen reader not tested |
| 10 | Fixed-view footage (3 clips, `docs/FOOTAGE_BRIEF.md`) | | Not started | Needs a person with a phone |
| 11 | Real video path run on your footage | | Not started | `pip install ultralytics opencv-python` |
| 12 | Phone probe and clip uplink on a U Mobile 5G SIM and on Wi-Fi | | Not started | Label as consumer 5G, not enterprise ULTRA5G |
| 13 | Final eval run (metrics freeze) | | Not started | Wed 15:00 |
| 14 | Deck, 8 to 10 slides, PDF | | Not started | Outline in section 6 |
| 15 | Backup demo video, unlisted, no sign-in | | Not started | Wed 20:00 |
| 16 | WorkBuddy or CodeBuddy proof screenshots | | Not started | Capture while building. Blur keys and emails |
| 17 | Submission locked by the Draft Owner | | Not started | Target Thu 11:00 |

## 5. Demo script (about 2 minutes, inside a 5-minute pitch)
Keep each beat to what the screen shows. Say the label: "Simulated data, tier T3."
1. **Normal and a legitimate stop (S1, S7).** Calm console. A vehicle stops at the handover bay for a long time. Show WATCH and the words "never alerts". "A patient handover is allowed."
2. **The comparison (S8).** A queue forms behind a waiting lead car. U-Jaga! stays quiet. Show the zone timer arm that flagged the queued cars. "A timer short enough to be fast flags people waiting."
3. **A real blockage (S2).** A vehicle stalls in the approach lane. Alert arrives with evidence, urgency and why. Show alert age counting up.
4. **Coordinate (S6).** Confirm. Diversion proposed, the west route rejected because of the pedestrian gate. Approve, dispatch, open the marshal page on a phone, clear.
5. **Feed lost (S5 or a live unplug).** Within 3 s: "Cannot confirm lane is clear". At 10 s: FEED LOST. Never green.
6. **Proof strip.** Eval table with the three arms and the honest note. Phone result: clip upload p50 and p95 on 5G and on Wi-Fi, with labels.

Backup: if anything breaks live, play the recorded video and say so. Do not improvise numbers.

## 6. Pitch slide outline (8 to 10 slides, PDF)
| # | Slide | Content | Rubric |
|---|---|---|---|
| 1 | **Cover** | U-Jaga! "Spot it. Verify it. Clear it." Team name, challenge | Presentation |
| 2 | **Problem and users** | Hospital approach lane: a legitimate drop-off and a stall look alike. Timers cry wolf or react late. State what we do not know: no Malaysian frequency data | Fit 20% |
| 3 | **Solution and flow** | Camera, AI, evidence card, confirm, route, marshal, clear | Fit |
| 4 | **Live demo** | Script above. Most of the time here | Demo 35% |
| 5 | **How the AI works** | Detector and tracker, context rules (head of lane, bypass, handover), explainable urgency, constrained routing. Detection is rule-based on purpose. CodeBuddy or WorkBuddy use | AI 15% |
| 6 | **Where 5G fits** | Real: measured phone link, clip uplink p50 and p95. Simulated, labelled: priority uplink. Concept: 24/7 camera and edge box. Feed lost and alert age | 5G 15% |
| 7 | **We tested where it can mislead** | The three-arm eval table, the honest note, tier labels. Say what is self-graded | Fit, AI |
| 8 | **Benefit, sustainability, next step** | Idle-time formula with stated assumptions, uplink saved by sending events. Limits (night, rain, motorcycles, real handover times, PDPA). Next: two-week shadow-mode pilot at one site. Ask: EIP Launchpad | Benefit 10% |
| 9 (optional) | **Close** | "Jaga simpang, jaga nyawa." | Presentation |

**Three hard questions to prepare (from the research):**
1. "Isn't this a parking timer Axis or Hikvision already sell?" Yes, zone plus timer is commercial. We compare against exactly that and report ties.
2. "Do hospitals actually have this problem?" No partnership, no public frequency data. The shadow-mode pilot is how we would find out.
3. "It is simulated or toy cars. Why believe it at a real site at night in rain?" It does not prove that. It tests the decision logic. Night, rain, glare, motorcycles and real handover times are untested.

## 7. Submission checklist (from the research notes, confirm on Discord)
- [ ] One **Draft Owner** chosen first
- [ ] Title (3 to 50 characters), summary, description (10 to 3,000 characters) covering problem, AI, 5G and value
- [ ] 1 to 6 screenshots, at most 4 MB each, the first is the cover
- [ ] **WorkBuddy or CodeBuddy proof:** 1 to 3 prompt screenshots, at most 4 MB, keys and emails blurred
- [ ] Links: prototype (URL or recording, no sign-in), GitHub, demo video. Up to 5 tech tags
- [ ] 8 to 10 slide deck, PDF preferred. The form reportedly has no deck field, so ask on Discord where it goes
- [ ] Draft saved early, **Submit as final** before 11:00

## 8. Definition of done for submission
- [ ] `python3 run.py` starts the server. The console loads with no internet.
- [ ] All nine scenarios run. The eval table shows three arms, the calibrated timer limits and the note, with the SYNTHETIC and tier label.
- [ ] Demo rehearsed twice end to end on the finale laptop, timed.
- [ ] Backup video recorded and opens in a private window.
- [ ] Deck exported to PDF and saved offline.
- [ ] Every number in the deck is measured by the harness or the phone, or labelled as an assumption.
- [ ] Mocked parts are labelled "simulated" in the UI and the deck.
- [ ] Footage licence and labels checked. Faces and plates blurred in deck stills.
- [ ] Policy and news claims opened and read before they appear on a slide, or removed.
- [ ] Proof of WorkBuddy or CodeBuddy use attached.
- [ ] Draft Owner submitted before 11:00 on Thu 10 Dec.

## 9. Risks to watch daily
| Risk | Check |
|---|---|
| A timer ties us | Report it, narrow the claim, do not retune after the metrics freeze |
| Real video noisy | Keep the simulator path as the main demo. Run one clip for credibility |
| No 5G SIM | Ask the team tonight who has one |
| No prototype URL or recording | Record the video Wed 20:00. Optional hosted replay later |
| Late deck | Draft slides 1 to 3 and 8 tonight |
