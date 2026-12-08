# Multi-agent orchestration: detect, analyze, respond, alert

Brainstorm, Wed 9 Dec 00:00. Nothing here is built yet. Effort estimates are guesses.

## The principle: agents propose, rules gate, humans decide
- **Detection stays deterministic and measurable.** An LLM never decides that an incident exists. It can only write text and suggest.
- **Every agent has one job, a typed input, a typed output and a timeout.** If an agent fails or is slow, the system degrades to "ask a human" (UNVERIFIED), never to silence and never to a guess.
- **Two human gates stay:** approve the diversion, dispatch the marshals. Nothing reaches a marshal without them.
- **Every handoff is logged** with a timestamp, so we can show detection latency per stage instead of one number.

## The pipeline: seven roles
| # | Role | Does | Input -> Output | Today | AI or rules |
|---|---|---|---|---|---|
| 1 | **Perceive** | Finds and tracks vehicles, maps pixels to site metres | video frame -> `track_update` | `vision/` (YOLO, ByteTrack, homography) | AI (vision) |
| 2 | **Detect** | Spots a candidate obstruction | tracks -> `candidate` (zone, dwell, queue, via) | `engine.py` queue path and bypass path | Rules |
| 3 | **Verify** | Tries to talk itself out of it: red light, handover bay, queue leader, stale or conflicting input | candidate -> `verdict` (confirmed, watch, unverified) with the guard named | `engine.py` guards, feed health | Rules |
| 4 | **Analyze** | Scores urgency, assembles evidence, writes the brief | verdict -> `incident` (score, factors, snapshot, clip, brief) | urgency score, brief text | Rules, optional LLM for wording |
| 5 | **Plan** | Proposes a diversion that checks the crossing and capacity | incident -> `plan` (route, rejected routes with reasons) | `router.py` | Rules (graph search) |
| 6 | **Alert** | Decides who hears what, when, and how loudly | incident, plan, operator action -> `notifications` | partly (banner, marshal page) | Rules |
| 7 | **Audit** | Records every message, tamper-evident | any message -> ledger entry | timeline only | Rules |

Above them: an **Orchestrator** that owns the state machine (`NORMAL, WATCH, UNVERIFIED, INCIDENT, RESPONSE, CLEARED`), routes messages, enforces the human gates, runs timers and circuit breakers. It is the engine we already have, with the seams made visible.

```
 camera/phone/sim
      |  track_update
      v
  [1 Perceive] -> [2 Detect] -> [3 Verify] -> [4 Analyze] -> [5 Plan] -> [6 Alert] -> operator console
                      |            |  ^                                        |      marshal phone
                      |            |  '-- verdict: watch / unverified          |      supervisor (escalation)
                      '------------'------------------------------------------'--> [7 Audit] hash-chained ledger
                                      Orchestrator: state, timers, human gates, circuit breakers
```

## Alerts: the part that earns its keep
Most alert failures are about fatigue and routing, so the Alert agent is a small policy engine, not a notifier.

**Alert lifecycle:** `raised -> delivered -> acknowledged -> escalated -> resolved`. Each step is timestamped on the server clock.

**Policy table (all thresholds are assumptions, make them editable):**
| Event | Severity | Goes to | How | Escalation |
|---|---|---|---|---|
| Incident opened via queue or bypass | High or medium by score | Operator console | Banner, sound, title flash | If not confirmed or dismissed in 60 s, repeat louder and notify the supervisor. At 120 s mark "unacknowledged" on the timeline |
| UNVERIFIED (stale, lost or conflicting feed) | Info or warning | Operator console only | Amber banner, no sound for stale, sound for FEED LOST | Never to marshals |
| WATCH (handover, short stop) | Info | Operator console | Quiet tile | None |
| Diversion approved and marshals dispatched | High | Marshal phones | Marshal page push with location, route, stand points | If no delivery receipt in 10 s, retry, then tell the operator "marshal not reached" |
| Lane cleared | Info | Operator, marshals | "All clear" | None |
| Feed lost while an incident is open | High | Operator, supervisor | Red banner | Immediate |

**Anti-fatigue rules:** one alert per incident id (dedupe key is incident plus zone), a cooldown after a dismissal, flapping suppression (a state that changes more than 3 times in 30 s becomes one "unstable" notice), and a daily digest instead of repeated pings for WATCH.

**Alert settings screen ("set alert"):** per severity, choose recipients, channels, sound on or off, escalation delay. Defaults are the table above. Saved settings are shown on screen and in the audit ledger when changed.

**Channels:** console (built), marshal page (built, polling today), webhook (stdlib, easy, lets any chat tool receive it), optional SMS or chat app. Do not claim SMS or chat delivery unless it was actually sent and acknowledged. A clearly labelled "simulated" channel is better than a fake one.

**The 5G measurement this unlocks:** the marshal page auto-sends a delivery receipt when the alert appears. The server measures `sent -> receipt` on its own clock, so there is no clock-skew problem. Run it once on 5G and once on Wi-Fi: that is **alert delivery time p50 and p95 per network**, a number that ties the alert directly to the link and is stronger than a bare upload test.

## Audit: tamper-evident and cheap
Each ledger entry is `{seq, time, agent, type, payload_hash, prev_hash, hash}` where `hash = sha256(prev_hash + canonical entry)`. A `verify` call walks the chain and says "intact" or points to the first broken entry. About 60 lines of stdlib. It also gives the incident export a trustworthy timeline for the shadow-mode pilot. Do not call it "blockchain" and do not claim legal-grade evidence.

## Where LLM agents could help (optional, behind the gates)
| Use | Safe because | Cost or risk |
|---|---|---|
| Rewrite the incident brief in plain language, in English or Malay | The facts come from the engine, the model only phrases them, and the brief says which facts it was given | Needs model access we have not confirmed. Template fallback required |
| Summarise the evidence clip (vehicle door open, hazard lights) | It can only add context or raise urgency, never dismiss | Unverified accuracy. Cut it if no API access by tomorrow 10:00 |
| Operator Q&A ("why was this not alerted?") | Answers from the ledger and guard names | Nice demo, not needed |

Hard rule: no LLM output can change state, urgency or routing.

## Failure behaviour (what judges ask)
| Failure | Behaviour |
|---|---|
| Perceive stops | Feed STALE then FEED LOST. Never NORMAL while stale |
| Verify or Detect throws | Orchestrator catches it, marks UNVERIFIED, tells the operator, keeps running |
| Plan finds no safe route | Says so, recommends "hold and marshal on site" |
| Marshal not reached | Operator sees "not reached", can phone or re-dispatch |
| Two operators click at once | One succeeds, the other gets a clear conflict message |
| Alert storm | Dedupe, cooldown, flapping suppression |

## What to build, if anything, in the time left
Cheapest first. Each item is separable.
| # | Item | Why it is worth it | Rough effort |
|---|---|---|---|
| A | **Agent trace panel.** Each pipeline step emits a trace event with its own timing; the console shows Perceive, Detect, Verify, Analyze, Plan, Alert, Human as a live strip with per-stage latency | Makes "multi-agent" visible with almost no new logic. Strong slide and demo moment | 2 to 3 h (engine emits stage events, UI strip) |
| B | **Alert router with escalation and dedupe**, settings screen, delivery receipts from the marshal page, alert delivery time metric | Covers "set alert" and gives the best 5G number we can measure honestly | 3 to 4 h |
| C | **Hash-chained audit ledger** with a Verify button | Tamper-evident timeline, small and impressive | 1 to 2 h |
| D | Webhook channel (stdlib) | Lets the demo notify a real phone chat tool if the team wants it | 1 h |
| E | LLM brief | Only if model access is confirmed | Skip by default |

My recommendation: **A, then B, then C.** Skip E. Do not refactor the engine into separate processes. In-process modules with typed messages are enough, and splitting into services adds failure modes with a day left.

## How this scores
- **AI use (15%):** perception plus decision support with named guards, and a clear statement of what the AI does not decide.
- **5G (15%):** alert delivery time to a marshal phone on 5G against Wi-Fi, and the behaviour when the feed dies.
- **Problem fit (20%):** alert fatigue is the stated problem; dedupe, escalation and guards are the answer.
- **Demo (35%):** the live agent strip shows the pipeline working, including a guard stopping a false alarm.

## Honest limits to state
Alert thresholds are assumptions. Delivery time is measured on one phone. SMS and chat channels are simulated unless actually sent. The ledger is tamper-evident, not tamper-proof. The agents are in-process modules, not separate services.

## Optional footnote: mapping to the JEBAT harness
The JEBAT harness skill already describes a similar loop (planner, recon, actor, gate judge, evidence ledger with a hash chain, reporter). The roles map roughly as: Perceive and Detect to recon, Verify to the gate judge, Audit to the evidence ledger, Analyze to the reporter, Orchestrator to the planner. We do not need the harness to run U-Jaga!, and the pitch should use plain names.
