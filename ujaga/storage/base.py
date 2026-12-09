"""Store interface (no-op by default) and small pure helpers shared by the stores.

Privacy (docs/PRD.md section 11): the stores keep incident rows, a text timeline, evidence
pointers, eval results and network probes. No raw video, plates, faces or per-frame tracks.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from decimal import Decimal
from urllib.parse import urlsplit, unquote

SITE_ID = "site-demo-01"          # the row seeded by db/migrations/001_init.up.sql
LABELS = ("SYNTHETIC", "STAGED", "REAL")
SOURCES = ("sim", "video", "phone")
MAX_HASH_BYTES = 64 * 1024 * 1024


class StoreUnavailable(Exception):
    """The configured store cannot be used (driver missing, database down)."""


class Store:
    """No-op store. Engine default. Subclasses override what they keep.

    Write methods must never raise into the caller and must return quickly.
    """

    kind = "none"
    evidence_dir = None   # set by the server so evidence files can be hashed

    def incident_opened(self, incident, label, source, scenario_id):
        return None

    def incident_updated(self, incident):
        return None

    def event_appended(self, incident_id, kind, text, t_sec, actor="system"):
        return None

    def evidence_added(self, incident_id, kind, uri, sha256=None):
        return None

    def eval_saved(self, result):
        return None

    def netprobe_saved(self, probe):
        return None

    def run_ended(self):
        """The engine was reset: incidents still open in the store were never closed by an operator."""
        return None

    def set_site(self, site_id, name=None):
        """The engine switched to another site (v1.4). Later incidents are filed under `site_id`."""
        return None

    def recent_incidents(self, limit=20):
        return []

    def incident_events(self, incident_id):
        """Events oldest first, or None when the incident is unknown."""
        return None

    def last_eval(self):
        return None

    def flush(self, timeout=5.0):
        return True

    def close(self, timeout=2.0):
        return None


# ---------------------------------------------------------------- pure helpers
def source_for(source, live):
    """Schema source column: sim, video or phone. Unknown values fall back by mode."""
    if source in SOURCES:
        return source
    return "video" if live else "sim"


def label_for(source, declared=None):
    """SYNTHETIC for the simulator. STAGED or REAL only when the event itself declares it.

    Anything else is SYNTHETIC, so unlabelled data is never presented as real.
    """
    if source != "sim" and declared in ("STAGED", "REAL"):
        return declared
    return "SYNTHETIC"


def incident_fields(inc):
    """Flatten an engine incident into the columns the stores keep. Pure, JSON-safe."""
    div = inc.get("diversion")
    tele = (inc.get("evidence") or {}).get("telemetry")
    loc = inc.get("location") or {}
    score = inc.get("score")
    score = 0.0 if score is None else min(1.0, max(0.0, float(score)))
    return {
        "state": inc["state"],
        "urgency": inc.get("urgency") or "low",
        "score": round(score, 3),
        "factors": json.dumps(inc.get("factors") or {}, separators=(",", ":")),
        "zone": inc.get("zone") or "unknown",
        "loc_x": float(loc.get("x", 0.0)),
        "loc_y": float(loc.get("y", 0.0)),
        "brief": inc.get("brief") or "",
        "diversion": None if div is None else json.dumps(div, separators=(",", ":")),
        "telemetry": None if not tele else json.dumps(tele, separators=(",", ":")),
        "confirmed": bool(inc.get("confirmed")),
        "approved": bool(div and div.get("approved")),
        "dispatched": bool(inc.get("marshals_dispatched")),
    }


def event_t_sec(t):
    """numeric(9,2) holds scenario time. Epoch seconds from live sources do not fit, store NULL."""
    if t is None:
        return None
    try:
        t = float(t)
    except (TypeError, ValueError):
        return None
    return round(t, 2) if abs(t) < 1e7 else None


def utc_iso(ts=None):
    ts = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".%03dZ" % int((ts % 1) * 1000)


def evidence_sha256(uri, evidence_dir):
    """sha256 of a local /evidence/<file>, or None if there is no such file."""
    if not evidence_dir or not isinstance(uri, str) or not uri.startswith("/evidence/"):
        return None
    base = os.path.realpath(evidence_dir)
    full = os.path.realpath(os.path.join(base, unquote(uri[len("/evidence/"):])))
    try:
        if os.path.commonpath([full, base]) != base or not os.path.isfile(full):
            return None
        if os.path.getsize(full) > MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with open(full, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except (OSError, ValueError):
        return None


def redact_url(url):
    """Return the URL with the password replaced. Used for every log line that mentions it."""
    try:
        parts = urlsplit(url)
        if parts.password is None:
            return url
        netloc = parts.netloc.replace(":" + parts.password + "@", ":***@", 1)
        return parts._replace(netloc=netloc).geturl()
    except ValueError:
        return "<unparseable database url>"


def scrub(text, url):
    """Remove the password (if any) from an error message."""
    try:
        pw = urlsplit(url).password
    except ValueError:
        pw = None
    text = str(text)
    return text.replace(pw, "***") if pw else text


def jsonable(v):
    """Decimal and datetime values from the database to plain JSON types."""
    if isinstance(v, Decimal):
        return float(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v
