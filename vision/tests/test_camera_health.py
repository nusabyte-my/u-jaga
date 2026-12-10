import io
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

import _setup_path
from camera_health import CameraHealth
import run_video
import stub_source
from tracking_utils import Detection, FrameData


class CameraHealthTests(unittest.TestCase):
    def setUp(self):
        self.health = CameraHealth()
        self.rng = np.random.default_rng(42)

    def noise(self):
        return self.rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)

    def test_random_noise_is_ok(self):
        for ts in range(5):
            self.assertEqual(self.health.update(self.noise(), ts), "ok")

    def test_black_is_dark(self):
        frame = np.zeros((64, 64), dtype=np.uint8)
        self.assertEqual(self.health.update(frame, 0.0), "dark")

    def test_uniform_grey_is_blocked(self):
        frame = np.full((64, 64, 3), 128, dtype=np.uint8)
        self.assertEqual(self.health.update(frame, 0.0), "blocked")

    def test_repeated_noise_freezes_and_recovers(self):
        frame = self.noise()
        for step in range(20):
            self.assertEqual(self.health.update(frame, step * 0.5), "ok")
        self.assertEqual(self.health.update(frame, 10.0), "frozen")
        self.assertEqual(self.health.update(frame, 10.5), "frozen")
        self.assertEqual(self.health.last_ok_ts, 9.5)
        self.assertEqual(self.health.update(self.noise(), 11.0), "ok")
        self.assertEqual(self.health.update(frame, 11.5), "ok")

    def test_a_tiny_change_is_not_frozen(self):  # a quiet lane with a stalled car must keep its detections
        frame = self.noise()
        for step in range(30):
            nudged = frame.copy()
            nudged[0, 0, 0] = (int(nudged[0, 0, 0]) + step + 1) % 256  # pixel (0, 0) is in the 1-in-8 sample
            self.assertEqual(self.health.update(nudged, step * 0.5), "ok")

    def test_last_ok_ts_tracks_healthy_frames_only(self):
        black = np.zeros((64, 64), dtype=np.uint8)
        grey = np.full_like(black, 128)
        self.assertIsNone(self.health.last_ok_ts)
        self.health.update(black, 0.0)
        self.assertIsNone(self.health.last_ok_ts)
        self.health.update(self.noise(), 1.0)
        self.assertEqual(self.health.last_ok_ts, 1.0)
        self.health.update(grey, 2.0)
        self.assertEqual(self.health.last_ok_ts, 1.0)
        self.health.update(self.noise(), 3.0)
        self.assertEqual(self.health.last_ok_ts, 3.0)


class CameraHealthRunnerTests(unittest.TestCase):
    def test_gates_track_updates_and_ages_camera_status_until_recovery(self):
        rng = np.random.default_rng(42)
        healthy = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
        blocked = np.full_like(healthy, 128)
        images = [blocked, blocked, healthy, blocked, blocked, healthy, healthy]
        _, h_inv = stub_source.sample_calibration()
        detection = Detection(1, stub_source.site_to_box(h_inv, 43.0, 60.0))
        frames = [FrameData(i, float(i), None, image) for i, image in enumerate(images)]
        source = SimpleNamespace(fps=1.0, frames=lambda: iter(frames))
        # The tracker emits its first reading on the second observation; blind frames are never observed.
        for flags, calls, track_times, ages, messages in (
            ([], 3, [6], [0, 1000, 0, 1000, 2000, 0, 0],   # after a blind spell the car must be seen afresh
             ["blocked", "ok again", "blocked", "ok again"]),
            (["--no-camera-health"], 7, list(range(1, 7)), [0] * 7, []),
        ):
            with self.subTest(flags=flags):
                args = run_video.build_parser().parse_args([
                    "--video", "fake.mp4", "--calib", _setup_path.SAMPLE_CALIB,
                    "--no-pace", "--t0", "1000", *flags,
                ])
                events = []
                stdout = io.StringIO()
                detector = mock.Mock(return_value=[detection], spec=[])
                with (mock.patch.object(run_video.detectors, "build_real",
                                        return_value=(detector, source, None, "yolo")),
                      mock.patch.object(run_video, "EvidenceRecorder"),
                      mock.patch.object(run_video, "log") as log_mock):
                    self.assertEqual(run_video.run(args, sink=events.extend, stdout=stdout), 0)

                self.assertEqual(detector.call_count, calls)   # a blind frame never reaches the detector
                self.assertEqual([e["ts"] - 1000 for e in events if e["type"] == "track_update"],
                                 track_times)
                self.assertEqual([e["age_ms"] for e in events if e["type"] == "camera_status"], ages)
                self.assertEqual(stdout.getvalue(), "")   # --dry-run stdout stays pure JSON lines
                lines = [c.args[0] for c in log_mock.call_args_list if c.args[0].startswith("CAMERA")]
                self.assertEqual(lines, [
                    "CAMERA: blocked (lens covered or flat image); not sending detections"
                    if message == "blocked" else "CAMERA: ok again"
                    for message in messages
                ])


if __name__ == "__main__":
    unittest.main()
