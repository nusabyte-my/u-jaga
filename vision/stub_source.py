"""Deterministic fake detections so the whole path runs with no cv2 and no model.

Vehicles are simulated in site metres on the monitored approach (they drive
south, -y), then projected to image pixels with the INVERSE of the calibration.
The pipeline then maps box bottom-centres back to metres, exactly as it does
for real detections. Everything here is SYNTHETIC.

Default story (fps 10, 45 s):
  car 1   drives straight through at 31 km/h
  car 2   enters at 3 s, stops at y=50 (inside access_zone) at about 9 s and stays
  cars 3-6 enter at 8, 13, 18 and 23 s and queue behind it in queue_zone
With id_switch=True, car 2 changes tracker id at 20 s (2 -> 102) after a short gap,
the way ByteTrack can inside a dense queue.
"""
from __future__ import annotations

import os
import random
from dataclasses import dataclass
from typing import Iterator, List, Optional

import homography
from tracking_utils import Detection, FrameData

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_CALIB = os.path.join(HERE, "sample_calib.json")

LANE_X = 43.0
ENTRY_Y = 100.0
EXIT_Y = 40.0  # stay inside the calibrated quad (sample calibration covers y 38..100)
CAR_WIDTH_M = 1.8
MIN_GAP_M = 7.0
SPEED_KMH = 31.0


@dataclass
class _Spec:
    track_id: int
    enter_t: float
    stop_y: Optional[float] = None   # stalls here and never moves again
    switch_to: Optional[int] = None  # tracker id after an id switch
    switch_t: Optional[float] = None


DEFAULT_SPECS = [
    _Spec(1, 0.0),
    _Spec(2, 3.0, stop_y=50.0, switch_to=102, switch_t=20.0),
    _Spec(3, 8.0),
    _Spec(4, 13.0),
    _Spec(5, 18.0),
    _Spec(6, 23.0),
]


def sample_calibration():
    """(H image->site, H site->image) from vision/sample_calib.json."""
    return homography.load_calib(SAMPLE_CALIB)


def site_to_box(h_inv, x: float, y: float, aspect: float = 0.8):
    """Pixel box (x1, y1, x2, y2) whose bottom-centre is the ground point (x, y)."""
    u, v = homography.apply(h_inv, x, y)
    ul, _ = homography.apply(h_inv, x - CAR_WIDTH_M / 2, y)
    ur, _ = homography.apply(h_inv, x + CAR_WIDTH_M / 2, y)
    w = abs(ur - ul)
    return (u - w / 2, v - w * aspect, u + w / 2, v)


class StubSource:
    def __init__(self, h_inv=None, fps: float = 10.0, duration_s: float = 45.0,
                 id_switch: bool = False, jitter_px: float = 0.4, seed: int = 7,
                 specs: Optional[List[_Spec]] = None):
        if h_inv is None:
            _h, h_inv = sample_calibration()
        self.h_inv = h_inv
        self.fps = float(fps)
        self.duration_s = float(duration_s)
        self.id_switch = id_switch
        self.jitter_px = jitter_px
        self.seed = seed
        self.specs = list(specs if specs is not None else DEFAULT_SPECS)

    def truth(self) -> Iterator[tuple]:
        """Yield (t, {spec index: (x, y, speed_mps)}) for each frame. Ground truth in metres."""
        dt = 1.0 / self.fps
        v = SPEED_KMH / 3.6
        ys: dict = {}
        steps = int(round(self.duration_s * self.fps))
        for i in range(steps):
            t = i * dt
            out = {}
            for k, spec in enumerate(self.specs):
                if t + 1e-9 < spec.enter_t:
                    continue
                prev = ys.get(k)
                if prev is None:
                    y_new = ENTRY_Y
                else:
                    y_new = prev - v * dt
                    if spec.stop_y is not None:
                        y_new = max(y_new, spec.stop_y)
                    # car-following: never closer than MIN_GAP_M to the nearest car ahead
                    ahead = [ys[j] for j in range(k) if j in ys and EXIT_Y < ys[j] <= prev]
                    if ahead:
                        y_new = max(y_new, max(ahead) + MIN_GAP_M)
                if y_new <= EXIT_Y:
                    ys[k] = y_new
                    continue
                speed = 0.0 if prev is None else (prev - y_new) / dt
                ys[k] = y_new
                out[k] = (LANE_X, y_new, speed)
            yield t, out

    def frames(self) -> Iterator[FrameData]:
        rng = random.Random(self.seed)
        for i, (t, state) in enumerate(self.truth()):
            dets: List[Detection] = []
            for k in sorted(state):
                spec = self.specs[k]
                x, y, _speed = state[k]
                tid = spec.track_id
                if self.id_switch and spec.switch_to is not None and spec.switch_t is not None:
                    if spec.switch_t - 0.35 < t < spec.switch_t:
                        continue  # a few frames with no box, then a new id
                    if t >= spec.switch_t:
                        tid = spec.switch_to
                x1, y1, x2, y2 = site_to_box(self.h_inv, x, y)
                dx = rng.gauss(0.0, self.jitter_px)
                dy = rng.gauss(0.0, self.jitter_px)
                dets.append(Detection(tid, (x1 + dx, y1 + dy, x2 + dx, y2 + dy), "car", 0.9))
            yield FrameData(index=i, t=t, detections=dets, image=None)
