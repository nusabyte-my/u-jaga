"""Read video frames through ffmpeg and ffprobe, with numpy only (no OpenCV).

    src = FfmpegSource("clip.mp4", fps=10)      # same interface as run_video.VideoSource
    for frame in src.frames():                  # tracking_utils.FrameData, image = uint8 RGB (H, W, 3)
        ...

Frame time is `frame number / probed fps` (constant frame rate assumed). A clip whose average and nominal
frame rates differ (a variable-frame-rate hint) is reported by `probe()` as `vfr_suspect` and `FfmpegSource`
logs a warning: speeds and dwell times would be scaled on such a clip. Not tested on variable-frame-rate files.

Also here: `probe()` (width, height, fps, duration) and `extract_frame()` (one JPEG) for vision/extract_frame.py
when OpenCV is missing.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Iterator, Optional

try:  # numpy is only needed to read frames; probe() and extract_frame() work without it
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    from tracking_utils import FrameData
except ImportError:  # imported by file path from elsewhere
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from tracking_utils import FrameData

INSTALL_HINT = "install ffmpeg (it provides ffprobe) and numpy"


def log(msg: str) -> None:
    print(f"[ffmpeg_source] {msg}", file=sys.stderr, flush=True)


def available() -> bool:
    """True when ffmpeg, ffprobe and numpy are all present."""
    return np is not None and shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def have_ffprobe() -> bool:
    return shutil.which("ffprobe") is not None


def _rate(text) -> Optional[float]:
    try:
        a, b = str(text).split("/")
        a, b = float(a), float(b)
        return a / b if b else None
    except (ValueError, AttributeError):
        try:
            return float(text)
        except (TypeError, ValueError):
            return None


def probe(path: str, timeout: float = 30.0) -> dict:
    """{"width", "height", "fps", "duration_s", "frames", "vfr_suspect"} of the first video stream.

    Raises RuntimeError with a plain message when ffprobe is missing or cannot read the file."""
    exe = shutil.which("ffprobe")
    if exe is None:
        raise RuntimeError("ffprobe is not installed (%s)" % INSTALL_HINT)
    cmd = [exe, "-v", "error", "-select_streams", "v:0", "-count_packets",
           "-show_entries", "stream=width,height,avg_frame_rate,r_frame_rate,nb_read_packets,nb_frames,duration:format=duration",
           "-of", "json", path]
    try:
        cp = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError("reading the video took too long")
    if cp.returncode != 0:
        tail = cp.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("cannot open this video" + (": " + tail[-1][:200] if tail else ""))
    try:
        data = json.loads(cp.stdout.decode("utf-8", "replace"))
        st = data["streams"][0]
        width, height = int(st["width"]), int(st["height"])
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError("the video has no readable frames")
    if width <= 0 or height <= 0:
        raise RuntimeError("the video has no readable frames")
    avg, nominal = _rate(st.get("avg_frame_rate")), _rate(st.get("r_frame_rate"))
    fps = avg if avg and avg > 0 else nominal
    frames = None
    for key in ("nb_read_packets", "nb_frames"):
        try:
            frames = int(st[key])
            break
        except (KeyError, ValueError, TypeError):
            continue
    duration = None
    for src in (st.get("duration"), (data.get("format") or {}).get("duration")):
        try:
            duration = float(src)
            break
        except (TypeError, ValueError):
            continue
    if frames and fps and fps > 0:
        duration = frames / fps
    vfr = bool(avg and nominal and abs(avg - nominal) / max(avg, nominal) > 0.02)
    return {"width": width, "height": height, "fps": round(fps, 3) if fps and fps > 0 else None,
            "duration_s": round(duration, 2) if duration is not None else None,
            "frames": frames, "vfr_suspect": vfr}


def extract_frame(path: str, out: str, at_s: float = 0.0, timeout: float = 60.0) -> None:
    """Write one JPEG (quality about 85) of the frame at `at_s`. Raises RuntimeError on failure."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise RuntimeError("ffmpeg is not installed (%s)" % INSTALL_HINT)
    cmd = [exe, "-v", "error", "-y", "-ss", "%.3f" % max(0.0, at_s), "-i", path, "-frames:v", "1",
           "-q:v", "3", "-f", "image2", "-update", "1", out]
    try:
        cp = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError("extracting the frame took too long")
    if cp.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
        raise RuntimeError("could not read a frame from this video")


_PASSTHROUGH = None


def _passthrough_args() -> list:
    """Keep every selected frame as is: '-fps_mode passthrough' (ffmpeg 5.1+) or the older '-vsync 0'."""
    global _PASSTHROUGH
    if _PASSTHROUGH is None:
        _PASSTHROUGH = ["-vsync", "0"]
        exe = shutil.which("ffmpeg")
        if exe:
            try:
                cp = subprocess.run([exe, "-hide_banner", "-h", "full"], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=20, check=False)
                if b"-fps_mode" in cp.stdout:
                    _PASSTHROUGH = ["-fps_mode", "passthrough"]
            except (subprocess.TimeoutExpired, OSError):
                pass
    return list(_PASSTHROUGH)


class FfmpegSource:
    """Frames at about `fps` per second of source time, decoded by an ffmpeg child process.

    Attributes mirror run_video.VideoSource: `src_fps`, `step`, `fps` (effective rate), `max_seconds`.
    `frames()` yields tracking_utils.FrameData(index, t, detections=None, image=RGB uint8 array).
    Every `step`-th decoded frame is kept: t = frame_number / src_fps.
    """

    def __init__(self, path: str, fps: float, max_seconds: Optional[float] = None, start_s: float = 0.0):
        if np is None:
            raise RuntimeError("numpy is required to read frames with ffmpeg")
        info = probe(path)
        self.path = path
        self.width, self.height = info["width"], info["height"]
        self.src_fps = info["fps"] or fps
        self.info = info
        if info.get("vfr_suspect"):
            log("this clip may have a variable frame rate (average and nominal rates differ). Frame times are "
                "frame number / average fps, so speeds and dwell times can be off. Convert it to a constant "
                "rate first: ffmpeg -i in.mp4 -r 25 out.mp4")
        self.step = max(1, int(round(self.src_fps / fps)))
        self.fps = self.src_fps / self.step
        self.max_seconds = max_seconds
        self.start_s = max(0.0, float(start_s))
        self._proc = None

    def frames(self) -> Iterator[FrameData]:
        exe = shutil.which("ffmpeg")
        if exe is None:
            raise RuntimeError("ffmpeg is not installed (%s)" % INSTALL_HINT)
        w, h = self.width, self.height
        cmd = [exe, "-v", "error", "-nostdin"]
        if self.start_s > 0:
            cmd += ["-ss", "%.3f" % self.start_s]
        cmd += ["-i", self.path, "-an"]
        if self.max_seconds is not None:
            cmd += ["-t", "%.3f" % max(0.0, self.max_seconds - self.start_s)]
        vf = "select='not(mod(n\\,%d))'" % self.step if self.step > 1 else None
        if vf:
            cmd += ["-vf", vf]
        cmd += _passthrough_args() + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        first = int(round(self.start_s * self.src_fps))
        nbytes = w * h * 3
        self._proc = proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, bufsize=nbytes * 2)
        out = 0
        try:
            while True:
                buf = proc.stdout.read(nbytes)
                if len(buf) < nbytes:
                    break
                t = (first + out * self.step) / self.src_fps
                if self.max_seconds is not None and t > self.max_seconds + 1e-9:
                    break
                image = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3).copy()
                yield FrameData(index=out, t=t, detections=None, image=image)
                out += 1
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.terminate()
            try:
                err = proc.stderr.read().decode("utf-8", "replace").strip()
            except (OSError, ValueError):
                err = ""
            try:
                proc.stderr.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            if err and out == 0:
                log("ffmpeg: " + err.splitlines()[-1][:200])
