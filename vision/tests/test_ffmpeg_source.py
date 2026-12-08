"""vision/ffmpeg_source.py: probe, frame times, frame stepping, single-frame extraction. Needs ffmpeg, ffprobe, numpy."""
import os
import shutil
import subprocess
import tempfile
import unittest

import _setup_path  # noqa: F401

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

HAVE = np is not None and shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
if HAVE:
    import ffmpeg_source as fs

W, H = 64, 48


def make_clip(path, n, fps, w=W, h=H):
    """Frame i is a flat grey of value 20 + 4*i, so a decoded frame tells which source frame it was."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (w, h),
           "-r", str(fps), "-i", "-", "-an", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", path]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n):
        p.stdin.write(np.full((h, w, 3), 20 + 4 * i, dtype=np.uint8).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg could not write the test clip")


@unittest.skipUnless(HAVE, "ffmpeg, ffprobe and numpy are required")
class TestFfmpegSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ujaga-ffsrc-")
        cls.clip = os.path.join(cls.tmp, "c.mp4")
        make_clip(cls.clip, 40, 20)          # 2.0 s at 20 fps

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_probe(self):
        info = fs.probe(self.clip)
        self.assertEqual((info["width"], info["height"]), (W, H))
        self.assertAlmostEqual(info["fps"], 20.0, places=2)
        self.assertEqual(info["frames"], 40)
        self.assertAlmostEqual(info["duration_s"], 2.0, places=1)
        self.assertFalse(info["vfr_suspect"])

    def test_probe_unreadable_file_is_a_plain_error(self):
        bad = os.path.join(self.tmp, "bad.mp4")
        with open(bad, "wb") as fh:
            fh.write(b"not a video at all")
        with self.assertRaises(RuntimeError):
            fs.probe(bad)

    def test_every_frame_with_correct_times(self):
        src = fs.FfmpegSource(self.clip, fps=20)
        frames = list(src.frames())
        self.assertEqual(len(frames), 40)
        self.assertEqual(src.step, 1)
        for i, f in enumerate(frames):
            self.assertAlmostEqual(f.t, i / 20.0, places=6)
            self.assertEqual(f.image.shape, (H, W, 3))
            self.assertEqual(f.image.dtype, np.uint8)
            self.assertAlmostEqual(float(f.image.mean()), 20 + 4 * i, delta=4)

    def test_step_keeps_the_right_frames_and_times(self):
        src = fs.FfmpegSource(self.clip, fps=10)       # every 2nd frame
        frames = list(src.frames())
        self.assertEqual(src.step, 2)
        self.assertAlmostEqual(src.fps, 10.0)
        self.assertEqual(len(frames), 20)
        for k, f in enumerate(frames):
            self.assertAlmostEqual(f.t, 2 * k / 20.0, places=6)
            self.assertAlmostEqual(float(f.image.mean()), 20 + 4 * (2 * k), delta=4)

    def test_max_seconds_stops_early(self):
        frames = list(fs.FfmpegSource(self.clip, fps=20, max_seconds=0.5).frames())
        self.assertTrue(10 <= len(frames) <= 11, len(frames))
        self.assertLessEqual(frames[-1].t, 0.5 + 1e-9)

    def test_start_offset_times(self):
        frames = list(fs.FfmpegSource(self.clip, fps=20, start_s=1.0).frames())
        self.assertGreaterEqual(len(frames), 19)
        self.assertAlmostEqual(frames[0].t, 1.0, places=6)
        self.assertAlmostEqual(float(frames[0].image.mean()), 20 + 4 * 20, delta=5)

    def test_extract_frame_writes_a_jpeg(self):
        out = os.path.join(self.tmp, "f.jpg")
        fs.extract_frame(self.clip, out, at_s=1.0)
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(2), b"\xff\xd8")

    def test_extract_frame_on_garbage_raises(self):
        bad = os.path.join(self.tmp, "bad2.mp4")
        with open(bad, "wb") as fh:
            fh.write(b"\x00" * 100)
        with self.assertRaises(RuntimeError):
            fs.extract_frame(bad, os.path.join(self.tmp, "x.jpg"), 0.0)

    def test_available_reports_the_real_state(self):
        self.assertTrue(fs.available())


if __name__ == "__main__":
    unittest.main()
