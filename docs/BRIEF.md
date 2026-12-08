# AI NXT 2026: Challenge 02, Safer Urban Mobility and Incident Detection

Brand name: **U-Jaga!** ("U" for U Mobile, "jaga" = to guard). See docs/BRAND.md

Source: https://krackeddevs.com/ainxt/challenges/urban-mobility (fetched Tue 8 Dec 2026, 7:18 PM MYT)
Organisers: U Mobile EIP x KrackedDevs x Tencent Cloud

## Deadlines (all MYT)
- Build day: Tue 8 Dec, 8:00 AM to 6:00 PM (already over when this was written)
- Mentoring: Wed 9 Dec, 11:00 AM to 1:00 PM. 10 min brief, then 15 min rounds with 5 U Mobile and 5 KrackedDevs mentors
- **Submission closes Thu 10 Dec, 12:00 noon.** One "Draft Owner" per team locks the submission. Proof of WorkBuddy/CodeBuddy use (prompt screenshots) may be required
- Finale: Thu 10 Dec at EIP Hub. 10:15 to 12:00 final sprint, 1:00 to 3:00 PM Top 10 live pitches, 3:30 awards

## Track brief
How might we use AI and 5G to detect unsafe vehicle behaviour or traffic incidents and deliver timely, location-specific alerts that support safer vehicle movement and coordinated responses?

- Users: site security teams, traffic operators, incident coordinators
- Settings: building entrances, internal roads, transport hubs (also malls, hospitals, logistics, residential/commercial)
- Pick ONE issue: speeding, wrong-way movement, or obstructed access
- Example inputs: synthetic speeds, vehicle trajectories, access-zone boundaries, timestamped camera/roadside sensor events over low-latency 5G
- Useful outputs: incident timeline, site map, location-specific alerts with evidence clips or telemetry, escalation options for ground teams
- Measure: detection latency, false-alarm rate during ordinary congestion, how clearly the evidence helps an operator verify urgency

### Key questions (prompts, not a checklist)
1. How can a selected safety issue be detected using relevant data?
2. How can genuine concerns be told apart from normal conditions, minimising false alarms?
3. What do teams need to verify an incident, assess urgency and coordinate a response?

### Where the signal can mislead (test these)
- Red light or drop-off causes a brief pause: compare consecutive cycles and dwell duration
- One report is stale or conflicts with a sensor: show input age, mark unverified, require human confirmation before an advisory
- Rerouting shifts risk to a pedestrian crossing: check downstream capacity and emergency/pedestrian access before recommending a route

### Sample demo sequence (from the brief)
1. Show normal movement (baseline flow)
2. Trigger a safety event (replay speeding / wrong-way / obstructed access, show evidence)
3. Verify and coordinate (operator inspects urgency, dispatches response)
4. Test a false-alarm guard (routine congestion or stale signal, show no false alarm)

## The three scene images (isometric junction, labels: 01 Spillback, 02 Blocked lane, 03 Crossing)

| Stage | Caption | 01 | 02 | 03 | Operator choice |
|---|---|---|---|---|---|
| 01 Monitor access | Normal junction traffic: speeds steady across the approach, crossings clear | Approach: 31 km/h in the sample window | Junction: all lanes available | Crossing: stays clear | Keep the reference baseline, verify sensor timestamps before flagging a slowdown |
| 02 Detect incident | A stalled vehicle blocks a lane while the queue grows upstream | Spillback: six vehicles queued | Blocked lane: obstructed access detected | Crossing: check emergency & pedestrian access | Raise a location-specific alert with evidence and urgency |
| 03 Coordinate response | A proposed diversion splits approaching vehicles before the blocked lane while the operator checks capacity and crossing access | Approach: traffic rerouted before blockage | Closed lane: marshals dispatched to clear access | Diversion: operator verifies safe crossing | Confirm clearance on-site, update timeline, reopen the lane once safe |

Page text for stage 02 adds: "Speed drops to 9 km/h with six queued vehicles and an obstructed access lane confirmed in a 5G edge snapshot." Stage 03: "Location, snapshot evidence and suggested diversion are shared with ground marshals in real time."

## Must demonstrate
1. Meaningful AI (patterns, predictions, decisions). Just mentioning AI is not enough
2. Purposeful 5G with a clear role (timely data exchange, mobile operation, device-to-device comms)
3. Clear practical value with evidence, a simple comparison or stated assumptions
Deliver: working prototype + short pitch deck (problem, users, how it works, impact, sustainability).

## Judging rubric
| Criterion | Weight |
|---|---|
| Working prototype and demo | 35% |
| Problem-solution fit | 20% |
| AI use | 15% |
| 5G integration | 15% |
| Practical benefit and sustainability | 10% |
| Presentation | 5% |

The site also says greater weight goes to solutions with clear sustainability benefits (reduced waste, lower energy use, more efficient use of existing resources), though the published weight is 10%. Treat sustainability as a tiebreaker worth planning for.

## Prizes
Champion RM10,000 + 30k Tencent credits; 2nd RM5,000 + 20k; 3rd RM3,000 + 15k; 4th RM2,000 + 10k. EIP Launchpad (incubation) and She Hacks (5k credits) special awards. Top 10 pitch live, 4 winners.

## Contacts
kamarul.amran@u.com.my, farah.mansor@u.com.my, participant Discord https://discord.gg/ThkRctzyRE

## Context on U Mobile / EIP (public sources)
- U Mobile runs its own nationwide 5G Standalone network (rollout began July 2025, over 85% populated-area coverage reported). Source: https://www.u.com.my/en/about-us/newsroom/press-releases/u-mobile-completes-its-transition-to-its-own-nationwide-5g-network
- EIP Hub launched 6 Aug 2026 on 5G-Advanced. In-house demos: 5G+AI visual intelligence for real-time monitoring, digital twin with IoT for predictive assets, 5G drone patrol, 5G humanoid robotics. Source: https://www.u.com.my/en/about-us/newsroom/press-releases/u-mobile-launches-enterprise-innovation-platform-hub
- Planned sandbox: 5G-A with cloud and edge access, IoT device lab, private network zones, live demo zones, network slicing simulators, digital twin environments. Source: https://www.lightreading.com/5g/u-mobile-opens-doors-to-5g-advanced-innovation-with-neutral-sandbox
- No public developer API for U Mobile's network was found. Any CAMARA-style API in our prototype is a mock and must be labelled as one.
- Tencent tools: CodeBuddy (AI coding in IDE/CLI/plugin) and WorkBuddy (agent workbench), built around Tencent Hunyuan. https://www.tencentcloud.com/ind/document/product/1316/84562
