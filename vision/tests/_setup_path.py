"""Import first in every test module: puts vision/ on sys.path (discover uses vision/tests as top level)."""
import os
import sys

VISION_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(VISION_DIR)
SCENARIOS = os.path.join(REPO_DIR, "sim", "scenarios.json")
SAMPLE_CALIB = os.path.join(VISION_DIR, "sample_calib.json")
if VISION_DIR not in sys.path:
    sys.path.insert(0, VISION_DIR)
