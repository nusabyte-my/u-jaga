"""Contract v1.2 (video upload and analysis): safety rules, validation, calibration mapping, job lifecycle.

Stdlib only. Uploads go to a temporary folder. Jobs run `vision/run_video.py --stub` (fake detections)
or tiny `python -c` children; cv2 and ultralytics are never needed.
"""
import contextlib
import http.client
import importlib.util
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote

import tests.helpers as h
from ujaga import server, videojobs
from ujaga.videojobs import VideoError

ROOT = h.ROOT
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 200
FAKE_AVI = b"RIFF\x00\x00\x00\x00AVI LIST" + b"\x00" * 100
FAKE_MKV = b"\x1a\x45\xdf\xa3" + b"\x00" * 100
GOOD_POINTS = [[120, 640], [1180, 640], [900, 300], [380, 300]]
CV2_PRESENT = importlib.util.find_spec("cv2") is not None
# A venv over a Microsoft Store Python: a grandchild started through the venv's python.exe is outside the Store
# package, so Windows lets it break away from the job object (see videojobs._contain)
STORE_VENV = os.name == "nt" and sys.prefix != sys.base_prefix and "WindowsApps" in getattr(sys, "_base_executable", "")


def load_by_path(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def have(cv2, ultralytics):
    return mock.patch.object(videojobs.VideoManager, "_have",
                             staticmethod(lambda m: {"cv2": cv2, "ultralytics": ultralytics}.get(m, False)))


def no_blob():
    """Pretend ffmpeg or numpy is missing, so only YOLO could run (the pre-blob-detector behaviour)."""
    return mock.patch.object(videojobs.VideoManager, "_blob_ready", lambda self: False)


class Rig:
    """A server on an ephemeral port with its own upload folder."""

    def __init__(self, host="127.0.0.1", **opts):
        self.tmp = tempfile.mkdtemp(prefix="ujaga-video-test-")
        self.uploads = os.path.join(self.tmp, "uploads")
        self.httpd = server.create_server(host, 0, h.cfg(), evidence_dir=os.path.join(self.tmp, "evidence"),
                                          video_dir=self.uploads, video_options=opts)
        self.port = self.httpd.server_address[1]
        self.mgr = self.httpd.app.video
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.closed = False

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.mgr.stop()
        finally:
            self.httpd.shutdown()
            self.httpd.server_close()
            shutil.rmtree(self.tmp, ignore_errors=True)

    def conn(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)

    def call(self, method, path, body=None, raw=None, headers=None):
        hdrs = {"Content-Type": "application/json"} if raw is None else {"Content-Type": "application/octet-stream"}
        hdrs.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        c = self.conn()
        try:
            c.request(method, path, body=data, headers=hdrs)
            r = c.getresponse()
            payload = r.read()
            ctype = r.getheader("Content-Type") or ""
            parsed = json.loads(payload.decode() or "null") if ctype.startswith("application/json") else payload
            return r.status, parsed, r
        finally:
            c.close()

    def get(self, path, headers=None):
        return self.call("GET", path, headers=headers)

    def post(self, path, body=None, headers=None):
        return self.call("POST", path, body if body is not None else {}, headers=headers)

    def upload(self, data=FAKE_MP4, name="clip.mp4", headers=None):
        return self.call("POST", "/api/video/upload?name=" + quote(name), raw=data, headers=headers)

    def upload_ok(self, **kw):
        st, res, _ = self.upload(**kw)
        assert st == 200, (st, res)
        return res["video"]["id"]

    def files(self):
        try:
            return sorted(os.listdir(self.uploads))
        except FileNotFoundError:
            return []

    def wait_for(self, fn, timeout=20.0, step=0.1):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            v = fn()
            if v:
                return v
            time.sleep(step)
        return fn()

    def job(self):
        return self.get("/api/video/job")[1]

    def state(self):
        return self.get("/api/state")[1]


def analyze_body(**over):
    body = {"label": "STAGED", "image_points": GOOD_POINTS, "lane_width_m": 3.5, "lane_length_m": 20.0,
            "direction": "toward_camera", "max_seconds": 5, "fps": 10}
    body.update(over)
    return body


# ---------------------------------------------------------------- pure helpers

class PureHelperTests(unittest.TestCase):
    def test_site_points_toward_camera_exact(self):
        self.assertEqual(videojobs.site_points("toward_camera", 3.5, 20.0),
                         [[41.25, 44.0], [44.75, 44.0], [44.75, 64.0], [41.25, 64.0]])
        self.assertEqual(videojobs.site_points("toward_camera", 4, 10),
                         [[41.0, 44.0], [45.0, 44.0], [45.0, 54.0], [41.0, 54.0]])

    def test_site_points_away_from_camera_exact(self):
        self.assertEqual(videojobs.site_points("away_from_camera", 3.5, 20.0),
                         [[41.25, 64.0], [44.75, 64.0], [44.75, 44.0], [41.25, 44.0]])
        self.assertEqual(videojobs.site_points("away_from_camera", 4, 10),
                         [[41.0, 54.0], [45.0, 54.0], [45.0, 44.0], [41.0, 44.0]])

    def test_both_directions_flow_toward_the_junction_edge(self):
        for d in ("toward_camera", "away_from_camera"):
            pts = videojobs.site_points(d, 3.5, 20.0)
            self.assertEqual({p[1] for p in pts}, {44.0, 64.0})
            self.assertEqual(min(p[0] for p in pts), 41.25)
            self.assertEqual(max(p[0] for p in pts), 44.75)

    def test_validate_returns_the_calibration_inputs(self):
        for d in ("toward_camera", "away_from_camera"):
            req = videojobs.validate_analyze(analyze_body(direction=d), 1280, 720)
            self.assertEqual(req["site_points"], videojobs.site_points(d, 3.5, 20.0))
            self.assertEqual(req["image_points"], [[120.0, 640.0], [1180.0, 640.0], [900.0, 300.0], [380.0, 300.0]])

    def test_generated_calibration_round_trips_through_homography(self):
        hom = load_by_path("t_homography", "vision/homography.py")
        for d in ("toward_camera", "away_from_camera"):
            req = videojobs.validate_analyze(analyze_body(direction=d), 1280, 720)
            calib = {"image_points": req["image_points"], "site_points": req["site_points"]}
            fwd, back = hom.load_calib(calib)
            for img, site in zip(req["image_points"], req["site_points"]):
                x, y = hom.apply(fwd, *img)
                self.assertAlmostEqual(x, site[0], places=4)
                self.assertAlmostEqual(y, site[1], places=4)
                u, v = hom.apply(back, *site)
                self.assertAlmostEqual(u, img[0], places=3)
                self.assertAlmostEqual(v, img[1], places=3)

    def test_run_video_loads_the_generated_calibration_file(self):
        req = videojobs.validate_analyze(analyze_body(), 1280, 720)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.calib.json")
            with open(path, "w") as fh:
                json.dump({"image_points": req["image_points"], "site_points": req["site_points"]}, fh)
            vision = os.path.join(ROOT, "vision")
            sys.path.insert(0, vision)
            try:
                import run_video
                fwd, _back = run_video.homography.load_calib(path)
                self.assertEqual(len(fwd), 3)
                args = run_video.build_parser().parse_args(["--stub", "--calib", path, "--no-pace", "--dry-run",
                                                            "--max-seconds", "2", "--footage-label", "STAGED"])
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    code = run_video.run(args)
                self.assertEqual(code, 0)
                self.assertIn('"type":"camera_status"', out.getvalue())
            finally:
                sys.path.remove(vision)

    def test_validation_rejections(self):
        def bad(msg_part, **over):
            with self.assertRaises(VideoError) as cm:
                videojobs.validate_analyze(analyze_body(**over), 1280, 720)
            self.assertEqual(cm.exception.status, 400)
            self.assertIn(msg_part, cm.exception.message)

        bad("label", label="synthetic")
        bad("label", label="real")
        bad("label", label=None)
        bad("label", label="FAKE")
        self.assertEqual(videojobs.validate_analyze(analyze_body(label="SYNTHETIC"), 1280, 720)["label"], "SYNTHETIC")
        bad("exactly 4", image_points=GOOD_POINTS[:3])
        bad("exactly 4", image_points=GOOD_POINTS + [[1, 1]])
        bad("exactly 4", image_points="nope")
        bad("image_points[2]", image_points=[[120, 640], [1, 2, 3], [900, 300], [380, 300]])
        bad("image_points[2]", image_points=[[120, 640], ["a", 2], [900, 300], [380, 300]])
        bad("image_points[2]", image_points=[[120, 640], [True, 2], [900, 300], [380, 300]])
        bad("image_points[2]", image_points=[[120, 640], [float("nan"), 2], [900, 300], [380, 300]])
        bad("outside the image", image_points=[[120, 640], [1281, 640], [900, 300], [380, 300]])
        bad("outside the image", image_points=[[120, 721], [1180, 640], [900, 300], [380, 300]])
        bad("outside the image", image_points=[[-1, 640], [1180, 640], [900, 300], [380, 300]])
        bad("collinear", image_points=[[100, 100], [200, 100], [300, 100], [400, 100]])
        bad("convex", image_points=[[120, 640], [900, 300], [1180, 640], [380, 300]])  # bow-tie order
        bad("identical", image_points=[[120, 640], [120, 640], [900, 300], [380, 300]])
        bad("lane_width_m", lane_width_m=0.4)
        bad("lane_width_m", lane_width_m=31)
        bad("lane_width_m", lane_width_m="3")
        bad("lane_length_m", lane_length_m=1.9)
        bad("lane_length_m", lane_length_m=201)
        bad("max_seconds", max_seconds=4)
        bad("max_seconds", max_seconds=901)
        bad("fps", fps=1)
        bad("fps", fps=31)
        bad("fps", fps=True)
        bad("direction", direction="sideways")
        with self.assertRaises(VideoError):
            videojobs.validate_analyze([1, 2], 1280, 720)

    def test_validation_accepts_the_range_edges(self):
        videojobs.validate_analyze(analyze_body(lane_width_m=0.5, lane_length_m=2, max_seconds=5, fps=2), 1280, 720)
        videojobs.validate_analyze(analyze_body(lane_width_m=30, lane_length_m=200, max_seconds=900, fps=30), 1280, 720)

    def test_display_name_sanitising(self):
        n, ext = videojobs.display_name_and_ext("../../etc/passwd.MP4")
        self.assertEqual((n, ext), ("passwd.MP4", ".mp4"))
        n, ext = videojobs.display_name_and_ext("C:\\Users\\me\\clip.mov")
        self.assertEqual((n, ext), ("clip.mov", ".mov"))
        n, _ = videojobs.display_name_and_ext("a\x00b\x1b[31m\nc\u202ed.mkv")
        self.assertEqual(n, "ab[31mcd.mkv")
        n, ext = videojobs.display_name_and_ext("x" * 300 + ".webm")
        self.assertEqual(len(n), 80)
        self.assertTrue(n.endswith(".webm"))
        self.assertEqual(ext, ".webm")
        for bad in ("", "clip", "clip.exe", "clip.mp4.exe", ".mp4", "clip.mp4/", "   "):
            with self.assertRaises(VideoError) as cm:
                videojobs.display_name_and_ext(bad)
            self.assertEqual(cm.exception.status, 415)

    def test_magic_bytes(self):
        videojobs.check_magic(".mp4", FAKE_MP4)
        videojobs.check_magic(".m4v", FAKE_MP4)
        videojobs.check_magic(".mov", FAKE_MP4)
        videojobs.check_magic(".avi", FAKE_AVI)
        videojobs.check_magic(".mkv", FAKE_MKV)
        videojobs.check_magic(".webm", FAKE_MKV)
        for ext, data in ((".mp4", FAKE_AVI), (".mp4", b"short"), (".avi", FAKE_MP4), (".mkv", FAKE_MP4),
                          (".webm", b"\x1a\x45"), (".mov", b"x" * 40)):
            with self.assertRaises(VideoError) as cm:
                videojobs.check_magic(ext, data)
            self.assertEqual(cm.exception.status, 415)

    def test_log_sanitiser(self):
        s = videojobs.sanitize_text("\x1b[31mred\x1b[0m\x00\x07 ok\u202e\ttab\r")
        self.assertEqual(s, "red oktab".replace("oktab", "ok tab"))
        self.assertEqual(len(videojobs.sanitize_text("y" * 1000)), 300)
        self.assertEqual(videojobs.sanitize_text("\x00\x01"), "")

    def test_placeholder_jpeg_is_a_jpeg(self):
        data = videojobs.placeholder_jpeg()
        self.assertTrue(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
        self.assertIn(b"\x08\x02\xd0\x05\x00", data)  # SOF0: 8 bit, height 720 (0x02d0), width 1280 (0x0500)
        self.assertLess(len(data), 50000)

    def test_mb_parsing(self):
        self.assertEqual(videojobs.parse_mb("50", 200), 50.0)
        for bad in (None, "", "abc", "-1", "0", "nan", "inf", "1e9"):
            self.assertEqual(videojobs.parse_mb(bad, 200), 200)


class ExtractFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ef = load_by_path("t_extract_frame", "vision/extract_frame.py")

    def test_frame_time_choice(self):
        c = self.ef.choose_frame_time
        self.assertEqual(c(10.0), 1.0)
        self.assertEqual(c(2.0), 1.0)
        self.assertEqual(c(1.9), 0.0)
        self.assertEqual(c(0.0), 0.0)
        self.assertEqual(c(None), 0.0)
        self.assertEqual(c(float("nan")), 0.0)
        self.assertEqual(c(10.0, 3.5), 3.5)
        self.assertEqual(c(10.0, -2), 0.0)
        self.assertAlmostEqual(c(10.0, 99), 9.9)
        self.assertEqual(c(None, 4.0), 4.0)

    @unittest.skipIf(CV2_PRESENT, "needs a sandbox without OpenCV")
    def test_exits_2_with_a_clear_message_without_cv2(self):
        for args in (["--video", "x.mp4", "--info"], ["--video", "x.mp4", "--out", "y.jpg"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), mock.patch.object(self.ef.shutil, "which", lambda _n: None):
                self.assertEqual(self.ef.main(args), 2)
            self.assertIn("pip install opencv-python", err.getvalue())

    def test_bad_arguments_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.ef.main(["--video", "x.mp4"]), 2)
            self.assertEqual(self.ef.main(["--video", "x.mp4", "--info", "--out", "y.jpg"]), 2)


# ---------------------------------------------------------------- capabilities and access

class CapabilitiesTests(unittest.TestCase):
    def test_loopback_not_ready(self):
        rig = Rig()
        self.addCleanup(rig.close)
        with have(False, False):
            st, caps, _ = rig.get("/api/video/capabilities")
        self.assertEqual(st, 200)
        self.assertTrue(caps["enabled"])
        self.assertIsNone(caps["reason"])
        self.assertTrue(caps["loopback_only"])
        self.assertFalse(caps["cv2"])
        self.assertFalse(caps["ultralytics"])
        self.assertFalse(caps["ready"])
        self.assertFalse(caps["stub"])
        self.assertEqual(caps["max_mb"], 200)
        self.assertEqual(caps["extensions"], [".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"])
        self.assertEqual(caps["install_hint"], "pip install ultralytics opencv-python")
        self.assertEqual(caps["defaults"], {"fps": 10, "max_seconds": 120, "lane_width_m": 3.5,
                                            "lane_length_m": 20.0, "direction": "toward_camera"})

    def test_real_sandbox_reports_not_ready_with_hint(self):
        if CV2_PRESENT:
            self.skipTest("cv2 is installed here")
        rig = Rig()
        self.addCleanup(rig.close)
        with no_blob():  # ffmpeg and numpy would make the classical blob detector ready (tests/test_video_detectors.py)
            caps = rig.get("/api/video/capabilities")[1]
        self.assertFalse(caps["ready"])
        self.assertFalse(caps["cv2"])
        self.assertIn("pip install", caps["install_hint"])

    def test_loopback_ready_needs_both_packages(self):
        rig = Rig()
        self.addCleanup(rig.close)
        with have(True, False):
            self.assertFalse(rig.get("/api/video/capabilities")[1]["ready"])
        with have(False, True):
            self.assertFalse(rig.get("/api/video/capabilities")[1]["ready"])
        with have(True, True):
            self.assertTrue(rig.get("/api/video/capabilities")[1]["ready"])

    def test_stub_mode(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        with have(False, False):
            caps = rig.get("/api/video/capabilities")[1]
        self.assertTrue(caps["stub"])
        self.assertTrue(caps["ready"])
        self.assertTrue(caps["enabled"])

    def test_env_switches(self):
        with mock.patch.dict(os.environ, {"UJAGA_VIDEO_STUB": "1", "UJAGA_MAX_VIDEO_MB": "12"}):
            rig = Rig()
        self.addCleanup(rig.close)
        caps = rig.get("/api/video/capabilities")[1]
        self.assertTrue(caps["stub"])
        self.assertEqual(caps["max_mb"], 12)
        with mock.patch.dict(os.environ, {"UJAGA_VIDEO_STUB": "0"}):
            rig2 = Rig()
        self.addCleanup(rig2.close)
        self.assertFalse(rig2.get("/api/video/capabilities")[1]["stub"])

    def test_stub_is_never_the_default(self):
        env = {k: v for k, v in os.environ.items() if k != "UJAGA_VIDEO_STUB"}
        with mock.patch.dict(os.environ, env, clear=True):
            rig = Rig()
        self.addCleanup(rig.close)
        self.assertFalse(rig.get("/api/video/capabilities")[1]["stub"])

    def test_non_loopback_bind_is_disabled_and_403(self):
        rig = Rig(host="0.0.0.0", stub=True)
        self.addCleanup(rig.close)
        st, caps, _ = rig.get("/api/video/capabilities")
        self.assertEqual(st, 200)
        self.assertFalse(caps["enabled"])
        self.assertFalse(caps["ready"])
        self.assertFalse(caps["loopback_only"])
        self.assertIn("reachable from other devices", caps["reason"])
        vid = "0123456789abcdef"
        matrix = [("GET", "/api/video/job"), ("POST", "/api/video/upload?name=a.mp4"), ("POST", "/api/video/stop"),
                  ("GET", "/api/video/" + vid), ("GET", "/api/video/%s/frame" % vid),
                  ("POST", "/api/video/%s/analyze" % vid), ("POST", "/api/video/%s/delete" % vid)]
        for method, path in matrix:
            raw = FAKE_MP4 if "upload" in path else None
            st, body, _ = rig.call(method, path, body={} if raw is None else None, raw=raw)
            self.assertEqual(st, 403, (method, path))
            self.assertFalse(body["ok"])
        self.assertEqual(rig.files(), [])

    def test_bind_decision_uses_the_given_host(self):
        for host, expect in (("127.0.0.1", True), ("localhost", True), ("0.0.0.0", False), ("", False)):
            rig = Rig(host=host)
            try:
                self.assertEqual(rig.mgr.enabled, expect, host)
            finally:
                rig.close()
        self.assertTrue(videojobs.is_loopback_name("::1"))
        self.assertFalse(videojobs.is_loopback_name("192.168.1.5"))
        self.assertFalse(videojobs.is_loopback_name("my-laptop.local"))

    def test_ipv6_loopback_bind(self):
        try:
            rig = Rig(host="::1")
        except OSError:
            self.skipTest("IPv6 loopback is not available")
        self.addCleanup(rig.close)
        self.assertTrue(rig.mgr.enabled)
        self.assertEqual(rig.mgr.server_url, "http://[::1]:%d" % rig.port)

    def test_foreign_host_header_and_cross_origin_refused(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        st, _, _ = rig.get("/api/video/job", headers={"Host": "attacker.local:%d" % rig.port})
        self.assertEqual(st, 403)
        st, _, _ = rig.get("/api/video/job", headers={"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = rig.upload(headers={"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        self.assertEqual(rig.files(), [])
        origin = "http://127.0.0.1:%d" % rig.port
        st, _, _ = rig.get("/api/video/job", headers={"Origin": origin})
        self.assertEqual(st, 200)

    def test_video_responses_carry_no_wildcard_cors(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        _, _, resp = rig.get("/api/video/job")
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        _, _, resp = rig.get("/api/state")
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "*")  # the rest of the API is unchanged

    def test_unknown_routes_and_methods(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        self.assertEqual(rig.get("/api/video")[0], 404)
        self.assertEqual(rig.get("/api/video/nothing")[0], 404)
        self.assertEqual(rig.post("/api/video/job")[0], 405)
        self.assertEqual(rig.get("/api/video/upload")[0], 405)
        self.assertEqual(rig.post("/api/video/capabilities")[0], 405)
        self.assertEqual(rig.get("/api/video/stop")[0], 405)


# ---------------------------------------------------------------- upload

class UploadTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(stub=True, max_mb=1)
        self.addCleanup(self.rig.close)

    def test_happy_path(self):
        st, res, _ = self.rig.upload(FAKE_MP4, "My clip.mp4")
        self.assertEqual(st, 200)
        v = res["video"]
        self.assertTrue(res["ok"])
        self.assertRegex(v["id"], r"^[0-9a-f]{16}$")
        self.assertEqual((v["name"], v["ext"]), ("My clip.mp4", ".mp4"))
        self.assertIn("size_mb", v)
        self.assertTrue(v["uploaded_at"].endswith("Z"))
        self.assertEqual(self.rig.files(), [v["id"] + ".json", v["id"] + ".mp4"])
        with open(os.path.join(self.rig.uploads, v["id"] + ".mp4"), "rb") as fh:
            self.assertEqual(fh.read(), FAKE_MP4)

    def test_other_containers(self):
        for name, data in (("a.avi", FAKE_AVI), ("a.mkv", FAKE_MKV), ("a.webm", FAKE_MKV), ("a.mov", FAKE_MP4),
                           ("a.m4v", FAKE_MP4)):
            self.assertEqual(self.rig.upload(data, name)[0], 200, name)

    def test_wrong_extension_415(self):
        for name in ("clip.exe", "clip", "clip.mp4.sh", "clip.txt"):
            st, body, _ = self.rig.upload(FAKE_MP4, name)
            self.assertEqual(st, 415, name)
            self.assertFalse(body["ok"])
        st, _, _ = self.rig.call("POST", "/api/video/upload", raw=FAKE_MP4)  # no name at all
        self.assertEqual(st, 415)
        self.assertEqual(self.rig.files(), [])

    def test_bad_magic_415_and_nothing_left(self):
        self.assertEqual(self.rig.upload(b"this is not a video at all", "clip.mp4")[0], 415)
        self.assertEqual(self.rig.upload(FAKE_AVI, "clip.mp4")[0], 415)
        self.assertEqual(self.rig.upload(FAKE_MP4, "clip.mkv")[0], 415)
        self.assertEqual(self.rig.upload(b"#!/bin/sh\nrm -rf /\n" * 5, "clip.webm")[0], 415)
        self.assertEqual(self.rig.files(), [])

    def test_no_content_length_411(self):
        c = self.rig.conn()
        try:
            c.putrequest("POST", "/api/video/upload?name=clip.mp4")
            c.putheader("Content-Type", "application/octet-stream")
            c.endheaders()
            r = c.getresponse()
            self.assertEqual(r.status, 411)
            r.read()
        finally:
            c.close()
        self.assertEqual(self.rig.files(), [])

    def test_chunked_upload_411(self):
        c = self.rig.conn()
        try:
            c.putrequest("POST", "/api/video/upload?name=clip.mp4")
            c.putheader("Transfer-Encoding", "chunked")
            c.endheaders()
            r = c.getresponse()
            self.assertEqual(r.status, 411)
            r.read()
        finally:
            c.close()

    def test_bad_content_length_400(self):
        for value in ("abc", "-5", "1_0", "+4", "1e3", ""):
            c = self.rig.conn()
            try:
                c.putrequest("POST", "/api/video/upload?name=clip.mp4")
                c.putheader("Content-Length", value)
                c.endheaders()
                r = c.getresponse()
                self.assertEqual(r.status, 400, value)
                r.read()
            finally:
                c.close()

    def test_empty_body_400(self):
        self.assertEqual(self.rig.upload(b"", "clip.mp4")[0], 400)

    def test_over_cap_413_before_anything_is_written(self):
        big = FAKE_MP4 + b"\x00" * (1024 * 1024 + 10)  # cap is 1 MB
        st, body, _ = self.rig.upload(big, "clip.mp4")
        self.assertEqual(st, 413)
        self.assertIn("1 MB", body["error"])
        self.assertEqual(self.rig.files(), [])
        ok = FAKE_MP4 + b"\x00" * (1024 * 1024 - len(FAKE_MP4))  # exactly at the cap is accepted
        self.assertEqual(self.rig.upload(ok, "clip.mp4")[0], 200)

    def test_cap_comes_from_env(self):
        with mock.patch.dict(os.environ, {"UJAGA_MAX_VIDEO_MB": "0.001"}):
            rig = Rig(stub=True)
        self.addCleanup(rig.close)
        self.assertEqual(rig.upload(FAKE_MP4 + b"\x00" * 2000, "clip.mp4")[0], 413)
        self.assertEqual(rig.upload(FAKE_MP4, "clip.mp4")[0], 200)

    def test_declared_size_over_cap_refused_without_the_body(self):
        c = self.rig.conn()
        try:
            c.putrequest("POST", "/api/video/upload?name=clip.mp4")
            c.putheader("Content-Length", str(5 * 1024 * 1024 * 1024))
            c.endheaders()
            c.sock.settimeout(40)
            r = c.getresponse()
            self.assertEqual(r.status, 413)
            r.read()
        finally:
            c.close()
        self.assertEqual(self.rig.files(), [])

    def test_disconnect_mid_body_leaves_no_file(self):
        rig = Rig(stub=True, max_mb=50)
        self.addCleanup(rig.close)
        total = 4 * 1024 * 1024
        s = socket.create_connection(("127.0.0.1", rig.port), timeout=10)
        try:
            s.sendall(("POST /api/video/upload?name=clip.mp4 HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                       "Content-Type: application/octet-stream\r\nContent-Length: %d\r\n\r\n"
                       % (rig.port, total)).encode())
            s.sendall(FAKE_MP4 + b"\x00" * (1536 * 1024))
            seen = rig.wait_for(lambda: any(f.endswith(".part") for f in rig.files()), timeout=5)
            self.assertTrue(seen, "the partial file should exist while the body is arriving")
        finally:
            s.close()
        self.assertTrue(rig.wait_for(lambda: rig.files() == [], timeout=10), rig.files())

    def test_disconnect_with_http_client_leaves_no_file(self):
        rig = Rig(stub=True, max_mb=50)
        self.addCleanup(rig.close)
        c = http.client.HTTPConnection("127.0.0.1", rig.port, timeout=10)
        c.putrequest("POST", "/api/video/upload?name=clip.mp4")
        c.putheader("Content-Length", str(3 * 1024 * 1024))
        c.putheader("Content-Type", "application/octet-stream")
        c.endheaders()
        c.send(FAKE_MP4 + b"\x00" * 500000)
        time.sleep(0.3)
        c.close()
        self.assertTrue(rig.wait_for(lambda: rig.files() == [], timeout=10), rig.files())

    def test_the_client_never_chooses_a_path_or_file_name(self):
        evil = ["../../../../tmp/pwned.mp4", "..\\..\\pwned.mp4", "/etc/passwd.mp4", "a/b/c.mp4",
                "%2e%2e%2fpwned.mp4", "a b;rm -rf c.mp4"]
        for name in evil:
            st, res, _ = self.rig.upload(FAKE_MP4, name)
            self.assertEqual(st, 200, name)
            vid = res["video"]["id"]
            self.assertRegex(vid, r"^[0-9a-f]{16}$")
            self.assertNotIn("/", res["video"]["name"])
            self.assertNotIn("\\", res["video"]["name"])
            self.assertNotIn("\x00", res["video"]["name"])
        for f in self.rig.files():
            self.assertRegex(f, r"^[0-9a-f]{16}\.(mp4|json)$")
        self.assertFalse(os.path.exists("/tmp/pwned.mp4"))

    def test_long_and_control_names_are_sanitised(self):
        st, res, _ = self.rig.upload(FAKE_MP4, "bad\x07\x1b[0m\nname" + "z" * 200 + ".mp4")
        self.assertEqual(st, 200)
        name = res["video"]["name"]
        self.assertLessEqual(len(name), 80)
        self.assertTrue(name.endswith(".mp4"))
        self.assertTrue(all(c.isprintable() for c in name))

    def test_ids_are_not_sequential_and_unique(self):
        ids = {self.rig.upload_ok() for _ in range(5)}
        self.assertEqual(len(ids), 5)

    def test_quota_507(self):
        rig = Rig(stub=True, max_mb=1, quota_mb=0.01)
        self.addCleanup(rig.close)
        self.assertEqual(rig.upload(FAKE_MP4 + b"\x00" * 6000, "a.mp4")[0], 200)
        st, body, _ = rig.upload(FAKE_MP4 + b"\x00" * 6000, "b.mp4")
        self.assertEqual(st, 507)
        self.assertIn("delete", body["error"])
        self.assertEqual(len([f for f in rig.files() if f.endswith(".mp4")]), 1)

    def test_upload_does_not_break_other_requests_or_the_timeout(self):
        self.assertEqual(server.make_handler(self.rig.httpd.app).timeout, 30)
        self.rig.upload_ok()
        self.assertEqual(self.rig.get("/api/state")[0], 200)

    def test_snapshot_has_video_job_null_when_idle(self):
        self.assertIn("video_job", self.rig.state())
        self.assertIsNone(self.rig.state()["video_job"])


# ---------------------------------------------------------------- metadata, frame, delete

class MetadataTests(unittest.TestCase):
    FAKE_EXTRACT = (
        "import json, sys\n"
        "a = sys.argv[1:]\n"
        "if '--info' in a:\n"
        "    print(json.dumps({'width': 640, 'height': 480, 'fps': 25.0, 'duration_s': 4.0}))\n"
        "else:\n"
        "    open(a[a.index('--out') + 1], 'wb').write(b'\\xff\\xd8fake\\xff\\xd9')\n")

    def test_stub_metadata_and_frame(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        vid = rig.upload_ok(name="clip.mp4")
        st, meta, _ = rig.get("/api/video/" + vid)
        self.assertEqual(st, 200)
        self.assertEqual((meta["width"], meta["height"], meta["fps"], meta["duration_s"]), (1280, 720, 25, None))
        self.assertEqual(meta["frame_uri"], "/api/video/%s/frame" % vid)
        self.assertEqual(meta["name"], "clip.mp4")
        st, data, resp = rig.get(meta["frame_uri"])
        self.assertEqual(st, 200)
        self.assertEqual(resp.getheader("Content-Type"), "image/jpeg")
        self.assertTrue(data.startswith(b"\xff\xd8"))

    @unittest.skipIf(CV2_PRESENT, "needs a sandbox without OpenCV")
    def test_501_without_cv2(self):
        rig = Rig()
        self.addCleanup(rig.close)
        vid = rig.upload_ok()
        for path in ("/api/video/" + vid, "/api/video/%s/frame" % vid):
            with mock.patch.dict(os.environ, {"PATH": os.path.join(rig.tmp, "empty")}):  # no ffmpeg fallback either
                st, body, _ = rig.get(path)
            self.assertEqual(st, 501, path)
            self.assertEqual(body, {"ok": False, "error": "OpenCV is not installed. pip install opencv-python"})

    def test_plumbing_with_a_fake_reader_and_caching(self):
        rig = Rig()
        self.addCleanup(rig.close)
        script = os.path.join(rig.tmp, "fake_extract.py")
        with open(script, "w") as fh:
            fh.write(self.FAKE_EXTRACT)
        rig.mgr.extract_script = script
        vid = rig.upload_ok()
        st, meta, _ = rig.get("/api/video/" + vid)
        self.assertEqual((st, meta["width"], meta["height"], meta["duration_s"]), (200, 640, 480, 4.0))
        self.assertIn(vid + ".info.json", rig.files())
        st, data, resp = rig.get("/api/video/%s/frame" % vid)
        self.assertEqual((st, resp.getheader("Content-Type")), (200, "image/jpeg"))
        self.assertEqual(data, b"\xff\xd8fake\xff\xd9")
        self.assertIn(vid + ".jpg", rig.files())
        self.assertNotIn(vid + ".tmp.jpg", rig.files())
        os.remove(script)  # served from the cache from now on
        self.assertEqual(rig.get("/api/video/%s/frame" % vid)[1], data)

    def test_unreadable_video_is_422(self):
        rig = Rig()
        self.addCleanup(rig.close)
        script = os.path.join(rig.tmp, "fail_extract.py")
        with open(script, "w") as fh:
            fh.write("import sys\nprint('cannot open this video', file=sys.stderr)\nsys.exit(1)\n")
        rig.mgr.extract_script = script
        vid = rig.upload_ok()
        st, body, _ = rig.get("/api/video/" + vid)
        self.assertEqual(st, 422)
        self.assertIn("cannot open this video", body["error"])

    def test_invalid_ids_never_touch_the_filesystem(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        with mock.patch("builtins.open", side_effect=AssertionError("filesystem touched")):
            for vid in ("..", "../etc", "ABCDEF0123456789", "0123456789abcde", "0123456789abcdef0", "%2e%2e",
                        "0123456789abcdeg", "a" * 16 + "/../x"):
                for path in ("/api/video/" + vid, "/api/video/%s/frame" % vid):
                    st, _, _ = rig.get(path)
                    self.assertEqual(st, 404, path)
                st, _, _ = rig.post("/api/video/%s/delete" % vid)
                self.assertEqual(st, 404, vid)

    def test_unknown_but_well_formed_id_is_404(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        self.assertEqual(rig.get("/api/video/0123456789abcdef")[0], 404)
        self.assertEqual(rig.post("/api/video/0123456789abcdef/analyze", analyze_body())[0], 404)
        self.assertEqual(rig.post("/api/video/0123456789abcdef/delete")[0], 404)

    def test_delete_removes_everything(self):
        rig = Rig(stub=True)
        self.addCleanup(rig.close)
        vid = rig.upload_ok()
        self.assertEqual(rig.post("/api/video/%s/analyze" % vid, analyze_body(max_seconds=5))[0], 200)
        rig.mgr.stop()
        rig.get("/api/video/%s/frame" % vid)
        self.assertIn(vid + ".calib.json", rig.files())
        st, body, _ = rig.post("/api/video/%s/delete" % vid)
        self.assertEqual((st, body), (200, {"ok": True}))
        self.assertEqual(rig.files(), [])
        self.assertEqual(rig.get("/api/video/" + vid)[0], 404)
        self.assertEqual(rig.post("/api/video/%s/delete" % vid)[0], 404)


# ---------------------------------------------------------------- analyze

class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(stub=True)
        self.addCleanup(self.rig.close)
        self.vid = self.rig.upload_ok()

    def analyze(self, **over):
        return self.rig.post("/api/video/%s/analyze" % self.vid, analyze_body(**over))

    def test_validation_errors_are_400_with_a_specific_message(self):
        cases = [({"label": "FAKE"}, "label"), ({"image_points": GOOD_POINTS[:3]}, "exactly 4"),
                 ({"image_points": [[0, 0], [1281, 0], [900, 300], [380, 300]]}, "outside"),
                 ({"image_points": [[100, 100], [200, 100], [300, 100], [400, 100]]}, "collinear"),
                 ({"image_points": [[120, 640], [900, 300], [1180, 640], [380, 300]]}, "convex"),
                 ({"lane_width_m": 99}, "lane_width_m"), ({"lane_length_m": 0}, "lane_length_m"),
                 ({"max_seconds": 1}, "max_seconds"), ({"fps": 100}, "fps"), ({"direction": "up"}, "direction")]
        for over, part in cases:
            st, body, _ = self.analyze(**over)
            self.assertEqual(st, 400, over)
            self.assertIn(part, body["error"])
        self.assertIsNone(self.rig.state()["video_job"])
        self.assertEqual(self.rig.job()["status"], "idle")

    def test_body_must_be_json_object(self):
        st, _, _ = self.rig.call("POST", "/api/video/%s/analyze" % self.vid, raw=b"[1,2]",
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400)
        st, _, _ = self.rig.call("POST", "/api/video/%s/analyze" % self.vid, raw=b"",
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400)
        st, _, _ = self.rig.call("POST", "/api/video/%s/analyze" % self.vid, raw=b"{nope",
                                 headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400)

    def test_calibration_file_is_written_with_the_exact_mapping(self):
        for direction, expected in (("toward_camera", [[41.25, 44.0], [44.75, 44.0], [44.75, 64.0], [41.25, 64.0]]),
                                    ("away_from_camera", [[41.25, 64.0], [44.75, 64.0], [44.75, 44.0], [41.25, 44.0]])):
            st, _, _ = self.analyze(direction=direction)
            self.assertEqual(st, 200)
            with open(os.path.join(self.rig.uploads, self.vid + ".calib.json")) as fh:
                calib = json.load(fh)
            self.assertEqual(calib["site_points"], expected)
            self.assertEqual(calib["image_points"], [[120.0, 640.0], [1180.0, 640.0], [900.0, 300.0], [380.0, 300.0]])
            hom = load_by_path("t_homography2", "vision/homography.py")
            fwd, _ = hom.load_calib(os.path.join(self.rig.uploads, self.vid + ".calib.json"))
            for img, site in zip(calib["image_points"], calib["site_points"]):
                x, y = hom.apply(fwd, *img)
                self.assertAlmostEqual(x, site[0], places=4)
                self.assertAlmostEqual(y, site[1], places=4)
            self.rig.mgr.stop()

    def test_nonexistent_scenario_state_unchanged_on_validation_error(self):
        self.rig.post("/api/scenario/start", {"scenario_id": "S1_normal_flow", "speed": 1})
        self.assertEqual(self.analyze(label="nope")[0], 400)
        self.assertTrue(self.rig.httpd.app.runner.running())
        self.rig.post("/api/scenario/stop")

    def test_not_ready_409_with_patched_packages(self):
        rig = Rig()
        self.addCleanup(rig.close)
        vid = rig.upload_ok()
        with have(False, False):
            st, body, _ = rig.post("/api/video/%s/analyze" % vid, analyze_body())
        self.assertEqual(st, 409)
        self.assertEqual(body["error"], "not ready: install ultralytics and opencv-python")
        with have(True, False):
            self.assertEqual(rig.post("/api/video/%s/analyze" % vid, analyze_body())[0], 409)
        self.assertEqual(rig.job()["status"], "idle")
        self.assertNotIn(vid + ".calib.json", rig.files())

    @unittest.skipIf(CV2_PRESENT, "needs a sandbox without OpenCV and ultralytics")
    def test_real_sandbox_analyze_without_stub_is_409(self):
        rig = Rig()
        self.addCleanup(rig.close)
        vid = rig.upload_ok()
        with no_blob():
            st, body, _ = rig.post("/api/video/%s/analyze" % vid, analyze_body())
            self.assertEqual(st, 409)
            self.assertIn("not ready", body["error"])
            self.assertFalse(rig.get("/api/video/capabilities")[1]["ready"])
        self.assertEqual(rig.job()["status"], "idle")

    @unittest.skipIf(CV2_PRESENT, "needs a sandbox without OpenCV")
    def test_child_exit_2_end_to_end_gives_the_install_hint(self):
        """Pretend the packages exist: the real run_video.py then exits 2 and the job reports it."""
        rig = Rig()
        self.addCleanup(rig.close)
        script = os.path.join(rig.tmp, "fake_extract.py")
        with open(script, "w") as fh:
            fh.write(MetadataTests.FAKE_EXTRACT)
        rig.mgr.extract_script = script
        vid = rig.upload_ok()
        with have(True, True):
            st, _, _ = rig.post("/api/video/%s/analyze" % vid, analyze_body(image_points=[[10, 400], [600, 400],
                                                                                          [450, 100], [160, 100]]))
            self.assertEqual(st, 200)
            job = rig.wait_for(lambda: rig.job() if rig.job()["status"] != "running" else None, timeout=15)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["exit_code"], 2)
        self.assertIn("pip install ultralytics opencv-python", job["message"])
        self.assertIsNone(rig.state()["video_job"])

    def test_argv_is_fixed_flags_and_validated_values_only(self):
        calls = []
        real_popen = videojobs.subprocess.Popen

        def spy(argv, **kw):
            calls.append((argv, kw))
            return real_popen(argv, **kw)

        with mock.patch.object(videojobs.subprocess, "Popen", side_effect=spy):
            st, _, _ = self.analyze(label="REAL", fps=7.5, max_seconds=6)
        self.assertEqual(st, 200)
        argv, kw = calls[0]
        self.assertIsInstance(argv, list)
        self.assertFalse(kw.get("shell"))
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1], os.path.join(ROOT, "vision", "run_video.py"))
        self.assertTrue(all(isinstance(a, str) for a in argv))
        flags = {a for a in argv if a.startswith("--")}
        self.assertEqual(flags, {"--stub", "--server", "--fps", "--max-seconds", "--footage-label", "--evidence-dir"})
        self.assertEqual(argv[argv.index("--footage-label") + 1], "REAL")
        self.assertEqual(argv[argv.index("--fps") + 1], "7.5")
        self.assertEqual(argv[argv.index("--max-seconds") + 1], "6")
        self.assertEqual(argv[argv.index("--server") + 1], "http://127.0.0.1:%d" % self.rig.port)
        self.assertNotIn("DATABASE_URL", kw["env"])
        self.assertTrue(kw.get("start_new_session"))

    def test_real_mode_argv_uses_the_server_chosen_paths(self):
        rig = Rig()
        self.addCleanup(rig.close)
        script = os.path.join(rig.tmp, "fake_extract.py")
        with open(script, "w") as fh:
            fh.write(MetadataTests.FAKE_EXTRACT)
        rig.mgr.extract_script = script
        vid = rig.upload_ok(name="../../evil name.mp4")
        calls = []

        class Boom(Exception):
            pass

        real_popen = videojobs.subprocess.Popen

        def spy(argv, **kw):
            if "run_video.py" not in " ".join(argv):  # the metadata reader still runs for real
                return real_popen(argv, **kw)
            calls.append(argv)
            raise OSError("no spawn in this test")

        with have(True, True), mock.patch.object(videojobs.subprocess, "Popen", side_effect=spy):
            st, body, _ = rig.post("/api/video/%s/analyze" % vid, analyze_body(
                image_points=[[10, 400], [600, 400], [450, 100], [160, 100]]))
        self.assertEqual(st, 500)
        argv = calls[0]
        self.assertEqual(argv[argv.index("--video") + 1], os.path.join(rig.uploads, vid + ".mp4"))
        self.assertEqual(argv[argv.index("--calib") + 1], os.path.join(rig.uploads, vid + ".calib.json"))
        self.assertNotIn("--stub", argv)
        self.assertNotIn("evil", " ".join(argv))
        self.assertEqual(rig.job()["status"], "failed")  # a failed spawn must not leave a phantom running job
        self.assertIsNone(rig.state()["video_job"])


# ---------------------------------------------------------------- job lifecycle (stub child)

class JobLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(stub=True)
        self.addCleanup(self.rig.close)
        self.vid = self.rig.upload_ok()

    def start(self, **over):
        st, res, _ = self.rig.post("/api/video/%s/analyze" % self.vid, analyze_body(**over))
        self.assertEqual(st, 200, res)
        return res["job"]

    def live_state(self, tier, timeout=20):
        def ok():
            s = self.rig.state()
            return s if (s["vehicles"] and s["tier"] == tier) else None
        return self.rig.wait_for(ok, timeout=timeout)

    def test_staged_events_reach_the_engine_as_t2(self):
        job = self.start(label="STAGED", max_seconds=30)
        self.assertEqual(job["status"], "running")
        self.assertEqual((job["video_id"], job["label"], job["max_seconds"]), (self.vid, "STAGED", 30.0))
        self.assertTrue(job["stub"])
        self.assertIn("STUB", job["message"])
        snap = self.live_state("T2")
        self.assertIsNotNone(snap, "no vehicles with tier T2 after 20 s: %r" % self.rig.job())
        self.assertEqual(snap["mode"], "live")
        self.assertEqual(snap["video_job"]["status"], "running")
        self.assertEqual(snap["video_job"]["video_id"], self.vid)
        self.assertGreaterEqual(snap["video_job"]["elapsed_s"], 0)
        self.assertEqual(set(snap["video_job"]), {"status", "video_id", "elapsed_s"})
        self.assertTrue(all("track_id" in v for v in snap["vehicles"]))
        mid = self.rig.job()
        self.assertEqual(mid["status"], "running")
        self.assertGreater(mid["progress"]["events"], 0)
        self.assertTrue(any("[run_video]" in line for line in mid["log_tail"]))
        stopped = self.rig.post("/api/video/stop")[1]
        self.assertTrue(stopped["ok"])
        self.assertEqual(stopped["job"]["status"], "stopped")

    def test_real_label_gives_t1(self):
        self.start(label="REAL", max_seconds=30)
        self.assertIsNotNone(self.live_state("T1"), self.rig.job())

    def test_one_job_at_a_time(self):
        self.start(max_seconds=30)
        st, body, _ = self.rig.post("/api/video/%s/analyze" % self.vid, analyze_body())
        self.assertEqual(st, 409)
        self.assertIn("already running", body["error"])
        other = self.rig.upload_ok(name="other.mp4")
        self.assertEqual(self.rig.post("/api/video/%s/analyze" % other, analyze_body())[0], 409)

    def test_stop_then_idle_snapshot_and_restart(self):
        self.start(max_seconds=30)
        pid = self.rig.mgr._job["proc"].pid
        res = self.rig.post("/api/video/stop")[1]
        self.assertEqual(res["job"]["status"], "stopped")
        self.assertIn("stopped", res["job"]["message"].lower())
        self.assertIsNone(self.rig.state()["video_job"])
        self.assertTrue(self.rig.wait_for(lambda: not pid_alive(pid), timeout=5), "child still alive after stop")
        again = self.rig.post("/api/video/stop")
        self.assertEqual((again[0], again[1]["job"]["status"]), (200, "stopped"))
        self.start(max_seconds=30)  # a stopped job does not block the next one
        self.rig.post("/api/video/stop")

    def test_stop_is_safe_when_idle(self):
        st, body, _ = self.rig.post("/api/video/stop")
        self.assertEqual(st, 200)
        self.assertEqual(body["job"]["status"], "idle")

    def test_runs_to_done(self):
        self.start(max_seconds=5)
        job = self.rig.wait_for(lambda: self.rig.job() if self.rig.job()["status"] != "running" else None, timeout=40)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["exit_code"], 0)
        self.assertGreater(job["progress"]["frames"], 0)
        self.assertGreater(job["progress"]["events"], 0)
        self.assertGreaterEqual(job["elapsed_s"], 3)
        self.assertLessEqual(len(job["log_tail"]), 20)
        self.assertIsNone(self.rig.state()["video_job"])

    def test_delete_is_409_while_running_then_ok(self):
        self.start(max_seconds=30)
        st, body, _ = self.rig.post("/api/video/%s/delete" % self.vid)
        self.assertEqual(st, 409)
        self.assertIn(self.vid + ".mp4", self.rig.files())
        self.rig.post("/api/video/stop")
        self.assertEqual(self.rig.post("/api/video/%s/delete" % self.vid)[0], 200)
        self.assertEqual(self.rig.files(), [])

    def test_running_scenario_is_stopped_first(self):
        self.assertEqual(self.rig.post("/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 1})[0], 200)
        self.assertTrue(self.rig.httpd.app.runner.running())
        self.start(max_seconds=30)
        self.assertFalse(self.rig.httpd.app.runner.running())
        snap = self.live_state("T2")
        self.assertIsNotNone(snap, "live events must be accepted once the scenario is stopped")
        self.assertIsNone(snap["scenario"])

    def test_starting_a_scenario_stops_the_video_job(self):
        self.start(max_seconds=30)
        self.assertEqual(self.rig.post("/api/scenario/start", {"scenario_id": "S1_normal_flow", "speed": 1})[0], 200)
        self.assertEqual(self.rig.job()["status"], "stopped")
        self.assertIsNone(self.rig.state()["video_job"])
        self.rig.post("/api/scenario/stop")

    def test_httpd_shutdown_alone_kills_the_child(self):
        rig = Rig(stub=True)
        vid = rig.upload_ok()
        st, _, _ = rig.post("/api/video/%s/analyze" % vid, analyze_body(max_seconds=60))
        self.assertEqual(st, 200)
        pid = rig.mgr._job["proc"].pid
        self.assertTrue(pid_alive(pid))
        rig.closed = True  # skip the polite stop in Rig.close
        rig.httpd.shutdown()
        rig.httpd.server_close()
        try:
            self.assertTrue(rig.wait_for(lambda: not pid_alive(pid), timeout=5), "child survived the server shutdown")
            self.assertIn(rig.mgr._job["status"], ("stopped", "failed"))
        finally:
            shutil.rmtree(rig.tmp, ignore_errors=True)

    def test_monitor_kills_the_child_when_the_shutdown_flag_is_set(self):
        self.start(max_seconds=60)
        pid = self.rig.mgr._job["proc"].pid
        self.rig.httpd.app.shutdown_flag.set()  # what shutdown() does first; the monitor thread must react
        self.assertTrue(self.rig.wait_for(lambda: not pid_alive(pid), timeout=5))
        self.rig.httpd.app.shutdown_flag.clear()


def pid_alive(pid):
    if os.name == "nt":  # os.kill(pid, 0) sends CTRL_C_EVENT on Windows; ask the kernel instead
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            err = ctypes.get_last_error()
            if err in (5, 87):  # ERROR_ACCESS_DENIED: it exists; ERROR_INVALID_PARAMETER: no such process
                return err == 5
            raise ctypes.WinError(err)
        try:
            res = k32.WaitForSingleObject(handle, 0)
            if res not in (0, 0x102):  # WAIT_OBJECT_0: it exited; WAIT_TIMEOUT: still running
                raise ctypes.WinError(ctypes.get_last_error())
            return res == 0x102
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie still answers signal 0; treat it as gone
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


# ---------------------------------------------------------------- direct jobs (arbitrary tiny children)

class DirectJobTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(stub=True)
        self.addCleanup(self.rig.close)

    def run_child(self, code, **kw):
        self.rig.mgr._start_process([sys.executable, "-c", code], "0123456789abcdef", "STAGED", 5)
        return self.rig.wait_for(lambda: self.rig.job() if self.rig.job()["status"] != "running" else None, timeout=20)

    def test_exit_2_is_failed_with_the_install_hint(self):
        job = self.run_child("import sys; print('[run_video] missing required package(s): cv2'); sys.exit(2)")
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["exit_code"], 2)
        self.assertIn("pip install ultralytics opencv-python", job["message"])

    def test_exit_2_without_any_output_still_has_the_hint(self):
        job = self.run_child("import sys; sys.exit(2)")
        self.assertEqual(job["status"], "failed")
        self.assertIn("pip install ultralytics opencv-python", job["message"])

    def test_other_failure_shows_the_last_log_line(self):
        job = self.run_child("import sys; print('first'); print('could not open the video'); sys.exit(1)")
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["exit_code"], 1)
        self.assertEqual(job["message"], "could not open the video")

    @unittest.skipIf(os.name == "nt", "negative exit codes for signals are POSIX only")
    def test_killed_child_is_failed(self):
        job = self.run_child("import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
        self.assertEqual(job["status"], "failed")
        self.assertLess(job["exit_code"], 0)
        self.assertIn("signal", job["message"])

    def test_exit_0_is_done_and_progress_is_parsed(self):
        job = self.run_child("print('[run_video] done: 123 frames, 456 events, max queue 3')")
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["exit_code"], 0)
        self.assertEqual(job["progress"], {"frames": 123, "events": 456})

    def test_output_is_sanitised_and_capped(self):
        code = ("import sys\n"
                "for i in range(60): print('line %d' % i)\n"
                "print('\\x1b[31mred\\x1b[0m \\x07bell\\x00nul <script>alert(1)</script> ' + 'q' * 2000)\n"
                "sys.stdout.write('no newline at the end \\x1b]0;title\\x07')\n")
        job = self.run_child(code)
        self.assertEqual(job["status"], "done")
        tail = job["log_tail"]
        self.assertLessEqual(len(tail), 20)
        for line in tail:
            self.assertLessEqual(len(line), 300)
            self.assertTrue(all(ch.isprintable() for ch in line), repr(line))
        joined = "\n".join(tail)
        self.assertNotIn("\x1b", joined)
        self.assertNotIn("line 0\n", joined)  # old lines fall out of the ring
        self.assertIn("no newline at the end", joined)
        self.assertTrue(any(line.startswith("red bellnul <script>") for line in tail), tail)

    def test_huge_output_does_not_grow_memory_without_bound(self):
        job = self.run_child("import sys\nfor i in range(20000): print('x' * 100)\n")
        self.assertEqual(job["status"], "done")
        self.assertLessEqual(len(self.rig.mgr._job["log"]), videojobs.LOG_KEEP)

    def test_second_direct_start_while_running_is_409(self):
        self.rig.mgr._start_process([sys.executable, "-c", "import time; time.sleep(30)"], "0123456789abcdef",
                                    "REAL", 5)
        with self.assertRaises(VideoError) as cm:
            self.rig.mgr._start_process([sys.executable, "-c", "pass"], "0123456789abcdef", "REAL", 5)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(self.rig.state()["video_job"]["status"], "running")
        res = self.rig.post("/api/video/stop")[1]
        self.assertEqual(res["job"]["status"], "stopped")

    def test_terminate_then_kill_for_a_child_that_ignores_sigterm(self):
        code = ("import signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('ready', flush=True)\n"
                "time.sleep(60)\n")
        self.rig.mgr._start_process([sys.executable, "-c", code], "0123456789abcdef", "REAL", 5)
        self.assertTrue(self.rig.wait_for(lambda: "ready" in self.rig.job()["log_tail"], timeout=10))
        pid = self.rig.mgr._job["proc"].pid
        t0 = time.monotonic()
        res = self.rig.post("/api/video/stop")[1]
        self.assertEqual(res["job"]["status"], "stopped")
        if os.name != "nt":  # Windows has no SIGTERM to ignore: the job object ends the child at once
            self.assertGreaterEqual(time.monotonic() - t0, 2.5)  # waited the grace period, then killed
        self.assertTrue(self.rig.wait_for(lambda: not pid_alive(pid), timeout=5))

    @unittest.skipIf(STORE_VENV, "a venv over a Store Python: the grandchild breaks away from the job object")
    def test_children_of_the_child_die_with_it(self):
        code = ("import subprocess, sys, time\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "print('grandchild', p.pid, flush=True)\n"
                "time.sleep(60)\n")
        self.rig.mgr._start_process([sys.executable, "-c", code], "0123456789abcdef", "REAL", 5)
        line = self.rig.wait_for(lambda: next((x for x in self.rig.job()["log_tail"] if x.startswith("grandchild")), None),
                                 timeout=10)
        self.assertTrue(line)
        gpid = int(line.split()[1])
        self.rig.post("/api/video/stop")
        self.assertTrue(self.rig.wait_for(lambda: not pid_alive(gpid), timeout=5))

    @unittest.skipUnless(os.name == "nt", "the kill-on-close job object is Windows only")
    @unittest.skipIf(STORE_VENV, "a venv over a Store Python: the grandchild breaks away from the job object")
    def test_windows_children_left_behind_die_when_the_child_exits(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(videojobs._JobLimits), 144 if sys.maxsize > 2 ** 32 else 112)
        code = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "print('grandchild', p.pid, flush=True)\n")
        job = self.run_child(code)
        self.assertEqual(job["status"], "done")
        gpid = int(next(x for x in job["log_tail"] if x.startswith("grandchild")).split()[1])
        self.assertTrue(self.rig.wait_for(lambda: not pid_alive(gpid), timeout=5))

    @unittest.skipUnless(os.name == "nt", "the kill-on-close job object is Windows only")
    @unittest.skipIf(STORE_VENV, "a venv over a Store Python: the grandchild breaks away from the job object")
    def test_windows_grandchild_holding_the_output_open_does_not_wedge_the_job(self):
        code = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=sys.stdout)\n"
                "print('grandchild', p.pid, flush=True)\n")
        job = self.run_child(code)
        self.assertIsNotNone(job, "job stayed 'running' while the grandchild held its output pipe")
        self.assertEqual(job["status"], "done")
        gpid = int(next(x for x in job["log_tail"] if x.startswith("grandchild")).split()[1])
        self.assertFalse(pid_alive(gpid))

    def test_stop_during_launch_never_starts_the_child(self):
        mgr = self.rig.mgr
        with mock.patch.object(mgr, "stop_scenario", lambda: mgr.stop()), mock.patch.object(videojobs.subprocess, "Popen") as popen:
            mgr._start_process([sys.executable, "-c", "pass"], "0123456789abcdef", "STAGED", 5)
        popen.assert_not_called()
        self.assertEqual(self.rig.job()["status"], "stopped")

    def test_job_view_when_idle(self):
        job = self.rig.job()
        self.assertEqual(job["status"], "idle")
        self.assertEqual(job["log_tail"], [])
        self.assertIsNone(job["progress"])
        self.assertIsNone(job["exit_code"])
        for key in ("status", "video_id", "label", "started_at", "elapsed_s", "max_seconds", "exit_code", "message",
                    "log_tail", "progress"):
            self.assertIn(key, job)


if __name__ == "__main__":
    unittest.main()
