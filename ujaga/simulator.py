"""Turn a parametric scenario into time-ordered events. All output is SYNTHETIC.

generate()        -> events ordered by arrival time (ts, except one late S5 frame)
generate_timed()  -> (arrival_s, event) pairs, used by the replay thread and eval harness

run_meta()        -> the true (jittered) stall start and end for one (scenario, seed, jitter) run

Determinism: same (scenario, seed, jitter) -> identical events. With jitter the
approach speeds vary +/-10% and every step time +/-3 s, drawn from random.Random(seed).
A scenario may carry its own "jitter": {"speed": 0.15, "time_s": 5.0} to change those ranges
(held-out scenario H6 does). Without it the defaults apply and output is byte-identical to before.

Routes (v1.4): a scenario may carry "layout" (copied from its route by ujaga.config.load). Every layout key is
optional and falls back to the module constants below, so site 1, which has no layout, is byte-identical.
Layout keys: site_id, camera_id, sensor_id, lane_x, queue_y_bottom, queue_y_top, stall_y, stop_line_vehicle_y,
handover_xy, follower_y, bypass_start_y, bypass_end_y, bypass_offset_m, bypass_swing_m, bypass_speed_kmh,
zone_breaks {access_bottom_y, crossing_bottom_y}, gate_edge_zone, crossing_zone_name.
A stalled_vehicle may carry "y" (a stop elsewhere in the access lane, for example at the stop line) and a
handover_vehicle may carry "in_lane": true (the leader waits in the access lane, for routes with no handover bay).
"""
from __future__ import annotations

import random

SITE_ID = "site-demo-01"
CAMERA_ID = "cam-1"
SENSOR_ID = "road-1"

# Geometry of the demo site (matches sim/scenarios.json zones).
LANE_X = 43.0
QUEUE_Y_BOTTOM = 56.0     # stop line
QUEUE_Y_TOP = 100.0
STALL_Y = 50.0            # stalled vehicle, inside access_zone, short of the stop line
STOP_LINE_VEHICLE_Y = 55.0
CAMERA_LATENCY_S = 0.12
SENSOR_LATENCY_S = 0.08
CAMERA_AGE_MS = 120
SCHOOL_GATE_BUSY_COUNT = 10
COMPACT_BELOW_KMH = 10.0   # below this the queue sits compacted behind the stop line
TIME_JITTER_S = 3.0
SPEED_JITTER = 0.10

# v1.1: handover bay H (inside handover_zone) and vehicles steering around a stopped one.
HANDOVER_X, HANDOVER_Y = 52.0, 50.0       # lead vehicle standing in H
FOLLOWER_Y = (52.0, 55.0)                 # vehicles queued behind it, stopped in the approach lane
BYPASS_START_Y = 62.0                     # a passing vehicle enters from the queue side ...
BYPASS_END_Y = 24.0                       # ... and leaves through the junction
BYPASS_OFFSET_M = 3.4                     # sideways clearance from the stopped vehicle once alongside
BYPASS_SWING_M = 6.0                      # metres of travel over which it steers out
BYPASS_SPEED_KMH = 14.0

_RANK = {"signal_phase": 0, "pedestrians": 1, "track_update": 2, "frame_ref": 3,
         "sensor_speed": 4, "camera_status": 5}


def _layout(scenario):
    lay = scenario.get("layout")
    return lay if isinstance(lay, dict) else {}


def _zone_for_y(y, lay=None):
    """Zone of a vehicle driving down the approach lane, matching the site's zones (site 1 numbers by default).

    A route without a crossing sets zone_breaks.crossing_bottom_y equal to access_bottom_y."""
    lay = lay or {}
    zb = lay.get("zone_breaks") or {}
    stop = lay.get("queue_y_bottom", QUEUE_Y_BOTTOM)
    access_bottom = zb.get("access_bottom_y", 44.0)
    crossing_bottom = zb.get("crossing_bottom_y", 38.0)
    if y > stop:
        return "queue_zone"
    if y >= access_bottom:
        return "access_zone"
    if crossing_bottom < access_bottom and y >= crossing_bottom:
        return lay.get("crossing_zone_name", "crossing_zone")
    return "junction_box"


def jitter_ranges(scenario):
    """(time_s, speed_fraction) for a scenario: its own "jitter" override, else the module defaults."""
    j = scenario.get("jitter")
    if j is None:
        return TIME_JITTER_S, SPEED_JITTER
    if not isinstance(j, dict):
        raise ValueError("scenario jitter must be an object")
    tj = j.get("time_s", TIME_JITTER_S)
    sj = j.get("speed", SPEED_JITTER)
    for name, v, hi in (("time_s", tj, 30.0), ("speed", sj, 0.5)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= hi:
            raise ValueError("scenario jitter %s must be a number from 0 to %g" % (name, hi))
    return float(tj), float(sj)


def _step(table, t, default=None):
    value = default
    for tt, v in table:
        if tt <= t + 1e-9:
            value = v
        else:
            break
    return value


class _Plan:
    """Scenario tables after optional jitter."""

    def __init__(self, sc, rng, jitter, xrng):
        self.rng = rng
        self.jitter = jitter
        self.lay = _layout(sc)
        self.tj, self.sj = jitter_ranges(sc)
        self.signal = self._times(sc.get("signal_phases", [[0, "green"]]))
        self.speed = self._times(sc["approach_speed_kmh"], speed=True)
        self.queue = self._times(sc["queue_len"])
        self.peds = self._times(sc.get("pedestrians_at_crossing", [[0, 0]]))
        sensor = sc.get("roadside_sensor_speed_kmh")
        self.sensor = self._times(sensor, speed=True) if sensor else None
        self.stall = None
        sv = sc.get("stalled_vehicle")
        if sv:
            appears = self._t(sv["appears_t"])
            leaves = sv.get("leaves_t")
            leaves = self._t(leaves) if leaves is not None else None
            if leaves is not None and leaves < appears + 5:
                leaves = appears + 5
            self.stall = {"appears_t": appears, "leaves_t": leaves,
                          "hazard": bool(sv.get("hazard_lights")),
                          "speed": float(sv.get("speed_kmh", 0)),
                          "y": float(sv["y"]) if sv.get("y") is not None else self.lay.get("stall_y", STALL_Y)}
        gate = sc.get("school_gate_ped_busy_on_edge")
        self.gate_from = self._t(gate["from_t"]) if gate else None
        cam = sc.get("camera")
        self.stale_from = self._t(cam["stale_from_t"]) if cam else None
        self.stale_age_ms = cam.get("age_ms_at_stale", 12000) if cam else None
        # v1.1 additions. They draw from their own RNG and are parsed last, so S1 to S6 stay byte-identical.
        self.xrng = xrng
        self.handover = None
        hv = sc.get("handover_vehicle")
        if hv:
            arrives = self._xt(hv["arrives_t"])
            leaves = max(self._xt(hv["leaves_t"]), arrives + 5)
            self.handover = {"arrives_t": arrives, "leaves_t": leaves,
                             "behind": int(hv.get("queued_behind", 0)),
                             "delay_s": float(hv.get("queue_delay_s", 5)),
                             "in_lane": bool(hv.get("in_lane"))}
        self.bypass = None
        bv = sc.get("bypass_vehicles")
        if bv:
            starts, prev = [], -1.0
            for i in range(int(bv["count"])):
                t0 = self._xt(bv["first_t"] + i * bv["every_s"])
                if t0 <= prev:
                    t0 = prev + 1.0
                prev = t0
                starts.append(t0)
            speeds = [float(bv.get("speed_kmh", self.lay.get("bypass_speed_kmh", BYPASS_SPEED_KMH))) *
                      (1.0 + (self.xrng.uniform(-self.sj, self.sj) if jitter else 0.0))
                      for _ in starts]
            self.bypass = list(zip(starts, speeds))

    def _xt(self, t):
        if not self.jitter or t <= 0:
            return float(t)
        return max(0.5, round(t + self.xrng.uniform(-self.tj, self.tj), 1))

    def _t(self, t):
        if not self.jitter or t <= 0:
            return float(t)
        return max(0.5, round(t + self.rng.uniform(-self.tj, self.tj), 1))

    def _times(self, table, speed=False):
        out = []
        prev = -1.0
        for tt, v in table:
            t2 = self._t(tt)
            if t2 <= prev:
                t2 = prev + 0.5
            prev = t2
            if speed and self.jitter and v > 0:
                v = round(v * (1.0 + self.rng.uniform(-self.sj, self.sj)), 2)
            out.append((t2, v))
        return out


def _meta(scenario, plan, jitter):
    st = plan.stall
    gt = scenario.get("ground_truth", {})
    nominal = gt.get("incident_start_s")
    start = st["appears_t"] if st else nominal
    tj, sj = jitter_ranges(scenario)
    return {"incident_start_s": start, "nominal_start_s": nominal,
            "stall_start_s": st["appears_t"] if st else None,
            "stall_end_s": st["leaves_t"] if st else None,
            "duration_s": int(scenario["duration_s"]),
            "jitter": {"on": bool(jitter), "time_s": tj, "speed": sj}}


def run_meta(scenario, seed=1, jitter=False):
    """True facts about one generated run, for scoring. SYNTHETIC.

    incident_start_s is the TRUE (jittered) moment the stalled vehicle appears, as drawn for this
    (scenario, seed, jitter); the vehicle's first sample arrives on the next whole second. Without a
    stalled vehicle it falls back to ground_truth.incident_start_s. nominal_start_s is the unjittered
    figure from the file. Use incident_start_s for latency in every arm: measured from the nominal start,
    a stall that jitter moved earlier looks slower and one moved later can look faster than its dwell rule.
    Cheap (no events are generated) and identical to what generate_timed used for the same arguments.
    """
    rng = random.Random("%s|%s" % (seed, scenario["id"]))
    xrng = random.Random("%s|%s|extras" % (seed, scenario["id"]))
    return _meta(scenario, _Plan(scenario, rng, jitter, xrng), jitter)


def generate_timed(scenario, seed=1, jitter=False, meta=None):
    """(arrival_s, event) pairs. If `meta` is a dict it is filled with run_meta() for this run."""
    rng = random.Random("%s|%s" % (seed, scenario["id"]))
    xrng = random.Random("%s|%s|extras" % (seed, scenario["id"]))
    plan = _Plan(scenario, rng, jitter, xrng)
    if meta is not None:
        meta.update(_meta(scenario, plan, jitter))
    duration = int(scenario["duration_s"])
    lay = plan.lay
    site_id = lay.get("site_id", SITE_ID)
    camera_id = lay.get("camera_id", CAMERA_ID)
    sensor_id = lay.get("sensor_id", SENSOR_ID)
    lane_x = lay.get("lane_x", LANE_X)
    q_bottom = lay.get("queue_y_bottom", QUEUE_Y_BOTTOM)
    q_top = lay.get("queue_y_top", QUEUE_Y_TOP)
    stall_y = lay.get("stall_y", STALL_Y)
    stop_vehicle_y = lay.get("stop_line_vehicle_y", STOP_LINE_VEHICLE_Y)
    hov_x, hov_y = lay.get("handover_xy", (HANDOVER_X, HANDOVER_Y))
    follower_y = lay.get("follower_y", FOLLOWER_Y)
    byp_start = lay.get("bypass_start_y", BYPASS_START_Y)
    byp_end = lay.get("bypass_end_y", BYPASS_END_Y)
    byp_offset = lay.get("bypass_offset_m", BYPASS_OFFSET_M)
    byp_swing = lay.get("bypass_swing_m", BYPASS_SWING_M)
    crossing_name = lay.get("crossing_zone_name", "crossing_zone")
    gate_name = lay.get("gate_edge_zone", "school_gate")
    out = []  # (arrival, rank, seq, event)
    seq = [0]

    def add(arrival, ev):
        seq[0] += 1
        out.append((round(arrival, 3), _RANK[ev["type"]], seq[0], ev))

    for tt, ph in plan.signal:
        add(tt, {"type": "signal_phase", "ts": tt, "phase": ph})
    for tt, n in plan.peds:
        add(tt, {"type": "pedestrians", "ts": tt, "zone": crossing_name, "count": n})
    if plan.gate_from is not None:
        add(0.0, {"type": "pedestrians", "ts": 0.0, "zone": gate_name, "count": 0})
        add(plan.gate_from, {"type": "pedestrians", "ts": plan.gate_from, "zone": gate_name,
                             "count": SCHOOL_GATE_BUSY_COUNT})

    phase_pos = 0.0
    frozen_sent = False
    for tick in range(duration + 1):
        t = float(tick)
        speed = _step(plan.speed, t, plan.speed[0][1])
        q = int(_step(plan.queue, t, plan.queue[0][1]))
        phase = _step(plan.signal, t, "green")
        stale = plan.stale_from is not None and t >= plan.stale_from
        cam_ts = max(0.0, round(t - CAMERA_LATENCY_S, 3))

        if not stale:
            vehicles = []
            gap = (q_top - q_bottom) / max(q, 1)
            if speed >= COMPACT_BELOW_KMH:
                phase_pos += speed / 3.6
            for k in range(q):
                if speed >= COMPACT_BELOW_KMH:
                    y = q_bottom + ((phase_pos + k * gap) % (q_top - q_bottom))
                    y = max(y, q_bottom + 0.01)   # never on the shared boundary: it would geometrically be access_zone
                else:
                    y = min(q_bottom + 2.0 + 6.5 * k, q_top - 1.0)
                v = speed * (rng.uniform(0.95, 1.05) if jitter and speed > 0 else 1.0)
                vehicles.append((100 + k, lane_x + (0.8 if k % 2 else -0.8), y, v, "queue_zone", False))
            if phase == "red" and speed < 2.0:
                vehicles.append((900, lane_x, stop_vehicle_y, 0.0, "access_zone", False))
            st = plan.stall
            if st and t >= st["appears_t"] and (st["leaves_t"] is None or t < st["leaves_t"]):
                v = round(rng.uniform(0.0, 0.3), 2) if jitter else st["speed"]
                vehicles.append((17, lane_x, st["y"], v, "access_zone", st["hazard"]))
            hv = plan.handover
            if hv and hv["arrives_t"] <= t < hv["leaves_t"]:
                if hv["in_lane"]:
                    vehicles.append((20, lane_x, stall_y, 0.0, "access_zone", False))
                else:
                    vehicles.append((20, hov_x, hov_y, 0.0, "handover_zone", False))
                if t >= hv["arrives_t"] + hv["delay_s"]:
                    for k in range(min(hv["behind"], len(follower_y))):
                        vehicles.append((21 + k, lane_x, follower_y[k], 0.0, "access_zone", False))
            if plan.bypass:
                for k, (t0, kmh) in enumerate(plan.bypass):
                    if t < t0:
                        continue
                    y = round(byp_start - (kmh / 3.6) * (t - t0), 2)
                    if y < byp_end:
                        continue
                    steer = min(1.0, max(0.0, (byp_start - y) / byp_swing))
                    vehicles.append((300 + k, lane_x + byp_offset * steer, y, kmh, _zone_for_y(y, lay), False))
            for tid, x, y, v, zone, hz in vehicles:
                ev = {"type": "track_update", "site_id": site_id, "camera_id": camera_id,
                      "ts": cam_ts, "track_id": tid, "x": round(x, 2), "y": round(y, 2),
                      "speed_kmh": round(v, 2), "zone": zone, "source": "sim"}
                if hz:
                    ev["hazard_lights"] = True
                add(cam_ts, ev)
        elif not frozen_sent:
            frozen_sent = True
            # The frozen camera re-sends its last frame: a stationary vehicle in access_zone.
            frozen_ts = round(t - plan.stale_age_ms / 1000.0, 3)
            add(t, {"type": "track_update", "site_id": site_id, "camera_id": camera_id,
                    "ts": frozen_ts, "track_id": 77, "x": lane_x, "y": stall_y, "speed_kmh": 0.0,
                    "zone": "access_zone", "source": "sim"})

        if plan.sensor is not None:
            sv = _step(plan.sensor, t, plan.sensor[0][1])
        else:
            sv = speed
        if jitter and sv > 0:
            sv = sv * rng.uniform(0.97, 1.03)
        s_ts = max(0.0, round(t - SENSOR_LATENCY_S, 3))
        add(s_ts, {"type": "sensor_speed", "ts": s_ts, "sensor_id": sensor_id,
                   "speed_kmh": round(sv, 2)})

        if stale:
            age = int(plan.stale_age_ms + (t - plan.stale_from) * 1000)
        else:
            age = CAMERA_AGE_MS + (rng.randint(-30, 40) if jitter else 0)
        add(t, {"type": "camera_status", "ts": t, "camera_id": camera_id, "age_ms": age})

    out.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(a, ev) for a, _, _, ev in out]


def generate(scenario, seed=1, jitter=False):
    for _, ev in generate_timed(scenario, seed=seed, jitter=jitter):
        yield ev
