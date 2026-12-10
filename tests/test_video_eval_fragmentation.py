"""Unit tests for the fragmentation check in tools/video_eval.py.

The check exists because recall cannot see this failure: every detection still
matches some drawn vehicle, yet the tracker keeps renaming one stalled car so
the engine's per-id still_since never reaches the dwell limit. These tests build
poll records by hand, so no clip and no detector are needed.
"""
import unittest

import tests.helpers as h
from tools import video_eval as ve


def det(x, y, tid, speed, zone):
    return {"x": float(x), "y": float(y), "track_id": tid, "speed": float(speed), "zone": zone}


def polls(rows):
    """rows: (t, [det, ...]) -> the (clip_t, dets, state) tuples run_clip records."""
    return [(t, dets, "NORMAL") for t, dets in rows]


class FragmentationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = h.cfg()
        self.dwell = float(self.cfg.params["obstruction_dwell_s"])     # 20 s
        self.stationary = float(self.cfg.params["stationary_speed_kmh"])  # 2 km/h
        poly = self.cfg.site["zones"]["access_zone"]["polygon"]
        self.ax = sum(p[0] for p in poly) / len(poly)
        self.ay = sum(p[1] for p in poly) / len(poly)

    def test_one_steady_id_is_not_fragmented(self):
        rows = [(t, [det(self.ax, self.ay, 7, 0.0, "access_zone")]) for t in range(0, 60)]
        fr = ve._fragmentation(polls(rows), self.cfg)
        self.assertGreaterEqual(fr["presence_s"], self.dwell)
        self.assertEqual(fr["track_ids"], 1)
        self.assertFalse(fr["fragmented"], "a single id held long enough for the dwell rule")

    def test_many_short_ids_at_one_spot_is_fragmented(self):
        # the blob tracker renames one stalled car every 3 s for a minute
        rows = []
        for seg in range(20):
            for k in range(3):
                rows.append((seg * 3 + k, [det(self.ax, self.ay, 100 + seg, 0.0, "access_zone")]))
        fr = ve._fragmentation(polls(rows), self.cfg)
        self.assertEqual(fr["track_ids"], 20)
        self.assertGreaterEqual(fr["presence_s"], self.dwell)
        self.assertLess(fr["longest_single_id_s"], self.dwell)
        self.assertTrue(fr["fragmented"])
        self.assertEqual(fr["zone"], "access_zone")

    def test_a_brief_presence_is_not_reported(self):
        rows = [(t, [det(self.ax, self.ay, 7, 0.0, "access_zone")]) for t in range(0, 5)]
        fr = ve._fragmentation(polls(rows), self.cfg)
        self.assertEqual(fr["presence_s"], 0.0)
        self.assertFalse(fr["fragmented"])

    def test_moving_vehicles_are_ignored(self):
        rows = [(t, [det(self.ax, self.ay, 7, 30.0, "access_zone")]) for t in range(0, 60)]
        fr = ve._fragmentation(polls(rows), self.cfg)
        self.assertEqual(fr["presence_s"], 0.0)
        self.assertFalse(fr["fragmented"])

    def test_the_crossing_zone_is_excluded(self):
        rows = [(t, [det(self.ax, self.ay, 100 + t // 3, 0.0, "crossing_zone")]) for t in range(0, 60)]
        fr = ve._fragmentation(polls(rows), self.cfg)
        self.assertFalse(fr["fragmented"], "a queue at a crossing is not a stall")

    def test_two_vehicles_at_different_spots_do_not_merge(self):
        # one steady id at the access centre, a fragmented one 20 m away
        rows = []
        for t in range(0, 60):
            rows.append((t, [det(self.ax, self.ay, 7, 0.0, "access_zone"),
                             det(self.ax, self.ay + 20.0, 200 + t // 3, 0.0, "access_zone")]))
        fr = ve._fragmentation(polls(rows), self.cfg)
        # the steady vehicle wins on span, so the best cell is not flagged
        self.assertEqual(fr["track_ids"], 1)
        self.assertFalse(fr["fragmented"])


if __name__ == "__main__":
    unittest.main()
