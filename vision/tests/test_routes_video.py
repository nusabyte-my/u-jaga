"""v1.4 routes on the video path (SYNTHETIC): site selection for zones, per-site camera geometry, route render
determinism, site_id in truth and calib. Needs ffmpeg, numpy and PIL for the render tests; those skip cleanly without."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import _setup_path
import homography as hg
import run_video as rvid
import tracking_utils as tu

try:
    import numpy as np  # noqa: F401
    from PIL import Image  # noqa: F401
except ImportError:  # pragma: no cover
    np = None

HAVE = np is not None and shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
ROUTES = os.path.join(_setup_path.REPO_DIR, "sim", "routes.json")
HAVE_ROUTES = os.path.exists(ROUTES)
if np is not None:
    sys.path.insert(0, _setup_path.REPO_DIR)
    sys.path.insert(0, os.path.join(_setup_path.REPO_DIR, "tools"))
    import render_video as rv
    from ujaga import config as config_mod

SITE1 = "site-demo-01"


def route_ids():
    with open(ROUTES) as fh:
        return [r["id"] for r in json.load(fh)["routes"]]


@unittest.skipUnless(HAVE_ROUTES, "sim/routes.json not present")
class TestSiteSelection(unittest.TestCase):
    def test_default_is_site_1(self):
        a = tu.load_site(_setup_path.SCENARIOS)
        b = tu.load_site(_setup_path.SCENARIOS, SITE1)
        c = tu.load_site(_setup_path.SCENARIOS, None)
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertEqual(a[0]["queue_zone"], [(38.0, 56.0), (48.0, 56.0), (48.0, 100.0), (38.0, 100.0)])

    def test_every_route_gets_its_own_zones(self):
        site1 = tu.load_site(_setup_path.SCENARIOS)[0]
        for sid in route_ids():
            zones, meta, cfg = tu.load_site(_setup_path.SCENARIOS, sid)
            self.assertIn("queue_zone", zones)
            self.assertIn("access_zone", zones)
            self.assertNotEqual(zones["queue_zone"], site1["queue_zone"], sid)
            self.assertEqual(cfg, tu.load_site(_setup_path.SCENARIOS)[2], "thresholds are shared by every site")

    def test_zone_of_uses_the_selected_site(self):
        zones, _m, _c = tu.load_site(_setup_path.SCENARIOS, "site-mall-bay-02")
        self.assertEqual(tu.zone_of(30.0, 60.0, zones), "queue_zone")      # lane x 30 on the mall route
        self.assertIsNone(tu.zone_of(43.0, 60.0, tu.load_site(_setup_path.SCENARIOS, "site-mall-bay-02")[0]))
        self.assertEqual(tu.zone_of(43.0, 60.0, tu.load_site(_setup_path.SCENARIOS)[0]), "queue_zone")

    def test_unknown_site_is_an_error(self):
        with self.assertRaises(ValueError) as cm:
            tu.load_site(_setup_path.SCENARIOS, "site-nope")
        self.assertIn("site-demo-01", str(cm.exception))

    def test_catalog_lists_site_1_and_routes(self):
        cat = tu.site_catalog(_setup_path.SCENARIOS)
        self.assertEqual(list(cat)[0], SITE1)
        self.assertEqual(set(cat), {SITE1} | set(route_ids()))
        self.assertEqual(cat[SITE1]["layout"], {})

    def test_site_without_routes_file_is_site_1_only(self):
        tmp = tempfile.mkdtemp(prefix="ujaga-sites-")
        try:
            shutil.copy(_setup_path.SCENARIOS, os.path.join(tmp, "scenarios.json"))
            self.assertEqual(list(tu.site_catalog(os.path.join(tmp, "scenarios.json"))), [SITE1])
            with self.assertRaises(ValueError):
                tu.load_site(os.path.join(tmp, "scenarios.json"), "site-mall-bay-02")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAVE_ROUTES, "sim/routes.json not present")
class TestRunVideoSite(unittest.TestCase):
    def test_parser_has_site_default_none(self):
        self.assertIsNone(rvid.build_parser().parse_args([]).site)
        self.assertEqual(rvid.build_parser().parse_args(["--site", "site-mall-bay-02"]).site, "site-mall-bay-02")

    def _events(self, site):
        zones, meta, cfg = tu.load_site(_setup_path.SCENARIOS, site)
        import stub_source as ss
        h, hi = ss.sample_calibration()
        pipe = rvid.Pipeline(h, hi, zones, meta, cfg, t0=1765000000.0, site_id=site)
        out = []
        for frame in ss.StubSource(duration_s=6.0).frames():
            out += pipe.process(frame)
        return out

    def test_events_carry_site_id_only_when_asked(self):
        self.assertTrue(all("site_id" not in e for e in self._events(None)))
        ev = self._events("site-mall-bay-02")
        self.assertTrue(ev)
        self.assertTrue(all(e["site_id"] == "site-mall-bay-02" for e in ev))

    def test_run_with_unknown_site_exits_2(self):
        out = subprocess.run([sys.executable, os.path.join(_setup_path.VISION_DIR, "run_video.py"), "--stub", "--dry-run",
                              "--no-pace", "--site", "site-nope"], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL)
        self.assertEqual(out.returncode, 2)
        self.assertIn("site-nope", out.stderr)

    def test_stub_dry_run_for_a_route_stamps_site_id(self):
        out = subprocess.run([sys.executable, os.path.join(_setup_path.VISION_DIR, "run_video.py"), "--stub", "--dry-run",
                              "--no-pace", "--max-seconds", "3", "--site", "site-hub-dropoff-04"], capture_output=True,
                             text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = [json.loads(l) for l in out.stdout.splitlines() if l.strip()]
        self.assertTrue(rows)
        self.assertTrue(all(r["site_id"] == "site-hub-dropoff-04" for r in rows))


@unittest.skipUnless(HAVE and HAVE_ROUTES, "numpy, PIL, ffmpeg and sim/routes.json are required")
class TestGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_mod.load(os.path.join(_setup_path.REPO_DIR, "sim", "scenarios.json"))

    def test_site_1_resolves_to_the_original_numbers(self):
        g = rv.site_geometry(self.cfg.site, {})
        self.assertEqual((g["lane_x0"], g["lane_x1"], g["cx"]), (38.0, 48.0, 43.0))
        self.assertEqual((g["road_x0"], g["road_x1"], g["stop"]), (37.0, 49.0, 56.0))
        self.assertEqual((g["y_near"], g["y_far"]), (44.0, 100.0))
        self.assertEqual((g["enter_y"], g["exit_y"], g["mirror_sum"]), (rv.ENTER_Y, rv.EXIT_Y, 156.0))
        self.assertEqual(tuple(g["cam"]), rv.CAM_POS)
        self.assertEqual(g["layby_x1"], 56.0)
        self.assertEqual(g["ped_y"], [38.8, 43.2])
        self.assertEqual(g["ped_x"], [36.9, 49.1])
        self.assertEqual(g["roi_x"], [36.0, 56.0])
        self.assertEqual(g["roi_y"], [44.0, 100.0])
        self.assertEqual(rv.scene_objects(g), (rv.BUILDINGS, rv.TREES, rv.LAMPS))

    def test_default_camera_calibration_is_unchanged(self):
        img, site = rv.Camera(960, 540).calibration_points()
        self.assertEqual(site, [[38.0, 100.0], [48.0, 100.0], [48.0, 44.0], [38.0, 44.0]])
        g = rv.site_geometry(self.cfg.site, {})
        img2, site2 = rv.camera_for(960, 540, g).calibration_points()
        self.assertEqual((img, site), (img2, site2))

    def test_each_route_camera_sees_its_calibration_rectangle(self):
        for sid in route_ids():
            meta = self.cfg.sites[sid]
            g = rv.site_geometry(meta["site"], meta["layout"])
            cam = rv.camera_for(960, 540, g)
            self.assertEqual(g["cam"][0], g["cx"], sid)
            self.assertGreater(g["cam"][1], g["y_far"], "camera stands behind the queue: " + sid)
            img, site = cam.calibration_points()
            q = meta["site"]["zones"]["queue_zone"]["polygon"]
            xs = sorted({p[0] for p in q})
            self.assertEqual((site[0][0], site[1][0]), (xs[0], xs[1]), sid)
            self.assertEqual((site[2][1], site[0][1]), (g["y_near"], g["y_far"]), sid)
            for u, v in img:
                self.assertTrue(0 <= u < 960 and 0 <= v < 540, (sid, u, v))
            h, _ = hg.load_calib({"image_points": img, "site_points": site})
            for x, y in ((g["cx"], (g["y_near"] + g["y_far"]) / 2.0), (g["lane_x0"] + 1.0, g["y_near"] + 4.0)):
                u, v, _ = cam.project_one(x, y, 0.0)
                gx, gy = hg.apply(h, u, v)
                self.assertAlmostEqual(gx, x, delta=0.2, msg=sid)
                self.assertAlmostEqual(gy, y, delta=0.5, msg=sid)

    def test_optional_zones_may_be_missing(self):
        mall = self.cfg.sites["site-mall-bay-02"]
        g = rv.site_geometry(mall["site"], mall["layout"])
        self.assertIsNone(g["cz"], "mall bay has no crossing zone")
        self.assertIsNotNone(g["hz"])
        junction = self.cfg.sites["site-junction-05"]
        g5 = rv.site_geometry(junction["site"], junction["layout"])
        self.assertIsNone(g5["hz"], "junction arm has no handover zone")
        self.assertIsNotNone(g5["cz"])
        self.assertEqual(rv.build_pedestrians([(0.0, 3)], 1, 60, g), [])

    def test_clip_names(self):
        self.assertEqual(rv.clip_name("S2_stalled_vehicle"), "S2")
        self.assertEqual(rv.clip_name("S10_prolonged_lone_stall"), "S10")
        self.assertEqual(rv.clip_name("H3_dropoff_45s_no_passers"), "H3")
        self.assertEqual(rv.clip_name("R3_stalled_vehicle"), "R3_stalled_vehicle")
        self.assertEqual(rv.clip_name(self.cfg.scenario("R2_normal_flow")), "R2_normal_flow")

    def test_find_scenario_reaches_routes(self):
        sc = rv.find_scenario("R3_stalled_vehicle")
        self.assertEqual(sc["site_id"], "site-hospital-b-03")
        self.assertIn("layout", sc)
        self.assertEqual(rv.find_scenario("S2")["site_id"], SITE1)

    def test_video_expectation_for_route_twins(self):
        for sid, want in (("R2_stale_or_conflicting_feed", {"unverified": False, "state": "NORMAL"}),
                          ("R3_diversion_crossing_risk", {"state": "INCIDENT"}),
                          ("R4_stalled_vehicle", {"advisory": True, "state": "INCIDENT"})):
            sc = rv.find_scenario(sid)
            ve = rv._expect_for_video(sc, {})
            for k, v in want.items():
                self.assertEqual(ve[k], v, (sid, k))


def _md5(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "md5", "-"], capture_output=True, check=True,
                          stdin=subprocess.DEVNULL).stdout.decode().strip()


@unittest.skipUnless(HAVE and HAVE_ROUTES, "numpy, PIL, ffmpeg, ffprobe and sim/routes.json are required")
class TestRouteRender(unittest.TestCase):
    """Short clips (3 s, 320x180) of one scenario per route kind, plus site 1."""
    SIZE = (320, 180)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ujaga-routes-")
        cls.kw = dict(fps=10.0, size=cls.SIZE, start_s=60.0, end_s=63.0, quiet=True)
        cls.paths = {}
        for tag, sid, seed in (("r3a", "R3_stalled_vehicle", 2), ("r3b", "R3_stalled_vehicle", 2), ("r3c", "R3_stalled_vehicle", 3),
                               ("r2", "R2_dropoff_pause", 1), ("r5", "R5_stalled_vehicle", 1), ("s2", "S2_stalled_vehicle", 1)):
            p = os.path.join(cls.tmp, tag + ".mp4")
            rv.render_clip(sid, seed=seed, out=p, **cls.kw)
            cls.paths[tag] = p

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_route_render_is_deterministic(self):
        a, b = self.paths["r3a"], self.paths["r3b"]
        self.assertEqual(_md5(a), _md5(b))
        for suffix in (".truth.json", ".vehicles.json", ".calib.json"):
            with open(a + suffix, "rb") as fa, open(b + suffix, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), suffix)

    def test_seed_changes_the_route_clip(self):
        self.assertNotEqual(_md5(self.paths["r3a"]), _md5(self.paths["r3c"]))

    def test_route_clip_differs_from_site_1_clip(self):
        self.assertNotEqual(_md5(self.paths["r3a"]), _md5(self.paths["s2"]))
        self.assertNotEqual(_md5(self.paths["r2"]), _md5(self.paths["r5"]))

    def test_truth_and_calib_carry_site_id(self):
        for tag, site in (("r3a", "site-hospital-b-03"), ("r2", "site-mall-bay-02"), ("r5", "site-junction-05"),
                          ("s2", SITE1)):
            p = self.paths[tag]
            with open(p + ".truth.json") as fh:
                tr = json.load(fh)
            with open(p + ".calib.json") as fh:
                cal = json.load(fh)
            self.assertEqual(tr["site_id"], site, tag)
            self.assertEqual(cal["site_id"], site, tag)
            self.assertIn("SYNTHETIC", tr["label"])
            if site == SITE1:
                self.assertNotIn("site_geometry", tr)
                self.assertEqual(tr["camera"]["position_m"], [43.0, 129.0, 30.0])
                self.assertEqual(cal["site_points"], [[38.0, 100.0], [48.0, 100.0], [48.0, 44.0], [38.0, 44.0]])
            else:
                self.assertIn("site_geometry", tr)
                self.assertEqual(tr["camera"]["position_m"], tr["site_geometry"]["cam"])
                hg.load_calib(cal)      # the calibration the pipeline will read is valid

    def test_route_vehicles_are_listed_inside_the_route_roi(self):
        with open(self.paths["r3a"] + ".vehicles.json") as fh:
            v = json.load(fh)
        self.assertTrue(v["frames"])
        self.assertAlmostEqual(v["frames"][0]["t"], 60.0)

    def test_route_clip_has_the_requested_frames(self):
        out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                              "stream=width,height,nb_read_frames", "-of", "json", self.paths["r3a"]],
                             capture_output=True, check=True, stdin=subprocess.DEVNULL).stdout
        st = json.loads(out)["streams"][0]
        self.assertEqual(int(st["nb_read_frames"]), 30)
        self.assertEqual((st["width"], st["height"]), self.SIZE)


if __name__ == "__main__":
    unittest.main()
