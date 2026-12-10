"""HTTP server (stdlib only): REST, SSE, static files, scenario replay thread."""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

from . import alerts as alerts_mod
from . import config as config_mod
from . import evalharness, simulator, videojobs
from .engine import NET_EXTRA_KEYS, Engine
from .storage import MemoryStore

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = 8 * 1024 * 1024        # /api/netprobe/upload cap (addendum v1.1 section 7)
MAX_UPLOAD_DRAIN_BYTES = 64 * 1024 * 1024  # bodies above the cap are read and discarded up to this size
STREAM_HZ = 5.0
HEARTBEAT_S = 15.0
_SSE_SLOTS = threading.BoundedSemaphore(16)  # each stream re-evaluates the engine 5x per second

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("image/svg+xml", ".svg")

FALLBACK_HTML = ("<!doctype html><meta charset=utf-8><title>U-Jaga!</title>"
                 "<h1>U-Jaga! API is running</h1><p>The web console files were not found in web/. "
                 "The API is available under /api/ (see README.md).</p>")


class ReplayRunner:
    """Replays a scenario into the engine on a background thread (speed x real time)."""

    def __init__(self, engine, cfg):
        self.engine = engine
        self.cfg = cfg
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def running(self):
        t = self._thread
        return bool(t and t.is_alive())

    def start(self, scenario, speed=1.0, seed=1, jitter=False):
        self.stop()
        with self._lock:
            self.engine.reset()
            gt = scenario.get("ground_truth", {}).get("incident_start_s")
            if jitter:
                # arms_live reports times from the TRUE (jittered) stall start, not the nominal one
                true_start = simulator.run_meta(scenario, seed=seed, jitter=True).get("incident_start_s")
                gt = true_start if true_start is not None else gt
            self.engine.set_scenario({"id": scenario["id"], "title": scenario["title"],
                                      "duration_s": scenario["duration_s"], "speed": speed}, gt)
            self._stop = threading.Event()
            timed = simulator.generate_timed(scenario, seed=seed, jitter=jitter)
            self._thread = threading.Thread(target=self._run, args=(timed, speed, self._stop, self.engine),
                                            daemon=True, name="ujaga-replay")
            self._thread.start()

    def stop(self):
        with self._lock:
            t, stop = self._thread, self._stop
            stop.set()
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None

    @staticmethod
    def _run(timed, speed, stop, engine):
        t0 = time.monotonic()
        batch, key = [], None
        try:
            for arrival, ev in timed:
                k = round(arrival)
                if key is not None and k != key:
                    if stop.is_set():
                        return
                    wait = (batch_arrival / speed) - (time.monotonic() - t0)
                    if wait > 0 and stop.wait(wait):
                        return
                    engine.ingest_batch(batch)
                    batch = []
                if not batch:
                    batch_arrival = arrival
                key = k
                batch.append(ev)
            if batch and not stop.is_set():
                wait = (batch_arrival / speed) - (time.monotonic() - t0)
                if wait > 0 and stop.wait(wait):
                    return
                engine.ingest_batch(batch)
        finally:
            if not stop.is_set():
                engine.set_running(False)


class App:
    def __init__(self, cfg, web_dir, evidence_dir, store=None):
        self.cfg = cfg
        self.store = store if store is not None else MemoryStore()
        self.engine = Engine(cfg, store=self.store)
        self.runner = ReplayRunner(self.engine, cfg)
        self.web_dir = os.path.abspath(web_dir)
        self.evidence_dir = os.path.abspath(evidence_dir)
        self.store.evidence_dir = self.evidence_dir
        self.last_eval = None
        self.eval_lock = threading.Lock()
        self.shutdown_flag = threading.Event()
        self.video = None  # videojobs.VideoManager, attached by UJagaServer once the bind address is known
        self.alerts = None  # alerts.AlertRouter: set by run.py, or created on first /api/beacon call
        self._alerts_lock = threading.Lock()
        self.default_site_id = cfg.site_id
        self.active_site_id = cfg.site_id
        self._site_lock = threading.Lock()
        self.scenario_summaries = [
            {"id": s["id"], "stage": s.get("stage"), "title": s["title"], "duration_s": s["duration_s"],
             "demonstrates": s.get("demonstrates", ""), **({"heldout": True} if s.get("heldout") else {}),
             "site_id": cfg.site_of(s) if s.get("site_id") else cfg.site_id,
             "site_short": cfg.sites[cfg.site_of(s) if s.get("site_id") else cfg.site_id].get("short"),
             "group": s.get("group") or ("heldout" if s.get("heldout") else "regression")}
            for s in cfg.all_scenarios]

    def switch_site(self, site_id):
        """Make `site_id` the active site: stop any replay, give the engine that site's Config and a fresh run.
        Returns True when the site changed. The Engine object, store, SSE streams and beacon stay as they are."""
        with self._site_lock:
            if site_id == self.active_site_id:
                return False
            site_cfg = self.cfg.for_site(site_id)       # ValueError for an unknown id, before anything is stopped
            self.runner.stop()
            self.engine.set_site(site_cfg)
            self.active_site_id = site_id
            return True

    def reset_run(self):
        """Same effect as POST /api/scenario/stop, plus back to the default site when another one is active.
        Real footage and live ingest use the default site's single calibration (routes do not apply)."""
        self.runner.stop()
        if self.active_site_id != self.default_site_id:
            self.switch_site(self.default_site_id)
        else:
            self.engine.reset()

    def sites_info(self):
        counts = {}
        for sc in self.cfg.all_scenarios:
            counts[self.cfg.site_of(sc)] = counts.get(self.cfg.site_of(sc), 0) + 1
        out = []
        for sid, meta in self.cfg.sites.items():
            zones = meta["site"].get("zones", {})
            out.append({"id": sid, "name": meta.get("name"), "short": meta.get("short"), "kind": meta.get("kind"),
                        "scenario_count": counts.get(sid, 0),
                        "critical_access": bool(zones.get("access_zone", {}).get("critical_access"))})
        return {"default": self.default_site_id, "active": self.active_site_id, "sites": out}

    def get_alerts(self):
        with self._alerts_lock:
            if self.alerts is None:
                try:
                    self.alerts = alerts_mod.AlertRouter(self.engine.snapshot, alerts_mod.load_policy())
                except (OSError, ValueError):
                    return None
            return self.alerts


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "U-Jaga/1.0"
        quiet = True
        timeout = 30  # per-recv socket timeout: a stalled client cannot hold a thread forever
        _no_cors = False  # set by /api/video/* (except capabilities): uploaded footage must not be readable cross-site

        def log_message(self, fmt, *args):
            if not self.quiet:
                super().log_message(fmt, *args)

        # ---------- helpers
        def _cors(self):
            if not self._no_cors:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")

        def _guard_request(self, method):
            """Refuse DNS-rebinding and cross-site POSTs (found in the security review).

            Host must be an IP address, localhost, a .local name, or the service's own public name on
            Render (RENDER_EXTERNAL_HOSTNAME, set by Render itself). A POST that carries an Origin
            must come from the same host:port that served the page. Scripts and the vision client send
            no Origin, so they are unaffected."""
            host = urlsplit("//" + (self.headers.get("Host") or "")).hostname or ""
            public = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip().lower()
            ok = host == "localhost" or host.endswith(".local") or (public != "" and host == public)
            if not ok:
                try:
                    ipaddress.ip_address(host)
                    ok = True
                except ValueError:
                    ok = False
            if not ok:
                raise ApiError(421, "use the server's IP address or localhost in the URL")
            if method == "POST":
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
                    raise ApiError(403, "cross-origin POST refused")

        def _send_json(self, status, obj):
            body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_bytes(self, status, ctype, data):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _error(self, status, message):
            self._send_json(status, {"ok": False, "error": message})

        def _read_body(self, limit):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad Content-Length")
            if n < 0:
                raise ApiError(400, "bad Content-Length")
            if n > limit:
                raise ApiError(413, "body too large")
            return self.rfile.read(n) if n else b""

        def _json_body(self, required=False):
            raw = self._read_body(MAX_JSON_BYTES)
            if not raw.strip():
                if required:
                    raise ApiError(400, "JSON body required")
                return {}
            try:
                return json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                raise ApiError(400, "invalid JSON body")

        # ---------- verbs
        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self._dispatch("GET")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def _dispatch(self, method):
            path = urlparse(self.path).path
            self._no_cors = False
            try:
                if path.startswith("/api/"):
                    self._guard_request(method)
                    self._api(method, path)
                elif method == "GET":
                    self._static(path)
                else:
                    raise ApiError(405, "method not allowed")
            except ApiError as e:
                try:
                    self._error(e.status, e.message)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client left (for example mid-upload); nothing to tell it
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa: BLE001 - never crash the server thread
                try:
                    sys.stderr.write("[ujaga] internal error on %s %s: %r\n" % (method, path, e))
                    self._error(500, "internal error")
                except Exception:
                    pass

        # ---------- API
        def _api(self, method, path):
            eng = app.engine
            if path == "/api/video" or path.startswith("/api/video/"):
                try:
                    return videojobs.route(app.video, self, method, path)
                except videojobs.VideoError as e:
                    raise ApiError(e.status, e.message)
            if path == "/api/sites" and method == "GET":
                return self._send_json(200, app.sites_info())
            if path == "/api/site" and method == "GET":
                q = parse_qs(urlparse(self.path).query)
                want = (q.get("site_id") or [None])[0] or app.active_site_id
                meta = app.cfg.sites.get(want)
                if meta is None:
                    raise ApiError(404, "unknown site %r" % want)
                return self._send_json(200, {"site": meta["site"], "config": app.cfg.config, "site_id": want,
                                             "short": meta.get("short"), "kind": meta.get("kind"),
                                             "active": want == app.active_site_id})
            if path == "/api/scenarios" and method == "GET":
                return self._send_json(200, app.scenario_summaries)
            if path == "/api/state" and method == "GET":
                return self._send_json(200, eng.snapshot())
            if path == "/api/stream" and method == "GET":
                return self._stream()
            if path == "/api/scenario/start" and method == "POST":
                return self._scenario_start()
            if path == "/api/scenario/stop" and method == "POST":
                self._json_body()
                app.runner.stop()
                eng.reset()      # the active site stays; the next scenario of another site switches it
                return self._send_json(200, {"ok": True})
            if path == "/api/ingest" and method == "POST":
                return self._ingest()
            m = re.fullmatch(r"/api/incident/([^/]+)/action", path)
            if m and method == "POST":
                body = self._json_body(required=True)
                action = body.get("action") if isinstance(body, dict) else None
                if not isinstance(action, str):
                    raise ApiError(400, "body must be {\"action\": ...}")
                reason = body.get("reason")
                if reason is not None and not isinstance(reason, str):
                    raise ApiError(400, "reason must be a string")
                res = eng.action(m.group(1), action, reason)
                if res["ok"]:
                    return self._send_json(200, res)
                return self._send_json(res.get("status", 409), {"ok": False, "error": res["error"]})
            if path == "/api/marshal" and method == "GET":
                return self._send_json(200, eng.marshal())
            if path == "/api/marshal/status" and method == "POST":
                body = self._json_body(required=True)
                status = body.get("status") if isinstance(body, dict) else None
                if not isinstance(status, str):
                    raise ApiError(400, "body must be {\"status\": ...}")
                res = eng.marshal_status(status)
                if res["ok"]:
                    return self._send_json(200, res)
                return self._send_json(res.get("status", 409), {"ok": False, "error": res["error"]})
            if path == "/api/netprobe" and method == "POST":
                body = self._json_body(required=True)
                if not isinstance(body, dict) or "rtt_ms" not in body:
                    raise ApiError(400, "rtt_ms is required")
                try:
                    eng.set_netprobe(body.get("rtt_ms"), body.get("uplink_mbps"), body.get("downlink_mbps"),
                                     body.get("network_label"),
                                     extra={k: body.get(k) for k in NET_EXTRA_KEYS})
                except ValueError as e:
                    raise ApiError(400, str(e))
                self._store_call("netprobe_saved", {
                    "rtt_ms": body.get("rtt_ms"), "uplink_mbps": body.get("uplink_mbps"),
                    "downlink_mbps": body.get("downlink_mbps"),
                    "network_label": str(body.get("network_label") or "unlabelled")[:60]})
                return self._send_json(200, {"ok": True})
            if path == "/api/netprobe/ping" and method == "GET":
                return self._send_json(200, {"ts": time.time()})
            if path == "/api/netprobe/upload" and method == "POST":
                t0 = time.perf_counter()
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    raise ApiError(400, "bad Content-Length")
                if n < 0:
                    raise ApiError(400, "bad Content-Length")
                if n > MAX_UPLOAD_BYTES:
                    # Read and discard (bounded) so the client sees the 413 instead of a reset connection.
                    left = min(n, MAX_UPLOAD_DRAIN_BYTES)
                    while left > 0:
                        chunk = self.rfile.read(min(65536, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                    raise ApiError(413, "upload too large (limit %d MB)" % (MAX_UPLOAD_BYTES // (1024 * 1024)))
                got = 0
                while got < n:
                    chunk = self.rfile.read(min(65536, n - got))
                    if not chunk:
                        break
                    got += len(chunk)
                return self._send_json(200, {"bytes": got, "ms": round((time.perf_counter() - t0) * 1000, 2)})
            if path == "/api/eval/run" and method == "POST":
                body = self._json_body()
                repeat = body.get("repeat", 20) if isinstance(body, dict) else 20
                if isinstance(repeat, bool) or not isinstance(repeat, int) or not 1 <= repeat <= 50:
                    raise ApiError(400, "repeat must be an integer from 1 to 50")
                site = body.get("site_id") if isinstance(body, dict) else None
                if site is not None and not isinstance(site, str):
                    raise ApiError(400, "site_id must be a site id or \"all\"")
                if site is not None and site != "all" and site not in app.cfg.sites:
                    raise ApiError(404, "unknown site %r" % site)
                with app.eval_lock:
                    if site == "all":
                        used = min(repeat, evalharness.MAX_ALL_ROUTES_REPEAT)
                        res = evalharness.run_routes(app.cfg, repeat=used)
                        if used != repeat:
                            res["repeat_requested"] = repeat
                            res["repeat_capped"] = True
                    else:
                        res = evalharness.run(app.cfg, repeat=repeat, site_id=site)
                    app.last_eval = res
                for one in (res["sites"].values() if site == "all" else [res]):
                    self._store_call("eval_saved", one)
                return self._send_json(200, res)
            if path == "/api/eval" and method == "GET":
                if app.last_eval is None:
                    try:
                        return self._send_json(200, app.store.last_eval())
                    except Exception:  # noqa: BLE001 - a store problem must not break the console
                        pass
                return self._send_json(200, app.last_eval)
            if path == "/api/history" and method == "GET":
                return self._history()
            if path == "/api/hotspots" and method == "GET":
                return self._hotspots()
            m2 = re.fullmatch(r"/api/incident/([^/]+)/events", path)
            if m2 and method == "GET":
                try:
                    events = app.store.incident_events(unquote(m2.group(1)))
                except Exception:  # noqa: BLE001
                    events = None
                if events is None:
                    raise ApiError(404, "unknown incident %r" % unquote(m2.group(1)))
                return self._send_json(200, {"incident_id": unquote(m2.group(1)), "events": events})
            if path in ("/api/beacon", "/api/beacon/policy", "/api/beacon/test"):
                return self._beacon_api(method, path)
            known = ("/api/site", "/api/scenarios", "/api/state", "/api/stream", "/api/scenario/start",
                     "/api/scenario/stop", "/api/ingest", "/api/marshal", "/api/netprobe",
                     "/api/netprobe/ping", "/api/netprobe/upload", "/api/eval/run", "/api/eval",
                     "/api/history", "/api/hotspots")
            if path in known or m or m2:
                raise ApiError(405, "method not allowed")
            raise ApiError(404, "no such endpoint")

        def _beacon_api(self, method, path):
            """Beacon command (read), policy (read) and the 5 s test override (loopback client only)."""
            router = app.get_alerts()
            if router is None:
                raise ApiError(503, "alert router unavailable (sim/alert_policy.json missing or invalid)")
            if path == "/api/beacon":
                if method != "GET":
                    raise ApiError(405, "method not allowed")
                return self._send_json(200, router.command())
            if path == "/api/beacon/policy":
                if method != "GET":
                    raise ApiError(405, "method not allowed")
                return self._send_json(200, router.policy)
            if method != "POST":
                raise ApiError(405, "method not allowed")
            try:
                peer = ipaddress.ip_address(self.client_address[0])
                peer = getattr(peer, "ipv4_mapped", None) or peer
                local = peer.is_loopback
            except ValueError:
                local = False
            if not local:
                raise ApiError(403, "beacon test is only allowed from this machine")
            body = self._json_body(required=True)
            state = body.get("state") if isinstance(body, dict) else None
            if not isinstance(state, str) or state not in router.test_states():
                raise ApiError(400, "state must be one of %s" % ", ".join(router.test_states()))
            return self._send_json(200, {"ok": True, "command": router.set_test(state)})

        def _store_call(self, name, *args):
            """Persistence is optional and best effort: it can never fail a request."""
            try:
                getattr(app.store, name)(*args)
            except Exception:  # noqa: BLE001
                pass

        def _history(self):
            q = parse_qs(urlparse(self.path).query)
            raw = (q.get("limit") or ["20"])[0]
            try:
                limit = int(raw)
            except ValueError:
                raise ApiError(400, "limit must be an integer from 1 to 200")
            if not 1 <= limit <= 200:
                raise ApiError(400, "limit must be an integer from 1 to 200")
            try:
                rows = app.store.recent_incidents(limit)
            except Exception:  # noqa: BLE001
                rows = []
            return self._send_json(200, {"store": app.store.kind, "incidents": rows})

        def _hotspots(self):
            q = parse_qs(urlparse(self.path).query)
            raw = (q.get("window") or ["200"])[0]
            try:
                window = int(raw)
            except ValueError:
                raise ApiError(400, "window must be an integer from 1 to 200")
            if not 1 <= window <= 200:
                raise ApiError(400, "window must be an integer from 1 to 200")
            try:
                rows = app.store.recent_incidents(window)
            except Exception:  # noqa: BLE001
                rows = []
            # Incidents from MemoryStore and PgStore carry a "zone" field (set by incident_fields).
            counts = {}
            for row in rows:
                zone = row.get("zone") or "unknown"
                entry = counts.get(zone)
                if entry is None:
                    entry = {"zone": zone, "incidents": 0, "dismissed": 0, "last_at": None}
                    counts[zone] = entry
                entry["incidents"] += 1
                if row.get("state") == "DISMISSED" and not row.get("confirmed_at"):  # a confirmed one was never a false alarm
                    entry["dismissed"] += 1
                opened = row.get("opened_at")
                if opened is not None and (entry["last_at"] is None or (
                        isinstance(opened, str) and isinstance(entry["last_at"], str) and opened > entry["last_at"])):
                    entry["last_at"] = opened
            zones = sorted(counts.values(), key=lambda z: (-z["incidents"], z["zone"]))
            return self._send_json(200, {"zones": zones, "total": len(rows), "window": window})

        def _scenario_start(self):
            body = self._json_body(required=True)
            if not isinstance(body, dict) or not isinstance(body.get("scenario_id"), str):
                raise ApiError(400, "scenario_id is required")
            sc = app.cfg.scenario(body["scenario_id"])
            if sc is None:
                raise ApiError(404, "unknown scenario %r" % body["scenario_id"])
            sc_site = app.cfg.site_of(sc) if sc.get("site_id") else app.default_site_id
            speed = body.get("speed", 1.0)
            if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 0.1 <= speed <= 100:
                raise ApiError(400, "speed must be a number from 0.1 to 100")
            seed = body.get("seed", 1)
            if isinstance(seed, bool) or not isinstance(seed, int):
                raise ApiError(400, "seed must be an integer")
            jitter = body.get("jitter", False)
            if not isinstance(jitter, bool):
                raise ApiError(400, "jitter must be true or false")
            app.video.stop()  # a running video analysis would feed a scenario that refuses live events
            switched = app.switch_site(sc_site)   # another route: stops any replay, fresh engine state
            app.runner.start(sc, speed=float(speed), seed=seed, jitter=jitter)
            return self._send_json(200, {"ok": True, "site_id": app.active_site_id, "switched": switched})

        def _ingest(self):
            body = self._json_body(required=True)
            events = body if isinstance(body, list) else [body]
            if not events or len(events) > 5000:
                raise ApiError(400, "send one event or a list of up to 5000 events")
            if app.runner.running():
                raise ApiError(409, "a scenario replay is running; stop it before ingesting live events")
            for ev in events:
                if isinstance(ev, dict) and "site_id" in ev and ev["site_id"] != app.active_site_id:
                    raise ApiError(400, "event site_id %r does not match the active site %r; live events go to the "
                                        "active site and sites are never mixed"
                                   % (str(ev["site_id"])[:64], app.active_site_id))
            eng = app.engine
            if not eng.live:
                eng.reset(live=True)
            received = time.time()
            stamped = []
            for ev in events:
                if not isinstance(ev, dict):
                    raise ApiError(400, "each event must be an object")
                ev = dict(ev)
                ev["received_ts"] = received
                stamped.append(ev)
            try:
                eng.ingest_batch(stamped)
            except ValueError as e:
                raise ApiError(400, str(e))
            app.video.note_events(stamped)
            return self._send_json(200, {"ok": True, "accepted": len(stamped)})

        def _stream(self):
            if not _SSE_SLOTS.acquire(blocking=False):
                raise ApiError(503, "too many open streams")
            try:
                self._stream_inner()
            finally:
                _SSE_SLOTS.release()

        def _stream_inner(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self._cors()
            self.end_headers()
            last_payload = None
            last_sent = time.monotonic()
            period = 1.0 / STREAM_HZ
            try:
                while not app.shutdown_flag.is_set():
                    snap = app.engine.snapshot()
                    payload = json.dumps({"type": "snapshot", "data": snap}, separators=(",", ":"))
                    if payload != last_payload:
                        self.wfile.write(("data: %s\n\n" % payload).encode("utf-8"))
                        self.wfile.flush()
                        last_payload = payload
                        last_sent = time.monotonic()
                    elif time.monotonic() - last_sent >= HEARTBEAT_S:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
                        last_sent = time.monotonic()
                    app.shutdown_flag.wait(period)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

        # ---------- static
        def _static(self, path):
            routes = {"/": "index.html", "/marshal": "marshal.html", "/phone": "phone.html"}
            if path in routes:
                rel, base = routes[path], app.web_dir
            elif path.startswith("/evidence/"):
                rel, base = path[len("/evidence/"):], app.evidence_dir
            else:
                rel, base = path.lstrip("/"), app.web_dir
            if "\x00" in rel:
                raise ApiError(400, "bad path")
            rel = unquote(rel)
            if "\x00" in rel:
                raise ApiError(400, "bad path")
            if base == app.web_dir and rel.replace("\\", "/").lstrip("/").split("/", 1)[0] == "dev":
                raise ApiError(404, "not found")  # web/dev holds mock-server and screenshot tools, not for serving
            full = os.path.realpath(os.path.join(base, rel))
            if os.path.commonpath([full, os.path.realpath(base)]) != os.path.realpath(base):
                raise ApiError(404, "not found")
            if os.path.isdir(full):
                full = os.path.join(full, "index.html")
            if not os.path.isfile(full):
                if path == "/":
                    body = FALLBACK_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                raise ApiError(404, "not found")
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
                ctype += "; charset=utf-8"
            with open(full, "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

    return Handler


class UJagaServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, app, video_dir=None, video_options=None):
        self.app = app
        if ":" in str(addr[0]):
            self.address_family = socket.AF_INET6  # --host ::1
        super().__init__(addr, make_handler(app))
        bound = self.server_address[0]
        opts = dict(video_options or {})
        runner, engine = app.runner, app.engine

        def stop_scenario():  # same effect as POST /api/scenario/stop, on the default site (footage is single-calibration)
            app.reset_run()

        app.video = videojobs.VideoManager(
            app.shutdown_flag, str(addr[0]), str(bound), self.server_address[1], app.evidence_dir, stop_scenario,
            upload_dir=video_dir, max_mb=opts.get("max_mb"), stub=opts.get("stub"), quota_mb=opts.get("quota_mb"))
        engine.video_job_provider = app.video.snapshot_job

    def shutdown(self):
        self.app.shutdown_flag.set()
        if self.app.video is not None:
            self.app.video.shutdown()
        self.app.runner.stop()
        if self.app.alerts is not None:
            self.app.alerts.stop()
        super().shutdown()
        self.app.store.close()


def create_server(host="127.0.0.1", port=8765, cfg=None, web_dir=None, evidence_dir=None, store=None,
                  video_dir=None, video_options=None):
    cfg = cfg or config_mod.load()
    root = config_mod.REPO_ROOT
    app = App(cfg, web_dir or os.path.join(root, "web"), evidence_dir or os.path.join(root, "evidence"),
              store=store)
    return UJagaServer((host, port), app, video_dir=video_dir, video_options=video_options)
