"""Small geometry helpers (stdlib only). Site units are metres, +y is north."""
from __future__ import annotations

import math

EPS = 1e-9

# Zones are tested in this order, so a point on a shared boundary resolves
# deterministically (the access lane wins over the queue zone at y=56).
ZONE_PRIORITY = ("access_zone", "crossing_zone", "junction_box", "queue_zone")


def _on_segment(px, py, ax, ay, bx, by):
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    if abs(cross) > EPS:
        return False
    return (min(ax, bx) - EPS <= px <= max(ax, bx) + EPS
            and min(ay, by) - EPS <= py <= max(ay, by) + EPS)


def point_in_polygon(x, y, polygon):
    """Ray casting. Points on the boundary count as inside."""
    n = len(polygon)
    inside = False
    for i in range(n):
        ax, ay = polygon[i]
        bx, by = polygon[(i + 1) % n]
        if _on_segment(x, y, ax, ay, bx, by):
            return True
        if (ay > y) != (by > y):
            xi = ax + (y - ay) * (bx - ax) / (by - ay)
            if x < xi:
                inside = not inside
    return inside


def zone_of(zones, x, y):
    """Return the zone name containing (x, y), or None."""
    names = [n for n in ZONE_PRIORITY if n in zones]
    names += [n for n in zones if n not in names]
    for name in names:
        if point_in_polygon(x, y, zones[name]["polygon"]):
            return name
    return None


def _orient(ax, ay, bx, by, cx, cy):
    v = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(v) <= EPS:
        return 0
    return 1 if v > 0 else -1


def segments_intersect(p1, p2, p3, p4):
    o1 = _orient(*p1, *p2, *p3)
    o2 = _orient(*p1, *p2, *p4)
    o3 = _orient(*p3, *p4, *p1)
    o4 = _orient(*p3, *p4, *p2)
    if o1 != o2 and o3 != o4:
        return True
    if o1 == 0 and _on_segment(*p3, *p1, *p2):
        return True
    if o2 == 0 and _on_segment(*p4, *p1, *p2):
        return True
    if o3 == 0 and _on_segment(*p1, *p3, *p4):
        return True
    if o4 == 0 and _on_segment(*p2, *p3, *p4):
        return True
    return False


def segment_crosses_polygon(a, b, polygon):
    """True if segment a-b has an end inside the polygon or crosses its border."""
    if point_in_polygon(a[0], a[1], polygon) or point_in_polygon(b[0], b[1], polygon):
        return True
    n = len(polygon)
    for i in range(n):
        if segments_intersect(a, b, polygon[i], polygon[(i + 1) % n]):
            return True
    return False


def polygon_center(polygon):
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def polyline_length(points):
    return sum(distance(points[i], points[i + 1]) for i in range(len(points) - 1))
