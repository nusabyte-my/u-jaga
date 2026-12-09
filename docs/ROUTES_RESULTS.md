# Routes: first-run results (v1.4)

All SYNTHETIC (tier T3). Our own generator, our own layouts, 20 jittered runs per scenario, seeds 1000 to 1019.
Thresholds in `sim/scenarios.json` `config` are the Hospital A values and were not changed for any route.
Each route's timers (T) are calibrated on that route's own normal-only runs, same recipe as Hospital A.
Reproduce with `python3 -c "import ujaga.config as c, ujaga.evalharness as e; print(e.run_routes(c.load(), repeat=20)['summary'])"` or the console "All routes" button (repeat 10).

## What was run

| Route | Kind | Scenarios | Zone timer T | Global timer T |
|---|---|---|---|---|
| Hospital A (site-demo-01) | emergency approach | S1 to S10 (+ H1 to H6 held-out) | 41 s | 98 s |
| Mall bay (site-mall-bay-02) | service road | 7 | 39 s | 82 s |
| Hospital B (site-hospital-b-03) | emergency approach | 7 | 41 s | 69 s |
| Transit hub (site-hub-dropoff-04) | drop-off kerb | 8 | 42 s | 129 s |
| Junction arm (site-junction-05) | signalised arm | 8 | 75 s | 79 s |

## First-run result (20 runs per scenario)

| Route | U-Jaga! recall | U-Jaga! false alerts | Zone timer recall / false | Global timer recall / false | Scenarios meeting `expect` |
|---|---|---|---|---|---|
| Mall bay | 40/40 | 0 | 40/40 / 0 | 40/40 / 0 | 7 of 7 |
| Hospital B | 60/60 | 0 | 60/60 / 0 | 60/60 / 0 | 7 of 7 |
| Transit hub | 40/40 | 0 | 40/40 / 0 | **20/40** / 0 | 8 of 8 |
| Junction arm | 60/60 | 0 | 60/60 / 0 | 60/60 / 0 | 8 of 8 |

Latency (seconds after the stall starts, mean over detected runs):

| Route | U-Jaga! | Zone timer | Global timer |
|---|---|---|---|
| Mall bay | 40.8 | 39.4 | 82.4 |
| Hospital B | 34.5 | 41.4 | 69.4 |
| Transit hub | 41.2 | 42.4 | 129.4 |
| Junction arm | 34.6 | 75.3 | 79.3 |

## How to read this (binding)

1. **A clean pass was expected, so it proves little.** The route scenarios play the same roles as the Hospital A ones (stall, red wait, drop-off, short blockage, lone stall) on different geometry, and we wrote both the scenarios and the generator. What the run does show: the rules, router and eval do not depend on Hospital A's coordinates, node names or zone set, and run on layouts with no handover zone or no crossing.
2. **No accuracy claim.** The false-alert count of 0 holds for these scripted normal runs only.
3. **Where U-Jaga! is not ahead.** On the lone stall (the `prolonged_lone_stall` scenario, 160 s), U-Jaga! alerts at about 60 s on every route. The zone timer is earlier on Mall bay, Hospital B and Transit hub (39 to 42 s) and later only on the Junction arm (75 s, because that route's long normal red waits push its calibrated T up). The "earlier alert" result comes from scenarios where traffic queues or steers around the stall.
4. **Calibration is route-specific and that matters.** The global timer's T on the Transit hub is 129 s because legitimate kerb drop-offs there are long. A stall shorter than that is missed (recall 20/40). The junction's zone timer T of 75 s is the cost of its long red phases. These are real properties of a single timer per route; U-Jaga!'s rules did not need a per-route threshold.
5. **Still true:** no real road, camera, 5G link, night, rain or driver behaviour is represented. Uploaded real footage keeps the single calibration of the video pipeline; routes apply to the simulator and the synthetic video only.

## Not done
- No route-specific held-out scenarios (the H group exists only for Hospital A).
- No route-level video result until the video track reports (`footage/synthetic/video_eval_routes.md`).
