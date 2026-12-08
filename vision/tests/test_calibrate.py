import json
import os
import tempfile
import unittest

import _setup_path  # noqa: F401
import calibrate
import homography


class CalibrateTests(unittest.TestCase):
    def test_parse_points(self):
        self.assertEqual(calibrate.parse_points("1,2; 3,4;5,6;7.5,8"), [(1, 2), (3, 4), (5, 6), (7.5, 8)])
        with self.assertRaises(ValueError):
            calibrate.parse_points("1,2;3,4;5,6")
        with self.assertRaises(ValueError):
            calibrate.parse_points("1,2;3,4;5,6;a,b")
        with self.assertRaises(ValueError):
            calibrate.parse_points("1,2,3;3,4;5,6;7,8")

    def test_no_gui_writes_valid_calib(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "calib.json")
            rc = calibrate.main(["--no-gui", "--out", out,
                                 "--image-points", "595,160;685,160;1090,700;190,700",
                                 "--site-points", "38,100;48,100;48,38;38,38"])
            self.assertEqual(rc, 0)
            with open(out) as fh:
                data = json.load(fh)
            self.assertEqual(set(data), {"image_points", "site_points"})
            self.assertEqual(len(data["image_points"]), 4)
            h, _hi = homography.load_calib(data)
            x, y = homography.apply(h, 190, 700)
            self.assertAlmostEqual(x, 38, places=5)
            self.assertAlmostEqual(y, 38, places=5)

    def test_collinear_points_rejected_and_nothing_written(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "calib.json")
            rc = calibrate.main(["--no-gui", "--out", out,
                                 "--image-points", "0,0;1,1;2,2;3,3",
                                 "--site-points", "38,100;48,100;48,38;38,38"])
            self.assertEqual(rc, 2)
            self.assertFalse(os.path.exists(out))

    def test_no_gui_needs_both_point_sets(self):
        self.assertEqual(calibrate.main(["--no-gui", "--out", "/tmp/never.json", "--image-points", "0,0;1,0;1,1;0,1"]), 2)

    def test_sample_calib_is_valid(self):
        with open(_setup_path.SAMPLE_CALIB) as fh:
            data = json.load(fh)
        self.assertEqual(calibrate.build_calib(data["image_points"], data["site_points"]), data)


if __name__ == "__main__":
    unittest.main()
