#!/usr/bin/env python3
"""Make calib.json: 4 ground points in the image and the same 4 points in site metres.

GUI (needs opencv-python and a display):
    python3 vision/calibrate.py --video clip.mp4 --out calib.json
No-GUI (stdlib only, also used by the tests):
    python3 vision/calibrate.py --no-gui --out calib.json \
        --image-points "595,160;685,160;1090,700;190,700" \
        --site-points  "38,100;48,100;48,38;38,38"

Click or list the points in order around the quad (for example far-left,
far-right, near-right, near-left) and use the same order for site metres.
Pick points ON THE GROUND (road paint corners, kerb corners), as far apart as
you can, and inside the area you care about.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import homography  # noqa: E402

Point = Tuple[float, float]


def log(msg: str) -> None:
    print(f"[calibrate] {msg}", file=sys.stderr, flush=True)


def parse_points(text: str) -> List[Point]:
    """'x,y;x,y;x,y;x,y' -> [(x, y), ...]"""
    pts = []
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(",")
        if len(parts) != 2:
            raise ValueError(f"bad point {chunk!r}; expected x,y")
        try:
            pts.append((float(parts[0]), float(parts[1])))
        except ValueError as exc:
            raise ValueError(f"bad point {chunk!r}; expected numbers") from exc
    if len(pts) != 4:
        raise ValueError(f"need exactly 4 points, got {len(pts)}")
    return pts


def build_calib(image_points, site_points) -> dict:
    """Validate and return the calib.json dict. Raises ValueError with a readable message."""
    img = homography.validate_points(image_points, "image points")
    site = homography.validate_points(site_points, "site points")
    homography.compute_homography(img, site)  # proves the system is solvable
    return {"image_points": [list(p) for p in img], "site_points": [list(p) for p in site]}


def write_calib(path: str, calib: dict) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(calib, fh, indent=2)
        fh.write("\n")


def round_trip_report(calib: dict) -> List[str]:
    h, h_inv = homography.load_calib(calib)
    lines = []
    for (u, v), (x, y) in zip(calib["image_points"], calib["site_points"]):
        gx, gy = homography.apply(h, u, v)
        err = ((gx - x) ** 2 + (gy - y) ** 2) ** 0.5
        lines.append(f"pixel ({u:.0f},{v:.0f}) -> site ({gx:.2f},{gy:.2f}) m, target ({x:g},{y:g}), error {err:.4f} m")
    return lines


def click_points(video: str) -> List[Point]:
    """Open the first frame and collect 4 clicks. Needs cv2 and a display. Not run in the sandbox."""
    import cv2  # lazy
    cap = cv2.VideoCapture(video)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError(f"cannot read the first frame of {video}")
    pts: List[Point] = []
    win = "calibrate: click 4 ground points in order | u=undo  Enter=done  Esc=quit"

    def redraw():
        img = frame.copy()
        for i, (x, y) in enumerate(pts):
            cv2.circle(img, (int(x), int(y)), 6, (0, 106, 255), -1)
            cv2.putText(img, str(i + 1), (int(x) + 8, int(y) - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (0, 106, 255), 2, cv2.LINE_AA)
        cv2.imshow(win, img)

    def on_mouse(event, x, y, _flags, _param):
        if event == cv2.EVENT_LBUTTONDOWN and len(pts) < 4:
            pts.append((float(x), float(y)))
            redraw()

    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    redraw()
    try:
        while True:
            key = cv2.waitKey(50) & 0xFF
            if key == 27:
                raise RuntimeError("cancelled")
            if key == ord("u") and pts:
                pts.pop()
                redraw()
            if key in (13, 10) and len(pts) == 4:
                break
    finally:
        cv2.destroyAllWindows()
    return pts


def prompt_site_points() -> List[Point]:
    print("Type the site coordinates in metres for each clicked point (x,y), same order.")
    pts = []
    for i in range(4):
        while True:
            raw = input(f"point {i + 1} site x,y: ")
            try:
                x, y = [float(s) for s in raw.split(",")]
                pts.append((x, y))
                break
            except ValueError:
                print("  expected two numbers like 43,100")
    return pts


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Create calib.json (image points -> site metres).")
    p.add_argument("--video", help="video file whose first frame is shown (GUI mode)")
    p.add_argument("--out", required=True, help="where to write calib.json")
    p.add_argument("--no-gui", action="store_true", help="take points from --image-points and --site-points")
    p.add_argument("--image-points", help='pixels: "x,y;x,y;x,y;x,y"')
    p.add_argument("--site-points", help='metres: "x,y;x,y;x,y;x,y"; in GUI mode, skips the typing prompts')
    args = p.parse_args(argv)

    try:
        if args.no_gui:
            if not (args.image_points and args.site_points):
                log("--no-gui needs both --image-points and --site-points")
                return 2
            image_pts = parse_points(args.image_points)
            site_pts = parse_points(args.site_points)
        else:
            if not args.video:
                log("--video is required unless --no-gui is given")
                return 2
            try:
                import cv2  # noqa: F401
            except ImportError:
                log("opencv-python is not installed (pip install opencv-python). "
                    "Use --no-gui with --image-points/--site-points instead.")
                return 2
            image_pts = parse_points(args.image_points) if args.image_points else click_points(args.video)
            site_pts = parse_points(args.site_points) if args.site_points else prompt_site_points()
        calib = build_calib(image_pts, site_pts)
    except (ValueError, RuntimeError) as exc:
        log(f"calibration failed: {exc}")
        return 2

    write_calib(args.out, calib)
    log(f"wrote {args.out}")
    for line in round_trip_report(calib):
        log(line)
    log("Speed from one camera is approximate. Prefer baseline-relative comparisons.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
