import unittest

import _setup_path  # noqa: F401
import homography as hg


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


class SolveTests(unittest.TestCase):
    def test_known_system(self):
        x = hg.solve_linear([[2, 1, -1], [-3, -1, 2], [-2, 1, 2]], [8, -11, -3])
        for got, want in zip(x, [2, 3, -1]):
            self.assertAlmostEqual(got, want, places=9)

    def test_needs_pivoting(self):
        x = hg.solve_linear([[0, 1], [1, 0]], [3, 4])
        self.assertEqual([round(v, 9) for v in x], [4.0, 3.0])

    def test_singular(self):
        with self.assertRaises(ValueError):
            hg.solve_linear([[1, 2], [2, 4]], [1, 2])


class HomographyTests(unittest.TestCase):
    SQUARE = [(0, 0), (1, 0), (1, 1), (0, 1)]

    def test_identity(self):
        h = hg.compute_homography(self.SQUARE, self.SQUARE)
        for p in [(0.3, 0.7), (5, -2)]:
            x, y = hg.apply(h, *p)
            self.assertAlmostEqual(x, p[0], places=9)
            self.assertAlmostEqual(y, p[1], places=9)

    def test_scale_and_translate(self):
        dst = [(10, 20), (30, 20), (30, 60), (10, 60)]
        h = hg.compute_homography(self.SQUARE, dst)
        x, y = hg.apply(h, 0.5, 0.5)
        self.assertAlmostEqual(x, 20.0, places=9)
        self.assertAlmostEqual(y, 40.0, places=9)
        # affine: a point outside the square follows the same map
        x, y = hg.apply(h, 2, 1.5)
        self.assertAlmostEqual(x, 50.0, places=9)
        self.assertAlmostEqual(y, 80.0, places=9)

    def test_recovers_a_known_perspective_matrix(self):
        truth = [[1.2, 0.1, 5.0], [0.05, 0.9, -3.0], [0.001, 0.002, 1.0]]
        src = [(0, 0), (100, 0), (100, 80), (0, 80)]
        dst = [hg.apply(truth, *p) for p in src]
        h = hg.compute_homography(src, dst)
        for r in range(3):
            for c in range(3):
                self.assertAlmostEqual(h[r][c], truth[r][c], places=7)
        # a point that was not used to fit
        a = hg.apply(truth, 37.0, 21.0)
        b = hg.apply(h, 37.0, 21.0)
        self.assertAlmostEqual(a[0], b[0], places=7)
        self.assertAlmostEqual(a[1], b[1], places=7)

    def test_four_points_map_exactly(self):
        src = [(595, 160), (685, 160), (1090, 700), (190, 700)]
        dst = [(38, 100), (48, 100), (48, 38), (38, 38)]
        h = hg.compute_homography(src, dst)
        for s, d in zip(src, dst):
            x, y = hg.apply(h, *s)
            self.assertAlmostEqual(x, d[0], places=6)
            self.assertAlmostEqual(y, d[1], places=6)

    def test_inverse_round_trip(self):
        h, hi = hg.load_calib({"image_points": [[595, 160], [685, 160], [1090, 700], [190, 700]],
                               "site_points": [[38, 100], [48, 100], [48, 38], [38, 38]]})
        prod = mat_mul(h, hi)  # identity up to an overall scale
        k = prod[0][0]
        for r in range(3):
            for c in range(3):
                self.assertAlmostEqual(prod[r][c] / k, 1.0 if r == c else 0.0, places=6)
        x, y = hg.apply(h, 640, 400)
        u, v = hg.apply(hi, x, y)
        self.assertAlmostEqual(u, 640, places=5)
        self.assertAlmostEqual(v, 400, places=5)

    def test_collinear_rejected(self):
        with self.assertRaisesRegex(ValueError, "collinear"):
            hg.compute_homography([(0, 0), (1, 1), (2, 2), (5, 0)], self.SQUARE)
        with self.assertRaisesRegex(ValueError, "collinear"):
            hg.validate_points([(0, 0), (1, 0), (2, 0), (3, 0)])

    def test_crossed_order_rejected(self):
        with self.assertRaisesRegex(ValueError, "convex"):
            hg.validate_points([(0, 0), (1, 1), (1, 0), (0, 1)])

    def test_wrong_count_and_duplicates(self):
        with self.assertRaises(ValueError):
            hg.validate_points([(0, 0), (1, 0), (1, 1)])
        with self.assertRaisesRegex(ValueError, "identical"):
            hg.validate_points([(0, 0), (0, 0), (1, 1), (0, 1)])

    def test_horizon_raises(self):
        h = [[1, 0, 0], [0, 1, 0], [0, 1, 0]]  # W = y
        with self.assertRaises(ValueError):
            hg.apply(h, 3, 0)

    def test_load_calib_missing_key(self):
        with self.assertRaises(ValueError):
            hg.load_calib({"image_points": []})


if __name__ == "__main__":
    unittest.main()
