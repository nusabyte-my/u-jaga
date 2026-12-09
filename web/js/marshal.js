// marshal.js: mobile page for ground marshals. Polls /api/marshal every second.

import { getJSON, postJSON } from './api.js';
import { h, s, clear, isNum, fmtXY, titleCase, URGENCY_META, isSynthetic, urgencyBars } from './format.js';
import { drawSite } from './map.js';

const $ = (id) => document.getElementById(id);

let site = null;
let siteId = null; // id of the site drawn in the preview; the active site can change when a scenario from another route starts
let siteTried = 0;
let tick = 0;
let lastKey = '';
let last = null;
let ackBusy = false;
let online = false;

const ACK_ORDER = ['en_route', 'on_scene', 'lane_clear'];
const ACK_NEXT = {
  en_route: 'Acknowledge \u00B7 En route',
  on_scene: 'Arrived \u00B7 On scene',
  lane_clear: 'Report lane clear',
};

// Direction as an inline SVG arrow (rotation in degrees, 0 = up). No glyph fonts.
function arrowFor(text) {
  const t = String(text).toLowerCase();
  let node;
  // priority: u-turn, left, right, east, west, south, north, then arrive/stop as a dot
  let deg = null;
  if (/\bleft\b/.test(t)) deg = 270;
  else if (/\bright\b/.test(t) || /\beast\b/.test(t)) deg = 90;
  else if (/\bwest\b/.test(t)) deg = 270;
  else if (/\bsouth\b/.test(t)) deg = 180;
  else if (/\bnorth\b/.test(t)) deg = 0;
  const stroke = { fill: 'none', stroke: 'currentColor', 'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
  if (/u-?turn/.test(t)) node = s('path', { d: 'M5 14V7a3.5 3.5 0 0 1 7 0v3M9 7.5l3 3 3-3', ...stroke });
  else if (deg === null && /arrive|destination|stop/.test(t)) node = s('circle', { cx: 8, cy: 8, r: 4.5, fill: 'currentColor' });
  else node = s('path', { d: 'M8 14V3M3.5 7.5 8 3l4.5 4.5', ...stroke, transform: `rotate(${deg || 0} 8 8)` });
  return s('svg', { viewBox: '0 0 16 16', width: 32, height: 32, class: 'm-arrow', 'aria-hidden': 'true', focusable: 'false' }, node);
}

function setConn(ok) {
  online = ok;
  const el = $('m-conn');
  el.className = `conn conn--${ok ? 'live' : 'down'}`;
  $('m-conn-text').textContent = ok ? 'Live' : 'Offline';
  $('m-offline').hidden = ok;
  $('m-main').classList.toggle('is-dim', !ok);
  if (last) renderAckBar(last);
}

function renderAckBar(m) {
  const bar = $('m-ack-bar');
  const btn = $('m-ack-btn');
  const msg = $('m-ack-msg');
  if (!bar || !btn) return;
  const active = !!(m && m.active);
  bar.hidden = !active;
  document.body.classList.toggle('has-ack-bar', active);
  if (!active) return;

  const cur = m.marshal_status || null;
  const curIdx = cur ? ACK_ORDER.indexOf(cur) : -1;
  const nextStatus = ACK_ORDER[curIdx + 1] || null;

  for (const li of bar.querySelectorAll('[data-mstep]')) {
    const idx = ACK_ORDER.indexOf(li.dataset.mstep);
    li.dataset.state = idx <= curIdx ? 'done' : idx === curIdx + 1 ? 'next' : 'pending';
  }

  btn.dataset.nextStatus = nextStatus || '';
  btn.setAttribute('aria-busy', ackBusy ? 'true' : 'false');
  if (!nextStatus) {
    btn.disabled = true;
    btn.className = 'btn btn--big m-ack-btn m-ack-btn--done';
    btn.textContent = 'Lane clear reported';
    msg.hidden = false;
    msg.textContent = 'Sent to operator console. Waiting for operator clearance.';
  } else {
    btn.disabled = ackBusy || !online;
    btn.className = 'btn btn--primary btn--big m-ack-btn';
    btn.textContent = ACK_NEXT[nextStatus];
    if (!online) {
      msg.hidden = false;
      msg.textContent = 'Offline — reconnect to send status update.';
    } else if (!ackBusy && !msg.dataset.err) {
      msg.hidden = true;
    }
  }
}

function preview(m) {
  const svg = $('m-preview');
  clear(svg);
  const line = (m.route && Array.isArray(m.route.polyline) ? m.route.polyline : []).filter((p) => Array.isArray(p) && isNum(p[0]) && isNum(p[1]));
  const stands = (m.stand_points || []).filter((p) => isNum(p.x) && isNum(p.y));
  const loc = m.location && isNum(m.location.x) && isNum(m.location.y) ? m.location : null;
  const pts = [...line, ...stands.map((p) => [p.x, p.y])];
  if (loc) pts.push([loc.x, loc.y]);
  if (!pts.length) {
    svg.setAttribute('viewBox', '0 0 100 30');
    svg.append(s('text', { x: 50, y: 17, 'text-anchor': 'middle', class: 'map-note' }, 'No route preview available'));
    return;
  }
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => 100 - p[1]);
  const pad = 12;
  let x0 = Math.min(...xs) - pad;
  let x1 = Math.max(...xs) + pad;
  let y0 = Math.min(...ys) - pad;
  let y1 = Math.max(...ys) + pad;
  // keep a sensible aspect for tall or wide routes
  const w = Math.max(x1 - x0, 40);
  const hgt = Math.max(y1 - y0, 40);
  x1 = x0 + w;
  y1 = y0 + hgt;
  svg.setAttribute('viewBox', `${x0} ${y0} ${w} ${hgt}`);
  const fs = Math.max(w, hgt) / 16;
  svg.append(s('rect', { class: 'map-bg', x: x0, y: y0, width: w, height: hgt }));
  const g = s('g', { class: 'site site--faint' });
  if (site) drawSite(svg, g, site, { labels: false });
  svg.append(g);
  if (line.length > 1) {
    svg.append(s('polyline', { class: 'm-route-line', points: line.map((p) => `${p[0]},${100 - p[1]}`).join(' '), style: `stroke-width:${fs * 0.34}px` }));
    const a = line[0];
    const b = line[line.length - 1];
    svg.append(s('circle', { class: 'm-start', cx: a[0], cy: 100 - a[1], r: fs * 0.42 }));
    svg.append(s('text', { class: 'm-pin-text', x: a[0], y: 100 - a[1] + fs * 0.3, 'text-anchor': 'middle', style: `font-size:${fs * 0.8}px` }, 'S'));
    svg.append(s('rect', { class: 'm-end', x: b[0] - fs * 0.42, y: 100 - b[1] - fs * 0.42, width: fs * 0.84, height: fs * 0.84, rx: fs * 0.1 }));
  }
  if (loc) {
    svg.append(s('g', { class: 'inc-marker', transform: `translate(${loc.x} ${100 - loc.y})` },
      s('circle', { class: 'inc-marker__core', r: fs * 0.5 }),
      s('path', { class: 'inc-marker__x', d: `M${-fs * 0.25} ${-fs * 0.25}L${fs * 0.25} ${fs * 0.25}M${fs * 0.25} ${-fs * 0.25}L${-fs * 0.25} ${fs * 0.25}` })));
  }
  stands.forEach((p, i) => {
    svg.append(s('circle', { class: 'm-stand-pin', cx: p.x, cy: 100 - p.y, r: fs * 0.55 }));
    svg.append(s('text', { class: 'm-pin-text', x: p.x, y: 100 - p.y + fs * 0.3, 'text-anchor': 'middle', style: `font-size:${fs * 0.8}px` }, String(i + 1)));
  });
  svg.setAttribute('aria-label', `Route preview: ${line.length > 1 ? 'route in orange' : 'no route'}, ${stands.length} stand point${stands.length === 1 ? '' : 's'}`);
}

/** One-line summary first; the full text sits behind "Details" only when there is more than that line. */
function splitBrief(text) {
  const t = typeof text === 'string' ? text.trim() : '';
  if (!t) return { sum: 'No brief provided. Ask the operator.', more: '' };
  // The SYNTHETIC chip is in the page header; the label stays at the top of the details so it is never lost.
  const LABEL = /^SYNTHETIC DATA\.\s*/;
  const lines = t.split('\n');
  const labelled = LABEL.test(lines[0]);
  const first = lines[0].replace(LABEL, '').trim();
  const rest = lines.slice(1).join('\n').trim();
  const lead = labelled ? 'SYNTHETIC DATA.' : '';
  const more = (extra) => [lead, extra].filter(Boolean).join('\n');
  if (!first) return { sum: lines.find((l) => l.trim()) || t, more: more(rest) };
  if (first.length > 160) return { sum: first.slice(0, 157).trimEnd() + '...', more: more([first, rest].filter(Boolean).join('\n')) };
  return { sum: first, more: rest ? more(rest) : '' };
}

function setBrief(text) {
  const clean = String(text || '').replace(/\b(access_zone|queue_zone|crossing_zone|handover_zone|junction_box)\b/g, (m) => m.replace(/_/g, ' '));
  const b = splitBrief(clean);
  $('m-brief-sum').textContent = b.sum;
  $('m-brief').textContent = b.more;
  $('m-brief-more').hidden = !b.more;
}

function renderActive(m) {
  const um = URGENCY_META[m.urgency] || { label: titleCase(m.urgency || 'unknown'), level: 0, cls: 'unknown' };
  $('m-urgency').className = `m-urgency m-urgency--${um.cls}`;
  clear($('m-urg-marks'));
  $('m-urg-marks').append(urgencyBars(um.level, 36));
  $('m-urg-text').textContent = `${um.label.toUpperCase()} URGENCY`;
  $('m-inc-id').textContent = m.incident_id || '';
  const loc = m.location || {};
  $('m-zone').textContent = titleCase(loc.zone || 'Location not given');
  const xy = fmtXY(loc);
  $('m-xy').textContent = xy || '';
  setBrief(m.brief);

  preview(m);

  const turns = $('m-turns');
  clear(turns);
  const list = (m.route && m.route.turns) || [];
  if (!list.length) turns.append(h('li', { class: 'm-turn m-turn--empty' }, 'No turn-by-turn directions. Ask the operator.'));
  list.forEach((t, i) => {
    turns.append(h('li', { class: 'm-turn' },
      h('span', { class: 'm-turn__n', 'aria-hidden': 'true' }, String(i + 1)),
      h('span', { class: 'm-turn__arrow' }, arrowFor(t)),
      h('span', { class: 'm-turn__text' }, String(t))));
  });

  const stand = $('m-stand');
  clear(stand);
  const sp = m.stand_points || [];
  if (!sp.length) stand.append(h('li', { class: 'm-stand__item' }, 'No stand points given.'));
  sp.forEach((p, i) => {
    stand.append(h('li', { class: 'm-stand__item' },
      h('span', { class: 'm-stand__n', 'aria-hidden': 'true' }, String(i + 1)),
      h('span', { class: 'm-stand__label' }, String(p.label || `Point ${i + 1}`)),
      h('span', { class: 'mono m-stand__xy' }, fmtXY(p) || '')));
  });
}

function render(m) {
  const active = !!(m && m.active);
  $('m-standby').hidden = active;
  $('m-active').hidden = !active;
  document.body.dataset.active = active ? '1' : '0';
  renderAckBar(m);
  if (active) {
    const key = JSON.stringify([m, !!site]);
    if (key !== lastKey) {
      lastKey = key;
      renderActive(m);
    }
  } else {
    lastKey = '';
  }
}

const ackBtn = $('m-ack-btn');
if (ackBtn) {
  ackBtn.addEventListener('click', async () => {
    const nextStatus = ackBtn.dataset.nextStatus;
    if (!nextStatus || ackBusy) return;
    const msg = $('m-ack-msg');
    ackBusy = true;
    delete msg.dataset.err;
    msg.hidden = true;
    renderAckBar(last);
    try {
      await postJSON('/api/marshal/status', { status: nextStatus });
      if (last) last = { ...last, marshal_status: nextStatus };
      msg.hidden = false;
      msg.textContent = 'Status sent to operator console.';
    } catch (err) {
      msg.dataset.err = '1';
      msg.hidden = false;
      msg.textContent = `Could not send status: ${err.message}`;
    } finally {
      ackBusy = false;
      renderAckBar(last);
    }
  });
}

/** Load the active site's geometry for the preview. A failed fetch is retried a few times, then the preview is drawn without it. */
function fetchSite() {
  siteTried += 1;
  getJSON('/api/site').then((d) => {
    site = d.site;
    siteId = d.site_id || null;
    lastKey = '';
    render(last);
  }).catch(() => {});
}

/** The active site changed (a scenario from another route started): drop the old geometry and fetch the new one. */
function followSite(id) {
  if (typeof id !== 'string' || !id || !site || id === siteId) return;
  site = null;
  siteId = null;
  siteTried = 0;
  lastKey = '';
}

async function loop() {
  try {
    const m = await getJSON('/api/marshal', { timeout: 4000 });
    last = m;
    setConn(true);
    $('m-last').textContent = new Date().toLocaleTimeString([], { hour12: false });
    followSite(m && m.site_id);
    render(m);
    if (m && m.active && !site && siteTried < 5) fetchSite();
    if (tick % 3 === 0) {
      getJSON('/api/state').then((st) => {
        $('m-label').hidden = !isSynthetic(st && st.label);
        if (st && typeof st.site_id === 'string' && site && st.site_id !== siteId && siteId) { followSite(st.site_id); render(last); }
        if (st && typeof st.site_id === 'string' && !siteId && site) siteId = st.site_id; // the server sent no site_id with /api/site
      }).catch(() => {});
    }
  } catch {
    setConn(false);
  }
  tick += 1;
  setTimeout(loop, 1000);
}

loop();
