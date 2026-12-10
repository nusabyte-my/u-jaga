"""Scene auto-fit and signal autodetection for run_video.py --auto mode. Pure Python, no numpy.

    h, h_inv, fit = fit_scene(probe_detections, anchor_site)      # calibration from the traffic itself
    phases = SignalAutodetect().update(t, readings)                # ["red"] / ["green"] at transitions

WHAT --auto DOES
  Instead of a hand-made --calib and a hand-annotated --signal-file, a probe pass runs the chosen
  detector over the clip and the scene is fitted from the vehicle motion:

  * SCALE      metres-per-pixel = 1.8 m / median car-box width. One global scale; perspective
               (far cars measure narrower) is ignored, so distances are indicative only.
  * DIRECTION  principal axis of the per-track displacements above walking speed = the direction
               traffic travels; it is mapped onto the site's -y axis (the approach drives -y in
               sim/scenarios.json).
  * ANCHOR     the track that stays stopped longest is the obstructed stop area; its position is
               mapped onto the centre of the site's critical-access zone, so every existing zone
               rule on the server keeps working with no server change. No stopped track: the
               scene centroid is anchored instead and the fit is marked "no-stop".
  The similarity transform (rotation + uniform scale + translation) is turned into a 4-point
  homography with the tested vision/homography.py solver, so the pipeline consumes it exactly
  like a hand-made calibration.

  While frames are processed, SignalAutodetect watches the pipeline's own stationary/moving
  readings and infers the signal phase: enough vehicles stopped for `confirm_s` = red; a vehicle
  that had been stopped in this red phase accelerating again = green. ANY stopped traffic reads
  as red (a queue from congestion or a parked car looks the same as a red light) — that is the
  point (the red-light guard suppresses obstruction alerts during those windows) and its honest
  limit.

Everything here is an inference, not ground truth; --calib and --signal-file stay the accurate path.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import homography
from tracking_utils import Detection

CAR_WIDTH_M = 1.8            # assumed car width for the metres-per-pixel estimate
STOP_SPEED_MS = 0.5          # probe speed below which a vehicle counts as stopped
MIN_TRACK_POINTS = 4         # probe hits a track needs before it is used
MIN_STOPPED_FRAMES = 3       # consecutive slow probe frames that count as a stop
MIN_SPEED_MS = 1.0           # displacements slower than this are jitter, not motion
MAX_TRACK_SPEED_MS = 30.0    # association allows up to this speed (108 km/h)
MAX_TRACK_GAP_S = 2.0        # a track unobserved longer than this is not resumed
PROBE_SITE_WIDTH_M = 30.0    # width of a provisional flat calibration for the blob probe


@dataclass
class SceneFit:
    metres_per_px: float
    travel_dir_px: Tuple[float, float]   # unit vector in image space pointing the way traffic travels
    anchor_px: Tuple[float, float]       # image point that maps onto the site's stop-area centre
    car_width_px: float
    n_tracks: int
    n_stopped_tracks: int
    quality: str                         # "ok", "no-motion" (default direction used) or "no-stop" (centroid anchored)


def _median(xs: Sequence[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    if n == 0:
        raise ValueError("median of an empty sequence")
    mid = n // 2
    return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def _centroid(pts: Sequence[Tuple[float, float]]) -> Tuple[float, float]:
    n = len(pts)
    return sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n


def _principal_axis(dus: List[float], dvs: List[float]) -> Optional[Tuple[float, float]]:
    """Unit eigenvector of the largest eigenvalue of the 2x2 covariance, or None when motion is isotropic.

    The sign is chosen by the MEDIAN projection of the deltas, not their mean: a few mis-associated
    detections (a queue swap) then cannot flip the direction."""
    n = len(dus)
    if n < 3:
        return None
    suu = sum(d * d for d in dus) / n
    svv = sum(d * d for d in dvs) / n
    suv = sum(a * b for a, b in zip(dus, dvs)) / n
    if abs(suv) < 1e-9 and abs(suu - svv) < 1e-9:
        return None
    if abs(suv) < 1e-9:
        axis = (1.0, 0.0) if suu >= svv else (0.0, 1.0)
    else:
        lam = (suu + svv + math.sqrt((suu - svv) ** 2 + 4.0 * suv * suv)) / 2.0
        axis = (suv, lam - suu)
        norm = math.hypot(*axis)
        if norm < 1e-12:
            return None
        axis = (axis[0] / norm, axis[1] / norm)
    proj = sorted(a * axis[0] + b * axis[1] for a, b in zip(dus, dvs))
    return axis if proj[n // 2] >= 0 else (-axis[0], -axis[1])


def _associate(collected: Sequence[tuple], mpp: float, width_px: float
               ) -> Dict[int, List[Tuple[float, float, float]]]:
    """Greedy nearest-bottom-centre association of probe boxes in pixel space. tid -> [(t, u, v), ...].

    Deliberately not CentroidTracker: its gates are tuned for metres and cannot follow a vehicle
    that crosses many pixels between probe frames. A detection matches the nearest track position
    within MAX_TRACK_SPEED_MS * dt plus one car width (a queue gap is larger than that, so
    neighbours do not absorb each other; a swap between two cars of a moving convoy is possible
    and only pollutes the direction estimate slightly)."""
    max_speed_px = MAX_TRACK_SPEED_MS / mpp
    link_px = max(2.0 * width_px, 3.0)
    active: Dict[int, Tuple[float, float, float]] = {}   # tid -> (t, u, v) of the last hit
    tracks: Dict[int, List[Tuple[float, float, float]]] = {}
    next_id = 1
    for t, dets in collected:
        pts = [d.bottom_centre() for d in dets]
        pairs = []
        for i, (u, v) in enumerate(pts):
            for tid, (lt, lu, lv) in active.items():
                dt = t - lt
                if dt <= 0 or dt > MAX_TRACK_GAP_S:
                    continue
                d = math.hypot(u - lu, v - lv)
                if d <= max_speed_px * dt + link_px:
                    pairs.append((d, tid, i))
        pairs.sort()
        used_t, used_i = set(), set()
        matched: Dict[int, int] = {}
        for _d, tid, i in pairs:
            if tid in used_t or i in used_i:
                continue
            used_t.add(tid)
            used_i.add(i)
            matched[i] = tid
        for i, (u, v) in enumerate(pts):
            tid = matched.get(i)
            if tid is None:
                tid = next_id
                next_id += 1
            tracks.setdefault(tid, []).append((t, u, v))
            active[tid] = (t, u, v)
        for tid in [tid for tid in active if tid not in used_t]:
            if t - active[tid][0] > MAX_TRACK_GAP_S:
                del active[tid]
    return {tid: hist for tid, hist in tracks.items() if len(hist) >= MIN_TRACK_POINTS}


def _stopped_anchor(tracks: Dict[int, List[Tuple[float, float, float]]], mpp: float
                    ) -> Tuple[Optional[Tuple[float, float]], int]:
    """(position of the longest stopped dwell, number of tracks that stopped at all).

    A point is stopped when both its neighbour displacements are below STOP_SPEED_MS; a run of
    MIN_STOPPED_FRAMES such points is a stop. The track with the longest total stop is the anchor:
    the vehicle that was stuck longest marks the obstructed stop area."""
    thr = STOP_SPEED_MS / mpp
    best_pos: Optional[Tuple[float, float]] = None
    best_dwell = 0.0
    n_stopped = 0
    for hist in tracks.values():
        hist = sorted(hist)
        speeds = [math.hypot(hist[i + 1][1] - hist[i][1], hist[i + 1][2] - hist[i][2]) / (hist[i + 1][0] - hist[i][0])
                  for i in range(len(hist) - 1)]
        slow = []
        for i in range(len(hist)):
            left = speeds[i - 1] if i > 0 else None
            right = speeds[i] if i < len(speeds) else None
            vals = [s for s in (left, right) if s is not None]
            slow.append(bool(vals) and max(vals) < thr)
        longest_run: List[Tuple[float, float, float]] = []
        run: List[Tuple[float, float, float]] = []
        for pt, is_slow in zip(hist, slow):
            if is_slow:
                run.append(pt)
            else:
                if len(run) > len(longest_run):
                    longest_run = run
                run = []
        if len(run) > len(longest_run):
            longest_run = run
        if len(longest_run) >= MIN_STOPPED_FRAMES:
            n_stopped += 1
            dwell = longest_run[-1][0] - longest_run[0][0]
            if dwell > best_dwell:
                best_dwell = dwell
                best_pos = _centroid([(p[1], p[2]) for p in longest_run])
    return best_pos, n_stopped


def similarity_to_homography(mpp: float, travel_dir_px: Tuple[float, float], anchor_px: Tuple[float, float],
                             region: Sequence[Tuple[float, float]], anchor_site: Tuple[float, float]
                             ) -> Tuple[homography.Matrix, homography.Matrix]:
    """(H image->site, H site->image) from a rotation+uniform-scale+translation fitted to the scene.

    `region` is the pixel bbox (x1, y1, x2, y2) of the observed detections; its corners provide the
    4 point pairs for the tested homography solver. Traffic direction maps onto the site -y axis."""
    theta = math.atan2(-1.0, 0.0) - math.atan2(travel_dir_px[1], travel_dir_px[0])
    c, s = math.cos(theta), math.sin(theta)

    def to_site(u: float, v: float) -> Tuple[float, float]:
        x, y = mpp * u, mpp * v
        return (c * x - s * y, s * x + c * y)

    ax, ay = to_site(*anchor_px)
    tx, ty = anchor_site[0] - ax, anchor_site[1] - ay

    def site(u: float, v: float) -> Tuple[float, float]:
        x, y = to_site(u, v)
        return (x + tx, y + ty)

    x1, y1, x2, y2 = region
    img_pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]   # TL, TR, BR, BL: convex in order
    site_pts = [site(u, v) for u, v in img_pts]
    h = homography.compute_homography(img_pts, site_pts)
    return h, homography.inverse(h)


def provisional_homography(width: int, height: int, anchor_site: Tuple[float, float],
                           site_width_m: float = PROBE_SITE_WIDTH_M
                           ) -> Tuple[homography.Matrix, homography.Matrix]:
    """Flat provisional calibration for the blob probe pass (blob needs *a* metric to filter blobs):
    the frame is treated as flat ground of `site_width_m` metres across, centred on the anchor."""
    s = site_width_m / max(1, width)
    cx, cy = anchor_site
    img_pts = [(0, 0), (width, 0), (width, height), (0, height)]
    site_pts = [(cx + (u - width / 2) * s, cy + (v - height / 2) * s) for u, v in img_pts]
    h = homography.compute_homography(img_pts, site_pts)
    return h, homography.inverse(h)


def polygon_centroid(pts: Sequence[Tuple[float, float]]) -> Tuple[float, float]:
    """Mean of a polygon's vertices — good enough for the (convex, few-corner) zone polygons."""
    return _centroid([(float(p[0]), float(p[1])) for p in pts])


def fit_scene(collected: Sequence[tuple], anchor_site: Tuple[float, float] = (43.0, 50.0),
              car_width_m: float = CAR_WIDTH_M
              ) -> Tuple[homography.Matrix, homography.Matrix, SceneFit]:
    """Fit the calibration from a probe pass. `collected` is [(t, [Detection, ...]), ...] in pixels.

    Returns (H image->site, H site->image, SceneFit). Raises ValueError when the clip shows no
    usable vehicle motion."""
    widths = [(d.xyxy[2] - d.xyxy[0]) for _, dets in collected for d in dets]
    if not widths:
        raise ValueError("no vehicles seen in the probe pass; --auto cannot fit a scene")
    car_width_px = _median(widths)
    mpp = car_width_m / car_width_px

    tracks = _associate(collected, mpp, car_width_px)
    if not tracks:
        raise ValueError("vehicle detections in the probe pass do not form tracks; --auto cannot fit a scene")

    min_speed_px = MIN_SPEED_MS / mpp
    dus: List[float] = []
    dvs: List[float] = []
    for hist in tracks.values():
        for (t0, u0, v0), (t1, u1, v1) in zip(hist, hist[1:]):
            dt = t1 - t0
            if dt <= 0:
                continue
            du, dv = u1 - u0, v1 - v0
            if math.hypot(du, dv) / dt > min_speed_px:
                dus.append(du)
                dvs.append(dv)
    direction = _principal_axis(dus, dvs)
    if direction is None:
        direction = (0.0, -1.0)   # default: image up is the far end, the way the approach travels
        quality = "no-motion"
    else:
        quality = "ok"

    anchor_px, n_stopped = _stopped_anchor(tracks, mpp)
    if anchor_px is None:
        all_pts = [(u, v) for hist in tracks.values() for (_, u, v) in hist]
        anchor_px = _centroid(all_pts)
        quality = "no-stop"

    xs = [p[1] for hist in tracks.values() for p in hist]
    ys = [p[2] for hist in tracks.values() for p in hist]
    x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    padx, pady = max(4.0, (x2 - x1) * 0.15), max(4.0, (y2 - y1) * 0.15)
    h, h_inv = similarity_to_homography(mpp, direction, anchor_px,
                                        (x1 - padx, y1 - pady, x2 + padx, y2 + pady), anchor_site)
    fit = SceneFit(metres_per_px=mpp, travel_dir_px=direction, anchor_px=anchor_px,
                   car_width_px=car_width_px, n_tracks=len(tracks), n_stopped_tracks=n_stopped,
                   quality=quality)
    return h, h_inv, fit


# ---------------------------------------------------------------- signal autodetection

class SignalAutodetect:
    """Infers green/red from the pipeline's stationary readings; ANY stopped traffic reads as red.

    green->red: at least `min_stopped` vehicles stationary continuously for `confirm_s`.
    red->green: a vehicle that was stationary during this red phase accelerates above `resume_kmh`
    (a fresh arrival still moving does not clear the phase).
    `min_phase_s` hysteresis keeps one transition per burst. Starts green."""

    def __init__(self, min_stopped: int = 2, confirm_s: float = 2.0, min_phase_s: float = 3.0,
                 resume_kmh: float = 3.0):
        self.min_stopped = max(1, int(min_stopped))
        self.confirm_s = float(confirm_s)
        self.min_phase_s = float(min_phase_s)
        self.resume_kmh = float(resume_kmh)
        self.phase = "green"
        self.phase_since = 0.0
        self._stop_started: Optional[float] = None
        self._red_stopped: set = set()

    def update(self, t: float, readings: Sequence[object]) -> List[str]:
        """Feed one frame's TrackReadings; return phase names changed at `t` (0 or 1 entries)."""
        out: List[str] = []
        stopped = sum(1 for r in readings if r.stationary)
        if self.phase == "green":
            if stopped >= self.min_stopped:
                if self._stop_started is None:
                    self._stop_started = t
                if (t - self._stop_started) >= self.confirm_s and (t - self.phase_since) >= self.min_phase_s:
                    self.phase = "red"
                    self.phase_since = t
                    self._stop_started = None
                    # the vehicles stopped right now are the queue this red phase must clear
                    self._red_stopped = {r.track_id for r in readings if r.stationary}
                    out.append("red")
            else:
                self._stop_started = None
        else:
            for r in readings:
                if r.stationary:
                    self._red_stopped.add(r.track_id)
            if (t - self.phase_since) >= self.min_phase_s and any(
                    getattr(r, "speed_kmh", 0.0) > self.resume_kmh and r.track_id in self._red_stopped
                    for r in readings):
                self.phase = "green"
                self.phase_since = t
                self._red_stopped = set()
                out.append("green")
        return out
