"""Optional persistence: MemoryStore, engine hooks, PgStore wiring, fallback, and the REAL SQL.

What is real here: the SQL constants of ujaga.storage.postgres run on a throwaway PostgreSQL
(initdb + pg_ctl, unix socket under .jebat/, deleted afterwards) through psql, with the exact
parameter values PgStore produced while the engine replayed scenarios.
What is not: the psycopg driver itself. PgStore is driven through a recording fake connection,
so the Python wiring around psycopg (connect/execute calls) is exercised only against that fake.
Set UJAGA_SKIP_PG=1 to skip the PostgreSQL tests; they also skip when initdb or psql is missing.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

import tests.helpers as h
from ujaga import evalharness, server, simulator
from ujaga.engine import Engine, NULL_STORE
from ujaga.storage import MemoryStore, Store, open_store, redact_url
from ujaga.storage import base, postgres
from ujaga.storage.postgres import PgStore

SECRET_URL = "postgresql://ujaga:s3cr3t-pw@127.0.0.1:1/none"
ALL_SQL = {v for k, v in vars(postgres).items()
           if k.isupper() and isinstance(v, str) and k.startswith(("INSERT_", "UPDATE_", "SELECT_", "CLOSE_"))}


def s2_engine(store, **kw):
    eng = Engine(h.cfg(), store=store, **kw)
    h.replay("S2_stalled_vehicle", engine=eng)
    return eng


def operate(eng, *actions):
    inc = eng.snapshot()["incident"]
    for a in actions:
        r = eng.action(inc["id"], a)
        assert r["ok"], (a, r)
    return inc["id"]


# ---------------------------------------------------------------- pure helpers
class HelperTests(unittest.TestCase):
    def test_label_and_source(self):
        self.assertEqual(base.label_for("sim", "REAL"), "SYNTHETIC")      # the simulator is never real
        self.assertEqual(base.label_for("video", None), "SYNTHETIC")      # undeclared data is not called real
        self.assertEqual(base.label_for("video", "STAGED"), "STAGED")
        self.assertEqual(base.label_for("phone", "REAL"), "REAL")
        self.assertEqual(base.label_for("video", "bogus"), "SYNTHETIC")
        self.assertEqual(base.source_for("phone", True), "phone")
        self.assertEqual(base.source_for(None, True), "video")
        self.assertEqual(base.source_for(None, False), "sim")

    def test_event_time_fits_column(self):
        self.assertEqual(base.event_t_sec(95.04), 95.04)
        self.assertIsNone(base.event_t_sec(1_765_000_000.0))   # epoch seconds overflow numeric(9,2)
        self.assertIsNone(base.event_t_sec(None))

    def test_redact(self):
        self.assertNotIn("s3cr3t-pw", redact_url(SECRET_URL))
        self.assertIn("ujaga:***@127.0.0.1:1", redact_url(SECRET_URL))
        self.assertEqual(redact_url("postgresql://127.0.0.1/db"), "postgresql://127.0.0.1/db")
        self.assertNotIn("s3cr3t-pw", base.scrub("could not connect with password s3cr3t-pw", SECRET_URL))

    def test_evidence_hash_is_confined_to_evidence_dir(self):
        d = os.path.join(h.ROOT, ".jebat", "evtest")
        os.makedirs(d, exist_ok=True)
        try:
            with open(os.path.join(d, "a.jpg"), "wb") as fh:
                fh.write(b"abc")
            self.assertEqual(base.evidence_sha256("/evidence/a.jpg", d),
                             "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            self.assertIsNone(base.evidence_sha256("/evidence/../../README.md", d))
            self.assertIsNone(base.evidence_sha256("/evidence/missing.jpg", d))
            self.assertIsNone(base.evidence_sha256("/other/a.jpg", d))
        finally:
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- MemoryStore + engine hooks
class MemoryStoreTests(unittest.TestCase):
    def test_default_engine_store_is_noop_and_changes_nothing(self):
        self.assertIs(Engine(h.cfg()).store, NULL_STORE)
        a = h.replay("S2_stalled_vehicle", engine=Engine(h.cfg())).snapshot()
        b = h.replay("S2_stalled_vehicle", engine=Engine(h.cfg(), store=MemoryStore())).snapshot()
        self.assertEqual(a, b)

    def test_s2_incident_events_and_operator_transitions(self):
        st = MemoryStore()
        eng = Engine(h.cfg(), store=st)
        eng.ingest({"type": "frame_ref", "ts": 0, "camera_id": "cam-1", "uri": "/evidence/s2.jpg"})
        h.replay("S2_stalled_vehicle", engine=eng)
        inc = eng.snapshot()["incident"]
        rows = st.recent_incidents()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["id"].endswith("-" + inc["id"]))
        self.assertEqual((row["state"], row["label"], row["source"], row["scenario_id"]),
                         ("INCIDENT", "SYNTHETIC", "sim", "S2_stalled_vehicle"))
        self.assertEqual((row["urgency"], row["score"], row["zone"]), (inc["urgency"], inc["score"], inc["zone"]))
        self.assertEqual(row["factors"], inc["factors"])
        self.assertIsNone(row["confirmed_at"])
        evs = st.incident_events(inc["id"])         # engine id resolves to the stored id
        self.assertEqual(evs, st.incident_events(row["id"]))
        self.assertTrue(evs and evs[0]["kind"] == "alert")
        self.assertEqual({e["actor"] for e in evs}, {"system"})
        self.assertEqual(len(st.evidence_for(row["id"])), 1)
        self.assertEqual(st.evidence_for(row["id"])[0]["uri"], "/evidence/s2.jpg")

        operate(eng, "confirm")
        self.assertEqual(st.recent_incidents()[0]["state"], "INCIDENT")
        self.assertIsNotNone(st.recent_incidents()[0]["confirmed_at"])
        operate(eng, "approve_diversion")
        self.assertEqual(st.recent_incidents()[0]["state"], "RESPONSE")
        operate(eng, "dispatch_marshals")
        operate(eng, "clear")
        row = st.recent_incidents()[0]
        self.assertEqual(row["state"], "CLEARED")
        stamps = [row[k] for k in ("opened_at", "confirmed_at", "approved_at", "dispatched_at", "closed_at")]
        self.assertTrue(all(stamps), stamps)
        self.assertEqual(stamps, sorted(stamps))
        ops = [e for e in st.incident_events(row["id"]) if e["kind"] == "operator"]
        self.assertEqual([e["actor"] for e in ops], ["operator"] * 4)
        self.assertIn("confirmed", ops[0]["text"])
        self.assertIn("clearance", ops[-1]["text"])

    def test_dismiss_is_recorded_as_closed(self):
        st = MemoryStore()
        eng = s2_engine(st)
        operate(eng, "dismiss")
        row = st.recent_incidents()[0]
        self.assertEqual(row["state"], "DISMISSED")
        self.assertIsNotNone(row["closed_at"])
        self.assertIsNone(row["confirmed_at"])
        self.assertTrue(any("dismissed" in e["text"] for e in st.incident_events(row["id"])))

    def test_hold_and_marshal_without_diversion(self):
        st = MemoryStore()
        eng = Engine(h.cfg(), store=st)
        eng._compute_diversion = lambda zone, q: {"proposed": None, "approved": False, "blocked_edges": [],
                                                  "rejected": [{"route": "east", "reason": "test"}]}
        h.replay("S2_stalled_vehicle", engine=eng)
        operate(eng, "confirm", "dispatch_marshals", "clear")
        row = st.recent_incidents()[0]
        self.assertEqual(row["state"], "CLEARED")
        self.assertIsNone(row["approved_at"])
        self.assertIsNotNone(row["dispatched_at"])

    def test_reset_closes_open_incident_and_ids_do_not_collide(self):
        st = MemoryStore()
        eng = s2_engine(st)
        first = st.recent_incidents()[0]["id"]
        eng.reset()
        self.assertEqual(st.recent_incidents()[0]["state"], "DISMISSED")
        self.assertTrue(any("Run ended" in e["text"] for e in st.incident_events(first)))
        h.replay("S2_stalled_vehicle", engine=eng)          # engine ids restart at INC-001
        rows = st.recent_incidents()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertEqual(rows[0]["state"], "INCIDENT")       # newest first

    def test_declared_label_is_kept_only_for_non_sim_sources(self):
        sc = h.cfg().scenario("S2_stalled_vehicle")
        for source, declared, want in (("video", "STAGED", "STAGED"), ("video", None, "SYNTHETIC"),
                                       ("sim", "REAL", "SYNTHETIC")):
            st = MemoryStore()
            eng = Engine(h.cfg(), store=st)
            for batch in evalharness._group(simulator.generate_timed(sc, seed=1)):
                for ev in batch:
                    if ev["type"] == "track_update":
                        ev["source"] = source
                        if declared:
                            ev["label"] = declared
                eng.ingest_batch(batch)
            row = st.recent_incidents()[0]
            self.assertEqual((row["source"], row["label"]), (source, want))

    def test_a_failing_store_never_breaks_detection(self):
        class Boom(Store):
            def __getattribute__(self, name):
                if name.startswith(("incident_", "event_", "evidence_", "run_")):
                    raise RuntimeError("store is on fire")
                return Store.__getattribute__(self, name)
        a = h.replay("S2_stalled_vehicle", engine=Engine(h.cfg())).snapshot()
        b = h.replay("S2_stalled_vehicle", engine=Engine(h.cfg(), store=Boom())).snapshot()
        self.assertEqual(a, b)

    def test_bounded(self):
        st = MemoryStore(max_incidents=3, max_events=2)
        inc = {"id": "INC-001", "state": "INCIDENT", "urgency": "low", "score": 0.1, "factors": {}, "zone": "z",
               "location": {"x": 1, "y": 2}, "brief": "b", "diversion": None, "confirmed": False,
               "marshals_dispatched": False, "evidence": {}}
        for _ in range(5):
            st.incident_opened(inc, "SYNTHETIC", "sim", None)
        self.assertEqual(len(st.recent_incidents(50)), 3)
        for i in range(5):
            st.event_appended("INC-001", "system", "e%d" % i, i)
        self.assertEqual(len(st.incident_events("INC-001")), 2)
        self.assertIsNone(st.incident_events("INC-999"))


# ---------------------------------------------------------------- PgStore wiring against a recording fake
class FakeCursor:
    def __init__(self, cols=(), rows=()):
        self.description = [types.SimpleNamespace(name=c) for c in cols]
        self._rows = list(rows)

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, log, reads=None, fail_on=None):
        self.log, self.reads, self.fail_on = log, reads or {}, fail_on
        self.closed = self.broken = False

    def execute(self, sql, params=None):
        if self.fail_on and self.fail_on(sql):
            raise RuntimeError("write failed for password s3cr3t-pw")
        self.log.append((sql, params))
        cols, rows = self.reads.get(sql, ((), ()))
        return FakeCursor(cols, rows)

    def close(self):
        self.closed = True


def fake_store(log=None, reads=None, **kw):
    log = [] if log is None else log
    return PgStore(SECRET_URL, connect=lambda url: FakeConn(log, reads), **kw), log


class PgStoreWiringTests(unittest.TestCase):
    def test_writes_are_parameterised_constants_in_order(self):
        st, log = fake_store()
        eng = Engine(h.cfg(), store=st)
        eng.ingest({"type": "frame_ref", "ts": 0, "camera_id": "cam-1", "uri": "/evidence/s2.jpg"})
        h.replay("S2_stalled_vehicle", engine=eng)
        operate(eng, "confirm", "approve_diversion", "dispatch_marshals", "clear")
        self.assertTrue(st.flush())
        self.assertTrue(log)
        for sql, params in log:
            self.assertIn(sql, ALL_SQL)                    # statement text is always a module constant
            self.assertNotIn("INC-", sql)
            self.assertIsInstance(params, dict)
        kinds = [next(k for k in ("INSERT INTO incidents", "UPDATE incidents", "INSERT INTO incident_events",
                                  "INSERT INTO evidence", "WITH closed")
                      if sql.lstrip().startswith(k)) for sql, _ in log]
        self.assertEqual(kinds[0], "WITH closed")                # startup cleanup
        self.assertLess(kinds.index("INSERT INTO incidents"), kinds.index("INSERT INTO incident_events"))
        self.assertLess(kinds.index("INSERT INTO incidents"), kinds.index("INSERT INTO evidence"))
        self.assertLess(kinds.index("INSERT INTO incidents"), kinds.index("UPDATE incidents"))
        ins = next(p for s, p in log if s == postgres.INSERT_INCIDENT)
        self.assertEqual((ins["label"], ins["source"], ins["state"], ins["site_id"]),
                         ("SYNTHETIC", "sim", "INCIDENT", "site-demo-01"))
        last = [p for s, p in log if s == postgres.UPDATE_INCIDENT][-1]
        self.assertEqual((last["state"], last["confirmed"], last["approved"], last["dispatched"]),
                         ("CLEARED", True, True, True))
        st.close()

    def test_full_queue_drops_with_one_warning_and_never_blocks(self):
        gate = threading.Event()

        class Slow(FakeConn):
            def execute(self, sql, params=None):
                gate.wait(5)
                return super().execute(sql, params)

        log = []
        st = PgStore(SECRET_URL, connect=lambda url: Slow(log), queue_max=5)
        t0 = time.monotonic()
        with self.assertLogs("ujaga.storage", logging.WARNING) as cm:
            for i in range(200):
                st.event_appended("INC-404", "system", "x", 0)     # unknown incident: mirror skips, nothing queued
            inc = {"id": "INC-001", "state": "INCIDENT", "urgency": "low", "score": 0.1, "factors": {},
                   "zone": "z", "location": {"x": 1, "y": 2}, "brief": "b", "diversion": None,
                   "confirmed": False, "marshals_dispatched": False, "evidence": {}}
            st.incident_opened(inc, "SYNTHETIC", "sim", None)
            for i in range(200):
                st.event_appended("INC-001", "system", "e%d" % i, i)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertGreater(st.dropped, 100)
        self.assertEqual(len(cm.records), 1)                         # rate limited: one warning
        gate.set()
        st.close()

    def test_write_failure_is_logged_scrubbed_and_survived(self):
        log = []
        st = PgStore(SECRET_URL, connect=lambda url: FakeConn(log, fail_on=lambda sql: "INSERT INTO netprobes" in sql))
        with self.assertLogs("ujaga.storage", logging.WARNING) as cm:
            st.netprobe_saved({"rtt_ms": 12, "network_label": "Wi-Fi"})
            st.flush()
        self.assertNotIn("s3cr3t-pw", cm.output[0])
        st.netprobe_saved({"rtt_ms": 13, "network_label": "Wi-Fi"})      # worker still alive
        st.flush()
        st.close()

    def test_reads_use_database_rows_and_fall_back_to_mirror(self):
        row = ("20260101-000000-INC-001", "S2", "SYNTHETIC", "sim", "CLEARED", "high", 0.9, "access_zone", 43.0,
               50.0, {"dwell": 0.9}, "b", None, None, None, None, None)
        cols = ("id scenario_id label source state urgency score zone loc_x loc_y factors brief opened_at "
                "confirmed_at approved_at dispatched_at closed_at").split()
        st, _ = fake_store(reads={postgres.SELECT_HISTORY: (cols, [row])})
        got = st.recent_incidents(5)
        self.assertEqual(got[0]["id"], "20260101-000000-INC-001")
        st.close()
        # database unreachable for reads: the in-process mirror answers, once-warned
        calls = {"n": 0}

        def connect(url):
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError("down")
            return FakeConn([])
        st = PgStore(SECRET_URL, connect=connect)
        with self.assertLogs("ujaga.storage", logging.WARNING):
            self.assertEqual(st.recent_incidents(), [])
        st.close()

    def test_site_default_and_limit_clamp(self):
        st, log = fake_store()
        st.recent_incidents(100000)
        st.close()
        # the read connection is a separate FakeConn sharing the log
        q = [p for s, p in log if s == postgres.SELECT_HISTORY][0]
        self.assertEqual((q["site_id"], q["limit"]), ("site-demo-01", 200))


# ---------------------------------------------------------------- fallback and server
class FallbackAndServerTests(unittest.TestCase):
    def test_unset_url_is_memory(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            self.assertIsInstance(open_store(), MemoryStore)
            self.assertEqual(open_store().kind, "memory")

    def test_dead_database_falls_back_with_one_warning_and_server_keeps_working(self):
        with self.assertLogs("ujaga.storage", logging.WARNING) as cm:
            store = open_store("postgresql://x:y@127.0.0.1:1/none")
        self.assertIsInstance(store, MemoryStore)
        self.assertEqual(len(cm.records), 1)
        self._server_roundtrip(store)

    def test_driver_present_but_connection_refused(self):
        def refuse(url):
            raise ConnectionRefusedError("connection to 127.0.0.1:1 refused (password s3cr3t-pw)")
        with mock.patch.object(postgres, "_default_connect", refuse):
            with self.assertLogs("ujaga.storage", logging.WARNING) as cm:
                store = open_store(SECRET_URL)
        self.assertIsInstance(store, MemoryStore)
        self.assertEqual(len(cm.records), 1)
        self.assertNotIn("s3cr3t-pw", cm.output[0])
        self.assertIn("ujaga:***@", cm.output[0])

    def test_missing_driver_message_is_clear(self):
        with mock.patch.dict("sys.modules", {"psycopg": None}):
            with self.assertRaises(base.StoreUnavailable) as cm:
                postgres._default_connect(SECRET_URL)
        self.assertIn("psycopg", str(cm.exception))

    def _server_roundtrip(self, store):
        httpd = server.create_server("127.0.0.1", 0, h.cfg(), store=store)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def call(method, path, body=None):
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), method=method,
                                             data=None if body is None else json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status, json.loads(r.read() or b"null")
                except urllib.error.HTTPError as e:
                    out = json.loads(e.read() or b"null")
                    e.close()
                    return e.code, out
            self.assertEqual(call("GET", "/api/state")[0], 200)
            self.assertEqual(call("GET", "/api/history"), (200, {"store": "memory", "incidents": []}))
            self.assertEqual(call("GET", "/api/eval"), (200, None))        # shape unchanged
            self.assertEqual(call("GET", "/api/history?limit=0")[0], 400)
            self.assertEqual(call("GET", "/api/history?limit=abc")[0], 400)
            self.assertEqual(call("GET", "/api/history?limit=201")[0], 400)
            self.assertEqual(call("GET", "/api/incident/INC-404/events")[0], 404)
            self.assertEqual(call("POST", "/api/history", {})[0], 405)
            self.assertEqual(call("POST", "/api/incident/INC-001/events", {})[0], 405)
            # run S2 fast, find the incident in history, act on it, read its events
            self.assertEqual(call("POST", "/api/scenario/start",
                                  {"scenario_id": "S2_stalled_vehicle", "speed": 100})[0], 200)
            hist = []
            for _ in range(100):
                hist = call("GET", "/api/history?limit=5")[1]["incidents"]
                if hist:
                    break
                time.sleep(0.1)
            self.assertTrue(hist, "no incident reached the store")
            self.assertEqual(hist[0]["label"], "SYNTHETIC")
            inc_id = call("GET", "/api/state")[1]["incident"]["id"]
            self.assertEqual(call("POST", "/api/incident/%s/action" % inc_id, {"action": "confirm"})[0], 200)
            st, ev = call("GET", "/api/incident/%s/events" % hist[0]["id"])
            self.assertEqual(st, 200)
            self.assertTrue(any(e["kind"] == "operator" for e in ev["events"]))
            st, ev2 = call("GET", "/api/incident/%s/events" % inc_id)       # engine id also resolves
            self.assertEqual(ev2["events"], ev["events"])
            self.assertEqual(call("GET", "/api/history")[1]["incidents"][0]["state"], "INCIDENT")
            call("POST", "/api/scenario/stop", {})
            self.assertEqual(call("GET", "/api/history")[1]["incidents"][0]["state"], "DISMISSED")
            # eval and netprobe are persisted, and GET /api/eval keeps its shape
            self.assertEqual(call("POST", "/api/netprobe", {"rtt_ms": 21.5, "network_label": "Wi-Fi"})[0], 200)
            self.assertEqual(call("POST", "/api/netprobe", {"rtt_ms": -1})[0], 400)
            self.assertEqual(call("POST", "/api/eval/run", {"repeat": 1})[0], 200)
            self.assertEqual(store.netprobes()[0]["rtt_ms"], 21.5)
            self.assertEqual(store.last_eval()["repeat"], 1)
            self.assertEqual(call("GET", "/api/eval")[1]["repeat"], 1)
        finally:
            httpd.shutdown()
            httpd.server_close()


# ---------------------------------------------------------------- the real SQL on a real PostgreSQL
def _which(name):
    return shutil.which(name)


@unittest.skipIf(os.environ.get("UJAGA_SKIP_PG") == "1" or not (_which("initdb") and _which("pg_ctl") and _which("psql")),
                 "initdb/pg_ctl/psql not available (or UJAGA_SKIP_PG=1)")
class RealPostgresSqlTests(unittest.TestCase):
    """Runs the exact SQL constants from ujaga.storage.postgres through psql (-v vars, :'name' quoting)."""

    # The socket path must stay under about 107 characters, so the cluster lives in a SHORT temp directory,
    # not under the repo (a deep checkout used to push the path over the limit and skip these tests silently).
    D = None
    SOCK = None
    MIG = os.path.join(h.ROOT, "db", "migrations")

    @classmethod
    def setUpClass(cls):
        import tempfile
        cls.started = False
        cls.D = tempfile.mkdtemp(prefix="ujpg")
        cls.SOCK = os.path.join(cls.D, "s")
        os.makedirs(cls.SOCK)
        if len(os.path.join(cls.SOCK, ".s.PGSQL.5432")) > 100:
            shutil.rmtree(cls.D, ignore_errors=True)
            raise unittest.SkipTest("temp directory path too long for a PostgreSQL socket; set TMPDIR to a short path")
        r = subprocess.run(["initdb", "-D", os.path.join(cls.D, "data"), "-A", "trust", "-U", "test"],
                           capture_output=True, text=True)
        if r.returncode:
            shutil.rmtree(cls.D, ignore_errors=True)
            raise unittest.SkipTest("initdb failed: " + r.stderr[-200:])
        with open(os.path.join(cls.D, "data", "postgresql.conf"), "a") as fh:
            fh.write("listen_addresses = ''\nunix_socket_directories = '%s'\nfsync = off\n" % cls.SOCK)
        r = subprocess.run(["pg_ctl", "-D", os.path.join(cls.D, "data"), "-l", os.path.join(cls.D, "server.log"),
                            "-w", "start"], capture_output=True, text=True)
        if r.returncode:
            log = ""
            try:
                with open(os.path.join(cls.D, "server.log")) as fh:
                    log = fh.read()[-300:]
            except OSError:
                pass
            shutil.rmtree(cls.D, ignore_errors=True)
            # A real start failure is a test failure, not a quiet skip: it means the database tests did not run.
            raise AssertionError("pg_ctl start failed although initdb, pg_ctl and psql exist: %s %s"
                                 % ((r.stderr or r.stdout)[-200:], log))
        cls.started = True
        for f in ("001_init.up.sql", "002_hold_dispatch.up.sql"):
            cls.file(f)

    @classmethod
    def tearDownClass(cls):
        try:
            if cls.started:
                subprocess.run(["pg_ctl", "-D", os.path.join(cls.D, "data"), "-m", "fast", "stop"],
                               capture_output=True)
        finally:
            shutil.rmtree(cls.D, ignore_errors=True)

    # -- psql helpers
    @classmethod
    def psql(cls, script, variables=None, check=True):
        args = ["psql", "-X", "-q", "-At", "-h", cls.SOCK, "-U", "test", "-d", "postgres", "-v", "ON_ERROR_STOP=1"]
        for k, v in (variables or {}).items():
            args += ["-v", "%s=%s" % (k, v)]
        r = subprocess.run(args, input=script, capture_output=True, text=True)
        if check and r.returncode:
            raise AssertionError("psql failed: %s\n--- script ---\n%s" % (r.stderr, script[:600]))
        return r

    @classmethod
    def file(cls, name):
        with open(os.path.join(cls.MIG, name)) as fh:
            return cls.psql(fh.read())

    @classmethod
    def run_sql(cls, sql, params, check=True):
        """Run one psycopg-style statement via psql variables. Strings are quoted with :'name'."""
        variables = {}

        def repl(m):
            v = params[m.group(1)]
            if v is None:
                variables[m.group(1)] = "NULL"
                return ":" + m.group(1)
            if isinstance(v, bool):
                variables[m.group(1)] = "true" if v else "false"
                return ":" + m.group(1)
            if isinstance(v, (int, float)):
                variables[m.group(1)] = repr(v)
                return ":" + m.group(1)
            variables[m.group(1)] = v
            return ":'%s'" % m.group(1)
        script = re.sub(r"%\((\w+)\)s", repl, sql)
        return cls.psql(script, variables, check)

    @classmethod
    def select(cls, sql, params=None):
        wrapped = "SELECT coalesce(json_agg(t), '[]'::json) FROM (\n%s\n) t" % sql
        return json.loads(cls.run_sql(wrapped, params or {}).stdout)

    @classmethod
    def scalar(cls, query):
        return cls.psql(query).stdout.strip()

    def setUp(self):
        self.psql("TRUNCATE incidents, eval_runs, netprobes RESTART IDENTITY CASCADE")

    def replay_ops(self, ops):
        for sql, params in ops:
            self.run_sql(sql, params)

    def recorded_run(self, *actions, before=None, hold=False):
        st, log = fake_store()
        eng = Engine(h.cfg(), store=st)
        if hold:
            eng._compute_diversion = lambda zone, q: {"proposed": None, "approved": False, "blocked_edges": [],
                                                      "rejected": [{"route": "east", "reason": "test"}]}
        eng.ingest({"type": "frame_ref", "ts": 0, "camera_id": "cam-1", "uri": "/evidence/s2.jpg"})
        h.replay("S2_stalled_vehicle", engine=eng)
        operate(eng, *actions)
        st.flush()
        st.close()
        return log

    # -- tests
    def test_migrations_both_directions(self):
        cols = self.scalar("select count(*) from information_schema.tables where table_schema='public'")
        self.assertEqual(cols, "7")
        # 002 down restores the old rule: dispatch needs an approval
        self.file("002_hold_dispatch.down.sql")
        try:
            r = self.psql("INSERT INTO incidents (id,site_id,label,source,state,urgency,score,factors,zone,loc_x,loc_y,"
                          "brief,confirmed_at,dispatched_at) VALUES ('H','site-demo-01','SYNTHETIC','sim','INCIDENT',"
                          "'low',0.1,'{}','z',1,1,'b',now(),now())", check=False)
            self.assertIn("dispatch_needs_approve", r.stderr)
        finally:
            self.file("002_hold_dispatch.up.sql")
        # with 002 the hold path is legal; its down migration backfills so the old rule can come back
        self.psql("INSERT INTO incidents (id,site_id,label,source,state,urgency,score,factors,zone,loc_x,loc_y,brief,"
                  "confirmed_at,dispatched_at) VALUES ('H','site-demo-01','SYNTHETIC','sim','INCIDENT','low',0.1,'{}',"
                  "'z',1,1,'b',now(),now())")
        self.file("002_hold_dispatch.down.sql")
        self.assertEqual(self.scalar("select (approved_at is not null) from incidents where id='H'"), "t")
        self.file("002_hold_dispatch.up.sql")

    def test_s2_run_with_all_operator_steps(self):
        ops = self.recorded_run("confirm", "approve_diversion", "dispatch_marshals", "clear")
        self.replay_ops(ops)
        rows = self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 20})
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["state"], r["label"], r["source"], r["scenario_id"], r["urgency"]),
                         ("CLEARED", "SYNTHETIC", "sim", "S2_stalled_vehicle", "high"))
        for k in ("confirmed_at", "approved_at", "dispatched_at", "closed_at"):
            self.assertIsNotNone(r[k], k)
        self.assertLessEqual(r["opened_at"], r["confirmed_at"])
        self.assertLessEqual(r["confirmed_at"], r["approved_at"])
        self.assertLessEqual(r["approved_at"], r["dispatched_at"])
        self.assertLessEqual(r["dispatched_at"], r["closed_at"])
        self.assertIsInstance(r["factors"], dict)
        evs = self.select(postgres.SELECT_EVENTS, {"incident_id": r["id"]})
        self.assertGreaterEqual(len(evs), 8)
        self.assertEqual([e["id"] for e in evs], sorted(e["id"] for e in evs))
        self.assertEqual([e["actor"] for e in evs if e["kind"] == "operator"], ["operator"] * 4)
        self.assertEqual(self.scalar("select count(*) from evidence where incident_id='%s' and kind='snapshot' "
                                     "and uri='/evidence/s2.jpg'" % r["id"]), "1")
        self.assertEqual(self.scalar("select count(*) from incident_events where t_sec is null"), "0")
        self.assertEqual(self.select(postgres.SELECT_INCIDENT_EXISTS, {"incident_id": r["id"]}), [{"found": 1}])
        self.assertEqual(self.select(postgres.SELECT_INCIDENT_EXISTS, {"incident_id": "nope"}), [])

    def test_update_by_state_transition(self):
        ops = self.recorded_run()
        self.replay_ops(ops)
        iid = self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 1})[0]["id"]
        base_params = [p for s, p in ops if s == postgres.UPDATE_INCIDENT][-1]
        base_params = dict(base_params, id=iid)

        def step(**kw):
            self.run_sql(postgres.UPDATE_INCIDENT, dict(base_params, **kw))
            return self.select("SELECT state, confirmed_at, approved_at, dispatched_at, closed_at FROM incidents "
                               "WHERE id = %(id)s", {"id": iid})[0]
        r = step(state="INCIDENT", confirmed=False, approved=False, dispatched=False)
        self.assertEqual((r["state"], r["confirmed_at"], r["closed_at"]), ("INCIDENT", None, None))
        r = step(state="INCIDENT", confirmed=True, approved=False, dispatched=False)
        stamp = r["confirmed_at"]
        self.assertIsNotNone(stamp)
        r = step(state="RESPONSE", confirmed=True, approved=True, dispatched=False)
        self.assertEqual((r["state"], r["confirmed_at"]), ("RESPONSE", stamp))        # first stamp is kept
        self.assertIsNotNone(r["approved_at"])
        r = step(state="RESPONSE", confirmed=True, approved=True, dispatched=True)
        self.assertIsNotNone(r["dispatched_at"])
        r = step(state="CLEARED", confirmed=True, approved=True, dispatched=True)
        self.assertEqual(r["state"], "CLEARED")
        self.assertIsNotNone(r["closed_at"])

    def test_hold_and_marshal_path_is_accepted(self):
        self.replay_ops(self.recorded_run("confirm", "dispatch_marshals", "clear", hold=True))
        r = self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 1})[0]
        self.assertEqual(r["state"], "CLEARED")
        self.assertIsNone(r["approved_at"])
        self.assertIsNotNone(r["dispatched_at"])

    def test_dismiss_and_run_ended_cleanup(self):
        self.replay_ops(self.recorded_run("dismiss"))
        self.assertEqual(self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 1})[0]["state"],
                         "DISMISSED")
        self.psql("TRUNCATE incidents CASCADE")
        ops = self.recorded_run()                       # left open
        self.replay_ops(ops)
        self.assertEqual(self.scalar("select count(*) from incidents where state='INCIDENT'"), "1")
        self.run_sql(postgres.CLOSE_OPEN_INCIDENTS, {"site_id": "site-demo-01"})
        self.assertEqual(self.scalar("select state from incidents"), "DISMISSED")
        self.assertEqual(self.scalar("select (closed_at is not null) from incidents"), "t")
        self.assertEqual(self.scalar("select count(*) from incident_events where text like 'Run ended%'"), "1")
        # the one-live-incident slot is free again
        self.run_sql(postgres.INSERT_INCIDENT, dict(next(p for s, p in ops if s == postgres.INSERT_INCIDENT), id="again"))
        self.assertEqual(self.scalar("select count(*) from incidents where state='INCIDENT'"), "1")

    def test_history_is_newest_first_and_limited(self):
        ins = next(p for s, p in self.recorded_run() if s == postgres.INSERT_INCIDENT)
        self.psql("TRUNCATE incidents CASCADE")
        for i in range(3):
            self.run_sql(postgres.INSERT_INCIDENT, dict(ins, id="I%d" % i))
            self.run_sql(postgres.CLOSE_OPEN_INCIDENTS, {"site_id": "site-demo-01"})
            time.sleep(0.01)
        rows = self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 2})
        self.assertEqual([r["id"] for r in rows], ["I2", "I1"])

    def test_eval_save_and_read_back(self):
        result = evalharness.run(h.cfg(), repeat=2)
        st, log = fake_store()
        st.eval_saved(result)
        st.flush()
        st.close()
        sql, params = [(s, p) for s, p in log if s == postgres.INSERT_EVAL][0]
        self.run_sql(sql, params)
        self.assertEqual(self.scalar("select count(*) from eval_runs"), "1")
        self.assertEqual(self.scalar("select count(*) from eval_results"), str(len(result["scenarios"])))
        run = self.select(postgres.SELECT_LAST_EVAL_RUN)[0]
        self.assertEqual((run["repeat_n"], run["label"]), (2, "SYNTHETIC"))
        res = self.select(postgres.SELECT_EVAL_RESULTS, {"run_id": run["id"]})
        self.assertEqual([r["scenario_id"] for r in res], sorted(s["id"] for s in result["scenarios"]))
        # rebuild through PgStore.last_eval using these real rows
        reads = {postgres.SELECT_LAST_EVAL_RUN: (list(run), [tuple(run.values())]),
                 postgres.SELECT_EVAL_RESULTS: (list(res[0]), [tuple(r.values()) for r in res])}
        st2 = PgStore(SECRET_URL, connect=lambda url: FakeConn([], reads))
        back = st2.last_eval()
        st2.close()
        self.assertEqual(back["repeat"], 2)
        self.assertEqual([s["id"] for s in back["scenarios"]], sorted(s["id"] for s in result["scenarios"]))
        want = {s["id"]: s for s in result["scenarios"]}
        for s in back["scenarios"]:
            self.assertEqual(s["pass"], want[s["id"]]["pass"])
            self.assertEqual(s["advisories"], want[s["id"]]["advisories"])

    def test_netprobe_save(self):
        st, log = fake_store()
        st.netprobe_saved({"rtt_ms": 21.5, "uplink_mbps": 8.2, "downlink_mbps": None, "network_label": "U Mobile 5G"})
        st.netprobe_saved({"rtt_ms": 30, "network_label": None})
        st.flush()
        st.close()
        for sql, params in log:
            if sql == postgres.INSERT_NETPROBE:
                self.run_sql(sql, params)
        rows = self.select("SELECT network_label, rtt_ms, uplink_mbps, downlink_mbps FROM netprobes ORDER BY id")
        self.assertEqual(rows, [{"network_label": "U Mobile 5G", "rtt_ms": 21.5, "uplink_mbps": 8.2, "downlink_mbps": None},
                                {"network_label": "unlabelled", "rtt_ms": 30, "uplink_mbps": None, "downlink_mbps": None}])

    def test_quotes_and_injection_text_are_data(self):
        ins = next(p for s, p in self.recorded_run() if s == postgres.INSERT_INCIDENT)
        self.psql("TRUNCATE incidents CASCADE")
        nasty = "x'); DROP TABLE incidents; -- \\ \" \n second line"
        self.run_sql(postgres.INSERT_INCIDENT, dict(ins, id="Q", brief=nasty))
        self.assertEqual(self.select("SELECT brief FROM incidents WHERE id='Q'")[0]["brief"], nasty)
        self.run_sql(postgres.INSERT_EVENT, {"incident_id": "Q", "t_sec": None, "kind": "system", "actor": "system",
                                             "text": nasty})
        self.assertEqual(self.scalar("select count(*) from incident_events"), "1")

    def test_constraints_reject_illegal_data(self):
        ops = self.recorded_run()
        self.replay_ops(ops)
        ins = next(p for s, p in ops if s == postgres.INSERT_INCIDENT)
        iid = self.select(postgres.SELECT_HISTORY, {"site_id": "site-demo-01", "limit": 1})[0]["id"]
        upd = dict([p for s, p in ops if s == postgres.UPDATE_INCIDENT][-1], id=iid)

        def rejected(sql, params, constraint):
            r = self.run_sql(sql, params, check=False)
            self.assertNotEqual(r.returncode, 0, constraint)
            self.assertIn(constraint, r.stderr)

        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B1"), "one_live_incident_per_site")
        self.run_sql(postgres.CLOSE_OPEN_INCIDENTS, {"site_id": "site-demo-01"})
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B2", label="REALISH"), "incidents_label_check")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B3", source="cctv"), "incidents_source_check")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B4", urgency="urgent"), "incidents_urgency_check")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B5", score=1.5), "incidents_score_check")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B6", state="NORMAL"), "incidents_state_check")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B7", site_id="no-such-site"), "incidents_site_id_fkey")
        rejected(postgres.INSERT_INCIDENT, dict(ins, id="B8", state="CLEARED"), "closed_matches_state")
        # operator order enforced by the schema even if a buggy caller skips a step
        fresh = dict(ins, id="O1")
        self.psql("TRUNCATE incidents CASCADE")
        self.run_sql(postgres.INSERT_INCIDENT, fresh)
        rejected(postgres.UPDATE_INCIDENT, dict(upd, id="O1", state="RESPONSE", confirmed=False, approved=True,
                                                dispatched=False), "approve_needs_confirm")
        rejected(postgres.UPDATE_INCIDENT, dict(upd, id="O1", state="RESPONSE", confirmed=False, approved=False,
                                                dispatched=True), "dispatch_needs_confirm")
        rejected(postgres.UPDATE_INCIDENT, dict(upd, id="O1", state="INCIDENT", score=-0.1, confirmed=False,
                                                approved=False, dispatched=False), "incidents_score_check")
        rejected(postgres.INSERT_EVENT, {"incident_id": "O1", "t_sec": 1.0, "kind": "gossip", "actor": "system",
                                         "text": "x"}, "incident_events_kind_check")
        rejected(postgres.INSERT_EVENT, {"incident_id": "ghost", "t_sec": 1.0, "kind": "system", "actor": "system",
                                         "text": "x"}, "incident_events_incident_id_fkey")
        rejected(postgres.INSERT_EVENT, {"incident_id": "O1", "t_sec": 1_765_000_000.0, "kind": "system",
                                         "actor": "system", "text": "x"}, "numeric field overflow")
        rejected(postgres.INSERT_EVIDENCE, {"incident_id": "O1", "kind": "video", "uri": "/evidence/a",
                                            "sha256": None}, "evidence_kind_check")
        rejected(postgres.INSERT_EVIDENCE, {"incident_id": "O1", "kind": "snapshot", "uri": "/evidence/a",
                                            "sha256": "XYZ"}, "evidence_sha256_check")
        self.run_sql(postgres.INSERT_EVIDENCE, {"incident_id": "O1", "kind": "snapshot", "uri": "/evidence/a",
                                                "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"})
        rejected(postgres.INSERT_NETPROBE, {"network_label": "Wi-Fi", "rtt_ms": -3, "uplink_mbps": None,
                                            "downlink_mbps": None}, "netprobes_rtt_ms_check")
        rejected(postgres.INSERT_NETPROBE, {"network_label": "Wi-Fi", "rtt_ms": 3, "uplink_mbps": -1,
                                            "downlink_mbps": None}, "netprobes_uplink_mbps_check")
        bad_eval = {"repeat_n": 0, "label": "SYNTHETIC", "totals": "{}", "results": "[]"}
        rejected(postgres.INSERT_EVAL, bad_eval, "eval_runs_repeat_n_check")
        self.assertEqual(self.scalar("select count(*) from eval_runs"), "0")   # failed statement left nothing behind
        bad_row = dict(bad_eval, repeat_n=1, results=json.dumps([{
            "scenario_id": "S", "runs": 0, "advisories": 0, "expected_advisory": True, "latency_min_s": None,
            "latency_mean_s": None, "latency_max_s": None, "false_advisories": 0, "unverified_runs": 0,
            "passed": True}]))
        rejected(postgres.INSERT_EVAL, bad_row, "eval_results_runs_check")
        self.assertEqual(self.scalar("select count(*) from eval_runs"), "0")   # run row rolled back with its results


if __name__ == "__main__":
    unittest.main()
