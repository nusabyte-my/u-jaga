"""Unit tests for tools/video_story.py: the reconstruction and the replay, without a video.

The full tool runs a clip through the real detector, which needs ffmpeg and takes
tens of seconds. These tests feed it a hand-built event stream instead, so they
cover the parts that can be wrong on their own: stop detection, the blockage
union, the queue count, the expectation resolution and the verdict ladder.
"""
import json
import os
import sys
import tempfile
import unittest

import tests.helpers as h
from tools import video_story as vs


def track(ts, tid, x, y, speed, camera="cam-1"):
    return {"type": "track_update", "camera_id": camera, "ts": float(ts),
            "track_id": tid, "x": float(x), "y": float(y), "speed_kmh": float(speed), "source": "video"}


def cam(ts, age_ms):
    return {"type": "camera_status", "ts": float(ts), "camera_id": "cam-1", "age_ms": float(age_ms)}


class ReconstructTests(unittest.TestCase):
    def setUp(self):
        self.cfg = h.cfg()
        self.zones = self.cfg.site["zones"]
        self.p = self.cfg.params
        # a point inside the access zone and one inside the queue zone of site 1
        self.access = self._centre("access_zone")
        self.queue = self._centre("queue_zone")

    def _centre(self, name):
        poly = self.zones[name]["polygon"]
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        return (sum(xs) / len(xs), sum(ys) / len(ys))

    def build(self, events):
        return vs.reconstruct(events, self.cfg, float(self.p["stationary_speed_kmh"]),
                              float(self.p["obstruction_dwell_s"]), int(self.p["queue_min_vehicles"]))

    def test_a_moving_vehicle_makes_no_stop(self):
        ev = [track(t / 10.0, 1, self.access[0], self.access[1] - t * 0.5, 30.0) for t in range(0, 100)]
        scene = self.build(ev)
        self.assertEqual(scene["stops"], [])
        self.assertEqual(scene["blockages"], [])
        self.assertEqual(len(scene["vehicles"]), 1)

    def test_a_long_stationary_vehicle_is_a_blockage(self):
        ev = []
        # obstruction_dwell_s is 20 s, so hold the vehicle for 40 s of clip time
        for t in range(0, 400):
            ev.append(track(t / 10.0, 7, self.access[0], self.access[1], 0.0))
        scene = self.build(ev)
        self.assertTrue(scene["blockages"], "a 40 s stop in the access zone must be reported")
        self.assertEqual(scene["blockages"][0]["track_id"], "7")
        self.assertGreaterEqual(scene["longest_stop_s"], 30.0)

    def test_a_short_stop_is_not_a_blockage(self):
        # 1 s below the stationary speed, then moving again
        ev = [track(t / 10.0, 3, self.access[0], self.access[1], 0.0 if 20 <= t < 30 else 25.0)
              for t in range(0, 60)]
        scene = self.build(ev)
        self.assertEqual(scene["blockages"], [])

    def test_overlapping_stops_are_counted_once(self):
        # two vehicles stopped in the access zone over the same 40 s (past the 20 s dwell threshold)
        ev = []
        for t in range(0, 400):
            ev.append(track(t / 10.0, 1, self.access[0], self.access[1], 0.0 if t >= 20 else 25.0))
            ev.append(track(t / 10.0, 2, self.access[0] + 0.5, self.access[1], 0.0 if t >= 20 else 25.0))
        scene = self.build(ev)
        self.assertEqual(len(scene["blockages"]), 2)
        # the union must be about one stop, not two
        self.assertLess(scene["blocked_s"], 2 * scene["longest_stop_s"])

    def test_queue_counts_only_stationary_vehicles_in_the_queue_zone(self):
        ev = []
        for t in range(0, 50):
            for i in range(5):
                ev.append(track(t / 10.0, 10 + i, self.queue[0] + i * 0.2, self.queue[1], 0.0))
        scene = self.build(ev)
        self.assertEqual(scene["peak_queue"], 5)

    def test_a_stale_feed_shows_up_as_a_camera_mark(self):
        ev = [cam(0.0, 0), cam(5.0, 4000), cam(9.0, 12000), cam(12.0, 0)]
        scene = self.build(ev)
        marks = [m for m in scene["camera"]]
        self.assertIn("stale", [m[1] for m in marks])
        self.assertIn("lost", [m[1] for m in marks])

    def test_a_fragmented_stall_is_presence_not_a_blockage(self):
        # the blob tracker keeps changing the id of one stalled car: 12 ids, 5 s each, same spot
        ev = []
        for seg in range(12):
            tid = 100 + seg
            for k in range(50):
                ev.append(track(seg * 5.0 + k / 10.0, tid, self.access[0], self.access[1], 0.0))
        scene = self.build(ev)
        self.assertEqual(scene["blockages"], [], "no single id held long enough to be a blockage")
        self.assertTrue(scene["presence"], "but something was standing there for a minute")
        self.assertGreaterEqual(scene["presence"][0]["track_ids"], 10)

    def test_the_story_is_ordered_by_time(self):
        ev = [track(1.0, 1, self.access[0], self.access[1], 20.0),
              track(3.0, 1, self.access[0], self.access[1], 0.0),
              track(4.0, 1, self.access[0], self.access[1], 0.0)]
        scene = self.build(ev)
        ts = [e["t"] for e in scene["story"]]
        self.assertEqual(ts, sorted(ts))


class ReplayTests(unittest.TestCase):
    def test_engine_runs_on_the_clip_clock(self):
        cfg = h.cfg()
        # one vehicle crawling to a stop in the access zone for a minute
        poly = cfg.site["zones"]["access_zone"]["polygon"]
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        events = [track(t / 2.0, 1, cx, cy, 0.0) for t in range(0, 120)]
        snap, stats = vs.replay(events, cfg, {"id": "X", "title": "x"}, 0.0)
        self.assertIn("advisories", stats)
        # the clock must follow the clip, so nothing is evaluated past the last event
        self.assertLessEqual(stats["advisories"][0] if stats["advisories"] else 0.0, 60.0 + 1e-6)


class ExpectationTests(unittest.TestCase):
    def test_truth_sidecar_wins_over_scenario(self):
        d = tempfile.mkdtemp(prefix="ujaga-story-t-")
        clip = os.path.join(d, "c.mp4")
        open(clip, "wb").close()
        with open(clip + ".truth.json", "w") as fh:
            json.dump({"scenario": "S2_stalled_vehicle", "title": "t", "site_id": "site-demo-01",
                       "duration_s": 200, "expect_video": {"advisory": True, "state": "INCIDENT",
                                                           "unverified": False, "max_latency_s": 30},
                       "ground_truth": {"incident": True}, "incident_start_s": 75}, fh)
        exp, truth = vs.load_expectation(clip, "S1_normal_flow")
        self.assertEqual(exp["source"], "truth.json")
        self.assertTrue(exp["advisory"])
        self.assertIsNotNone(truth)

    def test_scenario_path_caps_response_at_incident(self):
        # matches R3_diversion_crossing_risk: the simulator expects RESPONSE, a video can only prove INCIDENT
        sc = {"id": "R3_diversion_crossing_risk", "title": "t", "site_id": "site-hospital-b-03",
              "duration_s": 100, "expect": {"advisory": True, "state": "RESPONSE", "unverified": False},
              "ground_truth": {"incident": True, "incident_start_s": 10}}
        exp = vs._video_expectation(sc, "R3_diversion_crossing_risk")
        self.assertEqual(exp["state"], "INCIDENT", "RESPONSE needs an operator, so video tops out at INCIDENT")
        self.assertFalse(exp["unverified"])

    def test_stale_scenario_keeps_no_unverified(self):
        sc = {"id": "R2_stale_or_conflicting_feed", "expect": {"advisory": False, "state": "NORMAL",
                                                              "unverified": True}, "ground_truth": {}}
        exp = vs._video_expectation(sc, "R2_stale_or_conflicting_feed")
        self.assertFalse(exp["unverified"])

    def test_no_truth_and_no_scenario_gives_no_expectation(self):
        exp, truth = vs.load_expectation("/nonexistent/clip.mp4", None)
        self.assertEqual(exp["source"], "none")
        self.assertIsNone(exp["advisory"])
        self.assertIsNone(truth)


class VerdictTests(unittest.TestCase):
    def _scene(self, blockages=(), peak_queue=0):
        return {"blockages": list(blockages), "peak_queue": peak_queue, "peak_queue_t": 10.0,
                "queue_min_expected": 4, "longest_stop_s": max([b["duration_s"] for b in blockages] or [0]),
                "camera": []}

    def _stats(self, advisories=(), peak="NORMAL", states=("NORMAL",), guards=()):
        return {"advisories": list(advisories), "peak_state": peak, "states_seen": set(states),
                "guards_seen": set(guards)}

    def _exp(self, advisory=True, state="INCIDENT", max_latency=30, incident=True, start=75):
        return {"advisory": advisory, "state": state, "max_latency_s": max_latency,
                "incident": incident, "incident_start_s": start, "unverified": False}

    def test_ok_when_the_advisory_lands_in_time(self):
        r = vs.analyze(self._scene(), {"state": "INCIDENT", "incident": {}},
                       self._stats([100.0], "INCIDENT", ("NORMAL", "INCIDENT")), self._exp())
        self.assertEqual(r["verdict"], "OK")
        self.assertAlmostEqual(r["latency_s"], 25.0)

    def test_miss_when_no_advisory(self):
        r = vs.analyze(self._scene(), {"state": "NORMAL", "incident": None},
                       self._stats(), self._exp())
        self.assertTrue(r["verdict"].startswith("MISS"))

    def test_false_alarm_when_one_was_not_expected(self):
        r = vs.analyze(self._scene(), {"state": "INCIDENT", "incident": {}},
                       self._stats([50.0], "INCIDENT", ("NORMAL", "INCIDENT")),
                       self._exp(advisory=False, state="NORMAL", incident=False))
        self.assertEqual(r["verdict"], "FALSE ALARM")

    def test_late_when_the_latency_budget_is_blown(self):
        r = vs.analyze(self._scene(), {"state": "INCIDENT", "incident": {}},
                       self._stats([200.0], "INCIDENT", ("NORMAL", "INCIDENT")), self._exp())
        self.assertTrue(r["verdict"].startswith("LATE"))

    def test_a_miss_without_a_visible_blockage_blames_detection(self):
        r = vs.analyze(self._scene(blockages=[]), {"state": "NORMAL", "incident": None},
                       self._stats(), self._exp())
        self.assertTrue(any("upstream" in n or "detection" in n for n in r["notes"]))


if __name__ == "__main__":
    unittest.main()
