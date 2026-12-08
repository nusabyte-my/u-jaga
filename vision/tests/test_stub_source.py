import unittest

import _setup_path  # noqa: F401
import homography
import stub_source as ss
import tracking_utils as tu

ZONES, _META, _CFG = tu.load_site(_setup_path.SCENARIOS)


class StubSourceTests(unittest.TestCase):
    def test_sample_calibration_loads(self):
        h, hi = ss.sample_calibration()
        x, y = homography.apply(h, 640, 700)
        self.assertAlmostEqual(x, 43.0, places=5)
        self.assertAlmostEqual(y, 38.0, places=5)

    def test_deterministic(self):
        a = [(f.t, [(d.track_id, d.xyxy) for d in f.detections]) for f in ss.StubSource().frames()]
        b = [(f.t, [(d.track_id, d.xyxy) for d in f.detections]) for f in ss.StubSource().frames()]
        self.assertEqual(a, b)
        self.assertEqual(len(a), 450)

    def test_box_bottom_centre_maps_back_to_site_metres(self):
        h, hi = ss.sample_calibration()
        box = ss.site_to_box(hi, 43.0, 50.0)
        det = tu.Detection(1, box)
        x, y = tu.detection_to_site(h, det)
        self.assertAlmostEqual(x, 43.0, places=6)
        self.assertAlmostEqual(y, 50.0, places=6)

    def test_boxes_are_in_image_and_larger_when_closer(self):
        _h, hi = ss.sample_calibration()
        far = ss.site_to_box(hi, 43.0, 95.0)
        near = ss.site_to_box(hi, 43.0, 45.0)
        self.assertGreater(near[2] - near[0], far[2] - far[0])
        for b in (far, near):
            self.assertTrue(0 <= b[0] < b[2] <= 1280 and 0 <= b[1] < b[3] <= 720, b)

    def test_stalled_car_stops_in_access_zone(self):
        h, _hi = ss.sample_calibration()
        last = {}
        for f in ss.StubSource().frames():
            for d in f.detections:
                last[d.track_id] = (f.t, tu.detection_to_site(h, d))
        x, y = last[2][1]
        self.assertEqual(tu.zone_of(x, y, ZONES), "access_zone")
        self.assertAlmostEqual(y, 50.0, delta=0.6)

    def test_ground_truth_speed_and_queue(self):
        truth = list(ss.StubSource().truth())
        t, state = truth[-1]
        # car 2 (index 1) is parked, 4 cars queue behind it in queue_zone
        self.assertEqual(state[1][2], 0.0)
        zones = [tu.zone_of(x, y, ZONES) for k, (x, y, _s) in state.items()]
        self.assertEqual(zones.count("access_zone"), 1)
        self.assertEqual(zones.count("queue_zone"), 4)
        # car 1 passes at 31 km/h
        moving = [s for _t, st in truth for k, s in st.items() if k == 0]
        self.assertAlmostEqual(moving[10][2] * 3.6, 31.0, places=3)

    def test_id_switch(self):
        ids2 = []
        for f in ss.StubSource(id_switch=True).frames():
            ids2 += [(f.t, d.track_id) for d in f.detections if d.track_id in (2, 102)]
        self.assertTrue(any(i == 102 for _t, i in ids2))
        self.assertFalse(any(t >= 20.0 and i == 2 for t, i in ids2))
        # a short gap with no box for this car around the switch
        times = [t for t, _i in ids2 if 19.5 < t < 20.5]
        self.assertLess(len(times), 10)

    def test_duration_and_fps(self):
        frames = list(ss.StubSource(fps=5, duration_s=10).frames())
        self.assertEqual(len(frames), 50)
        self.assertAlmostEqual(frames[1].t, 0.2)


if __name__ == "__main__":
    unittest.main()
