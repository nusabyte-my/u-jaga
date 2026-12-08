"""Alert router, beacon listener and the beacon routes on the main server (stdlib only, fake clock)."""
import copy
import http.client
import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import tests.helpers as h
from ujaga import alerts, beacon_server, server

POLICY = alerts.load_policy()
CMD_KEYS = {"seq", "state", "severity", "pattern", "color", "brightness", "buzzer", "escalated", "text",
            "server_time", "ttl_ms"}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def incident(iid="INC-001", confirmed=False, state="INCIDENT", score=0.5, dwell=24.0, queue=6, age=None):
    return {"id": iid, "state": state, "confirmed": confirmed, "score": score, "urgency": "medium", "zone": "access_zone",
            "age_s": age, "location": {"x": 43.21, "y": 70.55}, "brief": "plate WXY1234 driver Ahmad bin Ali",
            "conditions": {"dwell_s": dwell, "queue_len": queue}}


def snap(state="NORMAL", ts=0.0, feed="ok", inc=None):
    return {"ts": ts, "mode": "sim", "state": state, "feed": {"status": feed, "age_ms": 0, "since_s": None, "text": None},
            "incident": inc, "guard": None, "timeline": [], "tier": "T3"}


class Holder:
    """A snapshot provider the test can change."""

    def __init__(self, s):
        self.s = s

    def __call__(self):
        if isinstance(self.s, Exception):
            raise self.s
        return copy.deepcopy(self.s)


def decide_seq(snaps, policy=POLICY):
    prev, out = None, []
    for s in snaps:
        d, prev = alerts.decide(s, prev, policy)
        out.append(d)
    return out


class StateMappingTests(unittest.TestCase):
    def check(self, snapshot, key, pattern, color, buzzer, escalated=False):
        d, _ = alerts.decide(snapshot, None, POLICY)
        row = POLICY["signals"][key]
        self.assertEqual(d["key"], key)
        cmd = alerts.build_command(POLICY, d, 1, 5.0)
        self.assertEqual((cmd["pattern"], cmd["color"], cmd["buzzer"]), (pattern, color, buzzer))
        self.assertEqual(cmd["escalated"], escalated)
        self.assertEqual(cmd["brightness"], row["brightness"])
        self.assertEqual(set(cmd), CMD_KEYS)
        return cmd

    def test_normal(self):
        self.check(snap("NORMAL"), "NORMAL", "steady", [0, 200, 80], "off")

    def test_watch(self):
        self.check(snap("WATCH"), "WATCH", "pulse_slow", [255, 176, 32], "off")

    def test_unverified(self):
        self.check(snap("UNVERIFIED"), "UNVERIFIED", "blink_double", [255, 176, 32], "off")

    def test_feed_lost_without_incident(self):
        c = self.check(snap("UNVERIFIED", feed="lost"), "FEED_LOST", "alternate", [255, 0, 0], "beep_every_10s")
        self.assertEqual(c["state"], "FEED_LOST")
        self.assertEqual(c["severity"], "high")

    def test_incident_unconfirmed(self):
        c = self.check(snap("INCIDENT", inc=incident(age=3.0)), "INCIDENT", "flash_fast", [255, 0, 0], "off")
        self.assertEqual(c["text"], "Access lane blocked 24 s, 6 queued")
        self.assertEqual(c["severity"], "medium")

    def test_incident_high_score_is_high(self):
        d, _ = alerts.decide(snap("INCIDENT", inc=incident(score=0.82)), None, POLICY)
        self.assertEqual(d["severity"], "high")

    def test_response(self):
        self.check(snap("RESPONSE", inc=incident(state="RESPONSE", confirmed=True)), "RESPONSE", "chase", [0, 200, 255], "off")

    def test_cleared(self):
        self.check(snap("CLEARED", inc=incident(state="CLEARED", confirmed=True)), "CLEARED", "blink3_then_steady",
                   [0, 220, 90], "beep_short")

    def test_stale_feed_is_never_normal(self):
        for st in ("NORMAL", "WATCH"):
            d, _ = alerts.decide(snap(st, feed="stale"), None, POLICY)
            self.assertEqual(d["key"], "UNVERIFIED", st)

    def test_unknown_or_missing_state_is_unverified_never_normal(self):
        for s in (snap("BOGUS"), {}, {"state": None}, None, "text", []):
            d, _ = alerts.decide(s, None, POLICY)
            self.assertEqual(d["key"], "UNVERIFIED", repr(s))

    def test_policy_table_matches_spec(self):
        sig = POLICY["signals"]
        self.assertEqual(sig["NORMAL"]["pattern"], "steady")
        self.assertEqual(sig["INCIDENT_ESCALATED"]["buzzer"], "beep_every_2s")
        self.assertEqual(sig["CLEARED"]["buzzer"], "beep_short")
        self.assertEqual((POLICY["escalate_after_s"], POLICY["flap_window_s"], POLICY["flap_max_changes"],
                          POLICY["ttl_ms"], POLICY["test_override_s"]), (60, 30, 3, 3000, 5))
        self.assertIn("ASSUMPTION", POLICY["_assumption"])

    def test_decide_is_pure(self):
        s = snap("INCIDENT", ts=5.0, inc=incident())
        before = json.dumps(s, sort_keys=True)
        a = alerts.decide(s, None, POLICY)
        b = alerts.decide(s, None, POLICY)
        self.assertEqual(a, b)
        self.assertEqual(json.dumps(s, sort_keys=True), before)


class EscalationTests(unittest.TestCase):
    def test_escalates_exactly_at_threshold(self):
        seq = decide_seq([snap("INCIDENT", ts=t, inc=incident()) for t in (100, 130, 159.9, 160, 200)])
        self.assertEqual([d["key"] for d in seq], ["INCIDENT", "INCIDENT", "INCIDENT", "INCIDENT_ESCALATED",
                                                    "INCIDENT_ESCALATED"])
        self.assertTrue(seq[3]["escalated"])
        self.assertEqual(seq[3]["text"], "Not handled for 60 s. Someone must act")

    def test_engine_age_counts_when_router_joins_late(self):
        d, _ = alerts.decide(snap("INCIDENT", ts=500, inc=incident(age=75.0)), None, POLICY)
        self.assertEqual(d["key"], "INCIDENT_ESCALATED")

    def test_confirm_acknowledges_and_stops_escalation(self):
        seq = decide_seq([snap("INCIDENT", ts=100, inc=incident()),
                          snap("INCIDENT", ts=170, inc=incident()),
                          snap("INCIDENT", ts=171, inc=incident(confirmed=True, age=71.0)),
                          snap("INCIDENT", ts=400, inc=incident(confirmed=True, age=300.0))])
        self.assertEqual([d["key"] for d in seq], ["INCIDENT", "INCIDENT_ESCALATED", "INCIDENT", "INCIDENT"])
        self.assertFalse(seq[2]["escalated"])
        self.assertTrue(seq[2]["text"].endswith("Confirmed"))

    def test_dismiss_acknowledges(self):
        seq = decide_seq([snap("INCIDENT", ts=100, inc=incident()), snap("INCIDENT", ts=170, inc=incident()),
                          snap("NORMAL", ts=171)])
        self.assertEqual([d["key"] for d in seq], ["INCIDENT", "INCIDENT_ESCALATED", "NORMAL"])

    def test_new_incident_restarts_the_timer(self):
        seq = decide_seq([snap("INCIDENT", ts=100, inc=incident("INC-001")), snap("NORMAL", ts=110),
                          snap("INCIDENT", ts=200, inc=incident("INC-002")), snap("INCIDENT", ts=230, inc=incident("INC-002"))])
        self.assertEqual([d["key"] for d in seq], ["INCIDENT", "NORMAL", "INCIDENT", "INCIDENT"])

    def test_engine_reset_clears_history(self):
        seq = decide_seq([snap("INCIDENT", ts=500, inc=incident(age=70)), snap("NORMAL", ts=1.0),
                          snap("INCIDENT", ts=2.0, inc=incident("INC-001", age=1))])
        self.assertEqual([d["key"] for d in seq], ["INCIDENT_ESCALATED", "NORMAL", "INCIDENT"])

    def test_dismissal_silences_buzzer_but_not_light(self):
        snaps = [snap("INCIDENT", ts=100, inc=incident("A")), snap("NORMAL", ts=105),
                 snap("INCIDENT", ts=110, inc=incident("B", age=61))]
        d = decide_seq(snaps)[-1]
        self.assertEqual(d["key"], "INCIDENT_ESCALATED")
        self.assertTrue(d["silence_buzzer"])
        cmd = alerts.build_command(POLICY, d, 3, 1.0)
        self.assertEqual((cmd["pattern"], cmd["buzzer"], cmd["brightness"], cmd["escalated"]),
                         ("flash_fast", "off", 255, True))
        late = decide_seq(snaps + [snap("INCIDENT", ts=200, inc=incident("B", age=151))])[-1]
        self.assertFalse(late["silence_buzzer"])


class FeedLostTests(unittest.TestCase):
    def test_feed_lost_with_open_incident_escalates_immediately(self):
        d, _ = alerts.decide(snap("INCIDENT", ts=10, feed="lost", inc=incident(age=2.0)), None, POLICY)
        self.assertEqual(d["key"], "FEED_LOST_INCIDENT")
        self.assertTrue(d["escalated"])
        cmd = alerts.build_command(POLICY, d, 1, 1.0)
        self.assertEqual((cmd["state"], cmd["pattern"], cmd["buzzer"], cmd["brightness"]),
                         ("FEED_LOST", "alternate", "beep_every_2s", 255))

    def test_feed_lost_during_response_is_still_incident_grade(self):
        d, _ = alerts.decide(snap("RESPONSE", feed="lost", inc=incident(state="RESPONSE", confirmed=True)), None, POLICY)
        self.assertEqual(d["key"], "FEED_LOST_INCIDENT")

    def test_feed_lost_beats_normal_and_cleared(self):
        for st in ("NORMAL", "WATCH", "CLEARED", "UNVERIFIED"):
            d, _ = alerts.decide(snap(st, feed="lost"), None, POLICY)
            self.assertEqual(d["key"], "FEED_LOST", st)
            self.assertFalse(d["escalated"])


class FlapGuardTests(unittest.TestCase):
    def test_more_than_three_changes_in_window_becomes_unstable(self):
        states = ["NORMAL", "WATCH", "NORMAL", "WATCH", "NORMAL", "WATCH"]
        keys = [d["key"] for d in decide_seq([snap(s, ts=i * 5.0) for i, s in enumerate(states)])]
        self.assertEqual(keys, ["NORMAL", "WATCH", "NORMAL", "WATCH", "UNSTABLE", "UNSTABLE"])

    def test_three_changes_is_not_yet_unstable(self):
        keys = [d["key"] for d in decide_seq([snap(s, ts=i * 5.0) for i, s in enumerate(["NORMAL", "WATCH", "NORMAL", "WATCH"])])]
        self.assertNotIn("UNSTABLE", keys)

    def test_recovers_after_window(self):
        snaps = [snap(s, ts=i * 5.0) for i, s in enumerate(["NORMAL", "WATCH", "NORMAL", "WATCH", "NORMAL"])]
        snaps.append(snap("NORMAL", ts=100.0))
        self.assertEqual(decide_seq(snaps)[-1]["key"], "NORMAL")

    def test_unstable_looks_like_unverified_never_green(self):
        row = POLICY["signals"]["UNSTABLE"]
        self.assertEqual((row["pattern"], row["color"]), ("blink_double", [255, 176, 32]))

    def test_flap_guard_never_masks_an_incident_or_feed_loss(self):
        base = [snap(s, ts=i * 2.0) for i, s in enumerate(["NORMAL", "WATCH", "NORMAL", "WATCH", "NORMAL"])]
        self.assertEqual(decide_seq(base + [snap("INCIDENT", ts=10.0, inc=incident())])[-1]["key"], "INCIDENT")
        self.assertEqual(decide_seq(base + [snap("NORMAL", ts=10.0, feed="lost")])[-1]["key"], "FEED_LOST")


class RouterTests(unittest.TestCase):
    def make(self, s=None, **kw):
        self.clock = Clock()
        self.src = Holder(s or snap("NORMAL", ts=1.0))
        return alerts.AlertRouter(self.src, POLICY, self.clock, **kw)

    def test_seq_only_moves_on_a_real_change(self):
        r = self.make()
        a = r.command()
        self.clock.t += 1
        self.src.s = snap("NORMAL", ts=2.0)
        b = r.command()
        self.assertEqual(a["seq"], b["seq"])
        self.assertGreater(b["server_time"], a["server_time"])
        self.src.s = snap("WATCH", ts=3.0)
        self.clock.t += 1
        c = r.command()
        self.assertEqual(c["seq"], a["seq"] + 1)
        self.assertEqual(c["state"], "WATCH")

    def test_growing_timer_text_refreshes_without_new_seq(self):
        r = self.make(snap("INCIDENT", ts=10, inc=incident(dwell=24)))
        a = r.command()
        self.src.s = snap("INCIDENT", ts=12, inc=incident(dwell=26))
        self.clock.t += 1
        b = r.command()
        self.assertEqual(a["seq"], b["seq"])
        self.assertIn("24 s", a["text"])
        self.assertIn("26 s", b["text"])

    def test_escalation_bumps_seq_once(self):
        r = self.make(snap("INCIDENT", ts=100, inc=incident()))
        a = r.command()
        seqs = []
        for ts in (130, 161, 170, 190):
            self.src.s = snap("INCIDENT", ts=ts, inc=incident())
            self.clock.t += 1
            seqs.append(r.command())
        self.assertEqual([c["escalated"] for c in seqs], [False, True, True, True])
        self.assertEqual(seqs[1]["seq"], a["seq"] + 1)
        self.assertEqual(seqs[3]["seq"], seqs[1]["seq"])

    def test_provider_failure_is_unverified_not_normal_and_not_an_exception(self):
        r = self.make(RuntimeError("engine down"))
        c = r.command()
        self.assertEqual((c["state"], c["pattern"]), ("UNVERIFIED", "blink_double"))
        self.assertIn("RuntimeError", r.last_error)

    def test_test_override_expires_after_five_seconds(self):
        r = self.make(snap("NORMAL", ts=1.0))
        live = r.command()
        shown = r.set_test("INCIDENT_ESCALATED")
        self.assertTrue(shown["test"])
        self.assertEqual((shown["pattern"], shown["buzzer"], shown["escalated"]), ("flash_fast", "beep_every_2s", True))
        self.assertTrue(shown["text"].startswith("TEST"))
        self.assertGreater(shown["seq"], live["seq"])
        self.clock.t += 4.9
        self.assertTrue(r.command().get("test"))
        self.clock.t += 0.2
        back = r.command()
        self.assertNotIn("test", back)
        self.assertEqual(back["state"], "NORMAL")
        self.assertGreater(back["seq"], shown["seq"])
        reasons = [a["reason"] for a in r.audit()]
        self.assertIn("test override", reasons)
        self.assertTrue(any(x.startswith("test expired") for x in reasons))

    def test_test_override_rejects_unknown_and_beacon_only_states(self):
        r = self.make()
        for bad in ("NO_LINK", "BOGUS", "", None, 5):
            with self.assertRaises(ValueError):
                r.set_test(bad)
        self.assertEqual(set(r.test_states()), set(POLICY["signals"]) - {"NO_LINK"})

    def test_override_does_not_hide_live_tracking(self):
        r = self.make(snap("NORMAL", ts=1.0))
        r.set_test("CLEARED")
        self.src.s = snap("INCIDENT", ts=2.0, inc=incident())
        self.clock.t += 1
        self.assertTrue(r.command().get("test"))
        self.clock.t += 5
        self.assertEqual(r.command()["state"], "INCIDENT")

    def test_audit_keeps_last_100_with_timestamps(self):
        r = self.make()
        for i in range(150):
            self.src.s = snap("WATCH" if i % 2 else "NORMAL", ts=i * 100.0)   # spaced out: no flap guard
            self.clock.t += 1
            r.command()
        a = r.audit()
        self.assertEqual(len(a), 100)
        self.assertEqual([x["seq"] for x in a], sorted(x["seq"] for x in a))
        self.assertTrue(all(x["t"] > 1000 and x["text"] for x in a))
        self.assertEqual(a[-1]["seq"], r.command()["seq"])

    def test_text_never_carries_coordinates_plates_or_names(self):
        for s in (snap("INCIDENT", ts=1, inc=incident()), snap("INCIDENT", ts=200, inc=incident()),
                  snap("RESPONSE", inc=incident(state="RESPONSE")), snap("CLEARED", inc=incident(state="CLEARED"))):
            d, _ = alerts.decide(s, None, POLICY)
            for needle in ("43.21", "70.55", "WXY", "Ahmad", "plate", "driver", "x", "(43"):
                if needle == "x":
                    continue
                self.assertNotIn(needle, d["text"])
        r = self.make(snap("INCIDENT", ts=1, inc=incident()))
        blob = json.dumps(r.command())
        self.assertNotIn("WXY1234", blob)
        self.assertNotIn("43.21", blob)

    def test_sanitise_and_length_cap(self):
        self.assertEqual(alerts.sanitise_text('<b>Lane</b> "blocked"\n\t24 s; {x}'), "b Lane /b blocked 24 s; x")
        self.assertEqual(len(alerts.sanitise_text("a" * 500)), 80)
        self.assertIn(len(alerts.sanitise_text("word " * 100, 200)), (79, 80))       # 80 is a hard ceiling
        self.assertLessEqual(len(alerts.sanitise_text("word " * 100, 20)), 20)
        self.assertEqual(alerts.sanitise_text("Kawasan \u00e9\u4e2d"), "Kawasan")
        long_pol = copy.deepcopy(POLICY)
        long_pol["signals"]["NORMAL"]["text"] = "All clear " * 30
        d, _ = alerts.decide(snap("NORMAL"), None, long_pol)
        self.assertLessEqual(len(d["text"]), 80)

    def test_missing_facts_use_the_fallback_text(self):
        inc = incident()
        inc["conditions"] = {}
        d, _ = alerts.decide(snap("INCIDENT", inc=inc), None, POLICY)
        self.assertEqual(d["text"], "Access lane may be blocked")

    def test_thread_runs_and_stops(self):
        src = Holder(snap("NORMAL", ts=1.0))
        r = alerts.AlertRouter(src, POLICY, time.time, poll_s=0.02)
        r.start()
        try:
            time.sleep(0.1)
            src.s = snap("WATCH", ts=2.0)
            deadline = time.time() + 2
            while time.time() < deadline and not any(a["state"] == "WATCH" for a in r.audit()):
                time.sleep(0.02)
            self.assertTrue(any(a["state"] == "WATCH" for a in r.audit()))
        finally:
            r.stop()


class PolicyValidationTests(unittest.TestCase):
    def mutate(self, fn):
        p = copy.deepcopy(POLICY)
        fn(p)
        with self.assertRaises(ValueError):
            alerts.validate_policy(p)

    def test_bad_policies_are_rejected(self):
        self.mutate(lambda p: p["signals"].pop("NORMAL"))
        self.mutate(lambda p: p["signals"]["NORMAL"].update(pattern="rainbow"))
        self.mutate(lambda p: p["signals"]["NORMAL"].update(color=[0, 300, 0]))
        self.mutate(lambda p: p["signals"]["NORMAL"].update(buzzer="siren"))
        self.mutate(lambda p: p["signals"]["NORMAL"].update(brightness=0))
        self.mutate(lambda p: p.update(ttl_ms=10))
        self.mutate(lambda p: p.update(max_text_chars=500))

    def test_unverified_can_never_be_marshal_facing(self):
        self.mutate(lambda p: p["signals"]["UNVERIFIED"].update(marshal_facing=True, webhook=True))
        self.mutate(lambda p: p["signals"]["UNVERIFIED"].update(webhook=True))
        self.mutate(lambda p: p["signals"]["UNSTABLE"].update(marshal_facing=True))
        self.assertFalse(POLICY["signals"]["UNVERIFIED"]["marshal_facing"])
        d, _ = alerts.decide(snap("UNVERIFIED"), None, POLICY)
        self.assertFalse(d["marshal_facing"] or d["webhook"])


class _Collector(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.server.bodies.append(self.rfile.read(n))
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def free_dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class WebhookTests(unittest.TestCase):
    def test_off_by_default(self):
        r = alerts.AlertRouter(Holder(snap("INCIDENT", inc=incident())), POLICY, Clock())
        self.assertFalse(r.webhook_enabled)
        r.command()

    def test_bad_url_rejected(self):
        for bad in ("file:///etc/passwd", "ftp://x/", "javascript:1", "http://a b/"):
            with self.assertRaises(ValueError):
                alerts.AlertRouter(Holder(snap()), POLICY, Clock(), webhook_url=bad)

    def test_dead_port_never_raises_never_blocks_warns_once_a_minute(self):
        warns = []
        clock = Clock()
        src = Holder(snap("NORMAL", ts=1.0))
        r = alerts.AlertRouter(src, POLICY, clock, webhook_url="http://127.0.0.1:%d/hook" % free_dead_port(),
                               warn=warns.append)
        try:
            r.command()
            t0 = time.monotonic()
            for i, st in enumerate(("INCIDENT", "RESPONSE", "CLEARED", "INCIDENT")):
                src.s = snap(st, ts=10.0 + i * 100, inc=incident(state=st if st != "INCIDENT" else "INCIDENT", confirmed=st != "INCIDENT"))
                clock.t += 15                      # beyond the per-state webhook gap, inside one minute
                r.command()
            self.assertLess(time.monotonic() - t0, 1.0, "router must not wait for the webhook")
            deadline = time.time() + 5
            while time.time() < deadline and not warns:
                time.sleep(0.02)
            time.sleep(0.3)
            self.assertEqual(len(warns), 1, warns)
            self.assertIn("webhook failed", warns[0])
            self.assertNotIn("127.0.0.1", warns[0])        # the URL may hold a token: never logged
            clock.t += 61
            src.s = snap("INCIDENT", ts=900.0, inc=incident("INC-009"))
            r.command()
            deadline = time.time() + 5
            while time.time() < deadline and len(warns) < 2:
                time.sleep(0.02)
            self.assertEqual(len(warns), 2)
        finally:
            r.stop()

    def test_hanging_receiver_does_not_block_the_router(self):
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(5)
        port = lsock.getsockname()[1]
        clock = Clock()
        src = Holder(snap("NORMAL", ts=1.0))
        r = alerts.AlertRouter(src, POLICY, clock, webhook_url="http://127.0.0.1:%d/hook" % port, warn=lambda m: None)
        try:
            r.command()
            src.s = snap("INCIDENT", ts=5.0, inc=incident())
            clock.t += 1
            t0 = time.monotonic()
            r.command()
            self.assertLess(time.monotonic() - t0, 0.5)
        finally:
            r.stop()
            lsock.close()

    def test_payload_is_the_beacon_command_and_unverified_is_never_sent(self):
        srv = HTTPServer(("127.0.0.1", 0), _Collector)
        srv.bodies = []
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        clock = Clock()
        src = Holder(snap("NORMAL", ts=1.0))
        r = alerts.AlertRouter(src, POLICY, clock, webhook_url="http://127.0.0.1:%d/hook" % srv.server_address[1])
        try:
            r.command()
            for i, s in enumerate((snap("UNVERIFIED", ts=2.0), snap("WATCH", ts=3.0), snap("NORMAL", ts=60.0))):
                src.s = s
                clock.t += 20
                r.command()
            r.set_test("INCIDENT")                              # a test pattern is not an alert
            clock.t += 20
            src.s = snap("INCIDENT", ts=200.0, inc=incident())
            r.command()
            clock.t += 6
            r.command()
            deadline = time.time() + 5
            while time.time() < deadline and not srv.bodies:
                time.sleep(0.02)
            time.sleep(0.2)
            self.assertEqual(len(srv.bodies), 1, srv.bodies)
            body = json.loads(srv.bodies[0])
            self.assertEqual(set(body), CMD_KEYS)
            self.assertEqual(body["state"], "INCIDENT")
            self.assertNotIn("test", body)
        finally:
            r.stop()
            srv.shutdown()
            srv.server_close()


# ----------------------------------------------------------------------------------- beacon listener over HTTP
def raw(port, method, path, headers=None, body=None, skip_host=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        skip_host = skip_host or any(k.lower() == "host" for k in (headers or {}))
        conn.putrequest(method, path, skip_host=skip_host, skip_accept_encoding=True)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data, resp
    finally:
        conn.close()


class BeaconListenerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Holder(snap("NORMAL", ts=1.0))
        cls.router = alerts.AlertRouter(cls.src, POLICY, time.time)
        cls.httpd = beacon_server.create_beacon_server(cls.router.command, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_allow_list_serves_exactly_four_paths(self):
        for path, ctype in (("/api/beacon", "application/json"), ("/beacon", "text/html"), ("/beacon.css", "text/css"),
                            ("/js/beacon.js", "text/javascript")):
            st, data, resp = raw(self.port, "GET", path)
            self.assertEqual(st, 200, path)
            self.assertTrue(resp.getheader("Content-Type").startswith(ctype), path)
            self.assertTrue(data)
        st, data, _ = raw(self.port, "GET", "/api/beacon?x=1")
        self.assertEqual(st, 200)
        cmd = json.loads(data)
        self.assertEqual(set(cmd), CMD_KEYS)
        self.assertEqual(cmd["state"], "NORMAL")

    def test_headers_no_cors_nosniff_frame_ancestors(self):
        for path in ("/api/beacon", "/beacon", "/nope"):
            _, _, resp = raw(self.port, "GET", path)
            names = {k.lower() for k, _ in resp.getheaders()}
            self.assertFalse([n for n in names if n.startswith("access-control-")], path)
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
            self.assertIn("frame-ancestors 'none'", resp.getheader("Content-Security-Policy"))
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            self.assertNotIn("Python", resp.getheader("Server") or "")

    def test_cors_preflight_gets_405_without_cors_headers(self):
        st, _, resp = raw(self.port, "OPTIONS", "/api/beacon", {"Origin": "http://evil.example",
                                                                 "Access-Control-Request-Method": "GET"})
        self.assertEqual(st, 405)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        self.assertEqual(resp.getheader("Allow"), "GET")

    def test_404_matrix(self):
        for path in ("/", "/index.html", "/marshal", "/phone", "/beacon.html", "/beacon/", "/api/beacon/", "/api/beacon/policy",
                     "/api/beacon/test", "/api/state", "/api/site", "/api/scenarios", "/api/stream", "/api/marshal",
                     "/api/history", "/api/eval", "/api/video/capabilities", "/api/video/jobs", "/api/netprobe/ping",
                     "/api/ingest", "/evidence/x.jpg", "/evidence/", "/js/main.js", "/js/beacon.js/", "/app.css", "/dev/check.mjs",
                     "/web/beacon.css", "//api/state", "/../ujaga/server.py", "/%2e%2e/ujaga/server.py",
                     "/js/../app.css", "/favicon.ico", "/Beacon", "/BEACON.CSS", "/beacon.css%00", "/api%2fstate"):
            st, _, resp = raw(self.port, "GET", path)
            self.assertEqual(st, 404, path)
            self.assertIn(b'"ok":false', _)

    def test_405_matrix_every_non_get_method(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "TRACE", "CONNECT", "PROPFIND"):
            for path in ("/api/beacon", "/beacon", "/api/state", "/api/beacon/test", "/api/scenario/start", "/nope"):
                st, _, resp = raw(self.port, method, path, body=b"{}" if method in ("POST", "PUT", "PATCH") else None)
                self.assertEqual(st, 405, "%s %s" % (method, path))
                self.assertEqual(resp.getheader("Allow"), "GET")

    def test_post_cannot_change_anything(self):
        before = self.router.command()
        st, _, _ = raw(self.port, "POST", "/api/beacon/test", {"Content-Type": "application/json"},
                       body=json.dumps({"state": "INCIDENT_ESCALATED"}).encode())
        self.assertEqual(st, 405)
        after = self.router.command()
        self.assertNotIn("test", after)
        self.assertEqual(before["seq"], after["seq"])

    def test_host_header_rule(self):
        for host, want in (("evil.example", 421), ("evil.example:8766", 421), ("localhost:%d" % self.port, 200),
                           ("127.0.0.1:%d" % self.port, 200), ("192.168.1.20:8766", 200), ("laptop.local:8766", 200),
                           ("[::1]:8766", 200), ("1.2.3.4.evil.example", 421), ("", 421)):
            st, _, _ = raw(self.port, "GET", "/api/beacon", {"Host": host})
            self.assertEqual(st, want, host)
        st, _, _ = raw(self.port, "GET", "/api/beacon", skip_host=True)
        self.assertEqual(st, 421)
        st, _, _ = raw(self.port, "POST", "/api/beacon", {"Host": "evil.example"})
        self.assertEqual(st, 421)

    def test_provider_failure_is_a_503_so_the_light_goes_no_link(self):
        def boom():
            raise RuntimeError("x")

        httpd = beacon_server.create_beacon_server(boom, "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            st, _, _ = raw(httpd.server_address[1], "GET", "/api/beacon")
            self.assertEqual(st, 503)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_missing_web_dir_is_404_not_a_crash(self):
        httpd = beacon_server.create_beacon_server(self.router.command, "127.0.0.1", 0, web_dir="/nonexistent-ujaga")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertEqual(raw(httpd.server_address[1], "GET", "/beacon")[0], 404)
            self.assertEqual(raw(httpd.server_address[1], "GET", "/api/beacon")[0], 200)
        finally:
            httpd.shutdown()
            httpd.server_close()


class BeaconLimitsTests(unittest.TestCase):
    def serve(self, **kw):
        router = alerts.AlertRouter(Holder(snap("NORMAL", ts=1.0)), POLICY, time.time)
        httpd = beacon_server.create_beacon_server(router.command, "127.0.0.1", 0, **kw)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
        return httpd.server_address[1]

    def test_connection_cap(self):
        port = self.serve(max_connections=2, recv_timeout_s=10)
        held = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
        try:
            time.sleep(0.2)                                   # let both handler threads take a slot
            third = socket.create_connection(("127.0.0.1", port), timeout=3)
            third.sendall(b"GET /api/beacon HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            data = third.recv(200)
            third.close()
            self.assertTrue(data.startswith(b"HTTP/1.0 503"), data)
            held.pop().close()                                # free one slot
            deadline = time.time() + 3
            st = None
            while time.time() < deadline:
                st = raw(port, "GET", "/api/beacon")[0]
                if st == 200:
                    break
                time.sleep(0.1)
            self.assertEqual(st, 200)
        finally:
            for s in held:
                s.close()

    def test_stalled_client_is_dropped_after_the_recv_timeout(self):
        port = self.serve(recv_timeout_s=1)
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(5)
        t0 = time.time()
        s.sendall(b"GET /api/beacon HTTP/1.0\r\nHost: 127.0.0.1\r\n")      # headers never finished
        try:
            data = s.recv(100)
        except socket.timeout:
            self.fail("server held the stalled connection longer than 5 s")
        finally:
            s.close()
        self.assertEqual(data, b"")
        self.assertLess(time.time() - t0, 4)

    def test_default_limits_match_spec(self):
        self.assertEqual(beacon_server.RECV_TIMEOUT_S, 30)
        self.assertEqual(beacon_server.DEFAULT_PORT, 8766)


class BeaconRoutesOnMainServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.create_server("127.0.0.1", 0, h.cfg())
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        router = cls.httpd.app.get_alerts()
        cls.bhttpd = beacon_server.create_beacon_server(router.command, "127.0.0.1", 0)
        cls.bport = cls.bhttpd.server_address[1]
        threading.Thread(target=cls.bhttpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.bhttpd.shutdown()
        cls.bhttpd.server_close()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def j(self, method, path, body=None, headers=None, port=None):
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        st, payload, resp = raw(port or self.port, method, path, hdrs, data)
        try:
            return st, json.loads(payload.decode() or "null"), resp
        except ValueError:
            return st, payload, resp

    def test_get_beacon_on_main_port(self):
        st, cmd, _ = self.j("GET", "/api/beacon")
        self.assertEqual(st, 200)
        self.assertEqual(set(cmd), CMD_KEYS)
        st, pol, _ = self.j("GET", "/api/beacon/policy")
        self.assertEqual(st, 200)
        self.assertEqual(pol["escalate_after_s"], 60)
        self.assertIn("INCIDENT_ESCALATED", pol["signals"])

    def test_test_override_rules(self):
        st, res, _ = self.j("POST", "/api/beacon/test", {"state": "FEED_LOST"})
        self.assertEqual(st, 200)
        self.assertTrue(res["command"]["test"])
        self.assertEqual(res["command"]["pattern"], "alternate")
        self.assertTrue(self.j("GET", "/api/beacon")[1].get("test"))
        self.assertTrue(self.j("GET", "/api/beacon", port=self.bport)[1].get("test"))      # the light sees it too
        for bad in ({"state": "NO_LINK"}, {"state": "nope"}, {"state": 5}, {}, [], {"state": ["NORMAL"]}):
            self.assertEqual(self.j("POST", "/api/beacon/test", bad)[0], 400, bad)
        self.assertEqual(self.j("POST", "/api/beacon/test", None)[0], 400)
        self.assertEqual(self.j("GET", "/api/beacon/test")[0], 405)
        self.assertEqual(self.j("POST", "/api/beacon", {})[0], 405)
        self.assertEqual(self.j("POST", "/api/beacon/policy", {})[0], 405)

    def test_guard_rules_apply_to_the_test_post(self):
        st, _, _ = self.j("POST", "/api/beacon/test", {"state": "NORMAL"}, {"Host": "evil.example"})
        self.assertEqual(st, 421)
        st, _, _ = self.j("POST", "/api/beacon/test", {"state": "NORMAL"}, {"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = self.j("POST", "/api/beacon/test", {"state": "NORMAL"},
                          {"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(st, 200)

    def test_main_api_is_unreachable_through_the_beacon_port(self):
        self.assertEqual(self.j("GET", "/api/state")[0], 200)
        self.assertEqual(self.j("GET", "/api/state", port=self.bport)[0], 404)
        self.assertEqual(self.j("POST", "/api/scenario/start", {"scenario_id": "S2_stalled_vehicle"}, port=self.bport)[0], 405)
        self.assertEqual(self.j("GET", "/api/beacon/policy", port=self.bport)[0], 404)
        st, _, _ = self.j("POST", "/api/beacon/test", {"state": "CLEARED"}, port=self.bport)
        self.assertEqual(st, 405)

    def test_live_engine_state_drives_the_command(self):
        httpd = server.create_server("127.0.0.1", 0, h.cfg())          # fresh server: no test override pending
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            self.assertEqual(self.j("POST", "/api/scenario/start", {"scenario_id": "S2_stalled_vehicle", "speed": 40},
                                    port=port)[0], 200)
            seen, deadline = set(), time.time() + 20
            while time.time() < deadline and "INCIDENT" not in seen:
                seen.add(self.j("GET", "/api/beacon", port=port)[1]["state"])
                time.sleep(0.05)
            self.assertIn("INCIDENT", seen)
            cmd = self.j("GET", "/api/beacon", port=port)[1]
            self.assertNotIn("test", cmd)
            self.assertEqual(cmd["pattern"], "flash_fast")
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
