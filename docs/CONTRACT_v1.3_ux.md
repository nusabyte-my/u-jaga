# U-Jaga! contract v1.3: UX iteration (additive, all fields optional)

Builds on `CONTRACT.md`, `CONTRACT_v1.1.md` and `CONTRACT_v1.2_video_upload.md`. The UI is built against the mock first. Track I is adding the two new snapshot fields to the real engine at the same time; the UI must work when they are absent.

## New snapshot fields (from Track I; the UI treats both as optional)
```json
"arms_live": {
  "note": "Timer limits calibrated on synthetic normal runs",
  "ujaga":        {"alert_t": 22.4},
  "zone_timer":   {"T_s": 41, "alert_t": null, "would_alert_in_s": 18.6},
  "global_timer": {"T_s": 98, "alert_t": null, "would_alert_in_s": 75.6}
},
"stages": [
  {"id": "perceive", "label": "Perceive", "status": "ok",    "text": "6 tracks, feed fresh", "t": 74.0},
  {"id": "detect",   "label": "Detect",   "status": "alert", "text": "Stationary 24 s in lane, via queue", "t": 98.0},
  {"id": "verify",   "label": "Verify",   "status": "ok",    "text": "No guard applies", "t": 98.0},
  {"id": "analyze",  "label": "Analyze",  "status": "ok",    "text": "High, score 0.82", "t": 98.0},
  {"id": "plan",     "label": "Plan",     "status": "ok",    "text": "East route proposed, west rejected", "t": 98.0},
  {"id": "alert",    "label": "Alert",    "status": "alert", "text": "Advisory raised", "t": 98.0},
  {"id": "human",    "label": "Human",    "status": "idle",  "text": "Waiting for confirm", "t": null}
],
"trace": [{"t": 98.0, "stage": "detect", "text": "Stationary 24 s in lane, via queue"}]
```
- `status` is one of `idle`, `ok`, `hold`, `alert`. `hold` means a guard stopped something (amber, pause glyph, the word "Held").
- `arms_live.*.alert_t` is engine time in seconds since the true stall start (not scenario time), `null` until that detector alerts. `would_alert_in_s` counts down while a candidate stop is in progress, `null` otherwise.
- Never invent a stage timing in the UI. If `t` is null, show nothing.

## Screens (Track H)
Binding references: `docs/UX_REVIEW.md` (problems 1 to 9 and the iteration plan), `docs/UI_PATTERNS.md` (patterns and snippets), `docs/DESIGN.md` (tokens, eight states, anti-slop gate), `docs/PITCH_ANGLE` ideas in `docs/UX_REVIEW.md` ("Better angle").

### 1. Action bar inside the state banner
Four steps (Confirm, Approve diversion, Dispatch marshals, Clear) as a stepper with a progress line. The current legal step is the only primary button. Finished steps show the drawn check. `Dismiss as false alarm` is secondary and only available before Confirm. Disabled steps show their reason. Keyboard: C, A, D, X, Esc as in the UX review, with a visible hint and no firing while typing in an input. At 1280x800 and at 375 px the action bar is visible without scrolling in the incident state. On narrow screens the order is banner, action bar, map, evidence.

### 2. Metric strip
Show only cells that have data. When none of the link measurements exist, show one line "Link not measured yet. Open Phone probe." and no empty cells.

### 3. Demo drawer
Scenario picker, speed, Start and Stop move into a collapsible "Demo" drawer (closed by default when a live source is connected, open otherwise). While a scenario runs, show a small pill "Replaying S2 at 8x" with Stop.

### 4. Compact header
One line on desktop and a short row on mobile. SYNTHETIC and the tier chip are always visible. Nav items become real buttons with the eight states.

### 5. Agent pipeline strip (task-list pattern)
Seven stages from `snapshot.stages`, header computed from the data ("5 of 7 clear, 1 holding"). Only the stage that is currently deciding animates. `hold` is a distinct state with its own glyph and word. The trace detail is a disclosure (`aria-expanded`): open while an incident or hold is live, collapses about 600 ms after it resolves, keeps a one-line summary, and a manual toggle stops the auto behaviour. If `stages` is absent, the strip is hidden.

### 6. Time-to-alert race
Three horizontal bars on one shared axis from `snapshot.arms_live`: U-Jaga!, zone timer, global timer. Fill with the engine clock, a marker at each `alert_t`, and for a running timer a label such as "would alert in 18.6 s". Always show the timers' calibrated `T_s` and the `note`. No winner colouring; text states the difference when both have alerted ("U-Jaga! alerted 19 s earlier on this run"). Under reduced motion there is no animation, only text and static bars. If `arms_live` is absent, hide it. It must say SYNTHETIC wherever the engine label is synthetic.

### 7. Presenter mode (`?present=1` or key P)
Six numbered beats, one key each (Space or ArrowRight next, ArrowLeft back, Esc exit), a horizontal stepper at the top, large caption text, chrome hidden, the action bar and race bar kept. Each beat starts its scenario with a `POST /api/scenario/start` at the speed given, shows the sentence to say and what to look at. Beats (editable data in `web/js/present-script.js`):
| # | Scenario | Speed | Say | Look at |
|---|---|---|---|---|
| 1 | S7_handover_long | 8 | "A car stops at the handover bay for ninety seconds. That is allowed, so no alert." | The handover bay and the amber WATCH |
| 2 | S8_queue_leader_waits | 8 | "A queue forms behind a waiting car. Still no alert." | The pipeline strip: Verify holds |
| 3 | S2_stalled_vehicle | 8 | "Now a car stalls in the lane. The alert arrives with the evidence and why." | The banner, urgency factors, and the race bar |
| 4 | S6_diversion_crossing_risk | 8 | "The shortest detour passes a busy school gate, so it is rejected." | The map: rejected and proposed routes; action bar steps |
| 5 | S5_stale_conflicting_sensor | 8 | "If the camera feed dies, we say so. We never show all-clear on old data." | STALE then FEED LOST, never green |
| 6 | none (proof) | - | "These are scripted scenarios, labelled simulated. Here is the comparison and what we have not tested." | The evaluation table with the arms and the note |
The script must not contain any number that is not read from the snapshot at run time. Show the live value, never a hard-coded one. A one-line footer in presenter mode always says "Simulated data, tier T3" (or the live tier).

### 8. Map label collisions
Fix the overlaps seen in the audit ("BLOCKED INC-001" over the lane, "main" over vehicles, "L ETD approach lane" over the crossing, stacked labels near the junction). Use callouts with short leader lines for zone labels, move edge labels off the lanes, and make the queue readable (larger vehicle marks, or a zoomed inset of the approach). The flat map stays; an angled "scene view" is optional and only if everything else is done and verified.

## Definition of done (Track H)
- `node --check` on all JS, `node web/dev/check.mjs --mock` green, check against the real server in a single command that starts and stops it.
- Real screenshots at 320, 375, 414, 768 and 1280 px of: normal, incident (action bar visible without scrolling), hold (S7), feed lost (S5), race bar mid-run and finished, presenter mode, and the demo drawer. Look at each; fix what is wrong. No horizontal overflow anywhere.
- Contrast at least 4.5:1 for every new pair. Eight states on every new control. Anti-slop gate re-run on the incident, presenter and race screens, no axis under 3.
- Keyboard: Tab order sensible, visible focus, shortcuts documented on screen and disabled while typing.
- Legacy mode: with `stages`, `arms_live` and the v1.1 and v1.2 fields stripped (`/api/dev/legacy?on=1` in the mock), nothing breaks.
