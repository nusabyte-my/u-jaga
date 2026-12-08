"""Eval harness: replay every scenario `repeat` times with jitter, synchronously (no sleeping).

All numbers are SYNTHETIC. Pass means the run met `expect` in scenarios.json:
advisory raised or not, UNVERIFIED reached or not, peak state, guard seen, urgency, raised-via,
latency bound, and diversion rejection/proposal. For scenarios that expect RESPONSE a
scripted operator applies confirm, approve_diversion, dispatch_marshals after the replay.

Three arms on the same event streams (see ujaga/baselines.py for the timers and how they are tuned):
  ujaga         the engine, advisories as raised.
  zone_timer    stop-timer on access_zone only.
  global_timer  stop-timer on access, queue and handover zones.

How each arm is scored (identical for all three, so nothing is graded on a curve):
  * Test seeds are 1000 to 1000+repeat-1, jittered. Calibration seeds 1 to 10 never appear here.
  * Normal scenario (ground_truth.incident false): every alert is a false alert. This includes S7
    (a legitimate 90 s handover) and S8 (queue leader waiting about 40 s). A timer that was calibrated
    on normal runs (which include S7 and S8) is quiet there on calibration seeds by construction, so
    the comparison shows what it costs: later alerts or missed short blockages (S9), not a rigged
    false-alert count. If a timer does raise false alerts on test seeds, it is reported.
  * Incident scenario: an alert at or after incident_start_s is a detection and its latency is alert
    time minus start; an alert before the start is a false alert. Any alert after the start counts as
    a detection, even if it is on another vehicle (generous to the timers).
  * recall = detected incident runs / incident runs. false_alerts = all false alerts (counted per
    alert, so one run can add several). false_alerts_per_normal_run = false alerts in normal scenarios
    divided by normal runs. Latency is over detected runs only, so an arm that detects less can look
    faster; read it with recall.
  * Per scenario, `advisories` is the number of runs in which the arm raised at least one alert.

The legacy per-scenario fields and `totals` are the U-Jaga! numbers exactly as before.
"""
from __future__ import annotations

from . import baselines, simulator
from .engine import Engine, STATE_RANK

TIE_RATE = 0.0005      # rates within this are reported as a tie
TIE_LATENCY_S = 1.0    # latencies within one simulator tick are reported as a tie
ARM_ORDER = ("ujaga", "zone_timer", "global_timer")


def _group(timed):
    """Group (arrival, event) pairs into ticks."""
    groups = []
    key = None
    for arrival, ev in timed:
        k = round(arrival)
        if k != key:
            groups.append([])
            key = k
        groups[-1].append(ev)
    return groups


def run_one(config, scenario, seed, jitter=True, timed=None):
    eng = Engine(config)
    gt = scenario.get("ground_truth", {})
    if timed is None:
        timed = simulator.generate_timed(scenario, seed=seed, jitter=jitter)
    for batch in _group(timed):
        eng.ingest_batch(batch)
    stats = eng.run_stats()
    snap = eng.snapshot()
    pre_state = snap["state"]
    inc = snap["incident"]
    expect = scenario.get("expect", {})
    result = {"stats": stats, "pre_operator_state": pre_state, "operator_blocked": None,
              "urgency": inc["urgency"] if inc else None}
    if expect.get("state") == "RESPONSE" and inc:
        # RESPONSE must not be reached without the operator.
        result["operator_blocked"] = (pre_state == "INCIDENT" and not inc["marshals_dispatched"])
        for act in ("confirm", "approve_diversion", "dispatch_marshals"):
            r = eng.action(inc["id"], act)
            if not r["ok"]:
                result["operator_error"] = "%s: %s" % (act, r["error"])
                break
        snap = eng.snapshot()
        inc = snap["incident"]
        result["urgency"] = inc["urgency"] if inc else None
        result["stats"] = eng.run_stats()
    result["diversion"] = inc["diversion"] if inc else None
    result["via"] = inc.get("via") if inc else None
    result["final_state"] = snap["state"]
    first = stats["advisories"][0] if stats["advisories"] else None
    start = gt.get("incident_start_s")
    result["latency"] = (first - start) if (first is not None and start is not None) else None
    return result


def _check(expect, run):
    fails = []
    st = run["stats"]
    adv = len(st["advisories"])
    if bool(adv) != bool(expect.get("advisory")):
        fails.append("advisory=%s expected %s" % (bool(adv), expect.get("advisory")))
    unv = st["unverified_entered"] > 0
    if "unverified" in expect and unv != bool(expect["unverified"]):
        fails.append("unverified=%s expected %s" % (unv, expect["unverified"]))
    if "state" in expect and st["peak_state"] != expect["state"]:
        fails.append("peak state %s expected %s" % (st["peak_state"], expect["state"]))
    if expect.get("guard") and expect["guard"] not in st["guards_seen"]:
        fails.append("guard %s never fired (saw %s)" % (expect["guard"], st["guards_seen"]))
    if "urgency" in expect and run["urgency"] != expect["urgency"]:
        fails.append("urgency %s expected %s" % (run["urgency"], expect["urgency"]))
    if "max_latency_s" in expect:
        if run["latency"] is None or run["latency"] > expect["max_latency_s"]:
            fails.append("latency %s above %s" % (run["latency"], expect["max_latency_s"]))
    if "via" in expect:
        got = (run.get("via"))
        if got != expect["via"]:
            fails.append("raised via %s expected %s" % (got, expect["via"]))
    if expect.get("requires_operator_approval") and not run["operator_blocked"]:
        fails.append("reached RESPONSE without operator approval")
    if run.get("operator_error"):
        fails.append("operator step failed: " + run["operator_error"])
    dv = expect.get("diversion")
    if dv:
        div = run["diversion"] or {}
        have = [(r["route"], r["reason"]) for r in div.get("rejected", [])]
        for r in dv.get("rejected", []):
            if (r["route"], r["reason"]) not in have:
                fails.append("diversion rejection %s missing (have %s)" % (r, have))
        if "proposed" in dv:
            got = (div.get("proposed") or {}).get("route")
            if got != dv["proposed"]:
                fails.append("proposed route %s expected %s" % (got, dv["proposed"]))
    return fails


def _score(times, incident_truth, start):
    """One arm, one run -> (detected, false_alert_count, latency_s). See the module docstring."""
    times = sorted(times)
    if not incident_truth:
        return False, len(times), None
    if start is None:
        return bool(times), 0, None
    early = [t for t in times if t < start]
    late = [t for t in times if t >= start]
    return bool(late), len(early), (late[0] - start if late else None)


def _lat(vals):
    if not vals:
        return {"min": None, "mean": None, "max": None}
    return {"min": round(min(vals), 2), "mean": round(sum(vals) / len(vals), 2), "max": round(max(vals), 2)}


class _Arm:
    """Accumulates one arm across all scenarios, and per scenario."""

    def __init__(self):
        self.incident_runs = self.detected = self.normal_runs = 0
        self.false_total = self.false_normal = 0
        self.lats = []
        self.sc = {}

    def begin(self, sid):
        self.sc[sid] = {"runs_with_alert": 0, "false": 0, "lats": []}

    def add(self, sid, times, incident_truth, start):
        detected, false_n, lat = _score(times, incident_truth, start)
        s = self.sc[sid]
        if times:
            s["runs_with_alert"] += 1
        s["false"] += false_n
        self.false_total += false_n
        if incident_truth:
            self.incident_runs += 1
            if detected:
                self.detected += 1
            if lat is not None:
                s["lats"].append(lat)
                self.lats.append(lat)
        else:
            self.normal_runs += 1
            self.false_normal += false_n

    def scenario(self, sid):
        s = self.sc[sid]
        return {"advisories": s["runs_with_alert"], "false_alerts": s["false"], "latency_s": _lat(s["lats"])}

    def totals(self, label, limit_s=None):
        out = {"label": label}
        if limit_s is not None:
            out["T_s"] = limit_s
        out.update({
            "recall": round(self.detected / self.incident_runs, 3) if self.incident_runs else None,
            "detected_runs": self.detected, "incident_runs": self.incident_runs,
            "false_alerts": self.false_total,
            "false_alerts_per_normal_run": (round(self.false_normal / self.normal_runs, 3)
                                            if self.normal_runs else None),
            "normal_runs": self.normal_runs,
            "latency_s": _lat(self.lats)})
        return out


def _cmp(a, b, tie, higher_better):
    """How arm `a` compares with arm `b` on one metric: 'beats', 'ties' or 'trails'."""
    if a is None and b is None:
        return "ties"
    if a is None:
        return "trails"
    if b is None:
        return "beats"
    if abs(a - b) <= tie:
        return "ties"
    return "beats" if ((a > b) == higher_better) else "trails"


def _fmt(v, unit=""):
    return "none" if v is None else ("%.3f" % v if unit == "" else "%.1f%s" % (v, unit))


def make_note(arms, repeat):
    """One sentence, generated from the numbers. Never hard-coded."""
    u = arms["ujaga"]
    parts = []
    for key in ("zone_timer", "global_timer"):
        a = arms[key]
        rc = _cmp(a["recall"], u["recall"], TIE_RATE, True)
        fc = _cmp(a["false_alerts_per_normal_run"], u["false_alerts_per_normal_run"], TIE_RATE, False)
        la, lu = a["latency_s"]["mean"], u["latency_s"]["mean"]
        lc = _cmp(la, lu, TIE_LATENCY_S, False)
        parts.append(
            "%s (T=%g s) %s U-Jaga! on recall (%s vs %s), %s on false alerts per normal run (%s vs %s) "
            "and %s on mean latency (%s vs %s)"
            % (a["label"], a["T_s"], rc, _fmt(a["recall"]), _fmt(u["recall"]), fc,
               _fmt(a["false_alerts_per_normal_run"]), _fmt(u["false_alerts_per_normal_run"]), lc,
               "no detections" if la is None else "%.1f s" % la,
               "no detections" if lu is None else "%.1f s" % lu))
    return ("SYNTHETIC, %d jittered runs per scenario, timers calibrated on normal runs only: %s "
            "(latency is over detected runs only)." % (repeat, "; ".join(parts)))


def run(config, repeat=20, calibration_seeds=baselines.CALIBRATION_SEEDS):
    repeat = int(repeat)
    if repeat < 1:
        raise ValueError("repeat must be >= 1")
    thr = config.params["stationary_speed_kmh"]
    calib = baselines.calibrate(config, seeds=calibration_seeds)
    limits = {name: calib[name]["T_s"] for name, _, _ in baselines.ARMS}
    zones = {name: calib[name]["zones"] for name, _, _ in baselines.ARMS}
    arms = {name: _Arm() for name in ARM_ORDER}
    out = []
    tp = fp = fn = 0
    all_latencies = []
    total_false = 0
    for sc in config.scenarios:
        expect = sc.get("expect", {})
        gt = sc.get("ground_truth", {})
        incident_truth = bool(gt.get("incident"))
        start = gt.get("incident_start_s")
        for a in arms.values():
            a.begin(sc["id"])
        advisories = false_adv = unverified_runs = 0
        lats = []
        failures = []
        for i in range(repeat):
            seed = 1000 + i
            timed = simulator.generate_timed(sc, seed=seed, jitter=True)
            r = run_one(config, sc, seed=seed, jitter=True, timed=timed)
            n = len(r["stats"]["advisories"])
            arms["ujaga"].add(sc["id"], r["stats"]["advisories"], incident_truth, start)
            for name in limits:
                arms[name].add(sc["id"], baselines.alerts(timed, zones[name], thr, limits[name]),
                               incident_truth, start)
            if n:
                advisories += 1
            if r["stats"]["unverified_entered"]:
                unverified_runs += 1
            if incident_truth:
                if n:
                    tp += 1
                    if r["latency"] is not None:
                        lats.append(r["latency"])
                else:
                    fn += 1
            else:
                fp += n
                false_adv += n
            for f in _check(expect, r):
                failures.append("seed %d: %s" % (seed, f))
        total_false += false_adv
        all_latencies += lats
        out.append({
            "id": sc["id"], "title": sc.get("title"), "runs": repeat, "advisories": advisories,
            "expected_advisory": bool(expect.get("advisory")),
            "detection_latency_s": ({"min": round(min(lats), 2), "mean": round(sum(lats) / len(lats), 2),
                                     "max": round(max(lats), 2)} if lats else
                                    {"min": None, "mean": None, "max": None}),
            "false_advisories": false_adv, "unverified_runs": unverified_runs,
            "pass": not failures, "failures": failures[:5],
            "arms": {name: arms[name].scenario(sc["id"]) for name in ARM_ORDER},
        })
    arm_totals = {"ujaga": arms["ujaga"].totals("U-Jaga!")}
    for name, label, _ in baselines.ARMS:
        arm_totals[name] = arms[name].totals(label, limits[name])
    return {
        "repeat": repeat, "label": "SYNTHETIC", "jitter": True, "scenarios": out,
        "totals": {
            "precision": round(tp / (tp + fp), 3) if (tp + fp) else None,
            "recall": round(tp / (tp + fn), 3) if (tp + fn) else None,
            "false_advisories": total_false,
            "detection_latency_s_mean": round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else None,
            "unverified_rate": round(sum(s["unverified_runs"] for s in out) / float(repeat * len(out)), 3),
        },
        "arms": arm_totals,
        "calibration": calib,
        "note": make_note(arm_totals, repeat),
    }
