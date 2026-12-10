"""Regression tests for the findings of the 8 Dec security review (stdlib only)."""
import http.client
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import tests.helpers as h
from ujaga import server
from ujaga.engine import Engine


def live_engine():
    eng = Engine(h.cfg())
    eng.reset()
    return eng


class IngestHardeningTests(unittest.TestCase):
    """Bad events must be rejected up front, never poison later snapshots."""

    def setUp(self):
        self.eng = live_engine()
        self.eng.live = True

    def reject(self, ev):
        with self.assertRaises(ValueError):
            self.eng.ingest(ev)

    def ok_snapshot(self):
        snap = self.eng.snapshot()  # in live mode this evaluates every call; it must not raise
        self.assertIn("state", snap)

    def test_mixed_type_camera_ids_cannot_break_snapshot(self):
        now = time.time()
        self.eng.ingest({"type": "camera_status", "camera_id": "cam-1", "age_ms": 0, "ts": now})
        self.reject({"type": "camera_status", "camera_id": 5, "age_ms": 0, "ts": now})
        self.ok_snapshot()

    def test_id_types_and_lengths(self):
        now = time.time()
        self.reject({"type": "sensor_speed", "sensor_id": ["x"], "speed_kmh": 10, "ts": now})
        self.reject({"type": "camera_status", "camera_id": "x" * 65, "age_ms": 0, "ts": now})
        self.reject({"type": "track_update", "camera_id": "c", "track_id": True, "x": 1, "y": 1,
                     "speed_kmh": 1, "ts": now})
        self.reject({"type": "track_update", "camera_id": "c", "track_id": {"a": 1}, "x": 1, "y": 1,
                     "speed_kmh": 1, "ts": now})
        self.eng.ingest({"type": "track_update", "camera_id": "c", "track_id": "abc", "x": 43, "y": 70,
                         "speed_kmh": 20, "ts": now})
        self.eng.ingest({"type": "track_update", "camera_id": "c", "track_id": 7, "x": 43, "y": 72,
                         "speed_kmh": 20, "ts": now})
        self.ok_snapshot()

    def test_huge_pedestrian_count_rejected(self):
        self.reject({"type": "pedestrians", "zone": "crossing_zone", "count": 10 ** 400, "ts": time.time()})
        self.reject({"type": "pedestrians", "zone": "crossing_zone", "count": -1, "ts": time.time()})
        self.reject({"type": "pedestrians", "zone": "crossing_zone", "count": 1001, "ts": time.time()})
        self.eng.ingest({"type": "pedestrians", "zone": "crossing_zone", "count": 3, "ts": time.time()})

    def test_future_timestamp_rejected_in_live_mode(self):
        self.reject({"type": "sensor_speed", "sensor_id": "r", "speed_kmh": 30, "ts": time.time() + 1e6})
        self.eng.ingest({"type": "sensor_speed", "sensor_id": "r", "speed_kmh": 30, "ts": time.time() + 1.0})

    def test_future_timestamp_cannot_blind_the_camera(self):
        now = time.time()
        self.reject({"type": "track_update", "camera_id": "cam-1", "track_id": 1, "x": 43, "y": 70,
                     "speed_kmh": 0, "ts": now + 1e6})
        self.eng.ingest({"type": "track_update", "camera_id": "cam-1", "track_id": 2, "x": 43, "y": 70,
                         "speed_kmh": 0, "ts": now})
        self.assertTrue(any(v["track_id"] == 2 for v in self.eng.snapshot()["vehicles"]))

    def test_negative_or_absurd_age_rejected(self):
        now = time.time()
        self.reject({"type": "camera_status", "camera_id": "cam-1", "age_ms": -1e12, "ts": now})
        self.reject({"type": "camera_status", "camera_id": "cam-1", "age_ms": 1e12, "ts": now})

    def test_state_is_bounded(self):
        now = time.time()
        for i in range(2000):
            self.eng.ingest({"type": "track_update", "camera_id": "cam-1", "track_id": i, "x": 43,
                             "y": 60 + (i % 30) * 0.1, "speed_kmh": 20, "ts": now})
        self.assertLessEqual(len(self.eng._tracks), 500)
        for i in range(200):
            try:
                self.eng.ingest({"type": "sensor_speed", "sensor_id": "s%d" % i, "speed_kmh": 5, "ts": now})
            except ValueError:
                pass
        self.assertLessEqual(len(self.eng._sensors), 64)
        for i in range(200):
            try:
                self.eng.ingest({"type": "camera_status", "camera_id": "c%d" % i, "age_ms": 0, "ts": now})
            except ValueError:
                pass
        self.assertLessEqual(len(self.eng._cams), 64)
        self.ok_snapshot()


class HttpHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.create_server("127.0.0.1", 0, h.cfg())
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            parsed = json.loads(payload.decode() or "null")
        except ValueError:
            parsed = payload
        return resp.status, parsed, resp

    def test_unknown_host_header_refused(self):
        st, body, _ = self.raw("GET", "/api/site", headers={"Host": "evil.example"})
        self.assertEqual(st, 421)
        st, _, _ = self.raw("GET", "/api/site", headers={"Host": "localhost:%d" % self.port})
        self.assertEqual(st, 200)
        st, _, _ = self.raw("GET", "/api/site", headers={"Host": "192.168.1.20:8765"})
        self.assertEqual(st, 200)
        st, _, _ = self.raw("GET", "/api/site", headers={"Host": "laptop.local:8765"})
        self.assertEqual(st, 200)

    def test_render_public_name_allowed_only_when_render_sets_it(self):
        name = "u-jaga.onrender.com"
        st, _, _ = self.raw("GET", "/api/site", headers={"Host": name})
        self.assertEqual(st, 421)   # not on Render: still refused
        with mock.patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": name}):
            st, _, _ = self.raw("GET", "/api/site", headers={"Host": name})
            self.assertEqual(st, 200)
            st, _, _ = self.raw("GET", "/api/site", headers={"Host": "evil.onrender.com"})
            self.assertEqual(st, 421)   # only the service's own name, not any onrender.com name
            st, _, _ = self.raw("POST", "/api/scenario/stop", {}, {"Origin": "https://" + name, "Host": name})
            self.assertEqual(st, 200)   # the console's own buttons work behind Render's HTTPS proxy
        with mock.patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": ""}):
            st, _, _ = self.raw("GET", "/api/site", headers={"Host": ""})
            self.assertEqual(st, 421)   # an empty setting never matches an empty Host

    def test_cross_origin_post_refused_same_origin_allowed(self):
        host = "127.0.0.1:%d" % self.port
        st, body, _ = self.raw("POST", "/api/scenario/stop", {}, {"Origin": "http://evil.example", "Host": host})
        self.assertEqual(st, 403)
        st, _, _ = self.raw("POST", "/api/scenario/stop", {}, {"Origin": "http://" + host, "Host": host})
        self.assertEqual(st, 200)
        st, _, _ = self.raw("POST", "/api/scenario/stop", {}, {"Host": host})  # scripts send no Origin
        self.assertEqual(st, 200)

    def test_text_plain_cross_site_form_post_refused(self):
        host = "127.0.0.1:%d" % self.port
        st, _, _ = self.raw("POST", "/api/incident/INC-001/action", b'{"action":"confirm"}',
                            {"Origin": "https://evil.example", "Content-Type": "text/plain", "Host": host})
        self.assertEqual(st, 403)

    def test_dev_folder_not_served(self):
        for p in ("/dev/shot.html", "/dev/mock-server.mjs", "/dev/fixtures/site.json", "/%64ev/shot.html"):
            st, _, _ = self.raw("GET", p)
            self.assertEqual(st, 404, p)

    def test_security_headers(self):
        _, _, resp = self.raw("GET", "/api/site")
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("frame-ancestors 'none'", resp.getheader("Content-Security-Policy"))

    def test_deeply_nested_json_is_a_400_not_a_500(self):
        st, body, _ = self.raw("POST", "/api/ingest", b"[" * 100000 + b"]" * 100000)
        self.assertEqual(st, 400)

    def test_500_does_not_echo_exception_text(self):
        st, body, _ = self.raw("GET", "/evidence/a%00b")
        self.assertEqual(st, 400)

    def test_eval_repeat_cap(self):
        st, _, _ = self.raw("POST", "/api/eval/run", {"repeat": 51})
        self.assertEqual(st, 400)
        st, _, _ = self.raw("POST", "/api/eval/run", {"repeat": 2})
        self.assertEqual(st, 200)

    def test_poison_ingest_over_http_does_not_break_state(self):
        now = time.time()
        self.raw("POST", "/api/scenario/stop", {})
        st, _, _ = self.raw("POST", "/api/ingest", {"type": "camera_status", "camera_id": "cam-1", "age_ms": 0, "ts": now})
        self.assertEqual(st, 200)
        st, _, _ = self.raw("POST", "/api/ingest", {"type": "camera_status", "camera_id": 5, "age_ms": 0, "ts": now})
        self.assertEqual(st, 400)
        st, snap, _ = self.raw("GET", "/api/state")
        self.assertEqual(st, 200)
        self.raw("POST", "/api/scenario/stop", {})

    def test_stream_limit_is_enforced(self):
        socks = []
        try:
            statuses = []
            for _ in range(20):
                c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
                c.request("GET", "/api/stream")
                r = c.getresponse()
                statuses.append(r.status)
                socks.append(c)
            self.assertIn(503, statuses)
            self.assertGreaterEqual(statuses.count(200), 1)
        finally:
            for c in socks:
                c.close()
            time.sleep(0.3)
        # slots are released after clients leave
        st, _, _ = self.raw("GET", "/api/state")
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
