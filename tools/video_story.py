#!/usr/bin/env python3
"""Reconstruct what a fixed-camera clip shows, then judge it against the scenario.

    python3 tools/video_story.py footage/synthetic/S2_stalled_vehicle.mp4
    python3 tools/video_story.py clip.mp4 --scenario S2_stalled_vehicle --json out.json
    python3 tools/video_story.py clip.mp4 --fps 15 --no-signal --verbose

Three stages, all in one process, no server and no wall clock:

1. Capture. The clip goes through `vision/run_video.py` (same detector, same
   tracker, same thresholds as the live camera) with a sink instead of a
   POST. We keep the raw event stream: track_update and camera_status.
2. Construct. From that stream alone we rebuild the scene: every vehicle's
   path, where and when it stopped, how long it held, how the queue grew, and
   whether the camera went dark, frozen or stale. This is "what happened",
   derived from the picture, not from the simulator.
3. Analyze. The same events are replayed into a non-live `ujaga.engine.Engine`
   on the event clock, so evaluation runs every 0.5 s of clip time exactly as
   it would on the server. We compare what the engine concluded with what the
   scenario says should happen.

The expectation comes from `<clip>.truth.json` when it exists (every synthetic
clip has one), otherwise from `--scenario` looked up in `sim/scenarios.json`
with the same video adjustments `tools/video_eval.py` documents: a stale or
conflicting feed is not representable from a picture, and RESPONSE needs an
operator, so INCIDENT is the highest state a video can prove.

Exit codes: 0 the clip matched the expectation, 1 it did not, 2 bad input.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "vision")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ujaga import config as config_mod  # noqa: E402
from ujaga import geometry  # noqa: E402
from ujaga.engine import Engine  # noqa: E402
import run_video  # noqa: E402

SCENARIOS = os.path.join(ROOT, "sim", "scenarios.json")
STATE_RANK = {"NORMAL": 0, "WATCH": 1, "INCIDENT": 2, "RESPONSE": 3, "UNVERIFIED": 4}
DEFAULT_SITE_ID = "site-demo-01"


# ------------------------------------------------------------------ expectation

def _video_expectation(sc, scenario_id):
    """Turn a scenario's `expect` into what a *video* can be held to.

    The two adjustments are the ones tools/video_eval.py documents: a stale or
    conflicting feed cannot be seen in a picture, and RESPONSE needs an operator,
    so a clip tops out at INCIDENT."""
    e = dict(sc.get("expect") or {})
    gt = dict(sc.get("ground_truth") or {})
    unverified = bool(e.get("unverified")) and not scenario_id.endswith("_stale_or_conflicting_feed")
    state = e.get("state")
    if state == "RESPONSE":
        state = "INCIDENT"
    return {
        "source": "scenario",
        "scenario": scenario_id,
        "title": sc.get("title"),
        "site_id": sc.get("site_id") or DEFAULT_SITE_ID,
        "duration_s": sc.get("duration_s"),
        "signal_phases": sc.get("signal_phases"),
        "advisory": bool(e.get("advisory")),
        "unverified": unverified,
        "state": state,
        "urgency": e.get("urgency"),
        "max_latency_s": e.get("max_latency_s"),
        "incident": bool(gt.get("incident")),
        "incident_start_s": gt.get("incident_start_s"),
        "stall_start_s": (sc.get("stalled_vehicle") or {}).get("appears_t"),
        "stall_end_s": None,
    }


def load_expectation(video, scenario_id):
    """Truth sidecar first, then --scenario, then nothing."""
    tp = video + ".truth.json"
    if os.path.exists(tp):
        with open(tp) as fh:
            truth = json.load(fh)
        ve = truth.get("expect_video") or {}
        return {
            "source": "truth.json",
            "scenario": truth.get("scenario"),
            "title": truth.get("title"),
            "site_id": truth.get("site_id") or DEFAULT_SITE_ID,
            "duration_s": truth.get("duration_s"),
            "signal_phases": truth.get("signal_phases"),
            "advisory": bool(ve.get("advisory")),
            "unverified": bool(ve.get("unverified")),
            "state": ve.get("state"),
            "urgency": (truth.get("expect_simulator") or {}).get("urgency"),
            "max_latency_s": ve.get("max_latency_s"),
            "incident": bool((truth.get("ground_truth") or {}).get("incident")),
            "incident_start_s": truth.get("incident_start_s"),
            "stall_start_s": truth.get("stall_start_s"),
            "stall_end_s": truth.get("stall_end_s"),
        }, truth
    if scenario_id:
        cfg = config_mod.load(SCENARIOS)
        sc = cfg.scenario(scenario_id)
        if sc is None:
            raise SystemExit("unknown scenario %r; try one from sim/scenarios.json" % scenario_id)
        return _video_expectation(sc, scenario_id), None
    return {"source": "none", "scenario": None, "title": None, "site_id": DEFAULT_SITE_ID,
            "duration_s": None, "signal_phases": None, "advisory": None, "unverified": None,
            "state": None, "urgency": None, "max_latency_s": None, "incident": None,
            "incident_start_s": None, "stall_start_s": None, "stall_end_s": None}, None


# ------------------------------------------------------------------ 1. capture

def capture(video, calib, fps, max_seconds, signal_file, site_id, detector, label):
    """Run the real pipeline with a sink. Returns (events, log lines)."""
    argv = ["--video", video, "--calib", calib, "--detector", detector, "--fps", str(fps),
            "--no-pace", "--t0", "0", "--footage-label", label, "--evidence-dir",
            os.path.join(tempfile.mkdtemp(prefix="ujaga-story-"), "evidence")]
    if max_seconds:
        argv += ["--max-seconds", str(max_seconds)]
    if signal_file:
        argv += ["--signal-file", signal_file]
    if site_id and site_id != DEFAULT_SITE_ID:
        argv += ["--site", site_id]
    args = run_video.build_parser().parse_args(argv)
    events, err = [], io.StringIO()
    real_stderr, sys.stderr = sys.stderr, err
    try:
        code = run_video.run(args, sink=lambda evs: events.extend(evs))
    finally:
        sys.stderr = real_stderr
    if code != 0:
        raise SystemExit("run_video failed (exit %d):\n%s" % (code, err.getvalue()[-1500:]))
    events.sort(key=lambda e: (float(e.get("ts", 0.0)), 0 if e.get("type") == "camera_status" else 1))
    return events, [l for l in err.getvalue().splitlines() if l.strip()]


# ------------------------------------------------------------------ 2. construct

def _stop_spans(samples, stationary_kmh, min_s):
    """Contiguous stretches where the vehicle is under the stationary speed."""
    spans, start, last = [], None, None
    for ts, _x, _y, spd in samples:
        if spd < stationary_kmh:
            if start is None:
                start = ts
            last = ts
        elif start is not None:
            if last - start >= min_s:
                spans.append((start, last))
            start, last = None, None
    if start is not None and last - start >= min_s:
        spans.append((start, last))
    return spans


def reconstruct(events, cfg, stationary_kmh, obstruction_s, queue_min):
    """Rebuild the scene from the event stream alone. No engine, no truth."""
    zones = cfg.site["zones"]
    tracks = {}
    cam_marks, feed = [], []
    for ev in events:
        if ev.get("type") == "track_update":
            tid = str(ev["track_id"])
            x, y = float(ev["x"]), float(ev["y"])
            rec = tracks.setdefault(tid, {"id": tid, "samples": [], "zones": []})
            rec["samples"].append((float(ev["ts"]), x, y, float(ev["speed_kmh"])))
            z = ev.get("zone") or geometry.zone_of(zones, x, y)
            if not rec["zones"] or rec["zones"][-1] != z:
                rec["zones"].append(z)
        elif ev.get("type") == "camera_status":
            age = float(ev.get("age_ms") or 0.0)
            feed.append((float(ev["ts"]), age))

    vehicles, stops, marks = [], [], []
    for tid, rec in tracks.items():
        s = rec["samples"]
        if len(s) < 2:
            continue
        t0, t1 = s[0][0], s[-1][0]
        speeds = [p[3] for p in s]
        spans = _stop_spans(s, stationary_kmh, 1.0)
        zone_at = {}
        for ts, x, y, _spd in s:
            zone_at.setdefault(round(ts, 1), geometry.zone_of(zones, x, y))
        for a, b in spans:
            # zone where the stop began, taken from the sample nearest the span start
            near = min(s, key=lambda p: abs(p[0] - a))
            zone = geometry.zone_of(zones, near[1], near[2])
            stops.append({"track_id": tid, "start": round(a, 1), "end": round(b, 1),
                          "duration_s": round(b - a, 1), "zone": zone})
        vehicles.append({
            "track_id": tid, "first_t": round(t0, 1), "last_t": round(t1, 1),
            "zones": rec["zones"], "samples": len(s),
            "speed_first": round(speeds[0], 1), "speed_last": round(speeds[-1], 1),
            "speed_min": round(min(speeds), 1), "speed_max": round(max(speeds), 1),
            "moved_m": round(sum(((s[i][1] - s[i - 1][1]) ** 2 + (s[i][2] - s[i - 1][2]) ** 2) ** 0.5
                                for i in range(1, len(s))), 1),
        })

    stops.sort(key=lambda d: d["start"])
    blockages = [d for d in stops if d["duration_s"] >= obstruction_s and d["zone"] != "crossing_zone"]
    # union of the blockage intervals: several vehicles stopped at once must not be double counted
    blocked_s, span_end = 0.0, None
    for d in sorted(blockages, key=lambda d: d["start"]):
        a, b = d["start"], d["end"]
        if span_end is None or a > span_end:
            blocked_s += b - a
            span_end = b
        elif b > span_end:
            blocked_s += b - span_end
            span_end = b

    # queue: vehicles under the stationary speed inside the queue zone, per second
    queue_by_t = {}
    for tid, rec in tracks.items():
        for ts, x, y, spd in rec["samples"]:
            if spd >= stationary_kmh:
                continue
            if geometry.zone_of(zones, x, y) != "queue_zone":
                continue
            sec = int(ts)
            queue_by_t.setdefault(sec, set()).add(tid)
    peak_queue = max((len(v) for v in queue_by_t.values()), default=0)
    peak_queue_t = max(queue_by_t, key=lambda k: len(queue_by_t[k])) if queue_by_t else None

    # stationary presence by coarse cell, independent of track id. A stalled car
    # whose id the tracker keeps changing is still a stalled car on the road, so
    # this separates "nothing was there" from "the tracker lost the identity".
    cell_m = 2.0
    cells = {}
    for tid, rec in tracks.items():
        for ts, x, y, spd in rec["samples"]:
            if spd >= stationary_kmh:
                continue
            key = (int(x // cell_m), int(y // cell_m))
            c = cells.get(key)
            if c is None:
                c = cells[key] = {"t0": ts, "t1": ts, "ids": set(), "n": 0, "sx": 0.0, "sy": 0.0}
            c["t0"] = min(c["t0"], ts)
            c["t1"] = max(c["t1"], ts)
            c["ids"].add(tid)
            c["n"] += 1
            c["sx"] += x
            c["sy"] += y
    presence = []
    for c in cells.values():
        span = c["t1"] - c["t0"]
        if span < obstruction_s:
            continue
        cx, cy = c["sx"] / c["n"], c["sy"] / c["n"]
        presence.append({"zone": geometry.zone_of(zones, cx, cy), "x": round(cx, 1), "y": round(cy, 1),
                         "from": round(c["t0"], 1), "to": round(c["t1"], 1),
                         "duration_s": round(span, 1), "track_ids": len(c["ids"])})
    presence.sort(key=lambda d: -d["duration_s"])

    # camera health from the age the pipeline reported
    for ts, age in feed:
        status = "lost" if age >= 10000 else ("stale" if age >= 3000 else "ok")
        if not cam_marks or cam_marks[-1][1] != status:
            cam_marks.append((round(ts, 1), status))

    # what happened, in order
    def _zone(z):
        return z or "off-zone"

    story = []
    for v in vehicles:
        story.append((v["first_t"], "vehicle %s enters at %s, %s km/h" % (
            v["track_id"], _zone(v["zones"][0] if v["zones"] else None), v["speed_first"])))
        story.append((v["last_t"], "vehicle %s leaves from %s, %s km/h, %s m travelled" % (
            v["track_id"], _zone(v["zones"][-1] if v["zones"] else None), v["speed_last"], v["moved_m"])))
    for d in stops:
        story.append((d["start"], "vehicle %s STOPS in %s" % (d["track_id"], _zone(d["zone"]))))
        story.append((d["end"], "vehicle %s moves off after %.1f s" % (d["track_id"], d["duration_s"])))
    for ts, status in cam_marks:
        if status != "ok":
            story.append((ts, "CAMERA %s" % status))
    story.sort(key=lambda p: (p[0], p[1]))

    return {
        "vehicles": sorted(vehicles, key=lambda v: v["first_t"]),
        "stops": stops,
        "blockages": blockages,
        "presence": presence,
        "peak_queue": peak_queue,
        "peak_queue_t": round(peak_queue_t, 1) if peak_queue_t is not None else None,
        "queue_min_expected": queue_min,
        "camera": cam_marks,
        "story": [{"t": t, "text": s} for t, s in story],
        "n_track_events": sum(1 for e in events if e.get("type") == "track_update"),
        "n_camera_events": sum(1 for e in events if e.get("type") == "camera_status"),
        "first_t": round(min((v["first_t"] for v in vehicles), default=0.0), 1),
        "last_t": round(max((v["last_t"] for v in vehicles), default=0.0), 1),
        "longest_stop_s": max((d["duration_s"] for d in stops), default=0.0),
        "blocked_s": round(blocked_s, 1),
    }


# ------------------------------------------------------------------ 3. analyze

def replay(events, cfg, meta, gt_start):
    """Feed the same events to an engine whose clock we drive with the clip.

    The engine must run live: that is the path the server uses, and it evaluates
    every 0.25 s of clock time. A non-live engine only re-evaluates on a 0.5 s
    step of the ingest path, which lags and turns a 26 s detection into a 125 s
    one. Driving the clock with each event's ts keeps it deterministic and
    offline while staying on the server's code path."""
    clock = {"t": 0.0}
    eng = Engine(cfg, clock=lambda: clock["t"])
    eng.reset(live=True)
    if meta:
        eng.set_scenario(meta, ground_truth_start=gt_start)
    for ev in events:
        ts = float(ev.get("ts") or 0.0)
        if ts > clock["t"]:
            clock["t"] = ts
        eng.ingest(ev)
    return eng.snapshot(), eng.stats


def analyze(scene, snap, stats, exp):
    """Compare what the engine concluded with what the scenario expects."""
    advisories = list(stats["advisories"])
    adv = bool(advisories)
    states_seen = sorted(stats["states_seen"])
    peak = stats["peak_state"]
    unver = "UNVERIFIED" in states_seen
    start = exp.get("incident_start_s")
    latency = round(advisories[0] - start, 1) if (advisories and start is not None) else None
    inc = snap.get("incident") or {}

    notes, verdict = [], None
    if exp.get("advisory") is None:
        verdict = "NO EXPECTATION"
        notes.append("no truth.json and no --scenario: showing the reconstruction only")
    elif exp["advisory"] and not adv:
        verdict = "MISS (no advisory)"
    elif not exp["advisory"] and adv:
        verdict = "FALSE ALARM"
    elif bool(exp.get("unverified")) != unver:
        verdict = "UNEXPECTED UNVERIFIED" if unver else "MISSING UNVERIFIED"
    elif exp["advisory"] and exp.get("max_latency_s") and latency is not None and latency > exp["max_latency_s"]:
        verdict = "LATE (%.1f s > %s s)" % (latency, exp["max_latency_s"])
    else:
        verdict = "OK"
        if exp.get("state") and peak != exp["state"]:
            verdict = "OK, state differs"

    # did the picture itself show a blockage? separates an upstream miss from an engine miss
    saw_block = bool(scene["blockages"])
    if exp.get("incident") and not saw_block:
        frag = [p for p in scene.get("presence") or [] if p["zone"] != "crossing_zone"]
        if frag:
            p = frag[0]
            notes.append(
                "a stationary object sat in %s from t=%.1f to %.1f s (%.0f s) under %d different track ids: "
                "the tracker lost its identity, so no still_since accumulates and the miss is in tracking, not in the engine"
                % (p["zone"] or "off-zone", p["from"], p["to"], p["duration_s"], p["track_ids"]))
        else:
            notes.append("no stationary object was visible at all: the miss is in detection, not in the engine")
    if not exp.get("incident") and saw_block:
        notes.append("a stationary vehicle was visible for %.0f s: any advisory would be a false alarm the guard should absorb"
                     % scene["longest_stop_s"])
    if scene["peak_queue"] and scene["peak_queue"] >= scene["queue_min_expected"]:
        notes.append("queue reached %d at t=%.1f s (threshold %d)" % (
            scene["peak_queue"], scene["peak_queue_t"], scene["queue_min_expected"]))
    for ts, status in scene["camera"]:
        if status != "ok":
            notes.append("camera %s at t=%.1f s" % (status, ts))
    if stats.get("guards_seen"):
        notes.append("guards: " + ", ".join(sorted(stats["guards_seen"])))
    if inc.get("via"):
        notes.append("incident opened via %s, urgency %s" % (inc["via"], inc.get("urgency")))

    return {
        "verdict": verdict,
        "advisories": len(advisories),
        "first_advisory_t": round(advisories[0], 1) if advisories else None,
        "latency_s": latency,
        "peak_state": peak,
        "final_state": snap.get("state"),
        "states_seen": states_seen,
        "unverified": unver,
        "incident": inc or None,
        "saw_blockage": saw_block,
        "notes": notes,
    }


# ------------------------------------------------------------------ output

def render_text(video, exp, scene, result, log_lines, verbose):
    out = []
    w = out.append
    w("=" * 78)
    w("VIDEO STORY  %s" % os.path.basename(video))
    w("=" * 78)
    w("scenario   %s" % (exp.get("scenario") or "-"))
    w("title      %s" % (exp.get("title") or "-"))
    w("expect     %s" % ("(none: reconstruction only)" if exp.get("advisory") is None else
                         "advisory=%s, state=%s%s%s" % (
                             "yes" if exp["advisory"] else "no", exp.get("state") or "-",
                             ", <=%ss" % exp["max_latency_s"] if exp.get("max_latency_s") else "",
                             ", unverified" if exp.get("unverified") else "")))
    w("source     %s" % exp.get("source"))
    w("")
    w("-- 1. WHAT THE PICTURE SHOWS " + "-" * 50)
    w("   %d track events, %d camera events, %d track ids, %.1f s of clip" % (
        scene["n_track_events"], scene["n_camera_events"], len(scene["vehicles"]), scene["last_t"]))
    w("   longest stop %.1f s, blocked (union) %.1f s, peak queue %d%s" % (
        scene["longest_stop_s"], scene["blocked_s"], scene["peak_queue"],
        " at t=%.1f s" % scene["peak_queue_t"] if scene["peak_queue_t"] is not None else ""))
    if scene.get("presence"):
        p = scene["presence"][0]
        w("   stationary object: %s from t=%.1f to %.1f s (%.0f s) under %d track ids" % (
            p["zone"] or "off-zone", p["from"], p["to"], p["duration_s"], p["track_ids"]))
    w("")
    story = scene["story"] if verbose else [e for e in scene["story"] if "STOPS" in e["text"] or "CAMERA" in e["text"]]
    if not story:
        story = scene["story"][:12]
    for e in story:
        w("   t=%6.1f  %s" % (e["t"], e["text"]))
    if not verbose and len(scene["story"]) > len(story):
        w("   ... %d more entries, use --verbose for every enter and leave" % (len(scene["story"]) - len(story)))
    w("")
    w("-- 2. WHAT THE ENGINE CONCLUDED " + "-" * 45)
    w("   advisories %d, first at %s, latency %s" % (
        result["advisories"],
        "t=%.1f s" % result["first_advisory_t"] if result["first_advisory_t"] is not None else "-",
        "%.1f s" % result["latency_s"] if result["latency_s"] is not None else "n/a"))
    w("   peak %s, final %s, states seen %s" % (
        result["peak_state"], result["final_state"], ", ".join(result["states_seen"])))
    if result["incident"]:
        i = result["incident"]
        w("   incident %s via %s, urgency %s, opened t=%s" % (
            i.get("state"), i.get("via"), i.get("urgency"), i.get("opened_t")))
    w("")
    w("-- 3. VERDICT " + "-" * 64)
    w("   %s" % result["verdict"])
    for n in result["notes"]:
        w("   - %s" % n)
    if verbose and log_lines:
        w("")
        w("-- pipeline log " + "-" * 61)
        for l in log_lines[-12:]:
            w("   %s" % l)
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Reconstruct what a clip shows, then judge it against the scenario.")
    ap.add_argument("video", help="path to a fixed-camera video file")
    ap.add_argument("--scenario", help="scenario id from sim/scenarios.json (used when no .truth.json sidecar)")
    ap.add_argument("--calib", help="calib.json (default: <video>.calib.json, else vision/sample_calib.json)")
    ap.add_argument("--fps", type=float, default=10.0, help="processing frame rate (default 10)")
    ap.add_argument("--detector", default="auto", help="auto, blob or yolo (default auto)")
    ap.add_argument("--label", default="SYNTHETIC", help="REAL, STAGED or SYNTHETIC (default SYNTHETIC)")
    ap.add_argument("--max-seconds", type=float, help="stop after this many clip seconds (default: the clip's duration)")
    ap.add_argument("--no-signal", action="store_true", help="do not pass the signal annotation even if truth.json has one")
    ap.add_argument("--json", metavar="PATH", help="write the full result as JSON")
    ap.add_argument("--verbose", action="store_true", help="show every enter and leave, and the pipeline log")
    args = ap.parse_args(argv)

    if not os.path.exists(args.video):
        print("no such video: %s" % args.video, file=sys.stderr)
        return 2
    calib = args.calib or (args.video + ".calib.json")
    if not os.path.exists(calib):
        calib = os.path.join(ROOT, "vision", "sample_calib.json")
        print("note: no sidecar calibration, using vision/sample_calib.json", file=sys.stderr)

    exp, truth = load_expectation(args.video, args.scenario)
    cfg = config_mod.load(SCENARIOS)
    try:
        cfg = cfg.for_site(exp["site_id"])
    except ValueError:
        cfg = cfg.for_site(DEFAULT_SITE_ID)
    p = cfg.params

    sig_path = None
    if exp.get("signal_phases") and not args.no_signal:
        fd, sig_path = tempfile.mkstemp(prefix="ujaga-signal-", suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(exp["signal_phases"], fh)
    max_seconds = args.max_seconds or exp.get("duration_s")

    try:
        events, log_lines = capture(args.video, calib, args.fps, max_seconds, sig_path,
                                    exp["site_id"], args.detector, args.label)
    finally:
        if sig_path:
            try:
                os.unlink(sig_path)
            except OSError:
                pass

    scene = reconstruct(events, cfg, float(p["stationary_speed_kmh"]),
                        float(p["obstruction_dwell_s"]), int(p["queue_min_vehicles"]))
    meta = {"id": exp.get("scenario") or "unknown", "title": exp.get("title") or ""} if exp.get("scenario") else None
    snap, stats = replay(events, cfg, meta, exp.get("incident_start_s"))
    result = analyze(scene, snap, stats, exp)

    print(render_text(args.video, exp, scene, result, log_lines, args.verbose))

    if args.json:
        payload = {"video": args.video, "expectation": exp, "scene": scene,
                   "engine": {"stats": {k: (sorted(v) if isinstance(v, set) else v) for k, v in stats.items()},
                              "state": snap.get("state"), "incident": snap.get("incident")},
                   "result": result}
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
        print("\nwrote %s" % args.json)

    return 0 if result["verdict"].startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
