"""Evidence capture: a ring buffer of recent frames plus snapshot and clip writers.

The buffer and the recorder logic use no cv2, so they are tested with fake
frame objects. Only `Cv2Backend` imports cv2/numpy, and only when it writes.
Writing real JPEG/MP4 files is untested in the sandbox (cv2 is not installed).
"""
from __future__ import annotations

import os
import re
from collections import deque
from typing import Deque, Dict, List, Optional, Sequence, Tuple

import homography

ORANGE_BGR = (0, 106, 255)  # #FF6A00


class RingBuffer:
    """Keeps (ts, frame) pairs no older than `max_age_s` behind the newest one."""

    def __init__(self, max_age_s: float):
        self.max_age_s = float(max_age_s)
        self._items: Deque[Tuple[float, object]] = deque()

    def add(self, ts: float, frame: object) -> None:
        self._items.append((ts, frame))
        while self._items and ts - self._items[0][0] > self.max_age_s + 1e-9:
            self._items.popleft()

    def window(self, t_from: float, t_to: float) -> List[Tuple[float, object]]:
        return [(t, f) for t, f in self._items if t_from - 1e-9 <= t <= t_to + 1e-9]

    def __len__(self) -> int:
        return len(self._items)


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-") or "evidence"


def build_annotations(zones: Dict[str, Sequence[Tuple[float, float]]], h_inv,
                      box: Optional[Sequence[float]], label: str, footage_label: str) -> dict:
    """Zone polygons projected to pixels via the site->image homography, plus the box."""
    polys: Dict[str, List[Tuple[float, float]]] = {}
    for name, poly in zones.items():
        pts = []
        for x, y in poly:
            try:
                pts.append(homography.apply(h_inv, x, y))
            except ValueError:
                pts = []
                break
        if pts:
            polys[name] = pts
    return {"zones": polys, "box": list(box) if box else None, "label": label,
            "footage_label": footage_label}


class Cv2Backend:
    """Writes annotated JPEG snapshots and MP4 clips with OpenCV (lazy import)."""

    def __init__(self, max_clip_width: int = 960):
        self.max_clip_width = max_clip_width

    def _draw(self, frame, ann: dict):
        import cv2
        import numpy as np
        img = frame.copy()
        for name, pts in ann.get("zones", {}).items():
            arr = np.array([[int(round(x)), int(round(y))] for x, y in pts], dtype=np.int32)
            cv2.polylines(img, [arr], True, (200, 200, 200), 1, cv2.LINE_AA)
            cv2.putText(img, name, (int(arr[0][0]) + 4, int(arr[0][1]) + 16),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (220, 220, 220), 1, cv2.LINE_AA)
        box = ann.get("box")
        if box:
            x1, y1, x2, y2 = [int(round(v)) for v in box]
            cv2.rectangle(img, (x1, y1), (x2, y2), ORANGE_BGR, 2)
            if ann.get("label"):
                cv2.putText(img, ann["label"], (x1, max(14, y1 - 6)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, ORANGE_BGR, 2, cv2.LINE_AA)
        stamp = f"U-Jaga! | footage: {ann.get('footage_label', 'UNLABELLED')}"
        cv2.putText(img, stamp, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)
        return img

    def write_snapshot(self, path: str, frame, ann: dict) -> bool:
        import cv2
        return bool(cv2.imwrite(path, self._draw(frame, ann), [int(cv2.IMWRITE_JPEG_QUALITY), 85]))

    def write_clip(self, path: str, frames: Sequence[object], fps: float, ann: dict) -> bool:
        import cv2
        if not frames:
            return False
        h0, w0 = frames[0].shape[:2]
        scale = min(1.0, self.max_clip_width / float(w0))
        size = (int(w0 * scale) // 2 * 2, int(h0 * scale) // 2 * 2)
        for fourcc_name in ("avc1", "mp4v"):  # avc1 plays in browsers; mp4v is the usual fallback
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc_name), fps, size)
            if writer.isOpened():
                break
            writer.release()
        else:
            return False
        try:
            for fr in frames:
                img = self._draw(fr, ann)
                if scale != 1.0:
                    img = cv2.resize(img, size)
                writer.write(img)
        finally:
            writer.release()
        return True


class EvidenceRecorder:
    """Ring buffer + snapshot + clip. Call `add_frame` for every frame, `trigger` on an incident."""

    def __init__(self, out_dir: str, fps: float = 10.0, pre_s: float = 3.0, post_s: float = 3.0,
                 backend=None, uri_prefix: str = "/evidence"):
        self.out_dir = out_dir
        self.fps = float(fps)
        self.pre_s = float(pre_s)
        self.post_s = float(post_s)
        self.backend = backend if backend is not None else Cv2Backend()
        self.uri_prefix = uri_prefix.rstrip("/")
        self.ring = RingBuffer(self.pre_s)
        self._pending: List[dict] = []
        self.saved: List[dict] = []
        self._seq = 0

    def add_frame(self, ts: float, frame: object) -> List[str]:
        """Feed a frame. Returns clip paths finished by this frame."""
        self.ring.add(ts, frame)
        done = []
        for p in list(self._pending):
            if ts > p["trigger_ts"] and ts <= p["trigger_ts"] + self.post_s + 1e-9:
                p["frames"].append(frame)
            if ts >= p["trigger_ts"] + self.post_s - 1e-9:
                self._finish(p)
                done.append(p["clip_path"])
        return done

    def trigger(self, ts: float, frame: object, ann: dict, tag: str = "obstruction") -> dict:
        """Save the annotated snapshot now and start a clip. Returns paths and URIs.

        `uri` is the snapshot ("/evidence/<name>.jpg"), ready for a frame_ref event.
        """
        os.makedirs(self.out_dir, exist_ok=True)
        self._seq += 1
        name = safe_name(f"{tag}-{int(ts * 1000)}-{self._seq}")
        snap_path = os.path.join(self.out_dir, name + ".jpg")
        clip_path = os.path.join(self.out_dir, name + ".mp4")
        ok = self.backend.write_snapshot(snap_path, frame, ann)
        pre = [f for _t, f in self.ring.window(ts - self.pre_s, ts)]
        self._pending.append({"trigger_ts": ts, "clip_path": clip_path, "frames": pre, "ann": ann,
                              "name": name})
        info = {"name": name, "ts": ts, "snapshot_ok": bool(ok), "snapshot_path": snap_path,
                "uri": f"{self.uri_prefix}/{name}.jpg", "clip_path": clip_path,
                "clip_uri": f"{self.uri_prefix}/{name}.mp4", "clip_ok": None}
        self.saved.append(info)
        return info

    def _finish(self, p: dict) -> None:
        self._pending.remove(p)
        ok = self.backend.write_clip(p["clip_path"], p["frames"], self.fps, p["ann"])
        for info in self.saved:
            if info["name"] == p["name"]:
                info["clip_ok"] = bool(ok)

    def flush(self) -> None:
        """Write clips still waiting for post-roll frames (end of video)."""
        for p in list(self._pending):
            self._finish(p)
