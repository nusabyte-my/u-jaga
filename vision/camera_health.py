"""Camera health: flag a dark, covered (flat) or frozen image so its detections are not trusted."""

import numpy as np

SAMPLE_STEP = 8  # Sample every eighth pixel along each axis.
DARK_MEAN = 12  # Mean brightness below this is dark.
BLOCKED_STD = 5  # Brightness variation below this indicates a flat image.
# Frozen means bit-identical frames: a quiet lane with one stalled car still changes a little, a stuck feed does not
FROZEN_SECONDS = 10.0


class CameraHealth:
    def __init__(self) -> None:
        self.last_ok_ts: float | None = None
        self._previous: np.ndarray | None = None
        self._unchanged_since = 0.0

    def update(self, frame: np.ndarray, ts: float) -> str:
        # A floating-point copy avoids uint8 subtraction wraparound and reused frame buffers.
        sample = frame[::SAMPLE_STEP, ::SAMPLE_STEP].astype(np.float32)
        previous = self._previous
        if previous is None or not np.array_equal(sample, previous):
            self._unchanged_since = ts
        self._previous = sample

        # Average color channels per pixel so a solid color has zero brightness variation.
        brightness = sample.mean(axis=2) if sample.ndim == 3 else sample
        if brightness.mean() < DARK_MEAN:
            return "dark"
        if brightness.std() < BLOCKED_STD:
            return "blocked"
        if ts - self._unchanged_since >= FROZEN_SECONDS:
            return "frozen"
        self.last_ok_ts = ts
        return "ok"
