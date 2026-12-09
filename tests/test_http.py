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
        self.assertEqual([s["id"] for s in scs], [s["id"] for s in h.cfg().all_scenarios])   # site 1 first, then routes
        self.assertEqual([s["id"] for s in scs][:len(h.cfg().scenarios)], [s["id"] for s in h.cfg().scenarios])
        self.assertEqual(set(scs[0]), {"id", "stage", "title", "duration_s", "demonstrates", "site_id", "site_short",
                                       "group"})

    def test_full_s2_flow(self):
        st, res, _ = self.post("/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 40})
        self.assertEqual((st, res), (200, {"ok": True, "site_id": h.cfg().site_id, "switched": False}))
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

    def test_eval_endpoint_returns_arms_and_note(self):
        st, res, _ = self.post("/api/eval/run", {"repeat": 2})
        self.assertEqual(st, 200)
        self.assertEqual(list(res["arms"]), ["ujaga", "zone_timer", "global_timer"])
        self.assertIsInstance(res["note"], str)
        self.assertTrue(res["note"])
        self.assertIn("T_s", res["arms"]["zone_timer"])
        self.assertEqual(len(res["scenarios"]), len(h.regression_scenarios()))
        self.assertEqual(list(res["scenarios"][0]["arms"]), ["ujaga", "zone_timer", "global_timer"])
        got = self.get("/api/eval")[1]
        self.assertEqual(got["arms"], res["arms"])
        self.assertEqual(got["note"], res["note"])

    def test_site_includes_v11_fields(self):
        _, site, _ = self.get("/api/site")
        self.assertEqual(site["site"]["name"], "Representative hospital ETD approach (demo layout, not a real hospital)")
        z = site["site"]["zones"]
        self.assertEqual(z["handover_zone"]["role"], "handover")
        self.assertTrue(z["handover_zone"]["never_alerts"])
        self.assertEqual(z["access_zone"]["label"], "L  ETD approach lane")
        self.assertEqual(site["config"]["feed_lost_after_ms"], 10000)
        self.assertEqual(site["config"]["bypass_dwell_s"], 30)
        _, scs, _ = self.get("/api/scenarios")
        self.assertEqual(len(scs), len(h.cfg().all_scenarios))
        self.assertEqual(len([s for s in scs if s["site_id"] == h.cfg().site_id and not s.get("heldout")]),
                         len(h.regression_scenarios()))   # S1 to S10

    def test_state_has_tier_and_feed(self):
        _, snap, _ = self.get("/api/state")
        self.assertEqual(snap["tier"], "T3")
        self.assertEqual(set(snap["feed"]), {"status", "age_ms", "since_s", "text"})
        self.assertEqual(snap["feed"]["status"], "ok")

    def test_s9_over_http_raises_via_bypass_with_age(self):
        self.post("/api/scenario/start", {"scenario_id": "S9_short_blockage", "speed": 60})
        snap = None
        deadline = time.time() + 15
        while time.time() < deadline:
            _, snap, _ = self.get("/api/state")
            if snap["state"] == "INCIDENT":
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertEqual(snap["incident"]["via"], "bypass")
        self.assertIn("age_s", snap["incident"])
        self.assertFalse(snap["incident"]["unverified"])

    def test_netprobe_extra_fields_surface_in_metrics_and_are_not_stored(self):
        body = {"rtt_ms": 12.5, "uplink_mbps": 40, "network_label": "U Mobile 5G", "upload_p50_ms": 410,
                "upload_p95_ms": 620, "upload_runs": 20, "upload_failures": 1, "payload_kb": 3072}
        self.assertEqual(self.post("/api/netprobe", body)[0], 200)
        m = self.get("/api/state")[1]["metrics"]
        self.assertEqual((m["upload_p50_ms"], m["upload_p95_ms"], m["upload_runs"], m["upload_failures"],
                          m["payload_kb"]), (410, 620, 20, 1, 3072))
        self.assertEqual((m["network_rtt_ms"], m["network_label"]), (12.5, "U Mobile 5G"))
        stored = self.httpd.app.store.netprobes()[-1]
        self.assertEqual(stored["rtt_ms"], 12.5)
        for k in ("upload_p50_ms", "upload_p95_ms", "upload_runs", "upload_failures", "payload_kb"):
            self.assertNotIn(k, stored)
        for bad in ({"upload_p50_ms": -1}, {"upload_runs": "20"}, {"payload_kb": True}):
            self.assertEqual(self.post("/api/netprobe", dict(rtt_ms=5, **bad))[0], 400, bad)
        self.assertEqual(self.get("/api/state")[1]["metrics"]["upload_p50_ms"], 410)   # a bad post changed nothing

    def test_upload_cap_is_8_mb(self):
        st, res, _ = self.call("POST", "/api/netprobe/upload", raw=b"x" * (8 * 1024 * 1024))
        self.assertEqual((st, res["bytes"]), (200, 8 * 1024 * 1024))
        st, res, _ = self.call("POST", "/api/netprobe/upload", raw=b"x" * (8 * 1024 * 1024 + 1))
        self.assertEqual(st, 413)
        self.assertFalse(res["ok"])
        self.assertEqual(self.get("/api/netprobe/ping")[0], 200)      # server still healthy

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
