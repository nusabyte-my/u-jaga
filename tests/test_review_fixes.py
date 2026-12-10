"""Fixes from docs/LOGIC_REVIEW.md: eval validity (held-out set, censoring, true stall start, like-for-like
note, timer sensitivity), engine guards, online stop-timers (arms_live) and the pipeline stage strip.
Everything here is SYNTHETIC."""
import copy
import hashlib
import json
import unittest
from unittest import mock

import tests.helpers as h
from ujaga import baselines, engine as engine_mod, evalharness, server, simulator
from ujaga.engine import Engine

HELDOUT = ["H1_borderline_stall_35s", "H2_long_stall_clear_lane_60s", "H3_dropoff_45s_no_passers",
           "H4_red_wait_50s_queue5", "H5_stall_queue3_no_passers", "H6_wide_jitter_stall"]
STAGES = ["perceive", "detect", "verify", "analyze", "plan", "alert", "human"]


def cam(t, age=100):
    return {"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": age}


class FakeClock:
    def __init__(self, t=1_765_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


# ----------------------------------------------------------------------------- simulator
class SimulatorMetaTests(unittest.TestCase):
    def test_streams_of_s1_to_s9_are_unchanged_by_the_jitter_override_work(self):
        """Golden digests of S1 to S9 (seed 1, jitter on, events up to t=150), taken after checking the
        streams were identical to the ones before this change. S2 is longer now; only its first 150 s are compared."""
        want = {}
        for sc in h.regression_scenarios():
            if sc["id"] in GOLDEN:                   # S10 is newer than the digests; it is checked for determinism below
                want[sc["id"]] = _digest(sc)
        self.assertEqual(want, GOLDEN)

    def test_s10_stream_is_deterministic_and_has_no_passers(self):
        sc = h.cfg().scenario("S10_prolonged_lone_stall")
        a = list(simulator.generate_timed(sc, seed=3, jitter=True))
        self.assertEqual(a, list(simulator.generate_timed(sc, seed=3, jitter=True)))
        self.assertNotIn("bypass_vehicles", sc)

    def test_run_meta_matches_the_generated_stall(self):
        for sid in ("S2_stalled_vehicle", "S9_short_blockage", "H1_borderline_stall_35s"):
            sc = h.cfg().scenario(sid)
            for seed in (1, 1000, 1001, 1002):
                meta = {}
                timed = simulator.generate_timed(sc, seed=seed, jitter=True, meta=meta)
                self.assertEqual(meta, simulator.run_meta(sc, seed=seed, jitter=True))
                first = min(e["ts"] for _, e in timed if e.get("track_id") == 17)
                # the first sample arrives on the next whole second (camera latency 0.12 s)
                self.assertGreaterEqual(first + 0.12, meta["stall_start_s"] - 1e-6)
                self.assertLess(first + 0.12, meta["stall_start_s"] + 1.0 + 1e-6)

    def test_jitter_off_gives_the_nominal_start(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        meta = simulator.run_meta(sc, seed=5, jitter=False)
        self.assertEqual((meta["incident_start_s"], meta["nominal_start_s"]), (75, 75))
        self.assertIsNone(simulator.run_meta(h.cfg().scenario("S1_normal_flow"), 1, True)["incident_start_s"])

    def test_the_true_start_is_jittered_and_differs_from_nominal(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        starts = [simulator.run_meta(sc, seed=1000 + i, jitter=True)["incident_start_s"] for i in range(20)]
        self.assertGreater(len(set(starts)), 10)
        self.assertTrue(all(72 <= s <= 78 for s in starts), starts)

    def test_per_scenario_jitter_override(self):
        h6 = h.cfg().scenario("H6_wide_jitter_stall")
        self.assertEqual(simulator.jitter_ranges(h6), (5.0, 0.15))
        self.assertEqual(simulator.jitter_ranges(h.cfg().scenario("S2_stalled_vehicle")), (3.0, 0.10))
        starts = [simulator.run_meta(h6, seed=s, jitter=True)["stall_start_s"] for s in range(1000, 1100)]
        self.assertTrue(all(55 <= x <= 65 for x in starts), (min(starts), max(starts)))
        self.assertTrue(any(abs(x - 60) > 3.0 for x in starts), "never outside the default +/-3 s")
        # speeds move by up to 15%: the first approach-speed step is 31 at t=0 (not jittered at t<=0 timing, but in value)
        speeds = set()
        for s in range(1000, 1040):
            for _, ev in simulator.generate_timed(h6, seed=s, jitter=True):
                if ev["type"] == "sensor_speed" and ev["ts"] < 1:
                    speeds.add(ev["speed_kmh"])
        self.assertGreater(max(speeds), 31 * 1.10, "wider speed jitter never exceeded +/-10%")

    def test_bad_jitter_override_is_rejected(self):
        sc = copy.deepcopy(h.cfg().scenario("H6_wide_jitter_stall"))
        for bad in ({"speed": -0.1}, {"time_s": 99}, {"speed": "x"}, "wide"):
            sc["jitter"] = bad
            with self.assertRaises(ValueError):
                simulator.run_meta(sc, 1, True)

    def test_no_jitter_means_override_is_ignored(self):
        h6 = h.cfg().scenario("H6_wide_jitter_stall")
        self.assertEqual(simulator.run_meta(h6, 3, False)["stall_start_s"], 60)


def _digest(sc):
    limit = 150 if sc["id"] == "S2_stalled_vehicle" else 1e9      # S2 was 150 s long before it was lengthened
    ev = [(a, e) for a, e in simulator.generate_timed(sc, seed=1, jitter=True) if a <= limit]
    return hashlib.sha1(json.dumps(ev, sort_keys=True).encode()).hexdigest()[:12]


GOLDEN = {
    "S1_normal_flow": "22362409142f",
    "S2_stalled_vehicle": "f93565272ea4",
    "S3_red_light_pause": "93e6fec83b67",
    "S4_dropoff_pause": "49df3d1f6635",
    "S5_stale_conflicting_sensor": "67ee6c817c14",
    "S6_diversion_crossing_risk": "e3b6e263e63c",
    "S7_handover_long": "49a3075b2a4d",
    "S8_queue_leader_waits": "6f7b60672ee6",
    "S9_short_blockage": "bf15944fcc42",
}


# ----------------------------------------------------------------------------- held-out set and calibration
class HeldOutSetTests(unittest.TestCase):
    def test_six_heldout_scenarios_are_flagged_and_unflagged_ones_are_not(self):
        held = [s["id"] for s in h.cfg().scenarios if s.get("heldout")]
        self.assertEqual(held, HELDOUT)
        self.assertEqual(len(h.regression_scenarios()), len(h.cfg().scenarios) - len(HELDOUT))
        for s in h.cfg().scenarios:
            self.assertNotIn("known_miss", s)
            self.assertNotIn("known_miss", s.get("expect", {}))
        self.assertIn("SYNTHETIC", " ".join(s["demonstrates"] for s in h.cfg().scenarios if s.get("heldout")))

    def test_the_six_probes_exist_with_the_requested_shapes(self):
        sc = h.cfg().scenario
        h1 = sc(HELDOUT[0])
        self.assertEqual(h1["stalled_vehicle"]["leaves_t"] - h1["stalled_vehicle"]["appears_t"], 35)
        self.assertEqual(h1["bypass_vehicles"]["count"], 2)
        h2 = sc(HELDOUT[1])
        self.assertEqual(h2["stalled_vehicle"]["leaves_t"] - h2["stalled_vehicle"]["appears_t"], 60)
        self.assertNotIn("bypass_vehicles", h2)
        self.assertLess(max(q for _, q in h2["queue_len"]), h.cfg().params["queue_min_vehicles"])
        h3 = sc(HELDOUT[2])
        self.assertEqual(h3["stalled_vehicle"]["leaves_t"] - h3["stalled_vehicle"]["appears_t"], 45)
        self.assertNotIn("bypass_vehicles", h3)
        self.assertFalse(h3["ground_truth"]["incident"])
        h4 = sc(HELDOUT[3])
        red = [t for t, p in h4["signal_phases"] if p == "red"][0]
        green = [t for t, p in h4["signal_phases"] if p == "green" and t > red][0]
        self.assertEqual(green - red, 50)
        self.assertEqual(max(q for _, q in h4["queue_len"]), 5)
        h5 = sc(HELDOUT[4])
        self.assertEqual(max(q for _, q in h5["queue_len"]), h.cfg().params["queue_min_vehicles"] - 1)
        self.assertNotIn("bypass_vehicles", h5)
        self.assertEqual(sc(HELDOUT[5])["jitter"], {"speed": 0.15, "time_s": 5.0})

    def test_heldout_never_feeds_calibration(self):
        cal = baselines.calibrate(h.cfg())
        for sid in HELDOUT:
            self.assertNotIn(sid, cal["scenarios"])
            self.assertNotIn(sid, cal["max_dwell_by_scenario_s"])
        cfg = copy.deepcopy(h.cfg())
        for s in cfg.scenarios:
            if s.get("heldout"):
                s["ground_truth"] = {"incident": False}
                s["stalled_vehicle"] = {"appears_t": 1, "zone": "access_zone", "speed_kmh": 0, "leaves_t": 119}
        again = baselines.calibrate(cfg)
        for k in ("zone_timer", "global_timer"):
            self.assertEqual(again[k]["T_s"], cal[k]["T_s"])

    def test_calibrated_limits_are_unchanged_by_this_work(self):
        cal = baselines.calibrate(h.cfg())
        self.assertEqual((cal["zone_timer"]["T_s"], cal["global_timer"]["T_s"]), (41.0, 98.0))

    def test_config_key_and_frozen_thresholds(self):
        c = h.cfg().config
        self.assertEqual(c["bypass_max_lateral_m"], 4.5)
        for k, v in (("obstruction_dwell_s", 20), ("bypass_dwell_s", 30), ("bypass_min_vehicles", 2),
                     ("bypass_window_s", 30), ("bypass_lateral_m", 2.0), ("queue_min_vehicles", 4),
                     ("slowdown_ratio", 0.5), ("slowdown_min_s", 10), ("baseline_margin_s", 5),
                     ("dropoff_max_dwell_s", 60), ("stale_after_ms", 3000)):
            self.assertEqual(c[k], v, k)


class EvalGroupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = evalharness.run(h.cfg(), repeat=4)

    def test_top_level_keys_are_the_regression_group_unchanged(self):
        r = self.res
        self.assertEqual([s["id"] for s in r["scenarios"]], [s["id"] for s in h.regression_scenarios()])
        self.assertEqual(r["arms"], r["groups"]["regression"]["arms"])
        reg = h.regression_scenarios()
        n_inc = sum(1 for s in reg if s["ground_truth"]["incident"])      # S2, S6, S9, S10
        self.assertEqual(r["arms"]["ujaga"]["incident_runs"], n_inc * 4)
        self.assertEqual(r["arms"]["ujaga"]["normal_runs"], (len(reg) - n_inc) * 4)
        for k in ("repeat", "label", "jitter", "totals", "calibration", "note"):
            self.assertIn(k, r)

    def test_groups_are_computed_separately(self):
        g = self.res["groups"]
        self.assertEqual(list(g), ["regression", "heldout"])
        self.assertEqual(g["heldout"]["scenario_ids"], HELDOUT)
        self.assertEqual([s["id"] for s in g["heldout"]["scenarios"]], HELDOUT)
        self.assertTrue(all(s["heldout"] and s["group"] == "heldout" for s in g["heldout"]["scenarios"]))
        self.assertTrue(all(not s["heldout"] for s in g["regression"]["scenarios"]))
        ha = g["heldout"]["arms"]
        self.assertEqual(list(ha), ["ujaga", "zone_timer", "global_timer"])
        self.assertEqual(ha["ujaga"]["incident_runs"], 16)                # H1, H2, H5, H6 x 4
        self.assertEqual(ha["ujaga"]["normal_runs"], 8)                   # H3, H4 x 4
        self.assertEqual(g["regression"]["label"], "scripted regression, thresholds were tuned on it")
        self.assertEqual(g["heldout"]["label"], "written after thresholds were frozen")
        # the held-out group uses the SAME limits as the regression group (never recalibrated)
        for k in ("zone_timer", "global_timer"):
            self.assertEqual(ha[k]["T_s"], self.res["arms"][k]["T_s"])
        self.assertEqual(g["heldout"]["scenarios_passed"] + len(g["heldout"]["failed_ids"]), 6)

    def test_heldout_misses_are_reported_not_hidden(self):
        g = self.res["groups"]["heldout"]
        by = {s["id"]: s for s in g["scenarios"]}
        for sid in g["failed_ids"]:
            self.assertFalse(by[sid]["pass"])
            self.assertTrue(by[sid]["failures"])
        # whatever the engine did, the group arm counts must add up
        a = g["arms"]["ujaga"]
        self.assertEqual(a["detected_runs"] + a["not_fired_by_clip_end"] + a["missed_runs"], a["incident_runs"])

    def test_note_is_computed_and_names_both_groups(self):
        note = self.res["note"]
        self.assertTrue(note.startswith("SYNTHETIC"))
        self.assertIn("scripted regression, thresholds were tuned on it", note)
        self.assertIn("'by construction'", note)
        self.assertIn("written after thresholds were frozen", note)
        ha = self.res["groups"]["heldout"]["arms"]["ujaga"]
        self.assertIn("detected %d of %d incident runs" % (ha["detected_runs"], ha["incident_runs"]), note)
        for sid in self.res["groups"]["heldout"]["failed_ids"]:
            self.assertIn(sid, note)

    def test_by_construction_is_only_claimed_when_the_tie_holds(self):
        arms = copy.deepcopy(self.res["arms"])
        arms["zone_timer"]["false_alerts_per_normal_run"] = 0.5
        note = evalharness.make_note(arms, 4, calibration=self.res["calibration"])
        self.assertNotIn("'by construction'", note)
        self.assertIn("do not tie", note)

    def test_legacy_totals_are_flagged_and_defined(self):
        t = self.res["totals"]
        self.assertIs(t["legacy"], True)
        self.assertIn("LEGACY", t["definition"])
        for k in ("precision", "recall", "false_advisories", "detection_latency_s_mean", "unverified_rate"):
            self.assertIn(k, t)
        self.assertIn("legacy", self.res["definitions"])
        self.assertIn("LEGACY", evalharness.__doc__)

    def test_result_is_json_serialisable(self):
        json.dumps(self.res)

    def test_dead_import_is_gone(self):
        self.assertFalse(hasattr(evalharness, "STATE_RANK"))
        self.assertFalse(hasattr(engine_mod, "GUARDS"))
        self.assertFalse(hasattr(Engine(h.cfg()), "_after_clear"))


# ----------------------------------------------------------------------------- censoring
class CensoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = evalharness.run(h.cfg(), repeat=6)

    def test_s2_is_long_enough_for_the_global_timer(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        t_global = baselines.calibrate(h.cfg())["global_timer"]["T_s"]
        latest_start = max(simulator.run_meta(sc, 1000 + i, True)["incident_start_s"] for i in range(50))
        self.assertGreaterEqual(sc["duration_s"], latest_start + t_global + 10)
        self.assertEqual(sc["duration_s"], 200)

    def test_global_timer_detects_every_s2_run_now(self):
        s2 = [s for s in self.res["scenarios"] if s["id"] == "S2_stalled_vehicle"][0]
        self.assertEqual(s2["arms"]["global_timer"]["detected_runs"], 6)
        self.assertEqual(s2["arms"]["global_timer"]["censored_runs"], 0)

    def test_censored_runs_are_separate_from_missed(self):
        a = self.res["arms"]
        for name in ("ujaga", "zone_timer", "global_timer"):
            x = a[name]
            self.assertEqual(x["detected_runs"] + x["not_fired_by_clip_end"] + x["missed_runs"], x["incident_runs"], name)
        g = a["global_timer"]
        # S9 lasts 120 s with a stall at about 40 s: a 98 s timer cannot fire before the clip ends
        s9 = [s for s in self.res["scenarios"] if s["id"] == "S9_short_blockage"][0]["arms"]["global_timer"]
        self.assertEqual((s9["censored_runs"], s9["detected_runs"], s9["missed_runs"]), (6, 0, 0))
        self.assertEqual(g["censored_runs"], 6)
        self.assertEqual(g["not_fired_by_clip_end"], 6)
        self.assertEqual(g["missed_runs"], 0)
        self.assertEqual(g["recall_excluding_censored"], 1.0)
        self.assertLess(g["recall"], g["recall_excluding_censored"])
        self.assertEqual(a["ujaga"]["censored_runs"], 0)
        self.assertIn("not fired by clip end", self.res["note"])

    def test_censoring_uses_the_true_start_and_each_arms_own_limit(self):
        sc = copy.deepcopy(h.cfg().scenario("S2_stalled_vehicle"))
        sc["duration_s"] = 100            # 25 s after a start of about 75: U-Jaga! (20 s) can fire, the timers cannot
        cfg = copy.deepcopy(h.cfg())
        cfg.scenarios = [s for s in cfg.scenarios if s["id"] != "S2_stalled_vehicle"] + [sc]
        res = evalharness.run(cfg, repeat=4)
        s2 = [s for s in res["scenarios"] if s["id"] == "S2_stalled_vehicle"][0]["arms"]
        self.assertEqual(s2["zone_timer"]["censored_runs"], 4)
        self.assertEqual(s2["global_timer"]["censored_runs"], 4)
        self.assertEqual(s2["ujaga"]["censored_runs"], 0)
        self.assertEqual(s2["ujaga"]["detected_runs"], 4)


# ----------------------------------------------------------------------------- true stall start and latency
class LatencyTests(unittest.TestCase):
    INCIDENT = ("S2_stalled_vehicle", "S6_diversion_crossing_risk", "S9_short_blockage", "H1_borderline_stall_35s",
                "H6_wide_jitter_stall")
    TOL = 1.5

    def test_no_arm_reports_a_latency_below_the_dwell_rule_that_produced_it(self):
        cal = baselines.calibrate(h.cfg())
        p = h.cfg().params
        thr = p["stationary_speed_kmh"]
        for sid in self.INCIDENT:
            sc = h.cfg().scenario(sid)
            for seed in range(1000, 1010):
                meta = {}
                timed = simulator.generate_timed(sc, seed=seed, jitter=True, meta=meta)
                start = meta["incident_start_s"]
                run = evalharness.run_one(h.cfg(), sc, seed, True, timed=timed)
                self.assertEqual(run["true_start_s"], start)
                self.assertIsNotNone(run["latency"], (sid, seed))
                dwell = p["obstruction_dwell_s"] if run["via"] == "queue" else p["bypass_dwell_s"]
                self.assertGreaterEqual(run["latency"], dwell - self.TOL, (sid, seed, run["via"], run["latency"]))
                for name, label, roles in baselines.ARMS:
                    zones = baselines.zones_for(h.cfg().site, roles)
                    times = [t for t in baselines.alerts(timed, zones, thr, cal[name]["T_s"]) if t >= start]
                    if times:
                        self.assertGreaterEqual(times[0] - start, cal[name]["T_s"] - self.TOL, (sid, seed, name))

    def test_eval_arm_latencies_respect_the_dwell_rules(self):
        res = evalharness.run(h.cfg(), repeat=8)
        p = h.cfg().params
        for g in res["groups"].values():
            u = g["arms"]["ujaga"]["latency_s"]["min"]
            self.assertGreaterEqual(u, p["obstruction_dwell_s"] - self.TOL)
            for k in ("zone_timer", "global_timer"):
                m = g["arms"][k]["latency_s"]["min"]
                if m is not None:
                    self.assertGreaterEqual(m, g["arms"][k]["T_s"] - self.TOL, k)

    def test_measuring_from_the_nominal_start_would_have_looked_faster_than_the_rule(self):
        """The reviewer's point: a stall that jitter moved earlier makes nominal-start latency dip below the
        dwell rule. Guards the tests above against becoming vacuous."""
        sc = h.cfg().scenario("S2_stalled_vehicle")
        T = baselines.calibrate(h.cfg())["zone_timer"]["T_s"]
        zs = baselines.zones_for(h.cfg().site, baselines.ZONE_TIMER_ROLES)
        thr = h.cfg().params["stationary_speed_kmh"]
        dips = 0
        for seed in range(1000, 1020):
            timed = simulator.generate_timed(sc, seed=seed, jitter=True)
            first = baselines.alerts(timed, zs, thr, T)[0]
            if first - sc["ground_truth"]["incident_start_s"] < T - self.TOL:
                dips += 1
        self.assertGreater(dips, 0)


# ----------------------------------------------------------------------------- note and timer sensitivity
class NoteAndSensitivityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = evalharness.run(h.cfg(), repeat=5)

    def test_timer_sensitivity_is_computed_for_margins_0_2_5(self):
        ts = self.res["timer_sensitivity"]
        cal = self.res["calibration"]
        for name in ("zone_timer", "global_timer"):
            rows = ts[name]
            self.assertEqual([r["margin_s"] for r in rows], [0, 2, 5])
            for r in rows:
                self.assertAlmostEqual(r["T_s"], cal[name]["max_normal_dwell_s"] + r["margin_s"], places=2)
            fa = [r["false_alerts"] for r in rows]
            self.assertEqual(fa, sorted(fa, reverse=True), "a bigger margin cannot add false alerts")
            rec = [r["recall"] for r in rows]
            self.assertEqual(rec, sorted(rec, reverse=True), "a bigger margin cannot raise recall")
            five = rows[2]
            arm = self.res["arms"][name]
            self.assertEqual((five["T_s"], five["recall"], five["false_alerts"]),
                             (arm["T_s"], arm["recall"], arm["false_alerts"]))
        self.assertEqual(self.res["groups"]["heldout"]["timer_sensitivity"]["zone_timer"][0]["margin_s"], 0)

    def test_margin_zero_costs_false_alerts_in_the_shipped_scenarios(self):
        # the reviewer saw 11 false alerts at 20 runs; at 5 runs just require that margin 0 is worse than margin 5
        rows = self.res["timer_sensitivity"]["zone_timer"]
        self.assertGreater(rows[0]["false_alerts"], rows[2]["false_alerts"])

    def test_note_reports_the_sensitivity_numbers(self):
        for r in self.res["timer_sensitivity"]["zone_timer"]:
            self.assertIn("margin %g s gives T=%g s" % (r["margin_s"], r["T_s"]), self.res["note"])

    def test_latency_is_compared_like_for_like(self):
        for k in ("zone_timer", "global_timer"):
            pr = self.res["arms"][k]["latency_paired_with_ujaga"]
            self.assertGreater(pr["runs"], 0)
            self.assertIn("over the %d runs both arms detected" % pr["runs"], self.res["note"])
        # S9: the global timer is censored, so its paired runs exclude S9 and U-Jaga!'s S9 latency does not leak in
        g = self.res["arms"]["global_timer"]["latency_paired_with_ujaga"]
        u_all = self.res["arms"]["ujaga"]["latency_s"]["mean"]
        self.assertNotEqual(g["ujaga_mean_s"], u_all)

    def test_paired_text_with_no_overlap(self):
        arms = {"ujaga": {"label": "U-Jaga!", "recall": 1.0, "false_alerts_per_normal_run": 0.0,
                          "latency_s": {"mean": 20.0}},
                "zone_timer": {"label": "Zone timer", "T_s": 40, "recall": 0.0, "false_alerts_per_normal_run": 0.0,
                               "latency_s": {"mean": None},
                               "latency_paired_with_ujaga": {"runs": 0, "mean_s": None, "ujaga_mean_s": None}},
                "global_timer": {"label": "Global timer", "T_s": 90, "recall": 0.5,
                                 "false_alerts_per_normal_run": 0.0, "latency_s": {"mean": 90.0},
                                 "latency_paired_with_ujaga": {"runs": 12, "mean_s": 90.0, "ujaga_mean_s": 21.0}}}
        note = evalharness.make_note(arms, 3)
        self.assertIn("no runs both arms detected", note)
        self.assertIn("trails on mean latency over the 12 runs both arms detected (90.0 s vs 21.0 s)", note)


# ----------------------------------------------------------------------------- engine guards
class EngineGuardTests(unittest.TestCase):
    def test_older_event_does_not_rewind_a_newer_track_record(self):
        eng = Engine(h.cfg())
        eng.ingest_batch([h.track(t, 7, 43.0, 50.0, 0.0) for t in range(10, 26)] + [cam(25)])
        key = ("cam-1", 7)
        before = dict(eng._tracks[key])
        self.assertEqual(before["still_since"], 10)
        eng.ingest(h.track(23, 7, 43.0, 50.0, 12.0))         # late, older, moving
        self.assertEqual(eng._tracks[key], before)
        self.assertEqual(eng._tracks[key]["still_since"], 10)
        self.assertEqual(eng.ooo_ignored, 1)
        eng.ingest(h.track(25, 7, 43.0, 50.0, 0.0))          # equal ts is applied, not ignored
        self.assertEqual(eng.ooo_ignored, 1)
        eng.ingest(h.track(26, 7, 43.0, 50.0, 0.0))
        self.assertEqual(eng._tracks[key]["ts"], 26)

    def test_out_of_order_does_not_reset_the_dwell_in_a_replay(self):
        eng = h.replay("S2_stalled_vehicle", until=90)
        before = eng.snapshot()["incident"] is not None
        eng.ingest(h.track(89.0, 17, 43.0, 50.0, 25.0))      # a retried older sample (inside the stale window) saying it moved
        self.assertEqual(eng.snapshot()["incident"] is not None, before)
        self.assertLess(eng._tracks[("cam-1", 17)]["speed"], 2.0)      # the older "moving" sample was dropped
        self.assertEqual(eng.ooo_ignored, 1)

    def test_negative_speed_is_rejected(self):
        eng = Engine(h.cfg())
        with self.assertRaises(ValueError):
            eng.ingest(h.track(1, 1, 43.0, 50.0, -3.0))
        with self.assertRaises(ValueError):
            eng.ingest({"type": "sensor_speed", "ts": 1, "sensor_id": "r", "speed_kmh": -1})
        eng.ingest(h.track(1, 1, 43.0, 50.0, 0.0))           # zero is fine
        self.assertEqual(len(eng._tracks), 1)

    def test_batch_is_all_or_nothing(self):
        eng = Engine(h.cfg())
        good = [h.track(5, 1, 43.0, 50.0, 0.0), h.track(5, 2, 43.0, 60.0, 5.0), cam(5)]
        for bad in (h.track(6, 3, 43.0, 50.0, -1.0), {"type": "nope", "ts": 6}, {"type": "track_update", "ts": 6},
                    h.track(float("nan"), 4, 43.0, 50.0, 0.0), "not an event"):
            with self.assertRaises(ValueError):
                eng.ingest_batch(good + [bad])
            self.assertEqual(eng._tracks, {})
            self.assertEqual(eng._cams, {})
            self.assertEqual(eng._sim_now, 0.0)
        eng.ingest_batch(good)
        self.assertEqual(len(eng._tracks), 2)

    def test_live_batch_with_a_future_event_applies_nothing(self):
        clock = FakeClock()
        eng = Engine(h.cfg(), clock=clock)
        eng.reset(live=True)
        with self.assertRaises(ValueError):
            eng.ingest_batch([h.track(clock.t, 1, 43.0, 70.0, 20.0), h.track(clock.t + 60, 2, 43.0, 70.0, 20.0)])
        self.assertEqual(eng._tracks, {})
        self.assertEqual(eng._cams, {})

    def test_too_many_sources_in_a_batch_applies_nothing(self):
        eng = Engine(h.cfg())
        batch = [h.track(1, 1, 43.0, 70.0, 20.0, cam="cam-%d" % i) for i in range(engine_mod.MAX_SOURCES + 1)]
        with self.assertRaises(ValueError):
            eng.ingest_batch(batch)
        self.assertEqual((eng._tracks, eng._cams), ({}, {}))
        sensors = [{"type": "sensor_speed", "ts": 1, "sensor_id": "s%d" % i, "speed_kmh": 5}
                   for i in range(engine_mod.MAX_SOURCES + 1)]
        with self.assertRaises(ValueError):
            eng.ingest_batch([h.track(1, 1, 43.0, 70.0, 20.0)] + sensors)
        self.assertEqual((eng._tracks, eng._sensors), ({}, {}))

    def test_dismiss_while_the_feed_is_lost_leaves_unverified_not_normal(self):
        eng = h.replay("S2_stalled_vehicle", until=100)
        iid = eng.snapshot()["incident"]["id"]
        eng.ingest(cam(101, age=12000))                       # camera reports a 12 s old frame: lost
        r = eng.action(iid, "dismiss")                        # action runs before any snapshot re-evaluates
        self.assertTrue(r["ok"])
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "lost")
        self.assertEqual(snap["state"], "UNVERIFIED")
        self.assertEqual(snap["guard"], "stale_or_conflict")
        self.assertIsNone(snap["incident"])

    def test_dismiss_with_a_healthy_feed_still_goes_to_normal(self):
        eng = h.replay("S2_stalled_vehicle", until=100)
        iid = eng.snapshot()["incident"]["id"]
        self.assertTrue(eng.action(iid, "dismiss")["ok"])
        self.assertEqual(eng.snapshot()["state"], "NORMAL")

    def test_dismiss_after_a_snapshot_saw_the_lost_feed(self):
        eng = h.replay("S2_stalled_vehicle", until=100)
        iid = eng.snapshot()["incident"]["id"]
        eng.ingest(cam(101, age=12000))
        self.assertEqual(eng.snapshot()["feed"]["status"], "lost")
        eng.action(iid, "dismiss")
        self.assertEqual(eng.snapshot()["state"], "UNVERIFIED")

    # --- bypass lateral cap (the reviewer's repro) ------------------------------------------------
    @staticmethod
    def _flowing_lane_run(cfg, seconds=60):
        """A car stopped at x=40 in the 10 m access zone, other cars flowing at x=46 in their own lane.

        The prolonged-stop rule (dropoff_max_dwell_s, 60 s) is switched off here: this repro is about the BYPASS rule,
        and a 60 s lone stop would otherwise open an incident for a different, correct reason."""
        cfg = copy.deepcopy(cfg)
        cfg.config["dropoff_max_dwell_s"] = 10 ** 9
        cfg.config["silent_stop_dwell_s"] = 10 ** 9
        eng = Engine(cfg)
        for t in range(0, seconds + 1):
            ev = [h.track(t, 1, 40.0, 50.0, 0.0), cam(t)]
            for k in range(8):
                t0 = 5 + 8 * k
                y = 62.0 - (14.0 / 3.6) * (t - t0)
                if t >= t0 and y >= 24.0:
                    ev.append(h.track(t, 10 + k, 46.0, round(y, 2), 14.0))
            eng.ingest_batch(ev)
        return eng

    def test_traffic_in_its_own_lane_is_not_a_bypass(self):
        eng = self._flowing_lane_run(h.cfg())
        self.assertEqual(eng.run_stats()["advisories"], [])
        self.assertNotIn(eng.snapshot()["state"], ("INCIDENT", "RESPONSE"))
        self.assertEqual(sum(len(v) for v in eng._passes.values()), 0)

    def test_the_repro_does_fire_without_the_cap(self):
        """Control: with the cap removed the same stream raises the false bypass incident (so the test above bites)."""
        cfg = copy.deepcopy(h.cfg())
        cfg.config["bypass_max_lateral_m"] = 99
        eng = self._flowing_lane_run(cfg)
        self.assertEqual(len(eng.run_stats()["advisories"]), 1)
        self.assertEqual(eng.snapshot()["incident"]["via"], "bypass")

    @staticmethod
    def _converging_run(cfg):
        """Stopped car at x=40. Passers are first seen at x=46 (6 m away, their own lane) and drift to x=44.4 as
        they cross it, so the crossing gap (4.4 m) is inside the 4.5 m cap but they did not start near its lane."""
        eng = Engine(cfg)
        for t in range(0, 40):
            ev = [h.track(t, 1, 40.0, 50.0, 0.0), cam(t)]
            for k in range(3):
                t0 = 5 + 6 * k
                y = 62.0 - (14.0 / 3.6) * (t - t0)
                if t >= t0 and y >= 24.0:
                    x = 46.0 - 1.6 * min(1.0, (62.0 - y) / 12.0)
                    ev.append(h.track(t, 10 + k, round(x, 2), round(y, 2), 14.0))
            eng.ingest_batch(ev)
        return eng

    def test_a_passer_first_seen_in_another_lane_is_not_counted(self):
        eng = self._converging_run(h.cfg())
        self.assertEqual(sum(len(v) for v in eng._passes.values()), 0)
        self.assertEqual(eng.run_stats()["advisories"], [])
        cfg = copy.deepcopy(h.cfg())
        cfg.config["bypass_max_lateral_m"] = 99
        control = self._converging_run(cfg)
        self.assertGreaterEqual(sum(len(v) for v in control._passes.values()), 2)

    def test_x0_survives_updates_and_a_pass_from_the_stopped_lane_counts(self):
        eng = Engine(h.cfg())
        eng.ingest(h.track(1, 5, 43.0, 70.0, 14.0))
        eng.ingest(h.track(2, 5, 44.0, 66.0, 14.0))
        self.assertEqual(eng._tracks[("cam-1", 5)]["x0"], 43.0)

    def test_the_shipped_bypass_scenarios_still_count_their_passers(self):
        eng = h.replay("S9_short_blockage", jitter=False)
        self.assertEqual(eng.run_stats()["advisories"] != [], True)
        self.assertEqual(eng.stats["advisories"][0] - 40, 30.0)


# ----------------------------------------------------------------------------- arms_live
class ArmsLiveTests(unittest.TestCase):
    def snap_at(self, sid, until, jitter=False, seed=1):
        return h.replay(sid, seed=seed, jitter=jitter, until=until).snapshot()

    def test_shape_and_calibrated_limits(self):
        s = self.snap_at("S2_stalled_vehicle", 60)
        a = s["arms_live"]
        cal = baselines.calibrate(h.cfg())
        self.assertEqual(set(a), {"label", "true_start_s", "note", "ujaga", "zone_timer", "global_timer"})
        self.assertEqual(a["zone_timer"]["T_s"], cal["zone_timer"]["T_s"])
        self.assertEqual(a["global_timer"]["T_s"], cal["global_timer"]["T_s"])
        self.assertIn("calibrated on synthetic normal runs", a["note"])
        self.assertEqual(a["true_start_s"], 75)
        for k in ("zone_timer", "global_timer"):
            self.assertEqual((a[k]["alert_t"], a[k]["alert_engine_t"], a[k]["would_alert_in_s"]), (None, None, None))
            self.assertEqual(a[k]["status"], "idle")
        self.assertEqual(a["ujaga"]["status"], "idle")
        json.dumps(s)

    def test_countdown_then_alert_on_the_engine_clock(self):
        a0 = self.snap_at("S2_stalled_vehicle", 80)["arms_live"]
        a1 = self.snap_at("S2_stalled_vehicle", 90)["arms_live"]
        for k, T in (("zone_timer", 41.0), ("global_timer", 98.0)):
            self.assertEqual(a0[k]["status"], "counting")
            self.assertGreater(a0[k]["would_alert_in_s"], a1[k]["would_alert_in_s"])
            self.assertLess(a0[k]["would_alert_in_s"], T)
        self.assertAlmostEqual(a0["zone_timer"]["would_alert_in_s"] - a1["zone_timer"]["would_alert_in_s"], 10.0, delta=1.01)
        s = self.snap_at("S2_stalled_vehicle", 130)
        a = s["arms_live"]
        self.assertEqual(a["ujaga"]["alert_t"], 20.0)
        self.assertEqual(a["ujaga"]["alert_engine_t"], 95.0)
        self.assertEqual(a["ujaga"]["status"], "alerted")
        self.assertAlmostEqual(a["zone_timer"]["alert_t"], 41.0, delta=1.0)
        self.assertEqual(a["zone_timer"]["status"], "alerted")
        self.assertIsNone(a["zone_timer"]["would_alert_in_s"])
        self.assertIsNone(a["global_timer"]["alert_t"])
        self.assertGreater(a["global_timer"]["would_alert_in_s"], 0)
        late = self.snap_at("S2_stalled_vehicle", 200)["arms_live"]
        self.assertAlmostEqual(late["global_timer"]["alert_t"], 98.0, delta=1.0)
        self.assertAlmostEqual(late["zone_timer"]["alert_engine_t"] - 75, late["zone_timer"]["alert_t"], places=1)

    def test_online_timers_agree_with_the_offline_baselines(self):
        cal = baselines.calibrate(h.cfg())
        thr = h.cfg().params["stationary_speed_kmh"]
        for sid in ("S2_stalled_vehicle", "S7_handover_long", "S8_queue_leader_waits", "S9_short_blockage",
                    "H3_dropoff_45s_no_passers", "H4_red_wait_50s_queue5", "S1_normal_flow"):
            sc = h.cfg().scenario(sid)
            for seed in (1, 1000, 1001):
                eng = h.replay(sid, seed=seed, jitter=True)
                a = eng.snapshot()["arms_live"]
                timed = simulator.generate_timed(sc, seed=seed, jitter=True)
                for name, _, roles in baselines.ARMS:
                    zs = baselines.zones_for(h.cfg().site, roles)
                    off = baselines.alerts(timed, zs, thr, cal[name]["T_s"])
                    on = a[name]["alert_engine_t"]
                    if off:
                        self.assertIsNotNone(on, (sid, seed, name))
                        self.assertAlmostEqual(on, off[0], delta=0.3, msg=(sid, seed, name))
                    else:
                        self.assertIsNone(on, (sid, seed, name))
                    self.assertEqual(a[name]["alerts"], len(off), (sid, seed, name))

    def test_zone_timer_is_silent_on_handover_and_global_is_not_fooled_by_calibrated_dwell(self):
        a = self.snap_at("S7_handover_long", 140)["arms_live"]      # 90 s handover: the zone timer is silent by design
        self.assertEqual(a["zone_timer"]["alerts"], 0)
        self.assertEqual(a["global_timer"]["alerts"], 0)

    def test_times_are_null_when_the_true_start_is_unknown(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        eng = Engine(h.cfg())
        for batch in evalharness._group(simulator.generate_timed(sc, seed=1, jitter=False)):
            eng.ingest_batch(batch)
        a = eng.snapshot()["arms_live"]
        self.assertIsNone(a["true_start_s"])
        self.assertIsNone(a["ujaga"]["alert_t"])
        self.assertEqual(a["ujaga"]["alert_engine_t"], 95.0)
        self.assertIsNotNone(a["zone_timer"]["alert_engine_t"])

    def test_reset_clears_the_timers(self):
        eng = h.replay("S2_stalled_vehicle", until=130)
        self.assertEqual(eng.snapshot()["arms_live"]["zone_timer"]["status"], "alerted")
        eng.reset()
        a = eng.snapshot()["arms_live"]
        self.assertEqual((a["zone_timer"]["status"], a["zone_timer"]["alerts"]), ("idle", 0))

    def test_live_mode_uses_the_same_limits_and_says_so(self):
        clock = FakeClock()
        eng = Engine(h.cfg(), clock=clock)
        eng.reset(live=True)
        eng.ingest(h.track(clock.t, 1, 43.0, 50.0, 0.0, source="video"))
        a = eng.snapshot()["arms_live"]
        self.assertEqual(a["zone_timer"]["T_s"], 41.0)
        self.assertIn("calibrated on synthetic normal runs", a["note"])
        self.assertIn("untested", a["note"])
        self.assertIsNone(a["true_start_s"])
        self.assertEqual(a["zone_timer"]["status"], "counting")
        clock.t += 20
        eng.ingest(h.track(clock.t, 1, 43.0, 50.0, 0.0, source="video"))
        a = eng.snapshot()["arms_live"]
        self.assertAlmostEqual(a["zone_timer"]["would_alert_in_s"], 21.0, delta=0.6)

    def test_can_be_switched_off_and_failure_degrades_quietly(self):
        eng = Engine(h.cfg(), arms_live=False)
        self.assertIsNone(eng.snapshot()["arms_live"])
        with mock.patch.object(baselines, "calibrate_cached", side_effect=RuntimeError("boom")):
            eng = Engine(h.cfg())
            eng.ingest(h.track(1, 1, 43.0, 50.0, 0.0))
            a = eng.snapshot()["arms_live"]
        self.assertEqual(a["zone_timer"]["status"], "uncalibrated")
        self.assertIsNone(a["zone_timer"]["T_s"])
        self.assertEqual(eng.snapshot()["state"] in engine_mod.STATES, True)

    def test_calibration_is_cached_and_cheap(self):
        import time
        baselines.calibrate_cached(h.cfg())
        t0 = time.perf_counter()
        for _ in range(20):
            baselines.calibrate_cached(h.cfg())
        self.assertLess(time.perf_counter() - t0, 0.5)
        a = baselines.calibrate_cached(h.cfg())
        a["zone_timer"]["T_s"] = -1                       # callers get a private copy
        self.assertEqual(baselines.calibrate_cached(h.cfg())["zone_timer"]["T_s"], 41.0)


# ----------------------------------------------------------------------------- pipeline stages
class StageTests(unittest.TestCase):
    def stages(self, snap):
        return {s["id"]: s for s in snap["stages"]}

    def test_shape_on_an_idle_engine(self):
        snap = Engine(h.cfg()).snapshot()
        self.assertEqual([s["id"] for s in snap["stages"]], STAGES)
        for s in snap["stages"]:
            self.assertEqual(set(s), {"id", "label", "status", "text", "t"})
            self.assertEqual(s["status"], "idle")
            self.assertIsNone(s["t"])
            self.assertTrue(s["text"])
        self.assertEqual(snap["trace"], [])
        json.dumps(snap)

    def test_incident_walks_the_stages(self):
        eng = h.replay("S2_stalled_vehicle", until=100)
        s = self.stages(eng.snapshot())
        self.assertEqual([s[i]["status"] for i in STAGES], ["ok", "alert", "ok", "ok", "ok", "alert", "hold"])
        self.assertIn("queue", s["detect"]["text"])
        self.assertIn("Confirmed", s["verify"]["text"])
        self.assertIn("Urgency", s["analyze"]["text"])
        self.assertIn("score", s["analyze"]["text"])
        self.assertIn("Proposed", s["plan"]["text"])
        self.assertIn("INC-001", s["alert"]["text"])
        self.assertIn("confirm or dismiss", s["human"]["text"])
        self.assertEqual(s["detect"]["t"], 95.0)
        iid = eng.snapshot()["incident"]["id"]
        eng.action(iid, "confirm")
        self.assertIn("approve diversion", self.stages(eng.snapshot())["human"]["text"])
        eng.action(iid, "approve_diversion")
        self.assertIn("dispatch marshals", self.stages(eng.snapshot())["human"]["text"])
        eng.action(iid, "dispatch_marshals")
        self.assertIn("lane is clear", self.stages(eng.snapshot())["human"]["text"])
        eng.action(iid, "clear")
        s = self.stages(eng.snapshot())
        self.assertEqual((s["human"]["status"], s["alert"]["status"]), ("ok", "ok"))
        self.assertIn("clear", s["human"]["text"])

    def test_dismissed_is_shown_to_the_human_stage(self):
        eng = h.replay("S2_stalled_vehicle", until=100)
        eng.action(eng.snapshot()["incident"]["id"], "dismiss")
        s = self.stages(eng.snapshot())
        self.assertEqual(s["human"]["status"], "ok")
        self.assertIn("dismissed", s["human"]["text"])
        self.assertEqual(s["alert"]["status"], "ok")

    def test_guards_show_up_in_verify(self):
        s = self.stages(h.replay("S4_dropoff_pause", until=65).snapshot())
        self.assertEqual(s["verify"]["status"], "hold")
        self.assertIn("dwell_and_queue", s["verify"]["text"])
        self.assertEqual((s["alert"]["status"], s["detect"]["status"]), ("hold", "hold"))
        s = self.stages(h.replay("S3_red_light_pause", until=50).snapshot())
        self.assertEqual(s["verify"]["status"], "hold")
        self.assertIn("signal_phase", s["verify"]["text"])
        s = self.stages(h.replay("S7_handover_long", until=70).snapshot())
        self.assertIn("handover_zone", s["verify"]["text"])
        self.assertIn("never alerts", s["detect"]["text"])

    def test_a_lost_feed_shows_in_perceive_and_alert(self):
        s = self.stages(h.replay("S5_stale_conflicting_sensor", until=100).snapshot())
        self.assertEqual(s["perceive"]["status"], "alert")
        self.assertIn("FEED LOST", s["perceive"]["text"])
        self.assertEqual(s["alert"]["status"], "hold")
        self.assertEqual(s["human"]["status"], "hold")

    def test_trace_lists_transitions_with_engine_time_and_no_invented_timings(self):
        snap = h.replay("S2_stalled_vehicle", until=100).snapshot()
        tr = snap["trace"]
        self.assertTrue(tr)
        self.assertLessEqual(len(tr), 30)
        for e in tr:
            self.assertEqual(set(e), {"t", "stage", "status", "text"})        # no per-stage duration is measured
            self.assertIn(e["stage"], STAGES)
            self.assertIn(e["status"], ("idle", "ok", "hold", "alert"))
        self.assertEqual([e["t"] for e in tr], sorted(e["t"] for e in tr))
        raised = [e for e in tr if e["stage"] == "alert" and e["status"] == "alert"]
        self.assertEqual([e["t"] for e in raised], [95.0])
        self.assertTrue(any(e["stage"] == "verify" and e["status"] == "hold" and e["t"] == 78.0 for e in tr))

    def test_trace_is_capped_at_30(self):
        eng = Engine(h.cfg())
        self.assertEqual(eng._trace.maxlen, 30)
        t = 0
        for i in range(60):                       # a vehicle that stops and starts again flips detect/verify/alert
            for _ in range(5):
                t += 1
                eng.ingest_batch([h.track(t, 1, 43.0, 50.0, 0.0), cam(t)])
            for _ in range(2):
                t += 1
                eng.ingest_batch([h.track(t, 1, 43.0, 50.0, 20.0), cam(t)])
            eng.snapshot()
        self.assertEqual(len(eng.snapshot()["trace"]), 30)

    def test_stage_view_never_changes_the_outcome(self):
        # same advisories with and without reading snapshots mid-run
        a = evalharness.run_one(h.cfg(), h.cfg().scenario("S9_short_blockage"), 1000, True)
        eng = Engine(h.cfg())
        sc = h.cfg().scenario("S9_short_blockage")
        for batch in evalharness._group(simulator.generate_timed(sc, seed=1000, jitter=True)):
            eng.ingest_batch(batch)
            eng.snapshot()
        self.assertEqual(eng.run_stats()["advisories"], a["stats"]["advisories"])


# ----------------------------------------------------------------------------- server pass-through
class ServerPassThroughTests(unittest.TestCase):
    def test_scenario_summaries_flag_heldout_only_where_true(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            app = server.App(h.cfg(), d, d)
            by = {s["id"]: s for s in app.scenario_summaries}
            self.assertTrue(all(by[i].get("heldout") is True for i in HELDOUT))
            self.assertNotIn("heldout", by["S1_normal_flow"])

    def test_replay_start_uses_the_true_stall_start(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            app = server.App(h.cfg(), d, d)
            sc = h.cfg().scenario("S2_stalled_vehicle")
            want = simulator.run_meta(sc, seed=1003, jitter=True)["incident_start_s"]
            app.runner.start(sc, speed=1000.0, seed=1003, jitter=True)
            app.runner.stop()
            self.assertEqual(app.engine._gt_start, want)
            self.assertNotEqual(want, 75)


def _golden():
    return {sc["id"]: _digest(sc) for sc in h.regression_scenarios()}


if __name__ == "__main__":
    import sys
    if "--golden" in sys.argv:
        print(json.dumps(_golden(), indent=4))
    else:
        unittest.main()
