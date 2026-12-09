# Mentoring brief (Wed 9 Dec, 11:00 to 13:00). One page. Print it or keep it open.

## 30-second description
U-Jaga! watches an access lane (lead example: a hospital emergency approach) over a 5G link and tells a human when a lane is genuinely blocked, with evidence and a safe diversion. It is built to stay quiet on handovers, queue leaders, red lights and stale feeds, and it says so when it cannot tell.

## What to show (3 minutes, presenter mode: press P, then Space)
1. A long stop at the handover bay: no alert, and the screen says why.
2. A queue behind a waiting car: no alert.
3. A stalled car: alert with urgency factors, the pipeline strip and the time-to-alert race.
4. The detour that is rejected for a busy crossing.
5. The camera feed dying: STALE, then FEED LOST, never green.
6. The evaluation table, with the limits stated.

Say once, early: **everything is simulated data, labelled T3. Real footage is not yet tested.**

## What we can honestly claim
- On our scripted scenarios, U-Jaga! alerts about 22 s after a stall and a tuned stop timer about 41 s.
- It stayed quiet on a 45 s drop-off and a 50 s red wait where a tuned zone timer false-alerted (held-out set, written after thresholds were frozen, not independent of us).
- Timers tie us on false alerts on our regression runs **by construction** (their limits come from the same normal runs). Do not present that as a win.

## What we must admit
- **U-Jaga! does not alert on a lone stalled car** with no queue of 4 and no passing traffic (held-out H2 and H5). The zone timer catches those.
- The real YOLO path has never run. A classical detector on generated clips matched 8 of 10 runs, missed S9, and false-alarmed S3 without a signal file.
- The 5G numbers are not measured yet.
- The LED beacon firmware was never compiled or flashed.

## Questions to ask (in this order)
1. **Submission.** Is a recorded demo link acceptable as the prototype link, or must it be a hosted URL with no sign-in? Where is the slide deck uploaded, since the form reportedly has no deck field?
2. **5G evidence.** What do the judges expect to see? Is any EIP sandbox, edge or slicing access available to teams? Is a consumer 5G phone hotspot, clearly labelled as not enterprise ULTRA5G, acceptable evidence?
3. **Pitch.** Confirm 5 minutes plus 3 minutes of questions. Can we demo live on our laptop, with a recorded fallback?
4. **Footage.** Is generated (simulated) video acceptable if clearly labelled, alongside any real or staged clip?
5. **Pilot.** Who owns pilots at EIP? Would a two-week shadow-mode pilot at one approach lane be of interest?
6. **Tencent proof.** What exactly counts as proof of WorkBuddy or CodeBuddy use, and how many screenshots?

## Ask for feedback on
- Is "approach-lane obstruction verification" a clear name for what we do?
- Which one thing would make the 5G role more convincing?
- Would a lone-stall alert at 60 s be better than staying silent?

## Do not
- Quote any figure as "accuracy".
- Claim U Mobile network integration, SMS delivery, or hardware tested.
- Paste organiser slides that are marked private.
- Show real faces or plates without consent.

## Capture during the session
Answers to 1 to 6, the names of anyone who offers a contact, and anything they say a judge will look for.
