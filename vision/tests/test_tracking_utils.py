import random
import unittest

import _setup_path
import tracking_utils as tu

ZONES, ZONE_META, CONFIG = tu.load_site(_setup_path.SCENARIOS)


def moving(speed_ms, seconds=3.0, hz=10, x=43.0, y0=90.0):
    return [(i / hz, x, y0 - speed_ms * i / hz) for i in range(int(seconds * hz) + 1)]


class PolygonTests(unittest.TestCase):
    SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10)]
    L_SHAPE = [(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)]

    def test_inside_outside_edge_vertex(self):
        self.assertTrue(tu.point_in_polygon(5, 5, self.SQUARE))
        self.assertFalse(tu.point_in_polygon(11, 5, self.SQUARE))
        self.assertTrue(tu.point_in_polygon(10, 5, self.SQUARE))  # edge
        self.assertTrue(tu.point_in_polygon(0, 0, self.SQUARE))   # vertex

    def test_concave(self):
        self.assertTrue(tu.point_in_polygon(2, 8, self.L_SHAPE))
        self.assertFalse(tu.point_in_polygon(8, 8, self.L_SHAPE))

    def test_degenerate_polygon(self):
        self.assertFalse(tu.point_in_polygon(1, 1, [(0, 0), (2, 2)]))


class ZoneTests(unittest.TestCase):
    def test_zones_from_scenarios_json(self):
        self.assertEqual(set(ZONES), {"queue_zone", "access_zone", "crossing_zone", "junction_box", "handover_zone"})
        self.assertEqual(tu.zone_of(43, 70, ZONES), "queue_zone")
        self.assertEqual(tu.zone_of(43, 50, ZONES), "access_zone")
        self.assertEqual(tu.zone_of(43, 41, ZONES), "crossing_zone")
        self.assertEqual(tu.zone_of(43, 20, ZONES), "junction_box")
        self.assertIsNone(tu.zone_of(0, 0, ZONES))

    def test_shared_edge_goes_to_first_listed_zone(self):
        self.assertEqual(tu.zone_of(43, 56, ZONES), "queue_zone")

    def test_critical_access_meta(self):
        self.assertTrue(ZONE_META["access_zone"]["critical_access"])
        self.assertEqual(CONFIG["stationary_speed_kmh"], 2)

    def test_bounds(self):
        self.assertEqual(tu.zones_bounds(ZONES), (30, 10, 56, 100))
        self.assertEqual(tu.zones_bounds(ZONES, 5), (25, 5, 61, 105))


class QueueTests(unittest.TestCase):
    def test_counts_slow_vehicles_in_queue_zone_only(self):
        vs = [{"zone": "queue_zone", "speed_kmh": 0.0}, {"zone": "queue_zone", "speed_kmh": 4.0},
              {"zone": "queue_zone", "speed_kmh": 30.0}, {"zone": "access_zone", "speed_kmh": 0.0},
              {"zone": None, "speed_kmh": 0.0}]
        self.assertEqual(tu.queue_length(vs), 2)
        self.assertEqual(tu.queue_length(vs, speed_threshold_kmh=40), 3)
        self.assertEqual(tu.queue_length([]), 0)


class SpeedTests(unittest.TestCase):
    def test_steady_speed(self):
        # 8.333 m/s = 30 km/h
        s = tu.smoothed_speed_kmh(moving(25 / 3.0))
        self.assertAlmostEqual(s, 30.0, places=6)

    def test_window_uses_recent_samples(self):
        samples = [(i / 10, 43.0, 90.0) for i in range(20)]            # parked 2 s
        samples += [(2.0 + i / 10, 43.0, 90.0 - i) for i in range(1, 21)]  # then 10 m/s
        self.assertAlmostEqual(tu.smoothed_speed_kmh(samples, window_s=1.0), 36.0, places=6)

    def test_warm_up_returns_none(self):
        self.assertIsNone(tu.smoothed_speed_kmh([(0, 0, 0)]))
        self.assertIsNone(tu.smoothed_speed_kmh([(0, 0, 0), (0.2, 0, -2)]))

    def test_jitter_does_not_add_up(self):
        rng = random.Random(1)
        samples = [(i / 10, 43 + rng.gauss(0, 0.1), 50 + rng.gauss(0, 0.1)) for i in range(40)]
        self.assertLess(tu.smoothed_speed_kmh(samples), 2.0)

    def test_out_of_order_ignored(self):
        h = tu.TrackHistory()
        h.add(1.0, 0, 0)
        h.add(0.5, 99, 99)
        self.assertEqual(len(h.samples), 1)


class StationaryTests(unittest.TestCase):
    def test_parked_with_jitter(self):
        rng = random.Random(2)
        samples = [(i / 10, 43 + rng.gauss(0, 0.15), 50 + rng.gauss(0, 0.15)) for i in range(40)]
        self.assertTrue(tu.stationary_by_displacement(samples, window_s=3.0, radius_m=1.0))

    def test_creeping_vehicle_is_not_stationary(self):
        samples = moving(1.0, seconds=4.0)  # 3.6 km/h but displaces 3 m in 3 s
        self.assertFalse(tu.stationary_by_displacement(samples, window_s=3.0, radius_m=1.0))

    def test_not_enough_history(self):
        samples = [(i / 10, 43.0, 50.0) for i in range(10)]  # only 0.9 s
        self.assertIsNone(tu.stationary_by_displacement(samples, window_s=3.0))


def feed(mgr, t, observations):
    return mgr.update(t, [(i, x, y, "car", None) for i, x, y in observations])


class TrackManagerTests(unittest.TestCase):
    def test_moving_then_stopping(self):
        mgr = tu.TrackManager()
        last = None
        for i in range(100):  # reaches y=50 at 5 s, then 5 s parked
            t = i / 10
            y = max(50.0, 90.0 - 8.0 * t)
            out = feed(mgr, t, [(1, 43.0, y)])
            if out:
                last = out[0]
        self.assertTrue(last.stationary)
        self.assertEqual(last.speed_kmh, 0.0)
        self.assertGreater(last.stationary_for_s, 0.0)

    def test_no_reading_during_warm_up(self):
        mgr = tu.TrackManager()
        self.assertEqual(feed(mgr, 0.0, [(1, 43, 50)]), [])
        self.assertEqual(feed(mgr, 0.5, [(1, 43, 50)]), [])
        self.assertEqual(len(feed(mgr, 1.0, [(1, 43, 50)])), 1)

    def _parked_then_switch(self, mgr, new_x=43.0, new_y=50.0, gap=0.4):
        """Park id 2 for 8 s, vanish for `gap` s, reappear as id 102 at (new_x, new_y)."""
        t = 0.0
        while t < 8.0:
            feed(mgr, t, [(2, 43.0, 50.0)])
            t += 0.1
        before = feed(mgr, t, [(2, 43.0, 50.0)])[0]
        t += gap
        after = []
        for _ in range(45):
            after = feed(mgr, t, [(102, new_x, new_y)])
            t += 0.1
        return before, after

    def test_id_switch_keeps_stable_id_and_dwell(self):
        mgr = tu.TrackManager()
        before, after = self._parked_then_switch(mgr)
        self.assertTrue(after, "stitched track reports once it has been stationary for a full window")
        self.assertEqual(after[0].track_id, before.track_id)
        self.assertEqual(after[0].raw_id, 102)
        self.assertGreater(after[0].stationary_for_s, before.stationary_for_s)
        self.assertEqual(mgr.stitched, [(102, before.track_id)])

    def test_no_stitch_when_far_away(self):
        mgr = tu.TrackManager()
        before, after = self._parked_then_switch(mgr, new_x=43.0, new_y=60.0)
        self.assertNotEqual(after[0].track_id, before.track_id)

    def test_no_stitch_when_disabled(self):
        mgr = tu.TrackManager(stitch=False)
        before, after = self._parked_then_switch(mgr)
        self.assertNotEqual(after[0].track_id, before.track_id)

    def test_no_stitch_after_timeout(self):
        mgr = tu.TrackManager()
        before, after = self._parked_then_switch(mgr, gap=5.0)
        self.assertNotEqual(after[0].track_id, before.track_id)

    def test_moving_track_is_not_stitched(self):
        mgr = tu.TrackManager()
        for i in range(30):
            feed(mgr, i / 10, [(1, 43.0, 90.0 - 8.0 * i / 10)])
        out = []
        t = 3.3
        for i in range(15):
            out = feed(mgr, t, [(9, 43.0, 90.0 - 8.0 * 3.0)])
            t += 0.1
        self.assertEqual(out[0].track_id, 9)

    def test_forgets_old_tracks(self):
        mgr = tu.TrackManager(forget_after_s=2.0)
        for i in range(15):
            feed(mgr, i / 10, [(1, 43.0, 50.0)])
        feed(mgr, 10.0, [(5, 43.0, 80.0)])
        self.assertNotIn(1, mgr._hist)


class FalseMergeTests(unittest.TestCase):
    """Reviewer's repro: a stalled car missed for one frame plus a new raw id within 2 m."""

    def _run(self, newcomer_path, miss_t=8.0, n=120):
        """Raw id 2 is parked at (43, 50) and missed for exactly the frame at `miss_t`.
        Raw id 9 follows `newcomer_path(t)` (None = absent) from `miss_t` on.
        Returns (manager, {t: [TrackReading]})."""
        mgr = tu.TrackManager()
        out = {}
        for i in range(n):
            t = round(i / 10, 3)
            obs = []
            if abs(t - miss_t) > 1e-6:
                obs.append((2, 43.0, 50.0))
            if t >= miss_t:
                pos = newcomer_path(t)
                if pos is not None:
                    obs.append((9, pos[0], pos[1]))
            out[t] = feed(mgr, t, obs)
        return mgr, out

    def test_stalled_car_missed_one_frame_plus_newcomer_is_not_merged(self):
        # newcomer sits 1.2 m from the stalled car (stationary too, the worst case)
        mgr, out = self._run(lambda t: (44.2, 50.0))
        for t, readings in out.items():
            ids = [r.track_id for r in readings]
            self.assertEqual(len(ids), len(set(ids)), f"two raw ids share a stable id at t={t}: {readings}")
        last = {r.raw_id: r for r in out[11.9]}
        self.assertTrue(last[2].stationary, "the stalled car must stay stationary")
        self.assertNotEqual(last[2].track_id, last[9].track_id)
        self.assertEqual(mgr.stitched, [])

    def test_overtaking_bypass_does_not_steal_the_stalled_cars_id(self):
        # a moving car passes the stalled one at x=44.5 (1.5 m away) and appears in the missed frame
        mgr, out = self._run(lambda t: (44.5, 49.0 + 8.0 * (t - 8.0)) if t < 12.0 else None)
        for t, readings in out.items():
            ids = [r.track_id for r in readings]
            self.assertEqual(len(ids), len(set(ids)), f"shared stable id at t={t}")
        car2 = [r for rs in out.values() for r in rs if r.raw_id == 2]
        self.assertTrue(all(r.track_id == 2 for r in car2))
        self.assertTrue(car2[-1].stationary)
        self.assertEqual(mgr.stitched, [])

    def test_real_id_switch_still_stitches_once_the_old_id_stays_gone(self):
        # old id never returns, newcomer is stationary for a full window: the genuine switch case
        mgr = tu.TrackManager()
        for i in range(81):
            feed(mgr, i / 10, [(2, 43.0, 50.0)])
        before = feed(mgr, 8.1, [(2, 43.0, 50.0)])[0]
        got = []
        for i in range(60):
            got.append(feed(mgr, 8.5 + i / 10, [(102, 43.4, 50.0)]))
        self.assertEqual(mgr.stitched, [(102, before.track_id)])
        self.assertEqual(got[-1][0].track_id, before.track_id)
        self.assertTrue(got[-1][0].stationary)

    def test_old_id_returning_while_newcomer_is_pending_cancels_the_stitch(self):
        mgr = tu.TrackManager()
        for i in range(81):
            feed(mgr, i / 10, [(2, 43.0, 50.0)])
        t = 8.5
        for i in range(10):  # newcomer pending, old id gone
            feed(mgr, t, [(102, 43.4, 50.0)])
            t += 0.1
        out = []
        for i in range(40):  # old id comes back while the newcomer is still stationary
            out = feed(mgr, t, [(2, 43.0, 50.0), (102, 43.4, 50.0)])
            t += 0.1
        self.assertEqual(mgr.stitched, [])
        self.assertEqual(len({r.track_id for r in out}), 2)

    def test_moving_newcomer_is_released_with_a_fresh_id_before_a_full_window(self):
        mgr = tu.TrackManager()
        for i in range(81):
            feed(mgr, i / 10, [(2, 43.0, 50.0)])
        seen = []
        for i in range(25):
            t = 8.5 + i / 10
            seen += feed(mgr, t, [(9, 44.0, 50.0 + 8.0 * i / 10)])
        self.assertTrue(seen, "a moving car must not be held back for a whole window")
        self.assertTrue(all(r.track_id != 2 for r in seen))


if __name__ == "__main__":
    unittest.main()
