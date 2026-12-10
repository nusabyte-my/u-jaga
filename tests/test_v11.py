"""Contract addendum v1.1: tier, feed health, alert age, handover guard, bypass path, S7 to S9,
baseline timers, calibration, arms in the eval. Everything here is SYNTHETIC."""
import copy
import unittest

import tests.helpers as h
from ujaga import baselines, evalharness, geometry, simulator
from ujaga.engine import Engine


class FakeClock:
    def __init__(self, t=1_765_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def live_engine(clock):
    eng = Engine(h.cfg(), clock=clock)
    eng.reset(live=True)
    return eng


def cam_events(t, queue=(), extra=(), sensor=31, age=100, heartbeat=True):
    ev = [h.track(t, 100 + k, 43.0, 58 + 6 * k, 31.0) for k in range(queue if isinstance(queue, int) else 0)]
    ev += list(extra)
    if sensor is not None:
        ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": sensor})
    if heartbeat:
        ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": age})
    return ev


# ----------------------------------------------------------------------------- tier and feed
class TierTests(unittest.TestCase):
    def test_sim_is_t3(self):
        self.assertEqual(Engine(h.cfg()).snapshot()["tier"], "T3")
        self.assertEqual(h.replay("S2_stalled_vehicle").snapshot()["tier"], "T3")

    def test_live_tier_follows_declared_label_and_defaults_to_t3(self):
        for label, want in ((None, "T3"), ("STAGED", "T2"), ("REAL", "T1")):
            clock = FakeClock()
            eng = live_engine(clock)
            kw = {"label": label} if label else {}
            eng.ingest(h.track(clock.t, 1, 43.0, 70.0, 20.0, source="video", **kw))
            self.assertEqual(eng.snapshot()["tier"], want, label)

    def test_sim_source_cannot_claim_real(self):
        clock = FakeClock()
        eng = live_engine(clock)
        eng.ingest(h.track(clock.t, 1, 43.0, 70.0, 20.0, source="sim", label="REAL"))
        self.assertEqual(eng.snapshot()["tier"], "T3")


class FeedHealthTests(unittest.TestCase):
    def test_idle_engine_has_ok_feed_with_null_age(self):
        snap = Engine(h.cfg()).snapshot()
        self.assertEqual(snap["feed"], {"status": "ok", "age_ms": None, "since_s": None, "text": None})
        self.assertEqual(snap["state"], "NORMAL")

    def test_idle_live_engine_makes_no_feed_claim(self):
        clock = FakeClock()
        eng = live_engine(clock)
        clock.t += 600
        snap = eng.snapshot()
        self.assertEqual(snap["feed"], {"status": "ok", "age_ms": None, "since_s": None, "text": None})
        self.assertEqual(snap["state"], "NORMAL")
        # a sensor alone is not a camera, so it does not create a feed claim either
        eng.ingest({"type": "sensor_speed", "ts": clock.t, "sensor_id": "road-1", "speed_kmh": 30})
        self.assertIsNone(eng.snapshot()["feed"]["age_ms"])

    def test_ok_stale_lost_and_recovery_live_with_heartbeat(self):
        clock = FakeClock()
        eng = live_engine(clock)
        eng.ingest_batch(cam_events(clock.t, queue=2))
        snap = eng.snapshot()
        self.assertEqual((snap["feed"]["status"], snap["state"]), ("ok", "NORMAL"))
        self.assertIsNone(snap["feed"]["text"])
        self.assertIsNone(snap["feed"]["since_s"])
        self.assertLessEqual(snap["feed"]["age_ms"], 3000)

        clock.t += 4.0                                   # 100 ms + 4 s = 4.1 s: stale
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "stale")
        self.assertEqual(snap["feed"]["text"], "Cannot confirm lane is clear")
        self.assertEqual(snap["feed"]["age_ms"], 4100)
        self.assertAlmostEqual(snap["feed"]["since_s"], 1.1, places=1)
        self.assertEqual((snap["state"], snap["guard"]), ("UNVERIFIED", "stale_or_conflict"))

        clock.t += 7.0                                   # 11.1 s: lost
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "lost")
        self.assertEqual(snap["feed"]["text"], "FEED LOST")
        self.assertEqual(snap["state"], "UNVERIFIED")

        eng.ingest_batch(cam_events(clock.t, queue=2))   # camera is back
        snap = eng.snapshot()
        self.assertEqual((snap["feed"]["status"], snap["state"]), ("ok", "NORMAL"))
        self.assertIsNone(snap["feed"]["text"])

    def test_boundaries_follow_config(self):
        p = h.cfg().params
        self.assertEqual((p["stale_after_ms"], p["feed_lost_after_ms"]), (3000, 10000))
        clock = FakeClock()
        eng = live_engine(clock)
        eng.ingest_batch(cam_events(clock.t, age=0))
        clock.t += 3.0
        self.assertEqual(eng.snapshot()["feed"]["status"], "ok")        # exactly the limit is still ok
        clock.t += 0.2
        self.assertEqual(eng.snapshot()["feed"]["status"], "stale")
        clock.t += 6.8                                                   # 10.0 s: still stale
        self.assertEqual(eng.snapshot()["feed"]["status"], "stale")
        clock.t += 0.2
        self.assertEqual(eng.snapshot()["feed"]["status"], "lost")

    def test_camera_without_heartbeat_goes_stale_and_never_normal(self):
        clock = FakeClock()
        eng = live_engine(clock)
        eng.ingest(h.track(clock.t, 1, 43.0, 70.0, 30.0, source="video"))
        self.assertEqual(eng.snapshot()["state"], "NORMAL")
        clock.t += 18.0                                  # 18 s since the last frame
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "lost")
        self.assertNotEqual(snap["state"], "NORMAL")
        self.assertEqual(snap["state"], "UNVERIFIED")

    def test_never_normal_while_stale_or_lost_in_any_sim_run(self):
        for sc in h.cfg().scenarios:
            eng = Engine(h.cfg())
            for batch in evalharness._group(simulator.generate_timed(sc, seed=3, jitter=True)):
                eng.ingest_batch(batch)
                snap = eng.snapshot()
                if snap["feed"]["status"] != "ok":
                    self.assertNotEqual(snap["state"], "NORMAL", (sc["id"], snap["ts"]))
                    self.assertTrue(snap["feed"]["text"])

    def test_s5_applies_the_feed_ladder_in_sim(self):
        eng = h.replay("S5_stale_conflicting_sensor")
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "lost")        # the scenario reports a 12 s old frame
        self.assertEqual(snap["feed"]["text"], "FEED LOST")
        self.assertEqual((snap["state"], snap["guard"]), ("UNVERIFIED", "stale_or_conflict"))

    def test_stale_in_sim_via_camera_status(self):
        eng = Engine(h.cfg())
        for t in range(0, 6):
            eng.ingest_batch(cam_events(float(t), queue=2))
        eng.ingest_batch(cam_events(6.0, queue=0, age=5000))
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "stale")
        self.assertEqual(snap["state"], "UNVERIFIED")

    def test_normal_scenarios_keep_feed_ok(self):
        for sid in ("S1_normal_flow", "S3_red_light_pause", "S4_dropoff_pause", "S7_handover_long",
                    "S8_queue_leader_waits", "S9_short_blockage", "S2_stalled_vehicle"):
            snap = h.replay(sid).snapshot()
            self.assertEqual(snap["feed"]["status"], "ok", sid)


class IncidentFeedFlagTests(unittest.TestCase):
    def test_open_incident_is_flagged_unverified_when_feed_goes_stale_and_clears_on_recovery(self):
        eng = h.replay("S2_stalled_vehicle")
        inc = eng.snapshot()["incident"]
        self.assertFalse(inc["unverified"])
        t = eng.snapshot()["ts"]
        eng.ingest({"type": "camera_status", "ts": t + 1, "camera_id": "cam-1", "age_ms": 5000})
        snap = eng.snapshot()
        self.assertEqual(snap["feed"]["status"], "stale")
        self.assertEqual(snap["state"], "INCIDENT")             # never NORMAL, and the advisory stays
        self.assertTrue(snap["incident"]["unverified"])
        self.assertIn("Input check", snap["incident"]["brief"])
        eng.ingest({"type": "camera_status", "ts": t + 2, "camera_id": "cam-1", "age_ms": 100})
        self.assertFalse(eng.snapshot()["incident"]["unverified"])

    def test_age_s_tracks_engine_clock_and_freezes_on_clear(self):
        eng = h.replay("S2_stalled_vehicle")
        iid = eng.snapshot()["incident"]["id"]
        snap = eng.snapshot()
        inc = snap["incident"]
        self.assertAlmostEqual(inc["age_s"], round(snap["ts"] - inc["opened_t"], 1), places=1)
        t0 = inc["age_s"]
        eng.ingest({"type": "camera_status", "ts": snap["ts"] + 10, "camera_id": "cam-1", "age_ms": 100})
        self.assertAlmostEqual(eng.snapshot()["incident"]["age_s"], t0 + 10, places=1)
        for a in ("confirm", "approve_diversion", "dispatch_marshals", "clear"):
            self.assertTrue(eng.action(iid, a)["ok"])
        frozen = eng.snapshot()["incident"]["age_s"]
        eng.ingest({"type": "camera_status", "ts": snap["ts"] + 40, "camera_id": "cam-1", "age_ms": 100})
        self.assertEqual(eng.snapshot()["incident"]["age_s"], frozen)

    def test_age_s_is_refreshed_in_every_snapshot_live(self):
        clock = FakeClock()
        eng = live_engine(clock)
        for k in range(0, 40):
            t = clock.t
            ev = [h.track(t, 100 + i, 43.0, 58 + 6 * i, 5.0, source="video") for i in range(6)]
            ev.append(h.track(t, 17, 43.0, 50.0, 0.0, source="video"))
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 5})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100})
            eng.ingest_batch(ev)
            clock.t += 1.0
        inc = eng.snapshot()["incident"]
        self.assertIsNotNone(inc)
        a1 = inc["age_s"]
        eng.ingest({"type": "camera_status", "ts": clock.t + 1.5, "camera_id": "cam-1", "age_ms": 100})
        clock.t += 2.0
        self.assertGreater(eng.snapshot()["incident"]["age_s"], a1)


# ----------------------------------------------------------------------------- site and zones
class SiteTests(unittest.TestCase):
    def test_site_name_and_zone_labels(self):
        site = h.cfg().site
        self.assertEqual(site["name"], "Representative hospital ETD approach (demo layout, not a real hospital)")
        labels = {k: z.get("label") for k, z in site["zones"].items()}
        self.assertEqual(labels["access_zone"], "L  ETD approach lane")
        self.assertEqual(labels["handover_zone"], "H  Patient handover spot")
        self.assertEqual(labels["queue_zone"], "B  Waiting queue")
        self.assertEqual(labels["crossing_zone"], "Pedestrian crossing")

    def test_handover_zone_definition_and_no_overlap_with_access(self):
        z = h.cfg().site["zones"]["handover_zone"]
        self.assertEqual(z["role"], "handover")
        self.assertIs(z["never_alerts"], True)
        zones = h.cfg().site["zones"]
        for name, other in zones.items():
            if name == "handover_zone":
                continue
            for i in range(0, 121):
                for j in range(0, 121):
                    x, y = i * 0.5, j * 1.0
                    if geometry.point_in_polygon(x, y, z["polygon"]):
                        self.assertFalse(geometry.point_in_polygon(x, y, other["polygon"]), (name, x, y))

    def test_new_config_keys(self):
        c = h.cfg().config
        self.assertEqual((c["feed_lost_after_ms"], c["baseline_margin_s"], c["bypass_dwell_s"],
                          c["bypass_min_vehicles"], c["bypass_window_s"]), (10000, 5, 30, 2, 30))


# ----------------------------------------------------------------------------- handover guard
class HandoverGuardTests(unittest.TestCase):
    def _stand_in_h(self, seconds, queue_n=6, queue_speed=3.0, sensor=3.0, hy=50.0):
        eng = Engine(h.cfg())
        for t in range(seconds + 1):
            ev = [h.track(t, 100 + k, 43.0, 58 + 6 * k, queue_speed) for k in range(queue_n)]
            ev.append(h.track(t, 20, 52.0, hy, 0.0))
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": sensor})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100})
            eng.ingest_batch(ev)
        return eng

    def test_vehicle_in_h_is_zoned_and_watch_only_even_with_big_slow_queue(self):
        eng = self._stand_in_h(240)
        snap = eng.snapshot()
        self.assertEqual([v["zone"] for v in snap["vehicles"] if v["track_id"] == 20], ["handover_zone"])
        self.assertEqual(snap["state"], "WATCH")
        self.assertEqual(snap["guard"], "handover_zone")
        self.assertIn("never alerts", snap["guard_detail"])
        self.assertIsNone(snap["incident"])
        self.assertEqual(eng.run_stats()["advisories"], [])
        self.assertNotIn("INCIDENT", eng.run_stats()["states_seen"])

    def test_short_stop_in_h_is_not_yet_watch(self):
        eng = self._stand_in_h(2, queue_n=2, queue_speed=30.0, sensor=30.0)
        self.assertEqual(eng.snapshot()["state"], "NORMAL")

    def test_s7_never_incident_and_ends_normal(self):
        for seed in (1, 2, 3, 1000, 1001, 1002):
            run = evalharness.run_one(h.cfg(), h.cfg().scenario("S7_handover_long"), seed, jitter=True)
            self.assertEqual(run["stats"]["advisories"], [], seed)
            self.assertIn("handover_zone", run["stats"]["guards_seen"], seed)
            self.assertEqual(run["stats"]["peak_state"], "WATCH", seed)
        eng = h.replay("S7_handover_long", until=60)
        snap = eng.snapshot()
        self.assertEqual((snap["state"], snap["guard"]), ("WATCH", "handover_zone"))
        eng = h.replay("S7_handover_long")
        self.assertEqual(eng.snapshot()["state"], "NORMAL")      # the vehicle left after 90 s

    def test_s7_stands_for_90_seconds(self):
        evs = [e for e in simulator.generate(h.cfg().scenario("S7_handover_long"))
               if e["type"] == "track_update" and e["zone"] == "handover_zone"]
        self.assertEqual({e["track_id"] for e in evs}, {20})
        self.assertAlmostEqual(max(e["ts"] for e in evs) - min(e["ts"] for e in evs), 89.0, places=1)

    def test_s8_followers_are_not_head_of_queue_and_never_alert(self):
        sc = h.cfg().scenario("S8_queue_leader_waits")
        for seed in (1, 2, 3, 1000, 1001):
            run = evalharness.run_one(h.cfg(), sc, seed, jitter=True)
            self.assertEqual(run["stats"]["advisories"], [], seed)
            self.assertIn("handover_zone", run["stats"]["guards_seen"])
            self.assertIn("dwell_and_queue", run["stats"]["guards_seen"])
        eng = h.replay("S8_queue_leader_waits", until=60)
        stopped = [v for v in eng.snapshot()["vehicles"] if v["speed_kmh"] < 2]
        self.assertEqual(sorted((v["track_id"], v["zone"]) for v in stopped),
                         [(20, "handover_zone"), (21, "access_zone"), (22, "access_zone")])

    def test_queued_behind_a_stopped_vehicle_never_alerts_even_with_big_slow_queue(self):
        eng = Engine(h.cfg())
        for t in range(0, 120):
            ev = [h.track(t, 100 + k, 43.0, 58 + 6 * k, 3.0) for k in range(6)]
            ev += [h.track(t, 20, 52.0, 47.0, 0.0), h.track(t, 21, 43.0, 53.0, 0.0)]   # stopped in H, one behind it
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 3})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100})
            eng.ingest_batch(ev)
        snap = eng.snapshot()
        self.assertIsNone(snap["incident"])
        self.assertEqual(snap["state"], "WATCH")
        self.assertIn("not head of queue", snap["guard_detail"] + " ".join(e["text"] for e in snap["timeline"]))


# ----------------------------------------------------------------------------- bypass path
def passer(t, t0, tid, x=46.4, kmh=28.0, step=3.5):
    """A vehicle driving down past the stopped one: enters at y=62 at t0, 3.5 m per second."""
    y = 62.0 - step * (t - t0)
    if t < t0 or y < 24:
        return []
    return [h.track(t, tid, x, round(y, 2), kmh)]


class BypassPathTests(unittest.TestCase):
    def run_lane(self, seconds, passes=(10, 18), stall_from=0, stall_to=None, phase=None, stall_y=50.0,
                 sensor=lambda t: 31, age=lambda t: 100, x=46.4, extra=None, queue_n=2, prolonged=False):
        # These tests are about the BYPASS rule. The prolonged-stop rule (dropoff_max_dwell_s, 60 s) would open an
        # incident for any lone stop that long, which would hide a bypass regression, so it is switched off here
        # unless a test asks for it (prolonged=True).
        cfg = copy.deepcopy(h.cfg())
        if not prolonged:
            cfg.config["dropoff_max_dwell_s"] = 10 ** 9
        cfg.config["silent_stop_dwell_s"] = 10 ** 9
        eng = Engine(cfg)
        opened = None
        for t in range(seconds + 1):
            ev = []
            if phase and t == 0:
                ev.append({"type": "signal_phase", "ts": 0, "phase": phase})
            ev += [h.track(t, 100 + k, 43.0, 58 + 6 * k, 31.0) for k in range(queue_n)]
            if t >= stall_from and (stall_to is None or t < stall_to):
                ev.append(h.track(t, 17, 43.0, stall_y, 0.0))
            for i, t0 in enumerate(passes):
                ev += passer(t, t0, 300 + i, x=x)
            if extra:
                ev += extra(t)
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": sensor(t)})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": age(t)})
            eng.ingest_batch(ev)
            s = eng.snapshot()
            if s["incident"] and opened is None:
                opened = (t, copy.deepcopy(s["incident"]))
        return eng, opened

    def test_positive_two_passers_after_thirty_seconds(self):
        eng, opened = self.run_lane(45)
        self.assertIsNotNone(opened)
        t, inc = opened
        self.assertEqual(inc["via"], "bypass")
        self.assertEqual(t, 30)                                  # dwell reaches bypass_dwell_s
        self.assertEqual(eng.snapshot()["state"], "INCIDENT")
        self.assertIn("Raised via bypass", inc["brief"])
        self.assertIn("steered around", inc["brief"])
        self.assertEqual(inc["conditions"]["via"], "bypass")
        self.assertGreaterEqual(inc["conditions"]["bypass_vehicles"], 2)
        self.assertLess(inc["conditions"]["queue_len"], h.cfg().config["queue_min_vehicles"])
        self.assertFalse(inc["unverified"])

    def test_quiet_one_second_before_the_dwell_limit(self):
        eng, opened = self.run_lane(29)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "WATCH")
        self.assertEqual(eng.snapshot()["guard"], "dwell_and_queue")

    def test_negative_short_dropoff_with_vehicles_steering_around(self):
        # S4-like: 25 s stop with others passing is still quiet (limit 30 s).
        eng, opened = self.run_lane(60, stall_to=25)
        self.assertIsNone(opened)
        self.assertEqual(eng.run_stats()["advisories"], [])

    def test_negative_single_pass_is_not_enough(self):
        _, opened = self.run_lane(70, passes=(10,))
        self.assertIsNone(opened)

    def test_negative_pass_in_same_lane_without_sideways_clearance(self):
        _, opened = self.run_lane(70, x=44.6)
        self.assertIsNone(opened)

    def test_negative_passes_before_the_stop_do_not_count(self):
        _, opened = self.run_lane(80, passes=(2, 6), stall_from=20)
        self.assertIsNone(opened)

    def test_negative_old_passes_expire(self):
        # Sensor conflict suppresses until t=45; the two passes at about t=13 and 21 are then outside the window.
        eng, opened = self.run_lane(60, sensor=lambda t: 3 if t < 45 else 31)
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["state"], "WATCH")

    def test_guard_red_phase_at_stop_line_suppresses(self):
        eng, opened = self.run_lane(80, stall_y=55.0, phase="red", passes=(10, 18, 26))
        self.assertIsNone(opened)
        self.assertEqual(eng.snapshot()["guard"], "signal_phase")

    def test_guard_stale_input_suppresses(self):
        eng, opened = self.run_lane(60, age=lambda t: 5000 if t >= 20 else 100)
        self.assertIsNone(opened)
        snap = eng.snapshot()
        self.assertEqual((snap["state"], snap["guard"]), ("UNVERIFIED", "stale_or_conflict"))

    def test_guard_conflicting_sensor_suppresses(self):
        _, opened = self.run_lane(60, sensor=lambda t: 3)
        self.assertIsNone(opened)

    def test_guard_stopped_vehicle_ahead_in_handover_means_not_head_of_queue(self):
        _, opened = self.run_lane(60, extra=lambda t: [h.track(t, 20, 52.0, 47.0, 0.0)])
        self.assertIsNone(opened)

    def test_lane_ahead_must_be_clear_of_a_stopped_vehicle(self):
        # Stopped vehicle ahead in the lane: the one behind never alerts. The one ahead is the head.
        eng, opened = self.run_lane(45, extra=lambda t: [h.track(t, 18, 43.0, 46.0, 0.0)])
        self.assertIsNotNone(opened)
        self.assertAlmostEqual(opened[1]["location"]["y"], 46.0, places=1)

    def test_threshold_boundary_is_the_config_value(self):
        for dwell, fires in ((28, False), (31, True)):
            _, opened = self.run_lane(dwell, passes=(5, 12))
            self.assertEqual(opened is not None, fires, dwell)

    def test_queue_path_unchanged_and_labelled_queue(self):
        eng = h.replay("S2_stalled_vehicle")
        inc = eng.snapshot()["incident"]
        self.assertEqual(inc["via"], "queue")
        self.assertIn("Raised via queue", inc["brief"])

    def test_s3_and_s4_stay_quiet_and_never_use_bypass(self):
        for sid, seeds in (("S3_red_light_pause", (1, 2, 3, 1000, 1001)), ("S4_dropoff_pause", (1, 2, 3, 1000, 1001))):
            for seed in seeds:
                run = evalharness.run_one(h.cfg(), h.cfg().scenario(sid), seed, jitter=True)
                self.assertEqual(run["stats"]["advisories"], [], (sid, seed))
        self.assertEqual(evalharness.run_one(h.cfg(), h.cfg().scenario("S4_dropoff_pause"), 1, jitter=False)
                         ["stats"]["peak_state"], "WATCH")

    def test_hazard_lights_are_not_a_discriminator(self):
        def hz(t):
            return []
        eng, opened = self.run_lane(45, extra=hz)
        self.assertIsNotNone(opened)
        # Same run with hazard_lights reported on the stopped vehicle: same decision, same time.
        eng2 = Engine(h.cfg())
        for t in range(46):
            ev = [h.track(t, 100 + k, 43.0, 58 + 6 * k, 31.0) for k in range(2)]
            ev.append(h.track(t, 17, 43.0, 50.0, 0.0, hazard_lights=True))
            for i, t0 in enumerate((10, 18)):
                ev += passer(t, t0, 300 + i)
            ev.append({"type": "sensor_speed", "ts": t, "sensor_id": "road-1", "speed_kmh": 31})
            ev.append({"type": "camera_status", "ts": t, "camera_id": "cam-1", "age_ms": 100})
            eng2.ingest_batch(ev)
        self.assertEqual(eng2.snapshot()["incident"]["opened_t"], opened[1]["opened_t"])


class S9Tests(unittest.TestCase):
    def test_s9_expectation_met_over_many_seeds(self):
        sc = h.cfg().scenario("S9_short_blockage")
        for seed in list(range(1, 11)) + list(range(1000, 1020)):
            run = evalharness.run_one(h.cfg(), sc, seed, jitter=True)
            self.assertEqual(evalharness._check(sc["expect"], run), [], seed)
            self.assertEqual(run["via"], "bypass", seed)
            self.assertLessEqual(run["latency"], sc["expect"]["max_latency_s"])

    def test_s9_has_real_tracks_moving_around_the_stopped_vehicle(self):
        sc = h.cfg().scenario("S9_short_blockage")
        evs = [e for e in simulator.generate(sc) if e["type"] == "track_update"]
        stall = [e for e in evs if e["track_id"] == 17]
        self.assertTrue(all(e["x"] == 43.0 and e["y"] == 50.0 and e["speed_kmh"] == 0 for e in stall))
        passers = {}
        for e in evs:
            if e["track_id"] >= 300:
                passers.setdefault(e["track_id"], []).append(e)
        self.assertEqual(sorted(passers), [300, 301, 302])
        for tid, pts in passers.items():
            self.assertGreater(min(p["speed_kmh"] for p in pts), 10)
            ys = [p["y"] for p in pts]
            self.assertEqual(ys, sorted(ys, reverse=True))                  # drives down the lane
            alongside = [p for p in pts if abs(p["y"] - 50.0) <= 4.0]
            self.assertTrue(alongside)
            self.assertTrue(all(abs(p["x"] - 43.0) >= 2.0 for p in alongside), tid)   # clears it sideways
            self.assertTrue(any(p["zone"] == "access_zone" for p in pts))

    def test_s9_queue_stays_below_threshold(self):
        eng = h.replay("S9_short_blockage")
        inc = eng.snapshot()["incident"]
        self.assertEqual(inc["via"], "bypass")
        self.assertLess(max(q[1] for q in inc["evidence"]["telemetry"]["queue_series"]),
                        h.cfg().config["queue_min_vehicles"])

    def test_existing_scenarios_still_use_the_queue_path(self):
        for sid in ("S2_stalled_vehicle", "S6_diversion_crossing_risk"):
            for seed in (1, 2, 3):
                run = evalharness.run_one(h.cfg(), h.cfg().scenario(sid), seed, jitter=True)
                self.assertEqual(run["via"], "queue", (sid, seed))

    def test_s1_to_s6_expectations_are_unchanged(self):
        exp = {s["id"]: s["expect"] for s in h.regression_scenarios()}
        self.assertEqual(exp["S2_stalled_vehicle"], {"advisory": True, "unverified": False, "state": "INCIDENT",
                                                     "urgency": "high", "max_latency_s": 30})
        self.assertEqual(exp["S3_red_light_pause"]["guard"], "signal_phase")
        self.assertEqual(exp["S4_dropoff_pause"], {"advisory": False, "unverified": False, "state": "WATCH",
                                                   "guard": "dwell_and_queue"})
        self.assertEqual(exp["S5_stale_conflicting_sensor"]["state"], "UNVERIFIED")
        self.assertEqual([s["id"] for s in h.regression_scenarios()][:6],
                         ["S1_normal_flow", "S2_stalled_vehicle", "S3_red_light_pause", "S4_dropoff_pause",
                          "S5_stale_conflicting_sensor", "S6_diversion_crossing_risk"])
        self.assertEqual([s["id"] for s in h.regression_scenarios()][6:],
                         ["S7_handover_long", "S8_queue_leader_waits", "S9_short_blockage",
                          "S10_prolonged_lone_stall"])


class NetprobeMetricsTests(unittest.TestCase):
    KEYS = ("upload_p50_ms", "upload_p95_ms", "upload_runs", "upload_failures", "payload_kb")

    def test_new_metrics_keys_exist_and_are_null_when_absent(self):
        m = Engine(h.cfg()).snapshot()["metrics"]
        for k in self.KEYS:
            self.assertIn(k, m)
            self.assertIsNone(m[k])
        for k in ("detection_latency_s", "false_advisories", "network_rtt_ms", "uplink_mbps", "network_label"):
            self.assertIn(k, m)

    def test_extras_set_and_partial_update_keeps_others(self):
        eng = Engine(h.cfg())
        eng.set_netprobe(12.5, 40, None, "U Mobile 5G", extra={"upload_p50_ms": 410, "upload_p95_ms": 620.5,
                                                              "upload_runs": 20, "upload_failures": 0,
                                                              "payload_kb": 3072})
        m = eng.snapshot()["metrics"]
        self.assertEqual((m["upload_p50_ms"], m["upload_p95_ms"], m["upload_runs"], m["upload_failures"],
                          m["payload_kb"]), (410, 620.5, 20, 0, 3072))
        eng.set_netprobe(15, None, None, None)
        m = eng.snapshot()["metrics"]
        self.assertEqual((m["network_rtt_ms"], m["upload_p50_ms"], m["network_label"]), (15, 410, "U Mobile 5G"))

    def test_bad_extra_is_rejected_and_nothing_half_applies(self):
        eng = Engine(h.cfg())
        with self.assertRaises(ValueError):
            eng.set_netprobe(10, None, None, "x", extra={"upload_p50_ms": 5, "upload_p95_ms": -3})
        m = eng.snapshot()["metrics"]
        self.assertIsNone(m["upload_p50_ms"])
        self.assertIsNone(m["network_rtt_ms"])
        self.assertIsNone(m["network_label"])


class SimulatorDeterminismTests(unittest.TestCase):
    def test_new_scenarios_deterministic_and_zone_labels_valid(self):
        zones = h.cfg().site["zones"]
        for sid in ("S7_handover_long", "S8_queue_leader_waits", "S9_short_blockage"):
            sc = h.cfg().scenario(sid)
            a = list(simulator.generate(sc, seed=4, jitter=True))
            self.assertEqual(a, list(simulator.generate(sc, seed=4, jitter=True)))
            self.assertNotEqual(a, list(simulator.generate(sc, seed=5, jitter=True)))
            for ev in a:
                if ev["type"] == "track_update":
                    self.assertEqual(geometry.zone_of(zones, ev["x"], ev["y"]), ev["zone"], (sid, ev))


# ----------------------------------------------------------------------------- baselines
def tu(arrival, tid, zone, speed, ts=None):
    return (arrival, {"type": "track_update", "camera_id": "cam-1", "track_id": tid, "ts": arrival if ts is None else ts,
                      "x": 0.0, "y": 0.0, "speed_kmh": speed, "zone": zone})


class BaselineTimerTests(unittest.TestCase):
    L, B, H = "access_zone", "queue_zone", "handover_zone"

    def stream(self, zone, seconds, tid=1):
        return [tu(float(t), tid, zone, 0.0) for t in range(seconds + 1)]

    def test_zone_timer_watches_only_access_zone(self):
        site = h.cfg().site
        zt = baselines.zones_for(site, baselines.ZONE_TIMER_ROLES)
        gt = baselines.zones_for(site, baselines.GLOBAL_TIMER_ROLES)
        self.assertEqual(zt, ["access_zone"])
        self.assertEqual(gt, ["access_zone", "handover_zone", "queue_zone"])
        self.assertNotIn("crossing_zone", gt)
        for zone, zone_alert, global_alert in ((self.L, True, True), (self.H, False, True), (self.B, False, True),
                                               ("crossing_zone", False, False)):
            s = self.stream(zone, 60)
            self.assertEqual(bool(baselines.alerts(s, zt, 2.0, 30)), zone_alert, zone)
            self.assertEqual(bool(baselines.alerts(s, gt, 2.0, 30)), global_alert, zone)

    def test_alert_time_and_one_alert_per_episode(self):
        s = self.stream(self.L, 100)
        self.assertEqual(baselines.alerts(s, [self.L], 2.0, 30), [30.0])
        self.assertEqual(baselines.alerts(s, [self.L], 2.0, 101), [])

    def test_movement_resets_dwell_and_two_vehicles_alert_separately(self):
        s = [tu(float(t), 1, self.L, 0.0 if t != 20 else 10.0) for t in range(0, 45)]
        self.assertEqual(baselines.alerts(s, [self.L], 2.0, 30), [])            # 24 s since it moved
        s = [tu(float(t), 1, self.L, 0.0 if t != 20 else 10.0) for t in range(0, 60)]
        self.assertEqual(baselines.alerts(s, [self.L], 2.0, 30), [51.0])        # new episode starts at t=21
        two = self.stream(self.L, 40, 1) + self.stream(self.L, 40, 2)
        self.assertEqual(len(baselines.alerts(sorted(two, key=lambda r: r[0]), [self.L], 2.0, 30)), 2)

    def test_zone_change_ends_the_episode(self):
        s = [tu(float(t), 1, self.L if t < 20 else self.B, 0.0) for t in range(0, 45)]
        self.assertEqual(baselines.alerts(s, [self.L, self.B], 2.0, 30), [])

    def test_max_dwell(self):
        self.assertEqual(baselines.max_dwell(self.stream(self.L, 40), [self.L], 2.0), 40.0)
        self.assertEqual(baselines.max_dwell(self.stream(self.H, 40), [self.L], 2.0), 0.0)


class CalibrationTests(unittest.TestCase):
    def test_uses_only_normal_scenarios_and_calibration_seeds(self):
        cal = baselines.calibrate(h.cfg())
        incident = [s["id"] for s in h.regression_scenarios() if s["ground_truth"]["incident"]]
        normal = [s["id"] for s in h.regression_scenarios() if not s["ground_truth"]["incident"]]
        self.assertEqual(cal["scenarios"], normal)
        self.assertEqual(sorted(incident), ["S10_prolonged_lone_stall", "S2_stalled_vehicle",
                                            "S6_diversion_crossing_risk", "S9_short_blockage"])
        for sid in incident:
            self.assertNotIn(sid, cal["scenarios"])
            self.assertNotIn(sid, cal["max_dwell_by_scenario_s"])
        self.assertEqual(cal["seeds"], list(range(1, 11)))
        self.assertTrue(set(cal["seeds"]).isdisjoint(range(1000, 1200)))

    def test_incident_scenarios_cannot_change_the_limits(self):
        base = baselines.calibrate(h.cfg())
        cfg = copy.deepcopy(h.cfg())
        for sc in cfg.scenarios:
            if sc["ground_truth"]["incident"]:
                sc["stalled_vehicle"]["appears_t"] = 1        # a huge stationary dwell, if it were ever read
                sc["duration_s"] = 400
        again = baselines.calibrate(cfg)
        for k in ("zone_timer", "global_timer"):
            self.assertEqual(again[k]["T_s"], base[k]["T_s"])

    def test_limit_is_max_normal_dwell_plus_margin(self):
        cal = baselines.calibrate(h.cfg())
        thr = h.cfg().params["stationary_speed_kmh"]
        best = {"zone_timer": 0.0, "global_timer": 0.0}
        for sc in h.regression_scenarios():
            if sc["ground_truth"]["incident"]:
                continue
            for seed in range(1, 11):
                timed = simulator.generate_timed(sc, seed=seed, jitter=True)
                for name, roles in (("zone_timer", baselines.ZONE_TIMER_ROLES),
                                    ("global_timer", baselines.GLOBAL_TIMER_ROLES)):
                    zs = baselines.zones_for(h.cfg().site, roles)
                    best[name] = max(best[name], baselines.max_dwell(timed, zs, thr))
        for name in best:
            self.assertEqual(cal[name]["max_normal_dwell_s"], round(best[name], 2))
            self.assertEqual(cal[name]["T_s"], round(best[name] + 5, 2))
        self.assertEqual(cal["margin_s"], 5.0)

    def test_margin_comes_from_config(self):
        cfg = copy.deepcopy(h.cfg())
        cfg.config["baseline_margin_s"] = 12
        a, b = baselines.calibrate(cfg), baselines.calibrate(h.cfg())
        self.assertAlmostEqual(a["zone_timer"]["T_s"] - b["zone_timer"]["T_s"], 7.0, places=2)

    def test_global_limit_covers_the_90_second_handover_zone_limit_does_not_see_it(self):
        cal = baselines.calibrate(h.cfg())
        self.assertGreaterEqual(cal["global_timer"]["T_s"], 90 + 5)
        self.assertLess(cal["zone_timer"]["T_s"], 90)


# ----------------------------------------------------------------------------- eval arms
class EvalArmsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = evalharness.run(h.cfg(), repeat=5)

    def test_arms_shape(self):
        arms = self.res["arms"]
        self.assertEqual(list(arms), ["ujaga", "zone_timer", "global_timer"])
        for name, label in (("ujaga", "U-Jaga!"), ("zone_timer", "Zone timer"), ("global_timer", "Global timer")):
            a = arms[name]
            self.assertEqual(a["label"], label)
            for k in ("recall", "false_alerts", "false_alerts_per_normal_run", "latency_s"):
                self.assertIn(k, a)
            self.assertEqual(set(a["latency_s"]), {"min", "mean", "max"})
            n_inc = sum(1 for s in h.regression_scenarios() if s["ground_truth"]["incident"])
            self.assertEqual(a["incident_runs"], n_inc * 5)
            self.assertEqual(a["normal_runs"], 30)
        self.assertNotIn("T_s", arms["ujaga"])
        for name in ("zone_timer", "global_timer"):
            self.assertEqual(arms[name]["T_s"], self.res["calibration"][name]["T_s"])
        self.assertEqual(arms["ujaga"]["recall"], 1.0)
        self.assertEqual(arms["ujaga"]["false_alerts"], 0)
        self.assertEqual(arms["ujaga"]["false_alerts_per_normal_run"], 0.0)

    def test_per_scenario_arms(self):
        self.assertEqual([s["id"] for s in self.res["scenarios"]], [s["id"] for s in h.regression_scenarios()])
        for s in self.res["scenarios"]:
            self.assertEqual(list(s["arms"]), ["ujaga", "zone_timer", "global_timer"])
            for a in s["arms"].values():
                self.assertEqual(set(a), {"advisories", "false_alerts", "latency_s", "detected_runs",
                                          "censored_runs", "missed_runs"})
                self.assertEqual(set(a["latency_s"]), {"min", "mean", "max"})
                self.assertLessEqual(a["advisories"], 5)
        by = {s["id"]: s for s in self.res["scenarios"]}
        self.assertEqual(by["S9_short_blockage"]["arms"]["ujaga"]["advisories"], 5)
        self.assertEqual(by["S7_handover_long"]["arms"]["ujaga"]["advisories"], 0)
        self.assertTrue(all(s["pass"] for s in self.res["scenarios"]), [s["failures"] for s in self.res["scenarios"]])

    def test_legacy_fields_and_totals_still_present(self):
        t = self.res["totals"]
        self.assertEqual((t["precision"], t["recall"], t["false_advisories"]), (1.0, 1.0, 0))
        self.assertEqual(self.res["label"], "SYNTHETIC")

    def test_calibration_block_reports_the_limits(self):
        cal = self.res["calibration"]
        self.assertEqual(cal["seeds"], list(range(1, 11)))
        self.assertIn("T_s", cal["zone_timer"])
        self.assertIn("T_s", cal["global_timer"])

    def test_note_is_a_string_generated_from_the_numbers(self):
        note = self.res["note"]
        self.assertIsInstance(note, str)
        self.assertTrue(note.startswith("SYNTHETIC"))
        for name in ("zone_timer", "global_timer"):
            self.assertIn("T=%g s" % self.res["arms"][name]["T_s"], note)
            self.assertIn("%.3f" % self.res["arms"][name]["recall"], note)
        self.assertIn("5 jittered runs per scenario", note)

    def test_eval_arms_deterministic(self):
        self.assertEqual(evalharness.run(h.cfg(), repeat=2)["arms"], evalharness.run(h.cfg(), repeat=2)["arms"])


class ScoringAndNoteTests(unittest.TestCase):
    def test_scoring_rules(self):
        s = evalharness._score
        self.assertEqual(s([5.0, 9.0], False, None), (False, 2, None))                  # normal run: all false
        self.assertEqual(s([], False, None), (False, 0, None))
        self.assertEqual(s([20.0, 50.0], True, 40.0), (True, 1, 10.0))                  # early alert is false
        self.assertEqual(s([10.0], True, 40.0), (False, 1, None))
        self.assertEqual(s([], True, 40.0), (False, 0, None))
        self.assertEqual(s([40.0], True, 40.0), (True, 0, 0.0))

    def arms(self, **over):
        def arm(label, recall, fa, lat, T=None):
            a = {"label": label, "recall": recall, "false_alerts_per_normal_run": fa,
                 "latency_s": {"min": lat, "mean": lat, "max": lat}}
            if T is not None:
                a["T_s"] = T
            return a
        d = {"ujaga": arm("U-Jaga!", 1.0, 0.0, 20.0),
             "zone_timer": arm("Zone timer", 1.0, 0.0, 20.0, 30.0),
             "global_timer": arm("Global timer", 0.5, 0.25, 60.0, 90.0)}
        for k, v in over.items():
            d[k].update(v)
        return d

    def test_note_reports_ties_and_wins_and_losses_from_the_numbers(self):
        note = evalharness.make_note(self.arms(), 20)
        self.assertIn("Zone timer (T=30 s) ties U-Jaga! on recall (1.000 vs 1.000), ties on false alerts per "
                      "normal run (0.000 vs 0.000) and ties on mean latency (20.0 s vs 20.0 s)", note)
        self.assertIn("Global timer (T=90 s) trails U-Jaga! on recall (0.500 vs 1.000), trails on false alerts "
                      "per normal run (0.250 vs 0.000) and trails on mean latency (60.0 s vs 20.0 s)", note)
        better = evalharness.make_note(self.arms(zone_timer={"recall": 1.0, "false_alerts_per_normal_run": 0.0,
                                                             "latency_s": {"min": 5.0, "mean": 5.0, "max": 5.0}}), 20)
        self.assertIn("beats on mean latency (5.0 s vs 20.0 s)", better)
        self.assertNotEqual(note, better)

    def test_note_changes_with_the_data_and_handles_no_detections(self):
        n1 = evalharness.make_note(self.arms(), 7)
        n2 = evalharness.make_note(self.arms(global_timer={"recall": 1.0}), 7)
        self.assertNotEqual(n1, n2)
        n3 = evalharness.make_note(self.arms(zone_timer={"recall": 0.0, "latency_s": {"min": None, "mean": None, "max": None}}), 7)
        self.assertIn("no detections", n3)
        self.assertIn("7 jittered runs", n3)

    def test_real_eval_tie_is_shown_not_hidden(self):
        # False alerts per normal run tie at zero for the shipped scenarios: the note must say so.
        res = evalharness.run(h.cfg(), repeat=3)
        if res["arms"]["zone_timer"]["false_alerts_per_normal_run"] == res["arms"]["ujaga"]["false_alerts_per_normal_run"]:
            self.assertIn("ties on false alerts per normal run", res["note"].split("Global timer")[0])


if __name__ == "__main__":
    unittest.main()
