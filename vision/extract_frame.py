#!/usr/bin/env python3
"""Video info and preview frame for the U-Jaga! upload flow. Imports cv2 lazily.

    python3 vision/extract_frame.py --video clip.mp4 --info
        prints one JSON line: {"width": 1280, "height": 720, "fps": 25.0, "duration_s": 12.4}
    python3 vision/extract_frame.py --video clip.mp4 --out frame.jpg [--at-s 1.0]
        writes a JPEG preview. Without --at-s: the frame at 1 s when the clip is at
        least 2 s long, otherwise the first frame.

Exit codes: 0 ok, 1 the video could not be read, 2 OpenCV missing or bad arguments.
Messages go to stderr; --info prints only the JSON line on stdout.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # ffmpeg_source lives next to this file

INSTALL_LINE = "pip install opencv-python"
FFMPEG_LINE = "or install ffmpeg (with ffprobe)"
LONG_ENOUGH_S = 2.0   # clips shorter than this use the first frame
DEFAULT_AT_S = 1.0


def log(msg: str) -> None:
    print(f"[extract_frame] {msg}", file=sys.stderr, flush=True)


def choose_frame_time(duration_s: Optional[float], at_s: Optional[float] = None) -> float:
    """Seconds into the clip to grab. Pure, so it is testable without cv2.

    An explicit `at_s` is honoured but clamped into the clip when the duration is known.
    By default: 1 s if the clip is long enough, else 0 (first frame)."""
    known = duration_s is not None and math.isfinite(duration_s) and duration_s > 0
    if at_s is not None:
        t = max(0.0, float(at_s)) if math.isfinite(float(at_s)) else 0.0
        if known:
            t = min(t, max(0.0, duration_s - 0.1))
        return t
    if known and duration_s >= LONG_ENOUGH_S:
        return DEFAULT_AT_S
    return 0.0


def load_cv2():
    try:
        import cv2  # lazy: the server and the tests never need it
    except ImportError:
        return None
    return cv2


def probe(cv2, path: str) -> dict:
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            raise RuntimeError("cannot open this video")
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
    finally:
        cap.release()
    if width <= 0 or height <= 0:
        raise RuntimeError("the video has no readable frames")
    duration = round(frames / fps, 2) if fps > 0 and frames > 0 else None
    return {"width": width, "height": height, "fps": round(fps, 3) if fps > 0 else None, "duration_s": duration}


def extract(cv2, path: str, out: str, at_s: Optional[float]) -> float:
    """Write the preview JPEG; return the second it was taken at."""
    info = probe(cv2, path)
    t = choose_frame_time(info["duration_s"], at_s)
    cap = cv2.VideoCapture(path)
    try:
        frame = None
        if t > 0:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if not ok:
                frame = None
        if frame is None:
            cap.set(cv2.CAP_PROP_POS_MSEC, 0)
            ok, frame = cap.read()
            t = 0.0
            if not ok:
                raise RuntimeError("could not read a frame from this video")
    finally:
        cap.release()
    if not cv2.imwrite(out, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85]):
        raise RuntimeError("could not write the preview image")
    return t


def _main_ffmpeg(args) -> int:
    import ffmpeg_source
    try:
        info = ffmpeg_source.probe(args.video)
        if args.info:
            out = {k: info[k] for k in ("width", "height", "fps", "duration_s")}
            print(json.dumps(out, separators=(",", ":")), flush=True)
        else:
            ffmpeg_source.extract_frame(args.video, args.out, choose_frame_time(info["duration_s"], args.at_s))
    except (RuntimeError, OSError) as exc:
        log(str(exc))
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Video info and preview frame (needs opencv-python).")
    p.add_argument("--video", required=True, help="path to the video file")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--info", action="store_true", help="print width, height, fps and duration as one JSON line")
    mode.add_argument("--out", help="write a preview JPEG to this path")
    p.add_argument("--at-s", type=float, help="second to grab (default 1.0 when the clip is long enough, else the first frame)")
    return p


def main(argv=None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse exits 2 on bad usage and 0 on --help
        return int(exc.code or 0)
    cv2 = load_cv2()
    if cv2 is None:
        # No OpenCV: ffmpeg and ffprobe can answer both questions.
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            log(f"OpenCV is not installed. {INSTALL_LINE} ({FFMPEG_LINE})")
            return 2
        return _main_ffmpeg(args)
    try:
        if args.info:
            print(json.dumps(probe(cv2, args.video), separators=(",", ":")), flush=True)
        else:
            extract(cv2, args.video, args.out, args.at_s)
    except (RuntimeError, OSError) as exc:
        log(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
