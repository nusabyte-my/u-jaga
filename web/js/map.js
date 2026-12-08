// map.js: inline SVG site map. Site metres -> SVG user units, north up (y flipped).
// Used by the operator console (live) and the marshal page (route preview).

import { s, clear, isNum } from './format.js';

export const VIEW = { x: -6, y: -8, w: 118, h: 120 };
const Y = (y) => 100 - y;
const P = (p) => `${p[0]},${Y(p[1])}`;

const ZONE_LABEL = {
  queue_zone: '01 Spillback',
  access_zone: '02 Blocked lane',
  crossing_zone: '03 Crossing',
  junction_box: 'Junction',
};

/** Split text on spaces into lines of at most `max` characters (a longer single word stays whole). */
function wrapWords(text, max) {
  const lines = [];
  let cur = '';
  for (const word of String(text).split(' ')) {
    if (cur && (cur + ' ' + word).length > max) { lines.push(cur); cur = word; } else cur = cur ? cur + ' ' + word : word;
  }
  if (cur) lines.push(cur);
  return lines.length ? lines : [''];
}

function ensureDefs(svg) {
  if (svg.querySelector('#map-defs')) return;
  const defs = s('defs', { id: 'map-defs' },
    s('pattern', { id: 'iso-grid', width: 12, height: 6.93, patternUnits: 'userSpaceOnUse' },
      s('path', { d: 'M0 0L12 6.93M0 6.93L12 0', class: 'iso-line' })),
    s('pattern', { id: 'zebra', width: 2.2, height: 2.2, patternUnits: 'userSpaceOnUse' },
      s('rect', { width: 1.1, height: 2.2, class: 'zebra-bar' })),
    s('pattern', { id: 'hatch', width: 2.4, height: 2.4, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' },
      s('rect', { width: 1.1, height: 2.4, class: 'hatch-bar' })));
  svg.prepend(defs);
}

/** Draw roads, zones, nodes and labels. Returns handles for later highlighting. */
export function drawSite(svg, parent, site, opts = {}) {
  const { labels = true } = opts;
  ensureDefs(svg);
  const graph = (site && site.road_graph) || { nodes: {}, edges: [] };
  const nodes = graph.nodes || {};
  const roads = s('g', { class: 'roads' });
  const edgeEls = new Map();

  for (const e of graph.edges || []) {
    const a = nodes[e.from] && nodes[e.from].xy;
    const b = nodes[e.to] && nodes[e.to].xy;
    if (!a || !b) continue;
    const g = s('g', { class: 'edge', 'data-edge': e.id },
      s('line', { class: 'road-bed', x1: a[0], y1: Y(a[1]), x2: b[0], y2: Y(b[1]) }),
      s('line', { class: 'road-centre', x1: a[0], y1: Y(a[1]), x2: b[0], y2: Y(b[1]) }));
    roads.append(g);
    edgeEls.set(e.id, g);
  }

  const zonesG = s('g', { class: 'zones' });
  const zoneEls = new Map();
  for (const [id, z] of Object.entries((site && site.zones) || {})) {
    const poly = s('polygon', { class: `zone zone--${id}`, 'data-zone': id, points: z.polygon.map(P).join(' ') });
    zonesG.append(poly);
    zoneEls.set(id, poly);
  }

  parent.append(roads, zonesG);

  if (site && isNum(site.stop_line_y)) {
    const zq = site.zones && site.zones.queue_zone;
    const xs = zq ? zq.polygon.map((p) => p[0]) : [38, 48];
    parent.append(s('line', {
      class: 'stop-line', x1: Math.min(...xs) - 1, x2: Math.max(...xs) + 1,
      y1: Y(site.stop_line_y), y2: Y(site.stop_line_y),
    }));
  }

  const nodesG = s('g', { class: 'nodes' });
  for (const [id, n] of Object.entries(nodes)) {
    nodesG.append(s('circle', { class: 'node', cx: n.xy[0], cy: Y(n.xy[1]), r: 1.3 }));
    if (labels) {
      const right = n.xy[0] > 60;
      nodesG.append(s('text', {
        class: 'node-label', x: n.xy[0] + (right ? 2.2 : -2.2), y: Y(n.xy[1]) + 0.8,
        'text-anchor': right ? 'start' : 'end',
      }, id));
    }
  }
  parent.append(nodesG);

  const handles = { edgeEls, zoneEls, gutter: null, labelPos: {} };
  if (labels) {
    const lab = s('g', { class: 'labels' });
    // Zone labels are callouts: a short leader line from the zone edge to a label in a free gutter beside the lane,
    // so no label sits on the lane, the vehicles or the crossing. The blocked lane and its tag go on the left,
    // everything else on the right. Labels in one gutter are stacked so they never overlap.
    const boxOf = (z) => {
      const xs = z.polygon.map((p) => p[0]);
      const ys = z.polygon.map((p) => Y(p[1]));
      return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
    };
    const entries = Object.entries((site && site.zones) || {}).map(([id, z]) => {
      const b = boxOf(z);
      const text = typeof z.label === 'string' && z.label.trim()
        ? z.label.trim().replace(/^(\S)\s{2,}/, '$1 \u00B7 ').replace(/\s+/g, ' ')
        : (ZONE_LABEL[id] || id);
      const lines = wrapWords(text, 11);
      const note = z.never_alerts ? 'never alerts' : null;
      const rows = lines.length + (note ? 1 : 0) + (id === 'queue_zone' ? 1 : 0); // queue_zone reserves a row for "N queued"
      return { id, z, b, lines, note, rows, h: rows * 3.4 + 1.6, side: z.role === 'blocked_lane' ? 'left' : 'right', cy: (b.y0 + b.y1) / 2 };
    });
    const mainX = entries.filter((e) => e.id !== 'handover_zone');
    const allX = entries.length ? entries : [];
    const laneX0 = mainX.length ? Math.min(...mainX.map((e) => e.b.x0)) : 38;
    const laneX1 = mainX.length ? Math.max(...mainX.map((e) => e.b.x1)) : 48;
    const gutter = {
      left: (allX.length ? Math.min(...allX.map((e) => e.b.x0)) : laneX0) - 4.5,
      right: (allX.length ? Math.max(...allX.map((e) => e.b.x1)) : laneX1) + 2.6,
    };
    handles.gutter = gutter;
    for (const side of ['left', 'right']) {
      const col = entries.filter((e) => e.side === side).sort((a, c) => a.cy - c.cy);
      let floor = -Infinity;
      for (const e of col) {
        e.ly = Math.max(e.cy, floor + e.h / 2 + 0.8); // centre of the label block
        floor = e.ly + e.h / 2;
      }
    }
    for (const e of entries) {
      const lx = e.side === 'left' ? gutter.left : gutter.right;
      const ax = e.side === 'left' ? e.b.x0 : e.b.x1;
      const anchor = e.side === 'left' ? 'end' : 'start';
      const top = e.ly - e.h / 2 + 3.2; // first baseline
      const g = s('g', { class: `callout callout--${e.id}` });
      g.append(
        s('polyline', { class: 'callout__line', points: `${ax},${e.cy} ${e.side === 'left' ? lx + 0.8 : lx - 0.8},${e.ly - e.h / 2 + 2.2}` }),
        s('circle', { class: 'callout__dot', cx: ax, cy: e.cy, r: 0.7 }));
      const t = s('text', { class: `zone-label zone-label--${e.id}`, x: lx, y: top, 'text-anchor': anchor });
      e.lines.forEach((ln, i) => t.append(s('tspan', { x: lx, dy: i === 0 ? 0 : 3.4 }, ln)));
      if (e.note) t.append(s('tspan', { x: lx, dy: 3.4, class: 'zone-label__note' }, e.note));
      g.append(t);
      lab.append(g);
      handles.labelPos[e.id] = { x: lx, y: top + (e.lines.length + (e.note ? 1 : 0)) * 3.4, anchor };
    }
    for (const e of graph.edges || []) {
      const a = nodes[e.from] && nodes[e.from].xy;
      const b = nodes[e.to] && nodes[e.to].xy;
      if (!a || !b) continue;
      const vertical = Math.abs(a[0] - b[0]) < Math.abs(a[1] - b[1]);
      const mx = (a[0] + b[0]) / 2;
      const inLane = vertical && mx > laneX0 - 1 && mx < laneX1 + 1;
      // an edge that runs along the lane gets its label on the left of the road, near its start, off the vehicles
      const frac = inLane ? (e.id === 'main' ? 0.1 : 0.45) : 0.5;
      const px = a[0] + (b[0] - a[0]) * frac;
      const py = a[1] + (b[1] - a[1]) * frac;
      lab.append(s('text', {
        class: 'edge-label', x: inLane ? px - 3.6 : vertical ? px + 3.6 : px, y: Y(py) + (vertical ? 0.8 : -3.2),
        'text-anchor': inLane ? 'end' : vertical ? 'start' : 'middle',
      }, e.id));
    }
    parent.append(lab);
  }
  return handles;
}

// ---------- geometry helpers ----------

function polyLength(pts) {
  let len = 0;
  for (let i = 1; i < pts.length; i++) len += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  return len;
}

function pointAt(pts, frac) {
  const target = polyLength(pts) * frac;
  let run = 0;
  for (let i = 1; i < pts.length; i++) {
    const seg = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    if (run + seg >= target && seg > 0) {
      const t = (target - run) / seg;
      return { x: pts[i - 1][0] + t * (pts[i][0] - pts[i - 1][0]), y: pts[i - 1][1] + t * (pts[i][1] - pts[i - 1][1]), vertical: Math.abs(pts[i][0] - pts[i - 1][0]) < Math.abs(pts[i][1] - pts[i - 1][1]) };
    }
    run += seg;
  }
  const last = pts[pts.length - 1];
  return { x: last[0], y: last[1], vertical: false };
}

/** Text with a white backing box. lines: array of strings. rotate: vertical text (reads upward). */
function labelBox(parent, x, y, lines, { anchor = 'start', cls = '', rotate = false } = {}) {
  const g = s('g', { class: `map-label ${cls}`.trim() });
  const rect = s('rect', { class: 'map-label__bg', rx: 0.8 });
  const text = s('text', { class: 'map-label__text', 'text-anchor': anchor });
  lines.forEach((ln, i) => {
    text.append(s('tspan', { x: 0, y: i * 3.5, class: i === 0 ? 'map-label__head' : '' }, ln));
  });
  g.append(rect, text);
  g.setAttribute('transform', rotate ? `translate(${x} ${Y(y)}) rotate(-90)` : `translate(${x} ${Y(y)})`);
  parent.append(g);
  let box = null;
  try { box = text.getBBox(); } catch { box = null; }
  if (!box || !box.width) {
    const w = Math.max(...lines.map((l) => l.length)) * 1.9;
    const bx = anchor === 'end' ? -w : anchor === 'middle' ? -w / 2 : 0;
    box = { x: bx, y: -3, width: w, height: lines.length * 3.5 + 1 };
  }
  rect.setAttribute('x', box.x - 1);
  rect.setAttribute('y', box.y - 0.6);
  rect.setAttribute('width', box.width + 2);
  rect.setAttribute('height', box.height + 1.2);
  return g;
}

function reasonEdge(reason) {
  const m = /\bon\s+([A-Za-z0-9_]+)/.exec(String(reason || ''));
  return m ? m[1] : null;
}

// ---------- live map ----------

export function createMap(svg) {
  let site = null;
  let config = {};
  let nodesById = {};
  let L = null; // layers
  let handles = null;
  const veh = new Map();
  let divKey = '';
  let blockKey = '';

  function routePoints(r) {
    if (!r) return null;
    if (Array.isArray(r.polyline) && r.polyline.length > 1) return r.polyline;
    if (Array.isArray(r.nodes)) {
      const pts = r.nodes.map((id) => nodesById[id] && nodesById[id].xy).filter(Boolean);
      if (pts.length > 1) return pts;
    }
    return null;
  }

  // The contract gives rejected routes as {route, reason} only. Rebuild the path
  // from the road graph: edges whose id starts with the route's first letter
  // (west -> w1..w4, east -> e1..e4).
  function deriveRoute(name) {
    const letter = String(name || '').charAt(0).toLowerCase();
    if (!letter || !site) return null;
    const edges = (site.road_graph.edges || [])
      .filter((e) => new RegExp(`^${letter}\\d+$`).test(e.id))
      .sort((a, b) => parseInt(a.id.slice(1), 10) - parseInt(b.id.slice(1), 10));
    if (!edges.length) return null;
    const pts = [];
    edges.forEach((e, i) => {
      const a = nodesById[e.from] && nodesById[e.from].xy;
      const b = nodesById[e.to] && nodesById[e.to].xy;
      if (!a || !b) return;
      if (i === 0) pts.push(a);
      pts.push(b);
    });
    return pts.length > 1 ? pts : null;
  }

  function setSite(siteData, cfg) {
    site = siteData;
    config = cfg || {};
    nodesById = (site.road_graph && site.road_graph.nodes) || {};
    clear(svg);
    svg.setAttribute('viewBox', `${VIEW.x} ${VIEW.y} ${VIEW.w} ${VIEW.h}`);
    ensureDefs(svg);
    svg.append(s('rect', { class: 'map-bg', x: VIEW.x, y: VIEW.y, width: VIEW.w, height: VIEW.h }));
    const siteG = s('g', { class: 'site' });
    handles = drawSite(svg, siteG, site, { labels: true });
    L = {
      site: siteG,
      blocked: s('g', { class: 'blocked-layer', hidden: true }),
      div: s('g', { class: 'div-layer' }),
      veh: s('g', { class: 'veh-layer' }),
      marker: s('g', { class: 'marker-layer' }),
      note: s('text', { class: 'map-note', x: VIEW.x + VIEW.w - 2, y: VIEW.y + VIEW.h - 2.5, 'text-anchor': 'end' }, ''),
    };
    svg.append(siteG, L.blocked, L.div, L.veh, L.marker, L.note);

    // blocked-lane overlay, built once and shown only for INCIDENT or RESPONSE
    const az = site.zones && site.zones.access_zone;
    if (az) {
      L.blocked.append(s('polygon', { class: 'blocked-fill', points: az.polygon.map(P).join(' ') }));
      L.blocked.append(s('polygon', { class: 'blocked-outline', points: az.polygon.map(P).join(' ') }));
    }
    const mainEdge = (site.road_graph.edges || []).find((e) => e.id === 'main');
    if (mainEdge) {
      const a = nodesById[mainEdge.from].xy;
      const b = nodesById[mainEdge.to].xy;
      L.blocked.prepend(s('line', { class: 'blocked-road', x1: a[0], y1: Y(a[1]), x2: b[0], y2: Y(b[1]) }));
    }
    L.blockedTag = s('g', { class: 'blocked-tag' });
    L.blocked.append(L.blockedTag);
    // live queue count under the queue label: read from snapshot.approach.queue_len, hidden when absent
    const qp = handles.labelPos.queue_zone;
    L.queueCount = qp ? s('text', { class: 'zone-label zone-label__count', x: qp.x, y: qp.y, 'text-anchor': qp.anchor, hidden: true }, '') : null;
    if (L.queueCount) svg.append(L.queueCount);
    veh.clear();
    divKey = '';
    blockKey = '';
  }

  function vehClass(speed) {
    if (!isNum(speed)) return 'veh--unknown';
    const still = isNum(config.stationary_speed_kmh) ? config.stationary_speed_kmh : 2;
    const slow = (config.slowdown_ratio || 0.5) * (config.baseline_speed_kmh || 31);
    if (speed <= still) return 'veh--stopped';
    if (speed < slow) return 'veh--slow';
    return 'veh--moving';
  }

  function updateVehicles(list) {
    const seen = new Set();
    for (const v of list || []) {
      if (!isNum(v.x) || !isNum(v.y)) continue;
      const id = String(v.track_id);
      seen.add(id);
      let g = veh.get(id);
      if (!g) {
        g = s('g', { class: 'veh' },
          s('title', {}, ''),
          // shape and size carry speed as well as colour: small circle moving, diamond slow, large square stopped
          s('circle', { class: 'veh__dot', r: 1.5 }),
          s('path', { class: 'veh__dia', d: 'M0 -2.7L2.7 0L0 2.7L-2.7 0Z' }),
          s('rect', { class: 'veh__box', x: -1.9, y: -1.9, width: 3.8, height: 3.8, rx: 0.4 }));
        L.veh.append(g);
        veh.set(id, g);
      }
      g.style.transform = `translate(${v.x}px, ${Y(v.y)}px)`;
      // a stop inside the handover bay keeps its square shape (it is stopped) but not the alarm colour
      g.setAttribute('class', `veh ${vehClass(v.speed_kmh)}${v.zone === 'handover_zone' ? ' veh--handover' : ''}`);
      const spd = isNum(v.speed_kmh) ? `${v.speed_kmh.toFixed(1)} km/h` : 'speed n/a';
      const t = g.firstChild;
      const label = `Vehicle ${v.track_id}, ${spd}${v.zone ? ', ' + v.zone : ''}`;
      if (t.textContent !== label) t.textContent = label;
    }
    for (const [id, g] of veh) {
      if (!seen.has(id)) { g.remove(); veh.delete(id); }
    }
  }

  function drawDiversion(div, approved) {
    clear(L.div);
    if (!div) return;
    const rejected = div.rejected || [];
    for (const rej of rejected) {
      const pts = routePoints(rej) || deriveRoute(rej.route);
      const edgeId = reasonEdge(rej.reason);
      const edge = (site.road_graph.edges || []).find((e) => e.id === edgeId);
      if (pts) {
        L.div.append(s('polyline', { class: 'div-rejected', points: pts.map(P).join(' ') }));
      }
      let anchor = null;
      if (edge && nodesById[edge.from] && nodesById[edge.to]) {
        const a = nodesById[edge.from].xy;
        const b = nodesById[edge.to].xy;
        anchor = pointAt([a, b], 0.5);
        L.div.append(s('line', { class: 'div-rejected-hit', x1: a[0], y1: Y(a[1]), x2: b[0], y2: Y(b[1]) }));
      } else if (pts) {
        anchor = pointAt(pts, 0.5);
      }
      if (anchor) {
        L.div.append(s('g', { class: 'div-x', transform: `translate(${anchor.x} ${Y(anchor.y)})` },
          s('circle', { r: 2.1 }), s('path', { d: 'M-1 -1L1 1M1 -1L-1 1' })));
        const name = String(rej.route || 'route');
        const lines = [`${name.charAt(0).toUpperCase() + name.slice(1)} route rejected`, String(rej.reason || 'no reason given')];
        if (edge && edge.ped_exposure) lines.push(`exposure: ${edge.ped_exposure}`);
        if (anchor.vertical) {
          const off = anchor.x < 50 ? -4.5 - (lines.length - 1) * 3.5 : 4.5 + 3;
          labelBox(L.div, anchor.x + off, anchor.y, lines, { anchor: 'middle', cls: 'map-label--rejected', rotate: true });
        } else {
          labelBox(L.div, anchor.x, anchor.y + 5, lines, { anchor: 'middle', cls: 'map-label--rejected' });
        }
      }
    }
    const prop = div.proposed;
    const pts = routePoints(prop);
    if (prop && pts) {
      L.div.append(s('polyline', { class: `div-proposed${approved ? ' is-approved' : ''}`, points: pts.map(P).join(' ') }));
      const mid = pointAt(pts, 0.55);
      const name = String(prop.route || 'route');
      const lines = [`${approved ? 'Approved' : 'Proposed'}: ${name}`];
      if (isNum(prop.length_m)) lines.push(`${prop.length_m} m`);
      // labels sit on the open side of the line; a route on the far left needs its label to the right so it stays inside the viewBox
      const right = mid.x >= 50 || mid.x < 20;
      const dy = mid.x < 20 ? -22 : 0; // keep clear of the BLOCKED tag, the lane label and the crossing label on the lane's left
      labelBox(L.div, mid.x + (right ? 3.2 : -3.2), mid.y + dy, lines, { anchor: right ? 'start' : 'end', cls: 'map-label--proposed' });
    }
  }

  function update(snap) {
    if (!site || !snap) return;
    const state = snap.state;
    svg.dataset.state = state || '';
    updateVehicles(snap.vehicles);

    const inc = snap.incident;
    const blocked = !!inc && (state === 'INCIDENT' || state === 'RESPONSE');
    const bKey = blocked ? `1|${inc.id}|${inc.location && inc.location.x}|${inc.location && inc.location.y}` : '0';
    if (bKey !== blockKey) {
      blockKey = bKey;
      L.blocked.toggleAttribute('hidden', !blocked);
      clear(L.marker);
      clear(L.blockedTag);
      if (blocked) {
        const loc = inc.location;
        if (loc && isNum(loc.x) && isNum(loc.y)) {
          L.marker.append(s('g', { class: 'inc-marker', transform: `translate(${loc.x} ${Y(loc.y)})` },
            s('circle', { class: 'inc-marker__ring', r: 3 }),
            s('circle', { class: 'inc-marker__core', r: 1.6 }),
            s('path', { class: 'inc-marker__x', d: 'M-0.8 -0.8L0.8 0.8M0.8 -0.8L-0.8 0.8' })));
        }
        // callout in the left gutter, above the lane label, with a leader line to the stopped vehicle
        const gx = handles.gutter ? handles.gutter.left : 33;
        const ty = 64; // site metres, so the tag sits at svg y 36
        const ex = loc && isNum(loc.x) ? loc.x - 3.2 : 40;
        const ey = loc && isNum(loc.y) ? Y(loc.y) : 50;
        L.blockedTag.append(s('polyline', { class: 'callout__line callout__line--blocked', points: (gx + 0.8) + ',' + Y(ty) + ' ' + ex + ',' + ey }));
        labelBox(L.blockedTag, gx, ty, ['BLOCKED', inc.id || ''].filter(Boolean), { anchor: 'end', cls: 'map-label--blocked' });
      }
    }
    // zone emphasis for WATCH and UNVERIFIED (outline + dash, not colour only). A stop in the handover
    // bay is WATCH too, but the lane is not the subject then: the bay is outlined, not amber.
    const atBay = state === 'WATCH' && snap.guard === 'handover_zone';
    for (const [id, el] of handles.zoneEls) {
      if (id === 'access_zone') el.setAttribute('data-flag', atBay ? '' : state === 'WATCH' ? 'watch' : state === 'UNVERIFIED' ? 'unverified' : '');
      if (id === 'handover_zone') el.setAttribute('data-flag', atBay ? 'watching' : '');
    }

    const div = blocked && inc.diversion ? inc.diversion : null;
    const dKey = JSON.stringify([div, state]);
    if (dKey !== divKey) {
      divKey = dKey;
      drawDiversion(div, !!(div && div.approved));
    }
    if (L.queueCount) {
      const q = snap.approach && isNum(snap.approach.queue_len) ? snap.approach.queue_len : null;
      L.queueCount.toggleAttribute('hidden', q === null);
      const qt = q === null ? '' : `${q} queued`;
      if (L.queueCount.textContent !== qt) L.queueCount.textContent = qt;
    }
    const note = snap.label ? `${snap.label} replay` : '';
    if (L.note.textContent !== note) L.note.textContent = note;
  }

  return { setSite, update, hasSite: () => !!site };
}
