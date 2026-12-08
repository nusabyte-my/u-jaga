"""vision/blob_detector.py: classical background subtraction on a fixed camera. NOT YOLO.

Frames are drawn here with numpy, in site metres through a calibration of the same kind the renderer writes.
Skipped when numpy is missing.
"""
import unittest

import _setup_path  # noqa: F401

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

if np is not None:
    import blob_detector as bd
    import homography as hg

W, H = 960, 540
# the calibration of footage/synthetic/S2.mp4.calib.json: image (near-left, near-right, far-right, far-left) -> site
IMG = [[387.76, 481.79], [572.24, 481.79], [521.75, 132.05], [438.25, 132.05]]
SITE = [[38.0, 100.0], [48.0, 100.0], [48.0, 44.0], [38.0, 44.0]]


@unittest.skipIf(np is None, "numpy is not installed")
class BlobBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = hg.compute_homography(IMG, SITE)
        cls.hi = hg.inverse(cls.h)
        cls.ground = bd.Ground(cls.h, cls.hi)

    def background(self, seed=1):
        rng = np.random.default_rng(seed)
        img = np.full((H, W, 3), 96.0, dtype=np.float32)
        img += rng.normal(0, 1.5, img.shape).astype(np.float32)
        return np.clip(img, 0, 255).astype(np.uint8)

    def detector(self, bg=None, **kw):
        bg = self.background() if bg is None else bg
        frames = [bg, bg, bg]
        back = bd.BlobDetector.background_from_frames(frames, downscale=2)
        return bd.BlobDetector(self.h, self.hi, back, downscale=2, **kw), bg

    def draw_box(self, img, x_m, y_m, w_m=1.9, l_m=4.4, color=(190, 40, 40)):
        """Paint a ground rectangle (centre x_m, y_m) as the axis-aligned pixel box of its four corners."""
        pts = [self.ground.to_pixel(x_m + dx, y_m + dy) for dx in (-w_m / 2, w_m / 2) for dy in (-l_m / 2, l_m / 2)]
        u0, u1 = min(p[0] for p in pts), max(p[0] for p in pts)
        v0, v1 = min(p[1] for p in pts), max(p[1] for p in pts)
        out = img.copy()
        out[int(v0):int(v1) + 1, int(u0):int(u1) + 1] = color
        return out


class TestLabelling(BlobBase):
    def test_two_separate_blobs_and_diagonal_join(self):
        m = np.zeros((20, 30), dtype=bool)
        m[2:6, 2:6] = True
        m[10:14, 20:25] = True
        labels, n = bd.label_components(m)
        self.assertEqual(n, 2)
        self.assertEqual(len(set(labels[m].tolist())), 2)
        d = np.zeros((6, 6), dtype=bool)
        d[1, 1] = d[2, 2] = d[3, 3] = True        # 8-connected diagonal
        self.assertEqual(bd.label_components(d)[1], 1)

    def test_empty_mask(self):
        labels, n = bd.label_components(np.zeros((8, 8), dtype=bool))
        self.assertEqual(n, 0)
        self.assertFalse(labels.any())


class TestDetect(BlobBase):
    def test_background_needs_three_frames(self):
        bg = self.background()
        with self.assertRaises(ValueError):
            bd.BlobDetector.background_from_frames([bg, bg])

    def test_empty_road_gives_nothing(self):
        det, bg = self.detector()
        self.assertEqual(det.detect(bg), [])

    def test_frame_size_mismatch_is_an_error(self):
        det, _ = self.detector()
        with self.assertRaises(ValueError):
            det.detect(np.zeros((100, 100, 3), dtype=np.uint8))

    def test_car_is_detected_at_its_position(self):
        det, bg = self.detector()
        boxes = det.detect(self.draw_box(bg, 43.0, 70.0))
        self.assertEqual(len(boxes), 1)
        b = boxes[0]
        # the position is the vehicle centre in metres within about 2 m (the footprint model is approximate)
        self.assertLess(abs(b.x_m - 43.0), 1.0)
        self.assertLess(abs(b.y_m - 70.0), 2.5)
        self.assertGreater(b.width_m, 1.2)

    def test_pedestrian_and_speckle_rejected_by_size_in_metres(self):
        det, bg = self.detector()
        ped = self.draw_box(bg, 43.0, 70.0, w_m=0.5, l_m=0.5, color=(30, 30, 200))
        self.assertEqual(det.detect(ped), [], "a 0.5 m x 0.5 m person must not be a vehicle")
        noisy = bg.copy()
        rng = np.random.default_rng(5)
        for _ in range(60):
            v, u = int(rng.integers(100, 500)), int(rng.integers(50, 900))
            noisy[v, u] = (255, 255, 255)
        self.assertEqual(det.detect(noisy), [], "single hot pixels must not become vehicles")

    def test_global_exposure_change_is_not_foreground(self):
        det, bg = self.detector()
        bright = np.clip(bg.astype(np.float32) * 1.12, 0, 255).astype(np.uint8)
        self.assertEqual(det.detect(bright), [])

    def test_stopped_car_stays_detected(self):
        """The background model must not absorb a car that stops after the learning window."""
        det, bg = self.detector()
        frame = self.draw_box(bg, 43.0, 70.0)
        for i in range(250):                       # about 30 s at 8 fps
            boxes = det.detect(frame)
        self.assertEqual(len(boxes), 1)
        self.assertLess(abs(boxes[0].y_m - 70.0), 2.5)

    def test_two_cars_a_lane_apart_are_two_boxes(self):
        det, bg = self.detector()
        img = self.draw_box(self.draw_box(bg, 41.0, 60.0), 45.5, 80.0)
        self.assertEqual(len(det.detect(img)), 2)

    def test_car_already_in_background_is_invisible(self):
        """Documented limit: a vehicle standing in the learning window becomes background."""
        bg = self.background()
        parked = self.draw_box(bg, 43.0, 70.0)
        det, _ = self.detector(bg=parked)
        self.assertEqual(det.detect(parked), [])


class TestTracker(BlobBase):
    def test_tracker_gives_stable_id_and_bottom_centre_is_the_footprint(self):
        det, bg = self.detector()
        tr = bd.BlobTracker(det)
        ids = []
        for i in range(8):
            dets = tr(self.draw_box(bg, 43.0, 90.0 - 1.0 * i), 0.1 * i)
            if dets:
                ids.append(dets[0].track_id)
        self.assertTrue(ids)
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(dets[0].label, "car")
        site = self.ground.to_site(*dets[0].bottom_centre())
        self.assertAlmostEqual(site[0], 43.0, delta=1.0)


if __name__ == "__main__":
    unittest.main()
