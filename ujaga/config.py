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
    "silent_stop_dwell_s": 40,        # head-of-lane stop this long with NO hazard lights is a blockage; hazard-lit keeps 60 s
}

REQUIRED_CONFIG = (
    "baseline_speed_kmh", "slowdown_ratio", "slowdown_min_s", "stationary_speed_kmh",
    "obstruction_dwell_s", "dropoff_max_dwell_s", "queue_min_vehicles", "stale_after_ms",
    "sensor_conflict_kmh", "diversion_max_utilisation", "crossing_ped_busy",
    "urgency_weights", "urgency_bands",
)


DEFAULT_SITE_ID = "site-demo-01"
DEFAULT_SITE_SHORT = "Hospital A"
DEFAULT_SITE_KIND = "emergency_approach"
ROUTES_FILE = "routes.json"
# Fields every scenario needs (the ones sim/scenarios.json scenarios all carry and the engine, harness and server read).
REQUIRED_SCENARIO_FIELDS = ("id", "title", "duration_s", "approach_speed_kmh", "queue_len", "ground_truth", "expect")


@dataclass
class Config:
    """`site` and `scenarios` are the ACTIVE site's. For the default Config that is site 1, so existing callers
    are unchanged. `sites` holds every route's metadata and `all_scenarios` every scenario (v1.4)."""
    site: dict
    config: dict
    scenarios: list
    eval: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)
    sites: dict = field(default_factory=dict)          # site_id -> {id, name, short, kind, site, layout}
    all_scenarios: list = field(default_factory=list)  # site 1 first, then routes in file order

    def __post_init__(self):
        if not self.sites:
            sid = self.site.get("id", DEFAULT_SITE_ID)
            self.sites = {sid: {"id": sid, "name": self.site.get("name"), "short": DEFAULT_SITE_SHORT,
                                "kind": DEFAULT_SITE_KIND, "site": self.site, "layout": {}}}
        if not self.all_scenarios:
            self.all_scenarios = list(self.scenarios)

    @property
    def params(self):
        p = dict(EXTRA_DEFAULTS)
        p.update(self.config)
        return p

    @property
    def site_id(self):
        return self.site.get("id", DEFAULT_SITE_ID)

    def scenario(self, scenario_id):
        """Any site's scenario by id, or None."""
        for s in self.scenarios:
            if s["id"] == scenario_id:
                return s
        for s in self.all_scenarios:
            if s["id"] == scenario_id:
                return s
        return None

    @staticmethod
    def site_of(scenario):
        """Site id a scenario belongs to."""
        return scenario.get("site_id") or DEFAULT_SITE_ID

    def for_site(self, site_id):
        """A Config whose `site` and `scenarios` belong to `site_id`; `config` (thresholds) is shared."""
        meta = self.sites.get(site_id)
        if meta is None:
            raise ValueError("unknown site %r; known: %s" % (site_id, ", ".join(self.sites)))
        if meta["site"] is self.site:
            return self
        return Config(site=meta["site"], config=self.config,
                      scenarios=[s for s in self.all_scenarios if self.site_of(s) == site_id],
                      eval=self.eval, raw=self.raw, sites=self.sites, all_scenarios=self.all_scenarios)

    def meta(self, site_id=None):
        return self.sites[site_id or self.site_id]


def _resolve(path):
    if os.path.isabs(path) or os.path.exists(path):
        return path
    alt = os.path.join(REPO_ROOT, path)
    return alt if os.path.exists(alt) else path


def _rect(poly):
    """(x0, y0, x1, y1) of an axis-aligned rectangle given as 4 distinct corner points, else None."""
    if not isinstance(poly, list) or len(poly) != 4:
        return None
    try:
        pts = {(float(p[0]), float(p[1])) for p in poly}
    except (TypeError, ValueError, IndexError):
        return None
    xs = sorted({p[0] for p in pts})
    ys = sorted({p[1] for p in pts})
    if len(pts) != 4 or len(xs) != 2 or len(ys) != 2:
        return None
    return xs[0], ys[0], xs[1], ys[1]


def _validate_route(route, seen):
    """Raise ValueError on a malformed route. Checks structure only; no value is changed."""
    from . import router
    where = "route %r" % (route.get("id"),)
    for key in ("id", "name", "short", "kind", "site", "layout", "scenarios"):
        if key not in route:
            raise ValueError("%s is missing '%s'" % (where, key))
    rid = route["id"]
    if not isinstance(rid, str) or not rid:
        raise ValueError("route id must be a non-empty string")
    if rid in seen["sites"]:
        raise ValueError("duplicate site id %r" % rid)
    seen["sites"].add(rid)
    site = route["site"]
    if site.get("id") != rid:
        raise ValueError("%s: site.id must equal the route id" % where)
    zones = site.get("zones") or {}
    for need in ("queue_zone", "access_zone"):
        if need not in zones:
            raise ValueError("%s: site.zones needs %s" % (where, need))
    rects = {}
    for name, z in zones.items():
        r = _rect(z.get("polygon"))
        if r is None:
            raise ValueError("%s: zone %s polygon must be an axis-aligned rectangle of 4 points" % (where, name))
        rects[name] = r
    names = sorted(rects)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ra, rb = rects[a], rects[b]
            if min(ra[2], rb[2]) - max(ra[0], rb[0]) > 1e-9 and min(ra[3], rb[3]) - max(ra[1], rb[1]) > 1e-9:
                raise ValueError("%s: zones %s and %s overlap" % (where, a, b))
    if "stop_line_y" not in site:
        raise ValueError("%s: site.stop_line_y is required" % where)
    graph = site.get("road_graph") or {}
    nodes = graph.get("nodes") or {}
    edges = graph.get("edges") or []
    main = next((e for e in edges if e.get("id") == "main"), None)
    if main is None:
        raise ValueError("%s: road_graph needs a 'main' edge from the monitored entry node" % where)
    for e in edges:
        for end in ("from", "to"):
            if e.get(end) not in nodes:
                raise ValueError("%s: edge %s %s node %r is not in road_graph.nodes"
                                 % (where, e.get("id"), end, e.get(end)))
    froms = {e["from"] for e in edges}
    others = [e for e in edges if e["id"] != "main"]
    if not any((f := router.dijkstra(others, main["from"], n)) and len(f[1]) >= 2
               for n in nodes if n not in froms):
        raise ValueError("%s: road_graph needs an alternative path of at least 2 edges around 'main'" % where)
    if not isinstance(route["layout"], dict):
        raise ValueError("%s: layout must be an object" % where)
    if not isinstance(route["scenarios"], list) or not route["scenarios"]:
        raise ValueError("%s: needs at least one scenario" % where)
    for sc in route["scenarios"]:
        for f in REQUIRED_SCENARIO_FIELDS:
            if f not in sc:
                raise ValueError("%s: scenario %r is missing '%s'" % (where, sc.get("id"), f))
        if sc["id"] in seen["scenarios"]:
            raise ValueError("duplicate scenario id %r" % sc["id"])
        seen["scenarios"].add(sc["id"])


def load(path=DEFAULT_PATH):
    resolved = _resolve(path)
    with open(resolved, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    for key in ("site", "config", "scenarios"):
        if key not in raw:
            raise ValueError("scenarios.json missing '%s'" % key)
    missing = [k for k in REQUIRED_CONFIG if k not in raw["config"]]
    if missing:
        raise ValueError("scenarios.json config missing: %s" % ", ".join(missing))
    raw_copy = copy.deepcopy(raw)
    site_id = raw["site"].get("id", DEFAULT_SITE_ID)
    for sc in raw["scenarios"]:
        sc["site_id"] = site_id            # site 1 scenarios carry no `layout`: the simulator constants apply
    sites = {site_id: {"id": site_id, "name": raw["site"].get("name"), "short": DEFAULT_SITE_SHORT,
                       "kind": DEFAULT_SITE_KIND, "site": raw["site"], "layout": {}}}
    all_scenarios = list(raw["scenarios"])
    routes_path = os.path.join(os.path.dirname(os.path.abspath(resolved)), ROUTES_FILE)
    if os.path.exists(routes_path):
        with open(routes_path, "r", encoding="utf-8") as fh:
            routes = json.load(fh)
        seen = {"sites": {site_id}, "scenarios": set()}
        for sc in raw["scenarios"]:
            if sc["id"] in seen["scenarios"]:
                raise ValueError("duplicate scenario id %r" % sc["id"])
            seen["scenarios"].add(sc["id"])
        for route in routes.get("routes", []):
            _validate_route(route, seen)
            layout = dict(route["layout"])
            layout.setdefault("site_id", route["id"])
            for sc in route["scenarios"]:
                sc["site_id"] = route["id"]
                sc["layout"] = copy.deepcopy(layout)
                all_scenarios.append(sc)
            sites[route["id"]] = {"id": route["id"], "name": route["name"], "short": route["short"],
                                  "kind": route["kind"], "site": route["site"], "layout": layout}
    return Config(site=raw["site"], config=raw["config"], scenarios=raw["scenarios"],
                  eval=raw.get("eval", {}), raw=raw_copy, sites=sites, all_scenarios=all_scenarios)
