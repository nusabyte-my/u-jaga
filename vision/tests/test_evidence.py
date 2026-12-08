import os
import tempfile
import unittest

import _setup_path  # noqa: F401
import evidence as ev
import homography


class FakeBackend:
    def __init__(self):
        self.snapshots = []
        self.clips = []

    def write_snapshot(self, path, frame, ann):
        self.snapshots.append((path, frame, ann))
        with open(path, "wb") as fh:
            fh.write(b"jpg")
        return True

    def write_clip(self, path, frames, fps, ann):
        self.clips.append((path, list(frames), fps))
        with open(path, "wb") as fh:
            fh.write(b"mp4")
        return True


class RingBufferTests(unittest.TestCase):
    def test_keeps_only_recent(self):
        rb = ev.RingBuffer(3.0)
        for i in range(100):
            rb.add(i / 10, f"f{i}")
        self.assertEqual(len(rb), 31)  # frames 6.9 .. 9.9 s inclusive at 10 fps
        self.assertEqual(rb.window(0, 100)[0][1], "f69")
        self.assertEqual(rb.window(9.5, 9.9)[0][1], "f95")

    def test_window_bounds(self):
        rb = ev.RingBuffer(10)
        for i in range(10):
            rb.add(float(i), i)
        self.assertEqual([f for _t, f in rb.window(2, 4)], [2, 3, 4])


class RecorderTests(unittest.TestCase):
    def test_snapshot_uri_and_clip_has_pre_and_post_roll(self):
        with tempfile.TemporaryDirectory() as d:
            be = FakeBackend()
            rec = ev.EvidenceRecorder(os.path.join(d, "evidence"), fps=10, pre_s=3, post_s=3, backend=be)
            info = None
            finished = []
            for i in range(200):  # 20 s at 10 fps
                ts = 1000.0 + i / 10
                finished += rec.add_frame(ts, f"frame{i}")
                if i == 100:
                    info = rec.trigger(ts, f"frame{i}", {"zones": {}}, tag="access_zone-2")
            self.assertTrue(info["uri"].startswith("/evidence/access_zone-2-"))
            self.assertTrue(info["uri"].endswith(".jpg"))
            self.assertTrue(os.path.exists(info["snapshot_path"]))
            self.assertEqual(len(be.clips), 1)
            self.assertEqual(finished, [info["clip_path"]])
            frames = be.clips[0][1]
            self.assertEqual(frames[0], "frame70")       # 3 s before the trigger frame
            self.assertEqual(frames[30], "frame100")
            self.assertEqual(frames[-1], "frame130")     # 3 s after
            self.assertEqual(len(frames), 61)
            self.assertTrue(rec.saved[0]["clip_ok"])
            self.assertTrue(os.path.exists(info["clip_path"]))

    def test_flush_writes_short_clip_at_end_of_video(self):
        with tempfile.TemporaryDirectory() as d:
            be = FakeBackend()
            rec = ev.EvidenceRecorder(d, fps=10, backend=be)
            for i in range(10):
                rec.add_frame(i / 10, i)
            rec.trigger(0.9, 9, {})
            self.assertEqual(be.clips, [])
            rec.flush()
            self.assertEqual(len(be.clips), 1)
            self.assertEqual(be.clips[0][1][-1], 9)

    def test_two_triggers_get_distinct_names(self):
        with tempfile.TemporaryDirectory() as d:
            rec = ev.EvidenceRecorder(d, backend=FakeBackend())
            rec.add_frame(1.0, "a")
            a = rec.trigger(1.0, "a", {})
            b = rec.trigger(1.0, "a", {})
            self.assertNotEqual(a["uri"], b["uri"])

    def test_safe_name(self):
        self.assertEqual(ev.safe_name("../etc/pass wd"), "etc-pass-wd")
        self.assertEqual(ev.safe_name("///"), "evidence")


class AnnotationTests(unittest.TestCase):
    def test_zone_polygons_projected_to_pixels(self):
        h, hi = homography.load_calib({"image_points": [[595, 160], [685, 160], [1090, 700], [190, 700]],
                                       "site_points": [[38, 100], [48, 100], [48, 38], [38, 38]]})
        zones = {"queue_zone": [(38, 56), (48, 56), (48, 100), (38, 100)]}
        ann = ev.build_annotations(zones, hi, (1, 2, 3, 4), "id 2", "STAGED")
        px = ann["zones"]["queue_zone"]
        self.assertAlmostEqual(px[2][0], 685, places=3)  # (48,100) is the far-right calibration point
        self.assertAlmostEqual(px[2][1], 160, places=3)
        self.assertEqual(ann["box"], [1, 2, 3, 4])
        self.assertEqual(ann["footage_label"], "STAGED")


if __name__ == "__main__":
    unittest.main()
