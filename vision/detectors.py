"""Detector and frame-reader selection for vision/run_video.py.

    --detector auto|yolo|blob     auto = yolo when cv2 and ultralytics import, else blob when numpy, ffmpeg and
                                  ffprobe are present, else exit 2 with the install hint
    --reader   auto|cv2|ffmpeg    auto = cv2 when it imports, else ffmpeg

The blob detector is a CLASSICAL background-subtraction detector (vision/blob_detector.py). It is not YOLO.
"""
from __future__ import annotations

import importlib.util
import shutil
from typing import Callable, List, Optional, Tuple

DETECTORS = ("auto", "yolo", "blob")
READERS = ("auto", "cv2", "ffmpeg")
YOLO_BANNER = "DETECTOR: yolo"
BLOB_BANNER = "DETECTOR: blob (classical background subtraction, NOT YOLO)"
BLOB_BANNER_SYNTHETIC = "DETECTOR: blob (classical background subtraction, NOT YOLO, synthetic video)"
AUTO_FALLBACK = ("DETECTOR auto: cv2 and/or ultralytics are not installed, so YOLO is NOT being used. Falling back to the "
                 "classical blob detector (needs numpy and ffmpeg). Install YOLO with: pip install ultralytics opencv-python")
SYNTHETIC_LINE = "SYNTHETIC video, classical blob detector, not YOLO, not real footage"
BLOB_REAL_WARNING = ("WARNING: the classical blob detector was only ever run on synthetic clips from "
                     "tools/render_video.py. On real footage its accuracy is unknown. Treat results as a demo")


def _have(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def yolo_ready() -> bool:
    return _have("cv2") and _have("numpy") and _have("ultralytics")


def blob_ready() -> bool:
    return _have("numpy") and shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def missing_for(detector: str, reader: str = "auto") -> List[str]:
    """Names of what is missing for the requested detector (empty list when it can run)."""
    if detector == "yolo":
        return [m for m in ("cv2", "numpy", "ultralytics") if not _have(m)]
    if detector == "blob":
        out = [m for m in ("numpy",) if not _have(m)]
        out += [x for x in ("ffmpeg", "ffprobe") if shutil.which(x) is None]
        if reader == "cv2" and not _have("cv2"):
            out.append("cv2")
        return out
    # auto: nothing is missing when either detector can run
    if yolo_ready() or blob_ready():
        return []
    return sorted(set(missing_for("yolo")) | set(missing_for("blob")), key=lambda n: (n not in ("cv2", "ultralytics"), n))


def choose_detector(detector: str = "auto") -> Optional[str]:
    if detector == "auto":
        return "yolo" if yolo_ready() else ("blob" if blob_ready() else None)
    return detector


def choose_reader(reader: str = "auto", kind: str = "yolo") -> str:
    """auto: cv2 for YOLO when it imports, ffmpeg otherwise. The blob detector reads through ffmpeg unless cv2 is forced."""
    if reader == "auto":
        return "cv2" if (kind == "yolo" and _have("cv2")) else "ffmpeg"
    return reader


class _RgbToBgr:
    """Feed RGB frames (ffmpeg reader) to a tracker that expects BGR arrays (Ultralytics)."""

    def __init__(self, inner):
        self.inner = inner

    def __call__(self, frame):
        return self.inner(frame[:, :, ::-1])


class _BgrToRgbBlob:
    """Feed BGR frames (forced cv2 reader) to the blob tracker, whose background was learned from RGB frames."""
    wants_time = True

    def __init__(self, inner):
        self.inner = inner

    def __call__(self, frame, t):
        return self.inner(frame[:, :, ::-1], t)


def build_real(args, h, h_inv, make_yolo: Callable, make_cv2_source: Callable,
               log: Callable[[str], None]) -> Tuple[object, object, Optional[object], str]:
    """Returns (detector, video source, evidence backend or None for the default, detector kind).

    `make_yolo()` and `make_cv2_source()` are run_video's own constructors. Raises RuntimeError with a plain
    message when the chosen path cannot start."""
    kind = choose_detector(args.detector)
    if kind is None:
        raise RuntimeError("no detector available")
    reader = choose_reader(args.reader, kind)
    backend = None
    if reader == "ffmpeg":
        from ffmpeg_source import FfmpegSource
        vsrc = FfmpegSource(args.video, args.fps, args.max_seconds)
        import pil_evidence
        if pil_evidence.available():
            backend = pil_evidence.PilBackend()
        else:
            log("PIL is not installed, so evidence snapshots and clips cannot be written without OpenCV")
    else:
        vsrc = make_cv2_source()
    if kind == "yolo":
        det = make_yolo()
        if reader == "ffmpeg":
            det = _RgbToBgr(det)
        log(YOLO_BANNER)
        return det, vsrc, backend, kind
    import blob_detector
    from ffmpeg_source import FfmpegSource as BgReader
    if args.detector == "auto":
        log(AUTO_FALLBACK)
    log(BLOB_BANNER_SYNTHETIC if getattr(args, "footage_label", None) == "SYNTHETIC" else BLOB_BANNER)
    det = blob_detector.BlobDetector.from_video(args.video, h, h_inv, reader=BgReader)
    log("blob detector: background learned as the median of %d sampled frames from the first seconds; a vehicle "
        "already standing still in that window is invisible to it" % getattr(det, "bg_frames", 0))
    tracker = blob_detector.BlobTracker(det)
    return (_BgrToRgbBlob(tracker) if reader == "cv2" else tracker), vsrc, backend, kind
