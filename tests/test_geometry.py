import unittest

import tests.helpers as h  # noqa: F401
from ujaga import geometry as g


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.zones = h.cfg().site["zones"]

    def test_point_in_polygon_inside_outside_boundary(self):
        sq = [[0, 0], [10, 0], [10, 10], [0, 10]]
        self.assertTrue(g.point_in_polygon(5, 5, sq))
        self.assertFalse(g.point_in_polygon(11, 5, sq))
        self.assertTrue(g.point_in_polygon(10, 5, sq))   # boundary counts as inside
        self.assertTrue(g.point_in_polygon(0, 0, sq))

    def test_concave_polygon(self):
        l_shape = [[0, 0], [10, 0], [10, 4], [4, 4], [4, 10], [0, 10]]
        self.assertTrue(g.point_in_polygon(2, 8, l_shape))
        self.assertFalse(g.point_in_polygon(8, 8, l_shape))

    def test_zone_of_site(self):
        self.assertEqual(g.zone_of(self.zones, 43, 50), "access_zone")
        self.assertEqual(g.zone_of(self.zones, 43, 80), "queue_zone")
        self.assertEqual(g.zone_of(self.zones, 43, 41), "crossing_zone")
        self.assertEqual(g.zone_of(self.zones, 43, 20), "junction_box")
        self.assertIsNone(g.zone_of(self.zones, 5, 5))

    def test_shared_boundary_prefers_access_zone(self):
        self.assertEqual(g.zone_of(self.zones, 43, 56), "access_zone")

    def test_segment_crosses_polygon(self):
        poly = self.zones["access_zone"]["polygon"]
        self.assertTrue(g.segment_crosses_polygon((43, 100), (43, 24), poly))      # main edge
        self.assertFalse(g.segment_crosses_polygon((10, 60), (10, 24), poly))      # w3
        self.assertFalse(g.segment_crosses_polygon((43, 24), (43, 0), poly))       # j_out

    def test_polyline_length(self):
        self.assertAlmostEqual(g.polyline_length([(0, 0), (3, 4), (3, 10)]), 11.0)

    def test_engine_derives_zone_when_absent(self):
        eng = h.Engine(h.cfg())
        eng.ingest(h.track(1.0, 5, 43.0, 50.0, 0.0))
        eng.ingest(h.track(1.0, 6, 43.0, 80.0, 5.0))
        zones = {v["track_id"]: v["zone"] for v in eng.snapshot()["vehicles"]}
        self.assertEqual(zones, {5: "access_zone", 6: "queue_zone"})


if __name__ == "__main__":
    unittest.main()
