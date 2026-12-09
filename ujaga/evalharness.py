"""Eval harness: replay every scenario `repeat` times with jitter, synchronously (no sleeping).

All numbers are SYNTHETIC. Pass means the run met `expect` in scenarios.json:
advisory raised or not, UNVERIFIED reached or not, peak state, guard seen, urgency, raised-via,
latency bound, and diversion rejection/proposal. For scenarios that expect RESPONSE a
scripted operator applies confirm, approve_diversion, dispatch_marshals after the replay.

Three arms on the same event streams (see ujaga/baselines.py for the timers and how they are tuned):
  ujaga         the engine, advisories as raised.
  zone_timer    stop-timer on access_zone only.
  global_timer  stop-timer on access, queue and handover zones.

Two groups, reported separately (result["groups"]):
  regression  S1 to S9. Scripted regression: the thresholds were tuned on these scenarios and the timer
              limits are calibrated on their normal runs, so a tie on false alerts is by construction.
              This is not held-out accuracy. The top-level `arms`, `totals`, `scenarios`, `calibration`
              are this group, exactly as before.
  heldout     scenarios with "heldout": true (H1 to H6), written after the thresholds were frozen. Never
              used for calibration, never used to change a threshold. Misses are reported, not hidden.

How each arm is scored (identical for all three, so nothing is graded on a curve):
  * Test seeds are 1000 to 1000+repeat-1, jittered. Calibration seeds 1 to 10 never appear here.
  * Normal scenario (ground_truth.incident false): every alert is a false alert. This includes S7
    (a legitimate 90 s handover) and S8 (queue leader waiting about 40 s).
  * Incident scenario: the TRUE (jittered) stall start comes from simulator.run_meta() and is used for
    every arm. An alert at or after it is a detection and its latency is alert time minus that start; an
    alert before it is a false alert. Any alert after the start counts as a detection, even if it is on
    another vehicle (generous to the timers).
  * recall = detected incident runs / incident runs. false_alerts = all false alerts (counted per
    alert, so one run can add several). false_alerts_per_normal_run = false alerts in normal scenarios
    divided by normal runs. Latency is over detected runs only, so an arm that detects less can look
    faster; read it with recall, or use the like-for-like latency (runs both arms detected).
  * Censoring: an incident run is CENSORED for an arm when the clip ended less than that arm's minimum
    dwell after the true stall start (timer: its T; U-Jaga!: min(obstruction_dwell_s, bypass_dwell_s)).
    It could not have fired. An undetected censored run is `not_fired_by_clip_end`; any other undetected
    run is `missed_runs`. `recall` keeps its plain definition; `recall_excluding_censored` drops them.
  * Per scenario, `advisories` is the number of runs in which the arm raised at least one alert.

`timer_sensitivity` recomputes each timer's limit, recall and false alerts for baseline_margin_s of 0, 2
and 5 from the same calibration maximum: T = max normal dwell + margin.

LEGACY: `totals` (precision, recall, false_advisories, detection_latency_s_mean, unverified_rate) are the
U-Jaga!-only numbers from the first version, kept so old consumers do not break. They use different
definitions from the per-arm numbers (see totals.definition). Quote the per-arm numbers.
"""
from __future__ import annotations

from . import baselines, simulator
from . import config as config_mod
from .engine import Engine

TIE_RATE = 0.0005      # rates within this are reported as a tie
TIE_LATENCY_S = 1.0    # latencies within one simulator tick are reported as a tie
ARM_ORDER = ("ujaga", "zone_timer", "global_timer")
SENSITIVITY_MARGINS = (0, 2, 5)
GROUP_TITLES = {"regression": "scripted regression, thresholds were tuned on it",
                "heldout": "written after thresholds were frozen"}
# A route other than site 1 (v1.4) reports its scenarios under the "regression" key so the result keeps the
# same shape, but they are a transfer test: thresholds were frozen on Hospital A before they were written.
ROUTE_GROUP_TITLES = {"regression": "transfer test: thresholds frozen on Hospital A, route scenarios written after the freeze",
                      "heldout": GROUP_TITLES["heldout"]}
FREEZE_NOTE = "Thresholds frozen on Hospital A; other routes are a transfer test."
MAX_ALL_ROUTES_REPEAT = 10
LEGACY_DEFINITION = (
    "LEGACY U-Jaga!-only totals over the regression group. precision = runs with an advisory in incident "
    "scenarios / (those runs + false advisories counted per advisory in normal scenarios). recall = incident "
    "runs with any advisory, even one raised before the stall started, / incident runs. unverified_rate = "
    "runs that reached UNVERIFIED / all regression runs (normal and incident). The per-arm numbers in `arms` "
    "use stricter definitions; quote those.")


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
    # arms_live is a console view; the eval scores the timers itself, so keep it out of the hot loop.
    eng = Engine(config, arms_live=False)
    gt = scenario.get("ground_truth", {})
    meta = {}
    if timed is None:
        timed = simulator.generate_timed(scenario, seed=seed, jitter=jitter, meta=meta)
    else:
        meta = simulator.run_meta(scenario, seed=seed, jitter=jitter)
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
    start = meta.get("incident_start_s")
    result["true_start_s"] = start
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


def _mean(vals):
    return round(sum(vals) / len(vals), 2) if vals else None


class _Arm:
    """Accumulates one arm over one group of scenarios, and per scenario."""

    def __init__(self):
        self.incident_runs = self.detected = self.normal_runs = 0
        self.censored = self.not_fired = self.missed = 0
        self.false_total = self.false_normal = 0
        self.lats = []
        self.run_lat = {}
        self.sc = {}

    def begin(self, sid):
        self.sc[sid] = {"runs_with_alert": 0, "false": 0, "lats": [], "detected": 0, "censored": 0, "missed": 0}

    def add(self, sid, idx, times, incident_truth, start, duration, min_dwell_s):
        detected, false_n, lat = _score(times, incident_truth, start)
        s = self.sc[sid]
        if times:
            s["runs_with_alert"] += 1
        s["false"] += false_n
        self.false_total += false_n
        if incident_truth:
            self.incident_runs += 1
            cens = (start is not None and min_dwell_s is not None and duration - start < min_dwell_s - 1e-9)
            if cens:
                self.censored += 1
                s["censored"] += 1
            if detected:
                self.detected += 1
                s["detected"] += 1
            elif cens:
                self.not_fired += 1
            else:
                self.missed += 1
                s["missed"] += 1
            if lat is not None:
                s["lats"].append(lat)
                self.lats.append(lat)
                self.run_lat[(sid, idx)] = lat
        else:
            self.normal_runs += 1
            self.false_normal += false_n

    def scenario(self, sid):
        s = self.sc[sid]
        return {"advisories": s["runs_with_alert"], "false_alerts": s["false"], "latency_s": _lat(s["lats"]),
                "detected_runs": s["detected"], "censored_runs": s["censored"], "missed_runs": s["missed"]}

    def totals(self, label, limit_s=None, min_dwell_s=None):
        out = {"label": label}
        if limit_s is not None:
            out["T_s"] = limit_s
        if min_dwell_s is not None:
            out["min_dwell_s"] = min_dwell_s
        live = self.incident_runs - self.censored
        out.update({
            "recall": round(self.detected / self.incident_runs, 3) if self.incident_runs else None,
            "detected_runs": self.detected, "incident_runs": self.incident_runs,
            "censored_runs": self.censored, "not_fired_by_clip_end": self.not_fired,
            "missed_runs": self.missed,
            "recall_excluding_censored": round(self.detected / live, 3) if live > 0 else None,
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


def _paired_text(a, u):
    """Mean latency of the two arms, like for like when the eval supplied the paired figures."""
    pr = a.get("latency_paired_with_ujaga")
    if pr is None:
        la, lu = a["latency_s"]["mean"], u["latency_s"]["mean"]
        lc = _cmp(la, lu, TIE_LATENCY_S, False)
        return ("%s on mean latency (%s vs %s)"
                % (lc, "no detections" if la is None else "%.1f s" % la,
                   "no detections" if lu is None else "%.1f s" % lu))
    if not pr["runs"]:
        return "no runs both arms detected, so latency cannot be compared"
    lc = _cmp(pr["mean_s"], pr["ujaga_mean_s"], TIE_LATENCY_S, False)
    return ("%s on mean latency over the %d runs both arms detected (%.1f s vs %.1f s)"
            % (lc, pr["runs"], pr["mean_s"], pr["ujaga_mean_s"]))


def _group_sentence(arms):
    parts = []
    u = arms["ujaga"]
    for key in ("zone_timer", "global_timer"):
        a = arms[key]
        rc = _cmp(a["recall"], u["recall"], TIE_RATE, True)
        fc = _cmp(a["false_alerts_per_normal_run"], u["false_alerts_per_normal_run"], TIE_RATE, False)
        parts.append(
            "%s (T=%g s) %s U-Jaga! on recall (%s vs %s), %s on false alerts per normal run (%s vs %s) and %s"
            % (a["label"], a["T_s"], rc, _fmt(a["recall"]), _fmt(u["recall"]), fc,
               _fmt(a["false_alerts_per_normal_run"]), _fmt(u["false_alerts_per_normal_run"]),
               _paired_text(a, u)))
    return "; ".join(parts)


def make_note(arms, repeat, heldout=None, calibration=None, sensitivity=None, titles=None, label=None):
    """The comparison note, generated from the numbers. Never hard-coded.

    `arms` is the regression group. The optional arguments add what the first sentence cannot say:
    why a tie on false alerts is not evidence, how the timers behave with a smaller margin, how many
    runs clip length censored, and what happened on the held-out group.
    """
    u = arms["ujaga"]
    titles = titles or GROUP_TITLES
    label = label or "Regression group"
    out = ["SYNTHETIC, %d jittered runs per scenario. %s (%s), timers calibrated on its "
           "normal runs only: %s (latency is over detected runs only)."
           % (repeat, label, titles["regression"], _group_sentence(arms))]
    if calibration is not None:
        ties = [k for k in ("zone_timer", "global_timer")
                if _cmp(arms[k]["false_alerts_per_normal_run"], u["false_alerts_per_normal_run"], TIE_RATE, False) == "ties"]
        if len(ties) == 2:
            out.append("The timers tie U-Jaga! on false alerts per normal run (zone timer %s, global timer %s, "
                       "U-Jaga! %s) 'by construction': each timer limit is the longest normal dwell in these "
                       "same scripted scenarios (zone %.0f s, global %.0f s) plus %g s, so a tie is expected "
                       "by design and is not evidence either way."
                       % (_fmt(arms["zone_timer"]["false_alerts_per_normal_run"]),
                          _fmt(arms["global_timer"]["false_alerts_per_normal_run"]),
                          _fmt(u["false_alerts_per_normal_run"]),
                          calibration["zone_timer"]["max_normal_dwell_s"],
                          calibration["global_timer"]["max_normal_dwell_s"], calibration["margin_s"]))
        else:
            out.append("The timers do not tie with U-Jaga! on false alerts per normal run (%s), so the limit "
                       "calibrated on seeds 1 to 10 was exceeded on test seeds; that is reported as measured."
                       % ", ".join("%s %s" % (arms[k]["label"], _fmt(arms[k]["false_alerts_per_normal_run"]))
                                   for k in ("zone_timer", "global_timer")))
    cens = {k: arms[k].get("censored_runs", 0) for k in ARM_ORDER}
    if any(cens.values()):
        out.append("Clip length censored incident runs, which are counted as 'not fired by clip end' and not "
                   "as misses: %s (of %d incident runs each)."
                   % (", ".join("%s %d" % (arms[k]["label"], cens[k]) for k in ARM_ORDER if cens[k]),
                      u["incident_runs"]))
    elif calibration is not None:
        out.append("No regression incident run was censored by clip length for any arm.")
    if sensitivity:
        bits = []
        for k in ("zone_timer", "global_timer"):
            rows = sensitivity.get(k) or []
            if rows:
                bits.append("%s: %s" % (arms[k]["label"], "; ".join(
                    "margin %g s gives T=%g s, recall %s, %d false alert(s)"
                    % (r["margin_s"], r["T_s"], _fmt(r["recall"]), r["false_alerts"]) for r in rows)))
        if bits:
            out.append("Timer margin sensitivity (regression group): " + ". ".join(bits) + ".")
    if heldout and heldout.get("scenario_ids"):
        ha = heldout["arms"]
        hu = ha["ujaga"]
        miss = heldout.get("failed_ids") or []
        out.append(
            "Held-out group (%s; %d scenarios, %d runs each, never used for calibration): U-Jaga! detected "
            "%d of %d incident runs (recall %s) with %d false alert(s) on %d normal runs, and met its "
            "expectation in %d of %d scenarios%s. %s."
            % (titles["heldout"], len(heldout["scenario_ids"]), repeat, hu["detected_runs"],
               hu["incident_runs"], _fmt(hu["recall"]), hu["false_alerts"], hu["normal_runs"],
               heldout["scenarios_passed"], len(heldout["scenario_ids"]),
               (" (not met: %s)" % ", ".join(miss)) if miss else "", _group_sentence(ha)))
    return " ".join(out)


def _sens_row(margin, limit, arm):
    t = arm.totals("")
    return {"margin_s": margin, "T_s": limit, "recall": t["recall"], "detected_runs": t["detected_runs"],
            "incident_runs": t["incident_runs"], "censored_runs": t["censored_runs"],
            "false_alerts": t["false_alerts"],
            "false_alerts_per_normal_run": t["false_alerts_per_normal_run"]}


def run(config, repeat=20, calibration_seeds=baselines.CALIBRATION_SEEDS, site_id=None):
    """Eval one site. `site_id=None` is the Config's own site (site 1 for the default Config), unchanged output
    plus the site_id, short and kind keys. A route is calibrated on its own normal-only runs."""
    repeat = int(repeat)
    if repeat < 1:
        raise ValueError("repeat must be >= 1")
    if site_id is not None:
        config = config.for_site(site_id)
    site_meta = config.meta()
    is_route = config.site_id != config_mod.DEFAULT_SITE_ID
    titles = ROUTE_GROUP_TITLES if is_route else GROUP_TITLES
    p = config.params
    thr = p["stationary_speed_kmh"]
    ujaga_min = min(p["obstruction_dwell_s"], p["bypass_dwell_s"])
    calib = baselines.calibrate_cached(config, seeds=calibration_seeds)
    limits = {name: calib[name]["T_s"] for name, _, _ in baselines.ARMS}
    zones = {name: calib[name]["zones"] for name, _, _ in baselines.ARMS}
    margins = sorted(set(SENSITIVITY_MARGINS) | {calib["margin_s"]})
    sens_limit = {name: {m: (limits[name] if m == calib["margin_s"]
                             else round(calib[name]["max_normal_dwell_s"] + m, 2)) for m in margins}
                  for name in limits}
    group_of = lambda sc: "heldout" if sc.get("heldout") else "regression"  # noqa: E731
    arms = {g: {name: _Arm() for name in ARM_ORDER} for g in GROUP_TITLES}
    sens = {g: {name: {m: _Arm() for m in margins} for name in limits} for g in GROUP_TITLES}
    out = {g: [] for g in GROUP_TITLES}
    tp = fp = fn = 0
    all_latencies = []
    total_false = 0
    for sc in config.scenarios:
        g = group_of(sc)
        expect = sc.get("expect", {})
        gt = sc.get("ground_truth", {})
        incident_truth = bool(gt.get("incident"))
        duration = float(sc["duration_s"])
        for a in arms[g].values():
            a.begin(sc["id"])
        for per_m in sens[g].values():
            for a in per_m.values():
                a.begin(sc["id"])
        advisories = false_adv = unverified_runs = 0
        g_tp = g_fp = g_fn = 0
        lats = []
        failures = []
        for i in range(repeat):
            seed = 1000 + i
            meta = {}
            timed = simulator.generate_timed(sc, seed=seed, jitter=True, meta=meta)
            start = meta["incident_start_s"]
            r = run_one(config, sc, seed=seed, jitter=True, timed=timed)
            n = len(r["stats"]["advisories"])
            arms[g]["ujaga"].add(sc["id"], i, r["stats"]["advisories"], incident_truth, start, duration, ujaga_min)
            for name in limits:
                eps = baselines.episodes(timed, zones[name], thr)
                arms[g][name].add(sc["id"], i, baselines.alerts_from_episodes(eps, limits[name]),
                                  incident_truth, start, duration, limits[name])
                for m in margins:
                    sens[g][name][m].add(sc["id"], i, baselines.alerts_from_episodes(eps, sens_limit[name][m]),
                                         incident_truth, start, duration, sens_limit[name][m])
            if n:
                advisories += 1
            if r["stats"]["unverified_entered"]:
                unverified_runs += 1
            if incident_truth:
                if n:
                    g_tp += 1
                    if r["latency"] is not None:
                        lats.append(r["latency"])
                else:
                    g_fn += 1
            else:
                g_fp += n
                false_adv += n
            # tp, fp, fn, total_false and all_latencies feed only the legacy totals: regression group only
            for f in _check(expect, r):
                failures.append("seed %d: %s" % (seed, f))
        if g == "regression":
            total_false += false_adv
            all_latencies += lats
            tp, fp, fn = tp + g_tp, fp + g_fp, fn + g_fn
        out[g].append({
            "id": sc["id"], "title": sc.get("title"), "group": sc.get("group", g), "heldout": g == "heldout",
            "runs": repeat, "advisories": advisories,
            "expected_advisory": bool(expect.get("advisory")),
            "detection_latency_s": ({"min": round(min(lats), 2), "mean": round(sum(lats) / len(lats), 2),
                                     "max": round(max(lats), 2)} if lats else
                                    {"min": None, "mean": None, "max": None}),
            "false_advisories": false_adv, "unverified_runs": unverified_runs,
            "pass": not failures, "failures": failures[:5],
            "arms": {name: arms[g][name].scenario(sc["id"]) for name in ARM_ORDER},
        })

    def finish(g):
        a = arms[g]
        totals = {"ujaga": a["ujaga"].totals("U-Jaga!", min_dwell_s=ujaga_min)}
        for name, label, _ in baselines.ARMS:
            totals[name] = a[name].totals(label, limits[name])
        base = a["ujaga"].run_lat
        for name, _, _ in baselines.ARMS:
            both = [k for k in a[name].run_lat if k in base]
            totals[name]["latency_paired_with_ujaga"] = {
                "runs": len(both), "mean_s": _mean([a[name].run_lat[k] for k in both]),
                "ujaga_mean_s": _mean([base[k] for k in both])}
        return totals

    group_arms = {g: finish(g) for g in GROUP_TITLES}
    group_sens = {g: {name: [_sens_row(m, sens_limit[name][m], sens[g][name][m]) for m in margins]
                      for name in limits} for g in GROUP_TITLES}
    groups = {}
    for g in GROUP_TITLES:
        rows = out[g]
        groups[g] = {"label": titles[g], "scenario_ids": [r["id"] for r in rows], "runs_per_scenario": repeat,
                     "scenarios": rows, "scenarios_passed": sum(1 for r in rows if r["pass"]),
                     "failed_ids": [r["id"] for r in rows if not r["pass"]],
                     "arms": group_arms[g], "timer_sensitivity": group_sens[g]}
    reg = out["regression"]
    return {
        "site_id": config.site_id, "short": site_meta.get("short"), "kind": site_meta.get("kind"),
        "repeat": repeat, "label": "SYNTHETIC", "jitter": True, "scenarios": reg,
        "totals": {
            "legacy": True, "definition": LEGACY_DEFINITION, "scope": "regression",
            "precision": round(tp / (tp + fp), 3) if (tp + fp) else None,
            "recall": round(tp / (tp + fn), 3) if (tp + fn) else None,
            "false_advisories": total_false,
            "detection_latency_s_mean": round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else None,
            "unverified_rate": round(sum(s["unverified_runs"] for s in reg) / float(repeat * len(reg)), 3) if reg else None,
        },
        "arms": group_arms["regression"],
        "groups": groups,
        "timer_sensitivity": group_sens["regression"],
        "calibration": calib,
        "definitions": {
            "groups": {g: titles[g] for g in GROUP_TITLES},
            "latency": "alert arrival time minus the TRUE (jittered) stall start from simulator.run_meta, all arms",
            "censored_runs": "incident runs where the clip ended less than the arm's minimum dwell after the true stall start",
            "not_fired_by_clip_end": "undetected censored runs: the arm could not have fired, so they are not misses",
            "missed_runs": "undetected runs that were not censored",
            "latency_paired_with_ujaga": "mean latency over runs both that arm and U-Jaga! detected",
            "legacy": LEGACY_DEFINITION},
        "note": make_note(group_arms["regression"], repeat,
                          heldout=groups["heldout"] if groups["heldout"]["scenario_ids"] else None,
                          calibration=calib, sensitivity=group_sens["regression"],
                          titles=titles, label="Transfer group" if is_route else None),
    }


def _summary_row(res):
    """One line per route for the eval panel: pass count, and recall, false alerts and latency for each arm."""
    arms = res["arms"]
    row = {"site_id": res["site_id"], "short": res["short"], "kind": res["kind"],
           "scenarios": len(res["scenarios"]),
           "scenarios_passed": sum(1 for s in res["scenarios"] if s["pass"]),
           "failed_ids": [s["id"] for s in res["scenarios"] if not s["pass"]],
           "normal_runs": arms["ujaga"]["normal_runs"], "incident_runs": arms["ujaga"]["incident_runs"],
           "arms": {}}
    for name in ARM_ORDER:
        a = arms[name]
        row["arms"][name] = {"label": a["label"], "recall": a["recall"], "detected_runs": a["detected_runs"],
                             "false_alerts": a["false_alerts"],
                             "false_alerts_per_normal_run": a["false_alerts_per_normal_run"],
                             "latency_s": a["latency_s"], "T_s": a.get("T_s")}
    return row


def run_routes(config, repeat=20, calibration_seeds=baselines.CALIBRATION_SEEDS):
    """Eval every site, each calibrated on its own normal-only runs. Thresholds are shared and frozen.

    Returns {"sites": {site_id: run() result}, "summary": [one row per site], ...}. Slow: one run() per site."""
    sites = {sid: run(config, repeat=repeat, calibration_seeds=calibration_seeds, site_id=sid)
             for sid in config.sites}
    return {"kind": "routes", "label": "SYNTHETIC", "repeat": int(repeat), "freeze_note": FREEZE_NOTE,
            "sites": sites, "summary": [_summary_row(r) for r in sites.values()]}
