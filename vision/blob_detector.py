"""Classical blob detector: background subtraction on a fixed camera, numpy only. NOT YOLO.

    det = BlobDetector.from_video("clip.mp4", h, h_inv)      # learns the background from the first seconds
    boxes = det.detect(rgb_frame)                            # list of Box (pixel box + site-metre position)
    tracker = BlobTracker(det)                               # + vision/centroid_tracker.py -> tracking_utils.Detection

WHAT IT DOES
  1. Background = per-pixel median of frames sampled from the first `bg_seconds` of the clip (default 20 s at
     2 frames/s). Vehicles that move through that window are removed by the median.
  2. Each frame: scale by a global exposure gain, subtract, threshold the largest per-channel difference,
     close small holes and drop speckle (3x3 morphology), label connected components with our own run-length
     union-find (no scipy), keep components whose size in SITE METRES is vehicle-like, split merged blobs.
  3. A blob's ground point is the middle of its bottom edge mapped through the calibration homography, then moved
     `footprint_shift_m` (2.0 m) toward the far end (-y, away from the camera, which is behind the traffic): the
     bottom edge of a car seen from behind is its rear bumper, and the pipeline wants the vehicle's centre.

LIMITS (read before trusting a result)
  * A vehicle that is ALREADY standing still during the background window becomes part of the background and is
    never detected. A car that stops AFTER the window stays detected: the background only adapts, very slowly
    (`bg_alpha` 0.002 per frame), on pixels that are clearly background and are not near any blob, so a stopped
    vehicle is not absorbed. Its low-contrast pixels can still blend in over many minutes; clips here are minutes.
  * Camouflage: a vehicle whose colour is within the threshold of the road (grey on grey) is missed or split.
  * Occlusion: in a dense queue seen from a low angle, neighbours merge into one blob. Blobs larger than
    `split_ratio` nominal vehicles are split by area (`nominal_area_m2`); that prior was set while looking at the
    SYNTHETIC clips of tools/render_video.py and is not validated on anything else.
  * Shadows and headlights count as foreground when strong enough. Pedestrians and signs are rejected only by the
    size filter (width and area in site metres).
  * No class information: everything accepted is called "car".
"""
from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import homography as hg  # noqa: E402
from centroid_tracker import CentroidTracker  # noqa: E402
from tracking_utils import Detection  # noqa: E402

BANNER = "blob (classical background subtraction, NOT YOLO)"


# ----------------------------------------------------------------------------- image helpers

def pool(img: np.ndarray, k: int) -> np.ndarray:
    """Block-mean downscale of an (H, W, 3) array by an integer factor."""
    if k <= 1:
        return img.astype(np.float32)
    h, w = img.shape[0] // k * k, img.shape[1] // k * k
    return img[:h, :w].reshape(h // k, k, w // k, k, img.shape[2]).mean(axis=(1, 3), dtype=np.float32)


def _dilate(m: np.ndarray, r: int = 1) -> np.ndarray:
    out = m.copy()
    for _ in range(r):
        p = np.pad(out, 1)
        out = (p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
               | p[:-2, :-2] | p[:-2, 2:] | p[2:, :-2] | p[2:, 2:])
    return out


def _erode(m: np.ndarray, r: int = 1) -> np.ndarray:
    return ~_dilate(~m, r)


def label_components(mask: np.ndarray):
    """Connected components (8-neighbourhood) of a boolean image by run-length union-find.

    Returns (labels int32 with 0 = background, n). Pure numpy plus a small Python loop over runs."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    padded = np.zeros((h, w + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    d = np.diff(padded, axis=1)
    rs, cs = np.nonzero(d == 1)
    re, ce = np.nonzero(d == -1)       # same row order and count as starts; ce is the exclusive end column
    n_runs = len(rs)
    if n_runs == 0:
        return labels, 0
    parent = list(range(n_runs))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    rows = rs.tolist()
    starts = cs.tolist()
    ends = ce.tolist()
    # index of the first run of each row
    first = {}
    for i, r in enumerate(rows):
        first.setdefault(r, i)
    for i, r in enumerate(rows):
        j0 = first.get(r - 1)
        if j0 is None:
            continue
        j = j0
        while j < n_runs and rows[j] == r - 1:
            if starts[j] < ends[i] + 1 and ends[j] + 1 > starts[i]:   # touches or overlaps incl. diagonals
                a, b = find(i), find(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            if starts[j] > ends[i] + 1:
                break
            j += 1
    roots = {}
    lab_of = [0] * n_runs
    for i in range(n_runs):
        rt = find(i)
        if rt not in roots:
            roots[rt] = len(roots) + 1
        lab_of[i] = roots[rt]
    for i in range(n_runs):
        labels[rows[i], starts[i]:ends[i]] = lab_of[i]
    return labels, len(roots)


# ----------------------------------------------------------------------------- geometry in metres

class Ground:
    """Pixel <-> site metres helpers from the calibration (image->site H and site->image H_inv)."""

    def __init__(self, h, h_inv):
        self.h = np.array(h, dtype=np.float64)
        self.hi = np.array(h_inv, dtype=np.float64)

    def to_site(self, u, v):
        p = self.h @ np.array([u, v, 1.0])
        if abs(p[2]) < 1e-12:
            return None
        return float(p[0] / p[2]), float(p[1] / p[2])

    def to_pixel(self, x, y):
        p = self.hi @ np.array([x, y, 1.0])
        if abs(p[2]) < 1e-12:
            return None
        return float(p[0] / p[2]), float(p[1] / p[2])

    def px_per_m(self, x, y):
        """Local scale: pixels covered by one metre across the lane at (x, y)."""
        a = self.to_pixel(x - 0.5, y)
        b = self.to_pixel(x + 0.5, y)
        if a is None or b is None:
            return None
        s = math.hypot(a[0] - b[0], a[1] - b[1])
        return s if s > 1e-6 else None


@dataclass
class Box:
    xyxy: Tuple[float, float, float, float]     # full-resolution pixels
    x_m: float                                   # estimated vehicle centre on the ground, site metres
    y_m: float
    width_m: float
    area_m2: float                               # pixel area / (pixels per metre)^2, an "equivalent" area
    foot_px: Tuple[float, float]                 # the pixel the position was taken from (mapped back from x_m, y_m)
    split: bool = False


@dataclass
class BlobDetection(Detection):
    """tracking_utils.Detection whose bottom_centre() is the estimated footprint centre, not the box edge."""
    foot_px: Optional[Tuple[float, float]] = None

    def bottom_centre(self):
        return self.foot_px if self.foot_px is not None else super().bottom_centre()


# ----------------------------------------------------------------------------- the detector

class BlobDetector:
    def __init__(self, h, h_inv, background: np.ndarray, downscale: int = 2, threshold: float = 26.0,
                 min_width_m: float = 1.1, min_area_m2: float = 2.4, max_area_m2: float = 80.0,
                 nominal_area_m2: float = 5.6, split_ratio: float = 1.7, footprint_shift_m: float = 2.0,
                 bg_alpha: float = 0.002, adapt: bool = True):
        self.ground = Ground(h, h_inv)
        self.k = max(1, int(downscale))
        self.bg = np.array(background, dtype=np.float32)    # already at the working (pooled) resolution
        self.threshold = float(threshold)
        self.min_width_m, self.min_area_m2, self.max_area_m2 = min_width_m, min_area_m2, max_area_m2
        self.nominal_area_m2 = nominal_area_m2
        self.split_ratio = split_ratio
        self.footprint_shift_m = footprint_shift_m
        self.bg_alpha = bg_alpha
        self.adapt = adapt
        self.last_gain = 1.0
        self.last_mask_fraction = 0.0
        self._luma_idx = (slice(None, None, 4), slice(None, None, 4))

    # -- background
    @staticmethod
    def background_from_frames(frames: Iterable[np.ndarray], downscale: int = 2) -> np.ndarray:
        """Per-pixel median of the frames, at the working (pooled) resolution."""
        stack = [pool(f, downscale) for f in frames]
        if len(stack) < 3:
            raise ValueError("need at least 3 frames to learn a background (got %d)" % len(stack))
        return np.median(np.stack(stack, axis=0), axis=0).astype(np.float32)

    @classmethod
    def from_video(cls, path: str, h, h_inv, bg_seconds: float = 20.0, bg_fps: float = 2.0, downscale: int = 2,
                   reader=None, **kw):
        """Learn the background from the first `bg_seconds` of the clip.

        `reader(path, fps, max_seconds)` must return an object with .frames() (default FfmpegSource)."""
        if reader is None:
            from ffmpeg_source import FfmpegSource as reader
        src = reader(path, bg_fps, bg_seconds)
        frames = [f.image for f in src.frames()]
        bg = cls.background_from_frames(frames, downscale)
        det = cls(h, h_inv, bg, downscale=downscale, **kw)
        det.bg_frames = len(frames)
        return det

    # -- one frame
    def _foreground(self, small: np.ndarray) -> np.ndarray:
        sub = self._luma_idx
        lf = small[sub].mean(axis=2)
        lb = self.bg[sub].mean(axis=2)
        gain = float(np.median(lf) / max(1.0, np.median(lb)))
        gain = min(1.25, max(0.8, gain))
        self.last_gain = gain
        diff = np.abs(small - self.bg * gain).max(axis=2)
        mask = diff > self.threshold
        mask = _erode(_dilate(mask, 1), 1)          # close small holes
        mask = _dilate(_erode(mask, 1), 1)          # drop speckle
        self.last_mask_fraction = float(mask.mean())
        if self.adapt:
            near = _dilate(mask, 3)
            upd = (~near) & (diff < 0.5 * self.threshold)
            if upd.any():
                self.bg[upd] += self.bg_alpha * (small[upd] / gain - self.bg[upd])
        return mask

    def detect(self, image: np.ndarray) -> List[Box]:
        small = pool(image, self.k)
        if small.shape != self.bg.shape:
            raise ValueError("frame size %s does not match the background %s" % (image.shape, self.bg.shape))
        mask = self._foreground(small)
        labels, n = label_components(mask)
        if n == 0:
            return []
        boxes: List[Box] = []
        idx = np.nonzero(labels)
        lab = labels[idx]
        order = np.argsort(lab, kind="stable")
        ys, xs, lab = idx[0][order], idx[1][order], lab[order]
        bounds = np.searchsorted(lab, np.arange(1, n + 2))
        for c in range(1, n + 1):
            a, b = bounds[c - 1], bounds[c]
            if b - a < 6:
                continue
            cy, cx = ys[a:b], xs[a:b]
            self._emit(cy, cx, boxes)
        return boxes

    def _scale_at(self, x_px, y_px):
        """(x_m, y_m, pixels per metre) of a full-resolution pixel treated as a ground point."""
        p = self.ground.to_site(x_px, y_px)
        if p is None:
            return None
        s = self.ground.px_per_m(*p)
        if s is None:
            return None
        return p[0], p[1], s

    def _emit(self, cy, cx, boxes, depth=0):
        k = self.k
        x0, x1 = int(cx.min()), int(cx.max()) + 1
        y0, y1 = int(cy.min()), int(cy.max()) + 1
        u, v = (x0 + x1) * k / 2.0, y1 * k
        sc = self._scale_at(u, v)
        if sc is None:
            return
        _, _, s = sc
        area_m2 = len(cy) * k * k / (s * s)
        width_m = (x1 - x0) * k / s
        if width_m < self.min_width_m or area_m2 < self.min_area_m2 or area_m2 > self.max_area_m2:
            return
        if depth == 0 and area_m2 > self.split_ratio * self.nominal_area_m2:
            n = min(8, max(2, int(round(area_m2 / self.nominal_area_m2))))
            for sy, sx in self._split(cy, cx, n):
                self._emit(sy, sx, boxes, depth=1)
            return
        self._add_box(boxes, x0, y0, x1, y1, area_m2, width_m, depth > 0)

    def _add_box(self, boxes, x0, y0, x1, y1, area_m2, width_m, split):
        k = self.k
        u, v = (x0 + x1) * k / 2.0, y1 * k
        p = self.ground.to_site(u, v)
        if p is None:
            return
        cx_m, cy_m = p[0], p[1] - self.footprint_shift_m
        foot = self.ground.to_pixel(cx_m, cy_m) or (u, v)
        boxes.append(Box((float(x0 * k), float(y0 * k), float(x1 * k), float(y1 * k)), cx_m, cy_m,
                         width_m, area_m2, foot, split))

    def _split(self, cy, cx, n):
        """Cut a merged blob into n pieces along its longer image axis, at equal 'metre-equivalent' area,
        nudged to the thinnest row (or column) nearby."""
        k = self.k
        vertical = (cy.max() - cy.min()) >= (cx.max() - cx.min())
        a = cy if vertical else cx
        lo, hi = int(a.min()), int(a.max()) + 1
        prof = np.bincount(a - lo, minlength=hi - lo).astype(np.float64)
        # weight each row by 1 / scale^2 so far (small) cars count as much as near (large) ones
        centre = (int(cx.mean()) if vertical else int(cy.mean())) * k
        w = np.zeros_like(prof)
        for i in range(len(prof)):
            u, v = (centre, (lo + i) * k) if vertical else ((lo + i) * k, centre)
            sc = self._scale_at(u, v)
            w[i] = prof[i] / (sc[2] ** 2) if sc else prof[i]
        cum = np.cumsum(w)
        total = cum[-1] if cum[-1] > 0 else 1.0
        cuts = []
        sm = np.convolve(prof, np.ones(3) / 3.0, mode="same")
        for j in range(1, n):
            target = int(np.searchsorted(cum, total * j / n))
            win = max(1, int(0.18 * len(prof) / n))
            lo_i, hi_i = max(1, target - win), min(len(prof) - 1, target + win + 1)
            if hi_i <= lo_i:
                cuts.append(target)
                continue
            cuts.append(lo_i + int(np.argmin(sm[lo_i:hi_i])))
        cuts = sorted(set(c for c in cuts if 0 < c < len(prof)))
        edges = [0] + cuts + [len(prof)]
        out = []
        rel = a - lo
        for s0, s1 in zip(edges, edges[1:]):
            sel = (rel >= s0) & (rel < s1)
            if sel.sum() >= 6:
                out.append((cy[sel], cx[sel]))
        return out or [(cy, cx)]


# ----------------------------------------------------------------------------- detector + tracker for run_video

class BlobTracker:
    """BlobDetector + CentroidTracker as the object run_video calls: `__call__(image, t)` -> [Detection]."""

    wants_time = True

    def __init__(self, detector: BlobDetector, tracker: Optional[CentroidTracker] = None):
        self.detector = detector
        self.tracker = tracker or CentroidTracker()
        self.frames = 0
        self.last_boxes: List[Box] = []

    def __call__(self, image: np.ndarray, t: float) -> List[Detection]:
        boxes = self.detector.detect(image)
        self.last_boxes = boxes
        self.frames += 1
        pairs = self.tracker.update(t, [(b.x_m, b.y_m) for b in boxes])
        dets = []
        for i, tid in pairs:
            b = boxes[i]
            dets.append(BlobDetection(track_id=tid, xyxy=b.xyxy, label="car", conf=1.0, foot_px=b.foot_px))
        return dets
