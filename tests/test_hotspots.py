import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import tests.helpers as h
from ujaga import server


class HotspotsHttpTests(unittest.TestCase):
    def setUp(self):
        self.httpd = server.create_server("127.0.0.1", 0, h.cfg())
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.port

    def tearDown(self):
        self.post("/api/scenario/stop", {})
        self.httpd.shutdown()
        self.httpd.server_close()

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

    def test_empty_store_returns_empty_zones(self):
        st, body, hdr = self.get("/api/hotspots")
        self.assertEqual(st, 200)
        self.assertEqual(hdr["Access-Control-Allow-Origin"], "*")
        self.assertEqual(body["zones"], [])
        self.assertEqual(body["total"], 0)
        self.assertEqual(body["window"], 200)

    def test_scenario_incident_and_dismiss_appear_in_hotspots(self):
        st, res, _ = self.post("/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 40})
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        snap = None
        deadline = time.time() + 15
        while time.time() < deadline:
            _, snap, _ = self.get("/api/state")
            if snap["state"] == "INCIDENT":
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "INCIDENT")
        inc = snap["incident"]
        zone = inc["zone"]

        st, body, _ = self.get("/api/hotspots")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(body["total"], 1)
        self.assertEqual(body["window"], 200)
        by_zone = {z["zone"]: z for z in body["zones"]}
        self.assertIn(zone, by_zone)
        self.assertGreaterEqual(by_zone[zone]["incidents"], 1)
        self.assertEqual(by_zone[zone]["dismissed"], 0)
        self.assertIsInstance(by_zone[zone]["last_at"], str)
        self.assertTrue(by_zone[zone]["last_at"])

        st, _, _ = self.post("/api/incident/%s/action" % inc["id"], {"action": "dismiss"})
        self.assertEqual(st, 200)
        st, body, _ = self.get("/api/hotspots")
        self.assertEqual(st, 200)
        by_zone = {z["zone"]: z for z in body["zones"]}
        self.assertEqual(by_zone[zone]["dismissed"], 1)

    def test_sorting_window_and_method_errors(self):
        store = self.httpd.app.store
        base_inc = {"urgency": "high", "score": 0.8, "factors": {}, "location": {"x": 1, "y": 2},
                    "brief": "b", "diversion": None, "confirmed": False, "marshals_dispatched": False,
                    "evidence": {}}
        rows = []
        for i, (zone, state) in enumerate([
            ("queue_zone", "DISMISSED"),
            ("queue_zone", "CLEARED"),
            ("access_zone", "CLEARED"),
            ("access_zone", "DISMISSED"),
            ("access_zone", "CLEARED"),
        ], start=1):
            row = store.incident_opened(dict(base_inc, id="INC-%03d" % i, zone=zone, state=state),
                                        "SYNTHETIC", "sim", "S2_stalled_vehicle")
            rows.append(row)

        st, body, _ = self.get("/api/hotspots")
        self.assertEqual(st, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual([z["zone"] for z in body["zones"]], ["access_zone", "queue_zone"])
        self.assertEqual(body["zones"][0]["incidents"], 3)
        self.assertEqual(body["zones"][0]["dismissed"], 1)
        self.assertEqual(body["zones"][0]["last_at"], rows[-1]["opened_at"])
        self.assertEqual(body["zones"][1]["incidents"], 2)
        self.assertEqual(body["zones"][1]["dismissed"], 1)

        st, body, _ = self.get("/api/hotspots?window=2")
        self.assertEqual(st, 200)
        self.assertEqual(body["window"], 2)
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["zones"][0]["zone"], "access_zone")
        self.assertEqual(body["zones"][0]["incidents"], 2)

        self.assertEqual(self.get("/api/hotspots?window=0")[0], 400)
        self.assertEqual(self.get("/api/hotspots?window=201")[0], 400)
        self.assertEqual(self.get("/api/hotspots?window=abc")[0], 400)
        self.assertEqual(self.post("/api/hotspots", {})[0], 405)


if __name__ == "__main__":
    unittest.main()
