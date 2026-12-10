"""Video upload and analysis (contract v1.2). Standard library only.

The server never imports cv2 or ultralytics. Frame extraction and analysis run in child
processes (`vision/extract_frame.py`, `vision/run_video.py`) started with shell=False and
arguments built only from validated values and server-chosen paths.

Safety rules (see docs/CONTRACT_v1.2_video_upload.md):
  * enabled only when the server is bound to a loopback address
  * the client never supplies a path, flag or command; files are footage/uploads/<16 hex><ext>
  * extension allow-list plus a loose magic-byte check, size cap checked before any body byte is read
  * one analysis job at a time, child killed on stop and on server shutdown
  * child output is untrusted text: control characters stripped, lines and buffer capped
"""
from __future__ import annotations

import collections
import datetime
import importlib.util
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from functools import lru_cache
from urllib.parse import parse_qs, urlparse, urlsplit

from . import config as config_mod

if os.name == "nt":  # no process groups on Windows: a kill-on-close job object holds the child and its children
    import ctypes
    from ctypes import wintypes

    class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, flattened
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _job_lock = threading.Lock()  # TerminateJobObject and CloseHandle never overlap, so a handle is never stale

    def _contain(proc):
        """Job for a just-started child: Stop ends its whole tree, and the server's exit (even a crash) does too."""
        # shortcut: on a Microsoft Store Python, children from outside the Python package (ffmpeg, a venv's
        # python.exe launcher) break away from the job; ffmpeg still exits when its pipe to the analyzer closes.
        # Upgrade (python.org Python, or a desktop-app-policy CreateProcess) if an analyzer child ever outlives a Stop.
        job = _k32.CreateJobObjectW(None, None)
        limits = _JobLimits(LimitFlags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if job and _k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and \
                _k32.AssignProcessToJobObject(job, int(proc._handle)):  # 9: JobObjectExtendedLimitInformation
            return job
        if job:
            _k32.CloseHandle(job)
        return None  # _signal then falls back to killing the child alone

REPO_ROOT = config_mod.REPO_ROOT
DEFAULT_UPLOAD_DIR = os.path.join(REPO_ROOT, "footage", "uploads")
RUN_VIDEO = os.path.join(REPO_ROOT, "vision", "run_video.py")
EXTRACT_FRAME = os.path.join(REPO_ROOT, "vision", "extract_frame.py")
HOMOGRAPHY_PATH = os.path.join(REPO_ROOT, "vision", "homography.py")

ALLOWED_EXT = (".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm")
LABELS = ("REAL", "STAGED", "SYNTHETIC")   # SYNTHETIC is for generated clips (tools/render_video.py): they show as T3
DETECTORS = ("auto", "yolo", "blob")
BLOB_HINT = "install ffmpeg (with ffprobe) and numpy"
BLOB_NAME = "the classical blob detector (background subtraction, NOT YOLO)"
DIRECTIONS = ("toward_camera", "away_from_camera")
INSTALL_HINT = "pip install ultralytics opencv-python"
CV2_HINT = "OpenCV is not installed. pip install opencv-python"
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")
DISABLED_REASON = ("Video upload is off because this server is reachable from other devices. "
                   "Restart with ./dev.sh (localhost only).")

DEFAULT_MAX_MB = 200.0
CHUNK = 1024 * 1024
DRAIN_LIMIT = 4 * 1024 * 1024        # bytes read and discarded after an early refusal, so the client sees the status
DRAIN_SECONDS = 5.0
UPLOAD_DEADLINE_S = 900.0            # whole upload; the socket timeout only covers each recv
MAX_PARALLEL_UPLOADS = 2
DEFAULT_QUOTA_MB = 2000.0
MIN_FREE_MB = 100
LOG_KEEP = 200                       # sanitised lines kept in memory
LOG_TAIL = 20                        # lines returned by the API
LOG_LINE = 300
NAME_MAX = 80

DEFAULTS = {"fps": 10, "max_seconds": 120, "lane_width_m": 3.5, "lane_length_m": 20.0,
            "direction": "toward_camera"}
LANE_X = 43.0     # centre of access_zone (x 38..48)
JUNCTION_Y = 44.0  # junction side of access_zone

VIDEO_ID_RE = re.compile(r"[0-9a-f]{16}")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")
_DONE_RE = re.compile(r"done:\s*(\d+)\s+frames,\s*(\d+)\s+events")


class VideoError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ------------------------------------------------------------------ pure helpers

def _load_homography():
    spec = importlib.util.spec_from_file_location("ujaga_vision_homography", HOMOGRAPHY_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@lru_cache(maxsize=1)
def homography():
    """vision/homography.py (pure Python), loaded by path so `vision/` need not be a package."""
    return _load_homography()


def sanitize_text(text, limit=LOG_LINE):
    """Untrusted text to one safe line: ANSI sequences and control or format characters removed."""
    text = _ANSI_RE.sub("", str(text)).replace("\t", " ")
    out = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    out = out.strip()
    if len(out) > limit:
        out = out[:max(0, limit - 3)] + "..."
    return out


def display_name_and_ext(raw):
    """Sanitised display name (max 80 chars, extension kept) and its allow-listed extension.

    The display name is never used as a path. Raises VideoError(415) for a missing or unsupported extension."""
    name = unicodedata.normalize("NFC", str(raw or ""))
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = name.replace("\\", "/").split("/")[-1].strip()
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED_EXT:
        raise VideoError(415, "unsupported file type; use one of: %s" % " ".join(ALLOWED_EXT))
    if len(name) > NAME_MAX:
        stem = name[:-len(ext)] if len(ext) < len(name) else ""
        name = stem[:NAME_MAX - len(ext)] + ext
    return name, ext


_MOV_ATOMS = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")


def check_magic(ext, head):
    """Loose magic-byte check for the first bytes of the body. Raises VideoError(415)."""
    ok = False
    if ext in (".mp4", ".m4v"):
        ok = len(head) >= 12 and head[4:8] == b"ftyp"
    elif ext == ".mov":
        ok = len(head) >= 12 and head[4:8] in _MOV_ATOMS
    elif ext == ".avi":
        ok = len(head) >= 12 and head[:4] == b"RIFF"
    elif ext in (".mkv", ".webm"):
        ok = len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3"
    if not ok:
        raise VideoError(415, "the file content does not look like a %s video" % ext)


def site_points(direction, width_m, length_m):
    """Site metres for the 4 image points, in the order near-left, near-right, far-right, far-left.

    The rectangle is centred on the access lane (x 43). Traffic flows toward y = 44, the junction side
    of access_zone, in both directions."""
    x0 = round(LANE_X - width_m / 2.0, 6)
    x1 = round(LANE_X + width_m / 2.0, 6)
    y_junction = JUNCTION_Y
    y_far = round(JUNCTION_Y + length_m, 6)
    if direction == "toward_camera":
        return [[x0, y_junction], [x1, y_junction], [x1, y_far], [x0, y_far]]
    if direction == "away_from_camera":
        return [[x0, y_far], [x1, y_far], [x1, y_junction], [x0, y_junction]]
    raise ValueError("direction must be toward_camera or away_from_camera")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _in_range(body, key, lo, hi, label):
    v = body.get(key, DEFAULTS[key])
    if not _is_num(v) or not lo <= v <= hi:
        raise VideoError(400, "%s must be a number from %g to %g" % (label, lo, hi))
    return v


def validate_analyze(body, width, height):
    """Validate the analyze body against the image size. Returns a clean request dict or raises VideoError(400)."""
    if not isinstance(body, dict):
        raise VideoError(400, "body must be a JSON object")
    label = body.get("label")
    if label not in LABELS:
        raise VideoError(400, "label must be REAL, STAGED or SYNTHETIC")
    direction = body.get("direction", DEFAULTS["direction"])
    if direction not in DIRECTIONS:
        raise VideoError(400, "direction must be toward_camera or away_from_camera")
    detector = body.get("detector", "auto")
    if not isinstance(detector, str) or detector not in DETECTORS:
        raise VideoError(400, "detector must be auto, yolo or blob")
    lane_w = _in_range(body, "lane_width_m", 0.5, 30, "lane_width_m")
    lane_l = _in_range(body, "lane_length_m", 2, 200, "lane_length_m")
    max_s = _in_range(body, "max_seconds", 5, 900, "max_seconds")
    fps = _in_range(body, "fps", 2, 30, "fps")
    if body.get("auto_calib"):
        # --auto: the engine fits the calibration from the traffic itself; no marked points needed.
        # Approximate (assumed 1.8 m car width, one global scale); marked points remain the accurate path.
        return {"label": label, "direction": direction, "detector": detector, "lane_width_m": float(lane_w),
                "lane_length_m": float(lane_l), "max_seconds": float(max_s), "fps": float(fps),
                "image_points": None, "site_points": None, "auto_calib": True}
    pts = body.get("image_points")
    if not isinstance(pts, list) or len(pts) != 4:
        raise VideoError(400, "image_points must be a list of exactly 4 [x, y] points")
    clean = []
    for i, p in enumerate(pts, 1):
        if not isinstance(p, (list, tuple)) or len(p) != 2 or not all(_is_num(c) for c in p):
            raise VideoError(400, "image_points[%d] must be [x, y] with finite numbers" % i)
        x, y = float(p[0]), float(p[1])
        if not (0 <= x <= width and 0 <= y <= height):
            raise VideoError(400, "image_points[%d] is outside the image (0..%d, 0..%d)" % (i, width, height))
        clean.append([x, y])
    hom = homography()
    try:
        hom.validate_points(clean, "image_points")
    except ValueError as exc:
        raise VideoError(400, str(exc))
    site = site_points(direction, float(lane_w), float(lane_l))
    try:
        h = hom.compute_homography(clean, site)
        ws = [h[2][0] * x + h[2][1] * y + h[2][2] for x, y in clean]
        cx = sum(p[0] for p in clean) / 4.0
        cy = sum(p[1] for p in clean) / 4.0
        ws.append(h[2][0] * cx + h[2][1] * cy + h[2][2])
    except ValueError as exc:
        raise VideoError(400, "the points do not give a usable ground mapping: %s" % exc)
    if not (all(w > 0 for w in ws) or all(w < 0 for w in ws)):
        raise VideoError(400, "the marked points do not form a plausible ground rectangle; "
                              "check the corner order (near-left, near-right, far-right, far-left)")
    return {"label": label, "direction": direction, "detector": detector, "lane_width_m": float(lane_w),
            "lane_length_m": float(lane_l), "max_seconds": float(max_s), "fps": float(fps),
            "image_points": clean, "site_points": site, "auto_calib": False}


def _num_arg(v):
    return format(float(v), ".10g")


def parse_mb(value, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v) or v <= 0 or v > 100000:
        return default
    return v


def _fmt_mb(v):
    return int(v) if float(v).is_integer() else v


def is_loopback_name(host):
    host = (host or "").strip().lower()
    if host in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _utc_iso(ts=None):
    return datetime.datetime.fromtimestamp(time.time() if ts is None else ts, datetime.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ placeholder JPEG (stub mode)

_DC_BITS = (0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0)  # standard luminance DC table (JPEG Annex K)
_DC_VALS = tuple(range(12))
_AC_BITS = (1,) + (0,) * 15                                  # one code: EOB (0x00), 1 bit
_AC_VALS = (0x00,)
_GLYPHS = {
    "S": (" ####", "#    ", "#    ", " ### ", "    #", "    #", "#### "),
    "T": ("#####", "  #  ", "  #  ", "  #  ", "  #  ", "  #  ", "  #  "),
    "U": ("#   #", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "),
    "B": ("#### ", "#   #", "#   #", "#### ", "#   #", "#   #", "#### "),
}


def _huff_codes(bits, vals):
    codes, code, k = {}, 0, 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


def _scene(wb, hb):
    """Block-resolution (8 px) grey scene: a road in perspective with the word STUB. Values 0..255."""
    px = [[26] * wb for _ in range(hb)]
    top = int(hb * 0.34)
    for r in range(top, hb):
        half = 5 + (r - top) * 0.95
        c = wb / 2.0
        for x in range(wb):
            d = abs(x + 0.5 - c)
            if d <= half:
                px[r][x] = 74
            if half - 1.2 <= d <= half:
                px[r][x] = 150
        if ((r - top) // 3) % 2 == 0:
            for x in range(int(c) - 1, int(c) + 1):
                px[r][x] = 215
    scale, gap = 3, 3
    text_w = len("STUB") * (5 * scale + gap) - gap
    x0, y0 = (wb - text_w) // 2, 4
    for i, ch in enumerate("STUB"):
        gx = x0 + i * (5 * scale + gap)
        for gy, row in enumerate(_GLYPHS[ch]):
            for gxx, cell in enumerate(row):
                if cell == "#":
                    for dy in range(scale):
                        for dx in range(scale):
                            px[y0 + gy * scale + dy][gx + gxx * scale + dx] = 235
    return px


@lru_cache(maxsize=1)
def placeholder_jpeg(width=1280, height=720):
    """A valid baseline grayscale JPEG (no libraries): a fake road with the word STUB, for stub mode."""
    wb, hb = width // 8, height // 8
    scene = _scene(wb, hb)
    dc = _huff_codes(_DC_BITS, _DC_VALS)
    ac = _huff_codes(_AC_BITS, _AC_VALS)
    out = bytearray()
    acc = nbits = 0

    def put(code, length):
        nonlocal acc, nbits
        acc = (acc << length) | code
        nbits += length
        while nbits >= 8:
            nbits -= 8
            byte = (acc >> nbits) & 0xFF
            out.append(byte)
            if byte == 0xFF:
                out.append(0x00)
        acc &= (1 << nbits) - 1

    prev = 0
    for row in scene:
        for v in row:
            level = max(-128, min(127, v - 128))  # quantiser 8 on the DCT DC term (8 x level) leaves the level
            diff = level - prev
            prev = level
            cat = abs(diff).bit_length()
            put(*dc[cat])
            if cat:
                put(diff if diff > 0 else diff + (1 << cat) - 1, cat)
            put(*ac[0x00])
    if nbits:
        put((1 << (8 - nbits)) - 1, 8 - nbits)
    seg = bytearray(b"\xff\xd8")
    seg += b"\xff\xdb\x00\x43\x00" + bytes([8]) * 64
    seg += b"\xff\xc0\x00\x0b\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x01\x01\x11\x00"
    seg += b"\xff\xc4" + (2 + 1 + 16 + len(_DC_VALS)).to_bytes(2, "big") + b"\x00" + bytes(_DC_BITS) + bytes(_DC_VALS)
    seg += b"\xff\xc4" + (2 + 1 + 16 + len(_AC_VALS)).to_bytes(2, "big") + b"\x10" + bytes(_AC_BITS) + bytes(_AC_VALS)
    seg += b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    return bytes(seg + out + b"\xff\xd9")


# ------------------------------------------------------------------ the manager

class VideoManager:
    """Uploads, metadata, frames and the single analysis job. One instance per server."""

    def __init__(self, shutdown_flag, bind_host, bound_address, port, evidence_dir, stop_scenario,
                 upload_dir=None, max_mb=None, stub=None, quota_mb=None):
        self.shutdown_flag = shutdown_flag
        self.bind_host = bind_host
        self.enabled = is_loopback_name(bind_host) and is_loopback_name(bound_address)
        self.reason = None if self.enabled else DISABLED_REASON
        if stub is None:
            stub = os.environ.get("UJAGA_VIDEO_STUB", "").strip().lower() in ("1", "true")
        self.stub = bool(stub)
        self.max_mb = parse_mb(max_mb if max_mb is not None else os.environ.get("UJAGA_MAX_VIDEO_MB"),
                               DEFAULT_MAX_MB)
        self.max_bytes = int(self.max_mb * 1024 * 1024)
        self.quota_bytes = int(parse_mb(quota_mb, DEFAULT_QUOTA_MB) * 1024 * 1024)
        self.upload_dir = os.path.abspath(upload_dir or DEFAULT_UPLOAD_DIR)
        self.evidence_dir = os.path.abspath(evidence_dir)
        self.stop_scenario = stop_scenario
        addr = bound_address if bound_address else "127.0.0.1"
        self.server_url = "http://[%s]:%d" % (addr, port) if ":" in addr else "http://%s:%d" % (addr, port)
        self.run_script = RUN_VIDEO
        self.extract_script = EXTRACT_FRAME
        self._lock = threading.RLock()
        self._probe_lock = threading.Lock()
        self._upload_slots = threading.BoundedSemaphore(MAX_PARALLEL_UPLOADS)
        self._job = None

    # ---------------------------------------------------------------- capabilities and access
    @staticmethod
    def _have(module):
        try:
            return importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            return False

    def _blob_ready(self):
        return bool(self._have("numpy") and shutil.which("ffmpeg") and shutil.which("ffprobe"))

    def capabilities(self):
        cv2_ok, yolo_ok = self._have("cv2"), self._have("ultralytics")
        yolo_ready = bool(cv2_ok and yolo_ok)
        blob_ready = self._blob_ready()
        return {"enabled": self.enabled, "reason": self.reason, "loopback_only": self.enabled,
                "cv2": cv2_ok, "ultralytics": yolo_ok,
                "detectors": [{"id": "yolo", "ready": yolo_ready}, {"id": "blob", "ready": blob_ready}],
                "ready": bool(self.enabled and (yolo_ready or blob_ready or self.stub)),
                "stub": self.stub, "max_mb": _fmt_mb(self.max_mb), "extensions": list(ALLOWED_EXT),
                "install_hint": INSTALL_HINT, "defaults": dict(DEFAULTS)}

    def require_access(self, headers):
        """403 unless the feature is on and the request is plainly local and same-origin."""
        if not self.enabled:
            raise VideoError(403, self.reason)
        host_header = headers.get("Host") or ""
        try:
            host = urlsplit("//" + host_header).hostname or ""
        except ValueError:
            host = ""
        if not is_loopback_name(host):
            raise VideoError(403, "video routes answer only on localhost or 127.0.0.1")
        origin = headers.get("Origin")
        if origin:
            try:
                same = urlsplit(origin).netloc == host_header
            except ValueError:
                same = False
            if not same:
                raise VideoError(403, "cross-origin request refused")

    # ---------------------------------------------------------------- files
    def _path(self, vid, suffix):
        if not VIDEO_ID_RE.fullmatch(vid):
            raise VideoError(404, "unknown video")
        return os.path.join(self.upload_dir, vid + suffix)

    def _meta(self, vid):
        """Sidecar record of an upload, or 404. The id is validated before it touches the filesystem."""
        try:
            with open(self._path(vid, ".json"), "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            if not isinstance(meta, dict) or meta.get("id") != vid or meta.get("ext") not in ALLOWED_EXT:
                raise ValueError("bad record")
        except (OSError, ValueError):
            raise VideoError(404, "unknown video")
        if not os.path.isfile(self._path(vid, meta["ext"])):
            raise VideoError(404, "unknown video")
        return meta

    def video_path(self, vid):
        meta = self._meta(vid)
        return self._path(vid, meta["ext"]), meta

    @staticmethod
    def _public_video(meta):
        return {"id": meta["id"], "name": meta["name"], "size_mb": round(meta["size_bytes"] / 1048576.0, 2),
                "ext": meta["ext"], "uploaded_at": meta["uploaded_at"]}

    def _dir_usage(self):
        total = 0
        try:
            with os.scandir(self.upload_dir) as it:
                for e in it:
                    if e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
        except OSError:
            pass
        return total

    @staticmethod
    def _drain(handler, n):
        """Read and discard up to DRAIN_LIMIT bytes of an unwanted body so the client can read our status.

        Bounded in bytes and time; nothing is written to disk."""
        left = min(n, DRAIN_LIMIT)
        deadline = time.monotonic() + DRAIN_SECONDS
        try:
            handler.connection.settimeout(2.0)
            while left > 0 and time.monotonic() < deadline:
                chunk = handler.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
        except (OSError, AttributeError):
            pass

    # ---------------------------------------------------------------- upload
    def upload(self, handler):
        headers = handler.headers
        if headers.get("Transfer-Encoding"):
            raise VideoError(411, "Content-Length is required; chunked uploads are not supported")
        cl = headers.get("Content-Length")
        if cl is None:
            raise VideoError(411, "Content-Length is required")
        if not re.fullmatch(r"[0-9]{1,15}", cl.strip()):
            raise VideoError(400, "bad Content-Length")
        n = int(cl)
        try:
            query = parse_qs(urlparse(handler.path).query)
            name, ext = display_name_and_ext((query.get("name") or [""])[0])
        except VideoError:
            self._drain(handler, n)
            raise
        if n == 0:
            raise VideoError(400, "the upload is empty")
        if n > self.max_bytes:
            self._drain(handler, n)
            raise VideoError(413, "file too large (limit %s MB)" % _fmt_mb(self.max_mb))
        try:
            os.makedirs(self.upload_dir, mode=0o700, exist_ok=True)
            free = shutil.disk_usage(self.upload_dir).free
        except OSError:
            raise VideoError(507, "cannot write to the upload folder")
        if self._dir_usage() + n > self.quota_bytes:
            self._drain(handler, n)
            raise VideoError(507, "the upload folder is full; delete an old upload first")
        if free < n + MIN_FREE_MB * 1024 * 1024:
            self._drain(handler, n)
            raise VideoError(507, "not enough free disk space for this upload")
        if not self._upload_slots.acquire(blocking=False):
            self._drain(handler, n)
            raise VideoError(429, "too many uploads at once; wait for the current one to finish")
        try:
            return self._stream_to_disk(handler.rfile, n, name, ext)
        finally:
            self._upload_slots.release()

    def _stream_to_disk(self, rfile, n, name, ext):
        vid = secrets.token_hex(8)
        part = self._path(vid, ".part")
        final = self._path(vid, ext)
        side = self._path(vid, ".json")
        done = False
        try:
            try:
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except OSError:
                raise VideoError(507, "cannot write to the upload folder")
            deadline = time.monotonic() + UPLOAD_DEADLINE_S
            got = 0
            with os.fdopen(fd, "wb") as fh:
                while got < n:
                    try:
                        chunk = rfile.read(min(CHUNK, n - got))
                    except TimeoutError:
                        raise VideoError(408, "the upload stalled")
                    except OSError:
                        raise VideoError(400, "the connection dropped during the upload")
                    if not chunk:
                        raise VideoError(400, "the upload ended before all bytes arrived")
                    if got == 0:
                        check_magic(ext, chunk)
                    try:
                        fh.write(chunk)
                    except OSError:
                        raise VideoError(507, "cannot write to the upload folder")
                    got += len(chunk)
                    if time.monotonic() > deadline:
                        raise VideoError(408, "the upload took too long")
            meta = {"id": vid, "name": name, "ext": ext, "size_bytes": got, "uploaded_at": _utc_iso()}
            try:
                os.replace(part, final)
                with open(side, "w", encoding="utf-8") as fh:
                    json.dump(meta, fh)
            except OSError:
                raise VideoError(507, "cannot write to the upload folder")
            done = True
            return self._public_video(meta)
        finally:
            if not done:
                for p in (part, final, side):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    # ---------------------------------------------------------------- metadata and frame
    def _run_extract(self, args, timeout):
        argv = [sys.executable, self.extract_script] + args
        try:
            cp = subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, cwd=REPO_ROOT, check=False)
        except subprocess.TimeoutExpired:
            raise VideoError(504, "reading the video took too long")
        except OSError:
            raise VideoError(500, "could not start the video reader")
        if cp.returncode == 2:
            raise VideoError(501, CV2_HINT)
        if cp.returncode != 0:
            lines = [sanitize_text(x) for x in cp.stderr.decode("utf-8", "replace").splitlines()]
            lines = [x for x in lines if x]
            raise VideoError(422, "could not read this video" + (": " + lines[-1] if lines else ""))
        return cp.stdout.decode("utf-8", "replace")

    def info(self, vid):
        """width, height, fps, duration_s for an upload (cached next to it)."""
        path, _meta = self.video_path(vid)
        if self.stub:
            return {"width": 1280, "height": 720, "fps": 25, "duration_s": None}
        cache = self._path(vid, ".info.json")
        with self._probe_lock:
            try:
                with open(cache, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if self._valid_info(cached):
                    return cached
            except (OSError, ValueError):
                pass
            out = self._run_extract(["--video", path, "--info"], 30)
            try:
                data = json.loads(out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise VideoError(422, "could not read this video")
            if not self._valid_info(data):
                raise VideoError(422, "could not read this video")
            data = {k: data.get(k) for k in ("width", "height", "fps", "duration_s")}
            try:
                with open(cache, "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
            except OSError:
                pass
            return data

    @staticmethod
    def _valid_info(d):
        return (isinstance(d, dict) and all(isinstance(d.get(k), int) and not isinstance(d.get(k), bool)
                                            and 0 < d[k] <= 20000 for k in ("width", "height"))
                and (d.get("fps") is None or (_is_num(d["fps"]) and 0 < d["fps"] <= 1000))
                and (d.get("duration_s") is None or (_is_num(d["duration_s"]) and d["duration_s"] >= 0)))

    def metadata(self, vid):
        _path, meta = self.video_path(vid)
        out = self._public_video(meta)
        out.update(self.info(vid))
        out["frame_uri"] = "/api/video/%s/frame" % vid
        return out

    def frame(self, vid):
        path, _meta = self.video_path(vid)
        if self.stub:
            return placeholder_jpeg()
        cache = self._path(vid, ".jpg")
        with self._probe_lock:
            try:
                with open(cache, "rb") as fh:
                    return fh.read()
            except OSError:
                pass
            tmp = self._path(vid, ".tmp.jpg")
            try:
                self._run_extract(["--video", path, "--out", tmp], 60)
                os.replace(tmp, cache)
                with open(cache, "rb") as fh:
                    return fh.read()
            except OSError:
                raise VideoError(422, "could not extract a frame from this video")
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ---------------------------------------------------------------- delete
    def delete(self, vid):
        with self._lock:
            _path, _meta = self.video_path(vid)
            if self._job_running() and self._job["video_id"] == vid:
                raise VideoError(409, "this video is being analyzed; stop the analysis first")
            for suffix in (_meta["ext"], ".json", ".info.json", ".jpg", ".tmp.jpg", ".calib.json", ".part"):
                try:
                    os.remove(self._path(vid, suffix))
                except OSError:
                    pass

    # ---------------------------------------------------------------- jobs
    def _job_running(self):
        j = self._job
        return bool(j and j["status"] == "running")

    def snapshot_job(self):
        """Engine snapshot field. Lock-free on purpose: the engine calls it while holding its own lock."""
        j = self._job
        if not j or j["status"] != "running":
            return None
        return {"status": "running", "video_id": j["video_id"], "elapsed_s": round(time.monotonic() - j["t0"], 1)}

    def job_view(self):
        with self._lock:
            j = self._job
            if j is None:
                return {"status": "idle", "video_id": None, "label": None, "started_at": None, "elapsed_s": None,
                        "max_seconds": None, "exit_code": None, "message": "No analysis has been started.",
                        "log_tail": [], "progress": None, "stub": self.stub}
            end = j["ended"] if j["ended"] is not None else time.monotonic()
            frames = j["frames"]
            progress = None
            if frames is not None or j["events"]:
                progress = {"frames": frames, "events": j["events"]}
            return {"status": j["status"], "video_id": j["video_id"], "label": j["label"],
                    "started_at": j["started_at"], "elapsed_s": round(end - j["t0"], 1),
                    "max_seconds": j["max_seconds"], "exit_code": j["exit_code"], "message": j["message"],
                    "log_tail": list(j["log"])[-LOG_TAIL:], "progress": progress, "stub": j["stub"],
                    "detector": j.get("detector")}

    def note_events(self, events):
        """Count accepted video events while a job runs (best-effort progress)."""
        j = self._job
        if j is None or j["status"] != "running":
            return
        n = sum(1 for e in events if isinstance(e, dict) and e.get("source") == "video")
        if n:
            with self._lock:
                j["events"] += n

    def start_analysis(self, vid, body):
        path, _meta = self.video_path(vid)
        caps = self.capabilities()
        if not caps["ready"]:
            raise VideoError(409, "not ready: install ultralytics and opencv-python")
        if not isinstance(body, dict):
            raise VideoError(400, "body must be a JSON object")
        if self._job_running():
            raise VideoError(409, "an analysis is already running; stop it first")
        info = self.info(vid)
        req = validate_analyze(body, info["width"], info["height"])
        detector = self._choose_detector(req["detector"], caps, req["label"])
        calib = None
        if not req.get("auto_calib"):
            calib = self._path(vid, ".calib.json")
            try:
                with open(calib, "w", encoding="utf-8") as fh:
                    json.dump({"image_points": req["image_points"], "site_points": req["site_points"]}, fh)
            except OSError:
                raise VideoError(507, "cannot write to the upload folder")
        argv = [sys.executable, self.run_script]
        if self.stub:
            argv += ["--stub"]  # fake detections; the sample calibration is used because the stub only needs a consistent mapping
        elif req.get("auto_calib"):
            argv += ["--video", path, "--auto", "--detector", detector]
        else:
            argv += ["--video", path, "--calib", calib, "--detector", detector]
        argv += ["--server", self.server_url, "--fps", _num_arg(req["fps"]),
                 "--max-seconds", _num_arg(req["max_seconds"]), "--footage-label", req["label"],
                 "--evidence-dir", self.evidence_dir]
        self._start_process(argv, vid, req["label"], req["max_seconds"], detector=detector)
        return self.job_view()

    def _choose_detector(self, requested, caps, label="SYNTHETIC"):
        """'auto' -> yolo when both its packages exist. The classical blob detector is only auto-selected for
        SYNTHETIC clips: its thresholds were set on our own renders, so on REAL or STAGED footage it must be
        chosen explicitly, never silently. An explicit choice must be ready."""
        ready = {d["id"]: d["ready"] for d in caps["detectors"]}
        if self.stub:
            return "stub"
        if requested == "auto":
            if ready["yolo"]:
                return "yolo"
            if ready["blob"] and label == "SYNTHETIC":
                return "blob"
            if ready["blob"]:
                raise VideoError(409, "not ready: real or staged footage needs YOLO (pip install ultralytics "
                                      "opencv-python). The classical blob detector was tuned on synthetic video only; "
                                      "choose it explicitly if you want to try it anyway, results are unvalidated.")
            raise VideoError(409, "not ready: install ultralytics and opencv-python")
        if not ready[requested]:
            raise VideoError(409, "not ready: install ultralytics and opencv-python" if requested == "yolo"
                             else "not ready: the blob detector needs numpy, ffmpeg and ffprobe (%s)" % BLOB_HINT)
        return requested

    def _start_process(self, argv, video_id, label, max_seconds, detector=None):
        """Reserve the single job slot, stop any scenario, spawn the child. `argv` is built by the caller."""
        with self._lock:
            if self._job_running():
                raise VideoError(409, "an analysis is already running; stop it first")
            if self.stub:
                running = "Analyzing (STUB: fake detections, not your video)."
            elif detector == "blob":
                running = "Analyzing the video with %s. It is a classical detector, not YOLO." % BLOB_NAME
            elif detector == "yolo":
                running = "Analyzing the video with YOLO."
            else:
                running = "Analyzing the video."
            job = {"status": "running", "video_id": video_id, "label": label, "started_at": _utc_iso(),
                   "t0": time.monotonic(), "ended": None, "max_seconds": max_seconds, "exit_code": None,
                   "message": running, "detector": detector,
                   "log": collections.deque(maxlen=LOG_KEEP), "frames": None, "events": 0, "stub": self.stub,
                   "proc": None, "stop_requested": False, "done": threading.Event()}
            self._job = job
        try:
            self.stop_scenario()  # live events are refused while a scenario replays
            env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL" and not k.startswith("UJAGA_")}
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            with self._lock:
                if self.shutdown_flag.is_set():
                    raise VideoError(503, "the server is shutting down")
                if job["stop_requested"]:  # Stop arrived while stop_scenario() ran, before there was a child to kill
                    job["status"], job["message"], job["ended"] = "stopped", "Analysis stopped.", time.monotonic()
                    job["done"].set()
                    return
                proc = subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, cwd=REPO_ROOT, env=env, close_fds=True,
                                        start_new_session=True)
                if os.name == "nt":
                    proc.win_job = _contain(proc)
                job["proc"] = proc
        except Exception as exc:
            with self._lock:
                job["status"] = "failed"
                job["ended"] = time.monotonic()
                job["message"] = exc.message if isinstance(exc, VideoError) else "could not start the analysis"
                job["done"].set()
            if isinstance(exc, VideoError):
                raise
            raise VideoError(500, "could not start the analysis")
        threading.Thread(target=self._read_output, args=(job, proc), daemon=True, name="ujaga-video-reader").start()
        threading.Thread(target=self._watch_shutdown, args=(job, proc), daemon=True, name="ujaga-video-monitor").start()

    # ---------------------------------------------------------------- child supervision
    def _read_output(self, job, proc):
        try:
            for raw in iter(lambda: proc.stdout.readline(4096), b""):
                line = sanitize_text(raw.decode("utf-8", "replace"))
                if not line:
                    continue
                m = _DONE_RE.search(line)
                with self._lock:
                    job["log"].append(line)
                    if m:
                        job["frames"], job["events"] = int(m.group(1)), max(job["events"], int(m.group(2)))
        except (OSError, ValueError):
            pass
        finally:
            try:
                code = proc.wait()
            except Exception:  # noqa: BLE001
                code = -1
            if os.name == "nt":
                with _job_lock:
                    if proc.win_job:
                        _k32.CloseHandle(proc.win_job)  # kill-on-close: nothing the child started outlives it
                        proc.win_job = None
            try:
                proc.stdout.close()
            except OSError:
                pass
            self._finish(job, code)

    def _finish(self, job, code):
        with self._lock:
            job["exit_code"] = code
            job["ended"] = time.monotonic()
            last = job["log"][-1] if job["log"] else ""
            if job["stop_requested"]:
                job["status"], job["message"] = "stopped", "Analysis stopped."
            elif code == 0:
                job["status"] = "done"
                if job["stub"]:
                    job["message"] = "Stub run finished (fake detections, not your video)."
                elif job.get("detector") == "blob":
                    job["message"] = ("Analysis finished with %s. It is a classical detector, not YOLO; "
                                      "the console shows what it found." % BLOB_NAME)
                else:
                    job["message"] = "Analysis finished. The console shows what it found."
            elif code == 2:
                job["status"] = "failed"
                job["message"] = "Missing packages or invalid options. Install with: %s" % INSTALL_HINT
                if last and "missing required package" not in last.lower():
                    job["message"] += " (last log line: %s)" % last
            else:
                job["status"] = "failed"
                if code < 0:
                    job["message"] = "The analyzer was killed (signal %d)." % -code
                elif last:
                    job["message"] = last
                else:
                    job["message"] = "The analyzer failed with exit code %d." % code
            job["done"].set()

    def _watch_shutdown(self, job, proc):
        """Kill the child when the server shuts down, whatever the request threads are doing."""
        while not job["done"].wait(0.25):
            if self.shutdown_flag.is_set():
                job["stop_requested"] = True
                self._kill(proc, grace=0.0)
                return
            if os.name == "nt" and proc.poll() is not None:
                self._signal(proc, None)  # the child is gone: end anything it left holding its output open

    @staticmethod
    def _signal(proc, sig):
        try:
            if os.name == "nt":
                with _job_lock:
                    if getattr(proc, "win_job", None) and _k32.TerminateJobObject(proc.win_job, 1):
                        return  # the child and all it started, even if it exited; on failure fall back to kill()
            if proc.poll() is not None:
                return
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, sig)  # the child leads its own session, so this reaches its children too
            else:
                proc.kill()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _kill(self, proc, grace=3.0):
        self._signal(proc, signal.SIGTERM)
        try:
            proc.wait(grace)
        except subprocess.TimeoutExpired:
            self._signal(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            try:
                proc.wait(2.0)
            except subprocess.TimeoutExpired:
                pass

    def stop(self):
        with self._lock:
            j = self._job
            if not j or j["status"] != "running":
                return self.job_view()
            j["stop_requested"] = True
            proc = j["proc"]
        if proc is not None:
            self._kill(proc, grace=3.0)
            j["done"].wait(3.0)
        return self.job_view()

    def shutdown(self):
        """Called from the server's shutdown(): the child must not outlive the server."""
        j = self._job
        if j and j["status"] == "running":
            j["stop_requested"] = True
            if j["proc"] is not None:
                self._kill(j["proc"], grace=1.0)
                j["done"].wait(2.0)


# ------------------------------------------------------------------ routing

def route(mgr, h, method, path):
    """Handle /api/video/*. `h` is the request handler. Raises VideoError for any error status."""
    sub = path[len("/api/video"):]
    if sub == "/capabilities":
        if method != "GET":
            raise VideoError(405, "method not allowed")
        return h._send_json(200, mgr.capabilities())
    h._no_cors = True  # uploaded footage must not be readable cross-site
    mgr.require_access(h.headers)
    if sub == "/upload":
        if method != "POST":
            raise VideoError(405, "method not allowed")
        return h._send_json(200, {"ok": True, "video": mgr.upload(h)})
    if sub == "/job":
        if method != "GET":
            raise VideoError(405, "method not allowed")
        return h._send_json(200, mgr.job_view())
    if sub == "/stop":
        if method != "POST":
            raise VideoError(405, "method not allowed")
        h._json_body()
        return h._send_json(200, {"ok": True, "job": mgr.stop()})
    m = re.fullmatch(r"/([0-9a-f]{16})(/frame|/analyze|/delete)?", sub)
    if not m:
        raise VideoError(404, "no such endpoint")
    vid, tail = m.group(1), m.group(2)
    if tail is None:
        if method != "GET":
            raise VideoError(405, "method not allowed")
        return h._send_json(200, mgr.metadata(vid))
    if tail == "/frame":
        if method != "GET":
            raise VideoError(405, "method not allowed")
        return h._send_bytes(200, "image/jpeg", mgr.frame(vid))
    if method != "POST":
        raise VideoError(405, "method not allowed")
    if tail == "/analyze":
        body = h._json_body(required=True)
        job = mgr.start_analysis(vid, body)
        return h._send_json(200, {"ok": True, "job": job})
    h._json_body()
    mgr.delete(vid)
    return h._send_json(200, {"ok": True})
