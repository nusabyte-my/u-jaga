import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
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


class LagGuardTests(unittest.TestCase):
    def _fake_clock(self):
        clk = [1000.0]
        return clk, (lambda: clk[0]), (lambda s: clk.__setitem__(0, clk[0] + s))

    def test_pacer_lag_s(self):
        clk, now, sleep = self._fake_clock()
        pacer = rv.Pacer(enabled=True, now=now, sleep=sleep)
        self.assertEqual(pacer.lag_s(0.0), 0.0)  # before the first frame
        pacer.wait(0.0)
        clk[0] += 2.5
        self.assertAlmostEqual(pacer.lag_s(1.0), 1.5)
        self.assertEqual(pacer.lag_s(10.0), 0.0)  # not due yet is not lag
        self.assertEqual(rv.Pacer(enabled=False).lag_s(5.0), 0.0)

    def test_guard_skips_until_caught_up_then_logs_one_line_per_burst(self):
        clk, now, sleep = self._fake_clock()
        pacer = rv.Pacer(enabled=True, now=now, sleep=sleep)
        msgs = []
        guard = rv.LagGuard(pacer, max_lag_s=1.0, logger=msgs.append)
        pacer.wait(0.0)
        self.assertFalse(guard.should_skip(0.0))
        clk[0] += 1.2  # one slow inference: 1.2 s behind frame 0
        skipped = []
        t = 0.1
        while guard.should_skip(t):  # source frames arrive instantly while skipping
            skipped.append(t)
            t = round(t + 0.1, 3)
        self.assertEqual(len(skipped), guard.skipped)
        self.assertGreaterEqual(len(skipped), 6)             # 1.2 s -> under 0.5 s needs about 7 frames
        self.assertLess(pacer.lag_s(t), 0.5 + 1e-9)          # hysteresis: stops below half the limit
        self.assertEqual(len(msgs), 1)
        self.assertIn(f"skipped {len(skipped)} frames", msgs[0])

    def test_guard_disabled_with_zero_and_inactive_without_pacing(self):
        clk, now, sleep = self._fake_clock()
        pacer = rv.Pacer(enabled=True, now=now, sleep=sleep)
        pacer.wait(0.0)
        clk[0] += 50.0
        self.assertFalse(rv.LagGuard(pacer, max_lag_s=0.0).should_skip(1.0))
        unpaced = rv.Pacer(enabled=False)
        unpaced.wait(0.0)
        self.assertFalse(rv.LagGuard(unpaced, max_lag_s=1.0).should_skip(1.0))

    def _run_slow(self, *extra):
        """Stub run, paced on a fake clock, where each processed frame costs 0.35 s of 'inference'."""
        clk, now, sleep = self._fake_clock()
        orig_pacer, orig_process = rv.Pacer, rv.Pipeline.process
        events = []

        def slow_process(pipe, frame, detections=None, age_ms=0.0):
            out = orig_process(pipe, frame, detections, age_ms)
            clk[0] += 0.35
            return out

        args = rv.build_parser().parse_args(["--stub", "--max-seconds", "20", "--t0", str(T0), "--server",
                                             "http://127.0.0.1:9", *extra])
        err = io.StringIO()
        with mock.patch.object(rv, "Pacer", lambda enabled=True: orig_pacer(enabled=enabled, now=now, sleep=sleep)), \
                mock.patch.object(rv.Pipeline, "process", slow_process), mock.patch("sys.stderr", err):
            rc = rv.run(args, sink=events.extend)
        self.assertEqual(rc, 0)
        ages = [e["age_ms"] for e in events if e["type"] == "camera_status"]
        return max(ages), err.getvalue()

    def test_slow_detector_does_not_grow_age_without_bound(self):
        worst, err = self._run_slow()
        self.assertLess(worst, 1500, "age_ms must stay near max-lag-s when frames are skipped")
        m = re.search(r"done: (\d+) frames, (\d+) events.*, frames skipped (\d+)$", err.strip().splitlines()[-1])
        self.assertTrue(m, err)
        frames, skipped = int(m.group(1)), int(m.group(3))
        self.assertGreater(skipped, 0)
        self.assertEqual(frames + skipped, 200)
        self.assertIn("skipped", err)

    def test_without_the_guard_the_same_run_goes_stale(self):
        worst, err = self._run_slow("--max-lag-s", "0")
        self.assertGreater(worst, 3000)  # past the server's STALE threshold
        self.assertTrue(err.strip().splitlines()[-1].endswith("frames skipped 0"))


class FrameTimeTests(unittest.TestCase):
    def test_uses_container_timestamp_when_monotonic(self):
        self.assertAlmostEqual(rv.choose_frame_time(5, 30.0, 190.0, 0.15), 0.19)  # VFR: not 5/30

    def test_falls_back_to_index_over_fps(self):
        self.assertAlmostEqual(rv.choose_frame_time(30, 30.0, None, 0.9), 1.0)
        for bad in (float("nan"), float("inf"), -1.0, "x"):
            self.assertAlmostEqual(rv.choose_frame_time(30, 30.0, bad, 0.9), 1.0, msg=repr(bad))

    def test_backend_reporting_zero_every_frame_falls_back(self):
        prev, out = None, []
        for i in range(4):
            prev = rv.choose_frame_time(i, 25.0, 0.0, prev)
            out.append(prev)
        self.assertEqual(out, [0.0, 0.04, 0.08, 0.12])

    def test_non_monotonic_position_is_rejected_and_result_never_goes_back(self):
        self.assertAlmostEqual(rv.choose_frame_time(20, 30.0, 100.0, 0.5), 20 / 30)  # pos 0.1 s is behind prev: use idx/fps
        # idx/fps (0.1 s) is also behind prev 0.5, so it steps forward by one frame instead
        self.assertAlmostEqual(rv.choose_frame_time(3, 30.0, 100.0, 0.5), 0.5 + 1 / 30)

    def test_first_frame_may_be_time_zero(self):
        self.assertEqual(rv.choose_frame_time(0, 30.0, 0.0, None), 0.0)


class ClockSyncTests(unittest.TestCase):
    def test_offset_formula_with_fake_clocks(self):
        with _receiver.Receiver(ping_clock=lambda: 1105.0) as rx:
            offset, rtt = rv.estimate_clock_offset(rx.url, wall=lambda: 1000.0)
        self.assertGreaterEqual(rtt, 0.0)
        self.assertAlmostEqual(offset, 105.0 - rtt / 2.0, places=6)

    def test_skewed_server_clock_is_estimated_and_logged(self):
        msgs = []
        with _receiver.Receiver(ping_clock=lambda: time.time() + 100.0) as rx:
            off = rv.sync_clock(rx.url, logger=msgs.append)
        self.assertAlmostEqual(off, 100.0, delta=0.5)
        self.assertTrue(any("clock sync:" in m and "rtt" in m for m in msgs))
        self.assertTrue(any("WARNING" in m for m in msgs), "offset above 2 s must warn")

    def test_small_offset_does_not_warn(self):
        msgs = []
        with _receiver.Receiver(ping_clock=lambda: time.time() - 0.4) as rx:
            off = rv.sync_clock(rx.url, logger=msgs.append)
        self.assertAlmostEqual(off, -0.4, delta=0.3)
        self.assertFalse(any("WARNING" in m for m in msgs))

    def test_failures_fall_back_to_zero_with_a_message(self):
        cases = {
            "no route": _receiver.Receiver(ping_clock=None),
            "server error": _receiver.Receiver(ping_clock=lambda: 1.0, ping_status=500),
            "garbage ts": _receiver.Receiver(ping_clock=lambda: "soon"),
        }
        for name, rx in cases.items():
            msgs = []
            with rx:
                self.assertEqual(rv.sync_clock(rx.url, logger=msgs.append), 0.0, name)
            self.assertEqual(len(msgs), 1, name)
            self.assertIn("clock sync failed", msgs[0])
        msgs = []
        self.assertEqual(rv.sync_clock(_receiver.closed_port_url(), logger=msgs.append, timeout=1.0), 0.0)
        self.assertIn("clock sync failed", msgs[0])

    def _first_ts(self, rx, *extra):
        events = []
        args = rv.build_parser().parse_args(["--stub", "--no-pace", "--max-seconds", "2", "--server", rx.url, *extra])
        with mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(rv.run(args, sink=events.extend), 0)
        return events[0]["ts"], err.getvalue()

    def test_run_applies_offset_to_event_timestamps(self):
        with _receiver.Receiver(ping_clock=lambda: time.time() + 100.0) as rx:
            ts, err = self._first_ts(rx, "--sync-clock")
        self.assertAlmostEqual(ts, time.time() + 100.0, delta=3.0)
        self.assertIn("clock sync:", err)

    def test_run_can_disable_sync_and_explicit_t0_wins(self):
        with _receiver.Receiver(ping_clock=lambda: time.time() + 100.0) as rx:
            ts, _ = self._first_ts(rx, "--no-sync-clock")
            self.assertAlmostEqual(ts, time.time(), delta=3.0)
            self.assertEqual(rx.pings, 0)
            ts, err = self._first_ts(rx, "--sync-clock", "--t0", str(T0))
            self.assertEqual(ts, T0)
            self.assertIn("--t0 given", err)

    def test_run_survives_a_failed_ping(self):
        with _receiver.Receiver(ping_clock=None) as rx:
            ts, err = self._first_ts(rx, "--sync-clock")
        self.assertAlmostEqual(ts, time.time(), delta=3.0)
        self.assertIn("clock sync failed", err)

    def test_cli_posting_syncs_by_default(self):
        with _receiver.Receiver(ping_clock=lambda: time.time() + 50.0) as rx:
            r = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--no-pace", "--server", rx.url,
                                "--max-seconds", "2"], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(rx.pings, 1)
            self.assertAlmostEqual(rx.events[0]["ts"], time.time() + 50.0, delta=5.0)
            self.assertIn("clock sync:", r.stderr)
            r = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--no-pace", "--server", rx.url,
                                "--max-seconds", "2", "--no-sync-clock"], capture_output=True, text=True, timeout=60)
            self.assertEqual(rx.pings, 1)  # unchanged

    def test_dry_run_does_not_ping_by_default(self):
        with _receiver.Receiver(ping_clock=lambda: time.time()) as rx:
            r = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--no-pace", "--dry-run", "--server", rx.url,
                                "--max-seconds", "2"], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(rx.pings, 0)


class SignalWarningTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--no-pace", "--dry-run", "--max-seconds", "2",
                               *args], capture_output=True, text=True, timeout=60)

    def test_warns_once_when_no_signal_file(self):
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("red-light guard is OFF"), 1)
        self.assertIn("WARNING", r.stderr)
        self.assertIn("false incident", r.stderr)

    def test_no_warning_with_signal_file(self):
        with tempfile.TemporaryDirectory() as d:
            sig = os.path.join(d, "s.json")
            write_json(sig, [[0, "green"]])
            r = self.run_cli("--signal-file", sig)
        self.assertNotIn("red-light guard", r.stderr)


class DoneLineTests(unittest.TestCase):
    def test_done_line_keeps_the_prefix_the_server_parses(self):
        r = subprocess.run([sys.executable, RUN_VIDEO, "--stub", "--no-pace", "--dry-run", "--max-seconds", "5"],
                           capture_output=True, text=True, timeout=60)
        last = r.stderr.strip().splitlines()[-1]
        # same pattern as ujaga/videojobs.py _DONE_RE
        m = re.search(r"done:\s*(\d+)\s+frames,\s*(\d+)\s+events", last)
        self.assertTrue(m, last)
        self.assertTrue(last.startswith("[run_video] done: "))
        self.assertTrue(last.endswith("frames skipped 0"))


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
