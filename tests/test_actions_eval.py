import unittest

import tests.helpers as h
from ujaga import evalharness


class ActionTests(unittest.TestCase):
    def setUp(self):
        # S2 now runs 200 s (so the global timer can fire); these tests then drive time on from t=150.
        self.eng = h.replay("S2_stalled_vehicle", until=150)
        self.iid = self.eng.snapshot()["incident"]["id"]

    def act(self, a):
        return self.eng.action(self.iid, a)

    def test_full_happy_path(self):
        self.assertTrue(self.act("confirm")["ok"])
        self.assertTrue(self.eng.snapshot()["incident"]["confirmed"])
        r = self.act("approve_diversion")
        self.assertTrue(r["ok"])
        self.assertEqual(r["incident"]["state"], "RESPONSE")
        self.assertFalse(self.eng.marshal()["active"])        # not before dispatch
        self.assertTrue(self.act("dispatch_marshals")["ok"])
        m = self.eng.marshal()
        self.assertTrue(m["active"])
        self.assertEqual(m["incident_id"], self.iid)
        self.assertEqual(m["location"]["zone"], "access_zone")
        r = self.act("clear")
        self.assertTrue(r["ok"])
        self.assertEqual(r["incident"]["state"], "CLEARED")
        self.assertEqual(self.eng.snapshot()["state"], "CLEARED")
        self.assertFalse(self.eng.marshal()["active"])

    def test_illegal_order_is_409(self):
        for a in ("approve_diversion", "dispatch_marshals", "clear"):
            r = self.act(a)
            self.assertFalse(r["ok"])
            self.assertEqual(r["status"], 409, a)
        self.act("confirm")
        self.assertEqual(self.act("confirm")["status"], 409)
        self.assertEqual(self.act("dispatch_marshals")["status"], 409)   # needs approved diversion
        self.assertEqual(self.act("clear")["status"], 409)
        self.act("approve_diversion")
        self.assertEqual(self.act("dismiss")["status"], 409)
        self.assertEqual(self.act("approve_diversion")["status"], 409)
        self.assertEqual(self.act("clear")["status"], 409)                # marshals not yet dispatched
        self.act("dispatch_marshals")
        self.assertEqual(self.act("dispatch_marshals")["status"], 409)

    def test_dismiss_before_confirm_returns_to_normal_and_stays_quiet(self):
        r = self.act("dismiss")
        self.assertTrue(r["ok"])
        snap = self.eng.snapshot()
        self.assertEqual(snap["state"], "NORMAL")
        self.assertIsNone(snap["incident"])
        self.assertEqual(snap["metrics"]["false_advisories"], 1)
        self.assertTrue(any("dismissed" in t["text"].lower() for t in snap["timeline"]))
        # The same stalled vehicle does not instantly re-trigger.
        self.eng.ingest_batch([h.track(151, 17, 43.0, 50.0, 0.0),
                               {"type": "camera_status", "ts": 151, "camera_id": "cam-1", "age_ms": 100}])
        self.assertIsNone(self.eng.snapshot()["incident"])

    def test_dismiss_after_confirm_is_409(self):
        self.act("confirm")
        self.assertEqual(self.act("dismiss")["status"], 409)

    def test_unknown_incident_and_action(self):
        self.assertEqual(self.eng.action("INC-099", "confirm")["status"], 404)
        self.assertEqual(self.eng.action(self.iid, "explode")["status"], 400)

    def test_dismiss_reason_is_saved_as_a_label(self):
        self.assertEqual(self.eng.action(self.iid, "dismiss", "bogus")["status"], 400)
        self.assertEqual(self.eng.action(self.iid, "confirm", "queue")["status"], 400)  # reason is only for dismiss
        self.assertTrue(self.eng.action(self.iid, "dismiss", "queue")["ok"])
        snap = self.eng.snapshot()
        self.assertEqual(snap["metrics"]["dismiss_reasons"], {"queue": 1})
        self.assertTrue(any("ordinary queue" in e["text"] for e in snap["timeline"]))

    def test_cleared_incident_does_not_reopen_for_same_vehicle(self):
        for a in ("confirm", "approve_diversion", "dispatch_marshals", "clear"):
            self.assertTrue(self.act(a)["ok"])
        for t in (151, 152, 153, 175, 190):
            self.eng.ingest_batch([h.track(t, 17, 43.0, 50.0, 0.0),
                                   h.track(t, 100, 43.0, 60.0, 3.0), h.track(t, 101, 43.0, 66.0, 3.0),
                                   h.track(t, 102, 43.0, 72.0, 3.0), h.track(t, 103, 43.0, 78.0, 3.0),
                                   {"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 3},
                                   {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100}])
        self.assertEqual(self.eng.snapshot()["state"], "CLEARED")


class EvalTests(unittest.TestCase):
    def test_eval_shape_and_totals(self):
        res = evalharness.run(h.cfg(), repeat=4)
        self.assertEqual(res["repeat"], 4)
        self.assertEqual(res["label"], "SYNTHETIC")
        ids = [s["id"] for s in res["scenarios"]]
        self.assertEqual(ids, [s["id"] for s in h.regression_scenarios()])    # held-out rows live in res["groups"]
        for s in res["scenarios"]:
            for k in ("id", "runs", "advisories", "expected_advisory", "detection_latency_s",
                      "false_advisories", "unverified_runs", "pass"):
                self.assertIn(k, s)
            self.assertEqual(s["runs"], 4)
            self.assertEqual(set(s["detection_latency_s"]), {"min", "mean", "max"})
        by = {s["id"]: s for s in res["scenarios"]}
        for sid in ("S2_stalled_vehicle", "S6_diversion_crossing_risk"):
            self.assertEqual(by[sid]["advisories"], 4)
            self.assertLessEqual(by[sid]["detection_latency_s"]["max"], 30)
        for sid in ("S1_normal_flow", "S3_red_light_pause", "S4_dropoff_pause", "S5_stale_conflicting_sensor"):
            self.assertEqual(by[sid]["advisories"], 0)
            self.assertEqual(by[sid]["false_advisories"], 0)
        self.assertEqual(by["S5_stale_conflicting_sensor"]["unverified_runs"], 4)
        self.assertTrue(all(s["pass"] for s in res["scenarios"]), [s["failures"] for s in res["scenarios"]])
        t = res["totals"]
        self.assertEqual(t["precision"], 1.0)
        self.assertEqual(t["recall"], 1.0)
        self.assertEqual(t["false_advisories"], 0)
        self.assertIsNotNone(t["detection_latency_s_mean"])

    def test_eval_is_deterministic(self):
        self.assertEqual(evalharness.run(h.cfg(), repeat=2), evalharness.run(h.cfg(), repeat=2))

    def test_eval_detects_a_failing_expectation(self):
        import copy
        cfg = copy.deepcopy(h.cfg())
        cfg.scenario("S2_stalled_vehicle")["expect"]["max_latency_s"] = 5
        res = evalharness.run(cfg, repeat=2)
        s2 = [s for s in res["scenarios"] if s["id"] == "S2_stalled_vehicle"][0]
        self.assertFalse(s2["pass"])

    def test_rejects_bad_repeat(self):
        with self.assertRaises(ValueError):
            evalharness.run(h.cfg(), repeat=0)


if __name__ == "__main__":
    unittest.main()
