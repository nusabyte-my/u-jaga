// panels.js: render functions for the operator console. Each one is cheap to
// call on every snapshot: it compares a key and only touches the DOM on change.

import {
  h, s, clear, isNum, na, numNode, fmt, fmtT, fmtXY, titleCase, clamp01, evidenceUrl, icon, urgencyBars,
  STATE_META, GUARD_TEXT, URGENCY_META, STATUS_META, isSynthetic,
} from './format.js';
import { BASE } from './api.js';

const $ = (id) => document.getElementById(id);

function changed(el, key) {
  const k = typeof key === 'string' ? key : JSON.stringify(key);
  if (el.__key === k) return false;
  el.__key = k;
  return true;
}

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

// ---------- header ----------

export function renderLabel(snap) {
  const chip = $('label-chip');
  const label = snap && snap.label;
  if (!changed(chip, [label, snap && snap.mode])) return;
  clear(chip);
  if (!snap) {
    chip.className = 'chip chip--pending';
    chip.append('Label pending');
    return;
  }
  if (isSynthetic(label)) {
    chip.className = 'chip chip--synthetic';
    chip.append(icon('diamond', 12, 'chip__icon'), h('strong', {}, 'SYNTHETIC'),
      h('span', { class: 'chip__sub' }, 'simulated data, not live traffic'));
  } else {
    chip.className = 'chip chip--source';
    chip.append(h('strong', {}, String(label || 'UNLABELLED').toUpperCase()),
      h('span', { class: 'chip__sub' }, snap.mode ? `mode: ${snap.mode}` : ''));
  }
  $('mock-chip').hidden = !(snap && snap.mock);
}

export function renderConnection(status, countdownSec) {
  const el = $('conn');
  const text = $('conn-text');
  const cls = status.state === 'live' ? 'live' : status.state === 'connecting' ? 'connecting' : 'down';
  el.className = `conn conn--${cls}`;
  const label = cls === 'live' ? 'Live' : cls === 'connecting' ? 'Connecting' : 'Disconnected';
  setText(text, label);
  const banner = $('offline-banner');
  banner.hidden = cls === 'live';
  const bt = $('offline-text');
  setText(bt, cls === 'connecting' ? 'Connecting to the server\u2026' : 'Disconnected, retrying. Showing the last known data, dimmed.');
  const cd = $('offline-count');
  setText(cd, cls === 'down' && isNum(countdownSec) ? `Next try in ${countdownSec}s` : '');
  document.body.classList.toggle('is-disconnected', cls !== 'live');
}

// ---------- scenario ----------

export function renderScenarioList(list, current) {
  const sel = $('scenario');
  if (!changed(sel, list.map((x) => x.id))) return;
  const prev = sel.value || current;
  clear(sel);
  sel.removeAttribute('aria-invalid');
  delete $('ctl-why').dataset.err;
  if (!list.length) sel.append(h('option', { value: '' }, 'No scenarios available'));
  for (const sc of list) {
    sel.append(h('option', { value: sc.id }, `${sc.id.split('_')[0]} \u00B7 ${sc.title}`));
  }
  if (prev && list.some((x) => x.id === prev)) sel.value = prev;
}

/** Error state for the picker: the list request failed. */
export function renderScenarioError(message) {
  const sel = $('scenario');
  sel.__key = null;
  clear(sel);
  sel.append(h('option', { value: '' }, 'Could not load scenarios'));
  sel.setAttribute('aria-invalid', 'true');
  const el = $('ctl-why');
  el.dataset.err = '1';
  el.hidden = false;
  setText(el, `Scenario list failed to load: ${message}. It reloads when the connection returns.`);
}

/** Tells the operator why Start, Stop or Run eval is paused. Linked with aria-describedby. */
export function renderControlReason(ctx) {
  const el = $('ctl-why');
  if (el.dataset.err) return;
  const reason = !ctx.connected ? 'Start and Stop are paused: the server is disconnected.'
    : ctx.busy ? 'Waiting for the server to answer.'
    : !ctx.hasScenarios ? 'No scenario to start: the list is empty or still loading.'
    : '';
  setText(el, reason);
  el.hidden = !reason;
}

export function renderScenarioStatus(snap) {
  const sc = snap && snap.scenario;
  const text = $('sc-text');
  const bar = $('sc-bar');
  if (!sc) {
    setText(text, 'No scenario running');
    bar.style.width = '0%';
    bar.parentElement.setAttribute('aria-valuenow', '0');
    return;
  }
  const t = isNum(sc.t) ? sc.t.toFixed(1) : '\u2014';
  const d = isNum(sc.duration_s) ? sc.duration_s : '\u2014';
  const run = sc.running ? 'running' : 'stopped';
  setText(text, `${sc.id || 'scenario'} \u00B7 ${run} \u00B7 t ${t} / ${d} s \u00B7 ${isNum(sc.speed) ? sc.speed : '\u2014'}\u00D7`);
  const pct = isNum(sc.t) && isNum(sc.duration_s) && sc.duration_s > 0 ? Math.min(100, (sc.t / sc.duration_s) * 100) : 0;
  bar.style.width = pct.toFixed(1) + '%';
  bar.parentElement.setAttribute('aria-valuenow', String(Math.round(pct)));
  document.body.dataset.running = sc.running ? '1' : '0';
}

// ---------- state banner ----------

// ---------- map empty state ----------

export function renderMapEmpty(snap, hasSite, connected) {
  const el = $('map-empty');
  const sc = snap && snap.scenario;
  const active = !!(sc && (sc.running || snap.state !== 'NORMAL' || (snap.vehicles || []).length));
  let msg = '';
  if (!hasSite) msg = connected ? 'Loading the site map\u2026' : 'Site map not loaded: the server is disconnected.';
  else if (!active) msg = 'No active scenario. Pick one to start.';
  el.hidden = !msg;
  setText(el, msg);
}

// ---------- state banner ----------

function ageText(ms) {
  return isNum(ms) ? `${(ms / 1000).toFixed(1)} s old` : 'age n/a';
}

/** One-line explanation per state, built from the snapshot where the data exists. */
function explainState(state, snap, meta) {
  const inc = snap && snap.incident;
  const sc = snap && snap.scenario;
  if (state === 'INCIDENT' && inc) {
    const parts = [inc.confirmed ? 'Access lane blocked, confirmed.' : 'Access lane looks blocked.'];
    const now = sc && isNum(sc.t) ? sc.t : snap && isNum(snap.ts) ? snap.ts : null;
    if (isNum(now) && isNum(inc.opened_t) && now >= inc.opened_t) parts.push(`Open ${Math.round(now - inc.opened_t)} s.`);
    const q = snap.approach && snap.approach.queue_len;
    if (isNum(q)) parts.push(`${q} ${q === 1 ? 'vehicle' : 'vehicles'} queued.`);
    return parts.join(' ');
  }
  if (state === 'UNVERIFIED') {
    const bad = ((snap && snap.inputs) || []).filter((i) => i.status === 'stale' || i.status === 'conflict');
    if (bad.length) {
      const i = bad[0];
      return `${i.id} is ${i.status === 'conflict' ? 'in conflict with another input' : 'stale'} (${ageText(i.age_ms)}). Nothing goes to marshals until a human confirms.`;
    }
  }
  if (state === 'RESPONSE' && inc) {
    return inc.marshals_dispatched ? 'Diversion approved. Marshals dispatched.' : 'Diversion approved. Marshals not dispatched yet.';
  }
  return meta ? meta.text : 'Waiting for the first snapshot from the server.';
}

/** Second line: what to do next. Empty when nothing is needed. */
function bannerNext(state, snap) {
  const inc = snap && snap.incident;
  if (state === 'WATCH') return 'No action needed. Watch the access lane.';
  if (state === 'UNVERIFIED') return 'Check the input tiles below, then decide.';
  if ((state === 'INCIDENT' || state === 'RESPONSE') && inc) return nextStep(inc);
  return '';
}

export function renderBanner(snap) {
  const root = $('state-banner');
  const state = snap && snap.state;
  const meta = STATE_META[state];
  const text = explainState(state, snap, meta);
  const next = bannerNext(state, snap);
  const guard = snap && snap.guard;
  let guardText = null;
  if (guard) {
    const why = GUARD_TEXT[guard] || titleCase(guard);
    const fresh = state === 'NORMAL' || state === 'WATCH' || state === 'UNVERIFIED';
    guardText = `${fresh ? 'False-alarm guard held back an advisory' : 'Earlier, a false-alarm guard held back an advisory'}: ${why}.`;
  }
  const key = [state, text, next, guardText];
  const time = snap && snap.scenario && isNum(snap.scenario.t) ? fmtT(snap.scenario.t) : snap && isNum(snap.ts) ? fmtT(snap.ts) : '';
  setText($('bn-time'), time || '');
  if (!changed(root, key)) return;
  root.className = `banner banner--${meta ? meta.cls : 'unknown'}`;
  const ic = $('bn-icon');
  clear(ic);
  ic.append(icon(meta ? meta.shape : 'ring', 40));
  setText($('bn-title'), meta ? meta.title : 'Waiting');
  setText($('bn-text'), text);
  const nx = $('bn-next');
  nx.hidden = !next;
  setText(nx, next);
  const g = $('bn-guard');
  g.hidden = !guardText;
  setText(g, guardText || '');
}

// ---------- metrics, approach, inputs ----------

export function renderMetrics(snap) {
  const m = (snap && snap.metrics) || {};
  const key = [m, !!snap];
  const el = $('metrics');
  if (!changed(el, key)) return;
  const put = (id, node) => { const t = $(id); clear(t); t.append(node); };
  put('m-latency', numNode(m.detection_latency_s, 1, 's'));
  put('m-false', numNode(m.false_advisories, 0));
  put('m-rtt', numNode(m.network_rtt_ms, 0, 'ms'));
  put('m-uplink', numNode(m.uplink_mbps, 1, 'Mbps'));
  put('m-net', m.network_label ? document.createTextNode(String(m.network_label)) : na());
}

export function renderApproach(snap, config) {
  const a = (snap && snap.approach) || null;
  const base = isNum(config && config.baseline_speed_kmh) ? config.baseline_speed_kmh : null;
  const key = [a, base];
  const root = $('approach');
  if (!changed(root, key)) return;
  const put = (id, node) => { const t = $(id); clear(t); t.append(node); };
  put('ap-speed', numNode(a && a.speed_kmh, 1, 'km/h'));
  put('ap-base', numNode(a && isNum(a.baseline_kmh) ? a.baseline_kmh : base, 0, 'km/h'));
  put('ap-queue', numNode(a && a.queue_len, 0, 'veh'));
  put('ap-ped', numNode(a && a.pedestrians, 0));
  const sig = a && a.signal;
  if (sig) {
    put('ap-signal', h('span', { class: `signal signal--${String(sig).toLowerCase()}` },
      h('span', { class: 'signal__dot', 'aria-hidden': 'true' }), titleCase(sig)));
  } else {
    put('ap-signal', na());
  }
}

export function renderInputs(snap) {
  const root = $('inputs');
  const list = (snap && snap.inputs) || [];
  if (!changed(root, list)) return;
  clear(root);
  if (!list.length) {
    root.append(h('li', { class: 'empty' }, 'No inputs reported yet.'));
    return;
  }
  for (const i of list) {
    const meta = STATUS_META[i.status] || { shape: 'ring', label: titleCase(i.status || 'unknown'), cls: 'unknown' };
    root.append(h('li', { class: `tile tile--${meta.cls}` },
      h('div', { class: 'tile__head' },
        h('span', { class: 'tile__id' }, String(i.id)),
        h('span', { class: 'tile__kind' }, String(i.kind || ''))),
      h('div', { class: 'tile__age mono' }, isNum(i.age_ms) ? `${Math.round(i.age_ms)} ms` : na(), h('span', { class: 'tile__age-label' }, ' old')),
      h('div', { class: 'tile__status' }, icon(meta.shape, 12), meta.label)));
  }
}

// ---------- timeline ----------

export function renderTimeline(snap) {
  const root = $('timeline');
  const list = (snap && snap.timeline) || [];
  if (!changed(root, list)) return;
  clear(root);
  if (!list.length) {
    root.append(h('li', { class: 'empty' }, 'No events yet.'));
    return;
  }
  for (const e of list.slice().reverse()) {
    root.append(h('li', { class: `tl tl--${e.kind || 'system'}` },
      h('span', { class: 'tl__t mono' }, isNum(e.t) ? e.t.toFixed(1) + 's' : '\u2014'),
      h('span', { class: 'tl__kind' }, String(e.kind || 'event')),
      h('span', { class: 'tl__text' }, String(e.text ?? ''))));
  }
}

// ---------- incident panel ----------

export function legalActions(inc) {
  const none = { confirm: false, dismiss: false, approve_diversion: false, dispatch_marshals: false, clear: false };
  if (!inc) return none;
  const d = inc.diversion || {};
  const confirmed = !!inc.confirmed;
  return {
    confirm: inc.state === 'INCIDENT' && !confirmed,
    dismiss: inc.state === 'INCIDENT' && !confirmed,
    approve_diversion: inc.state === 'INCIDENT' && confirmed && !!d.proposed && !d.approved,
    dispatch_marshals: inc.state === 'RESPONSE' && !!d.approved && !inc.marshals_dispatched,
    clear: inc.state === 'RESPONSE' && !!inc.marshals_dispatched,
  };
}

/** Why an action button is disabled, in one short sentence. Empty string when it is enabled. */
export function whyDisabled(action, inc, ctx) {
  if (!ctx.connected) return 'Server disconnected.';
  if (ctx.pending) return 'Waiting for the server to answer the last step.';
  if (!inc) return 'No open incident.';
  const d = inc.diversion || {};
  const legal = legalActions(inc);
  if (legal[action]) return '';
  if (inc.state === 'CLEARED') return 'Incident is already cleared.';
  switch (action) {
    case 'confirm': return 'Already confirmed.';
    case 'dismiss': return inc.confirmed ? 'Dismiss only works before Confirm.' : 'Only an open incident can be dismissed.';
    case 'approve_diversion':
      if (d.approved) return 'Diversion already approved.';
      if (!inc.confirmed) return 'Confirm the incident first.';
      return 'No safe diversion was proposed.';
    case 'dispatch_marshals':
      if (inc.marshals_dispatched) return 'Marshals already dispatched.';
      return 'Approve the diversion first.';
    case 'clear': return 'Dispatch marshals first.';
    default: return 'Not available now.';
  }
}

function nextStep(inc) {
  if (!inc) return '';
  const d = inc.diversion || {};
  if (inc.state === 'CLEARED') return 'This incident is cleared. The lane is open.';
  if (inc.state === 'INCIDENT' && !inc.confirmed) return 'Next: confirm if the evidence shows a blocked lane, or dismiss it as a false alarm. Dismiss is only possible before confirming.';
  if (inc.state === 'INCIDENT' && !d.proposed) return 'Confirmed. No safe diversion was found, so there is nothing to approve. Review the rejected routes.';
  if (inc.state === 'INCIDENT') return 'Next: approve the proposed diversion. Marshals are not notified yet.';
  if (inc.state === 'RESPONSE' && !inc.marshals_dispatched) return 'Next: dispatch marshals. They will see the route and stand points.';
  if (inc.state === 'RESPONSE' && inc.marshal_status === 'lane_clear') return 'Marshal reports the lane is clear on site. Click Clear to reopen the lane.';
  if (inc.state === 'RESPONSE' && inc.marshal_status === 'on_scene') return 'Marshal is on scene. Clear once the lane is confirmed open.';
  if (inc.state === 'RESPONSE' && inc.marshal_status === 'en_route') return 'Marshal acknowledged and is en route. Clear once the lane is confirmed open.';
  if (inc.state === 'RESPONSE') return 'Marshals are dispatched. Clear once the lane is confirmed open on site.';
  return '';
}

function stepState(action, inc, legal) {
  if (!inc) return 'upcoming';
  const d = inc.diversion || {};
  if (action === 'dismiss') return legal.dismiss ? 'current' : 'hidden';
  if (legal[action]) return 'current';
  if (action === 'confirm' && (inc.confirmed || inc.state === 'RESPONSE' || inc.state === 'CLEARED')) return 'done';
  if (action === 'approve_diversion' && (d.approved || inc.state === 'CLEARED')) return 'done';
  if (action === 'dispatch_marshals' && (inc.marshals_dispatched || inc.state === 'CLEARED')) return 'done';
  if (action === 'clear' && inc.state === 'CLEARED') return 'done';
  return 'upcoming';
}

const MARSHAL_STATUS_UI = {
  en_route: { label: 'En route', cls: 'pill--response', ic: 'arrow' },
  on_scene: { label: 'On scene', cls: 'pill--response', ic: 'diamond' },
  lane_clear: { label: 'Reports lane clear', cls: 'pill--cleared', ic: 'check' },
};

const FACTORS = [
  ['dwell', 'Dwell', 'time the vehicle has been stopped'],
  ['queue', 'Queue', 'vehicles queued upstream'],
  ['crossing', 'Crossing', 'pedestrian activity at the crossing'],
  ['emergency_access', 'Emergency access', 'critical access lane blocked'],
];

function renderFactors(inc, weights) {
  const box = $('inc-factors');
  clear(box);
  const f = inc.factors || {};
  for (const [key, label, hint] of FACTORS) {
    const v = f[key];
    const w = weights && isNum(weights[key]) ? weights[key] : null;
    const pct = Math.round(clamp01(v) * 100);
    box.append(h('div', { class: 'factor' },
      h('div', { class: 'factor__row' },
        h('span', { class: 'factor__label', title: hint }, label),
        h('span', { class: 'factor__val mono' }, isNum(v) ? v.toFixed(2) : na(), w !== null ? h('span', { class: 'factor__w' }, ` \u00D7 ${w}`) : null)),
      h('div', { class: 'bar', role: 'meter', 'aria-label': `${label} factor`, 'aria-valuemin': 0, 'aria-valuemax': 1, 'aria-valuenow': isNum(v) ? v : null, 'aria-valuetext': isNum(v) ? `${pct} percent` : 'not available' },
        h('span', { class: 'bar__fill', style: `width:${pct}%` }))));
  }
}

function sparkline(series, { title, unit, baseline, cls }) {
  const pts = (series || []).filter((p) => Array.isArray(p) && isNum(p[0]) && isNum(p[1]));
  const wrap = h('figure', { class: `spark ${cls || ''}` });
  if (pts.length < 1) {
    wrap.append(h('figcaption', {}, `${title}: `, na()));
    return wrap;
  }
  const W = 220;
  const H = 64;
  const pad = 4;
  const ts = pts.map((p) => p[0]);
  const vs = pts.map((p) => p[1]);
  const t0 = Math.min(...ts);
  const t1 = Math.max(...ts);
  const vmax = Math.max(...vs, isNum(baseline) ? baseline : 0, 1);
  const X = (t) => pad + (t1 === t0 ? (W - 2 * pad) / 2 : ((t - t0) / (t1 - t0)) * (W - 2 * pad));
  const Yv = (v) => H - pad - (v / vmax) * (H - 2 * pad);
  const line = pts.map((p) => `${X(p[0]).toFixed(1)},${Yv(p[1]).toFixed(1)}`).join(' ');
  const last = pts[pts.length - 1];
  const first = pts[0];
  const svg = s('svg', {
    viewBox: `0 0 ${W} ${H}`, class: 'spark__svg', role: 'img', preserveAspectRatio: 'none',
    'aria-label': `${title}: from ${first[1]} ${unit} at t+${first[0]} s to ${last[1]} ${unit} at t+${last[0]} s`,
  });
  svg.append(s('line', { class: 'spark__axis', x1: pad, x2: W - pad, y1: H - pad, y2: H - pad }));
  if (isNum(baseline)) svg.append(s('line', { class: 'spark__base', x1: pad, x2: W - pad, y1: Yv(baseline), y2: Yv(baseline) }));
  if (pts.length > 1) {
    svg.append(s('polygon', { class: 'spark__area', points: `${X(first[0])},${H - pad} ${line} ${X(last[0])},${H - pad}` }));
    svg.append(s('polyline', { class: 'spark__line', points: line }));
  }
  svg.append(s('circle', { class: 'spark__dot', cx: X(last[0]), cy: Yv(last[1]), r: 3.2 }));
  wrap.append(svg, h('figcaption', {},
    h('strong', {}, title), ' ',
    h('span', { class: 'mono' }, `${fmt(first[1], 0)} \u2192 ${fmt(last[1], 0)} ${unit}`),
    h('span', { class: 'spark__range mono' }, ` (t+${fmt(first[0], 0)} to t+${fmt(last[0], 0)} s)`),
    isNum(baseline) ? h('span', { class: 'spark__basecap' }, ` \u00B7 dashed = baseline ${baseline}`) : null));
  return wrap;
}

function renderEvidence(inc, snap, config) {
  const box = $('inc-evidence');
  clear(box);
  const ev = inc.evidence || {};
  const tag = isSynthetic(snap.label) ? 'SYNTHETIC' : String(snap.label || '');
  const telemetry = () => h('div', { class: 'evidence__telemetry' },
    sparkline(ev.telemetry && ev.telemetry.speed_series, { title: 'Speed', unit: 'km/h', baseline: config && config.baseline_speed_kmh, cls: 'spark--speed' }),
    sparkline(ev.telemetry && ev.telemetry.queue_series, { title: 'Queue', unit: 'veh', cls: 'spark--queue' }),
    h('p', { class: 'evidence__cap' }, `Telemetry from the engine${tag ? ` (${tag})` : ''}. No camera snapshot attached.`));
  const url = evidenceUrl(ev.snapshot_uri, BASE);
  if (url) {
    const img = h('img', { class: 'evidence__img', src: url, alt: 'Edge camera snapshot of the incident location', loading: 'eager' });
    const cap = h('figcaption', {}, 'Loading edge snapshot\u2026');
    const fig = h('figure', { class: 'evidence__snap is-loading', 'aria-busy': 'true' }, img, cap);
    img.addEventListener('load', () => {
      fig.classList.remove('is-loading');
      fig.setAttribute('aria-busy', 'false');
      cap.textContent = `Edge snapshot${tag ? ` (${tag})` : ''}`;
    }, { once: true });
    img.addEventListener('error', () => {
      clear(box);
      box.append(h('p', { class: 'evidence__warn' }, 'Snapshot could not be loaded. Showing telemetry instead.'), telemetry());
    }, { once: true });
    box.append(fig);
  } else {
    box.append(telemetry());
  }
}

function renderDiversion(inc) {
  const box = $('inc-diversion');
  clear(box);
  const d = inc.diversion;
  if (!d) {
    box.append(h('p', { class: 'muted' }, 'No diversion information for this incident.'));
    return;
  }
  if (d.proposed) {
    const p = d.proposed;
    box.append(h('div', { class: `route route--proposed${d.approved ? ' is-approved' : ''}` },
      h('span', { class: 'route__badge' }, icon(d.approved ? 'check' : 'arrow', 12), d.approved ? 'Approved' : 'Proposed'),
      h('strong', {}, ` ${titleCase(p.route || 'route')} route`),
      isNum(p.length_m) ? h('span', { class: 'mono' }, ` \u00B7 ${p.length_m} m`) : null,
      Array.isArray(p.turns) && p.turns.length ? h('ol', { class: 'route__turns' }, p.turns.map((t) => h('li', {}, String(t)))) : null));
  } else {
    box.append(h('div', { class: 'route route--none' }, h('span', { class: 'route__badge' }, icon('cross', 12), 'No safe route'), ' No alternative passed the checks.'));
  }
  for (const r of d.rejected || []) {
    box.append(h('div', { class: 'route route--rejected' },
      h('span', { class: 'route__badge' }, icon('cross', 12), 'Rejected'),
      h('strong', {}, ` ${titleCase(r.route || 'route')} route`),
      h('span', { class: 'route__why' }, ` ${r.reason || ''}`)));
  }
}

export function renderIncident(snap, ctx) {
  const inc = snap && snap.incident;
  const empty = $('inc-empty');
  const body = $('inc-body');
  empty.hidden = !!inc;
  body.hidden = !inc;
  const legal = legalActions(inc);
  const blockedByNet = !ctx.connected || !!ctx.pending;

  // buttons are updated in place so keyboard focus is not lost
  for (const btn of document.querySelectorAll('[data-action]')) {
    const a = btn.dataset.action;
    btn.disabled = blockedByNet || !legal[a];
    btn.setAttribute('aria-busy', ctx.pending === a ? 'true' : 'false');
    const st = stepState(a, inc, legal);
    const wrap = btn.closest('.act');
    if (wrap) wrap.dataset.stepState = st;
    const why = btn.disabled ? whyDisabled(a, inc, ctx) : '';
    const whyEl = $(`why-${a}`);
    setText(whyEl, why);
    // visible only on locked upcoming steps (never clutters completed steps or empty state); always accessible
    whyEl.classList.toggle('is-quiet', !inc || !ctx.connected || st !== 'upcoming');
    if (why) btn.setAttribute('title', why); else btn.removeAttribute('title');
  }
  setText($('act-hint'), !ctx.connected ? 'Disconnected: actions are paused until the server is back.' : inc ? nextStep(inc) : 'No open incident. These steps unlock when a blocked lane is detected.');

  if (!inc) {
    $('incident').dataset.incidentState = '';
    return;
  }
  $('incident').dataset.incidentState = inc.state;
  const key = [inc, snap.label, ctx.config && ctx.config.urgency_weights];
  if (!changed(body, key)) return;

  setText($('inc-id'), inc.id || 'Incident');
  const um = URGENCY_META[inc.urgency] || { label: titleCase(inc.urgency || 'unknown'), level: 0, cls: 'unknown' };
  const ub = $('inc-urgency');
  ub.className = `urgency urgency--${um.cls}`;
  clear(ub);
  ub.append(urgencyBars(um.level, 16), `${um.label} urgency`);
  const score = $('inc-score');
  clear(score);
  score.append('Score ', isNum(inc.score) ? inc.score.toFixed(2) : na());

  const meta = $('inc-meta');
  clear(meta);
  const row = (k, v) => meta.append(h('div', {}, h('dt', {}, k), h('dd', {}, v)));
  row('State', h('span', { class: `pill pill--${String(inc.state).toLowerCase()}` }, inc.state + (inc.state === 'INCIDENT' ? (inc.confirmed ? ' (confirmed)' : ' (unconfirmed)') : '')));
  row('Zone', titleCase(inc.zone || 'unknown'));
  row('Location', h('span', { class: 'mono' }, fmtXY(inc.location) || na()));
  row('Opened', h('span', { class: 'mono' }, fmtT(inc.opened_t) || na(), inc.opened_by ? ` by ${inc.opened_by}` : ''));
  let marshalNode = 'Not notified';
  if (inc.marshals_dispatched) {
    const ms = inc.marshal_status && MARSHAL_STATUS_UI[inc.marshal_status];
    marshalNode = ms
      ? h('span', { class: `pill ${ms.cls} inline-ic` }, icon(ms.ic, 12), ms.label)
      : h('span', { class: 'inline-ic' }, icon('check', 12), 'Dispatched');
  }
  row('Marshals', marshalNode);

  renderFactors(inc, ctx.config && ctx.config.urgency_weights);
  renderEvidence(inc, snap, ctx.config);
  setText($('inc-brief'), inc.brief || 'No brief text.');
  renderDiversion(inc);
}

// ---------- eval ----------

export function renderEval(result, ctx = {}) {
  const body = $('eval-body');
  const btn = $('btn-eval');
  btn.disabled = !!ctx.running || !ctx.connected;
  btn.setAttribute('aria-busy', ctx.running ? 'true' : 'false');
  const ew = $('eval-why');
  const why = !ctx.connected ? 'Run eval is paused: the server is disconnected.' : ctx.running ? 'Eval is running. This takes a few seconds.' : '';
  setText(ew, why);
  ew.hidden = !why;
  setText($('btn-eval-text'), ctx.running ? 'Running\u2026' : 'Run eval');
  const chip = $('eval-chip');
  if (chip) {
    if (ctx.running) {
      chip.hidden = false;
      chip.className = 'topnav__badge mono';
      setText(chip, '\u2026');
    } else if (result && Array.isArray(result.scenarios) && result.scenarios.length) {
      const passed = result.scenarios.filter((r) => r.pass).length;
      const total = result.scenarios.length;
      chip.hidden = false;
      chip.className = `topnav__badge mono ${passed === total ? 'topnav__badge--pass' : 'topnav__badge--fail'}`;
      setText(chip, `${passed}/${total}`);
    } else {
      chip.hidden = true;
    }
  }
  if (!changed(body, [result, ctx.error || null])) return;
  clear(body);
  if (ctx.error) body.append(h('p', { class: 'form-error', role: 'alert' }, ctx.error));
  if (!result) {
    body.append(h('p', { class: 'muted' }, 'No eval has been run yet. Run eval replays every scenario with jitter and reports detection latency and false advisories.'));
    return;
  }
  const lat = (l) => (l && isNum(l.min) ? `${fmt(l.min, 1)} / ${fmt(l.mean, 1)} / ${fmt(l.max, 1)} s` : null);
  const rows = (result.scenarios || []).map((r) => {
    const l = lat(r.detection_latency_s);
    const expected = r.expected_advisory ? 'yes' : 'no';
    return h('tr', {},
      h('th', { scope: 'row' }, String(r.id)),
      h('td', { class: 'num' }, isNum(r.runs) ? String(r.runs) : na()),
      h('td', {}, isNum(r.advisories) ? `${r.advisories} of ${r.runs ?? '?'}` : na(), h('span', { class: 'muted' }, ` (expected: ${expected})`)),
      h('td', { class: 'mono' }, l || na()),
      h('td', { class: 'num' }, isNum(r.false_advisories) ? String(r.false_advisories) : na()),
      h('td', { class: 'num' }, isNum(r.unverified_runs) ? String(r.unverified_runs) : na()),
      h('td', {}, h('span', { class: `badge ${r.pass ? 'badge--pass' : 'badge--fail'}` }, icon(r.pass ? 'check' : 'cross', 12), r.pass ? 'PASS' : 'FAIL')));
  });
  const table = h('table', { class: 'eval-table' },
    h('caption', { class: 'sr-only' }, 'Evaluation results per scenario'),
    h('thead', {}, h('tr', {}, ['Scenario', 'Runs', 'Advisories vs expected', 'Latency min / mean / max', 'False advisories', 'Unverified', 'Result'].map((t) => h('th', { scope: 'col' }, t)))),
    h('tbody', {}, rows));
  body.append(h('div', { class: 'table-wrap' }, table));
  const t = result.totals || {};
  const totals = h('dl', { class: 'eval-totals' });
  const add = (k, node) => totals.append(h('div', {}, h('dt', {}, k), h('dd', {}, node)));
  add('Precision', numNode(t.precision, 2));
  add('Recall', numNode(t.recall, 2));
  add('False advisories', numNode(t.false_advisories, 0));
  add('Mean detection latency', numNode(t.detection_latency_s_mean, 1, 's'));
  add('Runs per scenario', numNode(result.repeat, 0));
  body.append(totals);
  body.append(h('p', { class: 'muted eval-note' },
    result.mock ? 'MOCK FIXTURE: these rows come from the dev mock server and were not measured. ' : '',
    isSynthetic(result.label) ? 'SYNTHETIC: results come from the simulator with jitter, not from live traffic.' : `Source label: ${result.label ?? 'none'}`));
}

// ---------- toasts ----------

export function toast(message, kind = 'error') {
  const host = $('toasts');
  const node = h('div', { class: `toast toast--${kind}`, role: kind === 'error' ? 'alert' : 'status' },
    h('span', { class: 'toast__icon' }, icon(kind === 'error' ? 'triangle' : 'check', 16)),
    h('span', { class: 'toast__msg' }, message),
    h('button', { class: 'toast__close', type: 'button', 'aria-label': 'Dismiss message', onclick: () => node.remove() }, '\u00D7'));
  host.append(node);
  while (host.children.length > 4) host.firstChild.remove();
  setTimeout(() => node.remove(), kind === 'error' ? 8000 : 4000);
}
