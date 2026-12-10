# Deck text: U-Jaga! (8 to 10 slides, 5 minutes plus 3 of questions)

Draft slide copy for the team to paste into a design tool. Every number is from our own runs and carries its label. **Replace nothing with a bigger number.** Items in [brackets] are for the team to fill in or confirm before submitting. Rubric weights: demo 35, fit 20, AI 15, 5G 15, benefit 10, presentation 5.

---

## 1. Cover
**U-Jaga!**
Spot it. Verify it. Clear it.
*Jaga simpang, jaga nyawa.*
AI NXT 2026, Challenge 02: Safer Urban Mobility and Incident Detection
[Team name, member names]

Speaker (10 s): "We built a guard's second opinion for a lane that must stay open."

## 2. The problem (fit, 20%)
**One stopped car looks the same as a stalled one.**
- A security post watches an access lane, for example the approach to a hospital emergency entrance.
- A short stop to hand over a patient is legitimate. A queue is not a blockage. A real stall is.
- A stop timer short enough to be fast flags the first two. One long enough to stay quiet reacts late.
- We do not know how often this happens in Malaysia. No public data measures it. [Add a source only if the team has opened and read it.]

Speaker (30 s): state the three look-alikes, then "so the question is not 'is a car stopped', it is 'is it worth a human walking over'."

## 3. Who it helps and the flow (fit)
Operator, marshal, site manager.
**Camera, detection, verify, evidence, human decision, route, marshal, clear.**
Two human gates stay: approve the diversion, dispatch the marshals.

## 4. Live demo (35%): the story, in six beats
Run presenter mode (press P, then Space).
1. Handover bay, long stop: **no alert**, and the screen says why.
2. A queue forms behind a waiting car: **no alert**. The pipeline strip shows Verify holding.
3. A car stalls: the alert arrives with evidence, urgency factors, and the time-to-alert race.
4. The shortest detour passes a busy crossing and is **rejected**. The safe one is proposed.
5. The feed dies: STALE, then FEED LOST. **Never green.**
6. The comparison, and what we have not tested.
Say once, early: **"Everything you see is simulated data, labelled T3."**

## 5. How the AI works (AI, 15%)
- **Perceive:** an object detector and tracker follow vehicles (YOLO with ByteTrack in the video path).
- **Decide:** detection is rule-based on purpose, so it is measurable and cannot invent an incident. An explainable urgency score shows its four factors.
- **Verify:** guards try to talk it out of the alert: red light, handover bay, queue leader, stale or conflicting input.
- **Plan:** shortest safe route that checks the pedestrian crossing and capacity.
- **Learn from the operator:** every dismissal records why (legitimate stop, ordinary queue, camera problem), so thresholds can be reviewed against real dismissals instead of guesses.
- **Check the camera itself:** each frame is checked. A dark or covered lens withholds detections and the console shows STALE, then FEED LOST. A picture that stops changing is flagged but still used, because a quiet lane with one stalled car can look frozen too.
- An optional language model could phrase the brief. It never decides.
- Built with [CodeBuddy / WorkBuddy: describe what you used it for, and attach the proof screenshots].
Honest line: "The real YOLO path is built. [If you have run it, say on which clip. If not: 'We have not yet run it on real footage.']"

## 6. Where 5G fits (5G, 15%)
- **Real, measured:** [phone to server round trip and clip upload, 5G against Wi-Fi: paste the numbers and the network labels, or delete this bullet].
- **Design:** a temporary camera on a 5G router, events and short clips sent, not continuous video.
- **Why 5G:** live video stays on the camera. The link carries events, plus a short evidence clip the moment an alert fires, and lets a temporary camera go up anywhere without laying cable.
- **Failure story:** if the link drops, or the camera goes dark or gets covered, the console says STALE, then FEED LOST. It never stays green. [Say "and the room light switches to NO LINK" only if the LED beacon is on stage.]
- **Simulated and labelled:** priority uplink for evidence clips. We found no public U Mobile developer API, so this is a mock.
- **Concept, not built:** an always-on camera on mains power with a UPS and an edge box.

## 7. We tested where it can mislead (fit and AI)
Scripted scenarios, 20 jittered runs each, **synthetic, labelled T3**.
| | U-Jaga! | Zone timer (41 s) | Global timer (98 s) |
|---|---|---|---|
| Alert time, stall with traffic queueing or passing | about 21 to 30 s | about 41 s | about 98 s |
| Alert time, lone stall, nobody around (160 s) | about 60 s | about 41 s | about 98 s |
| 45 s drop-off, 50 s red wait (held-out) | quiet | **false alerts** | quiet |
| 60 s stall with nobody around it (held-out) | caught 20 of 20 | detected | missed |
| 55 s stall, queue of 3 (held-out) | caught 20 of 20 | detected | clip too short to fire |
Say these three things plainly:
- The timers tie us on false alerts on our regression runs **by construction**. Their limits come from the same normal runs.
- The held-out set was written by us, after the thresholds were frozen. It is not independent.
- The 55 s stall with a queue of 3 used to be missed: the queue rule needs 4 cars and the lone-stop limit was 60 s. A head-of-lane stop without hazard lights now escalates at 40 s (a drop-off signals them, a breakdown usually does not), so both held-out stalls are caught while the 45 s drop-off stays quiet. Hazard lights are not guaranteed in the field, so this narrows the trade-off rather than closing it; the dismiss labels ("legitimate stop") show a real site the evidence to review the limit.
- For a lone stalled car a tuned zone timer (41 s) is still at least as early as we are (40 s, about even). We cannot fully tell a drop-off from a stall from the camera alone; hazard lights and operator dismiss reasons are the evidence we add.

## 8. Benefit, sustainability and what is next (benefit, 10%)
- Less time queueing with engines on. Existing cameras and phones are reused, and live video stays on the camera, so the link carries only events and short evidence clips. **We have not measured fuel or emissions.** [Add a figure only with its source and assumptions.]
- **Hotspot history per zone:** the site manager sees which access points block most often and how many alerts were dismissed, so marshals and signage go where they are needed.
- Limits we state: night, rain, motorcycles, real handover times, privacy law review.
- **Next:** a two-week shadow-mode pilot at one approach lane: the system runs silently while a guard logs real obstructions, so we learn how often it happens and how often we would have been wrong.
- **Ask:** [EIP Launchpad / introduction to the EIP pilot owner].

## 9. Close (presentation, 5%)
Spot it. Verify it. Clear it.
*Jaga simpang, jaga nyawa.*
[Contact]

---

## Likely hard questions and honest answers
1. **"Isn't this just a parking timer?"** Zone plus timer is a commercial feature, and we compared against exactly that. On our scripted runs we alert earlier, and we stay quiet on the drop-off and the red wait where a tuned timer false-alerts. We do not claim it holds on real roads.
2. **"Do hospitals have this problem?"** We have no partnership and no public frequency data. The shadow-mode pilot is how we would find out.
3. **"It is simulated. Why believe it?"** You should not believe it for real roads yet. It shows the decision logic, the false-alarm guards and the failure handling. Night, rain, glare and real handover times are untested.
4. **"You send tiny events, so why 5G?"** Live video stays on the camera on purpose. 5G carries the events and, when an alert fires, a short high-quality evidence clip the operator must see within seconds, and it lets a camera go up anywhere without cable. A dropped feed or a covered camera is shown, never hidden. [Add the measured phone numbers if you have them.]
5. **"Why not a bigger model?"** Detection must be measurable and must not invent incidents, so the decision is rule-based and the model only sees and phrases.

## Checklist before you export
- [ ] Every number on a slide is from `footage/synthetic/video_eval.md`, the eval table in the console, or a phone measurement you took, with its label.
- [ ] "Simulated, T3" is visible on any slide showing synthetic results.
- [ ] No real faces or plates in screenshots.
- [ ] Any policy or news claim has been opened and read, or removed.
- [ ] Slide 7 matches what the code does today (re-run the eval and update the table).
- [ ] PDF exported and a copy saved offline.


---

## Optional slide: does it only work on one road? (transfer test)
- We ran the same unchanged rules on four more synthetic layouts: a mall loading bay, a second hospital approach, a transit-hub drop-off kerb and a signalised junction arm. 30 scripted scenarios, 20 jittered runs each. Labelled **Simulated, T3**.
- Result on first run: every scenario met its expectation, 0 false alerts from U-Jaga! on the normal runs. Thresholds were frozen on Hospital A and not changed. Each route's comparison timers were calibrated on that route's own normal runs.
- What it shows: the logic does not depend on one road's coordinates. What it does not show: accuracy. We wrote the generator and the scenarios.
- Honest note: on a lone stall with no traffic around it, a tuned timer is earlier than U-Jaga! on three of the four routes (about 40 s against about 60 s). Our advantage is on queued or steered-around stalls and in staying quiet on legitimate stops.
- Source: `docs/ROUTES_RESULTS.md`. Console: Demo drawer, Route picker, Eval panel, "All routes".
