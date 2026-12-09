"""In-process store. Stdlib only. The default, and the mirror/fallback for PgStore."""
from __future__ import annotations

import copy
import json
import threading
import time
from collections import OrderedDict, deque

from .base import (LABELS, SITE_ID, SOURCES, Store, event_t_sec, evidence_sha256, incident_fields,
                   utc_iso)

NETPROBE_LABEL_MAX = 60


class MemoryStore(Store):
    kind = "memory"

    def __init__(self, site_id=SITE_ID, max_incidents=200, max_events=500):
        self.site_id = site_id
        self.max_incidents = max_incidents
        self.max_events = max_events
        self._lock = threading.RLock()
        self._rows = OrderedDict()      # stored id -> row (insertion order = opened order)
        self._events = {}               # stored id -> [event]
        self._evidence = {}             # stored id -> [evidence]
        self._ids = {}                  # engine id (INC-001) -> stored id (restarts reuse engine ids)
        self._used = set()
        self._eval = None
        self._netprobes = deque(maxlen=200)

    # ------------------------------------------------------------ ids
    def _new_id(self, engine_id):
        base = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S", time.gmtime()), engine_id)
        sid, n = base, 1
        while sid in self._used:
            n += 1
            sid = "%s-%d" % (base, n)
        self._used.add(sid)
        return sid

    def resolve(self, incident_id):
        """Stored id for a stored id or an engine id (newest run wins), else None."""
        with self._lock:
            if incident_id in self._rows:
                return incident_id
            return self._ids.get(incident_id)

    # ------------------------------------------------------------ writes
    def incident_opened(self, incident, label, source, scenario_id):
        """Returns a copy of the new row (the PgStore uses it to build its INSERT)."""
        f = incident_fields(incident)
        src = source if source in SOURCES else "sim"
        with self._lock:
            sid = self._new_id(incident["id"])
            self._ids[incident["id"]] = sid
            now = utc_iso()
            row = {"id": sid, "scenario_id": scenario_id, "label": label if label in LABELS else "SYNTHETIC",
                   "source": src, "state": f["state"], "urgency": f["urgency"], "score": f["score"],
                   "zone": f["zone"], "loc_x": f["loc_x"], "loc_y": f["loc_y"],
                   "factors": json.loads(f["factors"]), "brief": f["brief"], "opened_at": now,
                   "confirmed_at": now if f["confirmed"] else None,
                   "approved_at": now if f["approved"] else None,
                   "dispatched_at": now if f["dispatched"] else None, "closed_at": None}
            if f["state"] in ("CLEARED", "DISMISSED"):
                row["closed_at"] = now
            self._rows[sid] = row
            self._events[sid] = []
            self._evidence[sid] = []
            while len(self._rows) > self.max_incidents:
                old, _ = self._rows.popitem(last=False)
                self._events.pop(old, None)
                self._evidence.pop(old, None)
            return dict(row)

    def incident_updated(self, incident):
        f = incident_fields(incident)
        with self._lock:
            row = self._rows.get(self._ids.get(incident["id"]))
            if row is None:
                return None
            now = utc_iso()
            row.update(state=f["state"], urgency=f["urgency"], score=f["score"], zone=f["zone"],
                       loc_x=f["loc_x"], loc_y=f["loc_y"], factors=json.loads(f["factors"]), brief=f["brief"])
            for col, flag in (("confirmed_at", "confirmed"), ("approved_at", "approved"),
                              ("dispatched_at", "dispatched")):
                if f[flag] and row[col] is None:
                    row[col] = now
            if f["state"] in ("CLEARED", "DISMISSED") and row["closed_at"] is None:
                row["closed_at"] = now
            return dict(row)

    def event_appended(self, incident_id, kind, text, t_sec, actor="system"):
        with self._lock:
            sid = self.resolve(incident_id)
            if sid is None:
                return None
            evs = self._events[sid]
            ev = {"id": len(evs) + 1, "t_sec": event_t_sec(t_sec), "at": utc_iso(), "kind": kind,
                  "actor": actor, "text": text}
            if len(evs) < self.max_events:
                evs.append(ev)
            return dict(ev, incident_id=sid)

    def evidence_added(self, incident_id, kind, uri, sha256=None):
        """Returns the sha256 recorded (computed from the evidence file when not given)."""
        if sha256 is None:
            sha256 = evidence_sha256(uri, self.evidence_dir)
        with self._lock:
            sid = self.resolve(incident_id)
            if sid is None:
                return sha256
            self._evidence[sid].append({"kind": kind, "uri": uri, "sha256": sha256, "created_at": utc_iso()})
        return sha256

    def eval_saved(self, result):
        with self._lock:
            self._eval = copy.deepcopy(result)

    def netprobe_saved(self, probe):
        with self._lock:
            self._netprobes.append(dict(probe, at=utc_iso()))

    def set_site(self, site_id, name=None):
        with self._lock:
            self.site_id = site_id

    def run_ended(self):
        """Mark incidents the operator never closed as DISMISSED, as the SQL store does."""
        with self._lock:
            now = utc_iso()
            for sid, row in self._rows.items():
                if row["state"] in ("INCIDENT", "RESPONSE"):
                    row["state"] = "DISMISSED"
                    row["closed_at"] = now
                    self._events[sid].append({"id": len(self._events[sid]) + 1, "t_sec": None, "at": now,
                                              "kind": "system", "actor": "system",
                                              "text": "Run ended before the incident was closed"})

    # ------------------------------------------------------------ reads
    def recent_incidents(self, limit=20):
        with self._lock:
            rows = list(self._rows.values())[::-1][:max(0, int(limit))]
            return [copy.deepcopy(r) for r in rows]

    def incident_events(self, incident_id):
        with self._lock:
            sid = self.resolve(incident_id)
            if sid is None:
                return None
            return [dict(e) for e in self._events[sid]]

    def last_eval(self):
        with self._lock:
            return copy.deepcopy(self._eval)

    def evidence_for(self, incident_id):
        with self._lock:
            sid = self.resolve(incident_id)
            return [dict(e) for e in self._evidence.get(sid, [])]

    def netprobes(self):
        with self._lock:
            return list(self._netprobes)
