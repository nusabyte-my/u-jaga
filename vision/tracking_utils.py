"""Tracking helpers that need no numpy: speed, stationarity, zones, queue, id stitching.

Everything works in site metres and seconds.
"""
from __future__ import annotations

import json
import math
import os
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, Iterable, List, Optional, Sequence, Tuple

Point = Tuple[float, float]


@dataclass
class Detection:
    """One tracked box in image pixels, as produced by a tracker or the stub."""
    track_id: int
    xyxy: Tuple[float, float, float, float]
    label: str = "car"
    conf: float = 1.0

    def bottom_centre(self) -> Point:
        x1, _y1, x2, y2 = self.xyxy
        return ((x1 + x2) / 2.0, y2)


@dataclass
class FrameData:
    """One processed frame: source time in seconds from the start of the clip."""
    index: int
    t: float
    detections: List[Detection] = field(default_factory=list)
    image: object = None  # numpy array for real video, None for the stub


def detection_to_site(h, det: Detection) -> Optional[Point]:
    """Box bottom-centre (pixels) -> site metres through homography `h`.

    Returns None when the point maps to the horizon.
    """
    import homography  # local import keeps this module importable on its own
    u, v = det.bottom_centre()
    try:
        return homography.apply(h, u, v)
    except ValueError:
        return None


# ---------------------------------------------------------------- zones

DEFAULT_SITE_ID = "site-demo-01"
ROUTES_FILE = "routes.json"


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def site_catalog(path: str) -> Dict[str, dict]:
    """site_id -> {"site": site dict, "layout": layout dict} for site 1 (from `path`, a scenarios.json) and, when a
    routes.json sits next to it, every v1.4 route. Site 1 has an empty layout."""
    data = _read_json(path)
    base = data["site"]
    out = {base.get("id", DEFAULT_SITE_ID): {"site": base, "layout": {}}}
    rpath = os.path.join(os.path.dirname(os.path.abspath(path)), ROUTES_FILE)
    if os.path.exists(rpath):
        for route in _read_json(rpath).get("routes", []):
            out[route["id"]] = {"site": route["site"], "layout": route.get("layout") or {}}
    return out


def load_site(path: str, site_id: Optional[str] = None) -> Tuple[Dict[str, List[Point]], dict, dict]:
    """Return (zones name->polygon, zone_meta name->zone dict, config) from scenarios.json.

    `site_id` picks a v1.4 route's zones from the routes.json next to `path`; None or site 1's id gives site 1 (the
    default, unchanged). Thresholds (`config`) are shared by every site. Unknown id raises ValueError."""
    data = _read_json(path)
    site = data["site"]
    if site_id is not None and site_id != site.get("id", DEFAULT_SITE_ID):
        cat = site_catalog(path)
        if site_id not in cat:
            raise ValueError("unknown site %r; known: %s" % (site_id, ", ".join(cat)))
        site = cat[site_id]["site"]
    raw = site["zones"]
    zones = {name: [(float(p[0]), float(p[1])) for p in z["polygon"]] for name, z in raw.items()}
    return zones, raw, data.get("config", {})


def _on_segment(px: float, py: float, a: Point, b: Point, eps: float = 1e-9) -> bool:
    cross = (b[0] - a[0]) * (py - a[1]) - (b[1] - a[1]) * (px - a[0])
    if abs(cross) > eps * max(1.0, abs(b[0] - a[0]) + abs(b[1] - a[1])):
        return False
    return (min(a[0], b[0]) - eps <= px <= max(a[0], b[0]) + eps
            and min(a[1], b[1]) - eps <= py <= max(a[1], b[1]) + eps)


def point_in_polygon(x: float, y: float, polygon: Sequence[Point]) -> bool:
    """Ray casting. Points exactly on an edge count as inside."""
    n = len(polygon)
    if n < 3:
        return False
    for i in range(n):
        if _on_segment(x, y, polygon[i], polygon[(i + 1) % n]):
            return True
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def zone_of(x: float, y: float, zones: Dict[str, Sequence[Point]]) -> Optional[str]:
    """Name of the first zone (in dict order) containing the point, else None.

    Zones that share an edge (queue_zone / access_zone at y=56) resolve to the
    one listed first in sim/scenarios.json.
    """
    for name, poly in zones.items():
        if point_in_polygon(x, y, poly):
            return name
    return None


def zones_bounds(zones: Dict[str, Sequence[Point]], margin: float = 0.0) -> Tuple[float, float, float, float]:
    xs = [p[0] for poly in zones.values() for p in poly]
    ys = [p[1] for poly in zones.values() for p in poly]
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


# ---------------------------------------------------------------- queue

def queue_length(vehicles: Iterable[dict], queue_zone: str = "queue_zone",
                 speed_threshold_kmh: float = 5.0) -> int:
    """Vehicles inside `queue_zone` moving slower than the threshold.

    Each vehicle is a dict with `zone` and `speed_kmh` (the snapshot shape).
    Counts positions, so an id switch does not change the count.
    """
    n = 0
    for v in vehicles:
        speed = v.get("speed_kmh")
        if v.get("zone") == queue_zone and speed is not None and speed < speed_threshold_kmh:
            n += 1
    return n


# ---------------------------------------------------------------- speed / stationarity

class TrackHistory:
    """Time-ordered (t, x, y) samples for one track, trimmed to `keep_s`."""

    def __init__(self, keep_s: float = 10.0):
        self.keep_s = keep_s
        self.samples: Deque[Tuple[float, float, float]] = deque()
        self.stationary_since: Optional[float] = None

    def add(self, t: float, x: float, y: float) -> None:
        if self.samples and t <= self.samples[-1][0]:
            return  # ignore duplicate or out-of-order timestamps
        self.samples.append((t, x, y))
        while len(self.samples) > 1 and t - self.samples[0][0] > self.keep_s:
            self.samples.popleft()

    @property
    def last(self) -> Tuple[float, float, float]:
        return self.samples[-1]

    def _window(self, window_s: float) -> List[Tuple[float, float, float]]:
        t_end = self.samples[-1][0]
        return [s for s in self.samples if t_end - s[0] <= window_s + 1e-9]

    def speed_kmh(self, window_s: float = 1.5, min_span_s: float = 1.0) -> Optional[float]:
        """Net displacement over the window divided by elapsed time, in km/h.

        Returns None until the window spans at least `min_span_s` (warm-up).
        Net displacement (not path length) so position jitter does not add up.
        """
        w = self._window(window_s)
        if len(w) < 2:
            return None
        span = w[-1][0] - w[0][0]
        if span < min_span_s:
            return None
        d = math.hypot(w[-1][1] - w[0][1], w[-1][2] - w[0][2])
        return d / span * 3.6

    def is_stationary(self, window_s: float = 3.0, radius_m: float = 1.0) -> Optional[bool]:
        """True when every sample of the last `window_s` stays within `radius_m` of
        their mean position. None when the history does not yet cover the window.
        """
        w = self._window(window_s)
        span = w[-1][0] - w[0][0] if w else 0.0
        if len(w) < 2 or span < 0.9 * window_s:
            return None
        cx = sum(s[1] for s in w) / len(w)
        cy = sum(s[2] for s in w) / len(w)
        return max(math.hypot(s[1] - cx, s[2] - cy) for s in w) <= radius_m


def smoothed_speed_kmh(samples: Sequence[Tuple[float, float, float]], window_s: float = 1.5,
                       min_span_s: float = 0.5) -> Optional[float]:
    """Convenience for tests and one-off use: speed from a list of (t, x, y)."""
    h = TrackHistory(keep_s=max(window_s * 4, 10.0))
    for t, x, y in samples:
        h.add(t, x, y)
    return h.speed_kmh(window_s, min_span_s) if h.samples else None


def stationary_by_displacement(samples: Sequence[Tuple[float, float, float]],
                               window_s: float = 3.0, radius_m: float = 1.0) -> Optional[bool]:
    h = TrackHistory(keep_s=max(window_s * 4, 10.0))
    for t, x, y in samples:
        h.add(t, x, y)
    return h.is_stationary(window_s, radius_m) if h.samples else None


# ---------------------------------------------------------------- track manager

@dataclass
class TrackReading:
    track_id: int            # stable id (after stitching)
    raw_id: int              # id from the tracker
    x: float
    y: float
    speed_kmh: float         # 0.0 when stationary
    stationary: bool
    stationary_for_s: float  # seconds of continuous stationarity (0 when moving)
    zone: Optional[str] = None
    label: str = "car"
    box: Optional[Tuple[float, float, float, float]] = None


class TrackManager:
    """Turns raw (tracker id, x, y) observations into stable, smoothed readings.

    - speed: net displacement over `speed_window_s`; no reading while warming up.
    - stationary: decided from centroid displacement over `stationary_window_s`
      (all samples within `stationary_radius_m`), never from id continuity.
      A stationary vehicle reports speed 0.0 so jitter cannot cross the server's
      stationary-speed threshold.
    - id stitching: a new tracker id may inherit the stable id (and dwell) of a track
      that was stationary and vanished less than `lost_timeout_s` before the newcomer
      appeared, if it is within `stitch_radius_m` of where that track was last seen.
      The inheritance is deferred. The newcomer is held back (no reading) until it has
      been stationary for a whole `stationary_window_s`. It is released with a fresh
      stable id the moment the old raw id reappears, the newcomer moves faster than
      `stitch_max_speed_kmh`, or it turns out not to be stationary. So a stalled car that
      is merely missed for a frame, and a car overtaking it, never take its id.
    """

    def __init__(self, speed_window_s: float = 1.5, stationary_window_s: float = 3.0,
                 stationary_radius_m: float = 1.0, min_span_s: float = 1.0,
                 stitch: bool = True, stitch_radius_m: float = 2.0, lost_timeout_s: float = 3.0,
                 forget_after_s: float = 10.0, stitch_max_speed_kmh: float = 3.0):
        self.speed_window_s = speed_window_s
        self.stationary_window_s = stationary_window_s
        self.stationary_radius_m = stationary_radius_m
        self.min_span_s = min_span_s
        self.stitch = stitch
        self.stitch_radius_m = stitch_radius_m
        self.lost_timeout_s = lost_timeout_s
        self.forget_after_s = forget_after_s
        self.stitch_max_speed_kmh = stitch_max_speed_kmh
        self._raw_to_stable: Dict[int, int] = {}
        self._hist: Dict[int, TrackHistory] = {}
        self._last_seen: Dict[int, float] = {}
        self._was_stationary: Dict[int, bool] = {}
        # newcomer stable id -> (candidate old stable id, time the newcomer first appeared)
        self._pending: Dict[int, Tuple[int, float]] = {}
        self.stitched: List[Tuple[int, int]] = []  # (new raw_id, inherited stable_id), for logging

    def _new_stable_id(self, raw_id: int) -> int:
        if raw_id not in self._hist:
            return raw_id
        return max(self._hist) + 1

    def _find_stitch(self, t: float, x: float, y: float, taken: set) -> Optional[int]:
        best, best_d = None, self.stitch_radius_m
        for sid, hist in self._hist.items():
            if sid in taken or sid in self._pending or not self._was_stationary.get(sid):
                continue
            lt, lx, ly = hist.last
            if not (0.0 < t - lt <= self.lost_timeout_s):
                continue
            d = math.hypot(x - lx, y - ly)
            if d <= best_d:
                best, best_d = sid, d
        return best

    def _resolve_pending(self, sid: int, hist: TrackHistory, present: set) -> str:
        """'wait', 'release' (keep the fresh id) or 'stitch' for a newcomer awaiting a decision."""
        cand, first_seen = self._pending[sid]
        if cand not in self._hist or cand in present or self._last_seen.get(cand, -1e18) >= first_seen:
            return "release"  # the old raw id is back (or forgotten): not an id switch
        speed = hist.speed_kmh(self.speed_window_s, self.min_span_s)
        if speed is not None and speed > self.stitch_max_speed_kmh:
            return "release"  # moving: a passing car, not a stalled one that changed id
        stat = hist.is_stationary(self.stationary_window_s, self.stationary_radius_m)
        if stat is None:
            return "wait"
        return "stitch" if stat else "release"

    def update(self, t: float, observations: Iterable[Tuple[int, float, float, str, Optional[tuple]]]) -> List[TrackReading]:
        """observations: (raw_id, x, y, label, box). Returns one reading per ready track."""
        obs = list(observations)
        present = {self._raw_to_stable[o[0]] for o in obs if o[0] in self._raw_to_stable}
        readings: List[TrackReading] = []
        for raw_id, x, y, label, box in obs:
            sid = self._raw_to_stable.get(raw_id)
            if sid is None:
                cand = self._find_stitch(t, x, y, present) if self.stitch else None
                sid = self._new_stable_id(raw_id)
                self._raw_to_stable[raw_id] = sid
                present.add(sid)
                if cand is not None:
                    self._pending[sid] = (cand, t)
            hist = self._hist.setdefault(sid, TrackHistory(keep_s=max(self.stationary_window_s * 3, 10.0)))
            hist.add(t, x, y)
            self._last_seen[sid] = t
            if sid in self._pending:
                verdict = self._resolve_pending(sid, hist, present)
                if verdict == "wait":
                    continue  # held back: not yet known whether this is a new car or an id switch
                cand = self._pending.pop(sid)[0]
                if verdict == "stitch":
                    old = self._hist[cand]
                    old.samples = hist.samples  # same car: carry its samples, keep the old dwell start
                    del self._hist[sid]
                    self._last_seen.pop(sid, None)
                    self._was_stationary.pop(sid, None)
                    self._raw_to_stable[raw_id] = cand
                    self._last_seen[cand] = t
                    present.discard(sid)
                    present.add(cand)
                    self.stitched.append((raw_id, cand))
                    sid, hist = cand, old
            speed = hist.speed_kmh(self.speed_window_s, self.min_span_s)
            if speed is None:
                continue  # warming up
            stat = bool(hist.is_stationary(self.stationary_window_s, self.stationary_radius_m))
            self._was_stationary[sid] = stat
            if stat:
                if hist.stationary_since is None:
                    hist.stationary_since = t - self.stationary_window_s
                dwell = t - hist.stationary_since
            else:
                hist.stationary_since = None
                dwell = 0.0
            readings.append(TrackReading(
                track_id=sid, raw_id=raw_id, x=x, y=y,
                speed_kmh=0.0 if stat else speed, stationary=stat,
                stationary_for_s=dwell, label=label, box=box))
        self._forget(t)
        return readings

    def _forget(self, t: float) -> None:
        dead = [sid for sid, ls in self._last_seen.items() if t - ls > self.forget_after_s]
        for sid in dead:
            self._hist.pop(sid, None)
            self._last_seen.pop(sid, None)
            self._was_stationary.pop(sid, None)
            self._pending.pop(sid, None)
        if dead:
            gone = set(dead)
            self._raw_to_stable = {r: s for r, s in self._raw_to_stable.items() if s not in gone}
