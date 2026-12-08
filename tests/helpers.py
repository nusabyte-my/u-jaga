import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ujaga import config as config_mod  # noqa: E402
from ujaga import evalharness, simulator  # noqa: E402
from ujaga.engine import Engine  # noqa: E402

_CFG = None


def cfg():
    global _CFG
    if _CFG is None:
        _CFG = config_mod.load(os.path.join(ROOT, "sim", "scenarios.json"))
    return _CFG


def regression_scenarios():
    """S1 to S9: the scripted regression set. Held-out scenarios (heldout: true) are excluded."""
    return [s for s in cfg().scenarios if not s.get("heldout")]


def replay(scenario_id, seed=1, jitter=False, until=None, engine=None):
    c = cfg()
    sc = c.scenario(scenario_id)
    eng = engine or Engine(c)
    eng.set_scenario({"id": sc["id"], "title": sc["title"], "duration_s": sc["duration_s"], "speed": 1.0},
                     sc.get("ground_truth", {}).get("incident_start_s"))
    for batch in evalharness._group(simulator.generate_timed(sc, seed=seed, jitter=jitter)):
        if until is not None and batch[0]["ts"] > until:
            break
        eng.ingest_batch(batch)
    return eng


def track(ts, tid, x, y, speed, cam="cam-1", zone=None, **kw):
    ev = {"type": "track_update", "camera_id": cam, "ts": ts, "track_id": tid, "x": x, "y": y,
          "speed_kmh": speed, "source": "sim"}
    if zone:
        ev["zone"] = zone
    ev.update(kw)
    return ev
