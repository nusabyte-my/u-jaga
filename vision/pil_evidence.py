"""Evidence backend that needs no OpenCV: PIL for the annotated JPEG snapshot, ffmpeg for the 6 s MP4 clip.

Same interface as evidence.Cv2Backend (`write_snapshot`, `write_clip`). Frames are uint8 RGB arrays, as
produced by vision/ffmpeg_source.py. Used by run_video.py when the blob detector runs without cv2.
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Sequence

ORANGE = (255, 106, 0)


def available() -> bool:
    try:
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return True


class PilBackend:
    def __init__(self, max_clip_width: int = 960):
        self.max_clip_width = max_clip_width

    def _draw(self, frame, ann: dict):
        from PIL import Image, ImageDraw
        img = Image.fromarray(frame).convert("RGB")
        d = ImageDraw.Draw(img)
        for name, pts in ann.get("zones", {}).items():
            xy = [(float(x), float(y)) for x, y in pts]
            d.line(xy + [xy[0]], fill=(200, 200, 200), width=1)
            d.text((xy[0][0] + 4, xy[0][1] + 4), name, fill=(220, 220, 220))
        box = ann.get("box")
        if box:
            x1, y1, x2, y2 = [float(v) for v in box]
            d.rectangle([x1, y1, x2, y2], outline=ORANGE, width=2)
            if ann.get("label"):
                d.text((x1, max(2.0, y1 - 14)), ann["label"], fill=ORANGE)
        d.text((8, 6), "U-Jaga! | footage: %s" % ann.get("footage_label", "UNLABELLED"), fill=(255, 255, 255))
        return img

    def write_snapshot(self, path: str, frame, ann: dict) -> bool:
        try:
            self._draw(frame, ann).save(path, "JPEG", quality=85)
        except (OSError, ValueError):
            return False
        return True

    def write_clip(self, path: str, frames: Sequence[object], fps: float, ann: dict) -> bool:
        import numpy as np
        exe = shutil.which("ffmpeg")
        if not frames or exe is None:
            return False
        h0, w0 = frames[0].shape[:2]
        scale = min(1.0, self.max_clip_width / float(w0))
        w, h = int(w0 * scale) // 2 * 2, int(h0 * scale) // 2 * 2
        cmd = [exe, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (w, h),
               "-r", "%g" % max(1.0, fps), "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", path]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # not the server's pipe
            for fr in frames:
                img = self._draw(fr, ann)
                if (w, h) != img.size:
                    img = img.resize((w, h))
                proc.stdin.write(np.asarray(img, dtype=np.uint8).tobytes())
            proc.stdin.close()
            return proc.wait(timeout=60) == 0
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
