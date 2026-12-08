import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import _setup_path
import _receiver
import evidence as evmod
import run_video as rv
import stub_source as ss
import tracking_utils as tu

T0 = 1765000000.0
RUN_VIDEO = os.path.join(_setup_path.VISION_DIR, "run_video.py")


def make_pipeline(**kw):
    zones, meta, cfg = tu.load_site(_setup_path.SCENARIOS)
    h, hi = ss.sample_calibration()
    return rv.Pipeline(h, hi, zones, meta, cfg, t0=T0, **kw)


def stub_events(**kw):
    pipe = make_pipeline(**kw.pop("pipe", {}))
    out = []
    for frame in ss.StubSource(**kw).frames():
        out += pipe.process(frame)
    return pipe, out


def write_json(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh)


class FakeBackend:
    def __init__(self):
        self.snaps = 0
        self.clips = 0

    def write_snapshot(self, path, frame, ann):
        self.snaps += 1
        with open(path, "wb") as fh:
            fh.write(b"x")
        return True

    def write_clip(self, path, frames, fps, ann):
        self.clips += 1
        return True


class EventBuildingTests(unittest.TestCase):
    def test_track_update_shape(self):
        _pipe, events = stub_events()
        tus = [e for e in events if e["type"] == "track_update"]
        self.assertGreater(len(tus), 1000)
        for e in tus:
            self.assertEqual(set(e) - {"zone"}, {"type", "camera_id", "ts", "track_id", "x", "y", "speed_kmh", "source"})
            self.assertEqual(e["source"], "video")
            self.assertEqual(e["camera_id"], "cam-1")
            self.assertIsInstance(e["track_id"], int)
            self.assertGreaterEqual(e["ts"], T0)
            self.assertGreaterEqual(e["speed_kmh"], 0.0)
        # events are JSON-serialisable and ts is epoch seconds
        json.dumps(events)

    def test_footage_label_is_declared_on_events(self):
        # The server derives its tier from the event itself, so REAL/STAGED must be stamped on every track_update.
        for label, tier_label in (("REAL", "REAL"), ("STAGED", "STAGED")):
            _pipe, events = stub_events(pipe={"footage_label": label})
            tus = [e for e in events if e["type"] == "track_update"]
            self.assertTrue(tus)
            self.assertTrue(all(e.get("label") == tier_label for e in tus), label)

    def test_synthetic_or_unlabelled_footage_declares_nothing(self):
        for label in ("SYNTHETIC", "UNLABELLED"):
            _pipe, events = stub_events(pipe={"footage_label": label})
            tus = [e for e in events if e["type"] == "track_update"]
            self.assertTrue(all("label" not in e for e in tus), label)
    def test_parked_car_reported_stationary_in_access_zone(self):
        _pipe, events = stub_events()
        car2 = [e for e in events if e["type"] == "track_update" and e["track_id"] == 2]
        tail = car2[-50:]
        self.assertTrue(all(e["zone"] == "access_zone" and e["speed_kmh"] == 0.0 for e in tail))
        self.assertAlmostEqual(tail[-1]["y"], 50.0, delta=0.6)
        self.assertAlmostEqual(tail[-1]["ts"] - T0, 44.9, places=2)

    def test_moving_car_speed_near_31(self):
        _pipe, events = stub_events()
        car1 = [e for e in events if e["type"] == "track_update" and e["track_id"] == 1]
        mid = [e["speed_kmh"] for e in car1[10:40]]
        self.assertAlmostEqual(sum(mid) / len(mid), 31.0, delta=3.0)

    def test_queue_counted(self):
        pipe, _ = stub_events()
        self.assertEqual(pipe.max_queue, 4)

    def test_camera_status_once_per_second(self):
        _pipe, events = stub_events(duration_s=10)
        cs = [e for e in events if e["type"] == "camera_status"]
        self.assertEqual(len(cs), 10)
        self.assertEqual(cs[0], {"type": "camera_status", "ts": T0, "camera_id": "cam-1", "age_ms": 0})

    def test_age_ms_passed_through(self):
        pipe = make_pipeline()
        frame = next(iter(ss.StubSource().frames()))
        events = pipe.process(frame, age_ms=123.4)
        self.assertEqual([e["age_ms"] for e in events if e["type"] == "camera_status"], [123])

    def test_signal_phase_events(self):
        _pipe, events = stub_events(pipe={"signal_schedule": [(0, "green"), (4.0, "red")]}, duration_s=8)
        sig = [e for e in events if e["type"] == "signal_phase"]
        self.assertEqual(sig, [{"type": "signal_phase", "ts": T0, "phase": "green"},
                               {"type": "signal_phase", "ts": T0 + 4.0, "phase": "red"}])

    def test_points_outside_site_are_dropped(self):
        pipe = make_pipeline()
        frame = tu.FrameData(0, 0.0, [tu.Detection(5, (-5000, -5000, -4990, -4990))])
        self.assertEqual([e for e in pipe.process(frame) if e["type"] == "track_update"], [])

    def test_id_switch_keeps_one_stable_id_for_the_parked_car(self):
        pipe, events = stub_events(id_switch=True)
        ids = {e["track_id"] for e in events
               if e["type"] == "track_update" and e.get("zone") == "access_zone" and e["speed_kmh"] == 0.0}
        self.assertEqual(ids, {2})  # not 102: the stitcher kept the original stable id
        self.assertEqual(len(pipe.tracks.stitched), 1)

    def test_signal_file_loader(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sig.json")
            write_json(p, [[10, "Red"], [0, "green"]])
            self.assertEqual(rv.load_signal_schedule(p), [(0.0, "green"), (10.0, "red")])
            write_json(p, [[0, "amber"]])
            with self.assertRaises(ValueError):
                rv.load_signal_schedule(p)

    def test_class_filter_parsing(self):
        self.assertEqual(rv.parse_class_filter(None, False), ["car", "motorcycle", "bus", "truck"])
        self.assertIsNone(rv.parse_class_filter(None, True))
        self.assertEqual(rv.parse_class_filter("car, 7", False), ["car", 7])


class EvidenceTriggerTests(unittest.TestCase):
    def test_dwell_triggers_one_snapshot_and_frame_ref(self):
        with tempfile.TemporaryDirectory() as d:
            be = FakeBackend()
            rec = evmod.EvidenceRecorder(d, fps=10, backend=be)
            pipe = make_pipeline(recorder=rec, footage_label="SYNTHETIC")
            refs = []
            for frame in ss.StubSource().frames():
                frame.image = f"img{frame.index}"  # fake image objects, no cv2
                refs += [e for e in pipe.process(frame) if e["type"] == "frame_ref"]
            rec.flush()
            self.assertEqual(len(refs), 1)
            self.assertRegex(refs[0]["uri"], r"^/evidence/access_zone-2-\d+-1\.jpg$")
            self.assertEqual(refs[0]["camera_id"], "cam-1")
            self.assertEqual(be.snaps, 1)
            self.assertEqual(be.clips, 1)
            self.assertEqual(len(pipe.evidence_triggers), 1)
            # dwell limit is obstruction_dwell_s = 20 s; car stops at about 9 s
            self.assertGreaterEqual(pipe.evidence_triggers[0][0] - T0, 20.0)

    def test_stub_mode_has_no_frames_so_no_file_but_trigger_is_recorded(self):
        pipe, events = stub_events()
        self.assertEqual(len(pipe.evidence_triggers), 1)
        self.assertFalse([e for e in events if e["type"] == "frame_ref"])


class PosterTests(unittest.TestCase):
    EVENTS = [{"type": "signal_phase", "ts": 1.0, "phase": "green"},
              {"type": "track_update", "camera_id": "cam-1", "ts": 1.0, "track_id": 1, "x": 43.0, "y": 60.0,
               "speed_kmh": 0.0, "zone": "queue_zone", "source": "video"}]

    def test_posts_json_list_to_api_ingest(self):
        with _receiver.Receiver() as rx:
            p = rv.Poster(rx.url, logger=lambda m: None)
            self.assertTrue(p.send(self.EVENTS))
        path, ctype, batch = rx.requests[0]
        self.assertEqual(path, "/api/ingest")
        self.assertEqual(ctype, "application/json")
        self.assertEqual(batch, self.EVENTS)
        self.assertEqual(p.sent, 2)

    def test_large_batches_are_chunked(self):
        with _receiver.Receiver() as rx:
            p = rv.Poster(rx.url, logger=lambda m: None)
            p.send([self.EVENTS[1]] * 450)
        self.assertEqual([len(b) for _p, _c, b in rx.requests], [200, 200, 50])

    def test_retries_through_a_transient_failure(self):
        sleeps = []
        with _receiver.Receiver(fail_first=2) as rx:
            p = rv.Poster(rx.url, retries=2, backoff_s=0.01, sleep=sleeps.append, logger=lambda m: None)
            self.assertTrue(p.send(self.EVENTS))
        self.assertEqual(p.sent, 2)
        self.assertEqual(len(sleeps), 2)
        self.assertFalse(p.down)

    def test_server_down_buffers_warns_once_and_recovers(self):
        msgs = []
        url = _receiver.closed_port_url()
        p = rv.Poster(url, retries=1, backoff_s=0.0, sleep=lambda s: None, timeout=1.0, logger=msgs.append)
        self.assertFalse(p.send(self.EVENTS))
        self.assertFalse(p.send(self.EVENTS))
        self.assertEqual(len(p.pending), 4)
        self.assertEqual(len(msgs), 1)
        self.assertIn("unreachable", msgs[0])
        self.assertIn(url, msgs[0])
        self.assertIn("python3 run.py", msgs[0])
        # same port, now with a server
        port = int(url.rsplit(":", 1)[1])
        from http.server import ThreadingHTTPServer
        rx = _receiver.Receiver()
        rx.httpd.server_close()
        rx.httpd = ThreadingHTTPServer(("127.0.0.1", port), rx.httpd.RequestHandlerClass)
        import threading
        rx.thread = threading.Thread(target=rx.httpd.serve_forever, daemon=True)
        with rx:
            self.assertTrue(p.send([]))
        self.assertEqual(p.sent, 4)
        self.assertEqual(p.pending, [])
        self.assertTrue(any("reachable again" in m for m in msgs))

    def test_buffer_is_bounded(self):
        p = rv.Poster(_receiver.closed_port_url(), retries=0, max_pending=3, sleep=lambda s: None,
                      timeout=0.5, logger=lambda m: None)
        p.send([self.EVENTS[1]] * 5)
        self.assertEqual(len(p.pending), 3)
        self.assertEqual(p.dropped, 2)

    def test_client_error_drops_batch(self):
        msgs = []
        with _receiver.Receiver(reject_with=400) as rx:
            p = rv.Poster(rx.url, logger=msgs.append)
            self.assertTrue(p.send(self.EVENTS))
        self.assertEqual(p.dropped, 2)
        self.assertEqual(p.pending, [])
        self.assertTrue(any("rejected" in m for m in msgs))


class PacerTests(unittest.TestCase):
    def test_paces_to_real_time(self):
        clock = [100.0]
        slept = []

        def sleep(s):
            slept.append(s)
            clock[0] += s

        pacer = rv.Pacer(enabled=True, now=lambda: clock[0], sleep=sleep)
        due0 = pacer.wait(0.0)
        clock[0] += 0.03          # processing took 30 ms
        pacer.wait(0.1)
        self.assertAlmostEqual(slept[0], 0.07, places=6)
        self.assertAlmostEqual(pacer.age_ms(due0), 100.0, places=3)  # 100 ms behind the first frame's due time

    def test_no_pace_never_sleeps_and_reports_zero_age(self):
        pacer = rv.Pacer(enabled=False, sleep=lambda s: self.fail("slept"))
        due = pacer.wait(5.0)
        self.assertEqual(pacer.age_ms(due), 0.0)

    def test_falling_behind_shows_up_as_age(self):
        clock = [0.0]
        pacer = rv.Pacer(enabled=True, now=lambda: clock[0], sleep=lambda s: None)
        pacer.wait(0.0)
        due = pacer.wait(1.0)
        clock[0] = 1.5
        self.assertAlmostEqual(pacer.age_ms(due), 500.0)


class EndToEndTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, RUN_VIDEO, *args], capture_output=True, text=True, timeout=120)

    def test_dry_run_prints_json_lines(self):
        r = self.run_cli("--stub", "--no-pace", "--dry-run", "--t0", str(T0), "--max-seconds", "12")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertGreater(len(lines), 100)
        types = set()
        for line in lines:
            ev = json.loads(line)
            types.add(ev["type"])
        self.assertEqual(types, {"camera_status", "track_update"})
        self.assertIn("done:", r.stderr)
        # deterministic: second run is byte-identical
        r2 = self.run_cli("--stub", "--no-pace", "--dry-run", "--t0", str(T0), "--max-seconds", "12")
        self.assertEqual(r.stdout, r2.stdout)

    def test_stub_posts_to_receiver(self):
        with _receiver.Receiver() as rx:
            r = self.run_cli("--stub", "--no-pace", "--server", rx.url, "--t0", str(T0), "--max-seconds", "10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(rx.requests)
        for path, _c, _b in rx.requests:
            self.assertEqual(path, "/api/ingest")
        dry = self.run_cli("--stub", "--no-pace", "--dry-run", "--t0", str(T0), "--max-seconds", "10")
        self.assertEqual(rx.events, [json.loads(l) for l in dry.stdout.splitlines()])

    def test_stub_with_server_down_still_exits_zero_with_message(self):
        r = self.run_cli("--stub", "--no-pace", "--server", _receiver.closed_port_url(), "--max-seconds", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("unreachable", r.stderr)

    def test_signal_file_in_cli(self):
        with tempfile.TemporaryDirectory() as d:
            sig = os.path.join(d, "s.json")
            write_json(sig, [[0, "green"], [3, "red"]])
            r = self.run_cli("--stub", "--no-pace", "--dry-run", "--t0", str(T0), "--max-seconds", "5",
                             "--signal-file", sig)
        phases = [json.loads(l) for l in r.stdout.splitlines() if '"signal_phase"' in l]
        self.assertEqual([p["phase"] for p in phases], ["green", "red"])

    def test_missing_dependencies_exit_2(self):
        with mock.patch.object(rv, "check_dependencies", return_value=["cv2", "ultralytics"]):
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc = rv.main(["--video", "x.mp4", "--calib", "c.json"])
        self.assertEqual(rc, 2)
        self.assertIn("pip install ultralytics opencv-python", err.getvalue())
        self.assertIn("cv2", err.getvalue())

    def test_missing_dependencies_exit_2_for_real_in_this_sandbox(self):
        if not rv.check_dependencies():
            self.skipTest("cv2 and ultralytics are installed here")
        r = self.run_cli("--video", "x.mp4", "--calib", "c.json", "--dry-run")
        self.assertEqual(r.returncode, 2)
        self.assertIn("missing required package", r.stderr)

    def test_stub_ignores_missing_dependencies(self):
        with mock.patch.object(rv, "check_dependencies", return_value=["cv2"]):
            with mock.patch("sys.stdout", io.StringIO()):
                rc = rv.main(["--stub", "--no-pace", "--dry-run", "--max-seconds", "2"])
        self.assertEqual(rc, 0)

    def test_bad_calib_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "c.json")
            write_json(bad, {"image_points": [[0, 0], [1, 1], [2, 2], [3, 3]],
                             "site_points": [[0, 0], [1, 0], [1, 1], [0, 1]]})
            r = self.run_cli("--stub", "--no-pace", "--dry-run", "--calib", bad)
        self.assertEqual(r.returncode, 2)
        self.assertIn("collinear", r.stderr)


if __name__ == "__main__":
    unittest.main()
