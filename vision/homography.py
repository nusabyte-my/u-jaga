"""Pure-Python 4-point homography: image pixels <-> site metres.

No numpy. H is a 3x3 list of lists with H[2][2] == 1. It maps (x, y) in the
source plane to (X, Y) in the destination plane:

    [X' Y' W]^T = H [x y 1]^T,   X = X'/W,  Y = Y'/W

Typical use:  H = compute_homography(image_points, site_points)
              X, Y = apply(H, u, v)
"""
from __future__ import annotations

import json
from typing import List, Sequence, Tuple

Point = Tuple[float, float]
Matrix = List[List[float]]

# A triple of points whose triangle area (relative to its longest side squared)
# is below this counts as collinear.
COLLINEAR_EPS = 1e-3
# Pivot magnitude below which the 8x8 system is treated as singular.
SINGULAR_EPS = 1e-12


def solve_linear(a: Sequence[Sequence[float]], b: Sequence[float]) -> List[float]:
    """Solve A x = b by Gaussian elimination with partial pivoting."""
    n = len(a)
    if n == 0 or any(len(row) != n for row in a) or len(b) != n:
        raise ValueError("solve_linear needs a square matrix and a matching vector")
    m = [list(map(float, a[i])) + [float(b[i])] for i in range(n)]
    scale = max(abs(v) for row in m for v in row[:n]) or 1.0
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < SINGULAR_EPS * scale:
            raise ValueError("singular system: the point set does not define a homography")
        if pivot != col:
            m[col], m[pivot] = m[pivot], m[col]
        pv = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / pv
            if f == 0.0:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r]
    return x


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _dist2(a: Point, b: Point) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def _coerce_points(pts, name: str) -> List[Point]:
    try:
        out = [(float(p[0]), float(p[1])) for p in pts]
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError(f"{name}: expected a list of [x, y] pairs") from exc
    if len(out) != 4:
        raise ValueError(f"{name}: need exactly 4 points, got {len(out)}")
    return out


def validate_points(pts, name: str = "points") -> List[Point]:
    """Check 4 points: no three collinear and, in the order given, a convex quad.

    Convex-in-order catches the common mistake of clicking the corners in a
    crossed order (a bow-tie), which would silently fold the map.
    """
    p = _coerce_points(pts, name)
    for i in range(4):
        for j in range(i + 1, 4):
            if _dist2(p[i], p[j]) == 0.0:
                raise ValueError(f"{name}: points {i + 1} and {j + 1} are identical")
    for i in range(4):
        for j in range(i + 1, 4):
            for k in range(j + 1, 4):
                longest2 = max(_dist2(p[i], p[j]), _dist2(p[j], p[k]), _dist2(p[i], p[k]))
                twice_area = abs(_cross(p[i], p[j], p[k]))
                if twice_area / longest2 < COLLINEAR_EPS:
                    raise ValueError(
                        f"{name}: points {i + 1}, {j + 1} and {k + 1} are (nearly) collinear"
                    )
    signs = [_cross(p[i], p[(i + 1) % 4], p[(i + 2) % 4]) > 0 for i in range(4)]
    if len(set(signs)) != 1:
        raise ValueError(
            f"{name}: points must go around a convex quadrilateral in order "
            "(for example top-left, top-right, bottom-right, bottom-left)"
        )
    return p


def compute_homography(src, dst) -> Matrix:
    """Homography mapping the 4 `src` points onto the 4 `dst` points (8x8 solve)."""
    s = validate_points(src, "source points")
    d = validate_points(dst, "destination points")
    a: List[List[float]] = []
    b: List[float] = []
    for (x, y), (u, v) in zip(s, d):
        a.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        b.append(u)
        a.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        b.append(v)
    h = solve_linear(a, b)
    return [[h[0], h[1], h[2]], [h[3], h[4], h[5]], [h[6], h[7], 1.0]]


def apply(h: Matrix, x: float, y: float) -> Point:
    """Map one point. Raises ValueError when the point is on the horizon (W ~ 0)."""
    w = h[2][0] * x + h[2][1] * y + h[2][2]
    if abs(w) < 1e-12:
        raise ValueError("point maps to infinity (on the horizon line)")
    return (
        (h[0][0] * x + h[0][1] * y + h[0][2]) / w,
        (h[1][0] * x + h[1][1] * y + h[1][2]) / w,
    )


def inverse(h: Matrix) -> Matrix:
    """3x3 inverse by cofactors, normalised so that [2][2] == 1 when possible."""
    a, b, c = h[0]
    d, e, f = h[1]
    g, hh, i = h[2]
    co = [
        [e * i - f * hh, -(b * i - c * hh), b * f - c * e],
        [-(d * i - f * g), a * i - c * g, -(a * f - c * d)],
        [d * hh - e * g, -(a * hh - b * g), a * e - b * d],
    ]
    det = a * co[0][0] + b * co[1][0] + c * co[2][0]
    if abs(det) < 1e-15:
        raise ValueError("matrix is not invertible")
    inv = [[co[r][c_] / det for c_ in range(3)] for r in range(3)]
    if abs(inv[2][2]) > 1e-15:
        k = inv[2][2]
        inv = [[v / k for v in row] for row in inv]
    return inv


def load_calib(path_or_dict) -> Tuple[Matrix, Matrix]:
    """Read calib.json ({image_points, site_points}); return (H image->site, H site->image)."""
    if isinstance(path_or_dict, dict):
        data = path_or_dict
    else:
        with open(path_or_dict, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    for key in ("image_points", "site_points"):
        if key not in data:
            raise ValueError(f"calib is missing '{key}'")
    h = compute_homography(data["image_points"], data["site_points"])
    return h, inverse(h)
