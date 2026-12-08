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

export const STATE_META = {
  NORMAL: {
    cls: 'normal', icon: '\u2713', title: 'Normal',
    text: 'Traffic is moving near its baseline and all lanes are open. No action needed.',
  },
  WATCH: {
    cls: 'watch', icon: '\u25C9', title: 'Watch',
    text: 'A vehicle has stopped in the access lane, but it may be routine. No advisory has been raised. Keep an eye on it.',
  },
  UNVERIFIED: {
    cls: 'unverified', icon: '?', title: 'Unverified',
    text: 'An input is stale or conflicts with another. Nothing is sent to marshals. A human must confirm before any advisory.',
  },
  INCIDENT: {
    cls: 'incident', icon: '\u26A0', title: 'Incident',
    text: 'The access lane looks blocked and the queue is building. Check the evidence, then confirm or dismiss.',
  },
  RESPONSE: {
    cls: 'response', icon: '\u2691', title: 'Response',
    text: 'The operator is coordinating the response: diversion and marshals.',
  },
  CLEARED: {
    cls: 'cleared', icon: '\u2713', title: 'Cleared',
    text: 'Clearance was confirmed on site and the lane is open again.',
  },
};

export const GUARD_TEXT = {
  signal_phase: 'Red light: queue expected to clear next cycle',
  dwell_and_queue: 'Short stop with a small queue: watching',
  stale_or_conflict: 'Input stale or conflicting: needs human confirmation',
  crossing_risk: 'Route rejected: pedestrian crossing risk',
};

export const URGENCY_META = {
  high: { label: 'High', marks: '\u25B2\u25B2\u25B2', cls: 'high' },
  medium: { label: 'Medium', marks: '\u25B2\u25B2', cls: 'medium' },
  low: { label: 'Low', marks: '\u25B2', cls: 'low' },
};

export const STATUS_META = {
  fresh: { icon: '\u25CF', label: 'Fresh', cls: 'fresh' },
  stale: { icon: '\u25D4', label: 'Stale', cls: 'stale' },
  conflict: { icon: '\u26A0', label: 'Conflict', cls: 'conflict' },
};

export function isSynthetic(label) {
  return /synthetic/i.test(String(label ?? ''));
}
