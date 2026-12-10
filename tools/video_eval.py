#!/usr/bin/env python3
"""End-to-end check of the video path on SYNTHETIC clips. Not YOLO, not real footage.

    python3 tools/video_eval.py                       # S1..S9: render if missing, analyze all in parallel, write the report
    python3 tools/video_eval.py --scenarios S2,S9 --reuse --no-also-no-signal
    python3 tools/video_eval.py --routes              # every v1.4 route scenario (R2_.. to R5_..) -> footage/synthetic/video_eval_routes.md

For every clip it starts its own in-process U-Jaga! server on an ephemeral port, runs
`vision/run_video.py --video <clip> --calib <clip.calib.json> --footage-label SYNTHETIC --detector blob --fps 10`
paced in real time (plus `--signal-file`, the hand-annotated signal phases the documented workflow uses; S3 is
also run without it), polls the engine, and compares what it concluded with `<clip>.truth.json`.
Result: footage/synthetic/video_eval.md.

--routes (v1.4): the same check on every scenario of the four added routes (sim/routes.json). Each clip is drawn from
its site's own polygons and layout, analysed with `run_video.py --site <site_id>` against an in-process server whose
active site is that route (`cfg.for_site`), and written to footage/synthetic/video_eval_routes.md. The detector and every
threshold are the ones site 1 used. Nothing was retuned for a route; the first run is what the report shows.

What this is: a regression check of the classical blob detector + tracker + engine on clips made by our own renderer
from our own simulator. What it is not: accuracy on real roads, or any evidence about YOLO. Nothing was tuned to
improve a row; misses and false alarms are printed as they are.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from ujaga import config as config_mod  # noqa: E402
from ujaga import server  # noqa: E402
import render_video  # noqa: E402

OUT_DIR = os.path.join(ROOT, "footage", "synthetic")
RUN_VIDEO = os.path.join(ROOT, "vision", "run_video.py")
LINE = "SYNTHETIC VIDEO, classical blob detector, not YOLO, not real footage"
MATCH_M = 3.0
ROI_Y = (44.0, 100.0)
ROI_X = (36.0, 56.0)
FRAG_CELL_M = 2.0     # spatial bin for the fragmentation check, in metres
DEFAULT_SITE_ID = "site-demo-01"
ROUTES_OUT = os.path.join(OUT_DIR, "video_eval_routes.md")


def clip_path(sc_id):
    return os.path.join(OUT_DIR, render_video.clip_name(sc_id) + ".mp4")


def ensure_clips(ids, seed, reuse, fps):
    import render_video
    todo, times = [], {}
    for sid in ids:
        p = clip_path(sid)
        if reuse and all(os.path.exists(p + s) for s in ("", ".truth.json", ".calib.json", ".vehicles.json")):
            try:
                with open(p + ".truth.json") as fh:
                    tr = json.load(fh)
                if tr.get("seed") == seed:
                    continue
            except (OSError, ValueError):
                pass
        todo.append(sid)
    t0 = time.time()
    if todo:
        with concurrent.futures.ProcessPoolExecutor(max_workers=min(len(todo), os.cpu_count() or 2)) as ex:
            futs = {sid: ex.submit(render_video._job, (sid, seed, clip_path(sid), fps, render_video.DEFAULT_SIZE, False))
                    for sid in todo}
            for sid, f in futs.items():
                times[sid] = f.result()["render_s"]
    return times, time.time() - t0 if todo else 0.0


def _interp_gt(frames, t):
    """Ground-truth vehicles at clip time t: {sid: (x, y)} interpolated between the two bracketing samples."""
    if not frames:
        return {}
    ts = [f["t"] for f in frames]
    lo, hi = 0, len(ts) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if ts[mid] <= t:
            lo = mid
        else:
            hi = mid
    a, b = frames[lo], frames[hi]
    if t <= a["t"] or b["t"] == a["t"]:
        return {r[1]: (r[3], r[4]) for r in a["v"]}
    k = min(1.0, (t - a["t"]) / (b["t"] - a["t"]))
    pb = {r[1]: (r[3], r[4]) for r in b["v"]}
    out = {}
    for r in a["v"]:
        if r[1] in pb:
            out[r[1]] = (r[3] + k * (pb[r[1]][0] - r[3]), r[4] + k * (pb[r[1]][1] - r[4]))
    return out


def _match(dets, gts):
    """Greedy nearest matching within MATCH_M. Returns (set of matched gt ids, set of matched detection indexes)."""
    pairs = sorted((math.hypot(dx - gx, dy - gy), i, g) for i, (dx, dy) in enumerate(dets)
                   for g, (gx, gy) in gts.items() if math.hypot(dx - gx, dy - gy) <= MATCH_M)
    mi, mg = set(), set()
    for _d, i, g in pairs:
        if i in mi or g in mg:
            continue
        mi.add(i)
        mg.add(g)
    return mg, mi


def _fragmentation(polls, cfg):
    """Did a stationary object stand there for longer than the dwell limit under many track ids?

    The engine keeps one still_since per track id, so a stalled car whose id the
    tracker keeps changing never reaches `obstruction_dwell_s` and the incident
    never opens. Recall against the renderer cannot see this, because every
    detection is matched to *some* drawn vehicle. This measures the road instead
    of the ids: stationary detections are binned into FRAG_CELL_M cells, and a
    cell reports how long something stood in it, under how many ids, and the
    longest span any single id held.
    """
    p = cfg.params
    stationary = float(p["stationary_speed_kmh"])
    dwell = float(p["obstruction_dwell_s"])
    crossing = {n for n, z in cfg.site["zones"].items() if z.get("role") == "crossing"} or {"crossing_zone"}
    cells = {}
    for ct, dets, _st in polls:
        for d in dets:
            if d["speed"] >= stationary or d["zone"] in crossing:
                continue
            key = (int(d["x"] // FRAG_CELL_M), int(d["y"] // FRAG_CELL_M))
            c = cells.get(key)
            if c is None:
                c = cells[key] = {"t0": ct, "t1": ct, "ids": {}, "zone": d["zone"],
                                  "n": 0, "sx": 0.0, "sy": 0.0}
            c["t0"] = min(c["t0"], ct)
            c["t1"] = max(c["t1"], ct)
            c["n"] += 1
            c["sx"] += d["x"]
            c["sy"] += d["y"]
            tid = str(d["track_id"])
            span = c["ids"].get(tid)
            if span is None:
                c["ids"][tid] = [ct, ct]
            else:
                span[0] = min(span[0], ct)
                span[1] = max(span[1], ct)
    best = None
    for c in cells.values():
        span = c["t1"] - c["t0"]
        if span < dwell:
            continue
        longest = max((b - a for a, b in c["ids"].values()), default=0.0)
        if best is None or span > best["presence_s"]:
            best = {"presence_s": round(span, 1), "track_ids": len(c["ids"]),
                    "longest_single_id_s": round(longest, 1), "zone": c["zone"],
                    "x": round(c["sx"] / c["n"], 1), "y": round(c["sy"] / c["n"], 1),
                    "from_t": round(c["t0"], 1), "to_t": round(c["t1"], 1), "dwell_s": dwell}
    if best is None:
        return {"presence_s": 0.0, "track_ids": 0, "longest_single_id_s": 0.0,
                "fragmented": False, "dwell_s": dwell}
    best["fragmented"] = best["longest_single_id_s"] < dwell
    return best


def run_clip(sc_id, use_signal, fps, tag=None, progress=None):
    """Analyze one clip on its own server. Returns a result dict."""
    path = clip_path(sc_id)
    with open(path + ".truth.json") as fh:
        truth = json.load(fh)
    with open(path + ".vehicles.json") as fh:
        gt_frames = json.load(fh)["frames"]
    tmp = tempfile.mkdtemp(prefix="ujaga-veval-")
    cfg = config_mod.load(os.path.join(ROOT, "sim", "scenarios.json"))
    site_id = truth.get("site_id") or DEFAULT_SITE_ID
    cfg = cfg.for_site(site_id)     # the server's active site is the clip's site; site 1 returns the same Config
    geom = truth.get("site_geometry")
    roi_x = tuple(geom["roi_x"]) if geom else ROI_X
    roi_y = tuple(geom["roi_y"]) if geom else ROI_Y
    httpd = server.create_server("127.0.0.1", 0, cfg, evidence_dir=os.path.join(tmp, "evidence"),
                                 video_dir=os.path.join(tmp, "uploads"))
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    eng = httpd.app.engine
    argv = [sys.executable, RUN_VIDEO, "--video", path, "--calib", path + ".calib.json",
            "--server", "http://127.0.0.1:%d" % port, "--footage-label", "SYNTHETIC", "--detector", "blob",
            "--fps", str(fps), "--evidence-dir", os.path.join(tmp, "evidence"),
            "--max-seconds", str(truth["duration_s"] + 1)]
    if site_id != DEFAULT_SITE_ID:
        argv += ["--site", site_id]
    if use_signal:
        sig = os.path.join(tmp, "signal.json")
        with open(sig, "w") as fh:
            json.dump(truth["signal_phases"], fh)
        argv += ["--signal-file", sig]
    wall0 = time.time()
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            cwd=ROOT, text=True, bufsize=1)
    lines, t0_box = [], {}

    def reader():
        for line in proc.stderr:
            line = line.rstrip()
            lines.append(line)
            if "posting to" in line and "t0" not in t0_box:
                t0_box["t0"] = time.time()

    rt = threading.Thread(target=reader, daemon=True)
    rt.start()
    polls = []     # (clip_t, vehicles, state)
    states = []
    try:
        while proc.poll() is None:
            time.sleep(0.25)
            if "t0" not in t0_box:
                continue
            snap = eng.snapshot()
            ct = time.time() - t0_box["t0"] - 0.15
            polls.append((ct, [{"x": v["x"], "y": v["y"], "track_id": v["track_id"],
                                "speed": v["speed_kmh"], "zone": v.get("zone")} for v in snap["vehicles"]],
                          snap["state"]))
            if not states or states[-1][1] != snap["state"]:
                states.append((round(ct, 1), snap["state"]))
        rt.join(5)
        time.sleep(0.5)
        snap = eng.snapshot()
        stats = eng.stats
        t0 = t0_box.get("t0")
        advis = list(stats["advisories"])
        first_adv_clip_t = round(advis[0] - t0, 1) if (advis and t0) else None
        res = {
            "scenario": sc_id, "site_id": site_id, "signal_file": use_signal, "tag": tag or render_video.clip_name(sc_id),
            "exit_code": proc.returncode,
            "advisories": len(advis), "first_advisory_clip_t": first_adv_clip_t,
            "peak_state": stats["peak_state"], "states_seen": sorted(stats["states_seen"]),
            "guards_seen": sorted(stats["guards_seen"]), "final_state": snap["state"],
            "state_changes": states,
            "feed": snap["feed"], "t0": t0, "wall_s": round(time.time() - wall0, 1),
        }
        inc = snap.get("incident")
        if inc:
            res["incident"] = {k: inc.get(k) for k in ("state", "via", "urgency", "opened_t")}
        # recall against the renderer's own list of drawn vehicles
        gt_seen = gt_hit = unmatched = n_polls = 0
        for ct, dets, _st in polls:
            if ct < 3.0 or ct > truth["duration_s"]:
                continue
            gts = _interp_gt(gt_frames, ct)
            mg, mi = _match([(d["x"], d["y"]) for d in dets], gts)
            roi = [g for g, (x, y) in gts.items() if roi_y[0] <= y <= roi_y[1] and roi_x[0] <= x <= roi_x[1]]
            gt_seen += len(roi)
            gt_hit += sum(1 for g in roi if g in mg)
            unmatched += sum(1 for i, d in enumerate(dets) if i not in mi and roi_y[0] <= d["y"] <= roi_y[1])
            n_polls += 1
        res["recall"] = {"gt": gt_seen, "hit": gt_hit, "polls": n_polls,
                         "extra_per_poll": round(unmatched / n_polls, 2) if n_polls else None}
        # a stalled car the tracker keeps renaming is invisible to the dwell rule but still in the picture
        res["fragmentation"] = _fragmentation(polls, cfg)
        done = [l for l in lines if "done:" in l]
        res["run_video_done"] = done[-1].split("done:", 1)[1].strip() if done else None
        res["log_tail"] = lines[-3:]
        res["detector_lines"] = [l for l in lines if "DETECTOR" in l or "SYNTHETIC video" in l]
        res["skip_lines"] = [l for l in lines if "fell behind" in l]
        res["truth"] = truth
        return res
    finally:
        if proc.poll() is None:
            proc.kill()
        httpd.shutdown()
        httpd.server_close()


def judge(res):
    tr = res["truth"]
    ve = tr["expect_video"]
    adv = res["advisories"] > 0
    unver = "UNVERIFIED" in res["states_seen"]
    start = tr.get("incident_start_s")
    lat = None
    if res["first_advisory_clip_t"] is not None and start is not None:
        lat = round(res["first_advisory_clip_t"] - start, 1)
    res["latency_s"] = lat
    notes = []
    if ve["advisory"] and not adv:
        verdict = "MISS (no advisory)"
    elif not ve["advisory"] and adv:
        verdict = "FALSE ALARM"
    elif bool(ve["unverified"]) != unver:
        verdict = "UNEXPECTED UNVERIFIED" if unver else "MISSING UNVERIFIED"
    elif ve["advisory"] and ve.get("max_latency_s") and lat is not None and lat > ve["max_latency_s"]:
        verdict = "LATE (%.1f s > %s s)" % (lat, ve["max_latency_s"])
    else:
        verdict = "OK"
        if ve["state"] and res["peak_state"] != ve["state"]:
            verdict = "OK, state differs"
    if ve.get("note"):
        notes.append(ve["note"])
    if res["exit_code"] != 0:
        notes.append("run_video exit code %s" % res["exit_code"])
        verdict = "RUN FAILED"
    if res["feed"].get("status") not in (None, "ok"):
        notes.append("feed %s at end" % res["feed"]["status"])
    if "UNVERIFIED" in res["states_seen"] and not ve["unverified"]:
        notes.append("went UNVERIFIED (feed lag?)")
    if res["guards_seen"]:
        notes.append("guards: " + ",".join(res["guards_seen"]))
    frag = res.get("fragmentation") or {}
    if frag.get("fragmented"):
        notes.append("FRAGMENTED: a stationary object sat in %s for %.0f s under %d track ids, longest single id %.0f s "
                     "(dwell limit %.0f s): the dwell rule cannot accumulate it"
                     % (frag["zone"], frag["presence_s"], frag["track_ids"],
                        frag["longest_single_id_s"], frag["dwell_s"]))
    if not res["signal_file"]:
        notes.append("NO signal file: red-light guard off")
    done = res.get("run_video_done") or ""
    if "frames skipped" in done and not done.rstrip().endswith("frames skipped 0"):
        notes.append("frames were skipped to keep up: " + done.split(",")[-1].strip())
        if res.get("skip_lines"):
            notes.append("lag log: " + res["skip_lines"][0].split("]", 1)[-1].strip()[:110])
    res["verdict"] = verdict
    res["notes"] = notes
    return res


def fmt_row(res):
    tr = res["truth"]
    ve = tr["expect_video"]
    exp = ("advisory" if ve["advisory"] else "no advisory") + (", UNVERIFIED" if ve["unverified"] else "")
    exp += ", %s" % ve["state"]
    if ve.get("max_latency_s"):
        exp += ", <=%ss" % ve["max_latency_s"]
    obs = ("%d advisory" % res["advisories"] if res["advisories"] else "no advisory")
    obs += ", peak %s" % res["peak_state"]
    if "UNVERIFIED" in res["states_seen"] and res["peak_state"] != "UNVERIFIED":
        obs += ", UNVERIFIED seen"
    inc = res.get("incident")
    if inc and inc.get("via"):
        obs += ", via %s" % inc["via"]
    lat = "n/a" if res["latency_s"] is None else "%.1f s" % res["latency_s"]
    if res["latency_s"] is None and res["first_advisory_clip_t"] is not None:
        lat = "n/a (advisory at clip %.1f s)" % res["first_advisory_clip_t"]
    r = res["recall"]
    rec = "%d/%d = %.2f" % (r["hit"], r["gt"], (r["hit"] / r["gt"]) if r["gt"] else float("nan"))
    stall = tr.get("stall_start_s")
    label = res["tag"] + (" (no signal file)" if not res["signal_file"] else "")
    return "| %s | %s | %s | %s | %s | %s (+%s extra/poll) | %s |" % (
        label, exp, obs, ("%.0f s" % stall) if stall is not None else "-", lat, rec, r["extra_per_poll"],
        "**" + res["verdict"] + "**" + ("; " + "; ".join(res["notes"]) if res["notes"] else ""))


def _route_summary_rows(cfg, results):
    """One row per route: how many runs matched the video expectation, and the misses and false alarms by name."""
    rows = []
    for sid, meta in cfg.sites.items():
        rs = [r for r in results if r.get("site_id") == sid]
        if not rs:
            continue
        ok = [r for r in rs if r["verdict"].startswith("OK")]
        bad = [r for r in rs if not r["verdict"].startswith("OK")]
        rows.append("| %s | %s | %d | %d | %s |" % (
            meta["short"], sid, len(rs), len(ok),
            "; ".join("%s: %s" % (r["tag"] + ("" if r["signal_file"] else " (no signal file)"), r["verdict"]) for r in bad) or "none"))
    return rows


def write_routes_report(args, cfg, results, header, wall, jobs, render_times, render_wall):
    lines = [
        "# Video path eval, v1.4 routes (SYNTHETIC)",
        "",
        "**%s.**" % LINE,
        "",
        "Generated by `tools/video_eval.py --routes` (seed %d, no jitter), first run, as it came out. Each clip is drawn by "
        "`tools/render_video.py` from the route's own zone polygons and `layout` in `sim/routes.json` (camera on the lane "
        "centre, 29 m behind the far end of the queue zone, 30 m up, same lens and pitch as site 1), then h264-compressed "
        "(crf 23). Analysis is `vision/run_video.py --site <site_id>` with the classical blob detector and centroid tracker "
        "(not YOLO), paced in real time at %g fps into its own in-process server whose active site is that route. "
        "Thresholds and the detector are the ones used for site 1 (Hospital A). Nothing was retuned for a route and no "
        "`expect` was edited. These rows are a transfer test of our own pipeline on our own renders of representative "
        "demo layouts. They are not accuracy on real roads, not YOLO, and say nothing about night, rain or real cameras." % (
            args.seed, args.fps),
        "",
        "Wall time to analyse %d runs, %d at a time: **%.0f s**.%s" % (
            len(results), min(len(jobs), args.parallel), wall,
            (" Render time (parallel, wall): %.0f s." % render_wall) if render_times else " Clips were reused (not re-rendered this run)."),
        "",
        "## Per route",
        "",
        "| route | site id | runs | matched video expectation | misses, false alarms and other mismatches |",
        "|---|---|---|---|---|",
    ] + _route_summary_rows(cfg, results) + [""]
    total_ok = sum(1 for r in results if r["verdict"].startswith("OK"))
    lines += ["Overall: %d of %d runs match the video expectation; %d do not." % (
        total_ok, len(results), len(results) - total_ok),
        "Fragmentation check: %s." % (
            "; ".join("%s %s held %.0f s under %d track ids, longest single id %.0f s"
                      % (r["tag"], r["fragmentation"]["zone"], r["fragmentation"]["presence_s"],
                         r["fragmentation"]["track_ids"], r["fragmentation"]["longest_single_id_s"])
                      for r in results if (r.get("fragmentation") or {}).get("fragmented"))
            or "no run showed a stalled object that the tracker kept renaming"),
        ""]
    for sid, meta in cfg.sites.items():
        rs = [r for r in results if r.get("site_id") == sid]
        if not rs:
            continue
        lines += ["## %s (%s, %s)" % (meta["short"], sid, meta["kind"]), "", header] + [fmt_row(r) for r in rs] + [""]
    lines += [
        "Notes",
        "- Misses and false alarms are reported as they came out; nothing in the engine, the simulator or the detector was tuned to a clip or a route. Known detector limits are in `tools/README.md` ('Known weaknesses').",
        "- Expectations come from `sim/routes.json`, adjusted for what a video can show, by the same rules as site 1: a stale or conflicting feed (`*_stale_or_conflicting_feed`) is not representable (the clip shows normal flow, so UNVERIFIED is not expected), and `*_diversion_crossing_risk` needs an operator for RESPONSE and its pedestrian load is not in the picture, so INCIDENT is the highest state expected from video. Urgency is not compared.",
        "- Runs are paced in real time, %d at a time. A row that says 'frames skipped' is not comparable." % args.parallel,
        "- `--signal-file` is the hand annotation of the signal phases (taken from truth.json). Without it the red-light guard is off; each `*_red_light_pause` is also shown that way, as S3 is for site 1.",
        "- Latency is measured from the TRUE stall start the simulator drew (`run_meta`), on the engine's wall clock, from the moment `run_video` began posting.",
        "- Vehicle recall counts the renderer's drawn vehicles inside the route's ROI (queue lane x range from 2 m outside to 8 m beyond, or to the bay's far edge; y from access_zone.y0 to queue_zone.y1; stored as `site_geometry.roi_x/roi_y` in each truth.json) that have a tracked detection within %.0f m at each 0.25 s poll. It includes tracker warm-up. 'extra' is tracked detections in the ROI with no drawn vehicle nearby." % MATCH_M,
        "- Camera range differs by route (the far end of Hospital B is about 110 m from the camera, site 1's is about 85 m), so a smaller or farther vehicle can lower recall there without any change to the rules.",
        "- Clips: 960x540, 15 fps, processed at the nearest whole-frame step (every 2nd frame, 7.5 fps) for `--fps 10`. The mp4 files are not tracked in git.",
        "- Every run logged: %s" % ("; ".join("`%s`" % l.split("] ", 1)[-1] for l in (results[0].get("detector_lines") or ["(no DETECTOR line captured)"]))),
        "",
    ]
    text = "\n".join(lines)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    print("wrote", args.out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Analyze SYNTHETIC clips end to end (blob detector, not YOLO).")
    ap.add_argument("--scenarios", help="comma list, e.g. S1,S2 (default S1..S9; with --routes: ids or R2, R3 ... route prefixes)")
    ap.add_argument("--routes", action="store_true",
                    help="evaluate the v1.4 route scenarios (R2_.. to R5_..) instead of site 1; writes video_eval_routes.md")
    ap.add_argument("--holdout", action="store_true", help="also run the held-out H1..H6 scenarios")
    ap.add_argument("--parallel", type=int, default=4,
                    help="runs analyzed at the same time (default 4). Each run is paced in real time; at 10 at once on a "
                         "12-thread machine the runs fell behind, skipped frames and went UNVERIFIED from feed lag alone")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--fps", type=float, default=10.0, help="run_video processing rate (default 10)")
    ap.add_argument("--render-fps", type=float, default=15.0)
    ap.add_argument("--reuse", action="store_true", help="reuse clips already in footage/synthetic/")
    ap.add_argument("--no-signal-file", action="store_true", help="never pass the signal annotation")
    ap.add_argument("--also-no-signal", action=argparse.BooleanOptionalAction, default=True,
                    help="also run S3 without a signal file (default on)")
    ap.add_argument("--out", default=None, help="report path (default footage/synthetic/video_eval.md, or video_eval_routes.md with --routes)")
    args = ap.parse_args(argv)
    if args.out is None:
        args.out = ROUTES_OUT if args.routes else os.path.join(OUT_DIR, "video_eval.md")
    cfg = config_mod.load(os.path.join(ROOT, "sim", "scenarios.json"))
    if args.routes:
        pool = [s for s in cfg.all_scenarios if cfg.site_of(s) != cfg.site_id]
    else:
        pool = cfg.scenarios
    ids = [s["id"] for s in pool if args.holdout or not s.get("heldout")]
    if args.scenarios:
        want = [w.strip() for w in args.scenarios.split(",") if w.strip()]
        ids = [i for i in ids if any(i == w or i.startswith(w + "_") or i.split("_")[0] == w for w in want)]
    if not ids:
        print("no scenario matched", file=sys.stderr)
        return 2
    print(LINE, flush=True)
    render_times, render_wall = ensure_clips(ids, args.seed, args.reuse, args.render_fps)
    if render_times:
        print("rendered %d clips in %.1f s wall; per clip (s): %s" % (
            len(render_times), render_wall, ", ".join("%s %.1f" % (render_video.clip_name(k), v) for k, v in render_times.items())),
              flush=True)
    jobs = [(i, not args.no_signal_file, None) for i in ids]
    if args.also_no_signal and not args.no_signal_file:
        # S3 and its route twins (R<n>_red_light_pause) are also run without the signal annotation
        jobs += [(i, False, render_video.clip_name(i) + "-nosig") for i in ids
                 if i.startswith("S3") or i.endswith("_red_light_pause")]
    t0 = time.time()
    results = []
    # One process per run: each has its own in-process server and its own GIL, so 10 paced runs do not starve each other
    # (with threads in one process the runs fell behind real time, skipped frames and went UNVERIFIED for that reason alone).
    import multiprocessing
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(max_workers=max(1, min(len(jobs), args.parallel)), mp_context=ctx) as ex:
        futs = [ex.submit(run_clip, sid, sig, args.fps, tag) for sid, sig, tag in jobs]
        for f in futs:
            results.append(judge(f.result()))
    wall = time.time() - t0
    for r in results:
        if r["tag"].endswith("-nosig"):
            r["tag"] = r["tag"][:-len("-nosig")]
    header = ("| clip | expected from video | observed | true stall start | latency from true stall start | "
              "vehicle recall (renderer's list, ROI y 44..100) | verdict and notes |\n|---|---|---|---|---|---|---|")
    rows = [fmt_row(r) for r in results]
    if args.routes:
        return write_routes_report(args, cfg, results, header, wall, jobs, render_times, render_wall)
    ok = sum(1 for r in results if r["verdict"].startswith("OK"))
    misses = [r for r in results if not r["verdict"].startswith("OK")]
    lines = [
        "# Video path eval (SYNTHETIC)",
        "",
        "**%s.**" % LINE,
        "",
        "Generated by `tools/video_eval.py` (seed %d, no jitter). Clips are drawn by `tools/render_video.py` from the "
        "simulator's own tracks, then h264-compressed (crf 23). The detector is a classical background-subtraction blob "
        "detector with a centroid tracker (`vision/blob_detector.py`), not YOLO. Each clip ran in real time at %g fps "
        "through `vision/run_video.py` into its own in-process server. These rows are a regression check of our own "
        "pipeline on our own renders. They say nothing about accuracy on real roads, YOLO, night, rain or "
        "variable-frame-rate files." % (args.seed, args.fps),
        "",
        "Wall time to analyze %d runs, %d at a time: **%.0f s**.%s" % (
            len(results), min(len(jobs), args.parallel), wall, (" Render time (parallel, wall): %.0f s; per clip: %s." % (
                render_wall, ", ".join("%s %.0f s" % (k.split("_")[0], v) for k, v in render_times.items()))) if render_times else
            " Clips were reused (not re-rendered this run)."),
        "",
        header] + rows + [
        "",
        "Summary: %d of %d runs match the video expectation; %d do not: %s." % (
            ok, len(results), len(misses),
            "; ".join("%s %s" % (r["tag"] + ("" if r["signal_file"] else " (no signal file)"), r["verdict"]) for r in misses) or "none"),
        "Peak state differs from the simulator's expected state (advisory outcome still matched, counted OK above): %s." % (
            "; ".join("%s expected %s, peak %s" % (r["tag"], r["truth"]["expect_video"]["state"], r["peak_state"])
                      for r in results if r["verdict"] == "OK, state differs") or "none"),
        "Fragmentation check: %s." % (
            "; ".join("%s a stationary object held %s for %.0f s under %d track ids, longest single id %.0f s (dwell limit %.0f s)"
                      % (r["tag"], r["fragmentation"]["zone"], r["fragmentation"]["presence_s"],
                         r["fragmentation"]["track_ids"], r["fragmentation"]["longest_single_id_s"],
                         r["fragmentation"]["dwell_s"])
                      for r in results if (r.get("fragmentation") or {}).get("fragmented"))
            or "no run showed a stalled object that the tracker kept renaming"),
        "",
        "Notes",
        "- Misses and false alarms are reported as they came out; nothing in the engine, the simulator or the detector was tuned to a clip. Known causes are in `tools/README.md` ('Known weaknesses').",
        "- Runs are paced in real time and %d run at a time. With 10 at once on a 12-thread machine they fell behind, skipped frames and went UNVERIFIED from feed lag alone, so the default is `--parallel 4`; a row that says 'frames skipped' is not comparable." % args.parallel,
        "- Expectations come from `sim/scenarios.json`, adjusted for what a video can show: S5's stale camera is not representable "
        "(the clip shows normal flow, so UNVERIFIED is not expected), S6's RESPONSE needs an operator and the school-gate load "
        "is not in the picture, so INCIDENT is the highest state expected.",
        "- `--signal-file` is the hand annotation of the signal phases (taken from truth.json). Without it the red-light guard is off; S3 is also shown that way.",
        "- Latency is measured from the TRUE stall start the simulator drew (`run_meta`), on the engine's wall clock, from the moment `run_video` began posting.",
        "- Vehicle recall counts the renderer's drawn vehicles in the ROI (x 36..56, y 44..100 m) that have a tracked detection within %.0f m at each 0.25 s poll. It includes tracker warm-up (a track is reported after about 1 s), so it understates the detector alone. 'extra' is tracked detections in the ROI with no drawn vehicle nearby." % MATCH_M,
        "- Fragmentation check: recall matches each detection to *some* drawn vehicle, so it stays high even when the tracker keeps renaming one stalled car. The engine keeps one still_since per track id, so a renamed car never reaches `obstruction_dwell_s` and no incident opens. Stationary detections are therefore binned into %.0f m cells outside the crossing zone; a cell that held something for at least the dwell limit, under more than one id and with no single id lasting that long, is reported as FRAGMENTED in the row and in the summary above. This is a measurement of the tracker, not a new pass/fail rule: the verdict still comes from `expect_video`." % FRAG_CELL_M,
        "- Clips: 960x540, 15 fps, processed at the nearest whole-frame step (every 2nd frame, 7.5 fps) for `--fps 10`.",
        "- Every run logged: %s" % ("; ".join("`%s`" % l.split("] ", 1)[-1] for l in (results[0].get("detector_lines") or ["(no DETECTOR line captured)"]))),
        "- Each run is its own process with its own in-process server on an ephemeral port, so parallel runs do not share a GIL.",
        "",
    ]
    text = "\n".join(lines)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
