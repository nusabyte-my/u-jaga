"""tools/render_video.py: a SHORT 6 s SYNTHETIC clip at small size. Determinism, truth file, calibration, frame count.

Needs ffmpeg, ffprobe, numpy and PIL; skipped cleanly without them. Nothing here says anything about real footage."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import _setup_path  # noqa: F401

try:
    import numpy as np
    from PIL import Image  # noqa: F401
except ImportError:  # pragma: no cover
    np = None

HAVE = np is not None and shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
if HAVE:
    sys.path.insert(0, os.path.join(_setup_path.REPO_DIR, "tools"))
    import render_video as rv
    import homography as hg

SIZE = (320, 180)
FPS = 10.0


def probe_stream(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate,nb_read_frames", "-of", "json", path],
                         capture_output=True, check=True, stdin=subprocess.DEVNULL).stdout
    return json.loads(out)["streams"][0]


def frame_md5(path):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "md5", "-"], capture_output=True, check=True,
                         stdin=subprocess.DEVNULL).stdout.decode()
    return out.strip()


@unittest.skipUnless(HAVE, "ffmpeg, ffprobe, numpy and PIL are required")
class TestRenderShortClip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ujaga-render-")
        cls.a = os.path.join(cls.tmp, "a.mp4")
        cls.b = os.path.join(cls.tmp, "b.mp4")
        cls.c = os.path.join(cls.tmp, "c.mp4")
        kw = dict(fps=FPS, size=SIZE, start_s=60.0, end_s=66.0, quiet=True)
        cls.info = rv.render_clip("S2", seed=3, out=cls.a, **kw)
        rv.render_clip("S2", seed=3, out=cls.b, **kw)
        rv.render_clip("S2", seed=4, out=cls.c, **kw)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_frame_count_fps_and_size(self):
        st = probe_stream(self.a)
        self.assertEqual(int(st["nb_read_frames"]), 60)
        self.assertEqual(st["r_frame_rate"], "10/1")
        self.assertEqual((st["width"], st["height"]), SIZE)

    def test_same_seed_is_deterministic(self):
        self.assertEqual(frame_md5(self.a), frame_md5(self.b))
        for suffix in (".truth.json", ".vehicles.json", ".calib.json"):
            with open(self.a + suffix, "rb") as fa, open(self.b + suffix, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), suffix)

    def test_different_seed_differs(self):
        with open(self.a + ".vehicles.json", "rb") as fa, open(self.c + ".vehicles.json", "rb") as fc:
            same_vehicles = fa.read() == fc.read()
        self.assertFalse(same_vehicles and frame_md5(self.a) == frame_md5(self.c))

    def test_truth_file(self):
        with open(self.a + ".truth.json") as fh:
            tr = json.load(fh)
        self.assertEqual(tr["scenario"], "S2_stalled_vehicle")
        self.assertEqual(tr["seed"], 3)
        self.assertEqual(tr["size"], list(SIZE))
        self.assertEqual(tr["fps"], FPS)
        self.assertIn("SYNTHETIC", tr["label"])
        self.assertIn("not YOLO", tr["label"])
        self.assertAlmostEqual(tr["duration_s"], 6.0)
        self.assertIn("expect_video", tr)
        self.assertIsNotNone(tr["stall_start_s"], "the TRUE stall start must come from the simulator, not the detector")

    def test_vehicles_file_lists_drawn_vehicles(self):
        with open(self.a + ".vehicles.json") as fh:
            v = json.load(fh)
        self.assertIn("SYNTHETIC", v["label"])
        self.assertTrue(v["frames"])
        self.assertAlmostEqual(v["frames"][0]["t"], 60.0)

    def test_calibration_matches_the_camera_homography(self):
        with open(self.a + ".calib.json") as fh:
            calib = json.load(fh)
        h, _ = hg.load_calib(calib)
        cam = rv.Camera(*SIZE)
        for x, y in [(40.0, 50.0), (43.0, 70.0), (47.0, 95.0), (38.0, 44.0)]:
            u, v, _ = cam.project_one(x, y, 0.0)
            gx, gy = hg.apply(h, u, v)
            self.assertAlmostEqual(gx, x, delta=0.15, msg=(x, y))
            self.assertAlmostEqual(gy, y, delta=0.4, msg=(x, y))
        self.assertEqual(calib["site_points"], [[38.0, 100.0], [48.0, 100.0], [48.0, 44.0], [38.0, 44.0]])

    def test_unknown_scenario_is_an_error(self):
        with self.assertRaises(SystemExit):
            rv.find_scenario("S99")


if __name__ == "__main__":
    unittest.main()
