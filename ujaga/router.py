"""Diversion routing: own Dijkstra over site.road_graph, with pedestrian and capacity checks."""
from __future__ import annotations

import heapq

DEFAULT_MAX_UTILISATION = 0.8


def dijkstra(edges, origin, destination):
    """edges: list of edge dicts (directed from->to, len_m). Returns (nodes, edge_ids, length) or None."""
    adj = {}
    for e in edges:
        adj.setdefault(e["from"], []).append(e)
    dist = {origin: 0.0}
    prev = {}
    heap = [(0.0, origin)]
    done = set()
    while heap:
        d, u = heapq.heappop(heap)
        if u in done:
            continue
        done.add(u)
        if u == destination:
            break
        for e in adj.get(u, ()):
            v = e["to"]
            nd = d + float(e["len_m"])
            if nd < dist.get(v, float("inf")) - 1e-12:
                dist[v] = nd
                prev[v] = (u, e)
                heapq.heappush(heap, (nd, v))
    if destination not in done:
        return None
    nodes = [destination]
    ids = []
    cur = destination
    while cur != origin:
        u, e = prev[cur]
        ids.append(e["id"])
        nodes.append(u)
        cur = u
    nodes.reverse()
    ids.reverse()
    return nodes, ids, dist[destination]


def _heading(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    if abs(dx) >= abs(dy):
        return "east" if dx > 0 else "west"
    return "north" if dy > 0 else "south"


def _route_name(nodes, coords):
    ox = coords[nodes[0]][0]
    xs = [coords[n][0] - ox for n in nodes[1:-1]] or [coords[nodes[-1]][0] - ox]
    mean = sum(xs) / len(xs)
    if mean > 1.0:
        return "east"
    if mean < -1.0:
        return "west"
    return "direct"


def turns_text(nodes, edge_ids, edges_by_id, coords):
    turns = []
    prev_vec = None
    for i, eid in enumerate(edge_ids):
        a, b = coords[nodes[i]], coords[nodes[i + 1]]
        vec = (b[0] - a[0], b[1] - a[1])
        length = edges_by_id[eid]["len_m"]
        head = _heading(a, b)
        if prev_vec is None:
            turns.append("Head %s on %s, %g m" % (head, eid, length))
        else:
            cross = prev_vec[0] * vec[1] - prev_vec[1] * vec[0]
            if abs(cross) < 1e-9:
                turns.append("Continue %s on %s, %g m" % (head, eid, length))
            else:
                side = "left" if cross > 0 else "right"
                turns.append("Turn %s onto %s heading %s, %g m" % (side, eid, head, length))
        prev_vec = vec
    turns.append("Arrive at %s" % nodes[-1])
    return turns


def _describe(nodes, ids, length, edges_by_id, coords, name):
    return {
        "route": name,
        "nodes": nodes,
        "edges": ids,
        "polyline": [list(coords[n]) for n in nodes],
        "turns": turns_text(nodes, ids, edges_by_id, coords),
        "length_m": round(length, 1) if length != int(length) else int(length),
    }


def _sinks(graph):
    froms = {e["from"] for e in graph["edges"]}
    return [n for n in graph["nodes"] if n not in froms]


def propose(site, blocked_edge_ids, ped_busy_edges, load, origin=None, destination=None,
            max_utilisation=DEFAULT_MAX_UTILISATION):
    """Shortest remaining route after removing blocked edges.

    ped_busy_edges: edge ids whose pedestrian exposure is currently busy.
    load: {edge_id: diverted demand in vehicles/min}; utilisation = load / capacity_veh_min.
    Returns {"proposed": route|None, "rejected": [{"route","reason",...}], "note"?: str}.
    """
    graph = site["road_graph"]
    coords = {n: tuple(v["xy"]) for n, v in graph["nodes"].items()}
    edges_by_id = {e["id"]: e for e in graph["edges"]}
    blocked = set(blocked_edge_ids or ())
    busy = set(ped_busy_edges or ())
    load = load or {}
    if origin is None:
        origin = next((edges_by_id[b]["from"] for b in blocked if b in edges_by_id), None)
    if destination is None:
        sinks = _sinks(graph)
        destination = sinks[0] if sinks else None
    if origin is None or destination is None:
        return {"proposed": None, "rejected": [],
                "note": "No origin or destination for the diversion. Hold traffic and marshal on site."}

    remaining = [e for e in graph["edges"] if e["id"] not in blocked]
    rejected = []
    names_used = {}
    for _ in range(len(graph["edges"]) + 1):
        found = dijkstra(remaining, origin, destination)
        if found is None:
            break
        nodes, ids, length = found
        name = _route_name(nodes, coords)
        bad = []
        for eid in ids:
            e = edges_by_id[eid]
            if eid in busy and e.get("ped_exposure"):
                bad.append((eid, "ped_exposure on %s" % eid))
                continue
            cap = float(e.get("capacity_veh_min") or 0)
            util = (float(load.get(eid, 0.0)) / cap) if cap > 0 else float("inf")
            if util > max_utilisation:
                bad.append((eid, "utilisation %.2f above limit %.2f on %s" % (util, max_utilisation, eid)))
        if not bad:
            return {"proposed": _describe(nodes, ids, length, edges_by_id, coords, name),
                    "rejected": rejected}
        names_used[name] = names_used.get(name, 0) + 1
        label = name if names_used[name] == 1 else "%s (alt %d)" % (name, names_used[name])
        entry = _describe(nodes, ids, length, edges_by_id, coords, label)
        entry["reason"] = "; ".join(r for _, r in bad)
        for k in ("edges", "turns"):
            entry.pop(k, None)
        rejected.append(entry)
        drop = {eid for eid, _ in bad}
        remaining = [e for e in remaining if e["id"] not in drop]
    note = ("No safe alternative route remains. Recommend holding traffic at the stop line "
            "and marshalling on site." if rejected else
            "No alternative road exists around the blocked edge. Recommend holding traffic "
            "at the stop line and marshalling on site.")
    return {"proposed": None, "rejected": rejected, "note": note}
