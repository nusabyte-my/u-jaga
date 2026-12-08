"""Commodity stop-timer baselines, run on the same event streams as U-Jaga!. All numbers SYNTHETIC.

Two arms, as a stock video-management system would ship them:

  zone_timer    alert when any vehicle is stationary in access_zone (L) for T_L seconds.
                handover_zone (H) and queue_zone (B) are silent.
  global_timer  alert when any vehicle is stationary in any monitored zone (L, B or H) for T_G seconds.

Neither timer knows about the signal phase, the head of the queue, the handover guard or bypassing
traffic. "Stationary" means the same thing it means for the engine: speed below
config.stationary_speed_kmh, same zone, same track id, consecutive samples. A timer raises one alert
per stationary episode (a vehicle that keeps standing is not alerted again).

Calibration (no peeking at the test set)
  T = max(observed stationary dwell in normal-only calibration runs) + config.baseline_margin_s.
  Normal-only means regression scenarios with ground_truth.incident == false, seeds 1 to 10, jittered.
  Incident scenarios are never read here. Held-out scenarios ("heldout": true) are skipped even when
  they are normal, so they never feed calibration. The reported test seeds are 1000 to 1000+repeat-1, so the
  calibration and test seeds never overlap.
  The normal set includes the hard negatives (S7 handover held 90 s, S8 queue leader waiting about
  40 s, S3 red light). A timer tuned this way is quiet on them by construction; the price shows up in
  latency and in missed short blockages (S9), not in false alerts. Test seeds can still exceed the
  calibration maximum because jitter differs, and then the timer raises false alerts. Whatever
  happens is reported as measured.

Scoring (shared by all three arms, see evalharness)
  Normal scenario: every alert is a false alert.
  Incident scenario: an alert at or after ground_truth.incident_start_s is a detection (latency =
  alert time minus start). An alert before the start is a false alert. Any alert at or after the start
  counts, even if it is raised on a different vehicle, which is generous to the timers.
  Alert time is the arrival time of the event that completed the dwell (1 Hz simulator ticks).
"""
from __future__ import annotations

import hashlib
import json
import threading

from . import simulator

CALIBRATION_SEEDS = tuple(range(1, 11))
ZONE_TIMER_ROLES = ("blocked_lane",)
GLOBAL_TIMER_ROLES = ("blocked_lane", "spillback", "handover")
ARMS = (("zone_timer", "Zone timer", ZONE_TIMER_ROLES), ("global_timer", "Global timer", GLOBAL_TIMER_ROLES))


def zones_for(site, roles):
    """Zone names (from site.zones) whose role is in `roles`."""
    return sorted(n for n, z in site["zones"].items() if z.get("role") in roles)


def episodes(timed, zones, stationary_kmh):
    """Stationary episodes inside `zones`: [{key, zone, start, end, samples:[(ts, arrival)]}].

    `timed` is the (arrival, event) list from simulator.generate_timed (or any live-ordered stream).
    """
    zones = set(zones)
    open_eps = {}
    done = []
    for arrival, ev in timed:
        if ev.get("type") != "track_update":
            continue
        key = (ev.get("camera_id"), ev["track_id"])
        ts = float(ev["ts"])
        cur = open_eps.get(key)
        still = ev["speed_kmh"] < stationary_kmh and ev.get("zone") in zones
        if cur is not None and (not still or ev["zone"] != cur["zone"] or ts < cur["end"]):
            done.append(open_eps.pop(key))
            cur = None
        if still:
            if cur is None:
                cur = {"key": key, "zone": ev["zone"], "start": ts, "end": ts, "samples": []}
                open_eps[key] = cur
            cur["end"] = ts
            cur["samples"].append((ts, arrival))
    done.extend(open_eps.values())
    return done


def max_dwell(timed, zones, stationary_kmh):
    eps = episodes(timed, zones, stationary_kmh)
    return max((e["end"] - e["start"] for e in eps), default=0.0)


def alerts_from_episodes(eps, limit_s):
    """Alert times (arrival seconds), one per episode whose dwell reaches limit_s."""
    out = []
    for e in eps:
        for ts, arrival in e["samples"]:
            if ts - e["start"] >= limit_s - 1e-9:
                out.append(arrival)
                break
    return sorted(out)


def alerts(timed, zones, stationary_kmh, limit_s):
    """Alert times (arrival seconds), one per episode whose dwell reaches limit_s."""
    return alerts_from_episodes(episodes(timed, zones, stationary_kmh), limit_s)


def calibrate(config, seeds=CALIBRATION_SEEDS):
    """Timer limits from normal-only calibration runs. Never touches an incident scenario."""
    p = config.params
    thr = p["stationary_speed_kmh"]
    margin = float(p.get("baseline_margin_s", 5))
    normal = [sc for sc in config.scenarios
              if sc.get("ground_truth", {}).get("incident") is False and not sc.get("heldout")]
    zones = {name: zones_for(config.site, roles) for name, _, roles in ARMS}
    seen = {name: 0.0 for name in zones}
    per_scenario = {}
    for sc in normal:
        per_scenario[sc["id"]] = {name: 0.0 for name in zones}
        for seed in seeds:
            timed = simulator.generate_timed(sc, seed=seed, jitter=True)
            for name, zs in zones.items():
                d = max_dwell(timed, zs, thr)
                per_scenario[sc["id"]][name] = max(per_scenario[sc["id"]][name], d)
                seen[name] = max(seen[name], d)
    out = {"seeds": list(seeds), "margin_s": margin, "scenarios": [sc["id"] for sc in normal],
           "label": "SYNTHETIC",
           "rule": "T = max observed normal stationary dwell + baseline_margin_s",
           "max_dwell_by_scenario_s": {sid: {k: round(v, 2) for k, v in d.items()}
                                       for sid, d in per_scenario.items()}}
    for name, label, _ in ARMS:
        out[name] = {"label": label, "zones": zones[name], "max_normal_dwell_s": round(seen[name], 2),
                     "T_s": round(seen[name] + margin, 2)}
    return out


_CAL_CACHE = {}
_CAL_LOCK = threading.Lock()


def _cal_key(config, seeds):
    """Everything calibrate() reads, and nothing else: normal regression scenarios, zones, speed threshold,
    margin and seeds. Changing an unrelated threshold keeps the cache entry."""
    p = config.params
    normal = [sc for sc in config.scenarios
              if sc.get("ground_truth", {}).get("incident") is False and not sc.get("heldout")]
    blob = json.dumps([normal, {n: z.get("role") for n, z in config.site["zones"].items()},
                       p["stationary_speed_kmh"], p.get("baseline_margin_s", 5), list(seeds)],
                      sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def calibrate_cached(config, seeds=CALIBRATION_SEEDS):
    """calibrate(), memoised on the inputs it reads (about 0.05 s uncached). Returns a private copy."""
    import copy
    key = _cal_key(config, seeds)
    with _CAL_LOCK:
        hit = _CAL_CACHE.get(key)
    if hit is None:
        hit = calibrate(config, seeds=seeds)
        with _CAL_LOCK:
            if len(_CAL_CACHE) > 32:
                _CAL_CACHE.clear()
            _CAL_CACHE[key] = hit
    return copy.deepcopy(hit)
