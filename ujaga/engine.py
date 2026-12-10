"""Detection engine: state machine, guards, urgency, diversion, incident object.

States: NORMAL, WATCH, UNVERIFIED, INCIDENT, RESPONSE, CLEARED (docs/SCENARIO_SPEC.md).
Time: in sim mode `now` is the latest event ts seen. In live mode it is the wall clock.
Everything fed by the simulator is SYNTHETIC.

Two read-only views are derived from the same in-process state and added to every snapshot:

  arms_live  the two commodity stop-timers (baselines.py) run online beside U-Jaga! on the same events,
             with limits calibrated once on synthetic NORMAL runs (calibrate_cached). Times are seconds
             after the true stall start when the replay knows it, else null; alert_engine_t is the
             absolute engine clock. They never change engine state.
  stages     seven pipeline stages (perceive, detect, verify, analyze, plan, alert, human) for a UI strip,
             plus `trace`, the last 30 stage transitions. This is a VIEW of one engine in one process.
             It is NOT seven services and it does not measure per-stage processing time, so none is
             reported: `t` is only the engine time at which the stage last changed.
"""
from __future__ import annotations

import copy
import threading
import time
from collections import deque

from . import baselines, geometry, router
from .storage.base import Store, label_for, source_for

STATES = ("NORMAL", "WATCH", "UNVERIFIED", "INCIDENT", "RESPONSE", "CLEARED")
STATE_RANK = {s: i for i, s in enumerate(STATES)}
STAGE_IDS = ("perceive", "detect", "verify", "analyze", "plan", "alert", "human")
STAGE_LABELS = {"perceive": "Perceive", "detect": "Detect", "verify": "Verify", "analyze": "Analyze",
                "plan": "Plan", "alert": "Alert", "human": "Human"}
TRACE_MAX = 30
BYPASS_MAX_LATERAL_DEFAULT = 4.5
ARMS_NOTE = ("Timer limits are calibrated on synthetic normal runs only (T = longest normal dwell + margin). "
             "They were not tuned on this stream.")
ARMS_NOTE_LIVE = ARMS_NOTE + " The same limits are applied to live or video input, where they are untested."
FEED_TEXT = {"stale": "Cannot confirm lane is clear", "lost": "FEED LOST"}
TIER_FOR_LABEL = {"SYNTHETIC": "T3", "STAGED": "T2", "REAL": "T1"}
# Bounds on state a client can create through /api/ingest (found in the security review).
MAX_TRACKS = 500
MAX_SOURCES = 64
NET_EXTRA_KEYS = ("upload_p50_ms", "upload_p95_ms", "upload_runs", "upload_failures", "payload_kb")
NULL_STORE = Store()   # no-op default; the server passes a real store
ACTIONS = ("confirm", "dismiss", "approve_diversion", "dispatch_marshals", "clear")
# Why the operator threw an alert away, kept as a label so thresholds can be reviewed against real dismissals
DISMISS_REASONS = {"legit_stop": "legitimate stop (drop-off or handover)", "queue": "ordinary queue, not a blockage",
                   "camera": "camera or feed problem", "other": "other"}
MARSHAL_STATUSES = ("en_route", "on_scene", "lane_clear")
MARSHAL_STATUS_LOG = {
    "en_route": "Marshal acknowledged: en route to site",
    "on_scene": "Marshal arrived on scene",
    "lane_clear": "Marshal reports lane clear — ready for operator clearance",
}
EVENT_TYPES = ("track_update", "signal_phase", "sensor_speed", "pedestrians", "frame_ref",
               "camera_status")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def fmt_time(t):
    if t is None:
        return "unknown time"
    if t > 1e8:
        return time.strftime("%H:%M:%S UTC", time.gmtime(t))
    return "t=%.0f s" % t


class Engine:
    def __init__(self, config, clock=None, store=None, arms_live=True):
        self.cfg = config
        self._arms_enabled = bool(arms_live)
        self._arms_cal = None
        self.store = store if store is not None else NULL_STORE
        self._defer = None
        self._bind_site(config)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._net = {"rtt_ms": None, "uplink_mbps": None, "downlink_mbps": None, "label": None}
        self._net.update({k: None for k in NET_EXTRA_KEYS})
        self.video_job_provider = None  # set by the server: callable returning the running video job or None
        self.reset()

    def _bind_site(self, config):
        """Take the site-dependent fields from a Config. Nothing here is specific to site 1."""
        self.cfg = config
        self.p = config.params
        self.site = config.site
        self.site_id = config.site.get("id", "site-demo-01")
        self.zones = config.site["zones"]
        self.stop_y = float(config.site.get("stop_line_y", 56))
        # The zone whose pedestrian count feeds the urgency "crossing" factor: the zone with role "crossing",
        # else the conventional name. A route with no crossing keeps a name nobody reports on, so the count is 0.
        self.crossing_name = next((n for n, z in self.zones.items() if z.get("role") == "crossing"),
                                  "crossing_zone")

    def set_site(self, config):
        """Switch the engine to another site's Config (same thresholds). Ends the current run, then starts clean.

        The Engine object, its lock, its store and its subscribers stay; only the site and the run state change."""
        with self._lock:
            self.reset()                  # closes anything still open under the old site
            set_store_site = getattr(self.store, "set_site", None)
            self._arms_cal = None
            self._bind_site(config)
            if set_store_site is not None:
                set_store_site(self.site_id, self.site.get("name"))
            self.reset()

    # ------------------------------------------------------------------ lifecycle
    def reset(self, live=False):
        with self._lock:
            self._emit("run_ended")
            self._defer = None
            self._store_sig = None
            self._store_t = 0.0
            self.live = bool(live)
            self._sim_now = 0.0
            self._dirty = False
            self._last_eval = 0.0
            self._tracks = {}
            self._claims = {}
            self._cams = {}
            self._sensors = {}
            self._peds = {}
            self._last_frame = None
            self._ingest_delays = deque(maxlen=20)
            self.phase = None
            self.phase_since = None
            self.green_since = None
            self.red_since = None
            self.state = "NORMAL"
            self.guard = None
            self._guard_t = None
            self._guard_detail = None
            self._active_guards = set()
            self.incident = None
            self._inc_ctx = None
            self._incidents = {}
            self._inc_seq = 0
            self._ignored = set()
            self._timeline = deque(maxlen=500)
            self._series = deque(maxlen=int(self.p["series_max_points"]))
            self._last_series_t = None
            self._slow_since = None
            self._approach = None
            self._queue_len = 0
            self._vehicles = []
            self._unverified_reasons = []
            self._conflict = False
            self._false_advisories = 0
            self._dismiss_reasons = {}
            self._scn = None
            self._gt_start = None
            self._last_eval_state_text = None
            self._div_sig = None
            self._passes = {}
            self._feed = {"status": "ok", "age_ms": None, "since_s": None, "text": None}
            self.ooo_ignored = 0
            self._facts = {}
            self._last_human = None
            self._stage_keys = {}
            self._stage_t = {}
            self._stages = []
            self._trace = deque(maxlen=TRACE_MAX)
            self._arms_state = {n: {"eps": {}, "first_t": None, "alerts": 0} for n, _, _ in baselines.ARMS}
            self._tier = "T3"
            self._never = {n for n, z in self.zones.items() if z.get("never_alerts")}
            self.stats = {"peak_state": "NORMAL", "guards_seen": set(), "advisories": [],
                          "unverified_entered": 0, "states_seen": {"NORMAL"}}

    def set_scenario(self, meta, ground_truth_start=None):
        with self._lock:
            self._scn = dict(meta)
            self._scn["running"] = True
            self._gt_start = ground_truth_start
            self._log("system", "Scenario started: %s (SYNTHETIC)" % meta.get("title", meta.get("id")))

    def set_running(self, running):
        with self._lock:
            if self._scn is not None:
                self._scn["running"] = bool(running)

    def set_netprobe(self, rtt_ms=None, uplink_mbps=None, downlink_mbps=None, label=None, extra=None):
        with self._lock:
            for k, v in (("rtt_ms", rtt_ms), ("uplink_mbps", uplink_mbps), ("downlink_mbps", downlink_mbps)):
                if v is not None:
                    if not _num(v) or v < 0:
                        raise ValueError("%s must be a non-negative number" % k)
            for k, v in (extra or {}).items():
                if k not in NET_EXTRA_KEYS:
                    continue
                if v is not None and (not _num(v) or v < 0):
                    raise ValueError("%s must be a non-negative number" % k)
            # Validate everything first so a bad field never half-applies.
            for k, v in (("rtt_ms", rtt_ms), ("uplink_mbps", uplink_mbps), ("downlink_mbps", downlink_mbps)):
                if v is not None:
                    self._net[k] = round(float(v), 2)
            for k, v in (extra or {}).items():
                if k in NET_EXTRA_KEYS and v is not None:
                    self._net[k] = int(v) if k in ("upload_runs", "upload_failures") else round(float(v), 2)
            if label is not None:
                self._net["label"] = str(label)[:60]

    # ------------------------------------------------------------------ time
    def _now(self):
        return self._clock() if self.live else self._sim_now

    def _log(self, kind, text, t=None):
        t = round(self._now() if t is None else t, 1)
        self._timeline.append({"t": t, "kind": kind, "text": text})
        if self.incident is not None:
            self._emit("event_appended", self.incident["id"], kind, text, t,
                       "operator" if kind == "operator" else "system")

    # ------------------------------------------------------------------ optional persistence
    def _emit(self, name, *args):
        """Call the store. Storage must never break detection, so errors are swallowed."""
        if self._defer is not None:
            self._defer.append((name, args))
            return
        try:
            getattr(self.store, name)(*args)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _incident_sig(inc):
        div = inc.get("diversion") or {}
        return (inc["state"], inc["urgency"], inc["confirmed"], bool(div.get("approved")),
                inc["marshals_dispatched"], (div.get("proposed") or {}).get("route"))

    def _persist_incident(self, inc, now, force=False):
        """Write the incident when something that matters changed, else at most every 5 s."""
        if self._defer is not None:
            return
        sig = self._incident_sig(inc)
        if not force and sig == self._store_sig and abs(now - self._store_t) < 5.0:
            return
        self._store_sig, self._store_t = sig, now
        self._emit("incident_updated", copy.deepcopy(inc))

    # ------------------------------------------------------------------ ingest
    def _validate(self, ev):
        if not isinstance(ev, dict):
            raise ValueError("event must be an object")
        typ = ev.get("type")
        if typ not in EVENT_TYPES:
            raise ValueError("unknown event type %r" % (typ,))
        ev = dict(ev)
        if "ts" not in ev or ev["ts"] is None:
            if self.live:
                ev["ts"] = self._clock()
            else:
                raise ValueError("event is missing ts")
        if not _num(ev["ts"]):
            raise ValueError("ts must be a number")
        if self.live and ev["ts"] > self._clock() + 5.0:
            raise ValueError("ts is more than 5 s in the future")
        for k in ("camera_id", "sensor_id"):
            if k in ev and not (isinstance(ev[k], str) and 0 < len(ev[k]) <= 64):
                raise ValueError("%s must be a string of 1 to 64 characters" % k)
        if "track_id" in ev and not (
                (isinstance(ev["track_id"], str) and 0 < len(ev["track_id"]) <= 64)
                or (isinstance(ev["track_id"], int) and not isinstance(ev["track_id"], bool))):
            raise ValueError("track_id must be an integer or a short string")
        if typ == "track_update":
            for k in ("track_id", "x", "y", "speed_kmh"):
                if k not in ev:
                    raise ValueError("track_update missing %s" % k)
            for k in ("x", "y", "speed_kmh"):
                if not _num(ev[k]):
                    raise ValueError("track_update %s must be a number" % k)
            if ev["speed_kmh"] < 0:
                raise ValueError("track_update speed_kmh must be >= 0")
            ev.setdefault("camera_id", "cam-1")
            zone = ev.get("zone")
            if zone not in self.zones:
                ev["zone"] = geometry.zone_of(self.zones, ev["x"], ev["y"])
        elif typ == "signal_phase":
            if ev.get("phase") not in ("green", "red", "amber", "yellow"):
                raise ValueError("phase must be green or red")
        elif typ == "sensor_speed":
            if not _num(ev.get("speed_kmh")):
                raise ValueError("sensor_speed needs speed_kmh")
            if ev["speed_kmh"] < 0:
                raise ValueError("sensor_speed speed_kmh must be >= 0")
            ev.setdefault("sensor_id", "road-1")
        elif typ == "pedestrians":
            if not _num(ev.get("count")) or not isinstance(ev.get("zone"), str):
                raise ValueError("pedestrians needs zone and count")
            if not 0 <= ev["count"] <= 1000 or len(ev["zone"]) > 64:
                raise ValueError("pedestrian count must be 0 to 1000")
        elif typ == "frame_ref":
            if not isinstance(ev.get("uri"), str) or not ev["uri"]:
                raise ValueError("frame_ref needs uri")
            ev.setdefault("camera_id", "cam-1")
        elif typ == "camera_status":
            if not _num(ev.get("age_ms")):
                raise ValueError("camera_status needs age_ms")
            if not 0 <= ev["age_ms"] <= 1e9:
                raise ValueError("age_ms must be between 0 and 1e9")
            ev.setdefault("camera_id", "cam-1")
        return ev

    def ingest(self, event):
        with self._lock:
            ev = self._validate(event)
            self._preflight([ev])
            self._apply(ev)

    def ingest_batch(self, events):
        """All or nothing: every event is validated, and the source limits are checked for the whole
        batch, before the first one is applied. A bad event raises ValueError and changes nothing."""
        with self._lock:
            valid = [self._validate(e) for e in events]
            self._preflight(valid)
            for ev in valid:
                self._apply(ev)

    def _preflight(self, evs):
        """Raise the ValueError the apply step would raise for too many sources, before applying anything.
        Conservative: it counts every camera id a track, frame or status event names."""
        cams, sensors, peds = set(self._cams), set(self._sensors), set(self._peds)
        for ev in evs:
            typ = ev["type"]
            if typ in ("track_update", "frame_ref", "camera_status"):
                cams.add(ev["camera_id"])
            elif typ == "sensor_speed":
                sensors.add(ev["sensor_id"])
            elif typ == "pedestrians":
                peds.add(ev["zone"])
        if len(cams) > MAX_SOURCES:
            raise ValueError("too many cameras")
        if len(sensors) > MAX_SOURCES:
            raise ValueError("too many sensors")
        if len(peds) > MAX_SOURCES:
            raise ValueError("too many pedestrian zones")

    def _cam(self, cid):
        c = self._cams.get(cid)
        if c is None:
            if len(self._cams) >= MAX_SOURCES:
                raise ValueError("too many cameras")
            c = {"last_track_ts": None, "status_age_ms": None, "status_ts": None, "heartbeat": False,
                 "last_seen": None}
            self._cams[cid] = c
        return c

    def _apply(self, ev):
        """Apply one validated event (see _validate)."""
        ts = float(ev["ts"])
        if not self.live:
            if self._dirty and ts - self._sim_now >= 0.5:
                self._evaluate()
            if ts > self._sim_now:
                self._sim_now = ts
        now = self._now()
        typ = ev["type"]
        if "received_ts" in ev and _num(ev["received_ts"]) and self.live:
            self._ingest_delays.append(max(0.0, ev["received_ts"] - ts) * 1000.0)
        if typ == "track_update":
            self._on_track(ev, ts, now)
        elif typ == "signal_phase":
            if ev["phase"] != self.phase:
                self.phase = ev["phase"]
                self.phase_since = ts
                if self.phase == "green":
                    self.green_since = ts
                elif self.phase == "red":
                    self.red_since = ts
        elif typ == "sensor_speed":
            if ev["sensor_id"] not in self._sensors and len(self._sensors) >= MAX_SOURCES:
                raise ValueError("too many sensors")
            self._sensors[ev["sensor_id"]] = {"speed": float(ev["speed_kmh"]), "ts": ts}
        elif typ == "pedestrians":
            if ev["zone"] not in self._peds and len(self._peds) >= MAX_SOURCES:
                raise ValueError("too many pedestrian zones")
            self._peds[ev["zone"]] = (int(ev["count"]), ts)
        elif typ == "frame_ref":
            uri = ev["uri"]
            if not uri.startswith("/") and "://" not in uri:
                uri = "/" + uri
            self._last_frame = {"uri": uri, "ts": ts, "camera_id": ev["camera_id"]}
            c = self._cam(ev["camera_id"])
            if c["last_seen"] is None or ts > c["last_seen"]:
                c["last_seen"] = ts
        elif typ == "camera_status":
            c = self._cam(ev["camera_id"])
            c["status_age_ms"] = float(ev["age_ms"])
            c["status_ts"] = ts
            c["heartbeat"] = True
        self._dirty = True
        if self.live and now - self._last_eval >= 0.25:
            self._evaluate()

    def _on_track(self, ev, ts, now):
        cid = ev["camera_id"]
        key = (cid, ev["track_id"])
        age_ms = max(0.0, (now - ts) * 1000.0)
        rec = {"track_id": ev["track_id"], "camera_id": cid, "x": float(ev["x"]), "y": float(ev["y"]),
               "speed": float(ev["speed_kmh"]), "zone": ev["zone"], "ts": ts,
               "hazard": bool(ev.get("hazard_lights")), "still_since": None,
               "source": ev.get("source"), "label": ev.get("label"), "x0": float(ev["x"])}
        if age_ms > self.p["stale_after_ms"]:
            if key not in self._claims and len(self._claims) >= MAX_TRACKS:
                return
            self._claims[key] = rec
            return
        prior = self._tracks.get(key)
        if prior is not None and ts < prior["ts"]:
            self.ooo_ignored += 1   # a late, older sample (retried upload) must not rewind a newer record
            return
        cam = self._cam(cid)
        if prior is None and len(self._tracks) >= MAX_TRACKS:
            return  # bounded: a flood of distinct ids must not grow state or the O(n^2) loops without limit
        if rec["speed"] < self.p["stationary_speed_kmh"]:
            if prior and prior["still_since"] is not None and prior["zone"] == rec["zone"]:
                rec["still_since"] = prior["still_since"]
            else:
                rec["still_since"] = ts
        if prior is not None:
            rec["x0"] = prior.get("x0", rec["x0"])    # where this vehicle was first seen (bypass lane check)
        self._tracks[key] = rec
        self._arms_track(key, rec, now)
        if prior is not None:
            self._note_passes(key, prior, rec)
        if cam["last_track_ts"] is None or ts > cam["last_track_ts"]:
            cam["last_track_ts"] = ts
        if cam["last_seen"] is None or ts > cam["last_seen"]:
            cam["last_seen"] = ts
        for k in [k for k in self._claims if k[0] == cid]:
            del self._claims[k]
        if len(self._tracks) > 200:
            for k in [k for k, t in self._tracks.items() if t["ts"] < cam["last_track_ts"] - 10]:
                del self._tracks[k]

    # ------------------------------------------------------------------ bypass, head of queue, feed
    def _note_passes(self, key, prior, rec):
        """A moving track that crosses the y of a stopped access-lane vehicle at least bypass_lateral_m
        to the side, inside the access zone, is one vehicle steering around it. Counted per stopped track."""
        p = self.p
        thr = p["stationary_speed_kmh"]
        if rec["speed"] < thr or prior["speed"] < thr:
            return
        dt = rec["ts"] - prior["ts"]
        if dt <= 0 or dt > 3.0:
            return
        access = self.zones.get("access_zone")
        if not access:
            return
        max_lat = p.get("bypass_max_lateral_m", BYPASS_MAX_LATERAL_DEFAULT)
        y0, y1 = prior["y"], rec["y"]
        if y0 == y1:
            return
        for ck, c in self._tracks.items():
            if ck == key or ck[0] != key[0] or c["zone"] != "access_zone" or c["still_since"] is None:
                continue
            if rec["ts"] - c["ts"] > 2.5 or rec["ts"] < c["still_since"]:
                continue
            cy = c["y"]
            if (y0 - cy) * (y1 - cy) > 0:
                continue
            x = prior["x"] + (cy - y0) / (y1 - y0) * (rec["x"] - prior["x"])
            if abs(x - c["x"]) < p["bypass_lateral_m"] or not geometry.point_in_polygon(x, cy, access["polygon"]):
                continue
            # Traffic flowing in its own lane is not steering around: the passer must have started near
            # the stopped vehicle's lane (first seen within max_lat of its x) and pass it within max_lat.
            if abs(x - c["x"]) > max_lat or abs(rec["x0"] - c["x"]) > max_lat:
                continue
            self._passes.setdefault(ck, {})[key] = rec["ts"]

    def _pass_count(self, ck, now):
        d = self._passes.get(ck)
        if not d:
            return 0
        lo = now - self.p["bypass_window_s"]
        for k in [k for k, ts in d.items() if ts < lo]:
            del d[k]
        return len(d)

    def _is_head(self, t, view):
        """Head of queue: no other stopped vehicle sits closer to the exit in the lane, the handover bay
        or the crossing. A vehicle with one ahead of it is queued, and never alerts on dwell alone."""
        thr = self.p["stationary_speed_kmh"]
        margin = self.p["head_ahead_margin_m"]
        for o in view:
            if o is t or o["zone"] not in ("access_zone", "handover_zone", self.crossing_name):
                continue
            if o["still_since"] is not None and o["speed"] < thr and o["y"] < t["y"] - margin:
                return False
        return True

    def _feed_state(self, now):
        """Newest camera input age and the STALE / LOST ladder. No camera ever seen: ok with null age."""
        ages = []
        for c in self._cams.values():
            if c["heartbeat"]:
                a = c["status_age_ms"] + (now - c["status_ts"]) * 1000.0
            elif c["last_seen"] is not None:
                a = (now - c["last_seen"]) * 1000.0
            else:
                continue
            ages.append(max(0.0, a))
        if not ages:
            return {"status": "ok", "age_ms": None, "since_s": None, "text": None}
        age = min(ages)
        p = self.p
        if age > p["feed_lost_after_ms"]:
            status = "lost"
        elif age > p["stale_after_ms"]:
            status = "stale"
        else:
            return {"status": "ok", "age_ms": int(round(age)), "since_s": None, "text": None}
        return {"status": status, "age_ms": int(round(age)),
                "since_s": round(max(0.0, (age - p["stale_after_ms"]) / 1000.0), 1),
                "text": FEED_TEXT[status]}

    def _tier_for(self, view):
        labels = {label_for(t.get("source"), t.get("label")) for t in view}
        if not labels:
            return self._tier
        if "SYNTHETIC" in labels:
            return "T3"
        return "T2" if "STAGED" in labels else "T1"

    # ------------------------------------------------------------------ derived inputs
    def _view(self):
        out = []
        win = self.p["track_window_s"]
        for key, t in self._tracks.items():
            cam = self._cams.get(key[0])
            if cam and cam["last_track_ts"] is not None and t["ts"] >= cam["last_track_ts"] - win - 1e-9:
                out.append(t)
        return out

    def _inputs(self, now):
        limit = self.p["stale_after_ms"]
        res = []
        for cid, c in sorted(self._cams.items()):
            if c["heartbeat"]:
                age = c["status_age_ms"] + (now - c["status_ts"]) * 1000.0
            elif c["last_track_ts"] is not None:
                age = (now - c["last_track_ts"]) * 1000.0
            else:
                continue
            age = max(0.0, age)
            res.append({"id": cid, "kind": "camera", "age_ms": int(round(age)),
                        "status": "stale" if age > limit else "fresh", "_hb": c["heartbeat"]})
        for sid, s in sorted(self._sensors.items()):
            age = max(0.0, (now - s["ts"]) * 1000.0)
            res.append({"id": sid, "kind": "sensor", "age_ms": int(round(age)),
                        "status": "stale" if age > limit else "fresh", "_hb": True})
        return res

    # ------------------------------------------------------------------ evaluation
    def _set_state(self, new, text, kind="state"):
        if new == self.state:
            return
        old = self.state
        self.state = new
        self.stats["states_seen"].add(new)
        if STATE_RANK[new] > STATE_RANK[self.stats["peak_state"]]:
            self.stats["peak_state"] = new
        if new == "UNVERIFIED":
            self.stats["unverified_entered"] += 1
        self._log(kind, "%s -> %s: %s" % (old, new, text))

    def _guard_text(self, g, ctx):
        if g == "signal_phase":
            return ("%d vehicle(s) stopped at the stop line while the signal is red. "
                    "Counted as a normal red-light wait, not an obstruction." % ctx["suppressed"])
        if g == "dwell_and_queue":
            c = ctx["cand"]
            if not c["head"]:
                return ("Vehicle stationary %.0f s in access_zone behind another stopped vehicle (not head of "
                        "queue). Queued vehicles never alert on dwell alone; WATCH only, no advisory."
                        % c["dwell"])
            return ("Vehicle stationary %.0f s in access_zone, queue %d (needs %d), approach %s km/h; "
                    "%d of %d vehicle(s) seen passing it. Short stop with a small queue stays on WATCH; "
                    "no advisory."
                    % (c["dwell"], ctx["queue"], self.p["queue_min_vehicles"],
                       "n/a" if ctx["approach"] is None else "%.0f" % ctx["approach"],
                       ctx.get("passes", 0), self.p["bypass_min_vehicles"]))
        if g == "handover_zone":
            return ("Patient handover spot: vehicle stationary %.0f s. Shown, never alerts. "
                    "A camera cannot tell a patient transfer from a stall; the guard judges intent."
                    % ctx["hold"]["dwell"])
        if g == "stale_or_conflict":
            return "; ".join(ctx["reasons"])
        return ctx.get("crossing_text", "Diversion rejected for pedestrian or capacity risk.")

    def _note_guards(self, now, active, ctx):
        for g in active:
            self.stats["guards_seen"].add(g)
            self._guard_t = now
            self.guard = g
            self._guard_detail = self._guard_text(g, ctx)
            if g not in self._active_guards:
                self._log("guard", "Guard %s: %s" % (g, self._guard_detail), t=now)
        self._active_guards = set(active)

    def _evaluate(self):
        self._evaluate_core()
        self._refresh_stages(self._now())

    def _evaluate_core(self):
        now = self._now()
        self._dirty = False
        self._last_eval = now
        p = self.p
        view = self._view()
        queue = [t for t in view if t["zone"] == "queue_zone"]
        access = [t for t in view if t["zone"] == "access_zone"]
        self._vehicles = [{"track_id": t["track_id"], "x": round(t["x"], 2), "y": round(t["y"], 2),
                           "speed_kmh": round(t["speed"], 1), "zone": t["zone"]} for t in view]
        queue_len = len(queue)
        sensors = [s for s in self._sensors.values() if (now - s["ts"]) * 1000.0 <= p["stale_after_ms"]]
        sensor_speed = (sum(s["speed"] for s in sensors) / len(sensors)) if sensors else None
        cam_speed = None
        cam_claim_stale = False
        if queue:
            cam_speed = sum(t["speed"] for t in queue) / len(queue)
        elif access:
            cam_speed = sum(t["speed"] for t in access) / len(access)
        elif self._claims:
            vals = [c["speed"] for c in self._claims.values()]
            cam_speed = sum(vals) / len(vals)
            cam_claim_stale = True
        approach = cam_speed if (cam_speed is not None and not cam_claim_stale) else sensor_speed
        self._approach, self._queue_len = approach, queue_len

        slow_thr = p["slowdown_ratio"] * p["baseline_speed_kmh"]
        if approach is not None and approach < slow_thr:
            if self._slow_since is None:
                self._slow_since = now
        else:
            self._slow_since = None
        slow_ok = self._slow_since is not None and now - self._slow_since >= p["slowdown_min_s"]
        queue_ok = queue_len >= p["queue_min_vehicles"]

        if self._last_series_t is None or now - self._last_series_t >= p["series_min_gap_s"]:
            self._last_series_t = now
            self._series.append((round(now, 1), None if approach is None else round(approach, 1), queue_len))

        # stationary tracks inside the access lane
        live_keys = {(t["camera_id"], t["track_id"]) for t in view}
        self._ignored = {k for k in self._ignored
                         if k in live_keys and self._tracks[k]["speed"] < p["stationary_speed_kmh"]}
        suppressed = 0
        cands = []
        for t in access:
            key = (t["camera_id"], t["track_id"])
            if t["speed"] >= p["stationary_speed_kmh"] or t["still_since"] is None or key in self._ignored:
                continue
            near = t["y"] >= self.stop_y - p["stop_line_tolerance_m"]
            if near and self.phase == "red":
                suppressed += 1
                continue
            start = t["still_since"]
            if near and self.green_since is not None:
                start = max(start, self.green_since)
            cands.append({"t": t, "dwell": max(0.0, now - start), "head": self._is_head(t, view)})
        cand_any = max(cands, key=lambda c: c["dwell"]) if cands else None
        heads = [c for c in cands if c["head"]]
        cand = max(heads, key=lambda c: c["dwell"]) if heads else None
        # vehicles standing in a never-alert bay (the patient handover spot)
        hold = None
        for t in view:
            if t["zone"] in self._never and t["speed"] < p["stationary_speed_kmh"] and t["still_since"] is not None:
                d = max(0.0, now - t["still_since"])
                if hold is None or d > hold["dwell"]:
                    hold = {"t": t, "dwell": d}
        self._passes = {k: v for k, v in self._passes.items() if k in self._tracks
                        and self._tracks[k]["still_since"] is not None}

        # input health
        inputs = self._inputs(now)
        feed = self._feed_state(now)
        self._feed = feed
        self._tier = self._tier_for(view)
        pending = any(t["speed"] < p["stationary_speed_kmh"] for t in access)
        reasons = []
        cam_reason = False
        for i in inputs:
            if i["status"] == "stale" and (i["_hb"] or i["kind"] == "sensor" or pending):
                reasons.append("%s input is %.1f s old (limit %.1f s)"
                               % (i["id"], i["age_ms"] / 1000.0, p["stale_after_ms"] / 1000.0))
                cam_reason = cam_reason or i["kind"] == "camera"
        if feed["status"] != "ok" and not cam_reason:
            if feed["status"] == "lost":
                reasons.append("FEED LOST: no camera input for %.1f s (lost after %.1f s)"
                               % (feed["age_ms"] / 1000.0, p["feed_lost_after_ms"] / 1000.0))
            else:
                reasons.append("camera feed is %.1f s old (limit %.1f s): cannot confirm the lane is clear"
                               % (feed["age_ms"] / 1000.0, p["stale_after_ms"] / 1000.0))
        conflict = (cam_speed is not None and sensor_speed is not None
                    and abs(cam_speed - sensor_speed) > p["sensor_conflict_kmh"])
        if conflict:
            reasons.append("camera%s reports approach speed %.0f km/h but the roadside sensor reports %.0f km/h "
                           "(difference above %g km/h)"
                           % (" (last frame, stale)" if cam_claim_stale else "", cam_speed, sensor_speed,
                              p["sensor_conflict_kmh"]))
        self._conflict = conflict
        self._input_cache = inputs
        self._unverified_reasons = reasons
        self._facts = {"n_view": len(view), "cams": len(self._cams), "queue": queue_len,
                       "suppressed": suppressed, "cand_dwell": cand_any["dwell"] if cand_any else None,
                       "cand_head": cand_any["head"] if cand_any else None,
                       "h_dwell": hold["dwell"] if hold else None, "passes": 0, "via": None}

        if self.state in ("INCIDENT", "RESPONSE"):
            own = None
            if self._inc_ctx is not None:
                own = next((c for c in cands if (c["t"]["camera_id"], c["t"]["track_id"]) == self._inc_ctx["key"]),
                           None)
            self._update_incident(now, own or cand_any, queue_len, approach, reasons)
            return

        passes = self._pass_count((cand["t"]["camera_id"], cand["t"]["track_id"]), now) if cand else 0
        via = None
        if cand is not None and not reasons:
            if cand["dwell"] >= p["obstruction_dwell_s"] and queue_ok and slow_ok:
                via = "queue"
            elif cand["dwell"] >= p["bypass_dwell_s"] and passes >= p["bypass_min_vehicles"]:
                via = "bypass"
            elif cand["dwell"] >= (p["dropoff_max_dwell_s"] if cand["t"]["hazard"]
                                   else min(p["dropoff_max_dwell_s"], p["silent_stop_dwell_s"])):
                # A lone stalled car. Beyond the documented drop-off limit (default 60 s) it is no longer a
                # drop-off: the long limit applies to any head-of-lane stop. A shorter stop still counts when
                # the stopped vehicle is NOT signalling hazard lights: a drop-off that stays to help a
                # passenger signals them (as in the drop-off scenarios), while a breakdown or a driver who
                # forgot them does not. The silent-stop limit can only SHORTEN the documented limit, never
                # lengthen it, so raising dropoff_max_dwell_s still switches the rule off (as tests do).
                # The red-light, handover and stale-feed guards, and the "not head of queue" rule, were
                # already applied to `cand`. See docs/SCENARIO_SPEC.md.
                via = "prolonged"
        self._facts["passes"] = passes
        ctx = {"suppressed": suppressed, "cand": cand_any, "queue": queue_len, "approach": approach,
               "reasons": reasons, "passes": passes, "hold": hold}
        active = []
        if suppressed:
            active.append("signal_phase")
        watch = cand_any is not None and cand_any["dwell"] >= p["watch_min_dwell_s"]
        h_watch = hold is not None and hold["dwell"] >= p["watch_min_dwell_s"]
        if reasons:
            active.append("stale_or_conflict")
        else:
            if watch and via is None and not (cand is not None and queue_ok and slow_ok):
                active.append("dwell_and_queue")
            if h_watch:
                active.append("handover_zone")
        self._note_guards(now, active, ctx)

        if reasons:
            self._set_state("UNVERIFIED", "; ".join(reasons) + ". No advisory; human confirmation needed.",
                            "guard")
            return
        if via is not None:
            self._open_incident(now, cand, queue_len, approach, via, passes)
            return
        if watch:
            self._set_state("WATCH", "vehicle stationary %.0f s in access_zone (queue %d, approach %s km/h)"
                            % (cand_any["dwell"], queue_len, "n/a" if approach is None else "%.0f" % approach))
        elif h_watch:
            self._set_state("WATCH", "vehicle stationary %.0f s in %s (never alerts)"
                            % (hold["dwell"], hold["t"]["zone"]))
        else:
            if self.state in ("WATCH", "UNVERIFIED"):
                self._set_state("NORMAL", "conditions back to normal")

    # ------------------------------------------------------------------ incident
    def _factors(self, dwell, queue_len, peds, zone):
        p = self.p
        f_d = min(1.0, dwell / (p["urgency_dwell_full_factor"] * p["obstruction_dwell_s"]))
        f_q = min(1.0, queue_len / float(p["queue_min_vehicles"] + p["urgency_queue_full_extra"]))
        f_c = min(1.0, peds / float(p["crossing_ped_busy"]))
        f_e = 1.0 if self.zones.get(zone, {}).get("critical_access") else 0.5
        return {"dwell": round(f_d, 3), "queue": round(f_q, 3), "crossing": round(f_c, 3),
                "emergency_access": round(f_e, 3)}

    def _band(self, score):
        bands = self.p["urgency_bands"]
        for name, (lo, hi) in bands.items():
            if lo <= score < hi:
                return name
        return list(bands)[-1]

    def _telemetry(self, now, opened_t):
        lo = opened_t - self.p["telemetry_window_s"]
        pts = [s for s in self._series if s[0] >= lo]
        if len(pts) > 90:
            step = len(pts) / 90.0
            pts = [pts[int(i * step)] for i in range(90)] + [pts[-1]]
        return {"speed_series": [[s[0], s[1]] for s in pts if s[1] is not None],
                "queue_series": [[s[0], s[2]] for s in pts]}

    def _compute_diversion(self, zone, queue_len):
        p = self.p
        graph = self.site["road_graph"]
        poly = self.zones[zone]["polygon"]
        nodes = {n: v["xy"] for n, v in graph["nodes"].items()}
        blocked = [e["id"] for e in graph["edges"]
                   if geometry.segment_crosses_polygon(nodes[e["from"]], nodes[e["to"]], poly)]
        busy = []
        for e in graph["edges"]:
            z = e.get("ped_exposure")
            if z and self._peds.get(z, (0, 0))[0] >= p["crossing_ped_busy"]:
                busy.append(e["id"])
        demand = queue_len * p["diverted_veh_min_per_queued"]
        load = {e["id"]: demand for e in graph["edges"]}
        res = router.propose(self.site, blocked, busy, load, max_utilisation=p["diversion_max_utilisation"])
        res["blocked_edges"] = blocked
        res["approved"] = False
        return res

    def _open_incident(self, now, cand, queue_len, approach, via="queue", passes=0):
        t = cand["t"]
        self._inc_seq += 1
        iid = "INC-%03d" % self._inc_seq
        zone = t["zone"]
        p = self.p
        if via == "bypass":
            via_text = ("Raised via bypass: stationary %.0f s at the head of the lane, lane ahead clear, %d vehicle(s) "
                        "steered around it in the last %.0f s. Queue %d is below %d, so the queue rule did not apply."
                        % (cand["dwell"], passes, p["bypass_window_s"], queue_len, p["queue_min_vehicles"]))
        elif via == "prolonged":
            via_text = ("Raised via prolonged stop: stationary %.0f s at the head of the lane with the lane ahead "
                        "clear, longer than the %.0f s a drop-off normally takes. Queue %d and passing vehicles %d "
                        "were not needed. A long stop alone cannot say why the vehicle stopped."
                        % (cand["dwell"], p["dropoff_max_dwell_s"], queue_len, passes))
        else:
            via_text = ("Raised via queue: stationary %.0f s at the head of the lane, %d vehicle(s) queued "
                        "(needs %d) and approach speed %s km/h held below %.0f%% of the %g km/h baseline."
                        % (cand["dwell"], queue_len, p["queue_min_vehicles"],
                           "n/a" if approach is None else "%.0f" % approach, p["slowdown_ratio"] * 100,
                           p["baseline_speed_kmh"]))
        self._inc_ctx = {"key": (t["camera_id"], t["track_id"]), "dwell": cand["dwell"],
                         "since_t": t["still_since"], "present": True, "hazard": t["hazard"],
                         "via": via, "via_text": via_text, "passes": passes, "unverified": False}
        inc = {"id": iid, "state": "INCIDENT", "opened_t": round(now, 1), "opened_by": "system",
               "urgency": None, "score": None, "factors": {}, "zone": zone,
               "location": {"x": round(t["x"], 2), "y": round(t["y"], 2)},
               "evidence": {"snapshot_uri": self._last_frame["uri"] if self._last_frame else None,
                            "telemetry": {}},
               "confirmed": False, "diversion": None, "marshals_dispatched": False, "brief": "",
               "conditions": {}, "via": via, "unverified": False, "age_s": 0.0}
        self.incident = inc
        self._incidents[iid] = inc
        self._defer = []        # hold store calls until the incident row has been written
        self.stats["advisories"].append(round(now, 3))
        self.guard = None
        self._guard_t = None
        self._guard_detail = None
        self._active_guards = set()
        self._set_state("INCIDENT", "obstructed access lane detected", "alert")
        try:
            self._update_incident(now, cand, queue_len, approach, [])
            self._log("alert", "ADVISORY %s: urgency %s (score %.2f). Operator must confirm."
                      % (iid, inc["urgency"].upper(), inc["score"]), t=now)
        finally:
            pending, self._defer = self._defer, None
        src = source_for(t.get("source"), self.live)
        self._emit("incident_opened", copy.deepcopy(inc), label_for(src, t.get("label")), src,
                   self._scn.get("id") if self._scn else None)
        self._store_sig, self._store_t = self._incident_sig(inc), now
        for name, args in pending:
            self._emit(name, *args)

    def _update_incident(self, now, cand, queue_len, approach, reasons):
        inc = self.incident
        ctx = self._inc_ctx
        p = self.p
        present = cand is not None
        if cand is not None:
            ctx["dwell"] = cand["dwell"]
            ctx["hazard"] = cand["t"]["hazard"]
            inc["location"] = {"x": round(cand["t"]["x"], 2), "y": round(cand["t"]["y"], 2)}
        if present != ctx["present"]:
            ctx["present"] = present
            self._log("system", "Obstructing vehicle %s." % (
                "is observed again in %s" % inc["zone"] if present
                else "is no longer observed in %s; operator to confirm the lane is clear" % inc["zone"]),
                      t=now)
        peds = self._peds.get(self.crossing_name, (0, 0))[0]
        unv = bool(reasons)
        if unv != ctx["unverified"]:
            ctx["unverified"] = unv
            self._log("guard", ("Evidence is now UNVERIFIED: " + "; ".join(reasons)) if unv
                      else "Inputs are fresh and consistent again; evidence no longer flagged unverified.",
                      t=now)
        inc["unverified"] = unv
        inc["age_s"] = round(max(0.0, now - inc["opened_t"]), 1)
        factors = self._factors(ctx["dwell"], queue_len, peds, inc["zone"])
        w = p["urgency_weights"]
        score = sum(w[k] * factors[k] for k in w)
        inc["factors"] = factors
        inc["score"] = round(score, 3)
        inc["urgency"] = self._band(round(score, 3))
        inc["evidence"]["telemetry"] = self._telemetry(now, inc["opened_t"])
        if inc["evidence"]["snapshot_uri"] is None and self._last_frame:
            inc["evidence"]["snapshot_uri"] = self._last_frame["uri"]
        if inc["evidence"]["snapshot_uri"] and ctx.get("evidence_uri") != inc["evidence"]["snapshot_uri"]:
            ctx["evidence_uri"] = inc["evidence"]["snapshot_uri"]
            self._emit("evidence_added", inc["id"], "snapshot", ctx["evidence_uri"], None)
        inc["conditions"] = {
            "approach_speed_kmh": None if approach is None else round(approach, 1),
            "baseline_kmh": p["baseline_speed_kmh"], "queue_len": queue_len,
            "dwell_s": round(ctx["dwell"], 1), "slowdown_s": None if self._slow_since is None
            else round(now - self._slow_since, 1), "obstruction_observed": present,
            "via": ctx["via"], "bypass_vehicles": self._pass_count(ctx["key"], now)}
        if not (inc["diversion"] and inc["diversion"].get("approved")):
            div = self._compute_diversion(inc["zone"], queue_len)
            old = inc["diversion"]
            inc["diversion"] = div
            sig = (div["proposed"]["route"] if div["proposed"] else None,
                   tuple((r["route"], r["reason"]) for r in div["rejected"]))
            if sig != self._div_sig:
                self._div_sig = sig
                for r in div["rejected"]:
                    self._log("diversion", "Diversion %s rejected: %s" % (r["route"], r["reason"]), t=now)
                if div["proposed"]:
                    self._log("diversion", "Diversion proposed: %s, %s m (needs operator approval)"
                              % (div["proposed"]["route"], div["proposed"]["length_m"]), t=now)
                else:
                    self._log("diversion", "No safe diversion. Hold traffic and marshal on site.", t=now)
            if div["rejected"]:
                self.stats["guards_seen"].add("crossing_risk")
                self._guard_t = now
                self.guard = "crossing_risk"
                self._guard_detail = "; ".join("%s: %s" % (r["route"], r["reason"]) for r in div["rejected"])
                if "crossing_risk" not in self._active_guards:
                    self._active_guards = {"crossing_risk"}
                    self._log("guard", "Guard crossing_risk: " + self._guard_detail, t=now)
        inc["brief"] = self._brief(inc, approach, queue_len, peds, reasons)
        self._persist_incident(inc, now)

    def _brief(self, inc, approach, queue_len, peds, reasons):
        p = self.p
        ctx = self._inc_ctx
        div = inc["diversion"]
        prefix = "LIVE INGEST (source not verified). " if self.live else "SYNTHETIC DATA. "
        l1 = ("%sPossible obstructed access lane in %s. Urgency %s (score %.2f)."
              % (prefix, inc["zone"], inc["urgency"].upper(), inc["score"]))
        l2 = ("Known: a vehicle has been stationary at (%.1f, %.1f) since %s (%.0f s). Approach speed %s km/h "
              "against a %g km/h baseline. %d vehicle(s) queued. %d pedestrian(s) at the crossing. %s"
              % (inc["location"]["x"], inc["location"]["y"], fmt_time(ctx["since_t"]), ctx["dwell"],
                 "n/a" if approach is None else "%.0f" % approach, p["baseline_speed_kmh"], queue_len, peds,
                 ("Input check: " + "; ".join(reasons) + "." if reasons
                  else "Camera and roadside sensor inputs are fresh and consistent.")))
        if not ctx["present"]:
            l2 += " The vehicle is no longer observed; verify on site."
        l3 = ("Not known: why the vehicle stopped, whether anyone needs help, or how long it will stay."
              + (" Hazard lights are reported on, which suggests a deliberate or breakdown stop." if ctx["hazard"] else ""))
        l4 = ("Evidence: camera snapshot attached." if inc["evidence"]["snapshot_uri"]
              else "Evidence: telemetry only (no camera snapshot available).")
        if div and div["proposed"]:
            pr = div["proposed"]
            rej = "".join(" Rejected %s: %s." % (r["route"], r["reason"]) for r in div["rejected"])
            l5 = ("Suggested: verify on camera, then divert via %s route (%s m).%s Nothing goes to marshals "
                  "until the operator approves." % (pr["route"], pr["length_m"], rej))
        else:
            rej = "".join(" Rejected %s: %s." % (r["route"], r["reason"]) for r in (div or {}).get("rejected", []))
            l5 = ("Suggested: no safe diversion found.%s Hold traffic at the stop line and marshal on site." % rej)
        status = []
        if inc["state"] == "CLEARED":
            status.append("Cleared by operator.")
        else:
            if inc["confirmed"]:
                status.append("Operator confirmed.")
            if div and div.get("approved"):
                status.append("Diversion approved.")
            if inc["marshals_dispatched"]:
                status.append("Marshals dispatched.")
        return "\n".join([l1, l2, ctx["via_text"], l3, l4, l5] + ([" ".join(status)] if status else []))

    # ------------------------------------------------------------------ operator actions
    def _err(self, status, msg):
        return {"ok": False, "error": msg, "status": status}

    def action(self, incident_id, action, reason=None):
        with self._lock:
            if action not in ACTIONS:
                return self._err(400, "unknown action %r; expected one of %s" % (action, ", ".join(ACTIONS)))
            if reason is not None and (action != "dismiss" or reason not in DISMISS_REASONS):
                return self._err(400, "reason is only for dismiss, one of %s" % ", ".join(DISMISS_REASONS))
            if incident_id not in self._incidents:
                return self._err(404, "unknown incident %r" % incident_id)
            inc = self._incidents[incident_id]
            if inc is not self.incident:
                return self._err(409, "incident %s is closed (%s)" % (incident_id, inc["state"]))
            now = self._now()
            st = inc["state"]
            div = inc["diversion"] or {}
            if action == "confirm":
                if st != "INCIDENT" or inc["confirmed"]:
                    return self._err(409, "confirm is only legal once, while the incident is open "
                                          "(state %s, confirmed=%s)" % (st, inc["confirmed"]))
                inc["confirmed"] = True
                self._log("operator", "Operator confirmed %s" % incident_id)
            elif action == "dismiss":
                if st != "INCIDENT" or inc["confirmed"]:
                    return self._err(409, "dismiss is only legal before confirm")
                inc["state"] = "DISMISSED"
                self._false_advisories += 1
                inc["dismiss_reason"] = reason or "unspecified"
                self._dismiss_reasons[inc["dismiss_reason"]] = self._dismiss_reasons.get(inc["dismiss_reason"], 0) + 1
                self._ignored.add(self._inc_ctx["key"])
                self._log("operator", "Operator dismissed %s (logged as a dismissed advisory; reason: %s)"
                          % (incident_id, DISMISS_REASONS.get(reason, "not given")))
                self.incident = None
                self._inc_ctx = None
                self._div_sig = None
                self._last_human = {"kind": "dismissed", "id": incident_id, "t": now}
                feed = self._feed_state(now)
                why = list(self._unverified_reasons)
                if feed["status"] != "ok" and not why:
                    why = [feed["text"]]
                if feed["status"] != "ok" or why:
                    # Never NORMAL while the feed reads stale or lost, or inputs are unverified.
                    self._feed = feed
                    self.stats["guards_seen"].add("stale_or_conflict")
                    self.guard, self._guard_t = "stale_or_conflict", now
                    self._guard_detail = "; ".join(why)
                    self._set_state("UNVERIFIED", "advisory dismissed by operator, but " + "; ".join(why)
                                    + ". No advisory; human confirmation needed.", "guard")
                else:
                    self._set_state("NORMAL", "advisory dismissed by operator")
                inc["brief"] += "\nDismissed by operator."
                inc["age_s"] = round(max(0.0, now - inc["opened_t"]), 1)
                self._emit("incident_updated", copy.deepcopy(inc))
                self._refresh_stages(now)
                return {"ok": True, "incident": inc}
            elif action == "approve_diversion":
                if st != "INCIDENT" or not inc["confirmed"]:
                    return self._err(409, "approve_diversion needs a confirmed incident that has not been approved")
                fresh = self._compute_diversion(inc["zone"], self._queue_len)
                inc["diversion"] = fresh
                if not fresh["proposed"]:
                    return self._err(409, "no safe diversion is proposed; use dispatch_marshals to hold and "
                                          "marshal on site")
                fresh["approved"] = True
                inc["state"] = "RESPONSE"
                self._set_state("RESPONSE", "operator approved diversion %s" % fresh["proposed"]["route"])
                self._log("operator", "Operator approved diversion %s" % fresh["proposed"]["route"])
                self._log("diversion", "Diversion %s approved" % fresh["proposed"]["route"])
            elif action == "dispatch_marshals":
                hold = (st == "INCIDENT" and inc["confirmed"] and not div.get("proposed"))
                if inc["marshals_dispatched"]:
                    return self._err(409, "marshals already dispatched")
                if not (hold or (st == "RESPONSE" and div.get("approved"))):
                    return self._err(409, "dispatch_marshals needs an approved diversion first")
                inc["marshals_dispatched"] = True
                if hold:
                    inc["state"] = "RESPONSE"
                    self._set_state("RESPONSE", "operator dispatched marshals to hold and marshal on site")
                self._log("operator", "Operator dispatched marshals")
            elif action == "clear":
                if st != "RESPONSE" or not inc["marshals_dispatched"]:
                    return self._err(409, "clear needs a dispatched response (RESPONSE with marshals dispatched)")
                inc["state"] = "CLEARED"
                self._ignored.add(self._inc_ctx["key"])
                self._set_state("CLEARED", "operator confirmed the lane is clear on site")
                self._log("operator", "Operator confirmed clearance; lane reopened")
                self._last_human = {"kind": "cleared", "id": incident_id, "t": now}
            inc["age_s"] = round(max(0.0, now - inc["opened_t"]), 1)    # freezes once CLEARED
            inc["brief"] = self._brief(inc, self._approach, self._queue_len,
                                       self._peds.get(self.crossing_name, (0, 0))[0], self._unverified_reasons)
            self._persist_incident(inc, now, force=True)
            self._refresh_stages(now)
            return {"ok": True, "incident": inc}

    def marshal_status(self, status):
        with self._lock:
            self._flush()
            if status not in MARSHAL_STATUSES:
                return self._err(400, "unknown marshal status %r" % (status,))
            inc = self.incident
            if inc is None or inc["state"] != "RESPONSE" or not inc["marshals_dispatched"]:
                return self._err(409, "no active dispatched incident for marshal update")
            now = self._now()
            inc["marshal_status"] = status
            inc["marshal_status_t"] = round(now, 1)
            self._log("operator", MARSHAL_STATUS_LOG[status])
            self._persist_incident(inc, now, force=True)
            self._refresh_stages(now)
            return {"ok": True, "incident_id": inc["id"], "marshal_status": status}

    # ------------------------------------------------------------------ arms_live (the two stop-timers, online)
    def _arms_setup(self):
        """Calibrated limits, computed once per engine from the shared cache (about 0.05 s on a miss)."""
        if self._arms_cal is None:
            cal = {"ok": False}
            if self._arms_enabled:
                try:
                    c = baselines.calibrate_cached(self.cfg)
                    cal = {"ok": True, "margin_s": c["margin_s"],
                           "T": {n: float(c[n]["T_s"]) for n, _, _ in baselines.ARMS},
                           "zones": {n: set(c[n]["zones"]) for n, _, _ in baselines.ARMS}}
                except Exception:  # noqa: BLE001 - a calibration problem must never break ingest
                    cal = {"ok": False}
            self._arms_cal = cal
        return self._arms_cal

    def _arms_track(self, key, rec, now):
        """Feed one accepted track sample to both timers. Same episode rule as baselines.episodes()."""
        if not self._arms_enabled:
            return
        cal = self._arms_setup()
        if not cal["ok"]:
            return
        thr = self.p["stationary_speed_kmh"]
        ts = rec["ts"]
        for name, a in self._arms_state.items():
            limit = cal["T"][name]
            still = rec["speed"] < thr and rec["zone"] in cal["zones"][name]
            ep = a["eps"].get(key)
            if ep is not None and (not still or rec["zone"] != ep["zone"] or ts < ep["end"]):
                del a["eps"][key]
                ep = None
            if not still:
                continue
            if ep is None:
                ep = a["eps"][key] = {"zone": rec["zone"], "start": ts, "end": ts, "alerted": False}
            ep["end"] = ts
            if not ep["alerted"] and ts - ep["start"] >= limit - 1e-9:
                ep["alerted"] = True
                a["alerts"] += 1
                if a["first_t"] is None:
                    a["first_t"] = now

    def _arms_snapshot(self, now):
        if not self._arms_enabled:
            return None
        cal = self._arms_setup()
        start = self._gt_start

        def rel(t):
            return None if (t is None or start is None) else round(t - start, 1)

        def ab(t):
            return None if t is None else round(t, 1)

        adv = self.stats["advisories"]
        first = adv[0] if adv else None
        out = {"label": "SYNTHETIC" if not self.live else "LIVE INGEST (source not verified)",
               "true_start_s": None if start is None else round(start, 1),
               "note": ARMS_NOTE_LIVE if self.live else ARMS_NOTE,
               "ujaga": {"label": "U-Jaga!",
                         "status": "alerted" if first is not None else ("counting" if self.state == "WATCH" else "idle"),
                         "alert_t": rel(first), "alert_engine_t": ab(first), "alerts": len(adv)}}
        fresh_s = self.p["stale_after_ms"] / 1000.0
        for name, label, _ in baselines.ARMS:
            if not cal["ok"]:
                out[name] = {"label": label, "T_s": None, "status": "uncalibrated", "alert_t": None,
                             "alert_engine_t": None, "would_alert_in_s": None, "alerts": 0}
                continue
            a = self._arms_state[name]
            limit = cal["T"][name]
            would = None
            if a["first_t"] is None:
                left = [limit - (now - e["start"]) for e in a["eps"].values()
                        if not e["alerted"] and now - e["end"] <= fresh_s]
                if left:
                    would = round(max(0.0, min(left)), 1)
            out[name] = {"label": label, "T_s": limit,
                         "status": "alerted" if a["first_t"] is not None else ("counting" if would is not None else "idle"),
                         "alert_t": rel(a["first_t"]), "alert_engine_t": ab(a["first_t"]),
                         "would_alert_in_s": would, "alerts": a["alerts"]}
        return out

    # ------------------------------------------------------------------ pipeline stages (a view, not services)
    def _idle_stages(self):
        return [{"id": i, "label": STAGE_LABELS[i], "status": "idle", "text": "Waiting for input.", "t": None}
                for i in STAGE_IDS]

    def _stage_defs(self, now):
        """(id, status, key, text) for the seven stages, derived only from state the engine already holds.
        `key` holds the discrete part of the decision; a change of key is a transition in the trace."""
        f = self._facts or {}
        p = self.p
        inc = self.incident
        open_inc = inc is not None and inc["state"] in ("INCIDENT", "RESPONSE")
        feed = self._feed
        out = []
        # perceive
        if feed["age_ms"] is None and not f.get("cams"):
            out.append(("perceive", "idle", ("idle",), "No camera input yet."))
        elif feed["status"] == "lost":
            out.append(("perceive", "alert", ("lost",), "FEED LOST: no camera input for %.1f s." % (feed["age_ms"] / 1000.0)))
        elif feed["status"] == "stale":
            out.append(("perceive", "hold", ("stale",), "Camera feed is %.1f s old: cannot confirm the lane is clear."
                        % (feed["age_ms"] / 1000.0)))
        else:
            out.append(("perceive", "ok", ("ok",), "Tracking %d vehicle(s) from %d camera(s)%s."
                        % (f.get("n_view", 0), f.get("cams", 0),
                           "" if feed["age_ms"] is None else ", newest input %d ms old" % feed["age_ms"])))
        # detect
        via = (inc or {}).get("via")
        if open_inc:
            out.append(("detect", "alert", ("alert", via),
                        "Stationary vehicle in %s, candidate raised via %s." % (inc["zone"], via)))
        elif f.get("cand_dwell") is not None and f["cand_dwell"] >= p["watch_min_dwell_s"]:
            out.append(("detect", "hold", ("hold", "lane", bool(f.get("cand_head"))),
                        "Vehicle stationary %.0f s in access_zone%s; below the alert rules so far (queue %d of %d, "
                        "%d vehicle(s) passed it of %d)."
                        % (f["cand_dwell"], "" if f.get("cand_head") else " behind another stopped vehicle",
                           f.get("queue", 0), p["queue_min_vehicles"], f.get("passes", 0), p["bypass_min_vehicles"])))
        elif f.get("h_dwell") is not None and f["h_dwell"] >= p["watch_min_dwell_s"]:
            out.append(("detect", "hold", ("hold", "bay"),
                        "Vehicle stationary %.0f s in the handover bay (never alerts)." % f["h_dwell"]))
        elif f.get("suppressed"):
            out.append(("detect", "hold", ("hold", "stopline"),
                        "%d vehicle(s) stationary at the stop line." % f["suppressed"]))
        elif f.get("n_view") or f.get("cams"):
            out.append(("detect", "ok", ("ok",), "No stationary vehicle in the access lane."))
        else:
            out.append(("detect", "idle", ("idle",), "Waiting for input."))
        # verify
        if open_inc and inc.get("unverified"):
            out.append(("verify", "hold", ("unverified",),
                        "Raised, but the evidence is UNVERIFIED: " + ("; ".join(self._unverified_reasons) or "inputs disagree") + "."))
        elif open_inc:
            out.append(("verify", "ok", ("confirmed", via),
                        "Confirmed: guards passed, raised via %s." % via))
        elif self._active_guards:
            names = tuple(sorted(self._active_guards))
            out.append(("verify", "hold", ("hold",) + names,
                        "Held back by guard %s: %s" % (", ".join(names), self._guard_detail or "")))
        elif self.state == "UNVERIFIED":
            out.append(("verify", "hold", ("hold", "unverified"),
                        "Cannot verify: " + ("; ".join(self._unverified_reasons) or "inputs not confirmed") + "."))
        else:
            out.append(("verify", "idle", ("idle",), "Nothing to verify." +
                        (" Last guard: %s." % self.guard if self.guard else "")))
        # analyze
        if open_inc and inc.get("urgency"):
            fa = inc["factors"]
            out.append(("analyze", "ok", ("ok", inc["urgency"]),
                        "Urgency %s (score %.2f): dwell %.2f, queue %.2f, crossing %.2f, access %.2f."
                        % (inc["urgency"].upper(), inc["score"], fa.get("dwell", 0), fa.get("queue", 0),
                           fa.get("crossing", 0), fa.get("emergency_access", 0))))
        else:
            out.append(("analyze", "idle", ("idle",), "No incident to analyse."))
        # plan
        div = (inc or {}).get("diversion") if open_inc else None
        if div and div.get("proposed"):
            pr = div["proposed"]
            rej = "".join(" Rejected %s: %s." % (r["route"], r["reason"]) for r in div.get("rejected", []))
            if div.get("approved"):
                out.append(("plan", "ok", ("approved", pr["route"]), "Diversion %s approved (%s m).%s" % (pr["route"], pr["length_m"], rej)))
            else:
                out.append(("plan", "ok", ("proposed", pr["route"]),
                            "Proposed %s route (%s m).%s Needs operator approval." % (pr["route"], pr["length_m"], rej)))
        elif div:
            out.append(("plan", "hold", ("none",), "No safe diversion: hold traffic and marshal on site."))
        else:
            out.append(("plan", "idle", ("idle",), "No diversion needed."))
        # alert
        if open_inc:
            out.append(("alert", "alert", ("alert", inc["id"]),
                        "Advisory %s raised (age %.0f s), urgency %s. %s"
                        % (inc["id"], inc.get("age_s", 0.0), (inc.get("urgency") or "?").upper(),
                           "Waiting for the operator." if inc["state"] == "INCIDENT" else "Response under way.")))
        elif inc is not None and inc["state"] == "CLEARED":
            out.append(("alert", "ok", ("closed", inc["id"]), "Advisory %s closed." % inc["id"]))
        elif self.state == "WATCH":
            out.append(("alert", "hold", ("hold", "watch"), "No advisory: held on WATCH."))
        elif self.state == "UNVERIFIED":
            out.append(("alert", "hold", ("hold", "unverified"), "No advisory: cannot verify. Operator must confirm."))
        elif f.get("n_view") or f.get("cams"):
            out.append(("alert", "ok", ("ok",), "No advisory raised."))
        else:
            out.append(("alert", "idle", ("idle",), "No advisory raised."))
        # human
        lh = self._last_human
        if open_inc:
            div = inc.get("diversion") or {}
            if inc["state"] == "INCIDENT" and not inc["confirmed"]:
                step, text = "confirm", "Waiting for the operator to confirm or dismiss %s." % inc["id"]
            elif inc["state"] == "INCIDENT":
                if div.get("proposed"):
                    step, text = "approve", "Confirmed. Waiting for the operator to approve diversion %s." % div["proposed"]["route"]
                else:
                    step, text = "dispatch", "Confirmed. No safe route: waiting for the operator to dispatch marshals to hold on site."
            elif not inc["marshals_dispatched"]:
                step, text = "dispatch", "Diversion approved. Waiting for the operator to dispatch marshals."
            else:
                step, text = "clear", "Marshals dispatched. Waiting for the operator to confirm the lane is clear on site."
            out.append(("human", "hold", ("hold", step), text))
        elif lh and lh["kind"] == "cleared" and inc is not None and inc["state"] == "CLEARED":
            out.append(("human", "ok", ("cleared", lh["id"]), "Lane confirmed clear by the operator."))
        elif lh and lh["kind"] == "dismissed" and self.incident is None:
            out.append(("human", "ok", ("dismissed", lh["id"]), "Advisory %s dismissed by the operator." % lh["id"]))
        elif self.state == "UNVERIFIED":
            out.append(("human", "hold", ("hold", "verify"), "Operator must confirm the lane by eye: inputs are not verified."))
        else:
            out.append(("human", "idle", ("idle",), "No operator action needed."))
        return out

    def _refresh_stages(self, now):
        defs = self._stage_defs(now)
        stages = []
        for sid, status, key, text in defs:
            key = (status,) + tuple(key)
            old = self._stage_keys.get(sid)
            if old != key:
                self._stage_keys[sid] = key
                if old is not None or status != "idle":
                    self._stage_t[sid] = round(now, 1)
                    self._trace.append({"t": round(now, 1), "stage": sid, "status": status, "text": text})
            stages.append({"id": sid, "label": STAGE_LABELS[sid], "status": status, "text": text,
                           "t": self._stage_t.get(sid)})
        self._stages = stages

    # ------------------------------------------------------------------ outputs
    def marshal(self):
        with self._lock:
            inc = self.incident
            active = bool(inc and inc["state"] == "RESPONSE" and inc["marshals_dispatched"])
            if not active:
                return {"active": False, "incident_id": None, "location": None, "urgency": None,
                        "marshal_status": None, "stand_points": [], "route": {"polyline": [], "turns": []}, "brief": ""}
            div = inc["diversion"] or {}
            pr = div.get("proposed")
            qz = self.zones.get("queue_zone")
            cz = self.zones.get(self.crossing_name)
            pts = [{"x": inc["location"]["x"], "y": inc["location"]["y"],
                    "label": "Blocked lane: attend the stopped vehicle"}]
            if qz:
                cx = geometry.polygon_center(qz["polygon"])[0]
                pts.append({"x": round(cx, 1), "y": self.stop_y, "label": "Stop line: hold approaching traffic"})
            if pr:
                x, y = pr["polyline"][0]
                pts.append({"x": x, "y": y, "label": "Diversion point: direct traffic %s" % pr["route"]})
            if cz:
                cx, cy = geometry.polygon_center(cz["polygon"])
                pts.append({"x": round(cx, 1), "y": round(cy, 1),
                            "label": "Crossing: keep pedestrian and emergency access clear"})
            route = ({"polyline": pr["polyline"], "turns": pr["turns"]} if pr else
                     {"polyline": [], "turns": ["No safe diversion. Hold traffic at the stop line and marshal on site."]})
            return {"active": True, "incident_id": inc["id"],
                    "location": {"x": inc["location"]["x"], "y": inc["location"]["y"], "zone": inc["zone"]},
                    "urgency": inc["urgency"], "marshal_status": inc.get("marshal_status"),
                    "stand_points": pts, "route": route, "brief": inc["brief"]}

    def run_stats(self):
        with self._lock:
            self._flush()
            s = self.stats
            return {"peak_state": s["peak_state"], "guards_seen": sorted(s["guards_seen"]),
                    "advisories": list(s["advisories"]), "unverified_entered": s["unverified_entered"],
                    "states_seen": sorted(s["states_seen"], key=STATE_RANK.get), "final_state": self.state}

    def _flush(self):
        if self.live or self._dirty:
            self._evaluate()

    def _video_job(self):
        fn = self.video_job_provider
        if fn is None:
            return None
        try:
            return fn()
        except Exception:  # noqa: BLE001 - a video problem must never break the snapshot
            return None

    def snapshot(self):
        with self._lock:
            self._flush()
            now = self._now()
            p = self.p
            inputs = [{k: v for k, v in i.items() if not k.startswith("_")}
                      for i in getattr(self, "_input_cache", [])]
            if self.live:
                inputs = [{k: v for k, v in i.items() if not k.startswith("_")} for i in self._inputs(now)]
            conflict_ids = set()
            if self._conflict:
                conflict_ids = {i["id"] for i in inputs}
            for i in inputs:
                if i["status"] == "fresh" and i["id"] in conflict_ids:
                    i["status"] = "conflict"
            scn = None
            if self._scn:
                scn = {"id": self._scn.get("id"), "title": self._scn.get("title"), "t": round(now, 1),
                       "duration_s": self._scn.get("duration_s"), "running": bool(self._scn.get("running")),
                       "speed": self._scn.get("speed", 1.0)}
            guard = self.guard
            if guard and self._guard_t is not None and now - self._guard_t > p["guard_hold_s"]:
                guard = None
            latency = None
            if self._gt_start is not None and self.stats["advisories"]:
                latency = round(self.stats["advisories"][0] - self._gt_start, 1)
            delays = self._ingest_delays
            inc = self.incident
            if inc is not None and inc["state"] in ("INCIDENT", "RESPONSE"):
                inc["age_s"] = round(max(0.0, now - inc["opened_t"]), 1)
            return {
                "ts": round(now, 2), "mode": "live" if self.live else "sim",
                "site_id": self.site_id,
                "label": "LIVE INGEST (source not verified)" if self.live else "SYNTHETIC",
                "tier": self._tier, "feed": dict(self._feed),
                "video_job": self._video_job(),
                "scenario": scn,
                "approach": {"speed_kmh": None if self._approach is None else round(self._approach, 1),
                             "baseline_kmh": p["baseline_speed_kmh"], "queue_len": self._queue_len,
                             "signal": self.phase,
                             "pedestrians": self._peds.get(self.crossing_name, (0, 0))[0]},
                "inputs": inputs, "vehicles": list(self._vehicles), "state": self.state,
                "guard": guard, "guard_detail": self._guard_detail if guard else None,
                "incident": self.incident, "timeline": list(self._timeline)[-50:],
                "arms_live": self._arms_snapshot(now),
                "stages": [dict(x) for x in self._stages] or self._idle_stages(),
                "trace": list(self._trace),
                "metrics": {"detection_latency_s": latency, "false_advisories": self._false_advisories,
                            "dismiss_reasons": dict(self._dismiss_reasons),
                            "network_rtt_ms": self._net["rtt_ms"], "uplink_mbps": self._net["uplink_mbps"],
                            "network_label": self._net["label"], "downlink_mbps": self._net["downlink_mbps"],
                            "ingest_delay_ms": round(sum(delays) / len(delays), 1) if delays else None,
                            **{k: self._net[k] for k in NET_EXTRA_KEYS}},
            }
