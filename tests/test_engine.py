import unittest

import tests.helpers as h
from ujaga.engine import Engine


def feed(eng, events):
    for e in events:
        eng.ingest(e)
    return eng.snapshot()


def queue_events(ts, n, speed):
    return [h.track(ts, 100 + k, 43.0, 58 + 6 * k, speed) for k in range(n)]


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.eng = Engine(h.cfg())

    def _run(self, seconds, queue_n, queue_speed, sensor, phase=None, stalled_y=50.0, stalled_from=0,
             hazard=False):
        for t in range(seconds + 1):
            ev = []
            if phase and t == 0:
                ev.append({"type": "signal_phase", "ts": 0, "phase": phase})
            ev += queue_events(t, queue_n, queue_speed)
            if stalled_y is not None and t >= stalled_from:
                ev.append(h.track(t, 17, 43.0, stalled_y, 0.0, hazard_lights=hazard))
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": sensor})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100})
            self.eng.ingest_batch(ev)
        return self.eng.snapshot()

    def test_all_three_conditions_open_incident(self):
        snap = self._run(40, 6, 5.0, 5.0)
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertEqual(snap["incident"]["opened_by"], "system")
        self.assertEqual(set(snap["incident"]["factors"]), {"dwell", "queue", "crossing", "emergency_access"})

    def test_slowdown_missing_no_incident(self):
        # Approach near baseline: no queue incident. A short hazard-lit lone stop stays in WATCH. (Past the
        # 60 s drop-off limit, or 45 s without hazard lights, the prolonged-stop rule applies: see
        # ProlongedStopTests.)
        snap = self._run(50, 6, 28.0, 28.0, hazard=True)
        self.assertEqual(snap["state"], "WATCH")
        self.assertIsNone(snap["incident"])

    def test_queue_missing_no_incident_dwell_and_queue_guard(self):
        # Stationary 40 s, queue 2 < 4, under both lone-stop limits: a guarded WATCH.
        snap = self._run(40, 2, 5.0, 5.0, hazard=True)
        self.assertEqual(snap["state"], "WATCH")
        self.assertEqual(snap["guard"], "dwell_and_queue")
        self.assertIsNone(snap["incident"])

    def test_dwell_missing_no_incident(self):
        snap = self._run(15, 6, 5.0, 5.0)             # stalled only 15 s < 20 s
        self.assertNotEqual(snap["state"], "INCIDENT")

    def test_signal_phase_guard_red_at_stop_line(self):
        # Vehicle stationary at the stop line for 60 s on red, big queue, slow approach: never an incident.
        snap = self._run(60, 6, 0.0, 0.0, phase="red", stalled_y=55.0)
        self.assertEqual(snap["state"], "NORMAL")
        self.assertEqual(snap["guard"], "signal_phase")
        self.assertIsNone(snap["incident"])

    def test_signal_phase_guard_ends_with_green(self):
        self._run(30, 6, 0.0, 0.0, phase="red", stalled_y=55.0)
        # Still stationary at the stop line after green: counts again, from the start of green.
        eng = self.eng
        eng.ingest({"type": "signal_phase", "ts": 31, "phase": "green"})
        for t in range(31, 70):
            eng.ingest_batch(queue_events(t, 6, 0.0) + [
                h.track(t, 17, 43.0, 55.0, 0.0),
                {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 0},
                {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100}])
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertGreaterEqual(snap["incident"]["opened_t"], 31 + 20)

    def test_stale_camera_unverified(self):
        eng = self.eng
        for t in range(0, 10):
            eng.ingest_batch(queue_events(t, 2, 30.0) + [
                {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 30},
                {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100}])
        for t in range(10, 16):
            eng.ingest_batch([
                {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 30},
                {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 5000 + (t - 10) * 1000}])
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "UNVERIFIED")
        self.assertEqual(snap["guard"], "stale_or_conflict")
        cam = [i for i in snap["inputs"] if i["id"] == "cam-1"][0]
        self.assertEqual(cam["status"], "stale")
        self.assertIsNone(snap["incident"])

    def test_camera_sensor_conflict_unverified(self):
        eng = self.eng
        for t in range(0, 8):
            eng.ingest_batch(queue_events(t, 3, 0.0) + [
                {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 31},
                {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100}])
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "UNVERIFIED")
        self.assertEqual(snap["guard"], "stale_or_conflict")
        self.assertTrue(all(i["status"] == "conflict" for i in snap["inputs"]))

    def test_small_speed_difference_is_not_conflict(self):
        eng = self.eng
        for t in range(0, 8):
            eng.ingest_batch(queue_events(t, 3, 25.0) + [
                {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 31},
                {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100}])
        self.assertEqual(eng.snapshot()["state"], "NORMAL")

    def test_unverified_blocks_advisory_even_with_all_three_conditions(self):
        snap = self._run(40, 6, 5.0, 31.0)            # sensor says 31, camera says 5: conflict
        self.assertEqual(snap["state"], "UNVERIFIED")
        self.assertIsNone(snap["incident"])
        self.assertEqual(eng_advisories(self.eng), 0)

    def test_crossing_risk_guard_in_diversion(self):
        eng = self.eng
        snap = self._run(40, 6, 5.0, 5.0)
        self.assertEqual(snap["state"], "INCIDENT")
        eng.ingest({"type": "pedestrians", "ts": 41, "zone": "school_gate", "count": 12})
        eng.ingest({"type": "camera_status", "ts": 42, "camera_id": "cam-1", "age_ms": 100})
        snap = eng.snapshot()
        rej = snap["incident"]["diversion"]["rejected"]
        self.assertEqual([(r["route"], r["reason"]) for r in rej], [("west", "ped_exposure on w3")])
        self.assertEqual(snap["incident"]["diversion"]["proposed"]["route"], "east")
        self.assertEqual(snap["guard"], "crossing_risk")

    def test_urgency_score_and_bands(self):
        eng = self.eng
        self._run(120, 6, 5.0, 5.0)
        inc = eng.snapshot()["incident"]
        w = h.cfg().config["urgency_weights"]
        calc = sum(w[k] * inc["factors"][k] for k in w)
        self.assertAlmostEqual(inc["score"], calc, places=2)
        self.assertEqual(inc["urgency"], "high")

    def test_ingest_validation(self):
        with self.assertRaises(ValueError):
            self.eng.ingest({"type": "nope", "ts": 1})
        with self.assertRaises(ValueError):
            self.eng.ingest({"type": "track_update", "ts": 1, "x": 1})
        with self.assertRaises(ValueError):
            self.eng.ingest({"type": "signal_phase", "ts": 1, "phase": "purple"})


def eng_advisories(eng):
    return len(eng.run_stats()["advisories"])


class ProlongedStopTests(unittest.TestCase):
    """A lone stalled vehicle (no queue of 4, nobody steering around it) is escalated once it has stood
    longer than dropoff_max_dwell_s (60 s), or silent_stop_dwell_s (45 s) when it is NOT signalling hazard
    lights: a drop-off that stays to help a passenger signals them. The earlier guards still apply. The
    rule cannot say WHY it stopped."""

    def run_lone(self, seconds, stalled_y=50.0, phase=None, age=lambda t: 100, handover=False, ahead=False,
                 hazard=False):
        eng = Engine(h.cfg())
        opened = None
        for t in range(seconds + 1):
            ev = []
            if phase and t == 0:
                ev.append({"type": "signal_phase", "ts": 0, "phase": phase})
            ev += queue_events(t, 2, 31.0)
            if handover:
                ev.append(h.track(t, 17, 52.0, 51.0, 0.0))          # inside the handover bay, not the lane
            else:
                ev.append(h.track(t, 17, 43.0, stalled_y, 0.0, hazard_lights=hazard))
            if ahead:
                ev.append(h.track(t, 18, 43.0, stalled_y - 4.0, 0.0))   # another stopped vehicle closer to the exit
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 31})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": age(t)})
            eng.ingest_batch(ev)
            s = eng.snapshot()
            if s["incident"] and opened is None:
                opened = (t, s["incident"])
        return eng, opened

    def test_quiet_just_under_the_limit_with_hazard_lights(self):
        # A drop-off signalling hazard lights keeps the full documented limit.
        eng, opened = self.run_lone(58, hazard=True)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "WATCH")

    def test_silent_stop_fires_at_the_silent_limit(self):
        # No hazard lights: a head-of-lane stop this long is a blockage, not a plausible drop-off.
        limit = h.cfg().params["silent_stop_dwell_s"]
        self.assertLess(limit, h.cfg().config["dropoff_max_dwell_s"])
        eng, opened = self.run_lone(limit + 10)
        self.assertIsNotNone(opened)
        t, inc = opened
        self.assertIn(t, (limit, limit + 1))
        self.assertEqual(inc["via"], "prolonged")

    def test_silent_stop_quiet_just_under_the_silent_limit(self):
        limit = h.cfg().params["silent_stop_dwell_s"]
        eng, opened = self.run_lone(limit - 2)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "WATCH")

    def test_fires_at_the_documented_limit_and_says_why(self):
        eng, opened = self.run_lone(80, hazard=True)   # hazard-lit keeps the full documented limit
        self.assertIsNotNone(opened)
        t, inc = opened
        limit = h.cfg().config["dropoff_max_dwell_s"]
        self.assertEqual(limit, 60)
        self.assertIn(t, (limit, limit + 1))
        self.assertEqual(inc["via"], "prolonged")
        self.assertIn("Raised via prolonged stop", inc["brief"])
        self.assertIn("cannot say why", inc["brief"])

    def test_does_not_use_a_new_threshold(self):
        # It must read the already documented key, so nothing was tuned to a scenario.
        self.assertIn("dropoff_max_dwell_s", h.cfg().config)

    def test_red_phase_at_the_stop_line_never_fires(self):
        eng, opened = self.run_lone(120, stalled_y=55.0, phase="red")
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["guard"], "signal_phase")

    def test_handover_bay_never_fires_however_long(self):
        eng, opened = self.run_lone(150, handover=True)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "WATCH")
        self.assertEqual(eng.snapshot()["guard"], "handover_zone")

    def test_a_stale_camera_never_raises_an_advisory(self):
        eng, opened = self.run_lone(120, age=lambda t: 12000)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "UNVERIFIED")

    def test_with_two_stopped_vehicles_the_incident_is_attributed_to_the_head_not_the_follower(self):
        # Follower at y=54, head at y=50 (closer to the exit). Only the head of the lane may raise it.
        eng, opened = self.run_lone(120, stalled_y=54.0, ahead=True)
        self.assertIsNotNone(opened, "the head vehicle has stood 60 s with nothing ahead, so it may be raised")
        self.assertLess(abs(opened[1]["location"]["y"] - 50.0), 0.6, opened[1]["location"])
        self.assertGreater(abs(opened[1]["location"]["y"] - 54.0), 3.0)


if __name__ == "__main__":
    unittest.main()
