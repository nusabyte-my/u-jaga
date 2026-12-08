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

    def _run(self, seconds, queue_n, queue_speed, sensor, phase=None, stalled_y=50.0, stalled_from=0):
        for t in range(seconds + 1):
            ev = []
            if phase and t == 0:
                ev.append({"type": "signal_phase", "ts": 0, "phase": phase})
            ev += queue_events(t, queue_n, queue_speed)
            if stalled_y is not None and t >= stalled_from:
                ev.append(h.track(t, 17, 43.0, stalled_y, 0.0))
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
        snap = self._run(60, 6, 28.0, 28.0)           # approach near baseline
        self.assertEqual(snap["state"], "WATCH")
        self.assertIsNone(snap["incident"])

    def test_queue_missing_no_incident_dwell_and_queue_guard(self):
        snap = self._run(60, 2, 5.0, 5.0)             # stationary 60 s, queue 2 < 4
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


if __name__ == "__main__":
    unittest.main()
