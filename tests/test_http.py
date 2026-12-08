import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import tests.helpers as h
from ujaga import server


class HttpSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.create_server("127.0.0.1", 0, h.cfg())
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.post("/api/scenario/stop", {})

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode() or "null"), r.headers
        except urllib.error.HTTPError as e:
            body = json.loads(e.read().decode() or "null")
            e.close()
            return e.code, body, e.headers

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body if body is not None else {})

    def test_site_and_scenarios(self):
        st, site, hdr = self.get("/api/site")
        self.assertEqual(st, 200)
        self.assertEqual(hdr["Access-Control-Allow-Origin"], "*")
        self.assertIn("access_zone", site["site"]["zones"])
        self.assertEqual(site["config"]["baseline_speed_kmh"], 31)
        st, scs, _ = self.get("/api/scenarios")
        self.assertEqual([s["id"] for s in scs], [s["id"] for s in h.cfg().scenarios])
        self.assertEqual(set(scs[0]), {"id", "stage", "title", "duration_s", "demonstrates"})

    def test_full_s2_flow(self):
        st, res, _ = self.post("/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 40})
        self.assertEqual((st, res), (200, {"ok": True}))
        snap = None
        deadline = time.time() + 15
        while time.time() < deadline:
            _, snap, _ = self.get("/api/state")
            if snap["state"] == "INCIDENT":
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertEqual(snap["label"], "SYNTHETIC")
        self.assertEqual(snap["scenario"]["id"], "S2_stalled_vehicle")
        iid = snap["incident"]["id"]
        self.assertFalse(self.get("/api/marshal")[1]["active"])
        act = "/api/incident/%s/action" % iid
        self.assertEqual(self.post(act, {"action": "approve_diversion"})[0], 409)
        self.assertEqual(self.post(act, {"action": "confirm"})[0], 200)
        st, res, _ = self.post(act, {"action": "approve_diversion"})
        self.assertEqual(st, 200)
        self.assertEqual(res["incident"]["state"], "RESPONSE")
        self.assertFalse(self.get("/api/marshal")[1]["active"])
        self.assertEqual(self.post(act, {"action": "dispatch_marshals"})[0], 200)
        _, m, _ = self.get("/api/marshal")
        self.assertTrue(m["active"])
        self.assertEqual(m["incident_id"], iid)
        self.assertTrue(m["route"]["turns"])
        self.assertTrue(m["stand_points"])
        st, res, _ = self.post(act, {"action": "clear"})
        self.assertEqual((st, res["incident"]["state"]), (200, "CLEARED"))
        self.assertFalse(self.get("/api/marshal")[1]["active"])
        self.assertEqual(self.get("/api/state")[1]["state"], "CLEARED")

    def test_errors(self):
        self.assertEqual(self.post("/api/scenario/start", {"scenario_id": "nope"})[0], 404)
        self.assertEqual(self.post("/api/scenario/start", {})[0], 400)
        self.assertEqual(self.post("/api/scenario/start", {"scenario_id": "S1_normal_flow", "speed": "fast"})[0], 400)
        self.assertEqual(self.call("POST", "/api/scenario/start", raw=b"{bad json")[0], 400)
        self.assertEqual(self.get("/api/nothing")[0], 404)
        self.assertEqual(self.call("GET", "/api/ingest")[0], 405)
        self.assertEqual(self.post("/api/incident/INC-001/action", {"action": "confirm"})[0], 404)
        self.assertEqual(self.post("/api/incident/INC-001/action", {"action": "x"})[0], 400)
        self.assertEqual(self.post("/api/eval/run", {"repeat": 0})[0], 400)
        self.assertEqual(self.get("/../etc/passwd")[0], 404)
        self.assertEqual(self.get("/evidence/..%2f..%2fREADME.md")[0], 404)

    def test_options_cors(self):
        req = urllib.request.Request(self.base + "/api/state", method="OPTIONS")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 204)
            self.assertEqual(r.headers["Access-Control-Allow-Origin"], "*")

    def test_ingest_live_events_and_validation(self):
        t = time.time()
        st, res, _ = self.post("/api/ingest", [
            {"type": "track_update", "camera_id": "cam-9", "ts": t, "track_id": 1, "x": 43, "y": 50, "speed_kmh": 0.3,
             "source": "video"},
            {"type": "frame_ref", "ts": t, "camera_id": "cam-9", "uri": "evidence/a.jpg"}])
        self.assertEqual((st, res), (200, {"ok": True, "accepted": 2}))
        _, snap, _ = self.get("/api/state")
        self.assertEqual(snap["mode"], "live")
        self.assertEqual(snap["vehicles"][0]["zone"], "access_zone")
        self.assertEqual(snap["inputs"][0]["id"], "cam-9")
        self.assertEqual(self.post("/api/ingest", {"type": "bogus"})[0], 400)
        self.assertEqual(self.post("/api/ingest", [])[0], 400)

    def test_ingest_rejected_while_replay_runs(self):
        self.post("/api/scenario/start", {"scenario_id": "S1_normal_flow", "speed": 1})
        st, res, _ = self.post("/api/ingest", {"type": "sensor_speed", "ts": 1, "speed_kmh": 5})
        self.assertEqual(st, 409)
        self.post("/api/scenario/stop", {})

    def test_netprobe(self):
        st, res, _ = self.post("/api/netprobe", {"rtt_ms": 23.5, "uplink_mbps": 40, "network_label": "U Mobile 5G"})
        self.assertEqual((st, res), (200, {"ok": True}))
        m = self.get("/api/state")[1]["metrics"]
        self.assertEqual((m["network_rtt_ms"], m["uplink_mbps"], m["network_label"]), (23.5, 40.0, "U Mobile 5G"))
        self.assertEqual(self.post("/api/netprobe", {"uplink_mbps": 1})[0], 400)
        self.assertEqual(self.post("/api/netprobe", {"rtt_ms": "x"})[0], 400)
        st, res, _ = self.get("/api/netprobe/ping")
        self.assertIn("ts", res)
        payload = b"x" * 100000
        st, res, _ = self.call("POST", "/api/netprobe/upload", raw=payload)
        self.assertEqual(res["bytes"], 100000)
        self.assertGreaterEqual(res["ms"], 0)

    def test_eval_endpoint(self):
        st, res, _ = self.post("/api/eval/run", {"repeat": 2})
        self.assertEqual(st, 200)
        self.assertEqual(res["repeat"], 2)
        self.assertEqual(self.get("/api/eval")[1]["repeat"], 2)

    def test_stream_first_message(self):
        req = urllib.request.Request(self.base + "/api/stream")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.headers["Content-Type"], "text/event-stream")
            line = r.readline().decode()
            self.assertTrue(line.startswith("data: "))
            msg = json.loads(line[6:])
            self.assertEqual(msg["type"], "snapshot")
            self.assertIn("state", msg["data"])

    def test_static_routes(self):
        for path in ("/", "/marshal", "/phone"):
            req = urllib.request.Request(self.base + path)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
            except urllib.error.HTTPError as e:
                e.close()
                self.assertEqual(e.code, 404)   # acceptable only if web/ has not been built yet


if __name__ == "__main__":
    unittest.main()
