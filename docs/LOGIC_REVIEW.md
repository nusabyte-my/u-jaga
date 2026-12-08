# Independent logic review (Tue 8 Dec, night) and what we do about it

Reviewer: a clean-context agent, read-only, with small reproductions run against the real modules. Commit reviewed: `980bf1a`. Numbers below were reproduced by the reviewer unless marked otherwise.

## What this changes in the pitch (read this first)
| We had | Say instead |
|---|---|
| "100% recall, 0 false alerts" | "On our scripted scenarios, as a regression check. Thresholds were tuned on them, so this is not held-out accuracy." Until a held-out set exists, never call it accuracy |
| "The timers tie us on false alerts" | "By construction": each timer's limit is the longest normal dwell in the same scripted normal scenarios, plus 5 s. A tie is guaranteed, so it is not evidence either way |
| "A global timer misses 2 of 3 incidents" | "A global timer needs about 98 s to fire." Its 33% recall is partly an artefact: S2 lasts 150 s and the stall starts at 75 s, so a 98 s timer cannot fire before the clip ends. With S2 lengthened to 200 s it detects 20/20, and overall recall is 0.67 |
| "The zone timer misses short blockages" | "At about the same recall, the zone timer alerts 36 to 41 s after the stall, U-Jaga! about 22 s." The zone timer's 0.983 is one S9 run (a 45 s stall against T = 41 s). With a smaller margin it ties on recall, with some false alerts |
| "Alerts open at HIGH urgency" | "Urgency rises to high as the stall persists." At alert time the score is 0.701 against a 0.70 boundary, and a queue of 4 to 5 gives medium |
| Latencies 18 to 33 s | Do not quote minimums. They are measured from the nominal stall start, not the jittered one, so some sit below the 20 s and 30 s dwell rules |

The defensible claim is: **at similar recall on scripted scenarios, U-Jaga! alerts earlier than a tuned stop timer, and it does not alert on handovers or queue leaders. Real-footage accuracy is untested.**

## Eval validity
| Sev | Finding | Fix |
|---|---|---|
| High | Calibration seeds (1 to 10) and test seeds (1000 to 1019) are disjoint, but both come from the same nine scripted scenarios with small jitter. U-Jaga!'s own thresholds were also tuned on them (for example `bypass_dwell_s` = 30 keeps S4 quiet and lets S9 fire) | Add 4 to 6 **held-out variants** written after thresholds are frozen (stall 25 to 60 s, drop-off 45 s, red 50 s, queue 3 to 5, other jitter), reported separately and labelled held-out. Add "by construction" to the generated note |
| High | S2 is too short for the global timer to fire (see above) | Lengthen S2 to at least T plus margin, or report "not fired by clip end" separately from "missed" |
| Medium | The zone timer's recall gap depends on `baseline_margin_s`: margin 5 gives T = 41 s, recall 0.983, 0 false alerts. Margin 2 gives T = 38 s, recall 1.0, 2 false alerts. Margin 0 gives T = 36 s, recall 1.0, 11 false alerts | Report the margin and the sensitivity. Claim latency, not recall |
| Medium | Latency is measured from the nominal stall start, but the simulator jitters it by +/-3 s. Reported S2 mean 22.05 s against 21.12 s from the real first-stationary event | Return the true stall start from the generator and use it for all three arms |
| Medium | The generated note compares the global timer's mean over S6 only with U-Jaga!'s mean over S2, S6 and S9 | Compare on runs both arms detected |
| Medium | Legacy totals and per-arm scores use different definitions (precision divides run counts by alert counts; legacy recall counts alerts before the incident start; `unverified_rate` is per scenario, not per run) | Quote only the per-arm numbers, or align the definitions |

How S5, S7 and S8 are scored is fair on events and dwell. The timers get no signal, queue or head-of-lane information, which is the intended difference.

## Engine
| Sev | Finding | Fix |
|---|---|---|
| Medium | Out-of-order events overwrite a newer track record (`engine.py` track update). A `ts=23` event after 25 s of stillness resets `still_since`. `run_video`'s retrying poster can cause this | Ignore an event whose `ts` is older than the stored record |
| Medium | A negative `speed_kmh` is accepted and makes a moving car "stationary" | Require `speed_kmh >= 0` |
| Low | "Never NORMAL while stale or lost" breaks when an advisory is dismissed while the feed reads lost: state NORMAL, feed lost | In the dismiss branch, restore UNVERIFIED if any feed reason is active |
| Low | One invalid or far-future event rejects the whole batch after earlier events were already applied; the poster then drops the full 200-event chunk | Validate the whole batch first, then apply |

No bug found in: concurrent snapshot reads against replay and operator actions (73k reads, no torn state), duplicate confirm or approve (409, serialised), NaN and inf (rejected), stuck states (exits only through operator actions, by design).

## Real-footage path (`vision/`)
| Sev | Finding | Fix |
|---|---|---|
| High | **ID stitching can merge different vehicles.** A stalled car missed for one frame plus any new id within 2 m hands the stalled car's stable id to the newcomer. Reproduced: two raw ids emitted the same `track_id` every frame and the stalled car showed `stationary=False`. An overtaking car in a bypass pass is the exact trigger | Stitch only if the old raw id has not reappeared. Otherwise give the newcomer a fresh stable id. Require the newcomer to be stationary for one window first |
| Medium | The bypass path counts traffic in other lanes. A car stopped at x=40 in the 10 m access zone, with cars flowing at x=46 in their own lane, raised an incident via bypass at t = 31 s | Cap the lateral offset (about 4.5 m, `bypass_max_lateral_m`) and require the passer to have started near the stopped car's lane |
| Medium | No catch-up when YOLO runs below real time: lag grows, `age_ms` passes 3 s, the feed goes STALE then UNVERIFIED. On a CPU laptop this can pin the demo in UNVERIFIED | Skip frames when lag exceeds about 1 s, or lower `--fps` |
| Medium | `ts = t0 + t` uses the sender's clock. The server rejects `ts` more than 5 s ahead, and a clock behind makes everything stale. A phone or second laptop over 5G is the risky case | Check both clocks before the demo, or offset by `received_ts` |
| Medium | With no `--signal-file` the red-light guard is silently off. A signalised clip can raise a queue-path incident on every red wait | Log a loud warning at least |
| Low | `t = idx / src_fps` assumes a constant frame rate. Variable-rate phone clips scale speed and dwell | Use the capture's millisecond position |
| Low | The stub has no noise, occlusion or tracker misses, so green vision tests say nothing about homography noise | Run one real clip with `--dry-run` and read the stationary and speed output before Thursday |

## Dead code and contradictions (Low)
Unused `GUARDS` and `_after_clear`, an unused `STATE_RANK` import, `label` meaning two things (a detection class in `vision/`, an evidence tier in the engine), a queue helper in `vision/` that counts only vehicles under 5 km/h while the engine counts all tracked vehicles in the zone, a validation message that says "green or red" but accepts amber and yellow, and `requires_operator_approval` that can never fail in a replay.

## Fix order (before Thursday 11:00)
1. Held-out scenario set, "scripted regression" wording and "by construction" note.
2. Global-timer censoring: lengthen S2 or separate "not fired" from "missed".
3. Latency from the true stall start, for all arms.
4. ID-stitch false-merge guard, then one real clip with `--dry-run`.
5. Cheap guards: bypass lateral cap, event ordering, `speed_kmh >= 0`, missing signal-file warning, frame skipping when lagging, dismiss-while-lost.
