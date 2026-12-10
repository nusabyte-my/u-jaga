"""Tests for vision/auto_scene.py (--auto mode: scene fit + signal autodetection). stdlib only."""
import math
import os
import subprocess
import sys
import unittest

import _setup_path
import auto_scene
import homography
import run_video as rv
import stub_source as ss
import tracking_utils as tu

T0 = 1765000000.0
RUN_VIDEO = os.path.join(_setup_path.VISION_DIR, "run_video.py")
ANCHOR = (43.0, 50.0)   # access-zone centre of site-demo-01


# ---------------------------------------------------------------- helpers

def det(tid, cx, cy, w, label="car"):
    """Detection whose box bottom-centre is (cx, cy), width w px, height 0.8 w."""
    h = w * 0.8
    return tu.Detection(tid, (cx - w / 2, cy - h, cx + w / 2, cy), label, 0.9)


def probe(collected, **kw):
    return auto_scene.fit_scene(collected, ANCHOR, **kw)


class Reading:
    """Fake TrackReading for SignalAutodetect tests."""

    def __init__(self, track_id, stationary, speed_kmh=0.0):
        self.track_id = track_id
        self.stationary = stationary
        self.speed_kmh = speed_kmh


def straight_traffic(stop_at=None, duration_s=30.0, fps=2.0, width_px=18.0, angle_deg=0.0):
    """Probe detections of three cars moving down the image at 90 px/s; `stop_at` = the pixel y
    where car 2 stops (at t=5 s). Direction is rotated by angle_deg around the image origin."""
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)

    def px(x, y):
        # rotate by -angle: the travel direction (0, 1) becomes (sin a, cos a)
        return (ca * x + sa * y, -sa * x + ca * y)

    out = []
    step = 1.0 / fps
    n = int(duration_s * fps)
    for i in range(n):
        t = i * step
        dets = []
        for tid, x0, y0 in ((1, 100.0, 60.0), (2, 100.0, 200.0), (3, 100.0, 340.0)):
            y = y0 + 90.0 * t
            if tid == 2 and stop_at is not None:
                y = min(y, stop_at)
            u, v = px(x0, y)
            u2, v2 = px(x0 + width_px, y)   # box stays axis-aligned in the rotated frame? no: rotate the box too
            du, dv = u2 - u, v2 - v
            w = math.hypot(du, dv)
            # rebuild an axis-aligned box around the rotated bottom-centre with the rotated width
            dets.append(det(tid, u, v, w))
        out.append((t, dets))
    return out


# ---------------------------------------------------------------- scene fit

class SceneFitTests(unittest.TestCase):
    def test_scale_direction_and_anchor(self):
        # cars travel straight down the image (v increasing), car 2 stops at v=260
        collected = straight_traffic(stop_at=260.0)
        h, hi, fit = probe(collected)
        self.assertAlmostEqual(fit.metres_per_px, 1.8 / 18.0, places=3)
        self.assertAlmostEqual(fit.travel_dir_px[0], 0.0, places=2)
        self.assertAlmostEqual(fit.travel_dir_px[1], 1.0, places=2)
        self.assertEqual(fit.quality, "ok")
        self.assertEqual(fit.n_stopped_tracks, 1)
        # the longest-stopped car maps onto the access-zone centre
        x, y = homography.apply(h, *fit.anchor_px)
        self.assertAlmostEqual(x, ANCHOR[0], places=3)
        self.assertAlmostEqual(y, ANCHOR[1], places=3)
        # traffic moving down the image moves toward -y on the site
        x0, y0 = homography.apply(h, 100.0, 100.0)
        x1, y1 = homography.apply(h, 100.0, 200.0)
        self.assertLess(y1, y0)

    def test_homography_round_trip(self):
        h, hi, _fit = probe(straight_traffic(stop_at=260.0))
        for u, v in ((100.0, 80.0), (150.0, 260.0), (60.0, 400.0)):
            x, y = homography.apply(h, u, v)
            u2, v2 = homography.apply(hi, x, y)
            self.assertAlmostEqual(u, u2, places=6)
            self.assertAlmostEqual(v, v2, places=6)

    def test_rotated_travel_direction(self):
        collected = straight_traffic(stop_at=260.0, angle_deg=30.0)
        h, hi, fit = probe(collected)
        self.assertAlmostEqual(fit.travel_dir_px[0], math.sin(math.radians(30.0)), places=2)
        self.assertAlmostEqual(fit.travel_dir_px[1], math.cos(math.radians(30.0)), places=2)
        self.assertAlmostEqual(fit.metres_per_px, 0.1, places=2)

    def test_no_stop_anchors_on_scene_centroid(self):
        collected = straight_traffic(stop_at=None, duration_s=10.0)
        h, hi, fit = probe(collected)
        self.assertEqual(fit.quality, "no-stop")
        self.assertEqual(fit.n_stopped_tracks, 0)
        # scene centroid maps near the anchor (all cars move in lockstep, so the centroid is stable)
        x, y = homography.apply(h, *fit.anchor_px)
        self.assertAlmostEqual(math.hypot(x - ANCHOR[0], y - ANCHOR[1]), 0.0, delta=6.0)

    def test_empty_probe_raises(self):
        with self.assertRaises(ValueError):
            probe([])

    def test_no_tracks_raises(self):
        with self.assertRaises(ValueError):
            probe([(0.0, [det(1, 10, 10, 18)])])   # too few frames to form a track

    def test_provisional_homography(self):
        w, hgt = 1280, 720
        h, hi = auto_scene.provisional_homography(w, hgt, ANCHOR)
        x, y = homography.apply(h, w / 2, hgt / 2)
        self.assertAlmostEqual(x, ANCHOR[0], places=6)
        self.assertAlmostEqual(y, ANCHOR[1], places=6)
        x, y = homography.apply(h, 0.0, hgt / 2)
        self.assertAlmostEqual(x, ANCHOR[0] - 15.0, places=6)   # width = 30 m


# ---------------------------------------------------------------- signal autodetect

class SignalAutodetectTests(unittest.TestCase):
    def setUp(self):
        self.sd = auto_scene.SignalAutodetect()

    def phases(self, timeline):
        """timeline: [(t, [Reading, ...]), ...] -> list of (t, phase) transitions."""
        out = []
        for t, readings in timeline:
            out += [(t, p) for p in self.sd.update(t, readings)]
        return out

    def test_red_after_confirm_window(self):
        tl = [(0.0, [Reading(1, False, 30.0)]),
              (1.0, [Reading(1, False, 30.0)]),
              (5.0, [Reading(1, True), Reading(2, True)]),
              (6.5, [Reading(1, True), Reading(2, True)]),
              (7.0, [Reading(1, True), Reading(2, True)])]
        self.assertEqual(self.phases(tl), [(7.0, "red")])

    def test_needs_min_stopped(self):
        tl = [(0.0, [Reading(1, True)]),
              (5.0, [Reading(1, True)])]   # one stopped car never turns red
        self.assertEqual(self.phases(tl), [])

    def test_green_only_when_a_stopped_vehicle_moves(self):
        tl = [(0.0, [Reading(1, True), Reading(2, True)]),
              (3.5, [Reading(1, True), Reading(2, True)]),          # -> red
              (4.0, [Reading(1, True), Reading(2, True), Reading(3, False, 30.0)]),  # fresh arrival: no green
              (7.0, [Reading(1, True), Reading(2, True), Reading(3, False, 30.0)]),
              (7.5, [Reading(1, False, 25.0), Reading(2, True)])]   # car 1 moves: -> green
        self.assertEqual(self.phases(tl), [(3.5, "red"), (7.5, "green")])

    def test_min_phase_hysteresis(self):
        # stop confirmed, then immediately cleared: no flapping inside min_phase_s
        tl = [(0.0, [Reading(1, True), Reading(2, True)]),
              (2.5, [Reading(1, True), Reading(2, True)]),
              (3.0, [Reading(1, False, 20.0), Reading(2, True)])]   # before min_phase_s (3.0) elapses
        self.assertEqual(self.phases(tl), [])

    def test_full_cycle(self):
        stopped = [Reading(1, True), Reading(2, True)]
        tl = [(0.0, [Reading(1, False, 30.0), Reading(2, False, 30.0)]),
              (2.0, stopped),
              (3.0, stopped),
              (4.0, stopped),          # -> red at 4.0
              (5.0, stopped),
              (8.0, [Reading(1, False, 12.0), Reading(2, True)]),   # -> green at 8.0
              (9.0, [Reading(1, False, 30.0), Reading(2, False, 30.0)]),
              (11.0, stopped),
              (12.0, stopped),
              (13.0, stopped)]         # -> red again at 13.0
        self.assertEqual(self.phases(tl), [(4.0, "red"), (8.0, "green"), (13.0, "red")])


# ---------------------------------------------------------------- integration

class AutoModeStubTests(unittest.TestCase):
    """Full auto path with the stub: probe -> fit -> pipeline with the fitted calibration."""

    def _run_auto(self):
        probe_src = ss.StubSource(h_inv=None, fps=2.0, duration_s=45.0)
        collected = [(f.t, list(f.detections or [])) for f in probe_src.frames()]
        zones, meta, cfg = tu.load_site(_setup_path.SCENARIOS)
        h, hi, fit = auto_scene.fit_scene(collected, ANCHOR)
        pipe = rv.Pipeline(h, hi, zones, meta, cfg, t0=T0,
                           signal_autodetect=auto_scene.SignalAutodetect())
        events = []
        for frame in ss.StubSource(h_inv=hi, fps=10.0, duration_s=45.0).frames():
            events += pipe.process(frame)
        return pipe, fit, events

    def test_parked_car_lands_on_access_zone(self):
        _pipe, fit, events = self._run_auto()
        # every queue car is stationary by the end of the stub story; the longest dwell is car 2
        self.assertGreaterEqual(fit.n_stopped_tracks, 1)
        parked = [e for e in events if e["type"] == "track_update"
                  and e["track_id"] == 2 and e["speed_kmh"] == 0.0]
        self.assertTrue(parked)
        tail = parked[-1]
        self.assertEqual(tail["zone"], "access_zone")
        self.assertAlmostEqual(tail["x"], 43.0, delta=1.5)
        self.assertAlmostEqual(tail["y"], 50.0, delta=1.5)

    def test_signal_inferred_once_and_stays_red(self):
        _pipe, _fit, events = self._run_auto()
        sig = [(e["ts"], e["phase"]) for e in events if e["type"] == "signal_phase"]
        self.assertEqual(len(sig), 1)
        self.assertEqual(sig[0][1], "red")
        self.assertGreater(sig[0][0] - T0, 10.0)   # the queue forms well after the start

    def test_evidence_trigger_still_fires(self):
        pipe, _fit, events = self._run_auto()
        self.assertEqual(len(pipe.evidence_triggers), 1)
        self.assertTrue(any(e["type"] == "track_update" and e.get("zone") == "access_zone" for e in events))

    def test_probe_fps_must_be_positive(self):
        cp = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--auto", "--probe-fps", "0",
                             "--no-pace", "--dry-run"], capture_output=True, text=True,
                            timeout=120, cwd=_setup_path.REPO_DIR)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--probe-fps", cp.stderr)

    def test_cli_stub_auto_dry_run(self):
        cp = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--auto", "--no-pace", "--dry-run"],
                            capture_output=True, text=True, timeout=120, cwd=_setup_path.REPO_DIR)
        self.assertEqual(cp.returncode, 0)
        phases = [json_line for json_line in cp.stdout.splitlines() if '"signal_phase"' in json_line]
        self.assertEqual([("red" if '"red"' in p else "green") for p in phases], ["red"])
        self.assertIn("AUTO scene fit", cp.stderr)
        self.assertNotIn("red-light guard is OFF", cp.stderr)   # the warning is suppressed in auto mode


if __name__ == "__main__":
    unittest.main()
