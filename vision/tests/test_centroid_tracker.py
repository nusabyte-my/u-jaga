"""vision/centroid_tracker.py: ids are stable, never reused and never handed to a newcomer
(docs/LOGIC_REVIEW.md 'ID stitching'). Pure Python."""
import unittest

import _setup_path  # noqa: F401
from centroid_tracker import CentroidTracker

DT = 0.125


def run(tracker, frames):
    """frames: list of point lists. Returns one {point index: id} dict per frame."""
    out = []
    for n, pts in enumerate(frames):
        out.append({i: tid for i, tid in tracker.update(n * DT, pts)})
    return out


class TestIds(unittest.TestCase):
    def test_moving_car_keeps_its_id(self):
        frames = [[(43.0, 90.0 - 1.1 * n)] for n in range(30)]
        res = run(CentroidTracker(), frames)
        ids = {r[0] for r in res if 0 in r}
        self.assertEqual(len(ids), 1)

    def test_flicker_is_not_reported(self):
        tr = CentroidTracker(confirm_hits=2)
        res = run(tr, [[(43.0, 70.0)], [], [], [], [(43.0, 40.0)], []])
        self.assertTrue(all(r == {} for r in res), "one-frame detections must not be reported")

    def test_stopped_car_missed_for_a_few_frames_gets_its_own_id_back(self):
        pt = (43.0, 70.0)
        frames = [[pt]] * 12 + [[]] * 4 + [[pt]] * 3
        res = run(CentroidTracker(), frames)
        ids = {r[0] for r in res if 0 in r}
        self.assertEqual(len(ids), 1, "a stopped car that flickers must not get a new id: %s" % ids)

    def test_newcomer_never_inherits_a_still_present_id(self):
        """Stopped car A is still there; a car B appears 1.3 m behind it. B gets a new id, A keeps its own."""
        a, b = (43.0, 70.0), (43.0, 71.3)
        frames = [[a]] * 12 + [[a, b]] * 8
        res = run(CentroidTracker(), frames)
        id_a = res[11][0]
        self.assertEqual(res[-1][0], id_a)
        self.assertNotEqual(res[-1][1], id_a)
        # and never the same id twice in one frame
        for r in res:
            self.assertEqual(len(set(r.values())), len(r))

    def test_newcomer_does_not_take_over_a_missed_stalled_car(self):
        """A is missed (occluded) while a passing car B shows up 1.5 m away: B is a new id."""
        a = (43.0, 70.0)
        frames = [[a]] * 12 + [[(44.5, 70.0)]] * 4
        res = run(CentroidTracker(), frames)
        id_a = res[11][0]
        self.assertNotEqual(res[-1].get(0), id_a)

    def test_passing_car_beside_stalled_car_keeps_both_ids(self):
        stalled = (41.0, 70.0)
        frames = []
        for n in range(40):
            frames.append([stalled, (45.0, 100.0 - 1.0 * n)])
        res = run(CentroidTracker(), frames)
        self.assertEqual(len({r[0] for r in res if 0 in r}), 1)
        self.assertEqual(len({r[1] for r in res if 1 in r}), 1)
        self.assertNotEqual(res[-1][0], res[-1][1])

    def test_ids_are_never_reused_after_a_track_dies(self):
        tr = CentroidTracker(persistence_s=0.5)
        res = run(tr, [[(43.0, 70.0)]] * 4 + [[]] * 10 + [[(43.0, 70.0)]] * 4)
        first = res[3][0]
        second = res[-1][0]
        self.assertGreater(second, first)

    def test_one_detection_never_matches_two_tracks(self):
        tr = CentroidTracker()
        res = run(tr, [[(43.0, 70.0), (43.0, 74.0)]] * 6 + [[(43.0, 72.0)]] * 2)
        last = res[-1]
        self.assertEqual(len(last), 1)

    def test_speed_is_not_hard_coded_to_stationary_for_moving_cars(self):
        tr = CentroidTracker()
        frames = [[(43.0, 90.0 - 1.0 * n)] for n in range(10)]
        run(tr, frames)
        tracks = list(tr._tracks.values())
        self.assertEqual(len(tracks), 1)
        self.assertGreater(tracks[0].speed_ms, 4.0)   # 1 m per 0.125 s = 8 m/s


if __name__ == "__main__":
    unittest.main()
