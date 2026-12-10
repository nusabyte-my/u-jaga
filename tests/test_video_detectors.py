"""Detector choice for uploaded video: capabilities, `detector` validation, the job message, and extract_frame
through ffmpeg when OpenCV is absent. The blob detector is CLASSICAL background subtraction, not YOLO.

Children are fake scripts or `run_video.py` itself on a tiny SYNTHETIC clip; cv2 and ultralytics are never needed.
Pieces that need ffmpeg, numpy or PIL skip cleanly without them.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import tests.helpers as h
from ujaga import videojobs
from ujaga.videojobs import VideoError
from tests.test_video import Rig, analyze_body, load_by_path

ROOT = h.ROOT
VISION = os.path.join(ROOT, "vision")
HAVE_FF = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAVE_NUMPY = importlib.util.find_spec("numpy") is not None
HAVE_PIL = importlib.util.find_spec("PIL") is not None
CV2_PRESENT = importlib.util.find_spec("cv2") is not None

FAKE_EXTRACT = (
    "import json, sys\n"
    "a = sys.argv[1:]\n"
    "if '--info' in a:\n"
    "    print(json.dumps({'width': 640, 'height': 480, 'fps': 25.0, 'duration_s': 4.0}))\n"
    "else:\n"
    "    open(a[a.index('--out') + 1], 'wb').write(b'\\xff\\xd8fake\\xff\\xd9')\n")
FAKE_RUN = "import sys\nsys.stderr.write('fake run_video ' + ' '.join(sys.argv[1:]) + '\\n')\n"


@contextlib.contextmanager
def installed(cv2=False, ultralytics=False, blob=False):
    mods = {"cv2": cv2, "ultralytics": ultralytics}
    with mock.patch.object(videojobs.VideoManager, "_have", staticmethod(lambda m: mods.get(m, False))), \
            mock.patch.object(videojobs.VideoManager, "_blob_ready", lambda self: blob):
        yield


class CapabilitiesTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.addCleanup(self.rig.close)

    def caps(self, **kw):
        with installed(**kw):
            return self.rig.get("/api/video/capabilities")[1]

    @staticmethod
    def ready(caps):
        return {d["id"]: d["ready"] for d in caps["detectors"]}

    def test_reports_both_detectors(self):
        c = self.caps()
        self.assertEqual([d["id"] for d in c["detectors"]], ["yolo", "blob"])
        self.assertEqual(self.ready(c), {"yolo": False, "blob": False})
        self.assertFalse(c["ready"])

    def test_blob_alone_makes_the_server_ready(self):
        c = self.caps(blob=True)
        self.assertEqual(self.ready(c), {"yolo": False, "blob": True})
        self.assertTrue(c["ready"])
        self.assertFalse(c["cv2"])           # the existing keys are unchanged
        self.assertEqual(c["install_hint"], "pip install ultralytics opencv-python")

    def test_yolo_needs_both_packages(self):
        self.assertEqual(self.ready(self.caps(cv2=True)), {"yolo": False, "blob": False})
        self.assertEqual(self.ready(self.caps(cv2=True, ultralytics=True)), {"yolo": True, "blob": False})

    @unittest.skipUnless(HAVE_FF and HAVE_NUMPY, "ffmpeg and numpy are required")
    def test_real_machine_reports_blob_ready(self):
        c = self.rig.get("/api/video/capabilities")[1]
        self.assertTrue(self.ready(c)["blob"])


class ValidationTests(unittest.TestCase):
    def test_default_is_auto_and_choices_are_accepted(self):
        self.assertEqual(videojobs.validate_analyze(analyze_body(), 1280, 720)["detector"], "auto")
        for d in ("auto", "yolo", "blob"):
            self.assertEqual(videojobs.validate_analyze(analyze_body(detector=d), 1280, 720)["detector"], d)

    def test_bad_detector_is_400(self):
        for bad in ("opencv", "YOLO", "", None, 3, ["blob"], True):
            with self.assertRaises(VideoError) as cm:
                videojobs.validate_analyze(analyze_body(detector=bad), 1280, 720)
            self.assertEqual(cm.exception.status, 400, bad)
            self.assertIn("detector", cm.exception.message)


class AnalyzeDetectorTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.addCleanup(self.rig.close)
        ex = os.path.join(self.rig.tmp, "fake_extract.py")
        run = os.path.join(self.rig.tmp, "fake_run.py")
        for p, body in ((ex, FAKE_EXTRACT), (run, FAKE_RUN)):
            with open(p, "w") as fh:
                fh.write(body)
        self.rig.mgr.extract_script = ex
        self.rig.mgr.run_script = run
        self.vid = self.rig.upload_ok()
        self.points = [[10, 400], [600, 400], [450, 100], [160, 100]]
        self.calls = []

    def analyze(self, **over):
        real = videojobs.subprocess.Popen

        def spy(argv, **kw):
            if "fake_run.py" in " ".join(map(str, argv)):
                self.calls.append(list(argv))
            return real(argv, **kw)

        with mock.patch.object(videojobs.subprocess, "Popen", side_effect=spy):
            return self.rig.post("/api/video/%s/analyze" % self.vid, analyze_body(image_points=self.points, **over))

    def finish(self):
        return self.rig.wait_for(lambda: self.rig.job() if self.rig.job()["status"] != "running" else None, timeout=20)

    def test_blob_message_says_classical_not_yolo(self):
        with installed(blob=True):
            st, body, _ = self.analyze(detector="blob")
            self.assertEqual(st, 200, body)
            self.assertEqual(body["job"]["detector"], "blob")
            self.assertIn("blob", body["job"]["message"])
            self.assertIn("classical", body["job"]["message"])
            self.assertIn("NOT YOLO", body["job"]["message"])
            job = self.finish()
        argv = self.calls[0]
        self.assertEqual(argv[argv.index("--detector") + 1], "blob")
        self.assertEqual(job["status"], "done")
        self.assertIn("classical", job["message"])
        self.assertIn("not YOLO", job["message"])

    def test_auto_picks_blob_when_yolo_is_missing_for_synthetic_clips(self):
        with installed(blob=True):
            st, body, _ = self.analyze(label="SYNTHETIC")
            self.assertEqual(st, 200, body)
            self.assertEqual(body["job"]["detector"], "blob")
            self.assertEqual(body["job"]["label"], "SYNTHETIC")
            self.finish()
        argv = self.calls[0]
        self.assertEqual(argv[argv.index("--detector") + 1], "blob")
        self.assertEqual(argv[argv.index("--footage-label") + 1], "SYNTHETIC")

    def test_auto_never_runs_the_blob_detector_on_real_or_staged_footage(self):
        """The blob thresholds were set on our own renders; on real video it must be an explicit choice."""
        for label in ("REAL", "STAGED"):
            with installed(blob=True):
                st, body, _ = self.analyze(label=label)
            self.assertEqual(st, 409, (label, body))
            self.assertIn("needs YOLO", body["error"])
            self.assertIn("unvalidated", body["error"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rig.job()["status"], "idle")

    def test_explicit_blob_is_still_allowed_on_staged_footage(self):
        with installed(blob=True):
            st, body, _ = self.analyze(label="STAGED", detector="blob")
            self.assertEqual(st, 200, body)
            self.assertEqual(body["job"]["detector"], "blob")
            self.assertIn("NOT YOLO", body["job"]["message"])
            self.finish()
        self.assertEqual(self.calls[0][self.calls[0].index("--footage-label") + 1], "STAGED")

    def test_auto_prefers_yolo_when_both_packages_exist(self):
        with installed(cv2=True, ultralytics=True, blob=True):
            st, body, _ = self.analyze(detector="auto")
            self.assertEqual(st, 200, body)
            self.assertEqual(body["job"]["detector"], "yolo")
            self.assertNotIn("classical", body["job"]["message"])
            self.finish()
        argv = self.calls[0]
        self.assertEqual(argv[argv.index("--detector") + 1], "yolo")

    def test_explicit_yolo_without_packages_is_409_and_does_not_fall_back(self):
        with installed(blob=True):
            st, body, _ = self.analyze(detector="yolo")
        self.assertEqual(st, 409)
        self.assertIn("install ultralytics and opencv-python", body["error"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rig.job()["status"], "idle")

    def test_explicit_blob_without_ffmpeg_is_409_with_hint(self):
        with installed(cv2=True, ultralytics=True, blob=False):
            st, body, _ = self.analyze(detector="blob")
        self.assertEqual(st, 409)
        self.assertIn("ffmpeg", body["error"])
        self.assertEqual(self.calls, [])

    def test_nothing_installed_is_409(self):
        with installed():
            st, body, _ = self.analyze()
        self.assertEqual(st, 409)
        self.assertIn("not ready", body["error"])

    def test_bad_detector_value_is_400_over_http(self):
        with installed(blob=True):
            st, body, _ = self.analyze(detector="opencv")
        self.assertEqual(st, 400)
        self.assertIn("detector", body["error"])


@unittest.skipUnless(HAVE_FF and HAVE_NUMPY and HAVE_PIL, "ffmpeg, numpy and PIL are required")
class ExtractFrameWithoutCv2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ujaga-vd-")
        cls.clip = os.path.join(cls.tmp, "c.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                        "-pix_fmt", "yuv420p", cls.clip], check=True, stdin=subprocess.DEVNULL)
        cls.ef = load_by_path("t_extract_frame_vd", "vision/extract_frame.py")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(self.ef, "load_cv2", lambda: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.ef.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_info_through_ffprobe(self):
        code, out, _ = self.run_main("--video", self.clip, "--info")
        self.assertEqual(code, 0)
        info = json.loads(out)
        self.assertEqual((info["width"], info["height"]), (160, 120))
        self.assertAlmostEqual(info["fps"], 10.0, places=1)
        self.assertAlmostEqual(info["duration_s"], 3.0, places=0)

    def test_frame_through_ffmpeg(self):
        out_path = os.path.join(self.tmp, "f.jpg")
        code, _, _ = self.run_main("--video", self.clip, "--out", out_path)
        self.assertEqual(code, 0)
        with open(out_path, "rb") as fh:
            self.assertEqual(fh.read(2), b"\xff\xd8")

    def test_unreadable_video_is_exit_1_not_2(self):
        bad = os.path.join(self.tmp, "bad.mp4")
        with open(bad, "wb") as fh:
            fh.write(b"\x00" * 64)
        code, _, err = self.run_main("--video", bad, "--info")
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())

    def test_neither_cv2_nor_ffmpeg_is_exit_2_with_both_hints(self):
        err = io.StringIO()
        with mock.patch.object(self.ef, "load_cv2", lambda: None), \
                mock.patch.object(self.ef.shutil, "which", lambda _n: None), contextlib.redirect_stderr(err):
            self.assertEqual(self.ef.main(["--video", self.clip, "--info"]), 2)
        self.assertIn("pip install opencv-python", err.getvalue())
        self.assertIn("ffmpeg", err.getvalue())


class DetectorSelectionTests(unittest.TestCase):
    """vision/detectors.py and vision/run_video.py: auto, yolo and blob."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, VISION)
        import detectors
        cls.det = detectors

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(VISION)

    def test_auto_prefers_yolo_then_blob_then_nothing(self):
        d = self.det
        with mock.patch.object(d, "yolo_ready", lambda: True), mock.patch.object(d, "blob_ready", lambda: True):
            self.assertEqual(d.choose_detector("auto"), "yolo")
        with mock.patch.object(d, "yolo_ready", lambda: False), mock.patch.object(d, "blob_ready", lambda: True):
            self.assertEqual(d.choose_detector("auto"), "blob")
        with mock.patch.object(d, "yolo_ready", lambda: False), mock.patch.object(d, "blob_ready", lambda: False), \
                mock.patch.object(d, "_have", lambda m: False):  # missing_for asks _have, so make the gap real
            self.assertIsNone(d.choose_detector("auto"))
            self.assertTrue(d.missing_for("auto"))

    def test_explicit_choice_is_never_swapped(self):
        d = self.det
        with mock.patch.object(d, "yolo_ready", lambda: False), mock.patch.object(d, "blob_ready", lambda: True), \
                mock.patch.object(d, "_have", lambda m: m != "ultralytics"):
            self.assertEqual(d.choose_detector("yolo"), "yolo")
            self.assertTrue(d.missing_for("yolo") or d.yolo_ready())

    def test_reader_choice(self):
        d = self.det
        self.assertEqual(d.choose_reader("ffmpeg", "yolo"), "ffmpeg")
        self.assertEqual(d.choose_reader("cv2", "blob"), "cv2")
        with mock.patch.object(d, "_have", lambda m: m == "cv2"):
            self.assertEqual(d.choose_reader("auto", "yolo"), "cv2")
            self.assertEqual(d.choose_reader("auto", "blob"), "ffmpeg")
        with mock.patch.object(d, "_have", lambda m: False):
            self.assertEqual(d.choose_reader("auto", "yolo"), "ffmpeg")

    @unittest.skipIf(CV2_PRESENT, "needs a sandbox without OpenCV")
    def test_run_video_yolo_without_cv2_exits_2_with_the_install_hint(self):
        cp = subprocess.run([sys.executable, os.path.join(VISION, "run_video.py"), "--video", "x.mp4", "--calib",
                             os.path.join(VISION, "sample_calib.json"), "--detector", "yolo", "--dry-run"],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("pip install ultralytics opencv-python", cp.stderr)
        self.assertNotIn("DETECTOR: blob", cp.stderr, "an explicit --detector yolo must not fall back to blob")

    def test_run_video_auto_with_nothing_installed_exits_2(self):
        sys.path.insert(0, VISION)
        try:
            import run_video
            err = io.StringIO()
            with mock.patch.object(run_video.detectors, "missing_for", lambda *a: ["cv2", "numpy"]), \
                    contextlib.redirect_stderr(err):
                code = run_video.main(["--video", "x.mp4", "--calib", os.path.join(VISION, "sample_calib.json")])
        finally:
            sys.path.remove(VISION)
        self.assertEqual(code, 2)
        self.assertIn("pip install ultralytics opencv-python", err.getvalue())


@unittest.skipUnless(HAVE_FF and HAVE_NUMPY and HAVE_PIL, "ffmpeg, numpy and PIL are required")
class BlobRunVideoTests(unittest.TestCase):
    """The real vision/run_video.py on a 40 s SYNTHETIC clip: banner, events, and the 'auto' fallback notice."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import render_video
        cls.tmp = tempfile.mkdtemp(prefix="ujaga-vd-run-")
        cls.clip = os.path.join(cls.tmp, "s.mp4")
        render_video.render_clip("S2", seed=1, out=cls.clip, fps=10.0, size=(480, 270), start_s=0.0, end_s=40.0,
                                 quiet=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        sys.path.remove(os.path.join(ROOT, "tools"))

    def run_video(self, *extra, label="SYNTHETIC"):
        argv = [sys.executable, os.path.join(VISION, "run_video.py"), "--video", self.clip, "--calib",
                self.clip + ".calib.json", "--dry-run", "--no-pace", "--fps", "5", "--max-seconds", "40",
                "--evidence-dir", os.path.join(self.tmp, "ev"), "--footage-label", label] + list(extra)
        return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=240)

    def test_blob_banner_and_events(self):
        cp = self.run_video("--detector", "blob")
        self.assertEqual(cp.returncode, 0, cp.stderr[-600:])
        self.assertIn("DETECTOR: blob (classical background subtraction, NOT YOLO, synthetic video)", cp.stderr)
        self.assertIn("not real footage", cp.stderr)
        kinds = {json.loads(l).get("type") for l in cp.stdout.splitlines() if l.startswith("{")}
        self.assertIn("track_update", kinds)

    def test_auto_says_it_is_not_using_yolo(self):
        if CV2_PRESENT and importlib.util.find_spec("ultralytics") is not None:
            self.skipTest("YOLO is installed here, so auto would choose it")
        cp = self.run_video("--detector", "auto")
        self.assertEqual(cp.returncode, 0, cp.stderr[-600:])
        self.assertIn("YOLO is NOT being used", cp.stderr)
        self.assertIn("DETECTOR: blob", cp.stderr)

    def test_non_synthetic_label_warns_unknown_accuracy(self):
        cp = self.run_video("--detector", "blob", label="STAGED")
        self.assertEqual(cp.returncode, 0, cp.stderr[-600:])
        self.assertNotIn("synthetic video)", cp.stderr)
        self.assertIn("accuracy is unknown", cp.stderr)


if __name__ == "__main__":
    unittest.main()
