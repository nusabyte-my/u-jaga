"""Greedy nearest-centroid tracker in site metres. Pure Python, no numpy.

Used with the classical blob detector (vision/blob_detector.py), which gives boxes but no identities.

Rules (written so the ID-merge bug in docs/LOGIC_REVIEW.md cannot happen):
  * One detection belongs to at most one track and one track to at most one detection per frame
    (greedy by distance, smallest first).
  * Ids are never reused and never handed over. A detection that matches nothing gets a NEW id.
  * A track that was not seen this frame keeps its id for `persistence_s` ("coasting"). Only a detection that
    fits its motion may reclaim it: for a stationary track within `still_gate_m` of where it stood, for a moving
    one within `gate_m` of its predicted position. So a stalled car missed for a few frames gets its own id
    back, and a car passing it (a metre or more away, moving) never does.
  * A track is reported only after `confirm_hits` detections, which drops one-frame flicker.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple


class _Track:
    __slots__ = ("id", "x", "y", "vx", "vy", "last_t", "first_t", "hits", "missed_since", "speed_ms")

    def __init__(self, tid, x, y, t):
        self.id = tid
        self.x, self.y = x, y
        self.vx = self.vy = 0.0
        self.last_t = self.first_t = t
        self.hits = 1
        self.missed_since: Optional[float] = None
        self.speed_ms = 0.0

    def predict(self, t):
        dt = max(0.0, t - self.last_t)
        dt = min(dt, 1.0)  # never extrapolate far
        return self.x + self.vx * dt, self.y + self.vy * dt


class CentroidTracker:
    def __init__(self, gate_m: float = 2.5, still_gate_m: float = 0.9, persistence_s: float = 1.5,
                 confirm_hits: int = 2, still_speed_ms: float = 0.8, max_speed_ms: float = 20.0,
                 velocity_blend: float = 0.5):
        self.gate_m = gate_m
        self.still_gate_m = still_gate_m
        self.persistence_s = persistence_s
        self.confirm_hits = max(1, confirm_hits)
        self.still_speed_ms = still_speed_ms
        self.max_speed_ms = max_speed_ms
        self.blend = velocity_blend
        self._tracks: Dict[int, _Track] = {}
        self._next_id = 1
        self.created = 0

    def _gate(self, tr: _Track, dt: float) -> float:
        """Allowed distance between a detection and the track's predicted position."""
        if tr.hits < 3:
            return self.gate_m  # speed not known yet
        if tr.speed_ms <= self.still_speed_ms:
            return self.still_gate_m  # stationary: tight, independent of how long it was missed
        return min(self.gate_m, 0.8 + 0.5 * tr.speed_ms * max(dt, 0.05) + 0.6)

    def update(self, t: float, points: Sequence[Tuple[float, float]]) -> List[Tuple[int, int]]:
        """points: (x_m, y_m) per detection. Returns (detection index, track id) for confirmed, matched tracks.

        Every detection is either matched to one track or starts a new track (also returned once confirmed)."""
        # candidate pairs, smallest distance first
        pairs = []
        for tid, tr in self._tracks.items():
            px, py = tr.predict(t)
            dt = t - tr.last_t
            gate = self._gate(tr, dt)
            for i, (x, y) in enumerate(points):
                d = math.hypot(x - px, y - py)
                if d <= gate:
                    pairs.append((d, tid, i))
        pairs.sort()
        used_t, used_d = set(), set()
        matches: Dict[int, int] = {}
        for d, tid, i in pairs:
            if tid in used_t or i in used_d:
                continue
            used_t.add(tid)
            used_d.add(i)
            matches[i] = tid
        out: List[Tuple[int, int]] = []
        for i, (x, y) in enumerate(points):
            tid = matches.get(i)
            if tid is None:
                tid = self._next_id
                self._next_id += 1
                self.created += 1
                self._tracks[tid] = _Track(tid, x, y, t)
                tr = self._tracks[tid]
            else:
                tr = self._tracks[tid]
                dt = t - tr.last_t
                if dt > 1e-6:
                    vx, vy = (x - tr.x) / dt, (y - tr.y) / dt
                    sp = math.hypot(vx, vy)
                    if sp > self.max_speed_ms:
                        vx, vy = vx * self.max_speed_ms / sp, vy * self.max_speed_ms / sp
                    tr.vx = self.blend * vx + (1 - self.blend) * tr.vx
                    tr.vy = self.blend * vy + (1 - self.blend) * tr.vy
                    tr.speed_ms = math.hypot(tr.vx, tr.vy)
                tr.x, tr.y, tr.last_t = x, y, t
                tr.hits += 1
                tr.missed_since = None
            if tr.hits >= self.confirm_hits:
                out.append((i, tr.id))
        for tid in list(self._tracks):
            tr = self._tracks[tid]
            if tid in used_t or tr.last_t == t:
                continue
            if tr.missed_since is None:
                tr.missed_since = tr.last_t
            if t - tr.last_t > self.persistence_s:
                del self._tracks[tid]
        return out

    @property
    def active_ids(self) -> List[int]:
        return sorted(self._tracks)
