"""Eval harness: replay every scenario `repeat` times with jitter, synchronously (no sleeping).

All numbers are SYNTHETIC. Pass means the run met `expect` in scenarios.json:
advisory raised or not, UNVERIFIED reached or not, peak state, guard seen, urgency,
latency bound, and diversion rejection/proposal. For scenarios that expect RESPONSE a
scripted operator applies confirm, approve_diversion, dispatch_marshals after the replay.
"""
from __future__ import annotations

from . import simulator
from .engine import Engine, STATE_RANK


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


def run_one(config, scenario, seed, jitter=True):
    eng = Engine(config)
    gt = scenario.get("ground_truth", {})
    for batch in _group(simulator.generate_timed(scenario, seed=seed, jitter=jitter)):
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


def run(config, repeat=20):
    repeat = int(repeat)
    if repeat < 1:
        raise ValueError("repeat must be >= 1")
    out = []
    tp = fp = fn = 0
    all_latencies = []
    total_false = 0
    for sc in config.scenarios:
        expect = sc.get("expect", {})
        incident_truth = bool(sc.get("ground_truth", {}).get("incident"))
        advisories = false_adv = unverified_runs = 0
        lats = []
        failures = []
        for i in range(repeat):
            r = run_one(config, sc, seed=1000 + i, jitter=True)
            n = len(r["stats"]["advisories"])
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
                failures.append("seed %d: %s" % (1000 + i, f))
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
        })
    return {
        "repeat": repeat, "label": "SYNTHETIC", "jitter": True, "scenarios": out,
        "totals": {
            "precision": round(tp / (tp + fp), 3) if (tp + fp) else None,
            "recall": round(tp / (tp + fn), 3) if (tp + fn) else None,
            "false_advisories": total_false,
            "detection_latency_s_mean": round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else None,
            "unverified_rate": round(sum(s["unverified_runs"] for s in out) / float(repeat * len(out)), 3),
        },
    }
