"""Turn a parametric scenario into time-ordered events. All output is SYNTHETIC.

generate()        -> events ordered by arrival time (ts, except one late S5 frame)
generate_timed()  -> (arrival_s, event) pairs, used by the replay thread and eval harness

Determinism: same (scenario, seed, jitter) -> identical events. With jitter the
approach speeds vary +/-10% and every step time +/-3 s, drawn from random.Random(seed).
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

_RANK = {"signal_phase": 0, "pedestrians": 1, "track_update": 2, "frame_ref": 3,
         "sensor_speed": 4, "camera_status": 5}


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

    def __init__(self, sc, rng, jitter):
        self.rng = rng
        self.jitter = jitter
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
                          "speed": float(sv.get("speed_kmh", 0))}
        gate = sc.get("school_gate_ped_busy_on_edge")
        self.gate_from = self._t(gate["from_t"]) if gate else None
        cam = sc.get("camera")
        self.stale_from = self._t(cam["stale_from_t"]) if cam else None
        self.stale_age_ms = cam.get("age_ms_at_stale", 12000) if cam else None

    def _t(self, t):
        if not self.jitter or t <= 0:
            return float(t)
        return max(0.5, round(t + self.rng.uniform(-TIME_JITTER_S, TIME_JITTER_S), 1))

    def _times(self, table, speed=False):
        out = []
        prev = -1.0
        for tt, v in table:
            t2 = self._t(tt)
            if t2 <= prev:
                t2 = prev + 0.5
            prev = t2
            if speed and self.jitter and v > 0:
                v = round(v * (1.0 + self.rng.uniform(-SPEED_JITTER, SPEED_JITTER)), 2)
            out.append((t2, v))
        return out


def generate_timed(scenario, seed=1, jitter=False):
    rng = random.Random("%s|%s" % (seed, scenario["id"]))
    plan = _Plan(scenario, rng, jitter)
    duration = int(scenario["duration_s"])
    out = []  # (arrival, rank, seq, event)
    seq = [0]

    def add(arrival, ev):
        seq[0] += 1
        out.append((round(arrival, 3), _RANK[ev["type"]], seq[0], ev))

    for tt, ph in plan.signal:
        add(tt, {"type": "signal_phase", "ts": tt, "phase": ph})
    for tt, n in plan.peds:
        add(tt, {"type": "pedestrians", "ts": tt, "zone": "crossing_zone", "count": n})
    if plan.gate_from is not None:
        add(0.0, {"type": "pedestrians", "ts": 0.0, "zone": "school_gate", "count": 0})
        add(plan.gate_from, {"type": "pedestrians", "ts": plan.gate_from, "zone": "school_gate",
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
            gap = (QUEUE_Y_TOP - QUEUE_Y_BOTTOM) / max(q, 1)
            if speed >= COMPACT_BELOW_KMH:
                phase_pos += speed / 3.6
            for k in range(q):
                if speed >= COMPACT_BELOW_KMH:
                    y = QUEUE_Y_BOTTOM + ((phase_pos + k * gap) % (QUEUE_Y_TOP - QUEUE_Y_BOTTOM))
                else:
                    y = min(QUEUE_Y_BOTTOM + 2.0 + 6.5 * k, QUEUE_Y_TOP - 1.0)
                v = speed * (rng.uniform(0.95, 1.05) if jitter and speed > 0 else 1.0)
                vehicles.append((100 + k, LANE_X + (0.8 if k % 2 else -0.8), y, v, "queue_zone", False))
            if phase == "red" and speed < 2.0:
                vehicles.append((900, LANE_X, STOP_LINE_VEHICLE_Y, 0.0, "access_zone", False))
            st = plan.stall
            if st and t >= st["appears_t"] and (st["leaves_t"] is None or t < st["leaves_t"]):
                v = round(rng.uniform(0.0, 0.3), 2) if jitter else st["speed"]
                vehicles.append((17, LANE_X, STALL_Y, v, "access_zone", st["hazard"]))
            for tid, x, y, v, zone, hz in vehicles:
                ev = {"type": "track_update", "site_id": SITE_ID, "camera_id": CAMERA_ID,
                      "ts": cam_ts, "track_id": tid, "x": round(x, 2), "y": round(y, 2),
                      "speed_kmh": round(v, 2), "zone": zone, "source": "sim"}
                if hz:
                    ev["hazard_lights"] = True
                add(cam_ts, ev)
        elif not frozen_sent:
            frozen_sent = True
            # The frozen camera re-sends its last frame: a stationary vehicle in access_zone.
            frozen_ts = round(t - plan.stale_age_ms / 1000.0, 3)
            add(t, {"type": "track_update", "site_id": SITE_ID, "camera_id": CAMERA_ID,
                    "ts": frozen_ts, "track_id": 77, "x": LANE_X, "y": STALL_Y, "speed_kmh": 0.0,
                    "zone": "access_zone", "source": "sim"})

        if plan.sensor is not None:
            sv = _step(plan.sensor, t, plan.sensor[0][1])
        else:
            sv = speed
        if jitter and sv > 0:
            sv = sv * rng.uniform(0.97, 1.03)
        s_ts = max(0.0, round(t - SENSOR_LATENCY_S, 3))
        add(s_ts, {"type": "sensor_speed", "ts": s_ts, "sensor_id": SENSOR_ID,
                   "speed_kmh": round(sv, 2)})

        if stale:
            age = int(plan.stale_age_ms + (t - plan.stale_from) * 1000)
        else:
            age = CAMERA_AGE_MS + (rng.randint(-30, 40) if jitter else 0)
        add(t, {"type": "camera_status", "ts": t, "camera_id": CAMERA_ID, "age_ms": age})

    out.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(a, ev) for a, _, _, ev in out]


def generate(scenario, seed=1, jitter=False):
    for _, ev in generate_timed(scenario, seed=seed, jitter=jitter):
        yield ev
