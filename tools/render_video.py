#!/usr/bin/env python3
"""Render SYNTHETIC fixed-camera traffic video from the U-Jaga! simulator. Not real footage.

    python3 tools/render_video.py --scenario S2_stalled_vehicle --seed 1 --out footage/synthetic/S2.mp4
    python3 tools/render_video.py --all                 # S1..S9 into footage/synthetic/ (parallel)
    python3 tools/render_video.py --scenario R3_stalled_vehicle   # any v1.4 route scenario (sim/routes.json)
    python3 tools/render_video.py --all-routes          # every route scenario, footage/synthetic/<scenario id>.mp4

Everything is drawn from the simulator's own tracks (`ujaga.simulator.generate_timed`), with PIL and numpy,
and piped to ffmpeg (libx264 crf 23, yuv420p). It writes next to the clip:
    <out>.truth.json     scenario, seed, jitter, TRUE stall start (simulator run_meta), signal phases, expectation
    <out>.calib.json     {image_points, site_points} for vision/run_video.py --calib, from the SAME camera model
    <out>.vehicles.json  the vehicles actually drawn (site metres, every 0.5 s), used by tools/video_eval.py

CAMERA (all numbers are in this file and are copied into truth.json):
    position   x=43.0 m (centre of the approach lane), y=129.0 m (behind the end of the queue zone), z=30.0 m high
    looks      toward -y (the junction), pitched 30 degrees below the horizon, no roll
    lens       pinhole, focal length 740 px for a 960 px wide frame (about 65 degrees horizontal), no distortion
    handedness image-right is +x. A physical camera behind the traffic would see +x on its LEFT; we mirror so the
               four calibration points are the exact (near-left, near-right, far-right, far-left) -> site points the
               upload flow builds for `away_from_camera` (docs/CONTRACT_v1.2_video_upload.md): lane width 10 m
               (x 38..48), length 56 m (y 44..100).
    ground     site metres -> pixels is the plane homography of this camera (z = 0); `camera_homography` below.

HONEST SCOPE. The picture is procedural. Vehicles are boxes with a cabin, wheels, lights and a shadow; the road is
noise-textured asphalt with paint. The simulator's 1 Hz tracks are not a physical traffic model (queue vehicles
change place when the queue length changes), so this renderer adds, and writes into truth.json:
  * moving queue vehicles are mirrored to drive toward the junction (-y) instead of the simulator's +y,
  * a moving vehicle is continued beyond its last sample to the junction and back before its first sample to the
    bottom of the frame (enter and leave the picture instead of vanishing),
  * a vehicle that stops arrives from the bottom edge and brakes; one that leaves accelerates away,
  * overlapping vehicles in one lane are pushed apart at most about 2.5 m, slowly,
  * for S5 the camera-freeze is not representable in video: the clip shows normal flow after the freeze time.

ROUTES (v1.4). The numbers above are site 1 (Hospital A). For a scenario of another site the camera and the picture
are derived from that site's own polygons and its route `layout` (`site_geometry` below): the camera stands on the lane
centre 29 m behind the far end of the queue zone, 30 m up, same pitch and lens; the calibration rectangle is the queue
zone's x range over access_zone.y0 .. queue_zone.y1; the road, kerbs, bay, zebra, signal pole, cross street and the
surrounding blocks are placed from the zone rectangles. Site 1 resolves to exactly the numbers above (its pixels do not change).
These layouts are representative demo layouts, not real places.
Do not read anything off these clips as accuracy on real roads.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ujaga import config as config_mod  # noqa: E402
from ujaga import simulator  # noqa: E402

RENDERER_VERSION = "1"
DEFAULT_SIZE = (960, 540)
DEFAULT_FPS = 15.0
OUT_DIR = os.path.join(ROOT, "footage", "synthetic")
LABEL = "SYNTHETIC video (procedural render), classical blob detector, not YOLO, not real footage"

CAM_POS = (43.0, 129.0, 30.0)
CAM_PITCH_DEG = 30.0
CAM_FOCAL_PX_960 = 740.0
LANE_X0, LANE_X1 = 38.0, 48.0
Y_NEAR_EDGE_TRAFFIC, Y_FAR_EDGE_TRAFFIC = 44.0, 100.0     # away_from_camera rectangle, L = 56 m
ENTER_Y, EXIT_Y = 112.0, 6.0                               # where continued vehicles enter and leave the picture
CRUISE_MS = 8.6                                            # 31 km/h
BRAKE_MS2 = 2.0
ACCEL_MS2 = 2.0
HAZARD_HZ = 1.5

DEFAULT_SITE_ID = "site-demo-01"
CAM_BACK_M = 29.0          # camera distance behind queue_zone's far edge
CAM_HEIGHT_M = 30.0
SCENARIOS_PATH = os.path.join(ROOT, "sim", "scenarios.json")

# ----------------------------------------------------------------------------- site geometry


def _rect(poly):
    xs = [float(p[0]) for p in poly]
    ys = [float(p[1]) for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def site_geometry(site, layout=None):
    """Everything the picture needs, as plain numbers in site metres, from a site's zone rectangles.

    Rounded to 3 decimals so that site 1 resolves to the exact literals the first renderer used (38, 48, 37.7, 49.3 ...).
    `layout` is the route layout (only crossing_zone_name is read here). `hz` / `cz` are None when the site has no
    handover_zone / crossing zone; the picture then has no bay / no zebra."""
    layout = layout or {}
    zones = site["zones"]
    q = _rect(zones["queue_zone"]["polygon"])
    a = _rect(zones["access_zone"]["polygon"])
    hz = _rect(zones["handover_zone"]["polygon"]) if "handover_zone" in zones else None
    cz_name = layout.get("crossing_zone_name", "crossing_zone")
    cz = _rect(zones[cz_name]["polygon"]) if cz_name in zones else None
    jb = _rect(zones["junction_box"]["polygon"]) if "junction_box" in zones else None
    stop = float(site["stop_line_y"])
    r3 = lambda v: round(float(v), 3)
    cx = (q[0] + q[2]) / 2.0
    y_far = q[3]
    g = {
        "lane_x0": r3(q[0]), "lane_x1": r3(q[2]), "cx": r3(cx),
        "road_x0": r3(q[0] - 1.0), "road_x1": r3(q[2] + 1.0),
        "stop": r3(stop), "y_near": r3(a[1]), "y_far": r3(y_far),
        "mirror_sum": r3(stop + y_far),
        "enter_y": r3(y_far + 12.0),
        "exit_y": r3((jb[1] if jb else a[1] - 40.0) - 4.0),
        "cam": [r3(cx), r3(y_far + CAM_BACK_M), CAM_HEIGHT_M],
        "main_y1": r3(y_far + CAM_BACK_M + 11.0),
        "cross_y0": r3((jb[1] if jb else a[1] - 40.0) + 3.0),
        "cross_y1": r3((jb[3] if jb else a[1] - 10.0) - 3.0),
        "gt_y_max": r3(y_far + 8.0),
        "hz": [r3(v) for v in hz] if hz else None,
        "cz": [r3(v) for v in cz] if cz else None,
    }
    g["shadow_y"] = [r3(g["exit_y"] - 11.0), r3(g["enter_y"] + 8.0)]
    if hz:
        g["layby_x1"] = r3(hz[2] + 1.0)
        g["layby_y"] = [r3(hz[1] - 2.0), r3(hz[3] + 2.0)]
    else:
        g["layby_x1"] = g["road_x1"]
        g["layby_y"] = None
    g["roi_x"] = [r3(q[0] - 2.0), r3(max(q[2] + 8.0, (hz[2] + 1.0) if hz else 0.0))]
    g["roi_y"] = [r3(a[1]), r3(y_far)]
    g["ped_y"] = [r3(cz[1] + 0.8), r3(cz[3] - 0.8)] if cz else None
    g["ped_x"] = [r3(q[0] - 1.1), r3(q[2] + 1.1)]
    return g


def default_geometry():
    """Site 1's geometry, from sim/scenarios.json."""
    cfg = config_mod.load(SCENARIOS_PATH)
    return site_geometry(cfg.site, {})


def geometry_for(scenario, cfg=None):
    """(site_id, geometry) for any scenario; site 1 scenarios carry no layout."""
    cfg = cfg or config_mod.load(SCENARIOS_PATH)
    sid = cfg.site_of(scenario)
    meta = cfg.sites[sid]
    return sid, site_geometry(meta["site"], scenario.get("layout") or meta.get("layout") or {})


# ----------------------------------------------------------------------------- camera


class Camera:
    def __init__(self, width, height, pos=CAM_POS, pitch_deg=CAM_PITCH_DEG, calib=None):
        self.w, self.h = width, height
        # (x0, x1, y_near, y_far) of the calibration rectangle; site 1 numbers by default
        self.calib = tuple(calib) if calib is not None else (LANE_X0, LANE_X1, Y_NEAR_EDGE_TRAFFIC, Y_FAR_EDGE_TRAFFIC)
        self.f = CAM_FOCAL_PX_960 * width / 960.0
        self.cx, self.cy = width / 2.0, height / 2.0
        self.pos = np.array(pos, dtype=np.float64)
        th = math.radians(pitch_deg)
        self.fwd = np.array([0.0, -math.cos(th), -math.sin(th)])
        self.right = np.array([1.0, 0.0, 0.0])
        self.up = np.array([0.0, -math.sin(th), math.cos(th)])

    def project(self, pts):
        """(N,3) world metres -> (N,3) of u, v, depth."""
        d = np.asarray(pts, dtype=np.float64) - self.pos
        zc = d @ self.fwd
        zc = np.where(np.abs(zc) < 1e-6, 1e-6, zc)
        u = self.cx + self.f * (d @ self.right) / zc
        v = self.cy - self.f * (d @ self.up) / zc
        return np.stack([u, v, zc], axis=-1)

    def project_one(self, x, y, z=0.0):
        r = self.project(np.array([[x, y, z]]))[0]
        return float(r[0]), float(r[1]), float(r[2])

    def ground(self, u, v):
        """Pixel arrays -> ground (x, y) arrays (z = 0)."""
        ray = (self.fwd[None, None, :] + ((u - self.cx) / self.f)[..., None] * self.right[None, None, :]
               - ((v - self.cy) / self.f)[..., None] * self.up[None, None, :])
        t = -self.pos[2] / ray[..., 2]
        return self.pos[0] + t * ray[..., 0], self.pos[1] + t * ray[..., 1]

    def calibration_points(self):
        x0, x1, y_near, y_far = self.calib
        site = [[x0, y_far], [x1, y_far], [x1, y_near], [x0, y_near]]
        img = []
        for x, y in site:
            u, v, _ = self.project_one(x, y)
            img.append([round(u, 2), round(v, 2)])
        return img, site


def camera_for(width, height, g):
    """The camera of a site: on the lane centre behind the queue, same lens and pitch as site 1."""
    return Camera(width, height, pos=tuple(g["cam"]), calib=(g["lane_x0"], g["lane_x1"], g["y_near"], g["y_far"]))


# ----------------------------------------------------------------------------- background


def _value_noise(table, X, Y, scale):
    x = X / scale
    y = Y / scale
    xi = np.floor(x).astype(np.int64)
    yi = np.floor(y).astype(np.int64)
    fx = (x - xi).astype(np.float32)
    fy = (y - yi).astype(np.float32)
    fx = fx * fx * (3 - 2 * fx)
    fy = fy * fy * (3 - 2 * fy)
    n = table.shape[0]
    x0, x1 = xi % n, (xi + 1) % n
    y0, y1 = yi % n, (yi + 1) % n
    a = table[y0, x0] * (1 - fx) + table[y0, x1] * fx
    b = table[y1, x0] * (1 - fx) + table[y1, x1] * fx
    return a * (1 - fy) + b * fy


def _paint(img, mask, color, alpha=1.0):
    if alpha >= 1.0:
        img[mask] = color
    else:
        img[mask] = img[mask] * (1 - alpha) + np.array(color, dtype=np.float32) * alpha


BUILDINGS = [  # x0, x1, y0, y1, height, wall colour, roof colour
    (2, 27, 42, 74, 14, (196, 178, 150), (140, 138, 134)),
    (3, 28, 78, 112, 10, (178, 170, 160), (150, 146, 140)),
    (3, 27, -12, 11, 18, (170, 160, 150), (138, 134, 130)),
    (-30, 26, 8, 12, 5, (150, 150, 146), (120, 120, 118)),
    (62, 90, 28, 58, 19, (186, 176, 168), (146, 142, 138)),
    (64, 88, 64, 100, 11, (206, 196, 178), (160, 150, 140)),
    (60, 94, -14, 11, 15, (160, 166, 172), (130, 134, 140)),
    (-40, 22, -60, -20, 24, (176, 170, 164), (140, 138, 134)),
    (58, 120, -64, -22, 30, (168, 164, 160), (136, 134, 130)),
]
TREES = [(34.2, y) for y in (47, 58, 70, 83, 96)] + [(58.0, y) for y in (66, 80, 94)]
LAMPS = [(36.2, 64.0), (36.2, 90.0), (49.8, 74.0)]


def scene_objects(g):
    """(buildings, trees, lamps) of a site. The lists above are site 1's; another site gets them moved with its lane and
    stop line (and pushed out by a wider road or a bay) so the surroundings stay beside the road. Site 1 is returned as is."""
    def mv(v, d):
        return v if d == 0 else round(v + d, 3)

    dx = g["cx"] - 43.0
    wide = (g["road_x1"] - g["road_x0"]) / 2.0 - 6.0
    dy = g["stop"] - 56.0
    dy_south = g["cross_y0"] - 13.0
    dxw = dx - wide
    dxe = dx + wide
    if g["hz"]:
        dxe = max(dxe, (g["layby_x1"] + 6.0) - 62.0)
    blds = []
    for b in BUILDINGS:
        east = (b[0] + b[1]) / 2.0 >= 43.0
        d = dxe if east else dxw
        dyb = dy_south if b[3] < 15 else dy
        blds.append((mv(b[0], d), mv(b[1], d), mv(b[2], dyb), mv(b[3], dyb), b[4], b[5], b[6]))
    tw = round(g["road_x0"] - 2.8, 3)
    te = round(max(g["road_x1"] + 9.0, g["layby_x1"] + 2.0), 3)
    trees = [(tw, mv(float(y), dy)) if x < 43.0 else (te, mv(float(y), dy)) for x, y in TREES]
    lw, le = round(g["road_x0"] - 0.8, 3), round(g["road_x1"] + 0.8, 3)
    lamps = [(lw if x < 43.0 else le, mv(y, dy)) for x, y in LAMPS]
    if g["stop"] == 56.0 and g["cx"] == 43.0 and g["road_x0"] == 37.0 and g["road_x1"] == 49.0:
        return BUILDINGS, TREES, LAMPS
    return blds, trees, lamps


def build_background(cam, rng_seed=7, ss=2, g=None):
    """Static scene as an (H, W, 3) uint8 array: ground shaded per pixel from site metres, then 3D objects.
    `g` is `site_geometry(...)`; default is site 1."""
    g = g or default_geometry()
    W, H = cam.w * ss, cam.h * ss
    rng = np.random.default_rng(rng_seed)
    big = Camera(W, H, pos=tuple(cam.pos))
    big.f = cam.f * ss
    big.cx, big.cy = W / 2.0, H / 2.0
    uu, vv = np.meshgrid(np.arange(W, dtype=np.float64) + 0.5, np.arange(H, dtype=np.float64) + 0.5)
    X, Y = big.ground(uu, vv)
    X = X.astype(np.float32)
    Y = Y.astype(np.float32)
    tbl = rng.random((256, 256)).astype(np.float32)
    n_lo = _value_noise(tbl, X + 11.0, Y + 5.0, 9.0) - 0.5
    n_mid = _value_noise(tbl, X + 3.0, Y + 31.0, 1.7) - 0.5
    n_hi = _value_noise(tbl, X * 7.0, Y * 7.0, 1.0) - 0.5          # fine grain
    img = np.zeros((H, W, 3), dtype=np.float32)

    # terrain: grass beyond the pavements
    grass = np.array([84, 106, 70], dtype=np.float32)
    img[:] = grass + (n_lo * 36)[..., None] + (n_mid * 18)[..., None] * np.array([0.8, 1.0, 0.6], dtype=np.float32)

    # pavements
    rx0, rx1, cxm0 = g["road_x0"], g["road_x1"], g["cx"]
    stop = g["stop"]
    cy0, cy1 = g["cross_y0"], g["cross_y1"]
    hz, cz = g["hz"], g["cz"]
    side = ((X > rx0 - 7.5) & (X < rx0)) | ((X > rx1) & (X < rx1 + 14.0))
    if cz:
        side = side | ((Y > cz[1] - 2.0) & (Y < cz[1] + 2.0) & (X > cxm0 - 23.0) & (X < cxm0 + 27.0))
    conc = np.array([176, 172, 164], dtype=np.float32)
    _paint(img, side, conc)
    img[side] += ((n_mid[side] * 14) + (n_hi[side] * 8))[:, None]
    joints = side & (((X % 1.8) < 0.05) | ((Y % 1.8) < 0.05))
    img[joints] *= 0.82

    # asphalt
    main = (X >= rx0) & (X <= rx1) & (Y < g["main_y1"])
    cross = (Y >= cy0) & (Y <= cy1) & (X > cxm0 - 83.0) & (X < cxm0 + 97.0)
    if hz:
        layby = (X >= rx1) & (X <= g["layby_x1"]) & (Y >= g["layby_y"][0]) & (Y <= g["layby_y"][1])
        road = main | layby | cross
    else:
        road = main | cross
    base = 86.0 + n_lo * 20 + n_mid * 13 + n_hi * 9
    asph = np.stack([base, base, base * 1.02 + 1.0], axis=-1)
    img[road] = asph[road]
    # patches (repairs) and tyre tracks
    for _ in range(9):
        px, py = rng.uniform(g["lane_x0"], g["lane_x1"]), rng.uniform(g["cross_y0"] + 3.0, g["y_far"] + 10.0)
        sx, sy = rng.uniform(0.8, 2.4), rng.uniform(1.2, 3.8)
        m = road & (np.abs(X - px) < sx) & (np.abs(Y - py) < sy)
        img[m] *= rng.uniform(0.88, 1.10)
    for tx in (cxm0 - 1.1, cxm0 + 1.1):
        m = main & (np.abs(X - tx) < 0.55) & (Y > cy0)
        img[m] *= 0.93
    # kerbs
    kerb_w = (X >= rx0 - 0.3) & (X < rx0) & (Y > cy1)
    if hz:
        ly0, ly1 = hz[1] - 3.0, hz[3] + 3.0
        lx1 = g["layby_x1"]
        kerb_e = (X > rx1) & (X <= rx1 + 0.3) & (Y > cy1) & ~((Y >= ly0) & (Y <= ly1))
        kerb_l = (X > lx1) & (X <= lx1 + 0.3) & (Y >= ly0) & (Y <= ly1)
        kerb_t = (Y >= ly1 - 0.3) & (Y < ly1) & (X > rx1) & (X < lx1 + 0.3)
        kerb_b = (Y > ly0) & (Y <= ly0 + 0.3) & (X > rx1) & (X < lx1 + 0.3)
        kerbs = kerb_w | kerb_e | kerb_l | kerb_t | kerb_b
    else:
        kerb_e = (X > rx1) & (X <= rx1 + 0.3) & (Y > cy1)
        kerbs = kerb_w | kerb_e
    _paint(img, kerbs, (206, 204, 198))

    paint_wear = 0.78 + 0.22 * (n_mid + n_hi + 1.0)
    white = np.array([232, 232, 226], dtype=np.float32)

    def line(mask, color=white):
        m = mask & road
        img[m] = img[m] * (1 - 0.92 * paint_wear[m][:, None]) + color * (0.92 * paint_wear[m][:, None])

    # edge lines and stop line
    y_near = g["y_near"]
    line((np.abs(X - (rx0 + 0.7)) < 0.08) & (Y > stop + 3.0) | ((np.abs(X - (rx0 + 0.7)) < 0.08) & (Y > y_near) & (Y < stop)))
    if hz:
        line((np.abs(X - (rx1 - 0.7)) < 0.08) & ((Y > hz[3] + 3.0) | ((Y > y_near) & (Y < hz[1]))))
    else:
        line((np.abs(X - (rx1 - 0.7)) < 0.08) & (Y > y_near))
    line((np.abs(Y - stop) < 0.2) & (X > rx0 + 0.7) & (X < rx1 - 0.7))
    if cz:
        # zebra crossing (stripes run along the traffic direction)
        zx0, zx1 = rx0 + 0.4, rx1 - 0.2
        zebra = (Y >= cz[1]) & (Y <= cz[3]) & (X > zx0) & (X < zx1) & (((X - zx0) % 1.0) < 0.52)
        line(zebra)
        line((np.abs(Y - (cz[3] + 0.6)) < 0.1) & (X > zx0) & (X < zx1))
        line((np.abs(Y - (cz[1] - 0.6)) < 0.1) & (X > zx0) & (X < zx1))
    if hz:
        # handover bay H: blue tint, white outline and an H
        bx0, bx1 = hz[0] + 0.5, hz[2] + 0.5
        bay = (X >= bx0) & (X <= bx1) & (Y >= hz[1]) & (Y <= hz[3])
        img[bay & road] = img[bay & road] * 0.62 + np.array([60, 110, 175], dtype=np.float32) * 0.38
        outline = bay & ~((X >= bx0 + 0.15) & (X <= bx1 - 0.15) & (Y >= hz[1] + 0.15) & (Y <= hz[3] - 0.15))
        line(outline)
        hcx, hcy = (bx0 + bx1) / 2.0, (hz[1] + hz[3]) / 2.0
        hbar = ((np.abs(X - (hcx - 1.3)) < 0.17) | (np.abs(X - (hcx + 1.3)) < 0.17)) & (Y >= hcy - 2.0) & (Y <= hcy + 2.0)
        hbar |= (np.abs(Y - hcy) < 0.17) & (X >= hcx - 1.3) & (X <= hcx + 1.3)
        line(hbar & bay)
    # junction paint: cross street edge lines and dashed centre line, south exit centre line
    line((np.abs(Y - (cy0 + 0.4)) < 0.08) & ~main | ((np.abs(Y - (cy1 - 0.4)) < 0.08) & ~main))
    line((np.abs(Y - (cy0 + cy1) / 2.0) < 0.08) & (X % 6.0 < 3.0) & ~main)
    line((np.abs(X - cxm0) < 0.08) & (Y < cy0) & (Y % 6.0 < 3.0))

    # shade: soft ambient occlusion beside kerbs
    for kx in (rx0 - 0.3, rx1 + 0.3):
        edge = np.abs(X - kx) < 0.5
        img[edge & road] *= 0.95

    # downsample ground to final resolution, then draw 3D objects at 1x
    ground = img.reshape(cam.h, ss, cam.w, ss, 3).mean(axis=(1, 3))
    pil = Image.fromarray(np.clip(ground, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(pil)

    def poly(pts3, fill, outline=None):
        p = cam.project(np.array(pts3, dtype=np.float64))
        if np.any(p[:, 2] <= 1.0):
            return
        d.polygon([(float(a), float(b)) for a, b, _ in p], fill=fill, outline=outline)

    cam_pos = (float(cam.pos[0]), float(cam.pos[1]), float(cam.pos[2]))
    blds, trees, lamps = scene_objects(g)
    objs = []
    for b in blds:
        cxm, cym = (b[0] + b[1]) / 2, (b[2] + b[3]) / 2
        objs.append((math.hypot(cxm - cam_pos[0], cym - cam_pos[1]), "b", b))
    for tx, ty in trees:
        objs.append((math.hypot(tx - cam_pos[0], ty - cam_pos[1]), "t", (tx, ty)))
    for lx, ly in lamps:
        objs.append((math.hypot(lx - cam_pos[0], ly - cam_pos[1]), "l", (lx, ly)))
    objs.sort(key=lambda o: -o[0])
    trng = random.Random(rng_seed)
    for _, kind, o in objs:
        if kind == "b":
            x0, x1, y0, y1, h, wall, roof = o
            shade = lambda c, k: tuple(int(min(255, v * k)) for v in c)
            faces = []
            if cam_pos[0] > x1:       # east face visible
                faces.append(([(x1, y0, 0), (x1, y1, 0), (x1, y1, h), (x1, y0, h)], shade(wall, 0.82), "x"))
            if cam_pos[0] < x0:       # west face visible
                faces.append(([(x0, y0, 0), (x0, y1, 0), (x0, y1, h), (x0, y0, h)], shade(wall, 0.72), "x"))
            if cam_pos[1] > y1:       # north face (toward camera)
                faces.append(([(x0, y1, 0), (x1, y1, 0), (x1, y1, h), (x0, y1, h)], shade(wall, 1.0), "y"))
            for pts, col, axis in faces:
                poly(pts, col)
                # windows
                if axis == "y":
                    nx = int((x1 - x0) // 3)
                    for ix in range(nx):
                        for iz in range(int(h // 3.2)):
                            wx0 = x0 + 1.0 + ix * 3.0
                            wz0 = 1.2 + iz * 3.2
                            if wx0 + 1.6 < x1:
                                poly([(wx0, y1, wz0), (wx0 + 1.6, y1, wz0), (wx0 + 1.6, y1, wz0 + 1.7), (wx0, y1, wz0 + 1.7)],
                                     (64 + trng.randint(0, 30), 80 + trng.randint(0, 30), 100 + trng.randint(0, 30)))
                else:
                    xx = x1 if cam_pos[0] > x1 else x0
                    ny = int((y1 - y0) // 3)
                    for iy in range(ny):
                        for iz in range(int(h // 3.2)):
                            wy0 = y0 + 1.0 + iy * 3.0
                            wz0 = 1.2 + iz * 3.2
                            if wy0 + 1.6 < y1:
                                poly([(xx, wy0, wz0), (xx, wy0 + 1.6, wz0), (xx, wy0 + 1.6, wz0 + 1.7), (xx, wy0, wz0 + 1.7)],
                                     (60 + trng.randint(0, 24), 74 + trng.randint(0, 24), 92 + trng.randint(0, 24)))
            poly([(x0, y0, h), (x1, y0, h), (x1, y1, h), (x0, y1, h)], roof)
        elif kind == "t":
            tx, ty = o
            poly([(tx - 0.12, ty, 0), (tx + 0.12, ty, 0), (tx + 0.12, ty, 3.6), (tx - 0.12, ty, 3.6)], (80, 62, 44))
            for k in range(3):
                ang = trng.uniform(0, math.tau)
                ox, oy = 0.6 * math.cos(ang), 0.6 * math.sin(ang)
                u, v, z = cam.project_one(tx + ox, ty + oy, 5.2 + 0.5 * k)
                r = cam.f * (2.4 - 0.25 * k) / z
                shade = 40 + trng.randint(0, 28)
                d.ellipse([u - r, v - r * 0.9, u + r, v + r * 0.9], fill=(shade - 10, shade + 56, shade - 6))
        else:
            lx, ly = o
            poly([(lx - 0.1, ly, 0), (lx + 0.1, ly, 0), (lx + 0.1, ly, 8.0), (lx - 0.1, ly, 8.0)], (90, 92, 96))
            poly([(lx - 0.5, ly, 8.0), (lx + 0.5, ly, 8.0), (lx + 0.5, ly, 8.25), (lx - 0.5, ly, 8.25)], (60, 60, 64))
    return np.asarray(pil, dtype=np.uint8).copy()


# ----------------------------------------------------------------------------- vehicles

VEHICLE_TYPES = {  # length, width, body height, cabin height, rear-window slope, colour palette weight
    "hatch": dict(L=3.8, W=1.70, bh=0.62, ch=0.60, cab_front=-0.12, cab_rear=0.40, top_rear=0.34),
    "sedan": dict(L=4.5, W=1.80, bh=0.62, ch=0.58, cab_front=-0.16, cab_rear=0.24, top_rear=0.12),
    "van": dict(L=5.3, W=2.00, bh=1.15, ch=0.55, cab_front=-0.45, cab_rear=0.5, top_rear=0.5),
}
PALETTE = [(236, 236, 232), (186, 190, 194), (112, 116, 122), (30, 31, 34), (28, 48, 108), (168, 32, 34),
           (36, 84, 62), (200, 184, 150), (222, 128, 28), (92, 28, 40), (250, 250, 250), (150, 150, 156)]


def _scale(c, k):
    return tuple(int(max(0, min(255, v * k))) for v in c)


def vehicle_style(seed, vid):
    r = random.Random("%s|style|%s" % (seed, vid))
    kind = r.choices(["hatch", "sedan", "van"], weights=[3, 5, 2])[0]
    return kind, r.choice(PALETTE)


def _faces(kind, col, light, hazard_on):
    """Faces of one vehicle in local coordinates (lx, ly toward the rear/camera, z). Returns drawing list."""
    t = VEHICLE_TYPES[kind]
    L, W = t["L"], t["W"]
    l2, w2 = L / 2, W / 2
    z0 = 0.26
    zb = z0 + t["bh"]
    out = []
    # wheels first (they sit under the body)
    for sx in (-1, 1):
        for sy in (-0.32, 0.32):
            x = sx * (w2 - 0.14)
            y = sy * L
            out.append((("wheel", [(x - 0.12, y - 0.34, 0), (x + 0.12, y - 0.34, 0), (x + 0.12, y - 0.34, 0.7), (x - 0.12, y - 0.34, 0.7)]),
                        (24, 24, 26)))
            out.append((("wheel", [(x - 0.12, y + 0.34, 0), (x + 0.12, y + 0.34, 0), (x + 0.12, y + 0.34, 0.7), (x - 0.12, y + 0.34, 0.7)]),
                        (30, 30, 32)))
            out.append((("wheel", [(x + sx * 0.12, y - 0.34, 0), (x + sx * 0.12, y + 0.34, 0), (x + sx * 0.12, y + 0.34, 0.7), (x + sx * 0.12, y - 0.34, 0.7)]),
                        (34, 34, 36)))
    body = [(-w2, -l2), (w2, -l2), (w2, l2), (-w2, l2)]
    # body box faces: normal tag decides shading
    out.append((("side-w", [(-w2, -l2, z0), (-w2, l2, z0), (-w2, l2, zb), (-w2, -l2, zb)]), _scale(col, 0.72)))
    out.append((("side-e", [(w2, -l2, z0), (w2, l2, z0), (w2, l2, zb), (w2, -l2, zb)]), _scale(col, 0.92)))
    out.append((("rear", [(-w2, l2, z0), (w2, l2, z0), (w2, l2, zb), (-w2, l2, zb)]), _scale(col, 0.86)))
    out.append((("top", [(-w2, -l2, zb), (w2, -l2, zb), (w2, l2, zb), (-w2, l2, zb)]), _scale(col, 1.04)))
    # bumper strip and plate
    out.append((("rear", [(-w2, l2 + 0.02, z0), (w2, l2 + 0.02, z0), (w2, l2 + 0.02, z0 + 0.17), (-w2, l2 + 0.02, z0 + 0.17)]), (46, 46, 50)))
    out.append((("rear", [(-0.27, l2 + 0.03, z0 + 0.22), (0.27, l2 + 0.03, z0 + 0.22), (0.27, l2 + 0.03, z0 + 0.36), (-0.27, l2 + 0.03, z0 + 0.36)]), (226, 226, 214)))
    # tail lights
    lamp_z0, lamp_z1 = zb - 0.34, zb - 0.12
    if hazard_on:
        lamp = (255, 176, 24)
    elif light == "brake":
        lamp = (255, 44, 30)
    else:
        lamp = (132, 22, 26)
    for sx in (-1, 1):
        xa, xb = sx * (w2 - 0.50), sx * (w2 - 0.08)
        out.append((("rear", [(min(xa, xb), l2 + 0.03, lamp_z0), (max(xa, xb), l2 + 0.03, lamp_z0), (max(xa, xb), l2 + 0.03, lamp_z1), (min(xa, xb), l2 + 0.03, lamp_z1)]), lamp))
    # cabin
    glass = (36, 46, 58)
    cf, cr, tr = t["cab_front"] * L, t["cab_rear"] * L, t["top_rear"] * L
    zt = zb + t["ch"]
    if kind == "van":
        zt = zb + 0.55
    nb, nt = 0.46 * W, 0.40 * W
    if kind == "van":
        nb = nt = 0.49 * W
    roof = _scale(col, 1.12) if kind != "van" else _scale(col, 1.06)
    out.append((("side-w", [(-nb, cf, zb), (-nb, cr, zb), (-nt, tr, zt), (-nt, cf + 0.35, zt)]), _scale(col, 0.70)))
    out.append((("side-e", [(nb, cf, zb), (nb, cr, zb), (nt, tr, zt), (nt, cf + 0.35, zt)]), _scale(col, 0.90)))
    out.append((("rear", [(-nb, cr, zb), (nb, cr, zb), (nt, tr, zt), (-nt, tr, zt)]), glass))
    out.append((("top", [(-nt, cf + 0.35, zt), (nt, cf + 0.35, zt), (nt, tr, zt), (-nt, tr, zt)]), roof))
    return out


def _rot(lx, ly, yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return lx * c - ly * s, lx * s + ly * c


# ----------------------------------------------------------------------------- tracks -> sprites


class Sprite:
    def __init__(self, sid, vid, kind, color, T, X, Y, hazard_ts):
        self.sid, self.vid, self.kind, self.color = sid, vid, kind, color
        self.T, self.X, self.Y = np.asarray(T), np.asarray(X), np.asarray(Y)
        self.hazard_ts = hazard_ts  # (t0, t1) or None

    def at(self, t):
        if t < self.T[0] or t > self.T[-1]:
            return None
        return float(np.interp(t, self.T, self.X)), float(np.interp(t, self.T, self.Y))


def _smoothstep(a):
    a = max(0.0, min(1.0, a))
    return a * a * (3 - 2 * a)


def _moving_poly(x0, y0, t0, x1, y1, t1, vy0, vy1, dt=0.1):
    """(T, X, Y) for one moving segment: constant-velocity entry before t0 and exit after t1."""
    pts_t, pts_x, pts_y = [], [], []
    if vy0 < -0.5 and y0 < ENTER_Y:
        back = (ENTER_Y - y0) / -vy0
        pts_t += [t0 - back]
        pts_x += [x0]
        pts_y += [ENTER_Y]
    pts_t += [t0]
    pts_x += [x0]
    pts_y += [y0]
    return pts_t, pts_x, pts_y


def build_sprites(events, seed, duration, g=None):
    """Group the simulator's track_update events into drawable sprites. `g` is `site_geometry` (default site 1)."""
    g = g or default_geometry()
    ENTER_Y, EXIT_Y = g["enter_y"], g["exit_y"]
    by_id = {}
    for ev in events:
        if ev.get("type") != "track_update":
            continue
        k = int(round(ev["ts"] + simulator.CAMERA_LATENCY_S))
        y = ev["y"]
        v = ev["speed_kmh"]
        if 100 <= ev["track_id"] < 200 and v >= simulator.COMPACT_BELOW_KMH:
            y = g["mirror_sum"] - y      # the simulator drives these toward +y; mirror them to drive toward the junction
        by_id.setdefault(ev["track_id"], []).append((k, ev["x"], y, v, bool(ev.get("hazard_lights"))))
    sprites = []
    reflected_note = False
    for vid, rows in sorted(by_id.items()):
        rows.sort()
        segs, cur = [], [rows[0]]
        for a, b in zip(rows, rows[1:]):
            dt = b[0] - a[0]
            vmax = max(a[3], b[3]) / 3.6
            jump = math.hypot(b[1] - a[1], b[2] - a[2])
            if dt != 1 or jump > 1.3 * vmax * dt + 1.2:
                segs.append(cur)
                cur = []
            cur.append(b)
        segs.append(cur)
        for si, seg in enumerate(segs):
            sid = "%d.%d" % (vid, si)
            kind, color = vehicle_style(seed, sid)
            moving = (sum(s[3] for s in seg) / len(seg)) >= 4.0
            ts = [float(s[0]) for s in seg]
            xs = [float(s[1]) for s in seg]
            ys = [float(s[2]) for s in seg]
            haz = [s[0] for s in seg if s[4]]
            hazard_ts = (min(haz), max(haz) + 1.0) if haz else None
            T, X, Y = [], [], []
            if moving:
                if len(seg) > 1:
                    vy0 = (ys[1] - ys[0]) / (ts[1] - ts[0])
                    vy1 = (ys[-1] - ys[-2]) / (ts[-1] - ts[-2])
                else:
                    vy0 = vy1 = -seg[0][3] / 3.6
                if vy0 < -0.5 and ys[0] < ENTER_Y:
                    T.append(ts[0] - (ENTER_Y - ys[0]) / -vy0)
                    X.append(xs[0])
                    Y.append(ENTER_Y)
                T += ts
                X += xs
                Y += ys
                if vy1 < -0.5 and ys[-1] > EXIT_Y:
                    T.append(ts[-1] + (ys[-1] - EXIT_Y) / -vy1)
                    X.append(xs[-1])
                    Y.append(EXIT_Y)
            else:
                # stopped vehicle: arrives from the bottom edge and brakes, leaves by accelerating away
                y0 = ys[0]
                x0 = xs[0]
                d_stop = CRUISE_MS ** 2 / (2 * BRAKE_MS2)
                dist = ENTER_Y - y0
                if dist > 0.5:
                    off = (3.4 if (vid % 2) else -3.4)
                    steps = []
                    if dist > d_stop:
                        v_in, cruise_d = CRUISE_MS, dist - d_stop
                    else:
                        v_in, cruise_d = math.sqrt(2 * BRAKE_MS2 * dist), 0.0
                    t_cruise = cruise_d / v_in
                    t_brake = v_in / BRAKE_MS2
                    tt = ts[0] - t_cruise - t_brake
                    n = max(2, int((t_cruise + t_brake) / 0.1))
                    for i in range(n + 1):
                        s = (t_cruise + t_brake) * i / n
                        if s <= t_cruise:
                            d_travel = v_in * s
                        else:
                            u = s - t_cruise
                            d_travel = cruise_d + v_in * u - 0.5 * BRAKE_MS2 * u * u
                        yy = ENTER_Y - d_travel
                        f = _smoothstep((yy - y0 - 4.0) / 16.0)
                        T.append(tt + s)
                        X.append(x0 + off * f)
                        Y.append(yy)
                T += ts
                X += xs
                Y += ys
                dist_out = ys[-1] - EXIT_Y
                if dist_out > 0.5:
                    t_acc = CRUISE_MS / ACCEL_MS2
                    d_acc = 0.5 * ACCEL_MS2 * t_acc ** 2
                    n = int(t_acc / 0.1)
                    for i in range(1, n + 1):
                        s = i * 0.1
                        T.append(ts[-1] + s)
                        X.append(xs[-1])
                        Y.append(ys[-1] - 0.5 * ACCEL_MS2 * s * s)
                    if dist_out > d_acc:
                        T.append(T[-1] + (dist_out - d_acc) / CRUISE_MS)
                        X.append(xs[-1])
                        Y.append(EXIT_Y)
            # keep T strictly increasing
            order = np.argsort(np.array(T), kind="stable")
            T = [T[i] for i in order]
            X = [X[i] for i in order]
            Y = [Y[i] for i in order]
            for i in range(1, len(T)):
                if T[i] <= T[i - 1]:
                    T[i] = T[i - 1] + 1e-3
            sprites.append(Sprite(sid, vid, kind, color, T, X, Y, hazard_ts))
    return sprites


# ----------------------------------------------------------------------------- pedestrians


def build_pedestrians(counts, seed, duration, g=None):
    """counts: [(t, n)]. Pedestrians walk across the crossing band (site 1: y 38..44) and bounce kerb to kerb."""
    g = g or default_geometry()
    if not g["ped_y"]:
        return []        # a site with no crossing zone draws no crossing pedestrians
    rng = random.Random("%s|peds" % seed)
    tbl = sorted(counts)
    walkers = []   # dict(spawn, end, x0, dir, y, speed, colour)
    for i in range(12):
        walkers.append(None)
    events = []
    prev = 0
    for t, n in tbl:
        n = min(int(n), 12)
        for i in range(prev, n):
            events.append((float(t), i, "spawn"))
        for i in range(n, prev):
            events.append((float(t), i, "stop"))
        prev = n
    spec = {}
    out = []
    for t, i, kind in events:
        if kind == "spawn":
            direction = 1 if rng.random() < 0.5 else -1
            spec[i] = dict(spawn=t, end=None, dir=direction, y=rng.uniform(g["ped_y"][0], g["ped_y"][1]),
                           speed=rng.uniform(1.15, 1.5), color=rng.choice(PALETTE[1:9]), phase=rng.random())
            out.append(spec[i])
        else:
            if i in spec:
                spec[i]["end"] = t
                spec.pop(i)
    return out


def ped_position(p, t, g=None):
    if t < p["spawn"]:
        return None
    x_lo, x_hi = (g["ped_x"] if g else (36.9, 49.1))
    span = x_hi - x_lo
    s = p["speed"] * (t - p["spawn"])
    start = x_lo if p["dir"] > 0 else x_hi
    if p["end"] is not None and t > p["end"]:
        # walk to the nearest edge in the walking direction then vanish
        s_end = p["speed"] * (p["end"] - p["spawn"])
        left = span - (s_end % span)
        if p["speed"] * (t - p["end"]) > left:
            return None
        s = s_end + p["speed"] * (t - p["end"])
    m = s % (2 * span)
    off = m if m <= span else 2 * span - m
    x = start + p["dir"] * off
    return x, p["y"]


# ----------------------------------------------------------------------------- renderer


class Renderer:
    def __init__(self, scenario, seed, jitter, size, fps, start_s=0.0, end_s=None, site_geom=None):
        self.scenario = scenario
        self.seed = seed
        self.jitter = jitter
        self.w, self.h = size
        self.fps = float(fps)
        sc = copy.deepcopy(scenario)
        self.note_camera_freeze = False
        if sc.get("camera"):
            sc.pop("camera")
            self.note_camera_freeze = True
        self.meta = {}
        self.events = [ev for _, ev in simulator.generate_timed(sc, seed=seed, jitter=jitter)]
        self.run_meta = (simulator.run_meta(scenario, seed=seed, jitter=jitter)
                         if hasattr(simulator, "run_meta") else {})
        self.duration = int(scenario["duration_s"])
        self.start_s = float(start_s)
        self.end_s = float(end_s) if end_s is not None else float(self.duration)
        if site_geom is None:
            self.site_id, self.g = geometry_for(scenario)
        else:
            self.site_id, self.g = site_geom
        self.cam = camera_for(self.w, self.h, self.g)
        t0 = time.time()
        self.bg = build_background(self.cam, g=self.g)
        self.t_background = time.time() - t0
        self.sprites = build_sprites(self.events, seed, self.duration, self.g)
        self.signal = sorted((float(e["ts"]), e["phase"]) for e in self.events if e.get("type") == "signal_phase")
        self.crossing_name = (scenario.get("layout") or {}).get("crossing_zone_name", "crossing_zone")
        peds = sorted((float(e["ts"]), int(e["count"])) for e in self.events
                      if e.get("type") == "pedestrians" and e.get("zone") == self.crossing_name)
        self.peds = build_pedestrians(peds, seed, self.duration, self.g)
        rng = np.random.default_rng(seed + 1000)
        self.noise_bank = (rng.standard_normal((6, self.h, self.w, 3)).astype(np.float32) * 2.2)
        self.rng = np.random.default_rng(seed + 2000)
        yy, xx = np.mgrid[0:self.h, 0:self.w].astype(np.float32)
        r2 = ((xx - self.w / 2) / (self.w / 2)) ** 2 + ((yy - self.h / 2) / (self.h / 2)) ** 2
        self.vignette = (1.0 - 0.20 * r2 / 2.0).astype(np.float32)
        self.push = {}
        self.prev_t = None
        self.gt = []

    # -- phase
    def phase_at(self, t):
        ph = "green"
        for tt, p in self.signal:
            if tt <= t + 1e-9:
                ph = p
        return ph

    # -- per frame
    def _sprite_state(self, t, dt):
        """Visible sprites at t as dicts with relaxed positions."""
        alive = []
        for sp in self.sprites:
            p = sp.at(t)
            if p is None:
                continue
            p2 = sp.at(t + 0.2) or sp.at(t)
            p1 = sp.at(t - 0.2) or sp.at(t)
            vy = (p2[1] - p1[1]) / 0.4
            vx = (p2[0] - p1[0]) / 0.4
            alive.append(dict(sp=sp, x=p[0], y=p[1], speed=math.hypot(vx, vy), vx=vx, vy=vy,
                              L=VEHICLE_TYPES[sp.kind]["L"]))
        # keep lane neighbours apart (smooth, bounded)
        alive.sort(key=lambda a: a["y"])
        for i, a in enumerate(alive):
            tgt = 0.0
            for b in alive[:i]:
                if abs(b["x"] - a["x"]) < 1.9 and b["y"] < a["y"] + 0.001:
                    need = 0.5 * (a["L"] + b["L"]) + 0.8
                    gap = (a["y"] + self.push.get(a["sp"].sid, 0.0)) - (b["y"] + self.push.get(b["sp"].sid, 0.0))
                    if gap < need:
                        tgt = max(tgt, min(2.5, need - gap + self.push.get(a["sp"].sid, 0.0)))
            cur = self.push.get(a["sp"].sid, 0.0)
            step = 1.5 * dt
            cur = cur + max(-step, min(step, tgt - cur))
            self.push[a["sp"].sid] = cur
            a["y"] += cur
        return alive

    def _draw_vehicle(self, d, a, t):
        cam = self.cam
        sp = a["sp"]
        kind = sp.kind
        braking = a["speed"] < 1.2
        hazard_on = bool(sp.hazard_ts and sp.hazard_ts[0] <= t <= sp.hazard_ts[1]
                         and int(t * HAZARD_HZ * 2) % 2 == 0)
        yaw = 0.0
        if a["speed"] > 1.0:
            yaw = max(-0.35, min(0.35, math.atan2(-a["vx"], -a["vy"])))
        faces = _faces(kind, sp.color, "brake" if braking else "dim", hazard_on)
        base_x, base_y = a["x"], a["y"]
        cam_pos = cam.pos
        for (tag, pts), col in faces:
            world = []
            for lx, ly, z in pts:
                rx, ry = _rot(lx, ly, yaw)
                world.append((base_x + rx, base_y + ry, z))
            w = np.array(world)
            # back-face culling for the box faces by the outward normal direction tag
            ctr = w.mean(axis=0)
            to_cam = cam_pos - ctr
            nx, ny, nz = {"side-w": (-1, 0, 0), "side-e": (1, 0, 0), "rear": (0, 1, 0), "top": (0, 0, 1)}.get(tag, (0, 0, 0))
            if tag != "wheel":
                rnx, rny = _rot(nx, ny, yaw)
                if rnx * to_cam[0] + rny * to_cam[1] + nz * to_cam[2] <= 0:
                    continue
            p = cam.project(w)
            if np.any(p[:, 2] < 2.0):
                continue
            d.polygon([(float(u), float(v)) for u, v, _ in p], fill=col)

    def _shadow_poly(self, a):
        t = VEHICLE_TYPES[a["sp"].kind]
        l2, w2 = t["L"] / 2 + 0.25, t["W"] / 2 + 0.2
        pts = []
        for lx, ly in ((-w2, -l2), (w2, -l2), (w2, l2), (-w2, l2)):
            pts.append((a["x"] + lx - 0.9 - 0.3 * 0, a["y"] + ly + 0.25, 0.0))
        p = self.cam.project(np.array(pts))
        return [(float(u), float(v)) for u, v, _ in p]

    def _draw_signal(self, d, t):
        cam = self.cam
        phase = self.phase_at(t)
        px, py = self.g["road_x1"] + 1.5, self.g["stop"] + 1.3
        def poly(pts3, fill):
            p = cam.project(np.array(pts3, dtype=np.float64))
            d.polygon([(float(u), float(v)) for u, v, _ in p], fill=fill)
        poly([(px - 0.12, py, 0), (px + 0.12, py, 0), (px + 0.12, py, 6.0), (px - 0.12, py, 6.0)], (74, 76, 80))
        poly([(px - 0.45, py + 0.1, 3.4), (px + 0.45, py + 0.1, 3.4), (px + 0.45, py + 0.1, 5.9), (px - 0.45, py + 0.1, 5.9)], (28, 28, 30))
        for i, (name, on, off) in enumerate((("red", (255, 50, 40), (70, 22, 22)), ("amber", (255, 190, 40), (74, 60, 22)),
                                             ("green", (40, 230, 110), (22, 66, 40)))):
            zc = 5.3 - 0.8 * i
            u, v, z = cam.project_one(px, py + 0.15, zc)
            r = cam.f * 0.27 / z
            lit = (name == phase)
            d.ellipse([u - r, v - r, u + r, v + r], fill=on if lit else off)

    def _draw_pedestrian(self, d, x, y, color):
        cam = self.cam
        ub, vb, zb = cam.project_one(x, y, 0.0)
        ut, vt, _ = cam.project_one(x, y, 1.7)
        um, vm, _ = cam.project_one(x, y, 0.85)
        w = cam.f * 0.22 / zb
        d.rectangle([ub - w * 0.7, vm, ub + w * 0.7, vb], fill=(40, 44, 70))                 # legs
        d.rectangle([ub - w, vt + (vm - vt) * 0.18, ub + w, vm], fill=color)               # torso
        d.ellipse([ub - w * 0.55, vt, ub + w * 0.55, vt + (vm - vt) * 0.22], fill=(206, 168, 140))

    def frame(self, t, idx):
        dt = 0.0 if self.prev_t is None else max(0.0, t - self.prev_t)
        self.prev_t = t
        img = Image.fromarray(self.bg)
        alive = self._sprite_state(t, dt if dt > 0 else 1.0 / self.fps)
        W, H = img.size
        # shadows
        sh = Image.new("L", (W, H), 0)
        sd = ImageDraw.Draw(sh)
        for a in alive:
            if self.g["shadow_y"][0] < a["y"] < self.g["shadow_y"][1]:
                sd.polygon(self._shadow_poly(a), fill=88)
        sh = sh.filter(ImageFilter.GaussianBlur(1.1))
        img.paste((0, 0, 0), mask=sh)
        d = ImageDraw.Draw(img)
        items = []
        for a in alive:
            items.append((a["y"], "v", a))
        for p in self.peds:
            pos = ped_position(p, t, self.g)
            if pos is not None:
                items.append((pos[1], "p", (pos[0], pos[1], p["color"])))
        items.append((self.g["stop"] + 1.3, "s", None))
        items.sort(key=lambda it: it[0])
        for _, kind, obj in items:
            if kind == "v":
                self._draw_vehicle(d, obj, t)
            elif kind == "p":
                self._draw_pedestrian(d, *obj)
            else:
                self._draw_signal(d, t)
        img = img.filter(ImageFilter.GaussianBlur(0.65))
        arr = np.asarray(img, dtype=np.float32)
        gain = 1.0 + 0.045 * math.sin(2 * math.pi * t / 80.0) + 0.02 * math.sin(2 * math.pi * t / 23.0 + 1.0)
        arr = arr * (self.vignette * gain)[..., None]
        nb = self.noise_bank[int(self.rng.integers(0, len(self.noise_bank)))]
        arr += np.roll(nb, int(self.rng.integers(0, self.h)), axis=0)
        out = np.clip(arr, 0, 255).astype(np.uint8)
        if idx % int(round(self.fps / 2)) == 0:
            self.gt.append(self._gt_row(t, alive))
        return out

    def _gt_row(self, t, alive):
        rows = []
        for a in alive:
            u, v, _ = self.cam.project_one(a["x"], a["y"], 0.0)
            if 0 <= u < self.w and 0 <= v < self.h and a["y"] < self.g["gt_y_max"]:
                rows.append([a["sp"].vid, a["sp"].sid, a["sp"].kind, round(a["x"], 2), round(a["y"], 2),
                             round(a["speed"] * 3.6, 1)])
        return {"t": round(t, 2), "v": rows}


# ----------------------------------------------------------------------------- output


def _expect_for_video(sc, run_meta):
    """What a video of this scenario can be expected to show (S5 and S6 differ from the simulator's expectation)."""
    e = sc.get("expect", {})
    ve = {"advisory": bool(e.get("advisory")), "unverified": bool(e.get("unverified")), "state": e.get("state"),
          "note": ""}
    sid = sc["id"]
    # S5 and its route twins (R<n>_stale_or_conflicting_feed); S6 and its route twins (R<n>_diversion_crossing_risk)
    if sid.startswith("S5") or sid.endswith("_stale_or_conflicting_feed"):
        ve.update({"unverified": False, "state": "NORMAL", "note": "a frozen or stale camera cannot be shown in a video; the clip shows normal flow, so UNVERIFIED is not expected from video"})
    if sid.startswith("S6") or sid.endswith("_diversion_crossing_risk"):
        ve.update({"state": "INCIDENT", "note": "RESPONSE needs an operator approval and the school-gate pedestrian load is not in the picture; from video the highest state reachable without a person is INCIDENT"})
    ve["max_latency_s"] = e.get("max_latency_s")
    return ve


def find_scenario(sid):
    """Any site's scenario by id or prefix (site 1 first, then routes in file order). Route scenarios carry
    `site_id` and `layout` from the loader, so the renderer needs nothing else."""
    cfg = config_mod.load(SCENARIOS_PATH)
    sc = cfg.scenario(sid)
    if sc is None:
        for s in cfg.all_scenarios:
            if s["id"].startswith(sid):
                return s
        raise SystemExit("unknown scenario %r; known: %s" % (sid, ", ".join(s["id"] for s in cfg.all_scenarios)))
    return sc


def clip_name(scenario_or_id):
    """File stem of a clip: site 1 keeps `S2`; route scenarios (R<n>_...) use the full id because `R2` alone is ambiguous."""
    sid = scenario_or_id["id"] if isinstance(scenario_or_id, dict) else scenario_or_id
    head = sid.split("_")[0]
    return sid if (len(head) > 1 and head[0] == "R" and head[1:].isdigit()) else head


def render_clip(scenario, seed=1, out=None, fps=DEFAULT_FPS, size=DEFAULT_SIZE, jitter=False,
                start_s=0.0, end_s=None, crf=23, quiet=False, extra_truth=None):
    if isinstance(scenario, str):
        scenario = find_scenario(scenario)
    if out is None:
        out = os.path.join(OUT_DIR, clip_name(scenario) + ".mp4")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    t_start = time.time()
    r = Renderer(scenario, seed, jitter, size, fps, start_s, end_s)
    n_frames = int(round((r.end_s - r.start_s) * r.fps))
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % size,
           "-r", "%g" % fps, "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-x264-params", "threads=2:lookahead-threads=1", "-movflags", "+faststart", out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(n_frames):
            frame = r.frame(r.start_s + i / r.fps, i)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        rc = proc.wait()
    except BrokenPipeError:
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError("ffmpeg failed with exit code %s" % rc)
    render_s = time.time() - t_start
    img_pts, site_pts = r.cam.calibration_points()
    sc_id = scenario["id"]
    truth = {
        "label": LABEL,
        "renderer_version": RENDERER_VERSION,
        "scenario": sc_id, "site_id": r.site_id, "title": scenario.get("title"), "seed": seed, "jitter": bool(jitter),
        "fps": fps, "size": list(size), "start_s": r.start_s, "end_s": r.end_s, "duration_s": r.end_s - r.start_s,
        "stall_start_s": r.run_meta.get("stall_start_s"), "stall_end_s": r.run_meta.get("stall_end_s"),
        "incident_start_s": r.run_meta.get("incident_start_s"),
        "nominal_incident_start_s": r.run_meta.get("nominal_start_s"),
        "signal_phases": [[t, p] for t, p in r.signal],
        "pedestrians_at_crossing": [[t, n] for t, n in sorted(
            (float(e["ts"]), int(e["count"])) for e in r.events
            if e.get("type") == "pedestrians" and e.get("zone") == r.crossing_name)],
        "ground_truth": scenario.get("ground_truth"),
        "expect_simulator": scenario.get("expect"),
        "expect_video": _expect_for_video(scenario, r.run_meta),
        "camera": {"position_m": [float(v) for v in r.cam.pos], "pitch_deg": CAM_PITCH_DEG, "focal_px": r.cam.f,
                   "image_right_is": "+x (mirrored vs a physical camera, see tools/render_video.py)",
                   "ground_homography_note": "plane z=0 of this pinhole camera"},
        "render_notes": [
            "Procedural picture. The simulator tracks are not a physical traffic model; the renderer mirrors queue vehicles to drive toward the junction, continues moving vehicles to the frame edges, ramps stopping and leaving vehicles, and pushes overlapping vehicles apart by at most 2.5 m.",
            "Vehicle ground positions in vehicles.json are the sprite footprint centres in site metres after those adjustments.",
        ] + (["S5: the simulator freezes the camera feed after the stale time; video cannot show that, so the clip shows normal flow."] if r.note_camera_freeze else []),
    }
    if r.site_id != DEFAULT_SITE_ID:
        # the numbers the picture was built from (site 1 is the documented set at the top of this file)
        truth["site_geometry"] = r.g
        truth["render_notes"].append("Route scenario: camera, road, bay, zebra and surroundings are derived from this site's zone "
                                     "polygons and route layout (site_geometry). A representative demo layout, not a real place.")
        if r.g["cz"] is None:
            truth["render_notes"].append("This site has no crossing zone, so no zebra and no crossing pedestrians are drawn.")
    if extra_truth:
        truth.update(extra_truth)
    with open(out + ".truth.json", "w", encoding="utf-8") as fh:
        json.dump(truth, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(out + ".calib.json", "w", encoding="utf-8") as fh:
        json.dump({"image_points": img_pts, "site_points": site_pts, "site_id": r.site_id}, fh)
        fh.write("\n")
    with open(out + ".vehicles.json", "w", encoding="utf-8") as fh:
        json.dump({"label": LABEL, "fps_sampled": 2, "frames": r.gt}, fh, separators=(",", ":"))
        fh.write("\n")
    info = {"out": out, "scenario": sc_id, "frames": n_frames, "render_s": round(render_s, 1),
            "background_s": round(r.t_background, 1), "ms_per_frame": round(1000 * render_s / max(1, n_frames), 1)}
    if not quiet:
        print("rendered %(out)s  %(frames)d frames in %(render_s)s s (%(ms_per_frame)s ms/frame, background %(background_s)s s)" % info,
              flush=True)
    return info


def _job(args):
    sid, seed, out, fps, size, jitter = args
    return render_clip(sid, seed=seed, out=out, fps=fps, size=size, jitter=jitter, quiet=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render SYNTHETIC traffic video from the U-Jaga! simulator (not real footage).")
    ap.add_argument("--scenario", help="scenario id or prefix of any site, e.g. S2_stalled_vehicle, S2 or R3_stalled_vehicle")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", help="output .mp4 (default footage/synthetic/<S#>.mp4)")
    ap.add_argument("--fps", type=float, default=DEFAULT_FPS)
    ap.add_argument("--size", default="960x540")
    ap.add_argument("--jitter", action="store_true", help="simulator jitter (speeds +/-10%%, times +/-3 s)")
    ap.add_argument("--all", action="store_true", help="render S1..S9 into footage/synthetic/")
    ap.add_argument("--all-routes", action="store_true",
                    help="render every v1.4 route scenario (R2_.. to R5_..) into footage/synthetic/<scenario id>.mp4")
    ap.add_argument("--jobs", type=int, default=0, help="parallel processes for --all (default: min(9, cpus))")
    ap.add_argument("--start", type=float, default=0.0, help="first second to render (tests)")
    ap.add_argument("--duration", type=float, help="seconds to render from --start (tests)")
    args = ap.parse_args(argv)
    if shutil.which("ffmpeg") is None:
        print("ffmpeg not found on PATH", file=sys.stderr)
        return 2
    try:
        w, h = (int(x) for x in args.size.lower().split("x"))
        if w < 320 or h < 180 or w % 2 or h % 2:
            raise ValueError
    except ValueError:
        print("--size must be WxH, both even, at least 320x180", file=sys.stderr)
        return 2
    print("SYNTHETIC video (procedural render), classical blob detector, not YOLO, not real footage", file=sys.stderr)
    if args.all or args.all_routes:
        cfg = config_mod.load(SCENARIOS_PATH)
        jobs = []
        pool = cfg.scenarios if not args.all_routes else [s for s in cfg.all_scenarios if cfg.site_of(s) != cfg.site_id]
        for sc in pool:
            out = os.path.join(OUT_DIR, clip_name(sc) + ".mp4")
            jobs.append((sc["id"], args.seed, out, args.fps, (w, h), args.jitter))
        t0 = time.time()
        n = args.jobs or min(len(jobs), os.cpu_count() or 2)
        with concurrent.futures.ProcessPoolExecutor(max_workers=n) as ex:
            for info in ex.map(_job, jobs):
                print("rendered %(out)s  %(frames)d frames in %(render_s)s s (%(ms_per_frame)s ms/frame, background %(background_s)s s)" % info, flush=True)
        print("all %d clips in %.1f s wall (%d parallel)" % (len(jobs), time.time() - t0, n))
        return 0
    if not args.scenario:
        ap.error("--scenario or --all is required")
    sc = find_scenario(args.scenario)
    out = args.out or os.path.join(OUT_DIR, clip_name(sc) + ".mp4")
    end = None if args.duration is None else args.start + args.duration
    render_clip(sc, seed=args.seed, out=out, fps=args.fps, size=(w, h), jitter=args.jitter,
                start_s=args.start, end_s=end)
    return 0


if __name__ == "__main__":
    sys.exit(main())
