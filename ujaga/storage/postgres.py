"""PostgreSQL store (psycopg 3, imported lazily). Optional: the app runs without it.

Design
- Writes are fire-and-forget: the engine thread only puts (sql, params) on a bounded queue.
  A full queue drops the write and warns (rate limited). A slow database never slows detection.
- One worker thread owns the write connection. It reconnects after failures (at most every
  RECONNECT_S seconds) and drops writes while the database is down.
- Reads (history) use a second connection. If the database cannot answer, they fall back to the
  in-process mirror (this class extends MemoryStore), so the endpoints always respond.
- All SQL below is constant text with %(name)s placeholders. Values are never formatted into
  SQL. The same text is exercised on a real PostgreSQL by tests/test_storage.py (via psql).
Schema: db/migrations/001_init.up.sql and 002_hold_dispatch.up.sql.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time

from .base import SITE_ID, LABELS, StoreUnavailable, event_t_sec, incident_fields, jsonable, scrub
from .memory import MemoryStore

log = logging.getLogger("ujaga.storage")

QUEUE_MAX = 1000
RECONNECT_S = 5.0
READ_RETRY_S = 10.0
WARN_EVERY_S = 30.0

# ------------------------------------------------------------------ SQL (constants only)
INSERT_INCIDENT = """
INSERT INTO incidents (id, site_id, scenario_id, label, source, state, urgency, score, factors, zone,
                       loc_x, loc_y, brief, diversion, telemetry)
VALUES (%(id)s, %(site_id)s, %(scenario_id)s, %(label)s, %(source)s, %(state)s, %(urgency)s, %(score)s,
        %(factors)s::text::jsonb, %(zone)s, %(loc_x)s, %(loc_y)s, %(brief)s,
        %(diversion)s::text::jsonb, %(telemetry)s::text::jsonb)
"""

# Timestamps follow the operator actions and are set once (COALESCE keeps the first value).
UPDATE_INCIDENT = """
UPDATE incidents SET
    state         = %(state)s::text,
    urgency       = %(urgency)s,
    score         = %(score)s,
    factors       = %(factors)s::text::jsonb,
    zone          = %(zone)s,
    loc_x         = %(loc_x)s,
    loc_y         = %(loc_y)s,
    brief         = %(brief)s,
    diversion     = %(diversion)s::text::jsonb,
    telemetry     = %(telemetry)s::text::jsonb,
    confirmed_at  = COALESCE(confirmed_at,  CASE WHEN %(confirmed)s::boolean  THEN now() END),
    approved_at   = COALESCE(approved_at,   CASE WHEN %(approved)s::boolean   THEN now() END),
    dispatched_at = COALESCE(dispatched_at, CASE WHEN %(dispatched)s::boolean THEN now() END),
    closed_at     = COALESCE(closed_at, CASE WHEN %(state)s::text IN ('CLEARED', 'DISMISSED') THEN now() END)
WHERE id = %(id)s
"""

INSERT_SITE = """
INSERT INTO sites (id, name) VALUES (%(id)s, %(name)s) ON CONFLICT (id) DO NOTHING
"""

# Runs that ended (engine reset, server restart) with an incident still open: close them so the
# one-live-incident-per-site index never blocks the next run. Recorded as a system event.
CLOSE_OPEN_INCIDENTS = """
WITH closed AS (
    UPDATE incidents SET state = 'DISMISSED', closed_at = now()
    WHERE site_id = %(site_id)s AND state IN ('INCIDENT', 'RESPONSE')
    RETURNING id
)
INSERT INTO incident_events (incident_id, kind, actor, text)
SELECT id, 'system', 'system', 'Run ended before the incident was closed' FROM closed
"""

INSERT_EVENT = """
INSERT INTO incident_events (incident_id, t_sec, kind, actor, text)
VALUES (%(incident_id)s, %(t_sec)s, %(kind)s, %(actor)s, %(text)s)
"""

INSERT_EVIDENCE = """
INSERT INTO evidence (incident_id, kind, uri, sha256)
VALUES (%(incident_id)s, %(kind)s, %(uri)s, %(sha256)s)
"""

# One statement, so a run and its per-scenario rows are written atomically.
INSERT_EVAL = """
WITH run AS (
    INSERT INTO eval_runs (repeat_n, label, totals)
    VALUES (%(repeat_n)s, %(label)s, %(totals)s::text::jsonb)
    RETURNING id
)
INSERT INTO eval_results (run_id, scenario_id, runs, advisories, expected_advisory, latency_min_s,
                          latency_mean_s, latency_max_s, false_advisories, unverified_runs, passed)
SELECT run.id, r.scenario_id, r.runs, r.advisories, r.expected_advisory, r.latency_min_s,
       r.latency_mean_s, r.latency_max_s, r.false_advisories, r.unverified_runs, r.passed
FROM run, jsonb_to_recordset(%(results)s::text::jsonb) AS r(
    scenario_id text, runs integer, advisories integer, expected_advisory boolean,
    latency_min_s numeric, latency_mean_s numeric, latency_max_s numeric,
    false_advisories integer, unverified_runs integer, passed boolean)
"""

INSERT_NETPROBE = """
INSERT INTO netprobes (network_label, rtt_ms, uplink_mbps, downlink_mbps)
VALUES (%(network_label)s, %(rtt_ms)s, %(uplink_mbps)s, %(downlink_mbps)s)
"""

SELECT_HISTORY = """
SELECT id, scenario_id, label, source, state, urgency, score, zone, loc_x, loc_y, factors, brief,
       opened_at, confirmed_at, approved_at, dispatched_at, closed_at
FROM incidents
WHERE site_id = %(site_id)s
ORDER BY opened_at DESC, id DESC
LIMIT %(limit)s
"""

SELECT_EVENTS = """
SELECT id, t_sec, at, kind, actor, text
FROM incident_events
WHERE incident_id = %(incident_id)s
ORDER BY id
"""

SELECT_INCIDENT_EXISTS = "SELECT 1 AS found FROM incidents WHERE id = %(incident_id)s"

SELECT_LAST_EVAL_RUN = "SELECT id, created_at, repeat_n, label, totals FROM eval_runs ORDER BY id DESC LIMIT 1"

SELECT_EVAL_RESULTS = """
SELECT scenario_id, runs, advisories, expected_advisory, latency_min_s, latency_mean_s, latency_max_s,
       false_advisories, unverified_runs, passed
FROM eval_results
WHERE run_id = %(run_id)s
ORDER BY scenario_id
"""

_STOP = object()


def _default_connect(url):
    try:
        import psycopg  # lazy: the demo must run without it
    except ImportError:
        raise StoreUnavailable('the psycopg driver is not installed (pip install "psycopg[binary]")')
    return psycopg.connect(url, autocommit=True, connect_timeout=3)


class PgStore(MemoryStore):
    kind = "postgres"

    def __init__(self, url, site_id=SITE_ID, connect=None, queue_max=QUEUE_MAX):
        super().__init__(site_id=site_id)
        self._url = url
        self._connect = connect or _default_connect
        self._wconn = self._connect(url)       # fails fast here so open_store can fall back
        self._rconn = None
        self._rlock = threading.Lock()
        self._read_retry_at = 0.0
        self._q = queue.Queue(maxsize=queue_max)
        self._closed = False
        self._last_warn = {}
        self._reconnect_at = 0.0
        self.dropped = 0
        self._thread = threading.Thread(target=self._worker, daemon=True, name="ujaga-pgwriter")
        self._thread.start()
        self._put(CLOSE_OPEN_INCIDENTS, {"site_id": self.site_id})   # clean up after a crashed run

    # ------------------------------------------------------------ plumbing
    def _warn(self, key, msg, *args):
        now = time.monotonic()
        if now - self._last_warn.get(key, -1e9) >= WARN_EVERY_S:
            self._last_warn[key] = now
            log.warning(msg, *args)

    def _put(self, sql, params):
        if self._closed:
            return
        try:
            self._q.put_nowait((sql, params))
        except queue.Full:
            self.dropped += 1
            self._warn("full", "storage queue full; dropping database writes (%d dropped so far)", self.dropped)

    def _worker(self):
        while True:
            item = self._q.get()
            try:
                if item is _STOP:
                    return
                if isinstance(item, threading.Event):
                    item.set()
                    continue
                self._execute(*item)
            finally:
                self._q.task_done()

    def _execute(self, sql, params):
        if self._wconn is None or getattr(self._wconn, "closed", False):
            now = time.monotonic()
            if now < self._reconnect_at:
                self.dropped += 1
                return
            self._reconnect_at = now + RECONNECT_S
            try:
                self._wconn = self._connect(self._url)
            except Exception as e:  # noqa: BLE001
                self._wconn = None
                self.dropped += 1
                self._warn("conn", "database unreachable, writes dropped until it returns: %s",
                           scrub(e, self._url))
                return
        try:
            self._wconn.execute(sql, params)
        except Exception as e:  # noqa: BLE001 - a bad row or a dead link must not stop the worker
            self.dropped += 1
            self._warn("exec", "database write failed (%s): %s", type(e).__name__, scrub(e, self._url))
            if getattr(self._wconn, "closed", False) or getattr(self._wconn, "broken", False):
                self._wconn = None

    def _query(self, sql, params):
        with self._rlock:
            if time.monotonic() < self._read_retry_at:
                raise StoreUnavailable("database read retry backoff")
            try:
                if self._rconn is None or getattr(self._rconn, "closed", False):
                    self._rconn = self._connect(self._url)
                cur = self._rconn.execute(sql, params)
                cols = [d.name for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
            except Exception as e:  # noqa: BLE001
                self._rconn = None
                self._read_retry_at = time.monotonic() + READ_RETRY_S
                self._warn("read", "database read failed, serving in-memory data: %s", scrub(e, self._url))
                raise StoreUnavailable("database read failed")

    def flush(self, timeout=5.0):
        ev = threading.Event()
        try:
            self._q.put(ev, timeout=timeout)
        except queue.Full:
            return False
        return ev.wait(timeout)

    def close(self, timeout=2.0):
        if self._closed:
            return
        self.flush(timeout)
        self._closed = True
        try:
            self._q.put(_STOP, timeout=0.2)
        except queue.Full:
            pass
        self._thread.join(timeout)
        for c in (self._wconn, self._rconn):
            try:
                if c is not None:
                    c.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ writes (mirror first, then queue)
    def incident_opened(self, incident, label, source, scenario_id):
        row = super().incident_opened(incident, label, source, scenario_id)
        f = incident_fields(incident)
        params = {"id": row["id"], "site_id": self.site_id, "scenario_id": scenario_id,
                  "label": row["label"], "source": row["source"]}
        for k in ("state", "urgency", "score", "factors", "zone", "loc_x", "loc_y", "brief", "diversion",
                  "telemetry"):
            params[k] = f[k]
        self._put(INSERT_INCIDENT, params)
        return row

    def incident_updated(self, incident):
        row = super().incident_updated(incident)
        if row is None:
            return None
        f = incident_fields(incident)
        params = {"id": row["id"]}
        for k in ("state", "urgency", "score", "factors", "zone", "loc_x", "loc_y", "brief", "diversion",
                  "telemetry", "confirmed", "approved", "dispatched"):
            params[k] = f[k]
        self._put(UPDATE_INCIDENT, params)
        return row

    def event_appended(self, incident_id, kind, text, t_sec, actor="system"):
        ev = super().event_appended(incident_id, kind, text, t_sec, actor)
        if ev is not None:
            self._put(INSERT_EVENT, {"incident_id": ev["incident_id"], "t_sec": event_t_sec(t_sec),
                                     "kind": kind, "actor": actor, "text": text})
        return ev

    def evidence_added(self, incident_id, kind, uri, sha256=None):
        sha256 = super().evidence_added(incident_id, kind, uri, sha256)
        sid = self.resolve(incident_id)
        if sid is not None:
            self._put(INSERT_EVIDENCE, {"incident_id": sid, "kind": kind, "uri": uri, "sha256": sha256})
        return sha256

    def eval_saved(self, result):
        super().eval_saved(result)
        rows = []
        for s in result.get("scenarios", []):
            lat = s.get("detection_latency_s") or {}
            rows.append({"scenario_id": s["id"], "runs": s["runs"], "advisories": s["advisories"],
                         "expected_advisory": bool(s["expected_advisory"]), "latency_min_s": lat.get("min"),
                         "latency_mean_s": lat.get("mean"), "latency_max_s": lat.get("max"),
                         "false_advisories": s.get("false_advisories", 0),
                         "unverified_runs": s.get("unverified_runs", 0), "passed": bool(s["pass"])})
        label = result.get("label")
        self._put(INSERT_EVAL, {"repeat_n": result["repeat"], "label": label if label in LABELS else "SYNTHETIC",
                                "totals": json.dumps(result.get("totals") or {}, separators=(",", ":")),
                                "results": json.dumps(rows, separators=(",", ":"))})

    def netprobe_saved(self, probe):
        super().netprobe_saved(probe)
        label = (probe.get("network_label") or "unlabelled")
        self._put(INSERT_NETPROBE, {"network_label": str(label)[:60], "rtt_ms": probe["rtt_ms"],
                                    "uplink_mbps": probe.get("uplink_mbps"),
                                    "downlink_mbps": probe.get("downlink_mbps")})

    def set_site(self, site_id, name=None):
        """incidents.site_id references sites(id), and only site-demo-01 is seeded: add the row first."""
        super().set_site(site_id, name)
        self._put(INSERT_SITE, {"id": site_id, "name": str(name or site_id)[:200]})

    def run_ended(self):
        super().run_ended()
        self._put(CLOSE_OPEN_INCIDENTS, {"site_id": self.site_id})

    # ------------------------------------------------------------ reads (database, else mirror)
    def recent_incidents(self, limit=20):
        limit = max(1, min(int(limit), 200))
        try:
            rows = self._query(SELECT_HISTORY, {"site_id": self.site_id, "limit": limit})
        except StoreUnavailable:
            return super().recent_incidents(limit)
        return [{k: jsonable(v) for k, v in r.items()} for r in rows]

    def incident_events(self, incident_id):
        sid = self.resolve(incident_id) or incident_id
        try:
            rows = self._query(SELECT_EVENTS, {"incident_id": sid})
            if not rows and not self._query(SELECT_INCIDENT_EXISTS, {"incident_id": sid}):
                return None
        except StoreUnavailable:
            return super().incident_events(incident_id)
        return [{k: jsonable(v) for k, v in r.items()} for r in rows]

    def last_eval(self):
        mem = super().last_eval()
        if mem is not None:
            return mem
        try:
            runs = self._query(SELECT_LAST_EVAL_RUN, {})
            if not runs:
                return None
            run = runs[0]
            res = self._query(SELECT_EVAL_RESULTS, {"run_id": run["id"]})
        except StoreUnavailable:
            return None
        return {"repeat": run["repeat_n"], "label": run["label"], "saved_at": jsonable(run["created_at"]),
                "scenarios": [{"id": r["scenario_id"], "runs": r["runs"], "advisories": r["advisories"],
                               "expected_advisory": r["expected_advisory"],
                               "detection_latency_s": {"min": jsonable(r["latency_min_s"]),
                                                       "mean": jsonable(r["latency_mean_s"]),
                                                       "max": jsonable(r["latency_max_s"])},
                               "false_advisories": r["false_advisories"],
                               "unverified_runs": r["unverified_runs"], "pass": r["passed"]} for r in res],
                "totals": run["totals"]}
