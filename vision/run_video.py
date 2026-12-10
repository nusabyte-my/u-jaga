#!/usr/bin/env python3
"""U-Jaga! vision runner: video (or stub) -> track_update events -> POST /api/ingest.

    python3 vision/run_video.py --stub --no-pace --dry-run          # stdlib only
    python3 vision/run_video.py --video clip.mp4 --calib calib.json  # needs ultralytics + opencv-python

Exit codes: 0 ok, 1 runtime failure, 2 missing dependency or bad arguments.
Events go to stdout only with --dry-run (one JSON object per line); all
messages go to stderr.
"""
from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import detectors  # noqa: E402
import homography  # noqa: E402
import tracking_utils as tu  # noqa: E402
import auto_scene  # noqa: E402
from evidence import EvidenceRecorder, build_annotations  # noqa: E402

DEFAULT_SCENARIOS = os.path.join(os.path.dirname(HERE), "sim", "scenarios.json")
DEFAULT_CLASS_NAMES = ["car", "motorcycle", "bus", "truck"]  # COCO ids 2, 3, 5, 7
COCO_VEHICLE_IDS = [2, 3, 5, 7]
INSTALL_LINE = "pip install ultralytics opencv-python"
FOOTAGE_LABELS = ("REAL", "STAGED", "SYNTHETIC")
SIGNAL_WARNING = ("WARNING: no --signal-file given, so the red-light guard is OFF. If this junction has a "
                  "traffic signal, every red-light wait can be reported as a false incident. Annotate the "
                  "signal phases with --signal-file signal.json (see vision/README.md) for signalised footage")
CAMERA_HEALTH_REASONS = {
    "dark": "low brightness",
    "blocked": "lens covered or flat image",
    "frozen": "image stopped changing",
}


def log(msg: str) -> None:
    print(f"[run_video] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="U-Jaga! video pipeline: detections to /api/ingest events.")
    p.add_argument("--video", help="path to a fixed-camera video file")
    p.add_argument("--calib", help="calib.json from vision/calibrate.py (stub defaults to vision/sample_calib.json)")
    p.add_argument("--auto", action="store_true",
                   help="autodetection mode: fit the calibration from the traffic itself (no --calib needed) and "
                        "infer the signal phase from stop-and-go (no --signal-file). Approximate; an explicit "
                        "--calib or --signal-file always wins")
    p.add_argument("--probe-fps", type=float, default=2.0,
                   help="--auto only: frame rate of the probe pass used to fit the scene (default 2)")
    p.add_argument("--server", default="http://127.0.0.1:8765", help="U-Jaga! server base URL")
    p.add_argument("--fps", type=float, default=10.0, help="processing frame rate (default 10)")
    p.add_argument("--no-pace", action="store_true", help="run as fast as possible instead of real time (testing only)")
    p.add_argument("--stub", action="store_true", help="use fake detections; needs no cv2, numpy or model")
    p.add_argument("--no-camera-health", action="store_true", help="disable camera health checks")
    p.add_argument("--model", default="yolo26n.pt", help="Ultralytics weights (default yolo26n.pt)")
    p.add_argument("--tracker", default="bytetrack.yaml", help="Ultralytics tracker config (default bytetrack.yaml)")
    p.add_argument("--detector", choices=detectors.DETECTORS, default="auto",
                   help="auto (default): yolo if cv2 and ultralytics import, else the classical blob detector (needs "
                        "numpy and ffmpeg; NOT YOLO), else exit 2")
    p.add_argument("--reader", choices=detectors.READERS, default="auto",
                   help="frame reader: auto (cv2 for yolo, ffmpeg for blob), cv2 or ffmpeg (no OpenCV needed)")
    p.add_argument("--evidence-dir", default="evidence", help="where snapshots and clips are written (server serves it at /evidence)")
    p.add_argument("--dry-run", action="store_true", help="print events as JSON lines to stdout instead of POSTing")
    p.add_argument("--signal-file", help='JSON [[t_seconds,"green"|"red"],...] annotation of the signal phase')
    p.add_argument("--camera-id", default="cam-1")
    p.add_argument("--site", default=None, metavar="SITE_ID",
                   help="site whose zones to use (v1.4 routes are in sim/routes.json next to --scenarios; default "
                        "site-demo-01). When given, every event carries this site_id and the server rejects it if it is "
                        "not the active site")
    p.add_argument("--scenarios", default=DEFAULT_SCENARIOS, help="sim/scenarios.json (zones and thresholds)")
    p.add_argument("--classes", help="comma list of class names or ids to keep (default car,motorcycle,bus,truck)")
    p.add_argument("--all-classes", action="store_true", help="do not filter by vehicle class")
    p.add_argument("--max-seconds", type=float, help="stop after this many source seconds (stub default 45)")
    p.add_argument("--t0", type=float, help="epoch seconds for the first frame (default: now). Mainly for repeatable tests")
    p.add_argument("--footage-label", choices=FOOTAGE_LABELS, help="REAL, STAGED or SYNTHETIC; stamped on evidence snapshots and declared on every event so the console shows T1 real, T2 staged or T3 simulation (stub defaults to SYNTHETIC)")
    p.add_argument("--stub-id-switch", action="store_true", help="stub only: make the stalled car change tracker id mid-run")
    p.add_argument("--max-lag-s", type=float, default=1.0,
                   help="paced mode: when processing falls more than this many seconds behind real time, skip "
                        "(read and discard) frames until caught up. 0 disables skipping (default 1.0)")
    p.add_argument("--sync-clock", action=argparse.BooleanOptionalAction, default=None,
                   help="estimate the server clock offset with one GET {server}/api/netprobe/ping and stamp events "
                        "in the server's clock. Default: on whenever events are POSTed. Ignored when --t0 is given. "
                        "--no-sync-clock turns it off")
    p.add_argument("--speed-window-s", type=float, default=1.5, help="speed smoothing window in seconds")
    p.add_argument("--stationary-seconds", type=float, default=3.0, help="N: window for the stationary decision")
    p.add_argument("--stationary-radius-m", type=float, default=1.0, help="stationary when all positions in the window stay within this radius")
    return p


def check_dependencies(detector: str = "auto", reader: str = "auto") -> List[str]:
    """Names of what the real (non-stub) path is missing. Empty when the chosen detector can run
    (auto: YOLO, or else the classical blob detector with ffmpeg)."""
    return detectors.missing_for(detector, reader)


def parse_class_filter(spec: Optional[str], all_classes: bool):
    """None for no filter, otherwise a list of names/ints."""
    if all_classes:
        return None
    if not spec:
        return list(DEFAULT_CLASS_NAMES)
    out = []
    for part in spec.split(","):
        part = part.strip()
        if part:
            out.append(int(part) if part.isdigit() else part)
    return out


def load_signal_schedule(path: str) -> List[tuple]:
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    sched = []
    for item in raw:
        t, phase = float(item[0]), str(item[1]).lower()
        if phase not in ("green", "red"):
            raise ValueError(f"signal phase must be green or red, got {phase!r}")
        sched.append((t, phase))
    sched.sort(key=lambda s: s[0])
    return sched


# ---------------------------------------------------------------- auto mode probe pass

def probe_stub(args, anchor_site: tuple):
    """Probe pass in stub mode: the stub's own pixel detections (projected with the sample calibration)."""
    import stub_source
    src = stub_source.StubSource(h_inv=None, fps=args.probe_fps,
                                 duration_s=args.max_seconds if args.max_seconds is not None else 45.0,
                                 id_switch=args.stub_id_switch)
    collected = [(f.t, list(f.detections or [])) for f in src.frames()]
    return auto_scene.fit_scene(collected, anchor_site)


def probe_real(args, log: Callable[[str], None], anchor_site: tuple):
    """Probe pass on real footage: run the chosen detector at --probe-fps, fit the scene from the pixel boxes.

    The blob detector needs *a* metric at build time, so it first gets a provisional flat calibration
    (frame width = 30 m centred on the anchor); only its size filter depends on it. The real run is then
    started with the fitted calibration."""
    kind = detectors.choose_detector(args.detector)
    if kind is None:
        raise RuntimeError("no detector available")
    class_filter = parse_class_filter(args.classes, args.all_classes)
    collected: List[tuple] = []
    if kind == "yolo":
        det = YoloTracker(args.model, args.tracker, class_filter)
        reader = detectors.choose_reader(args.reader, kind)
        if reader == "ffmpeg":
            from ffmpeg_source import FfmpegSource
            det = detectors._RgbToBgr(det)
            src = FfmpegSource(args.video, args.probe_fps, args.max_seconds)
        else:
            src = VideoSource(args.video, args.probe_fps, args.max_seconds)
        for frame in src.frames():
            collected.append((frame.t, det(frame.image)))
    else:
        from ffmpeg_source import FfmpegSource, probe as ffprobe
        import blob_detector
        info = ffprobe(args.video)
        log(f"probe pass at {args.probe_fps:g} fps with the {kind} detector (auto calibration)")
        h_prov, hi_prov = auto_scene.provisional_homography(info["width"], info["height"], anchor_site)
        probe_det = blob_detector.BlobTracker(
            blob_detector.BlobDetector.from_video(args.video, h_prov, hi_prov, reader=FfmpegSource))
        src = FfmpegSource(args.video, args.probe_fps, args.max_seconds)
        for frame in src.frames():
            collected.append((frame.t, probe_det(frame.image, frame.t)))
    return auto_scene.fit_scene(collected, anchor_site)


# ---------------------------------------------------------------- pipeline

class Pipeline:
    """Detections of one frame -> list of ingest events. Needs no cv2."""

    def __init__(self, h, h_inv, zones, zone_meta: dict, config: dict, camera_id: str = "cam-1",
                 t0: float = 0.0, signal_schedule: Optional[Sequence[tuple]] = None,
                 recorder: Optional[EvidenceRecorder] = None, footage_label: str = "UNLABELLED",
                 speed_window_s: float = 1.5, stationary_seconds: float = 3.0,
                 stationary_radius_m: float = 1.0, status_every_s: float = 1.0,
                 bounds_margin_m: float = 15.0, site_id: Optional[str] = None,
                 signal_autodetect: Optional["object"] = None):
        self.h, self.h_inv = h, h_inv
        self.site_id = site_id      # stamped on every event when set (an explicit --site)
        self.zones = zones
        self.camera_id = camera_id
        self.t0 = t0
        self.recorder = recorder
        self.footage_label = footage_label
        self.queue_zone = "queue_zone"
        self.evidence_zone = next((n for n, m in zone_meta.items() if m.get("critical_access")), "access_zone")
        self.dwell_s = float(config.get("obstruction_dwell_s", 20))
        self.queue_speed_kmh = max(5.0, float(config.get("stationary_speed_kmh", 2)))
        self.bounds = tu.zones_bounds(zones, margin=bounds_margin_m)
        self.tracks = tu.TrackManager(speed_window_s=speed_window_s, stationary_window_s=stationary_seconds,
                                      stationary_radius_m=stationary_radius_m)
        self._schedule = list(signal_schedule or [])
        self._sched_i = 0
        self.signal_autodetect = signal_autodetect
        self._status_every = status_every_s
        self._next_status = 0.0
        self._triggered: set = set()
        self._warned_no_frames = False
        self.max_queue = 0
        self.evidence_triggers: List[tuple] = []  # (ts, stable track id)

    def process(self, frame: tu.FrameData, detections: Optional[List[tu.Detection]] = None,
                age_ms: float = 0.0) -> List[dict]:
        t = frame.t
        ts = self.t0 + t
        dets = detections if detections is not None else (frame.detections or [])
        if self.recorder is not None and frame.image is not None:
            self.recorder.add_frame(ts, frame.image)
        events: List[dict] = []

        while self._sched_i < len(self._schedule) and self._schedule[self._sched_i][0] <= t + 1e-9:
            st, phase = self._schedule[self._sched_i]
            events.append({"type": "signal_phase", "ts": round(self.t0 + st, 3), "phase": phase})
            self._sched_i += 1

        if t + 1e-9 >= self._next_status:
            events.append({"type": "camera_status", "ts": round(ts, 3), "camera_id": self.camera_id,
                           "age_ms": int(round(max(0.0, age_ms)))})
            self._next_status = t + self._status_every

        x0, y0, x1, y1 = self.bounds
        obs = []
        for d in dets:
            pt = tu.detection_to_site(self.h, d)
            if pt is None or not (x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1):
                continue  # not on the calibrated site
            obs.append((d.track_id, pt[0], pt[1], d.label, d.xyxy))
        readings = self.tracks.update(t, obs)

        if self.signal_autodetect is not None:
            for phase in self.signal_autodetect.update(t, readings):
                events.append({"type": "signal_phase", "ts": round(ts, 3), "phase": phase})

        vehicles = []
        for r in readings:
            r.zone = tu.zone_of(r.x, r.y, self.zones)
            ev = {"type": "track_update", "camera_id": self.camera_id, "ts": round(ts, 3),
                  "track_id": r.track_id, "x": round(r.x, 2), "y": round(r.y, 2),
                  "speed_kmh": round(r.speed_kmh, 1)}
            if r.zone:
                ev["zone"] = r.zone
            ev["source"] = "video"
            if self.footage_label in ("REAL", "STAGED"):
                # The server only accepts a declared tier on the event itself. Without this,
                # real or staged footage would be shown as T3 simulation.
                ev["label"] = self.footage_label
            events.append(ev)
            vehicles.append({"zone": r.zone, "speed_kmh": r.speed_kmh})
            events.extend(self._maybe_evidence(r, ts, frame))
        self.max_queue = max(self.max_queue, tu.queue_length(vehicles, self.queue_zone, self.queue_speed_kmh))
        if self.site_id:
            for ev in events:
                ev.setdefault("site_id", self.site_id)
        return events

    def _maybe_evidence(self, r: tu.TrackReading, ts: float, frame: tu.FrameData) -> List[dict]:
        if not (r.zone == self.evidence_zone and r.stationary and r.stationary_for_s >= self.dwell_s):
            if not r.stationary:
                self._triggered.discard(r.track_id)
            return []
        if r.track_id in self._triggered:
            return []
        self._triggered.add(r.track_id)
        self.evidence_triggers.append((ts, r.track_id))
        if self.recorder is None or frame.image is None:
            if not self._warned_no_frames:
                log("stationary vehicle in the access zone past the dwell limit; no image frames "
                    "(stub mode), so no evidence file is written")
                self._warned_no_frames = True
            return []
        ann = build_annotations(self.zones, self.h_inv, r.box, f"id {r.track_id} stationary {r.stationary_for_s:.0f}s",
                                self.footage_label)
        info = self.recorder.trigger(ts, frame.image, ann, tag=f"{self.evidence_zone}-{r.track_id}")
        if not info["snapshot_ok"]:
            log(f"could not write snapshot {info['snapshot_path']}")
            return []
        return [{"type": "frame_ref", "ts": round(ts, 3), "camera_id": self.camera_id, "uri": info["uri"]}]


# ---------------------------------------------------------------- posting

class Poster:
    """POSTs event batches to {server}/api/ingest with a bounded retry and a buffer."""

    CHUNK = 200

    def __init__(self, server: str, timeout: float = 3.0, retries: int = 2, backoff_s: float = 0.5,
                 max_pending: int = 5000, sleep: Callable[[float], None] = time.sleep,
                 logger: Callable[[str], None] = log):
        self.server = server.rstrip("/")
        self.url = self.server + "/api/ingest"
        self.timeout = timeout
        self.retries = retries
        self.backoff_s = backoff_s
        self.max_pending = max_pending
        self._sleep = sleep
        self._log = logger
        self.pending: List[dict] = []
        self.sent = 0
        self.dropped = 0
        self.down = False

    def send(self, events: Iterable[dict]) -> bool:
        self.pending.extend(events)
        over = len(self.pending) - self.max_pending
        if over > 0:
            del self.pending[:over]
            self.dropped += over
        return self.flush()

    def flush(self, final: bool = False) -> bool:
        while self.pending:
            chunk = self.pending[:self.CHUNK]
            outcome, detail = self._post_with_retry(chunk, attempts=1 if (self.down and not final) else self.retries + 1)
            if outcome == "ok":
                del self.pending[:len(chunk)]
                self.sent += len(chunk)
                if self.down:
                    self._log(f"server {self.server} reachable again")
                    self.down = False
            elif outcome == "rejected":
                del self.pending[:len(chunk)]
                self.dropped += len(chunk)
                self._log(f"server rejected {len(chunk)} events: {detail}")
            else:
                if not self.down:
                    self._log(f"server {self.server} unreachable ({detail}). Buffering up to {self.max_pending} "
                              "events and retrying; start the server with: python3 run.py")
                self.down = True
                return False
        return True

    def _post_with_retry(self, events: List[dict], attempts: int):
        detail = ""
        for i in range(max(1, attempts)):
            try:
                body = json.dumps(events).encode("utf-8")
                req = urllib.request.Request(self.url, data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp.read()
                return "ok", ""
            except urllib.error.HTTPError as exc:
                try:
                    msg = exc.read().decode("utf-8", "replace")[:200]
                except Exception:  # noqa: BLE001
                    msg = ""
                finally:
                    exc.close()
                if 400 <= exc.code < 500:
                    return "rejected", f"HTTP {exc.code} {msg}".strip()
                detail = f"HTTP {exc.code}"
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                reason = getattr(exc, "reason", exc)
                detail = str(reason)
            if i < attempts - 1:
                self._sleep(self.backoff_s * (2 ** i))
        return "down", detail

    def close(self) -> None:
        self.flush(final=True)
        if self.pending:
            self._log(f"{len(self.pending)} events could not be delivered and were dropped")
            self.dropped += len(self.pending)
            self.pending.clear()


# ---------------------------------------------------------------- pacing

class Pacer:
    """Sleeps so frame at source time t is handled at start + t/speed (monotonic clock)."""

    def __init__(self, enabled: bool = True, speed: float = 1.0, now=time.monotonic, sleep=time.sleep):
        self.enabled = enabled
        self.speed = speed
        self._now = now
        self._sleep = sleep
        self._start: Optional[float] = None

    def wait(self, t: float) -> float:
        """Block until frame time `t` is due; return the due time on the monotonic clock."""
        if self._start is None:
            self._start = self._now()
        due = self._start + t / self.speed
        if self.enabled:
            delay = due - self._now()
            if delay > 0:
                self._sleep(delay)
        return due

    def age_ms(self, due: float) -> float:
        """Processing lag behind the paced schedule. 0 when not paced (it would mean nothing)."""
        if not self.enabled:
            return 0.0
        return max(0.0, (self._now() - due) * 1000.0)

    def lag_s(self, t: float) -> float:
        """Seconds by which frame time `t` is already overdue (0 before the first frame or when not paced)."""
        if not self.enabled or self._start is None:
            return 0.0
        return max(0.0, self._now() - (self._start + t / self.speed))


class LagGuard:
    """Decides which frames to discard so a slow detector does not fall ever further behind.

    Skipping starts when a frame arrives more than `max_lag_s` overdue and continues until the
    lag is back under half of that (so it does not flip on and off every frame). One log line
    per skipping burst. `max_lag_s <= 0` disables it. Tracker ids are then associated across a
    gap, which is the price of staying live.
    """

    def __init__(self, pacer: Pacer, max_lag_s: float = 1.0, logger: Callable[[str], None] = log):
        self.pacer = pacer
        self.max_lag_s = max_lag_s
        self._log = logger
        self.skipped = 0
        self._burst = 0
        self._burst_peak = 0.0

    def should_skip(self, t: float) -> bool:
        if self.max_lag_s <= 0:
            return False
        lag = self.pacer.lag_s(t)
        if self._burst:
            skipping = lag > self.max_lag_s / 2.0
        else:
            skipping = lag > self.max_lag_s
        if skipping:
            self.skipped += 1
            self._burst += 1
            self._burst_peak = max(self._burst_peak, lag)
            return True
        self.end_burst()
        return False

    def end_burst(self) -> None:
        if self._burst:
            self._log(f"processing fell behind real time (peak lag {self._burst_peak:.1f} s > {self.max_lag_s:g} s): "
                      f"skipped {self._burst} frames to catch up. Use a smaller model, a GPU or a lower --fps")
            self._burst = 0
            self._burst_peak = 0.0


# ---------------------------------------------------------------- clocks and timestamps

def choose_frame_time(idx: int, src_fps: float, pos_msec: Optional[float], prev_t: Optional[float]) -> float:
    """Source time in seconds for frame number `idx` (counted over every frame of the file).

    Uses the capture's millisecond position when it is a usable number and strictly later than
    the previous frame (variable-frame-rate clips, dropped frames). Otherwise falls back to
    idx / src_fps. The result never goes backwards.
    """
    t = idx / src_fps if src_fps and src_fps > 0 else float(idx)
    if pos_msec is not None:
        try:
            ms = float(pos_msec)
        except (TypeError, ValueError):
            ms = float("nan")
        if math.isfinite(ms) and ms >= 0.0 and (prev_t is None or ms / 1000.0 > prev_t):
            t = ms / 1000.0  # some backends report 0 for every frame: that fails the monotonic test
    if prev_t is not None and t <= prev_t:
        t = prev_t + (1.0 / src_fps if src_fps and src_fps > 0 else 0.001)
    return t


def estimate_clock_offset(server: str, timeout: float = 2.0, wall: Callable[[], float] = time.time,
                          mono: Callable[[], float] = time.perf_counter):
    """One GET {server}/api/netprobe/ping. Returns (offset_s, rtt_s): server clock minus local clock.

    offset = server_ts - (t_send + rtt / 2). Raises OSError, urllib.error.URLError, ValueError
    or KeyError when the ping does not give a usable answer.
    """
    url = server.rstrip("/") + "/api/netprobe/ping"
    t_send = wall()
    m0 = mono()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            raw = resp.read(4096)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    rtt = max(0.0, mono() - m0)
    server_ts = float(json.loads(raw.decode("utf-8"))["ts"])
    if not math.isfinite(server_ts):
        raise ValueError("ping returned a non-finite ts")
    return server_ts - (t_send + rtt / 2.0), rtt


def sync_clock(server: str, logger: Callable[[str], None] = log, warn_s: float = 2.0, **kw) -> float:
    """Offset in seconds to add to local timestamps. Never raises: 0.0 with a message when the ping fails."""
    try:
        offset, rtt = estimate_clock_offset(server, **kw)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        reason = getattr(exc, "reason", exc)
        logger(f"clock sync failed ({reason}); using this machine's clock unchanged. The server rejects event "
               "ts more than 5 s ahead and marks old ones stale, so check both clocks before a demo")
        return 0.0
    logger(f"clock sync: server clock is {offset:+.3f} s from this machine (ping rtt {rtt * 1000:.0f} ms); "
           "event ts will be shifted by that amount")
    if abs(offset) > warn_s:
        logger(f"WARNING: clock offset is {offset:+.1f} s (more than {warn_s:g} s). Fix this machine's clock "
               "(NTP) as well; the shift is applied, but a large step usually means a wrong clock or timezone")
    return offset


# ---------------------------------------------------------------- real detector and video (untested here)

class YoloTracker:
    """Ultralytics YOLO + ByteTrack. Imports ultralytics lazily. NOT executed in the sandbox."""

    def __init__(self, model_path: str, tracker_cfg: str, class_filter):
        from ultralytics import YOLO  # lazy
        self.model = YOLO(model_path)
        self.tracker_cfg = tracker_cfg
        names = getattr(self.model, "names", None) or {}
        self.class_ids = None
        if class_filter is not None:
            by_name = {str(v).lower(): int(k) for k, v in names.items()}
            ids, unknown = [], []
            for c in class_filter:
                if isinstance(c, int):
                    ids.append(c)
                elif c.lower() in by_name:
                    ids.append(by_name[c.lower()])
                else:
                    unknown.append(c)
            if unknown:
                raise RuntimeError(f"unknown class name(s) {unknown}; the model knows {sorted(by_name)}")
            self.class_ids = ids

    def __call__(self, frame) -> List[tu.Detection]:
        # persist=True is correct only because frames are consecutive frames of one stream
        results = self.model.track(frame, persist=True, tracker=self.tracker_cfg,
                                   classes=self.class_ids, verbose=False)
        r = results[0]
        boxes = r.boxes
        if boxes is None or not boxes.is_track:
            return []
        ids = boxes.id.int().cpu().tolist()
        xyxy = boxes.xyxy.cpu().tolist()
        cls = boxes.cls.int().cpu().tolist()
        conf = boxes.conf.cpu().tolist()
        names = r.names
        return [tu.Detection(int(i), tuple(b), str(names.get(int(c), c)), float(s))
                for i, b, c, s in zip(ids, xyxy, cls, conf)]


class VideoSource:
    """Reads a video with cv2 at about `fps` frames per second of source time. NOT executed in the sandbox."""

    def __init__(self, path: str, fps: float, max_seconds: Optional[float] = None):
        import cv2  # lazy
        self._cv2 = cv2
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise RuntimeError(f"cannot open video: {path}")
        src_fps = self.cap.get(cv2.CAP_PROP_FPS) or fps
        self.step = max(1, int(round(src_fps / fps)))
        self.src_fps = src_fps
        self.fps = src_fps / self.step  # effective processing rate
        self.max_seconds = max_seconds

    def frames(self) -> Iterator[tu.FrameData]:
        cv2 = self._cv2
        idx = 0
        out = 0
        prev_t: Optional[float] = None
        try:
            while True:
                if idx % self.step:
                    if not self.cap.grab():
                        return
                    idx += 1
                    continue
                ok, image = self.cap.read()
                if not ok:
                    return
                # Variable-frame-rate clips: trust the container's timestamp when it is usable.
                pos = self.cap.get(cv2.CAP_PROP_POS_MSEC)
                t = choose_frame_time(idx, self.src_fps, pos, prev_t)
                prev_t = t
                if self.max_seconds is not None and t > self.max_seconds:
                    return
                yield tu.FrameData(index=out, t=t, detections=None, image=image)
                out += 1
                idx += 1
        finally:
            self.cap.release()


# ---------------------------------------------------------------- main

def run(args, sink: Optional[Callable[[List[dict]], None]] = None, stdout=None) -> int:
    """Run the pipeline. `sink` receives each batch of events (tests); otherwise dry-run prints or POSTs."""
    stdout = stdout or sys.stdout
    site_id = getattr(args, "site", None)
    try:
        zones, zone_meta, config = tu.load_site(args.scenarios, site_id)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        log(f"cannot load the zones of site {site_id or tu.DEFAULT_SITE_ID}: {exc}")
        return 2
    anchor_zone = next((n for n, m in zone_meta.items() if m.get("critical_access")), "access_zone")
    anchor_site = auto_scene.polygon_centroid(zones.get(anchor_zone, ((43.0, 50.0),)))

    if args.auto:
        try:
            if args.stub:
                h, h_inv, fit = probe_stub(args, anchor_site)
            else:
                h, h_inv, fit = probe_real(args, log, anchor_site)
        except (ValueError, RuntimeError, OSError) as exc:
            log(f"--auto scene fit failed: {exc}. Pass --calib (vision/calibrate.py) instead")
            return 2
        quality = "" if fit.quality == "ok" else f" [{fit.quality}]"
        log(f"AUTO scene fit: {fit.metres_per_px:.4f} m/px (median car width {fit.car_width_px:.0f} px), "
            f"travel direction ({fit.travel_dir_px[0]:+.2f},{fit.travel_dir_px[1]:+.2f}) px, "
            f"({fit.anchor_px[0]:.0f},{fit.anchor_px[1]:.0f}) px anchored on the {anchor_zone} centre, "
            f"{fit.n_tracks} tracks, {fit.n_stopped_tracks} stopped{quality}")
        log("AUTO calibration is approximate: one global scale from an assumed 1.8 m car width, perspective "
            "ignored, anchored on the longest-stopped vehicle. Pass --calib for accurate metres")
    else:
        calib_path = args.calib or (os.path.join(HERE, "sample_calib.json") if args.stub else None)
        if not calib_path:
            log("--calib is required (create one with vision/calibrate.py, or run with --auto)")
            return 2
        try:
            h, h_inv = homography.load_calib(calib_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            log(f"bad calibration file {calib_path}: {exc}")
            return 2

    schedule = None
    autodetect = None
    if args.signal_file:
        try:
            schedule = load_signal_schedule(args.signal_file)
        except (OSError, ValueError, json.JSONDecodeError, IndexError, TypeError) as exc:
            log(f"bad --signal-file {args.signal_file}: {exc}")
            return 2
        if args.auto:
            log("--signal-file given: it wins over --auto signal inference (the auto calibration is still used)")
    elif args.auto:
        autodetect = auto_scene.SignalAutodetect()
        log("AUTO signal: phase inferred from stop-and-go; ANY stopped traffic (a queue, a parked car) reads as "
            "red, so the red-light guard suppresses obstruction alerts in those windows")
    else:
        log(SIGNAL_WARNING)

    detector = None
    recorder = None
    camera_health = None
    if args.stub:
        import stub_source
        src = stub_source.StubSource(h_inv, fps=args.fps,
                                     duration_s=args.max_seconds if args.max_seconds is not None else 45.0,
                                     id_switch=args.stub_id_switch)
        frames_iter = src.frames()
        footage_label = args.footage_label or "SYNTHETIC"  # the upload flow declares STAGED or REAL for its stub test runs
    else:
        try:
            detector, vsrc, backend, kind = detectors.build_real(
                args, h, h_inv,
                lambda: YoloTracker(args.model, args.tracker, parse_class_filter(args.classes, args.all_classes)),
                lambda: VideoSource(args.video, args.fps, args.max_seconds), log)
        except Exception as exc:  # noqa: BLE001  (model download/load, video open)
            log(f"could not start the real pipeline: {exc}")
            return 1
        frames_iter = vsrc.frames()
        recorder = EvidenceRecorder(args.evidence_dir, fps=vsrc.fps, backend=backend)
        if not getattr(args, "no_camera_health", False):
            from camera_health import CameraHealth
            camera_health = CameraHealth()
        footage_label = args.footage_label or "UNLABELLED"
        if not args.footage_label:
            log("tip: pass --footage-label REAL|STAGED|SYNTHETIC so evidence snapshots are labelled")
        if kind == "blob":
            log(detectors.SYNTHETIC_LINE if footage_label == "SYNTHETIC" else detectors.BLOB_REAL_WARNING)

    t0 = args.t0 if args.t0 is not None else time.time()
    will_post = sink is None and not args.dry_run
    do_sync = args.sync_clock if args.sync_clock is not None else will_post
    if do_sync:
        if args.t0 is not None:
            log("--t0 given: clock sync not applied, event timestamps follow --t0 exactly")
        else:
            t0 += sync_clock(args.server)
    pipe = Pipeline(h, h_inv, zones, zone_meta, config, camera_id=args.camera_id, t0=t0,
                    signal_schedule=schedule, recorder=recorder, footage_label=footage_label,
                    speed_window_s=args.speed_window_s, stationary_seconds=args.stationary_seconds,
                    stationary_radius_m=args.stationary_radius_m, site_id=site_id,
                    signal_autodetect=autodetect)
    pacer = Pacer(enabled=not args.no_pace)
    guard = LagGuard(pacer, max_lag_s=args.max_lag_s)
    poster = None
    if sink is None and not args.dry_run:
        poster = Poster(args.server)
        log(f"posting to {poster.url}")

    batch: List[dict] = []
    flush_every = 1 if not args.no_pace else 20
    n_frames = n_events = 0
    camera_status = "ok"
    first_frame_t = last_clear_t = None

    def emit(events: List[dict]) -> None:
        if sink is not None:
            sink(events)
        elif args.dry_run:
            for ev in events:
                stdout.write(json.dumps(ev, separators=(",", ":")) + "\n")
            stdout.flush()
        else:
            poster.send(events)

    try:
        for frame in frames_iter:
            if guard.should_skip(frame.t):
                continue  # discarded to catch up with real time
            due = pacer.wait(frame.t)
            if camera_health is not None:
                if first_frame_t is None:
                    first_frame_t = frame.t
                status = camera_health.update(frame.image, frame.t)
                if status != camera_status:
                    if status == "ok":
                        log("CAMERA: ok again")
                    elif status == "frozen":
                        log("CAMERA: frozen? (image stopped changing); detections still sent, check the feed")
                    else:
                        log(f"CAMERA: {status} ({CAMERA_HEALTH_REASONS[status]}); not sending detections")
                    camera_status = status
            # Only a dark or flat image is blind: a frozen one may be a static scene with a stalled car in it
            blind = camera_status in ("dark", "blocked")
            if detector is None:
                dets = None
            elif blind:
                dets = []   # nothing to see, and the tracker and blob background must not learn from it
            elif getattr(detector, "wants_time", False):
                dets = detector(frame.image, frame.t)   # the blob tracker needs the frame time
            else:
                dets = detector(frame.image)
            age_ms = pacer.age_ms(due)
            if blind:
                # Start the outage clock at the first processed frame if the feed starts blind.
                age_ms += (frame.t - (first_frame_t if last_clear_t is None else last_clear_t)) * 1000.0
            else:
                last_clear_t = frame.t
            events = pipe.process(frame, dets, age_ms=age_ms)
            if blind:
                events = [ev for ev in events if ev["type"] != "track_update"]
            batch.extend(events)
            n_events += len(events)
            n_frames += 1
            if n_frames % flush_every == 0 and batch:
                emit(batch)
                batch = []
        if batch:
            emit(batch)
    except KeyboardInterrupt:
        log("interrupted")
        if batch:
            emit(batch)
    except BrokenPipeError:
        return 0
    finally:
        guard.end_burst()
        if recorder is not None:
            recorder.flush()
        if poster is not None:
            poster.close()
    log(f"done: {n_frames} frames, {n_events} events, max queue {pipe.max_queue}, "
        f"evidence triggers {len(pipe.evidence_triggers)}, id stitches {len(pipe.tracks.stitched)}"
        + (f", sent {poster.sent}, dropped {poster.dropped}" if poster else "")
        + f", frames skipped {guard.skipped}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.stub:
        missing = check_dependencies(args.detector, args.reader)
        if missing:
            log(f"missing required package(s): {', '.join(missing)}. Install with: {INSTALL_LINE}\n"
                "            Without OpenCV and Ultralytics, install ffmpeg and numpy to use the classical blob "
                "detector (--detector blob, NOT YOLO).\n"
                "            Or run with --stub to test the pipeline with fake detections (stdlib only).")
            return 2
        if not args.video:
            log("--video is required unless --stub is set")
            return 2
    if args.fps <= 0:
        log("--fps must be positive")
        return 2
    if getattr(args, "auto", False) and args.probe_fps <= 0:
        log("--probe-fps must be positive")
        return 2
    try:
        return run(args)
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
