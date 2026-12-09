// panels.js: render functions for the operator console. Each one is cheap to
// call on every snapshot: it compares a key and only touches the DOM on change.

import {
  h, s, clear, isNum, na, numNode, fmt, fmtT, fmtXY, titleCase, clamp01, evidenceUrl, icon, urgencyBars,
  STATE_META, GUARD_TEXT, GUARD_PLAIN, URGENCY_META, STATUS_META, isSynthetic, tierText, feedFault, viaText,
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

/** Evidence tier chip next to the SYNTHETIC label. Hidden when the server sends no tier. */
function renderTier(snap) {
  const chip = $('tier-chip');
  const txt = tierText(snap && snap.tier);
  if (!changed(chip, txt)) return;
  chip.hidden = !txt;
  clear(chip);
  if (txt) {
    const [code, ...word] = txt.split(' ');
    chip.append(h('strong', {}, code), h('span', {}, word.join(' ')));
    chip.title = 'Evidence tier of the data on screen';
  }
}

/** site.name under the brand. Hidden when the server sends none. */
export function renderSiteName(site) {
  const el = $('site-name');
  const name = site && typeof site.name === 'string' ? site.name.trim() : '';
  el.hidden = !name;
  setText(el, name);
  $('lg-handover').hidden = !(site && site.zones && site.zones.handover_zone);
}

/**
 * "Route: Mall bay" next to the map title. `route` is the /api/sites entry of the site on screen, or null when the
 * server has no route list (then there is nothing to name and the tag stays hidden).
 */
export function renderRouteTag(route, loading) {
  const el = $('route-tag');
  const short = route && typeof route.short === 'string' ? route.short.trim() : '';
  const key = [short, !!loading];
  if (!changed(el, key)) return;
  clear(el);
  el.hidden = !short;
  if (!short) return;
  el.dataset.loading = loading ? '1' : '0';
  el.append(h('span', { class: 'route-tag__k' }, 'Route'), h('strong', {}, short), h('span', { class: 'route-tag__syn' }, loading ? 'loading the map\u2026' : 'SYNTHETIC layout'));
}

export function renderLabel(snap) {
  renderTier(snap);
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

const GROUP_ORDER = ['regression', 'heldout', 'transfer'];
const GROUP_LABEL = { regression: 'Regression', heldout: 'Held-out', transfer: 'Transfer' };
const groupLabel = (g) => GROUP_LABEL[g] || titleCase(g);

/** Scenarios that belong to the chosen route. Entries without site_id (an older server) belong to every route. */
export function scenariosForRoute(list, routeId) {
  if (!routeId) return list;
  return list.filter((x) => !x.site_id || x.site_id === routeId);
}

/**
 * The route picker, near the scenario picker. mode: 'ok' | 'loading' | 'error' | 'unsupported'.
 * unsupported (the server has no /api/sites) hides the field, like an older server has no such control.
 * The option text is the route's short name and the scenario count the API reports.
 */
export function renderRouteList(sites, selected, ctx = {}) {
  const field = $('route-field');
  const sel = $('route');
  const mode = ctx.mode || 'loading';
  field.hidden = mode === 'unsupported';
  const why = $('route-why');
  if (mode === 'error') {
    if (changed(sel, ['error', ctx.message || ''])) {
      clear(sel);
      sel.append(h('option', { value: '' }, 'Could not load routes'));
    }
    sel.disabled = true;
    sel.setAttribute('aria-invalid', 'true');
    why.dataset.err = '1';
    why.hidden = false;
    setText(why, `Route list failed to load: ${ctx.message || 'no answer'}. All scenarios are shown. It reloads when the connection returns.`);
    return;
  }
  sel.removeAttribute('aria-invalid');
  delete why.dataset.err;
  why.hidden = true;
  if (mode === 'loading' || !sites || !sites.length) {
    if (changed(sel, [mode, 'none'])) {
      clear(sel);
      sel.append(h('option', { value: '' }, mode === 'loading' ? 'Loading\u2026' : 'No routes available'));
    }
    sel.disabled = true;
    if (mode !== 'loading') { why.hidden = false; setText(why, 'The server reports no routes.'); }
    return;
  }
  if (changed(sel, ['ok', sites.map((x) => [x.id, x.short, x.scenario_count])])) {
    clear(sel);
    for (const r of sites) {
      const n = isNum(r.scenario_count) ? ` \u00B7 ${r.scenario_count} ${r.scenario_count === 1 ? 'scenario' : 'scenarios'}` : '';
      sel.append(h('option', { value: r.id }, `${r.short || r.name || r.id}${n}`));
    }
  }
  if (selected && sites.some((x) => x.id === selected) && sel.value !== selected) sel.value = selected;
  sel.disabled = !!ctx.disabled || sites.length < 2; // a single route has nothing to choose
  if (sites.length < 2 && !ctx.disabled) { why.hidden = false; setText(why, 'Only one route is available.'); }
}

/**
 * The scenario picker, filtered to the chosen route and grouped (Regression, Held-out, Transfer) when the API
 * sends `group`. Every group label says SYNTHETIC: all scenarios come from our generator.
 */
export function renderScenarioList(list, current, routeId) {
  const sel = $('scenario');
  const shown = scenariosForRoute(list, routeId);
  if (!changed(sel, [shown.map((x) => [x.id, x.group || null]), routeId || null])) return shown;
  const prev = sel.value || current;
  clear(sel);
  sel.removeAttribute('aria-invalid');
  delete $('ctl-why').dataset.err;
  const opt = (sc) => h('option', { value: sc.id }, `${sc.id.split('_')[0]} \u00B7 ${sc.title}`);
  if (!shown.length) sel.append(h('option', { value: '' }, routeId ? 'No scenarios on this route' : 'No scenarios available'));
  if (shown.some((x) => x.group)) {
    const groups = [...new Set(shown.map((x) => x.group || ''))].sort((a, b) => {
      const ia = GROUP_ORDER.indexOf(a); const ib = GROUP_ORDER.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    for (const g of groups) {
      const label = g ? `${groupLabel(g)} \u00B7 SYNTHETIC` : 'Other \u00B7 SYNTHETIC';
      sel.append(h('optgroup', { label }, shown.filter((x) => (x.group || '') === g).map(opt)));
    }
  } else {
    for (const sc of shown) sel.append(opt(sc));
  }
  if (prev && shown.some((x) => x.id === prev)) sel.value = prev;
  return shown;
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
    setText(text, snap && snap.video_job ? 'Analyzing an uploaded video' : 'No scenario running');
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

export function renderMapEmpty(snap, hasSite, connected, switching = false) {
  const el = $('map-empty');
  const sc = snap && snap.scenario;
  const active = !!((sc && (sc.running || snap.state !== 'NORMAL' || (snap.vehicles || []).length)) || (snap && (snap.video_job || (snap.vehicles || []).length)));
  let msg = '';
  if (!hasSite) msg = connected ? 'Loading the site map\u2026' : 'Site map not loaded: the server is disconnected.';
  else if (switching) msg = 'Loading the map for this route\u2026';
  else if (!active) msg = 'No active scenario. Pick one to start.';
  el.hidden = !msg;
  setText(el, msg);
}

// ---------- state banner ----------

function ageText(ms) {
  return isNum(ms) ? `${(ms / 1000).toFixed(1)} s old` : 'age n/a';
}

/** Whole seconds when the server sends them, else computed from the engine clock. Never invented. */
function incidentAge(inc, snap) {
  if (isNum(inc.age_s)) return inc.age_s;
  const sc = snap && snap.scenario;
  const now = sc && isNum(sc.t) ? sc.t : snap && isNum(snap.ts) ? snap.ts : null;
  return isNum(now) && isNum(inc.opened_t) && now >= inc.opened_t ? now - inc.opened_t : null;
}

/** One-line explanation per state, built from the snapshot where the data exists. */
function explainState(state, snap, meta) {
  const inc = snap && snap.incident;
  const sc = snap && snap.scenario;
  if (state === 'INCIDENT' && inc) {
    const parts = [inc.confirmed ? 'Access lane blocked, confirmed.' : 'Access lane looks blocked.'];
    const age = incidentAge(inc, snap);
    if (isNum(age)) parts.push(`Open ${Math.round(age)} s.`);
    const q = snap.approach && snap.approach.queue_len;
    if (isNum(q)) parts.push(`${q} ${q === 1 ? 'vehicle' : 'vehicles'} queued.`);
    if (inc.unverified) parts.push('Unverified: raised while the feed or an input was stale or conflicting.');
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

/**
 * Feed health (CONTRACT_v1.1 section 2). While the feed is stale or lost the banner is never green:
 * a NORMAL or CLEARED state is repainted amber (stale) or red (lost). INCIDENT and RESPONSE keep their
 * own colour and get an extra feed line, because the incident is the louder fact.
 */
function feedBanner(fault, feed, state, meta) {
  const lost = fault === 'lost';
  const title = (feed && feed.text) || (lost ? 'FEED LOST' : 'Cannot confirm lane is clear');
  const stateWord = meta ? meta.title : 'unknown';
  const lead = state === 'UNVERIFIED'
    ? `State: ${stateWord}.`
    : `The server reports ${stateWord}, but the feed is ${fault}, so treat the lane as unconfirmed.`;
  const text = lost
    ? `${lead} No camera input has arrived within the limit. Nothing goes to marshals until a human confirms.`
    : `${lead} The camera feed is late, so a clear lane cannot be confirmed. Nothing goes to marshals until a human confirms.`;
  return { cls: lost ? 'lost' : 'stale', shape: lost ? 'cross' : 'triangle', title, text };
}

export function renderBanner(snap) {
  const root = $('state-banner');
  const state = snap && snap.state;
  const meta = STATE_META[state];
  const feed = snap && snap.feed;
  const fault = feedFault(feed);
  const keepsState = state === 'INCIDENT' || state === 'RESPONSE';
  const fb = fault && !keepsState ? feedBanner(fault, feed, state, meta) : null;
  const text = fb ? fb.text : explainState(state, snap, meta);
  const next = fb ? 'Check the camera and the input tiles below, then decide.' : bannerNext(state, snap);
  const guard = snap && snap.guard;
  let guardText = null;
  if (guard) {
    const why = GUARD_TEXT[guard] || titleCase(guard);
    if (GUARD_PLAIN.has(guard)) {
      guardText = why;
    } else {
      const fresh = state === 'NORMAL' || state === 'WATCH' || state === 'UNVERIFIED';
      guardText = `${fresh ? 'False-alarm guard held back an advisory' : 'Earlier, a false-alarm guard held back an advisory'}: ${why}.`;
    }
  }
  const feedLine = fault && keepsState
    ? (fault === 'lost'
      ? `${(feed && feed.text) || 'FEED LOST'}: no camera input within the limit, so the lane is not confirmed.`
      : `Camera feed stale: ${(feed && feed.text) || 'Cannot confirm lane is clear'}.`)
    : '';
  // the ticking age sits outside the live-region text (aria-hidden) so it does not re-announce every snapshot
  const ageEl = $('bn-age');
  const ageLine = fault && isNum(feed.age_ms) ? `${fault === 'lost' ? 'No camera input for' : 'Camera feed is'} ${(feed.age_ms / 1000).toFixed(1)} s${fault === 'lost' ? '' : ' old'}` : '';
  ageEl.hidden = !ageLine;
  setText(ageEl, ageLine);
  const key = [state, text, next, guardText, fault, fb && fb.title, feedLine];
  const time = snap && snap.scenario && isNum(snap.scenario.t) ? fmtT(snap.scenario.t) : snap && isNum(snap.ts) ? fmtT(snap.ts) : '';
  setText($('bn-time'), time || '');
  if (!changed(root, key)) return;
  root.className = `banner banner--${fb ? fb.cls : meta ? meta.cls : 'unknown'}`;
  const ic = $('bn-icon');
  clear(ic);
  ic.append(icon(fb ? fb.shape : meta ? meta.shape : 'ring', 40));
  setText($('bn-title'), fb ? fb.title : meta ? meta.title : 'Waiting');
  setText($('bn-text'), text);
  const nx = $('bn-next');
  nx.hidden = !next;
  setText(nx, next);
  const fl = $('bn-feed');
  fl.hidden = !feedLine;
  setText(fl, feedLine);
  fl.className = `banner__feed${fault === 'lost' ? ' is-lost' : ''}`;
  const g = $('bn-guard');
  g.hidden = !guardText;
  setText(g, guardText || '');
}

// ---------- metrics, approach, inputs ----------

/**
 * Metric strip: only cells that have data. When no link measurement exists at all, one line says so
 * and points to the phone probe. Nothing is filled in.
 */
export function metricCells(m) {
  const cells = [];
  const num = (v, d, u) => (isNum(v) ? { v: v.toFixed(d), unit: u } : null);
  const add = (label, val, sub) => { if (val) cells.push({ label, ...val, sub: sub || null }); };
  add('Detection latency', num(m.detection_latency_s, 1, 's'));
  add('False advisories', num(m.false_advisories, 0, ''));
  add('Network RTT', num(m.network_rtt_ms, 0, 'ms'));
  add('Uplink', num(m.uplink_mbps, 1, 'Mbps'));
  if (m.network_label) add('Network', { v: String(m.network_label), unit: '' });
  if (isNum(m.upload_p50_ms) || isNum(m.upload_p95_ms)) {
    const p = (v) => (isNum(v) ? v.toFixed(0) : 'n/a');
    const sub = [];
    if (isNum(m.payload_kb)) sub.push(`${(m.payload_kb / 1024).toFixed(m.payload_kb % 1024 ? 1 : 0)} MB clips`);
    if (isNum(m.upload_runs)) sub.push(`${m.upload_runs} runs`);
    if (isNum(m.upload_failures)) sub.push(`${m.upload_failures} failed`);
    add('Clip uplink p50 / p95', { v: `${p(m.upload_p50_ms)} / ${p(m.upload_p95_ms)}`, unit: 'ms' }, sub.join(', '));
  }
  const linkMeasured = [m.network_rtt_ms, m.uplink_mbps, m.upload_p50_ms, m.upload_p95_ms].some(isNum) || !!m.network_label;
  return { cells, linkMeasured };
}

export function renderMetrics(snap) {
  const m = (snap && snap.metrics) || {};
  const el = $('metrics');
  if (!changed(el, [m, !!snap])) return;
  clear(el);
  const { cells, linkMeasured } = metricCells(m);
  for (const c of cells) {
    el.append(h('div', { class: 'metric' },
      h('dt', {}, c.label),
      h('dd', {}, c.v, c.unit ? h('span', { class: 'unit' }, ` ${c.unit}`) : null, c.sub ? h('span', { class: 'metric__sub' }, c.sub) : null)));
  }
  el.dataset.empty = cells.length ? '0' : '1';
  if (!linkMeasured) {
    el.append(h('div', { class: 'metrics__link' }, h('dt', { class: 'sr-only' }, 'Link'),
      h('dd', {}, 'Link not measured yet. ', h('a', { class: 'link', href: 'phone' }, 'Open Phone probe.'))));
  }
}

/** "Replaying S2 at 8x" with a Stop button, shown only while a scenario runs. */
export function renderReplayPill(snap) {
  const sc = snap && snap.scenario;
  const on = !!(sc && sc.running);
  const pill = $('replay-pill');
  pill.hidden = !on;
  if (on) {
    const short = String(sc.id || 'scenario').split('_')[0];
    setText($('replay-text'), `Replaying ${short} at ${isNum(sc.speed) ? sc.speed : '\u2014'}\u00D7`);
  }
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
      h('span', { class: 'tl__text' }, humanizeZones(e.text ?? ''))));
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
  if (inc.state === 'RESPONSE') return 'Marshals are dispatched. Clear once the lane is confirmed open on site.';
  return '';
}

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

function renderIncidentFlags(inc) {
  const age = $('inc-age');
  const via = $('inc-via');
  const unv = $('inc-unv');
  const hasAge = !!inc && isNum(inc.age_s);
  age.hidden = !hasAge;
  if (hasAge) setText(age, `Alert age ${Math.round(inc.age_s)} s`);
  const v = inc ? viaText(inc.via) : null;
  via.hidden = !v;
  setText(via, v || '');
  const flagged = !!inc && inc.unverified === true;
  unv.hidden = !flagged;
  if (flagged && !unv.firstChild) {
    unv.append(icon('triangle', 12), 'Unverified');
    unv.title = 'Raised while the feed or an input was stale or conflicting. Confirm on site before acting.';
  }
}

const ZONE_WORDS = {
  access_zone: 'access zone',
  queue_zone: 'queue zone',
  crossing_zone: 'crossing zone',
  handover_zone: 'handover zone',
  junction_box: 'junction box',
  dwell_and_queue: 'dwell & queue',
  signal_phase: 'signal phase',
  stale_or_conflict: 'stale or conflict',
  crossing_risk: 'crossing risk',
};

function humanizeZones(text) {
  return String(text || '').replace(/\b(access_zone|queue_zone|crossing_zone|handover_zone|junction_box|dwell_and_queue|signal_phase|stale_or_conflict|crossing_risk)\b/g, (m) => ZONE_WORDS[m] || m);
}

function renderBrief(el, text) {
  clear(el);
  const clean = humanizeZones(text).trim();
  if (!clean) {
    el.append('No brief text.');
    return;
  }
  const parts = clean.split(/\n+|(?=\b(?:Known|Not known|Evidence|Suggested|Action):)/g).map((s) => s.trim()).filter(Boolean);
  if (parts.length <= 1) {
    el.append(clean);
    return;
  }
  for (const part of parts) {
    const m = part.match(/^(Known|Not known|Evidence|Suggested|Action):\s*(.*)$/i);
    if (m) {
      el.append(h('span', { class: 'brief__row' }, h('strong', { class: 'brief__k' }, m[1]), ' ', m[2]));
    } else {
      el.append(h('span', { class: 'brief__row' }, part));
    }
  }
}

const MARSHAL_STATUS_UI = {
  en_route: { label: 'En route', cls: 'pill--response', ic: 'arrow' },
  on_scene: { label: 'On scene', cls: 'pill--response', ic: 'diamond' },
  lane_clear: { label: 'Reports lane clear', cls: 'pill--cleared', ic: 'check' },
};

export function renderIncident(snap, ctx) {
  const inc = snap && snap.incident;
  const empty = $('inc-empty');
  const body = $('inc-body');
  empty.hidden = !!inc;
  body.hidden = !inc;
  // alert age updates on every snapshot and is kept out of the body key below, so the evidence image does not reload each tick
  renderIncidentFlags(inc);

  if (!inc) {
    $('incident').dataset.incidentState = '';
    return;
  }
  $('incident').dataset.incidentState = inc.state;
  const { age_s: _age, ...stable } = inc; // age_s ticks every snapshot; everything else decides a repaint
  const key = [stable, snap.label, ctx.config && ctx.config.urgency_weights];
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
  renderBrief($('inc-brief'), inc.brief);
  renderDiversion(inc);
}

// ---------- eval ----------

const ARM_ORDER = ['ujaga', 'zone_timer', 'global_timer'];
const ARM_LABEL = { ujaga: 'U-Jaga!', zone_timer: 'Zone timer', global_timer: 'Global timer' };

function latLine(l) {
  return l && isNum(l.min) && isNum(l.mean) && isNum(l.max) ? `${fmt(l.min, 1)} / ${fmt(l.mean, 1)} / ${fmt(l.max, 1)} s` : null;
}

/** One scenario cell for one arm: advisories, false alerts, latency. Plain text, no winner colouring. */
function armCell(a) {
  if (!a) return h('td', {}, na());
  const lat = latLine(a.latency_s);
  return h('td', { class: 'arm-cell' },
    h('div', {}, 'Advisories ', isNum(a.advisories) ? String(a.advisories) : na(), ' \u00B7 False alerts ', isNum(a.false_alerts) ? String(a.false_alerts) : na()),
    h('div', { class: 'mono arm-cell__lat' }, 'Latency ', lat || na()));
}

/** Totals cell for one arm: recall, false alerts per normal run, calibrated T (timers only), mean latency. */
function armTotal(key, a) {
  if (!a) return h('td', {}, na());
  const isTimer = key !== 'ujaga';
  const per = isNum(a.false_alerts_per_normal_run) ? a.false_alerts_per_normal_run.toFixed(2) : null;
  return h('td', { class: 'arm-cell' },
    h('div', {}, 'Recall ', isNum(a.recall) ? a.recall.toFixed(2) : na()),
    h('div', {}, 'False alerts per normal run ', per || na(), isNum(a.false_alerts) ? h('span', { class: 'muted' }, ` (${a.false_alerts} in total)`) : null),
    h('div', {}, isTimer ? 'Calibrated T ' : 'Timer limit ', isTimer ? (isNum(a.T_s) ? `${a.T_s.toFixed(1)} s` : na()) : h('span', { class: 'muted' }, 'none, not a timer')),
    h('div', { class: 'mono arm-cell__lat' }, 'Mean latency ', a.latency_s && isNum(a.latency_s.mean) ? `${a.latency_s.mean.toFixed(1)} s` : na()));
}

/** CONTRACT_v1.1 section 4: U-Jaga! against a zone timer and a global timer on the same streams. Null when the server sends no arms. */
function armsSection(result) {
  const arms = result.arms && typeof result.arms === 'object' ? result.arms : null;
  if (!arms) return null;
  const keys = [...ARM_ORDER.filter((k) => arms[k]), ...Object.keys(arms).filter((k) => !ARM_ORDER.includes(k))];
  if (!keys.length) return null;
  const label = (k) => (arms[k] && arms[k].label) || ARM_LABEL[k] || titleCase(k);
  const rows = (result.scenarios || []).map((r) => h('tr', {},
    h('th', { scope: 'row' }, String(r.id)),
    keys.map((k) => armCell(r.arms && r.arms[k]))));
  const table = h('table', { class: 'eval-table arms-table' },
    h('caption', { class: 'sr-only' }, 'Detector comparison per scenario: advisories, false alerts and latency for U-Jaga!, a zone timer and a global timer'),
    h('thead', {}, h('tr', {}, h('th', { scope: 'col' }, 'Scenario'), keys.map((k) => h('th', { scope: 'col' }, label(k))))),
    h('tbody', {}, rows),
    h('tfoot', {}, h('tr', {}, h('th', { scope: 'row' }, 'Totals'), keys.map((k) => armTotal(k, arms[k])))));
  return h('div', { class: 'arms' },
    h('h3', {}, 'Is this just a timer? Same event streams, three detectors'),
    h('p', { class: 'muted arms__how' }, 'Zone timer: alerts when a vehicle stands in the access lane for T seconds. Global timer: alerts when a vehicle stands in any monitored zone, including the handover spot, for T seconds. Each T = longest normal dwell seen in normal-only calibration runs + a margin; incident scenarios never set T. Latency is min / mean / max in seconds.'),
    h('div', { class: 'table-wrap', role: 'region', 'aria-label': 'Detector comparison table, scrolls sideways on narrow screens', tabindex: '0' }, table),
    typeof result.note === 'string' && result.note ? h('p', { class: 'arms__note' }, result.note) : null);
}

export const FREEZE_NOTE = 'Thresholds frozen on Hospital A. Other routes are a transfer test on synthetic layouts. Not accuracy on real roads.';

const firstDefined = (...vals) => vals.find((v) => v !== undefined && v !== null);

/** One arm's cell in the per-route summary: only what the API returned. A timer also shows its calibrated T. */
function summaryArmCell(a, isTimer) {
  if (!a || typeof a !== 'object') return h('td', {}, na());
  const per = isNum(a.false_alerts_per_normal_run) ? a.false_alerts_per_normal_run.toFixed(2) : null;
  return h('td', { class: 'arm-cell' },
    h('div', {}, 'Recall ', isNum(a.recall) ? a.recall.toFixed(2) : na()),
    h('div', {}, 'False alerts ', isNum(a.false_alerts) ? String(a.false_alerts) : na(), per ? h('span', { class: 'muted' }, ` (${per} per normal run)`) : null),
    isTimer ? h('div', {}, 'Calibrated T ', isNum(a.T_s) ? `${a.T_s.toFixed(1)} s` : na()) : null);
}

/**
 * Rows for the per-route summary. The contract gives `result.summary` as a list and `result.sites` as {site_id: result}
 * without fixing the summary keys, so each value is read from the summary entry first and from that route's own
 * result second (arms, scenarios). A value neither has shows as n/a. Nothing is computed here.
 */
export function routeSummaryRows(result) {
  const sites = result && result.sites && typeof result.sites === 'object' ? result.sites : {};
  const list = Array.isArray(result && result.summary) && result.summary.length
    ? result.summary.filter((e) => e && typeof e === 'object')
    : Object.keys(sites).map((id) => ({ site_id: id }));
  return list.map((e) => {
    const id = firstDefined(e.site_id, e.id);
    const res = (id !== undefined && sites[id]) || null;
    const armOf = (k) => firstDefined(e.arms && e.arms[k], e[k], res && res.arms && res.arms[k]);
    const count = firstDefined(Array.isArray(e.scenarios) ? e.scenarios.length : e.scenarios, e.scenario_count, e.n_scenarios, res && Array.isArray(res.scenarios) ? res.scenarios.length : undefined);
    return {
      id, res,
      short: firstDefined(e.short, res && res.short, id),
      kind: firstDefined(e.kind, res && res.kind),
      scenarios: isNum(count) ? count : null,
      ujaga: armOf('ujaga'), zone_timer: armOf('zone_timer'), global_timer: armOf('global_timer'),
    };
  });
}

/** The detail of one result: per-scenario table, totals, arms. Used for one route and inside each route's disclosure. */
function resultDetail(result) {
  const out = [];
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
  out.push(h('div', { class: 'table-wrap', role: 'region', 'aria-label': 'Eval results table, scrolls sideways on narrow screens', tabindex: '0' }, table));
  const t = result.totals || {};
  const totals = h('dl', { class: 'eval-totals' });
  const add = (k, node) => totals.append(h('div', {}, h('dt', {}, k), h('dd', {}, node)));
  add('Precision', numNode(t.precision, 2));
  add('Recall', numNode(t.recall, 2));
  add('False advisories', numNode(t.false_advisories, 0));
  add('Mean detection latency', numNode(t.detection_latency_s_mean, 1, 's'));
  add('Runs per scenario', numNode(result.repeat, 0));
  out.push(totals);
  const arms = armsSection(result);
  if (arms) out.push(arms);
  return out;
}

/** The all-routes result: one summary table, then a closed disclosure per route with that route's own detail. */
function routesSection(result) {
  const rows = routeSummaryRows(result);
  if (!rows.length) return [h('p', { class: 'muted' }, 'This eval result has no routes.')];
  const body = rows.map((r) => h('tr', {},
    h('th', { scope: 'row' }, h('span', { class: 'route-cell' }, String(r.short ?? 'n/a'), r.kind ? h('span', { class: 'muted route-cell__kind' }, titleCase(r.kind)) : null)),
    h('td', { class: 'num' }, r.scenarios === null ? na() : String(r.scenarios)),
    summaryArmCell(r.ujaga, false), summaryArmCell(r.zone_timer, true), summaryArmCell(r.global_timer, true)));
  const table = h('table', { class: 'eval-table routes-table' },
    h('caption', { class: 'sr-only' }, 'Per-route summary: scenarios, and recall and false alerts for U-Jaga!, a zone timer and a global timer'),
    h('thead', {}, h('tr', {}, ['Route', 'Scenarios', 'U-Jaga!', 'Zone timer', 'Global timer'].map((t) => h('th', { scope: 'col' }, t)))),
    h('tbody', {}, body));
  const out = [
    h('div', { class: 'table-wrap', role: 'region', 'aria-label': 'Per-route summary table, scrolls sideways on narrow screens', tabindex: '0' }, table),
  ];
  for (const r of rows) {
    if (!r.res || !Array.isArray(r.res.scenarios)) continue;
    out.push(h('details', { class: 'eval-route' },
      h('summary', {}, `${r.short ?? r.id}: scenario detail`),
      h('div', { class: 'eval-route__body' }, resultDetail(r.res))));
  }
  return out;
}

export function renderEval(result, ctx = {}) {
  const body = $('eval-body');
  const btn = $('btn-eval');
  const all = $('btn-eval-all');
  const routes = !!ctx.routes; // the server knows routes: show This route and All routes
  const busy = !!ctx.running;
  btn.disabled = busy || !ctx.connected;
  all.hidden = !routes;
  all.disabled = busy || !ctx.connected;
  btn.setAttribute('aria-busy', busy && ctx.scope !== 'all' ? 'true' : 'false');
  all.setAttribute('aria-busy', busy && ctx.scope === 'all' ? 'true' : 'false');
  $('eval-run-label').hidden = !routes;
  const short = ctx.routeShort ? ` (${ctx.routeShort})` : '';
  setText($('btn-eval-text'), busy && ctx.scope !== 'all' ? 'Running\u2026' : routes ? `This route${short}` : 'Run eval');
  setText($('btn-eval-all-text'), busy && ctx.scope === 'all' ? 'Running\u2026' : 'All routes');
  btn.setAttribute('aria-label', routes ? `Run eval on this route${ctx.routeShort ? `: ${ctx.routeShort}` : ''}` : 'Run eval');
  const ew = $('eval-why');
  const why = !ctx.connected ? 'Run eval is paused: the server is disconnected.'
    : busy ? (ctx.scope === 'all' ? 'Eval is running on every route. This takes longer than one route.' : 'Eval is running. This takes a few seconds.') : '';
  setText(ew, why);
  ew.hidden = !why;
  if (!changed(body, [result, ctx.error || null, ctx.defaultSite || null])) return;
  clear(body);
  if (ctx.error) body.append(h('p', { class: 'form-error', role: 'alert' }, ctx.error));
  if (!result) {
    body.append(h('p', { class: 'muted' }, 'No eval has been run yet. Run eval replays every scenario with jitter and reports detection latency and false advisories.'));
    return;
  }
  const isRoutes = !!(result.sites && typeof result.sites === 'object');
  const other = !isRoutes && typeof result.site_id === 'string' && ctx.defaultSite && result.site_id !== ctx.defaultSite;
  if (!isRoutes && typeof result.short === 'string') {
    body.append(h('p', { class: 'eval-scope' }, h('span', { class: 'eval-scope__k' }, 'Route'), h('strong', {}, result.short), result.kind ? h('span', { class: 'muted' }, titleCase(result.kind)) : null));
  }
  if (isRoutes || other) body.append(h('p', { class: 'eval-freeze', role: 'note' }, FREEZE_NOTE));
  for (const node of isRoutes ? routesSection(result) : resultDetail(result)) body.append(node);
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
