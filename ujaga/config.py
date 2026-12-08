"""Load sim/scenarios.json. Everything here is SYNTHETIC / ASSUMPTION data."""
from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join("sim", "scenarios.json")

# Extra engine parameters that scenarios.json does not define. All are
# ASSUMPTIONS. A key of the same name inside scenarios.json "config" overrides.
EXTRA_DEFAULTS = {
    "track_window_s": 0.5,            # tracks older than newest camera frame by more than this are dropped
    "watch_min_dwell_s": 3.0,         # stationary this long in access_zone -> WATCH
    "stop_line_tolerance_m": 4.0,     # "at the stop line" means y >= stop_line_y - this
    "guard_hold_s": 10.0,             # how long the snapshot keeps naming the last guard
    "urgency_dwell_full_factor": 2.0,  # dwell factor reaches 1.0 at factor x obstruction_dwell_s
    "urgency_queue_full_extra": 2,    # queue factor reaches 1.0 at queue_min_vehicles + this
    "diverted_veh_min_per_queued": 1.0,  # diverted demand (veh/min) = this x queued vehicles
    "series_min_gap_s": 0.9,          # telemetry sampling interval
    "series_max_points": 900,
    "telemetry_window_s": 45.0,       # evidence window before the advisory
    # v1.1 addendum. All ASSUMPTIONS; scenarios.json "config" overrides.
    "feed_lost_after_ms": 10000,      # camera input older than this -> feed LOST (stale_after_ms..this = STALE)
    "baseline_margin_s": 5,           # timer limit = max observed normal dwell + this
    "bypass_dwell_s": 30,             # head-of-lane stop this long ...
    "bypass_min_vehicles": 2,         # ... with this many other vehicles passing around it ...
    "bypass_window_s": 30,            # ... within this window raises an advisory via "bypass"
    "bypass_lateral_m": 2.0,          # a pass counts only if it clears the stopped vehicle by this much sideways
    "head_ahead_margin_m": 1.0,       # another stopped vehicle this much closer to the exit means "not head of queue"
}

REQUIRED_CONFIG = (
    "baseline_speed_kmh", "slowdown_ratio", "slowdown_min_s", "stationary_speed_kmh",
    "obstruction_dwell_s", "dropoff_max_dwell_s", "queue_min_vehicles", "stale_after_ms",
    "sensor_conflict_kmh", "diversion_max_utilisation", "crossing_ped_busy",
    "urgency_weights", "urgency_bands",
)


@dataclass
class Config:
    site: dict
    config: dict
    scenarios: list
    eval: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    @property
    def params(self):
        p = dict(EXTRA_DEFAULTS)
        p.update(self.config)
        return p

    def scenario(self, scenario_id):
        for s in self.scenarios:
            if s["id"] == scenario_id:
                return s
        return None


def _resolve(path):
    if os.path.isabs(path) or os.path.exists(path):
        return path
    alt = os.path.join(REPO_ROOT, path)
    return alt if os.path.exists(alt) else path


def load(path=DEFAULT_PATH):
    with open(_resolve(path), "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    for key in ("site", "config", "scenarios"):
        if key not in raw:
            raise ValueError("scenarios.json missing '%s'" % key)
    missing = [k for k in REQUIRED_CONFIG if k not in raw["config"]]
    if missing:
        raise ValueError("scenarios.json config missing: %s" % ", ".join(missing))
    return Config(site=raw["site"], config=raw["config"], scenarios=raw["scenarios"],
                  eval=raw.get("eval", {}), raw=copy.deepcopy(raw))
