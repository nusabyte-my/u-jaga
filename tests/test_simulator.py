import unittest

import tests.helpers as h  # noqa: F401
from ujaga import geometry, simulator


class SimulatorTests(unittest.TestCase):
    def test_deterministic_for_seed(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        a = list(simulator.generate(sc, seed=7, jitter=True))
        b = list(simulator.generate(sc, seed=7, jitter=True))
        c = list(simulator.generate(sc, seed=8, jitter=True))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_no_jitter_independent_of_seed(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        self.assertEqual(list(simulator.generate(sc, seed=1)), list(simulator.generate(sc, seed=99)))

    def test_events_sorted_except_late_frame(self):
        for sc in h.cfg().scenarios:
            pairs = simulator.generate_timed(sc, seed=1, jitter=True)
            arrivals = [a for a, _ in pairs]
            self.assertEqual(arrivals, sorted(arrivals), sc["id"])
            late = [ev for a, ev in pairs if ev["ts"] > a + 1e-9]
            self.assertEqual(late, [])
        s5 = h.cfg().scenario("S5_stale_conflicting_sensor")
        old = [ev for a, ev in simulator.generate_timed(s5) if ev["ts"] < a - 5]
        self.assertEqual(len(old), 1)   # the single frozen camera frame, 12 s old

    def test_event_types_and_fields(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        kinds = {ev["type"] for ev in simulator.generate(sc)}
        self.assertEqual(kinds, {"track_update", "signal_phase", "sensor_speed", "pedestrians", "camera_status"})
        for ev in simulator.generate(sc):
            if ev["type"] == "track_update":
                self.assertEqual(ev["source"], "sim")
                self.assertIn(ev["zone"], h.cfg().site["zones"])

    def test_zone_label_matches_polygon(self):
        zones = h.cfg().site["zones"]
        for sc in h.cfg().scenarios:
            for ev in simulator.generate(sc, seed=3, jitter=True):
                if ev["type"] == "track_update":
                    self.assertEqual(geometry.zone_of(zones, ev["x"], ev["y"]), ev["zone"], (sc["id"], ev))

    def test_queue_and_speed_step_functions(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        evs = list(simulator.generate(sc))

        def queued(sec):
            return len({e["track_id"] for e in evs if e["type"] == "track_update" and e["zone"] == "queue_zone"
                        and abs(e["ts"] - (sec - 0.12)) < 1e-6})
        self.assertEqual(queued(60), 2)
        self.assertEqual(queued(80), 3)
        self.assertEqual(queued(100), 6)
        speeds = [e["speed_kmh"] for e in evs if e["type"] == "sensor_speed" and abs(e["ts"] - 79.92) < 1e-6]
        self.assertEqual(speeds, [9])

    def test_stalled_vehicle_and_leaves(self):
        sc = h.cfg().scenario("S4_dropoff_pause")
        stalled = [e for e in simulator.generate(sc) if e["type"] == "track_update" and e["track_id"] == 17]
        self.assertTrue(all(e["hazard_lights"] for e in stalled))
        self.assertAlmostEqual(min(e["ts"] for e in stalled), 49.88)
        self.assertLess(max(e["ts"] for e in stalled), 75)

    def test_s5_camera_goes_stale(self):
        sc = h.cfg().scenario("S5_stale_conflicting_sensor")
        st = [e for e in simulator.generate(sc) if e["type"] == "camera_status"]
        self.assertEqual([e["age_ms"] for e in st if e["ts"] == 49], [120])
        self.assertEqual([e["age_ms"] for e in st if e["ts"] == 50], [12000])
        sensors = {e["speed_kmh"] for e in simulator.generate(sc) if e["type"] == "sensor_speed"}
        self.assertEqual(sensors, {31})

    def test_s6_school_gate_event(self):
        sc = h.cfg().scenario("S6_diversion_crossing_risk")
        gate = [e for e in simulator.generate(sc) if e["type"] == "pedestrians" and e["zone"] == "school_gate"]
        self.assertEqual([(e["ts"], e["count"]) for e in gate], [(0.0, 0), (90.0, 10)])

    def test_jitter_bounds(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        for seed in range(30):
            sens = [e for e in simulator.generate(sc, seed=seed, jitter=True) if e["type"] == "sensor_speed"]
            self.assertTrue(all(e["speed_kmh"] <= 31 * 1.1 * 1.03 + 0.01 for e in sens))
            stall = [e["ts"] for e in simulator.generate(sc, seed=seed, jitter=True)
                     if e["type"] == "track_update" and e["track_id"] == 17]
            self.assertTrue(72 - 0.2 <= min(stall) <= 78.1, min(stall))


if __name__ == "__main__":
    unittest.main()
