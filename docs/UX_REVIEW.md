# UX review and iteration plan (Tue 8 Dec, 23:40)

Method: screenshots of the committed UI (git `HEAD`) in headless Firefox, served by the Node mock, at 1280 px and 375 px: console normal, console incident (S2 at 8x), marshal standby, phone probe. Nothing here is from the real-footage path.

## What already works (keep it)
- The state banner is the loudest thing on the screen when something is wrong. Colour, icon shape, word and a next-step line all say the same thing.
- Urgency is explained: four factors with weights, plus a speed and queue sparkline with the baseline drawn dashed.
- Honest labelling is everywhere: SYNTHETIC, T3, MOCK SERVER, "never alerts" on the handover bay.
- The blocked lane is hatched and the stopped vehicles are squares, so the map does not rely on colour alone.
- The marshal page is calm and readable: one message, large type, no horizontal scroll at 375 px.
- Empty states say what will appear and when.

## Problems, in order of cost to the demo
| # | Problem (evidence) | Why it hurts | Fix |
|---|---|---|---|
| 1 | **The next action is not next to the alert.** The banner says "confirm if the evidence shows a blocked lane", but the Confirm and Dismiss buttons live in the right column below the evidence. At 1280 px they are below the fold in the incident view. At 375 px the whole incident panel is about 1,500 px down, after the map | The one thing the operator must do is hidden. A judge watching the demo sees a long scroll | Put the response steps inside the banner as a four-step bar (Confirm, Approve diversion, Dispatch, Clear). The current step is the only primary button, "Dismiss as false alarm" is secondary. On narrow screens the order is banner, steps, map, evidence |
| 2 | **Six metric cells, four of them "—"** (network RTT, uplink, network, clip uplink) | Empty cells read as broken. They push the map and incident panel down about 70 px at 1280 and about 300 px at 375 | Show only cells that have data. When there is no link measurement, show one line: "Link not measured yet. Open Phone probe." |
| 3 | **Demo controls take a full band** (scenario, speed, Start, Stop, progress) on the operator view | It looks like a dev tool, and it hides the product | Fold them into a "Demo" drawer. Show a small "Replaying S2 at 8x" pill when running |
| 4 | **The map is a diagram, not a place.** Labels collide ("BLOCKED INC-001" over the lane, "main" over the vehicles, "L ETD approach lane" over the crossing). Six queued vehicles are packed into a roughly 40 px strip. The road graph loop reads as an abstract network | The map is the hero of the 35% demo score. The audience cannot count the queue or see the stall | Add a focused **scene view** of the approach: zoom to the lane, vehicles as small car shapes in an angled (isometric-style) projection that echoes the brief's own scenes, labels as callouts with leader lines so nothing overlaps. Keep the road graph as a small inset for the diversion |
| 5 | **The claim we pitch is invisible during the demo.** The three-arm comparison is a table at the bottom. Nothing live shows what a timer would have done on the same run | The strongest evidence is buried | Add a live **"Time to alert" race**: three bars for U-Jaga!, zone timer and global timer on the same run, each filling until that detector alerts. Honest by construction: the timers use the thresholds calibrated on normal runs only |
| 6 | **No presenter mode.** The six demo beats need manual scenario picks, speed changes and talking from memory | A 2-minute demo inside a 5-minute pitch cannot afford fumbling | **Presenter mode** (`?present=1` or key P): six numbered beats, one key (Space or arrow) per beat, each loads the scenario and shows the sentence to say and what to look at. Large type, chrome hidden |
| 7 | **Header is about 230 px at 375 px** (brand, tagline, site name, four chips, two links) | Wastes the first screen on a phone | Compact to one line plus a "more" row. Keep SYNTHETIC and the tier chip always visible |
| 8 | **No keyboard shortcuts** | Presenters use the keyboard | C confirm, A approve, D dispatch, X clear, Esc dismiss before confirm, P presenter mode, with a visible hint |
| 9 | Minor: scenario select and Start button heights differ; "Marshal view" and "Phone probe" look like plain text links | Small polish | Make them real nav buttons with the eight states |

## Better angle: the map
The brief's three scene images are isometric. We should answer in the same visual language, in our own drawing: an angled view of the approach lane where the audience can *see* a car stop, a queue of six form, a second car steer around it, and the diversion fork away. Fall back to the current flat map if the angled view is not ready, but fix the label collisions either way.

## Better angle: the pitch
- **Lead with the ambulance lane, not the junction.** A hospital approach has a named operator, and the policy anchor (to verify) gives the stakes.
- **The hook is the race.** "We compared against what you can already buy: a stop timer. On the same scripted runs a tuned zone timer alerts about 36 to 41 s after the stall and U-Jaga! about 22 s." Say the cost openly: the timers also had zero false alerts, but that is guaranteed because we set their limits from the same scripted normal runs, so it proves nothing. Our edge is earlier alerts, and not alerting on handovers or queue leaders. See `docs/LOGIC_REVIEW.md` for the wording that survives a sceptical judge.
- **Two honest sentences earn trust:** "Everything you see is simulated, labelled T3." and "The real-footage path is built, and here is one clip run through it" (once the clip exists).
- **5G angle: the clip is the product.** Alerts are tiny. The evidence clip is what needs the uplink, so we report clip upload p50 and p95 on 5G against Wi-Fi, and show what happens when the feed dies (STALE, then FEED LOST, never green).
- **Close on the pilot:** two weeks of shadow mode at one approach lane to measure real frequency and false alerts before any dispatching.

## Iteration plan (starts when the video-upload agents finish, to avoid edit conflicts)
| Track | Scope | Files |
|---|---|---|
| H web UX | Problems 1, 2, 3, 6, 7, 8, 9 and the label-collision fixes for 4. Scene view if time allows | `web/` |
| I core | Online "arms live" in the engine: zone timer and global timer run alongside U-Jaga! with the calibrated limits, exposed as `snapshot.arms_live`, so problem 5 is real data, not a mock | `ujaga/engine.py`, `ujaga/baselines.py`, `tests/` |

`arms_live` shape (additive, optional): `{"ujaga": {"alert_t": 22.4}, "zone_timer": {"T_s": 41, "alert_t": null, "would_alert_in_s": 18.6}, "global_timer": {...}}`, with `null` when not yet alerted and the calibrated `T_s` always shown.

## Definition of done for the iteration
- All suites pass. Screenshots re-taken and looked at at 320, 375, 414, 768 and 1280 px. No horizontal overflow.
- The incident screen has Confirm visible without scrolling at 1280x800 and within one screen at 375 px.
- Presenter mode walks all six beats with the real server, ending on FEED LOST.
- Anti-slop gate re-run on the incident and presenter screens. No axis under 3.
- Nothing invented: every number on screen comes from the engine or is marked n/a.
