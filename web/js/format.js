// format.js: tiny DOM helpers and formatting shared by every page.
// Server text is only ever inserted with textContent, never innerHTML.

const SVG_NS = 'http://www.w3.org/2000/svg';

function make(ns) {
  return function el(tag, attrs, ...children) {
    const node = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') node.setAttribute('class', v);
        else if (k === 'text') node.textContent = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  };
}

export const h = make(null);
export const s = make(SVG_NS);

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

/** Visible em dash with a screen-reader "n/a". Used for every null metric. */
export function na() {
  const n = h('span', { class: 'na', title: 'n/a: no measurement yet' }, '\u2014');
  n.append(h('span', { class: 'sr-only' }, ' n/a'));
  return n;
}

/** Number (or n/a node) with optional unit. Never fabricates a value. */
export function numNode(v, digits = 1, unit = '') {
  if (!isNum(v)) return na();
  const frag = document.createDocumentFragment();
  frag.append(document.createTextNode(v.toFixed(digits)));
  if (unit) frag.append(h('span', { class: 'unit' }, ' ' + unit));
  return frag;
}

export function fmt(v, digits = 1) {
  return isNum(v) ? v.toFixed(digits) : null;
}

export function fmtT(sec) {
  return isNum(sec) ? `t+${sec.toFixed(1)}s` : null;
}

export function fmtXY(loc) {
  if (!loc || !isNum(loc.x) || !isNum(loc.y)) return null;
  return `x ${loc.x.toFixed(1)}, y ${loc.y.toFixed(1)}`;
}

export function titleCase(s0) {
  return String(s0 ?? '').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
}

export function median(values) {
  const a = values.filter(isNum).sort((x, y) => x - y);
  if (!a.length) return null;
  const m = a.length >> 1;
  return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
}

export function clamp01(v) {
  return isNum(v) ? Math.max(0, Math.min(1, v)) : 0;
}

/** Evidence URIs may be "/evidence/x.jpg" or "evidence/x.jpg". */
export function evidenceUrl(uri, base = '') {
  if (typeof uri !== 'string' || !uri) return null;
  if (/^(https?:|data:image\/)/i.test(uri)) return uri;
  return base + (uri.startsWith('/') ? uri : '/' + uri);
}

// Status language (docs/DESIGN.md): colour + icon shape + word + one-line explanation.
// `text` is the static fallback; panels.js builds a data-backed line where it can.
export const STATE_META = {
  NORMAL: { cls: 'normal', shape: 'circle', title: 'Normal', text: 'Traffic flowing. Lanes available.' },
  WATCH: { cls: 'watch', shape: 'diamond', title: 'Watching', text: 'Short stop, small queue. Not raising an advisory.' },
  UNVERIFIED: { cls: 'unverified', shape: 'triangle', title: 'Needs confirmation', text: 'An input is stale or conflicts with another. Nothing goes to marshals until a human confirms.' },
  INCIDENT: { cls: 'incident', shape: 'square', title: 'Incident', text: 'Access lane looks blocked and the queue is building.' },
  RESPONSE: { cls: 'response', shape: 'arrow', title: 'Responding', text: 'Diversion approved. Marshals dispatched.' },
  CLEARED: { cls: 'cleared', shape: 'check', title: 'Cleared', text: 'Lane reopened. Incident closed.' },
};

// Inline SVG icons (16 x 16 box). Solid shapes fill with currentColor, line shapes stroke with it.
const ICONS = {
  circle: ['fill', 'M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2Z'],
  diamond: ['fill', 'M8 1.2 14.8 8 8 14.8 1.2 8Z'],
  triangle: ['fill', 'M8 1.8 15 14H1Z'],
  square: ['fill', 'M3.2 2h9.6A1.2 1.2 0 0 1 14 3.2v9.6a1.2 1.2 0 0 1-1.2 1.2H3.2A1.2 1.2 0 0 1 2 12.8V3.2A1.2 1.2 0 0 1 3.2 2Z'],
  arrow: ['line', 'M2 8h11M8.5 3.5 13 8l-4.5 4.5'],
  check: ['line', 'M2.5 8.6 6.4 12.5 13.6 3.8'],
  cross: ['line', 'M3.5 3.5l9 9M12.5 3.5l-9 9'],
  ring: ['line', 'M8 2.6a5.4 5.4 0 1 0 0 10.8A5.4 5.4 0 0 0 8 2.6Z'],
  play: ['fill', 'M4 2.5v11L13 8Z'],
  stop: ['fill', 'M3.5 3.5h9v9h-9Z'],
  pause: ['line', 'M5.4 3v10M10.6 3v10'],
};

export function icon(name, size = 16, cls = '') {
  const [kind, d] = ICONS[name] || ICONS.ring;
  const attrs = {
    viewBox: '0 0 16 16', width: size, height: size, class: `icon icon--${name} ${cls}`.trim(),
    'aria-hidden': 'true', focusable: 'false',
  };
  const path = kind === 'fill'
    ? s('path', { d, fill: 'currentColor' })
    : s('path', { d, fill: 'none', stroke: 'currentColor', 'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
  return s('svg', attrs, path);
}

/** Signal-strength style bars, level 1 to 3 filled. A different shape family from the status icons. */
export function urgencyBars(level, size = 16) {
  const svg = s('svg', { viewBox: '0 0 16 16', width: size, height: size, class: 'icon icon--bars', 'aria-hidden': 'true', focusable: 'false' });
  [[1, 9], [6, 5.5], [11, 2]].forEach(([x, y], i) => {
    svg.append(s('rect', { x, y, width: 4, height: 14 - y, rx: 0.8, fill: i < level ? 'currentColor' : 'none', stroke: 'currentColor', 'stroke-width': 1.2 }));
  });
  return svg;
}

// Evidence tier (CONTRACT_v1.1 section 1). The word always goes with the code.
export const TIER_WORD = { T3: 'simulation', T2: 'staged test', T1: 'real footage' };
export function tierText(tier) {
  if (typeof tier !== 'string' || !tier) return null;
  return TIER_WORD[tier] ? `${tier} ${TIER_WORD[tier]}` : tier;
}

/** 'stale' or 'lost' when the feed block says so, else null. Absent or ok means nothing is shown. */
export function feedFault(feed) {
  return feed && (feed.status === 'stale' || feed.status === 'lost') ? feed.status : null;
}

export function viaText(via) {
  if (via === 'queue') return 'Raised via queue';
  if (via === 'bypass') return 'Raised via bypass: vehicles steering around';
  if (via === 'prolonged') return 'Raised via prolonged stop: stationary longer than a drop-off takes';
  return via ? `Raised via ${via}` : null;
}

/** Guards whose text is a full sentence on its own, not a reason a guard held an advisory back. */
export const GUARD_PLAIN = new Set(['handover_zone']);

export const GUARD_TEXT = {
  handover_zone: 'Patient handover spot: shown, never alerts. The guard judges intent.',
  signal_phase: 'Red light: queue expected to clear next cycle',
  dwell_and_queue: 'Short stop with a small queue: watching',
  stale_or_conflict: 'Input stale or conflicting: needs human confirmation',
  crossing_risk: 'Route rejected: pedestrian crossing risk',
};

export const URGENCY_META = {
  high: { label: 'High', level: 3, cls: 'high' },
  medium: { label: 'Medium', level: 2, cls: 'medium' },
  low: { label: 'Low', level: 1, cls: 'low' },
};

export const STATUS_META = {
  fresh: { shape: 'circle', label: 'Fresh', cls: 'fresh' },
  stale: { shape: 'triangle', label: 'Stale', cls: 'stale' },
  conflict: { shape: 'cross', label: 'Conflict', cls: 'conflict' },
};

export function isSynthetic(label) {
  return /synthetic/i.test(String(label ?? ''));
}
