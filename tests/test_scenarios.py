import unittest

import tests.helpers as h
from ujaga import evalharness, router


class ScenarioOutcomeTests(unittest.TestCase):
    """Each scenario, replayed without jitter and with jitter, meets `expect` in scenarios.json."""

    def _check(self, sid, jitter, seed):
        sc = h.cfg().scenario(sid)
        run = evalharness.run_one(h.cfg(), sc, seed=seed, jitter=jitter)
        fails = evalharness._check(sc["expect"], run)
        self.assertEqual(fails, [], "%s seed=%s jitter=%s" % (sid, seed, jitter))
        return run

    def test_all_scenarios_plain(self):
        for sc in h.regression_scenarios():
            self._check(sc["id"], False, 1)

    def test_all_scenarios_jittered(self):
        for sc in h.regression_scenarios():
            for seed in (11, 12, 13):
                self._check(sc["id"], True, seed)

    def test_s1_normal_stays_quiet(self):
        run = self._check("S1_normal_flow", False, 1)
        self.assertEqual(run["stats"]["states_seen"], ["NORMAL"])
        self.assertEqual(run["stats"]["advisories"], [])

    def test_s2_incident_latency_and_evidence(self):
        eng = h.replay("S2_stalled_vehicle")
        snap = eng.snapshot()
        inc = snap["incident"]
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertEqual(inc["zone"], "access_zone")
        self.assertLessEqual(inc["opened_t"] - 75, 30)
        self.assertEqual(snap["metrics"]["detection_latency_s"], inc["opened_t"] - 75)
        self.assertEqual(inc["urgency"], "high")
        self.assertTrue(inc["evidence"]["telemetry"]["speed_series"])
        self.assertTrue(inc["evidence"]["telemetry"]["queue_series"])
        self.assertIn("Not known", inc["brief"])
        self.assertIn("SYNTHETIC", inc["brief"])
        self.assertTrue(snap["timeline"])

    def test_s3_guard_is_signal_phase_and_never_watch(self):
        run = self._check("S3_red_light_pause", False, 1)
        self.assertIn("signal_phase", run["stats"]["guards_seen"])
        self.assertNotIn("WATCH", run["stats"]["states_seen"])

    def test_s4_watch_with_dwell_and_queue_guard(self):
        run = self._check("S4_dropoff_pause", False, 1)
        self.assertIn("WATCH", run["stats"]["states_seen"])
        self.assertIn("dwell_and_queue", run["stats"]["guards_seen"])
        self.assertEqual(run["stats"]["advisories"], [])

    def test_s5_unverified_no_advisory_and_ages_shown(self):
        eng = h.replay("S5_stale_conflicting_sensor")
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "UNVERIFIED")
        self.assertEqual(snap["guard"], "stale_or_conflict")
        self.assertIsNone(snap["incident"])
        cam = [i for i in snap["inputs"] if i["kind"] == "camera"][0]
        self.assertGreaterEqual(cam["age_ms"], 12000)
        self.assertEqual(eng.marshal()["active"], False)

    def test_s6_waits_for_operator_then_response(self):
        eng = h.replay("S6_diversion_crossing_risk")
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "INCIDENT")           # not RESPONSE without the operator
        self.assertFalse(eng.marshal()["active"])
        div = snap["incident"]["diversion"]
        self.assertEqual(div["proposed"]["route"], "east")
        self.assertEqual(div["proposed"]["length_m"], 168)
        self.assertEqual([(r["route"], r["reason"]) for r in div["rejected"]], [("west", "ped_exposure on w3")])
        iid = snap["incident"]["id"]
        for act in ("confirm", "approve_diversion", "dispatch_marshals"):
            self.assertTrue(eng.action(iid, act)["ok"])
        self.assertEqual(eng.snapshot()["state"], "RESPONSE")
        m = eng.marshal()
        self.assertTrue(m["active"])
        self.assertTrue(m["route"]["turns"])
        self.assertTrue(m["stand_points"])


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.site = h.cfg().site

    def test_shortest_route_is_west_when_nothing_busy(self):
        res = router.propose(self.site, ["main"], [], {})
        self.assertEqual(res["proposed"]["route"], "west")
        self.assertEqual(res["proposed"]["length_m"], 149)
        self.assertEqual(res["proposed"]["nodes"], ["N_IN", "W_IN", "W_MID", "W_J", "DEST"])
        self.assertEqual(res["rejected"], [])
        self.assertEqual(res["proposed"]["polyline"][0], [43, 100])
        self.assertTrue(res["proposed"]["turns"][0].startswith("Head west on w1"))

    def test_west_rejected_when_school_gate_busy(self):
        res = router.propose(self.site, ["main"], ["w3"], {})
        self.assertEqual(res["proposed"]["route"], "east")
        self.assertEqual(res["proposed"]["length_m"], 168)
        self.assertEqual(res["proposed"]["nodes"], ["N_IN", "E_IN", "E_MID", "E_J", "DEST"])
        self.assertEqual([(r["route"], r["reason"]) for r in res["rejected"]], [("west", "ped_exposure on w3")])
        self.assertTrue(res["rejected"][0]["polyline"])

    def test_utilisation_rejects_route(self):
        # w3 capacity is 10 veh/min; 9 veh/min is 0.90 > 0.80. East capacity is 12 -> 0.75 passes.
        load = {e["id"]: 9 for e in self.site["road_graph"]["edges"]}
        res = router.propose(self.site, ["main"], [], load)
        self.assertEqual(res["proposed"]["route"], "east")
        self.assertIn("utilisation 0.90", res["rejected"][0]["reason"])

    def test_nothing_remains(self):
        load = {e["id"]: 30 for e in self.site["road_graph"]["edges"]}
        res = router.propose(self.site, ["main"], ["w3"], load)
        self.assertIsNone(res["proposed"])
        self.assertEqual(len(res["rejected"]), 2)
        self.assertIn("marshal", res["note"])

    def test_no_alternative_exists(self):
        res = router.propose(self.site, ["main", "w1", "e1"], [], {})
        self.assertIsNone(res["proposed"])
        self.assertIn("marshal", res["note"])

    def test_engine_no_diversion_allows_hold_and_marshal(self):
        eng = h.replay("S6_diversion_crossing_risk")
        # Overload every alternative so nothing is safe, then re-check via the engine's own logic.
        inc = eng.snapshot()["incident"]
        eng.p = dict(eng.p, diverted_veh_min_per_queued=50)
        eng.ingest({"type": "camera_status", "ts": 181, "camera_id": "cam-1", "age_ms": 100})
        inc = eng.snapshot()["incident"]
        self.assertIsNone(inc["diversion"]["proposed"])
        self.assertIn("marshal on site", inc["brief"])
        self.assertTrue(eng.action(inc["id"], "confirm")["ok"])
        self.assertEqual(eng.action(inc["id"], "approve_diversion")["status"], 409)
        self.assertTrue(eng.action(inc["id"], "dispatch_marshals")["ok"])
        self.assertEqual(eng.snapshot()["state"], "RESPONSE")


if __name__ == "__main__":
    unittest.main()
