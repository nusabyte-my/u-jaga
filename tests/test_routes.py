"""v1.4 routes: loader, per-route simulator, engine on every route, server site switching, route eval.

Everything is SYNTHETIC. Counts come from the config files, never from literals. These tests check that the
frozen rules run on every route layout without site 1 assumptions; they do not assert that a route scenario
passes its `expect` (that outcome is reported by the eval, not pinned here)."""
import copy
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import tests.helpers as h
from tests.test_review_fixes import GOLDEN, _digest
from ujaga import baselines, config as config_mod, evalharness, geometry, router, server, simulator
from ujaga.engine import Engine
from ujaga.storage import MemoryStore

SCENARIOS_PATH = os.path.join(h.ROOT, "sim", "scenarios.json")
ROUTES_PATH = os.path.join(h.ROOT, "sim", "routes.json")


def raw_routes():
    with open(ROUTES_PATH, encoding="utf-8") as fh:
        return json.load(fh)["routes"]


def route_ids():
    return [r["id"] for r in raw_routes()]


def default_id():
    return h.cfg().site_id


def suffix(sc):
    return sc["id"].split("_", 1)[1]


class _TmpSim(unittest.TestCase):
    """A temp directory holding copies of scenarios.json and routes.json that a test may corrupt."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ujaga-routes-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        shutil.copy(SCENARIOS_PATH, os.path.join(self.tmp, "scenarios.json"))
        with open(ROUTES_PATH, encoding="utf-8") as fh:
            self.routes_doc = json.load(fh)

    def write_routes(self, doc=None):
        with open(os.path.join(self.tmp, "routes.json"), "w", encoding="utf-8") as fh:
            json.dump(doc if doc is not None else self.routes_doc, fh)

    def load(self):
        return config_mod.load(os.path.join(self.tmp, "scenarios.json"))


# ----------------------------------------------------------------------------- loader
class LoaderTests(unittest.TestCase):
    def test_sites_and_counts_come_from_the_files(self):
        cfg = h.cfg()
        self.assertEqual(list(cfg.sites), [default_id()] + route_ids())
        self.assertEqual(len(cfg.all_scenarios), len(cfg.scenarios) + sum(len(r["scenarios"]) for r in raw_routes()))
        ids = [s["id"] for s in cfg.all_scenarios]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[:len(cfg.scenarios)], [s["id"] for s in cfg.scenarios])   # site 1 first

    def test_cfg_scenarios_stay_site_1_only_and_unchanged(self):
        cfg = h.cfg()
        self.assertTrue(all(cfg.site_of(s) == default_id() for s in cfg.scenarios))
        self.assertTrue(all("layout" not in s for s in cfg.scenarios))
        for loaded, raw in zip(cfg.scenarios, cfg.raw["scenarios"]):
            self.assertEqual({k: v for k, v in loaded.items() if k != "site_id"}, raw)
        self.assertEqual(cfg.site["id"], default_id())

    def test_route_scenarios_get_layout_and_site_id(self):
        cfg = h.cfg()
        for r in raw_routes():
            scs = [s for s in cfg.all_scenarios if s.get("site_id") == r["id"]]
            self.assertEqual([s["id"] for s in scs], [s["id"] for s in r["scenarios"]])
            for s in scs:
                self.assertEqual(s["group"], "transfer")
                self.assertFalse(s.get("heldout"))
                self.assertEqual(s["layout"]["site_id"], r["id"])
                for k, v in r["layout"].items():
                    self.assertEqual(s["layout"][k], v)
                self.assertTrue(s["id"].startswith("R"))

    def test_for_site(self):
        cfg = h.cfg()
        self.assertIs(cfg.for_site(default_id()), cfg)
        for sid in route_ids():
            sub = cfg.for_site(sid)
            self.assertEqual(sub.site["id"], sid)
            self.assertIs(sub.config, cfg.config)                  # thresholds are shared, never copied or changed
            self.assertEqual([s["id"] for s in sub.scenarios],
                             [s["id"] for s in cfg.all_scenarios if s.get("site_id") == sid])
            self.assertEqual(sub.params, cfg.params)
            self.assertIs(sub.scenario(sub.scenarios[0]["id"]), sub.scenarios[0])
        with self.assertRaises(ValueError):
            cfg.for_site("site-nope")

    def test_scenario_lookup_searches_every_site(self):
        cfg = h.cfg()
        for s in cfg.all_scenarios:
            self.assertIs(cfg.scenario(s["id"]), s)
        self.assertIsNone(cfg.scenario("R9_nothing"))

    def test_every_route_has_the_contract_scenarios(self):
        base = {"normal_flow", "stalled_vehicle", "red_light_pause", "dropoff_pause", "short_blockage",
                "prolonged_lone_stall"}
        kinds = set()
        for r in raw_routes():
            names = [suffix(s) for s in r["scenarios"]]
            self.assertEqual(len(names), len(set(names)))
            self.assertTrue(base <= set(names), r["id"])
            item6 = {"stale_or_conflicting_feed", "diversion_crossing_risk"} & set(names)
            self.assertEqual(len(item6), 1, r["id"])
            kinds |= item6
            self.assertIn(len(names), (7, 8))
            if r["kind"] in ("dropoff_kerb", "signalised_arm"):
                self.assertIn("queue_leader_waits", names)
            self.assertEqual({s["id"].split("_", 1)[0] for s in r["scenarios"]}, {"R%s" % r["id"].split("-")[-1].lstrip("0")})
        self.assertEqual(kinds, {"stale_or_conflicting_feed", "diversion_crossing_risk"})   # at least one of each

    def test_route_geometry_is_physically_sensible(self):
        for r in raw_routes():
            site, lay = r["site"], r["layout"]
            zones = site["zones"]
            acc, que = zones["access_zone"], zones["queue_zone"]
            ax = (min(p[0] for p in acc["polygon"]), max(p[0] for p in acc["polygon"]))
            ay = (min(p[1] for p in acc["polygon"]), max(p[1] for p in acc["polygon"]))
            qy = (min(p[1] for p in que["polygon"]), max(p[1] for p in que["polygon"]))
            self.assertTrue(ax[0] < lay["lane_x"] < ax[1])
            self.assertEqual(site["stop_line_y"], ay[1])                    # queue sits above the stop line
            self.assertEqual(lay["queue_y_bottom"], qy[0])
            self.assertEqual(lay["queue_y_top"], qy[1])
            self.assertEqual(qy[0], ay[1])
            self.assertTrue(ay[0] <= lay["stall_y"] < lay["stop_line_vehicle_y"] <= ay[1])
            self.assertEqual(lay["zone_breaks"]["access_bottom_y"], ay[0])
            if "handover_zone" in zones:
                hz = zones["handover_zone"]
                self.assertTrue(hz.get("never_alerts"))
                self.assertTrue(geometry.point_in_polygon(*lay["handover_xy"], hz["polygon"]))
                for fy in lay["follower_y"]:
                    self.assertTrue(geometry.point_in_polygon(lay["lane_x"], fy, acc["polygon"]))
                    self.assertGreater(fy - lay["handover_xy"][1], 1.0)          # leader is closer to the exit
            if "crossing_zone" in zones:
                cz = min(p[1] for p in zones["crossing_zone"]["polygon"])
                self.assertEqual(lay["zone_breaks"]["crossing_bottom_y"], cz)
            self.assertEqual(bool(acc.get("critical_access")), r["kind"] == "emergency_approach")

    def test_road_graph_has_main_and_an_alternative(self):
        for r in raw_routes():
            g = r["site"]["road_graph"]
            edges = {e["id"]: e for e in g["edges"]}
            main = edges["main"]
            acc = r["site"]["zones"]["access_zone"]["polygon"]
            nodes = {n: v["xy"] for n, v in g["nodes"].items()}
            blocked = [e["id"] for e in g["edges"]
                       if geometry.segment_crosses_polygon(nodes[e["from"]], nodes[e["to"]], acc)]
            self.assertEqual(blocked, ["main"], r["id"])                       # only main crosses the access lane
            others = [e for e in g["edges"] if e["id"] != "main"]
            sinks = [n for n in g["nodes"] if n not in {e["from"] for e in g["edges"]}]
            self.assertEqual(len(sinks), 1)
            alt = router.dijkstra(others, main["from"], sinks[0])
            self.assertIsNotNone(alt)
            self.assertGreaterEqual(len(alt[1]), 2)
            if "crossing_zone" in r["site"]["zones"]:
                self.assertEqual(main["ped_exposure"], "crossing_zone")


class LoaderValidationTests(_TmpSim):
    def test_missing_routes_file_means_site_1_only(self):
        cfg = self.load()
        self.assertEqual(list(cfg.sites), [default_id()])
        self.assertEqual(len(cfg.all_scenarios), len(cfg.scenarios))

    def test_valid_copy_loads(self):
        self.write_routes()
        self.assertEqual(list(self.load().sites), [default_id()] + route_ids())

    def _expect_error(self, mutate, text):
        doc = copy.deepcopy(self.routes_doc)
        mutate(doc)
        self.write_routes(doc)
        with self.assertRaises(ValueError) as cm:
            self.load()
        self.assertIn(text, str(cm.exception))

    def test_duplicate_route_id(self):
        self._expect_error(lambda d: d["routes"][1].update(id=d["routes"][0]["id"]), "")

    def test_duplicate_scenario_id_across_files(self):
        def m(d):
            d["routes"][0]["scenarios"][0]["id"] = "S1_normal_flow"
        self._expect_error(m, "duplicate scenario id")

    def test_duplicate_scenario_id_within_routes(self):
        def m(d):
            d["routes"][1]["scenarios"][0]["id"] = d["routes"][0]["scenarios"][0]["id"]
        self._expect_error(m, "duplicate scenario id")

    def test_zone_must_be_a_rectangle(self):
        def m(d):
            d["routes"][0]["site"]["zones"]["queue_zone"]["polygon"] = [[0, 0], [5, 0], [5, 5]]
        self._expect_error(m, "rectangle")

    def test_zone_must_be_axis_aligned(self):
        def m(d):
            d["routes"][0]["site"]["zones"]["queue_zone"]["polygon"] = [[0, 0], [5, 1], [6, 6], [0, 5]]
        self._expect_error(m, "rectangle")

    def test_zones_must_not_overlap(self):
        def m(d):
            z = d["routes"][0]["site"]["zones"]
            z["handover_zone"]["polygon"] = copy.deepcopy(z["access_zone"]["polygon"])
        self._expect_error(m, "overlap")

    def test_main_edge_required(self):
        def m(d):
            for e in d["routes"][0]["site"]["road_graph"]["edges"]:
                if e["id"] == "main":
                    e["id"] = "primary"
        self._expect_error(m, "main")

    def test_alternative_path_required(self):
        def m(d):
            g = d["routes"][0]["site"]["road_graph"]
            g["edges"] = [e for e in g["edges"] if e["id"] in ("main", "j_out")]
        self._expect_error(m, "alternative")

    def test_edge_nodes_must_exist(self):
        def m(d):
            d["routes"][0]["site"]["road_graph"]["edges"][0]["to"] = "NOWHERE"
        self._expect_error(m, "NOWHERE")

    def test_scenario_needs_the_site_1_fields(self):
        def m(d):
            del d["routes"][0]["scenarios"][0]["expect"]
        self._expect_error(m, "expect")

    def test_site_id_must_match_route_id(self):
        self._expect_error(lambda d: d["routes"][0]["site"].update(id="other"), "site.id")


# ----------------------------------------------------------------------------- simulator
class RouteSimulatorTests(unittest.TestCase):
    def test_site_1_streams_unchanged(self):
        for sc in h.regression_scenarios():
            if sc["id"] in GOLDEN:
                self.assertEqual(_digest(sc), GOLDEN[sc["id"]], sc["id"])

    def test_deterministic_per_route_scenario(self):
        for sc in h.cfg().all_scenarios:
            if sc.get("site_id") == default_id():
                continue
            a = list(simulator.generate_timed(sc, seed=4, jitter=True))
            self.assertEqual(a, list(simulator.generate_timed(sc, seed=4, jitter=True)), sc["id"])
            self.assertNotEqual(a, list(simulator.generate_timed(sc, seed=5, jitter=True)), sc["id"])
            self.assertEqual(list(simulator.generate_timed(sc, seed=4)), list(simulator.generate_timed(sc, seed=9)))

    def test_events_carry_the_route_ids_and_stay_inside_their_zones(self):
        cfg = h.cfg()
        for sid in route_ids():
            sub = cfg.for_site(sid)
            lay = cfg.sites[sid]["layout"]
            zones = sub.site["zones"]
            for sc in sub.scenarios:
                for jit in (False, True):
                    for _, ev in simulator.generate_timed(sc, seed=2, jitter=jit):
                        if ev["type"] == "track_update":
                            self.assertEqual(ev["site_id"], sid)
                            self.assertEqual(ev["camera_id"], lay["camera_id"])
                            self.assertIn(ev["zone"], zones, sc["id"])
                            self.assertTrue(geometry.point_in_polygon(ev["x"], ev["y"], zones[ev["zone"]]["polygon"]),
                                            (sc["id"], ev["zone"], ev["x"], ev["y"]))
                        elif ev["type"] == "sensor_speed":
                            self.assertEqual(ev["sensor_id"], lay["sensor_id"])

    def test_run_meta_matches_the_stall_on_a_route(self):
        for sc in h.cfg().all_scenarios:
            if sc.get("site_id") != default_id() and sc.get("stalled_vehicle"):
                meta = {}
                list(simulator.generate_timed(sc, seed=3, jitter=True, meta=meta))
                self.assertEqual(meta, simulator.run_meta(sc, seed=3, jitter=True))

    def test_stalled_vehicle_y_override_and_in_lane_leader(self):
        cfg = h.cfg()
        for sc in cfg.all_scenarios:
            lay = sc.get("layout") or {}
            sv = sc.get("stalled_vehicle") or {}
            if "y" in sv:
                ys = {ev["y"] for _, ev in simulator.generate_timed(sc, seed=1) if ev["type"] == "track_update"
                      and ev["track_id"] == 17}
                self.assertEqual(ys, {float(sv["y"])})
            hv = sc.get("handover_vehicle") or {}
            if hv.get("in_lane"):
                got = {(ev["zone"], ev["x"], ev["y"]) for _, ev in simulator.generate_timed(sc, seed=1)
                       if ev["type"] == "track_update" and ev["track_id"] == 20}
                self.assertEqual(got, {("access_zone", float(lay["lane_x"]), float(lay["stall_y"]))})

    def test_zone_for_y_without_a_crossing_has_none(self):
        lay = {"queue_y_bottom": 40, "zone_breaks": {"access_bottom_y": 30, "crossing_bottom_y": 30}}
        self.assertEqual([simulator._zone_for_y(y, lay) for y in (50, 35, 30, 29, 5)],
                         ["queue_zone", "access_zone", "access_zone", "junction_box", "junction_box"])
        self.assertEqual([simulator._zone_for_y(y) for y in (60, 50, 40, 20)],
                         ["queue_zone", "access_zone", "crossing_zone", "junction_box"])


# ----------------------------------------------------------------------------- engine
class RouteEngineTests(unittest.TestCase):
    def test_engine_runs_every_route_scenario(self):
        cfg = h.cfg()
        for sid in route_ids():
            sub = cfg.for_site(sid)
            for sc in sub.scenarios:
                run = evalharness.run_one(sub, sc, seed=1, jitter=False)
                self.assertIn("stats", run, sc["id"])
                eng = Engine(sub)
                self.assertEqual(eng.snapshot()["site_id"], sid)

    def test_engine_holds_no_site_1_names(self):
        for name in ("engine.py", "router.py"):
            with open(os.path.join(h.ROOT, "ujaga", name), encoding="utf-8") as fh:
                src = fh.read()
            for lit in ("N_IN", "school_gate", "DEST", "\"main\"", "'main'"):
                self.assertNotIn(lit, src, "%s still names %s" % (name, lit))

    def test_route_without_a_crossing_zone_does_not_raise(self):
        sub = h.cfg().for_site("site-mall-bay-02")
        self.assertNotIn("crossing_zone", sub.site["zones"])
        eng = Engine(sub)
        sc = sub.scenario("R2_stalled_vehicle")
        eng.set_scenario({"id": sc["id"], "title": sc["title"], "duration_s": sc["duration_s"], "speed": 1.0}, 75)
        for batch in evalharness._group(simulator.generate_timed(sc, seed=1)):
            eng.ingest_batch(batch)
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "INCIDENT")
        self.assertEqual(snap["approach"]["pedestrians"], 0)
        iid = snap["incident"]["id"]
        for act in ("confirm", "approve_diversion", "dispatch_marshals"):
            self.assertTrue(eng.action(iid, act)["ok"], act)
        div = eng.snapshot()["incident"]["diversion"]
        self.assertEqual(div["proposed"]["route"], "east")
        self.assertEqual(div["proposed"]["edges"], ["e1", "e2", "e3"])
        m = eng.marshal()
        self.assertTrue(m["active"])
        self.assertFalse(any("Crossing" in p["label"] for p in m["stand_points"]))

    def test_emergency_access_factor_follows_critical_access_of_the_active_site(self):
        cfg = h.cfg()
        got = {}
        for sid in route_ids():
            sub = cfg.for_site(sid)
            sc = sub.scenario("R%s_stalled_vehicle" % sid.split("-")[-1].lstrip("0"))
            eng = Engine(sub)
            eng.set_scenario({"id": sc["id"], "title": sc["title"], "duration_s": sc["duration_s"], "speed": 1.0}, 75)
            for batch in evalharness._group(simulator.generate_timed(sc, seed=1)):
                eng.ingest_batch(batch)
            inc = eng.snapshot()["incident"]
            self.assertIsNotNone(inc, sid)
            got[sid] = (inc["factors"]["emergency_access"], bool(sub.site["zones"]["access_zone"].get("critical_access")))
        for sid, (factor, critical) in got.items():
            self.assertEqual(factor, 1.0 if critical else 0.5, sid)

    def test_diversion_rejects_the_busy_detour_on_a_route(self):
        for sid, sc_id in (("site-hospital-b-03", "R3_diversion_crossing_risk"),
                           ("site-junction-05", "R5_diversion_crossing_risk")):
            sub = h.cfg().for_site(sid)
            run = evalharness.run_one(sub, sub.scenario(sc_id), seed=1, jitter=False)
            div = run["diversion"]
            self.assertEqual([(r["route"], r["reason"]) for r in div["rejected"]], [("west", "ped_exposure on w3")])
            self.assertEqual(div["proposed"]["route"], "east")

    def test_set_site_switches_zones_and_resets_the_run(self):
        cfg = h.cfg()
        eng = Engine(cfg)
        h.replay("S2_stalled_vehicle", engine=eng)
        self.assertEqual(eng.snapshot()["state"], "INCIDENT")
        eng.set_site(cfg.for_site("site-mall-bay-02"))
        snap = eng.snapshot()
        self.assertEqual(snap["site_id"], "site-mall-bay-02")
        self.assertEqual(snap["state"], "NORMAL")
        self.assertIsNone(snap["incident"])
        self.assertEqual(eng.stop_y, 40.0)
        self.assertEqual(eng.zones, cfg.sites["site-mall-bay-02"]["site"]["zones"])
        eng.set_site(cfg)
        self.assertEqual(eng.snapshot()["site_id"], default_id())
        self.assertEqual(eng.stop_y, 56.0)

    def test_set_site_tells_the_store(self):
        store = MemoryStore()
        eng = Engine(h.cfg(), store=store)
        eng.set_site(h.cfg().for_site("site-junction-05"))
        self.assertEqual(store.site_id, "site-junction-05")

    def test_postgres_store_registers_the_site_before_filing_incidents(self):
        from tests.test_storage import fake_store
        st, log = fake_store()
        eng = Engine(h.cfg(), store=st)
        eng.set_site(h.cfg().for_site("site-junction-05"))
        self.assertTrue(st.flush())
        sites = [p for sql, p in log if "INSERT INTO sites" in sql]
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0]["id"], "site-junction-05")
        self.assertEqual(st.site_id, "site-junction-05")
        st.close()

    def test_snapshot_site_id_on_the_default_engine(self):
        self.assertEqual(Engine(h.cfg()).snapshot()["site_id"], default_id())


# ----------------------------------------------------------------------------- baselines and eval
class RouteEvalTests(unittest.TestCase):
    def test_each_route_is_calibrated_on_its_own_normal_runs(self):
        cfg = h.cfg()
        for sid in route_ids():
            sub = cfg.for_site(sid)
            cal = baselines.calibrate(sub)
            want = [s["id"] for s in sub.scenarios if s["ground_truth"]["incident"] is False and not s.get("heldout")]
            self.assertEqual(cal["scenarios"], want)
            self.assertTrue(all(i.startswith("R") for i in cal["scenarios"]))

    def test_run_for_a_route_has_the_site_1_shape_plus_site_keys(self):
        cfg = h.cfg()
        sid = route_ids()[0]
        res = evalharness.run(cfg, repeat=2, site_id=sid)
        base = evalharness.run(cfg, repeat=2)
        self.assertEqual(set(base) - set(res), set())
        self.assertEqual(res["site_id"], sid)
        self.assertEqual(res["short"], cfg.sites[sid]["short"])
        self.assertEqual(res["kind"], cfg.sites[sid]["kind"])
        self.assertEqual([s["id"] for s in res["scenarios"]], [s["id"] for s in cfg.for_site(sid).scenarios])
        self.assertTrue(all(s["group"] == "transfer" for s in res["scenarios"]))
        self.assertEqual(res["calibration"]["scenarios"], baselines.calibrate(cfg.for_site(sid))["scenarios"])
        self.assertEqual(list(res["arms"]), ["ujaga", "zone_timer", "global_timer"])
        self.assertIn("transfer", res["note"].lower())
        self.assertEqual(base["site_id"], default_id())
        self.assertEqual([s["id"] for s in base["scenarios"]], [s["id"] for s in h.regression_scenarios()])

    def test_site_1_result_does_not_depend_on_routes_being_loaded(self):
        cfg = h.cfg()
        a = evalharness.run(cfg, repeat=2)
        bare = config_mod.Config(site=cfg.site, config=cfg.config, scenarios=cfg.scenarios, eval=cfg.eval, raw=cfg.raw)
        b = evalharness.run(bare, repeat=2)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_unknown_site_raises(self):
        with self.assertRaises(ValueError):
            evalharness.run(h.cfg(), repeat=1, site_id="site-nope")

    def test_run_routes_shape(self):
        cfg = h.cfg()
        res = evalharness.run_routes(cfg, repeat=2)
        self.assertEqual(list(res["sites"]), list(cfg.sites))
        self.assertEqual(res["repeat"], 2)
        self.assertEqual(res["label"], "SYNTHETIC")
        self.assertIn("transfer test", res["freeze_note"])
        self.assertEqual([r["site_id"] for r in res["summary"]], list(cfg.sites))
        for row in res["summary"]:
            full = res["sites"][row["site_id"]]
            self.assertEqual(row["scenarios"], len(full["scenarios"]))
            self.assertEqual(row["scenarios_passed"], sum(1 for s in full["scenarios"] if s["pass"]))
            self.assertEqual(list(row["arms"]), ["ujaga", "zone_timer", "global_timer"])
            self.assertEqual(row["arms"]["zone_timer"]["T_s"], full["calibration"]["zone_timer"]["T_s"])
            self.assertEqual(row["arms"]["global_timer"]["T_s"], full["calibration"]["global_timer"]["T_s"])
            for k in ("recall", "false_alerts", "latency_s"):
                self.assertIn(k, row["arms"]["ujaga"])
        self.assertEqual(json.dumps(res["sites"][default_id()]["calibration"], sort_keys=True),
                         json.dumps(evalharness.run(cfg, repeat=2)["calibration"], sort_keys=True))


# ----------------------------------------------------------------------------- server
class RouteServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.create_server("127.0.0.1", 0, h.cfg())
        cls.app = cls.httpd.app
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.addCleanup(self.back_to_default)

    def back_to_default(self):
        self.call("POST", "/api/scenario/stop", {})
        self.app.switch_site(default_id())
        self.call("POST", "/api/scenario/stop", {})

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            out = json.loads(e.read().decode() or "null")
            e.close()
            return e.code, out

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, {} if body is None else body)

    def wait_state(self, state, timeout=20):
        end = time.time() + timeout
        snap = None
        while time.time() < end:
            snap = self.get("/api/state")[1]
            if snap["state"] == state:
                return snap
            time.sleep(0.1)
        self.fail("never reached %s (last %s)" % (state, snap and snap["state"]))

    def first_route_scenario(self, sid):
        return next(s for s in h.cfg().all_scenarios if s.get("site_id") == sid)

    def test_sites_endpoint(self):
        st, body = self.get("/api/sites")
        cfg = h.cfg()
        self.assertEqual(st, 200)
        self.assertEqual(body["default"], default_id())
        self.assertEqual(body["active"], default_id())
        self.assertEqual([s["id"] for s in body["sites"]], list(cfg.sites))
        for s in body["sites"]:
            self.assertEqual(set(s), {"id", "name", "short", "kind", "scenario_count", "critical_access"})
            self.assertEqual(s["scenario_count"], len(cfg.for_site(s["id"]).scenarios))
            zones = cfg.sites[s["id"]]["site"]["zones"]
            self.assertEqual(s["critical_access"], bool(zones["access_zone"].get("critical_access")))
            self.assertEqual(s["short"], cfg.sites[s["id"]]["short"])

    def test_site_endpoint_active_and_by_id(self):
        cfg = h.cfg()
        st, body = self.get("/api/site")
        self.assertEqual((st, body["site_id"]), (200, default_id()))
        self.assertEqual(body["site"], cfg.site)
        self.assertEqual(body["config"], cfg.config)
        for sid in route_ids():
            st, body = self.get("/api/site?site_id=" + sid)
            self.assertEqual(st, 200)
            self.assertEqual(body["site_id"], sid)
            self.assertEqual(body["site"], cfg.sites[sid]["site"])
            self.assertEqual(body["config"], cfg.config)       # thresholds are shared and frozen
        self.assertEqual(self.get("/api/site?site_id=site-nope")[0], 404)
        self.assertEqual(self.get("/api/site")[1]["site_id"], default_id())     # asking did not switch

    def test_scenarios_entries_carry_site_and_group(self):
        cfg = h.cfg()
        st, scs = self.get("/api/scenarios")
        self.assertEqual(st, 200)
        self.assertEqual([s["id"] for s in scs], [s["id"] for s in cfg.all_scenarios])
        for s, raw in zip(scs, cfg.all_scenarios):
            self.assertEqual(s["site_id"], cfg.site_of(raw))
            self.assertEqual(s["site_short"], cfg.sites[s["site_id"]]["short"])
            want = raw.get("group") or ("heldout" if raw.get("heldout") else "regression")
            self.assertEqual(s["group"], want)
            self.assertEqual(bool(s.get("heldout")), bool(raw.get("heldout")))
        self.assertEqual({s["group"] for s in scs}, {"regression", "heldout", "transfer"})

    def test_starting_a_route_scenario_switches_the_site(self):
        cfg = h.cfg()
        engine_before = self.app.engine
        for sid in route_ids():
            sc = self.first_route_scenario(sid)
            st, res = self.post("/api/scenario/start", {"scenario_id": sc["id"], "speed": 40})
            self.assertEqual(st, 200)
            self.assertEqual((res["site_id"], res["switched"]), (sid, True))
            snap = self.get("/api/state")[1]
            self.assertEqual(snap["site_id"], sid)
            self.assertEqual(snap["scenario"]["id"], sc["id"])
            site = self.get("/api/site")[1]
            self.assertEqual((site["site_id"], site["site"]), (sid, cfg.sites[sid]["site"]))
            self.assertEqual(self.get("/api/sites")[1]["active"], sid)
            # a second scenario on the same site does not switch
            st, res = self.post("/api/scenario/start", {"scenario_id": sc["id"], "speed": 40})
            self.assertEqual((st, res["switched"]), (200, False))
        self.assertIs(self.app.engine, engine_before)           # the same engine object: SSE, beacon and store keep working
        st, res = self.post("/api/scenario/start", {"scenario_id": cfg.scenarios[0]["id"], "speed": 40})
        self.assertEqual((res["site_id"], res["switched"]), (default_id(), True))
        self.assertEqual(self.get("/api/state")[1]["site_id"], default_id())

    def test_switch_while_replaying_stops_the_replay_and_starts_clean(self):
        self.post("/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 1})
        time.sleep(0.5)
        self.assertTrue(self.app.runner.running())
        sc = self.first_route_scenario("site-hub-dropoff-04")
        st, res = self.post("/api/scenario/start", {"scenario_id": sc["id"], "speed": 1})
        self.assertEqual((st, res["switched"]), (200, True))
        snap = self.get("/api/state")[1]
        self.assertEqual((snap["site_id"], snap["scenario"]["id"]), ("site-hub-dropoff-04", sc["id"]))
        self.assertEqual(snap["state"], "NORMAL")
        self.assertEqual(snap["incident"], None)

    def test_stop_keeps_the_active_site(self):
        sc = self.first_route_scenario(route_ids()[0])
        self.post("/api/scenario/start", {"scenario_id": sc["id"], "speed": 40})
        self.assertEqual(self.post("/api/scenario/stop", {})[0], 200)
        self.assertEqual(self.get("/api/state")[1]["site_id"], route_ids()[0])

    def test_unknown_scenario_still_404_and_does_not_switch(self):
        self.assertEqual(self.post("/api/scenario/start", {"scenario_id": "R9_nothing"})[0], 404)
        self.assertEqual(self.get("/api/sites")[1]["active"], default_id())

    def test_incident_on_a_route_is_stored_under_that_site(self):
        sid = "site-mall-bay-02"
        self.post("/api/scenario/start", {"scenario_id": "R2_stalled_vehicle", "speed": 60})
        snap = self.wait_state("INCIDENT")
        self.assertEqual(snap["site_id"], sid)
        self.assertEqual(self.app.store.site_id, sid)
        rows = self.get("/api/history")[1]["incidents"]
        self.assertTrue(rows)

    def test_cross_site_ingest_is_rejected_with_400(self):
        route = route_ids()[0]
        self.post("/api/scenario/start", {"scenario_id": self.first_route_scenario(route)["id"], "speed": 100})
        self.post("/api/scenario/stop", {})
        now = time.time()
        wrong = {"type": "track_update", "site_id": default_id(), "camera_id": "cam-9", "ts": now,
                 "track_id": 1, "x": 30, "y": 70, "speed_kmh": 20}
        st, body = self.post("/api/ingest", wrong)
        self.assertEqual(st, 400)
        self.assertIn(route, body["error"])
        self.assertIn(default_id(), body["error"])
        nosite = {k: v for k, v in wrong.items() if k != "site_id"}      # no site_id: goes to the active site, as before
        st, body = self.post("/api/ingest", [dict(nosite, site_id=route), dict(nosite, track_id=2)])
        self.assertEqual((st, body["accepted"]), (200, 2))
        st, _ = self.post("/api/ingest", [dict(nosite, site_id=route), dict(wrong, track_id=3)])
        self.assertEqual(st, 400)       # one foreign event rejects the whole batch
        self.assertEqual(self.get("/api/sites")[1]["active"], route)
        self.assertEqual(self.post("/api/ingest", nosite)[0], 200)

    def test_default_site_ingest_is_unchanged(self):
        ev = {"type": "sensor_speed", "ts": time.time(), "sensor_id": "road-1", "speed_kmh": 30}
        self.assertEqual(self.post("/api/ingest", ev)[0], 200)
        self.assertEqual(self.post("/api/ingest", dict(ev, site_id=default_id()))[0], 200)
        self.assertEqual(self.post("/api/ingest", dict(ev, site_id="site-nope"))[0], 400)

    def test_video_start_path_returns_to_the_default_site(self):
        self.post("/api/scenario/start", {"scenario_id": self.first_route_scenario(route_ids()[0])["id"], "speed": 40})
        self.assertNotEqual(self.app.active_site_id, default_id())
        self.app.reset_run()        # what VideoManager.stop_scenario does: footage is single-calibration
        self.assertEqual(self.app.active_site_id, default_id())
        self.assertEqual(self.get("/api/state")[1]["site_id"], default_id())

    def test_stream_follows_the_switch(self):
        route = route_ids()[0]
        resp = urllib.request.urlopen(self.base + "/api/stream", timeout=20)
        try:
            def next_snapshot():
                for raw in resp:
                    line = raw.decode().strip()
                    if line.startswith("data:"):
                        return json.loads(line[5:])["data"]
            self.assertEqual(next_snapshot()["site_id"], default_id())
            self.post("/api/scenario/start", {"scenario_id": self.first_route_scenario(route)["id"], "speed": 40})
            seen = set()
            for _ in range(60):
                seen.add(next_snapshot()["site_id"])
                if route in seen:
                    break
            self.assertIn(route, seen)
        finally:
            resp.close()

    def test_eval_run_for_a_site_and_for_all(self):
        cfg = h.cfg()
        sid = route_ids()[-1]
        st, res = self.post("/api/eval/run", {"repeat": 2, "site_id": sid})
        self.assertEqual(st, 200)
        self.assertEqual(res["site_id"], sid)
        self.assertEqual([s["id"] for s in res["scenarios"]], [s["id"] for s in cfg.for_site(sid).scenarios])
        self.assertEqual(self.get("/api/eval")[1]["site_id"], sid)
        st, res = self.post("/api/eval/run", {"repeat": 2})
        self.assertEqual((st, res["site_id"]), (200, default_id()))          # no site_id means site 1, as before
        self.assertIn("arms", res)
        st, res = self.post("/api/eval/run", {"repeat": 2, "site_id": "all"})
        self.assertEqual(st, 200)
        self.assertEqual(list(res["sites"]), list(cfg.sites))
        self.assertEqual(len(res["summary"]), len(cfg.sites))
        self.assertEqual(self.get("/api/eval")[1]["summary"], res["summary"])   # GET returns the last kind run
        self.assertNotIn("repeat_capped", res)

    def test_eval_all_is_capped_at_10_and_single_site_at_50(self):
        st, res = self.post("/api/eval/run", {"repeat": 11, "site_id": "all"})
        self.assertEqual((st, res["repeat"], res["repeat_capped"], res["repeat_requested"]), (200, 10, True, 11))
        self.assertEqual(self.post("/api/eval/run", {"repeat": 51, "site_id": "all"})[0], 400)
        self.assertEqual(self.post("/api/eval/run", {"repeat": 51, "site_id": route_ids()[0]})[0], 400)

    def test_eval_rejects_bad_site(self):
        self.assertEqual(self.post("/api/eval/run", {"repeat": 1, "site_id": "site-nope"})[0], 404)
        self.assertEqual(self.post("/api/eval/run", {"repeat": 1, "site_id": 5})[0], 400)


if __name__ == "__main__":
    unittest.main()
