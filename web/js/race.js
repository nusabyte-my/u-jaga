// race.js: the time-to-alert race. Three bars on one shared time axis: U-Jaga!, a zone timer and a
// global timer, all from snapshot.arms_live. Nothing here is typed in: every number is read from the
// snapshot or the bar is empty. No winner colouring: the three bars look the same, text says who was earlier.
//
// raceModel() is pure (no DOM) so node can test it.

import { h, clear, isNum, isSynthetic } from './format.js';

const ARM_KEYS = ['ujaga', 'zone_timer', 'global_timer'];
const DEFAULT_LABEL = { ujaga: 'U-Jaga!', zone_timer: 'Zone timer', global_timer: 'Global timer' };

const f1 = (v) => v.toFixed(1);

/** Round the axis end up to a tidy number and give tick positions. */
export function niceAxis(max) {
  const top = isNum(max) && max > 0 ? max : 10;
  const step = top <= 40 ? 10 : top <= 120 ? 20 : top <= 300 ? 50 : 100;
  const end = Math.ceil(top / step) * step;
  const ticks = [];
  for (let v = 0; v <= end + 1e-9; v += step) ticks.push(v);
  return { end, ticks };
}

/**
 * Engine seconds since the true stall start.
 * 1. true_start_s and snapshot ts when the server sends both.
 * 2. else the largest time that is already known: an alert_t, or T_s minus would_alert_in_s for a running timer.
 * 3. else null: no stall yet.
 */
export function raceElapsed(snap) {
  const a = snap && snap.arms_live;
  if (!a) return null;
  if (isNum(a.true_start_s) && isNum(snap.ts)) return Math.max(0, snap.ts - a.true_start_s);
  const known = [];
  for (const k of ARM_KEYS) {
    const arm = a[k];
    if (!arm) continue;
    if (isNum(arm.alert_t)) known.push(arm.alert_t);
    else if (isNum(arm.T_s) && isNum(arm.would_alert_in_s)) known.push(arm.T_s - arm.would_alert_in_s);
  }
  return known.length ? Math.max(...known) : null;
}

/** Text for the gap between U-Jaga! and one timer, only when the facts exist. */
export function gapText(uj, other) {
  if (isNum(uj.alertT) && isNum(other.alertT)) {
    const d = other.alertT - uj.alertT;
    if (Math.abs(d) < 0.05) return `U-Jaga! and the ${other.label.toLowerCase()} alerted at the same time on this run.`;
    return `U-Jaga! alerted ${f1(Math.abs(d))} s ${d > 0 ? 'earlier' : 'later'} than the ${other.label.toLowerCase()} on this run.`;
  }
  if (!isNum(uj.alertT) && isNum(other.alertT)) return `The ${other.label.toLowerCase()} alerted at ${f1(other.alertT)} s. U-Jaga! has not alerted on this run.`;
  return null;
}

/** null when the snapshot has no arms_live. Otherwise everything the view needs. */
export function raceModel(snap) {
  const a = snap && snap.arms_live;
  if (!a || typeof a !== 'object') return null;
  const elapsed = raceElapsed(snap);
  const arms = [];
  for (const key of ARM_KEYS) {
    const src = a[key];
    if (!src || typeof src !== 'object') continue;
    const isTimer = key !== 'ujaga';
    const alertT = isNum(src.alert_t) ? src.alert_t : null;
    const would = isNum(src.would_alert_in_s) ? src.would_alert_in_s : null;
    const T = isTimer && isNum(src.T_s) ? src.T_s : null;
    let readout;
    let state;
    if (alertT !== null) { readout = `Alerted at ${f1(alertT)} s`; state = 'alerted'; }
    else if (would !== null) { readout = `Would alert in ${f1(would)} s`; state = 'running'; }
    else if (src.status === 'counting') { readout = 'Watching a stop'; state = 'running'; }
    else if (src.status === 'uncalibrated') { readout = 'Not calibrated'; state = 'idle'; }
    else { readout = 'No alert'; state = 'idle'; }
    // how far the bar fills: to the alert, else to the engine clock while it is counting
    let fillTo = 0;
    if (alertT !== null) fillTo = alertT;
    else if (state === 'running' && isNum(elapsed)) fillTo = elapsed;
    arms.push({
      key, label: (typeof src.label === 'string' && src.label) || DEFAULT_LABEL[key], isTimer, T, alertT, would, state, readout, fillTo,
      limitText: T !== null ? `limit T = ${f1(T)} s` : null,
    });
  }
  if (!arms.length) return null;
  const anyRunning = arms.some((x) => x.state === 'running');
  // the clock only stretches the axis while a bar is still filling; a finished race is sized by its limits and alerts
  const axis = niceAxis(Math.max(0, ...arms.flatMap((x) => [x.T, x.alertT, x.fillTo]).filter(isNum), anyRunning && isNum(elapsed) ? elapsed : 0));
  const uj = arms.find((x) => x.key === 'ujaga');
  const diffs = uj ? arms.filter((x) => x.isTimer).map((x) => gapText(uj, x)).filter(Boolean) : [];
  const running = arms.some((x) => x.state === 'running');
  const alerted = arms.some((x) => x.state === 'alerted');
  return {
    arms, axis, elapsed, diffs,
    note: typeof a.note === 'string' && a.note ? a.note : null,
    synthetic: isSynthetic(a.label) || isSynthetic(snap.label),
    label: typeof a.label === 'string' ? a.label : null,
    state: running ? 'running' : alerted ? 'finished' : 'idle',
  };
}

// ---------- DOM ----------

const $ = (id) => document.getElementById(id);
const pct = (v, end) => `${Math.max(0, Math.min(100, (v / end) * 100)).toFixed(2)}%`;

function buildRow(arm) {
  const fill = h('span', { class: 'race__fill' });
  const mark = h('span', { class: 'race__mark', hidden: true });
  const limit = h('span', { class: 'race__limit', hidden: true });
  return {
    arm,
    fill, mark, limit,
    name: h('span', { class: 'race__nm' }),
    lim: h('span', { class: 'race__lim mono' }),
    read: h('span', { class: 'race__read mono' }),
  };
}

let rows = new Map();
let rowsKey = '';

/** Paint the race from the snapshot. Hidden when arms_live is absent. */
export function renderRace(snap) {
  const root = $('race');
  const m = raceModel(snap);
  const idle = !(snap && snap.scenario && snap.scenario.id) && !(snap && snap.incident);
  root.hidden = !m || idle;
  if (!m || idle) return;
  const key = m.arms.map((x) => x.key).join(',');
  const list = $('race-rows');
  if (key !== rowsKey) {
    rowsKey = key;
    rows = new Map();
    clear(list);
    for (const arm of m.arms) {
      const r = buildRow(arm);
      rows.set(arm.key, r);
      list.append(h('li', { class: 'race__row', 'data-arm': arm.key },
        h('span', { class: 'race__label' }, r.name, r.lim),
        h('span', { class: 'race__track' }, r.fill, r.limit, r.mark),
        r.read));
    }
  }
  for (const arm of m.arms) {
    const r = rows.get(arm.key);
    const li = r.read.parentElement;
    li.dataset.state = arm.state;
    if (r.name.textContent !== arm.label) r.name.textContent = arm.label;
    const lim = arm.limitText || '';
    if (r.lim.textContent !== lim) r.lim.textContent = lim;
    r.fill.style.width = pct(arm.fillTo, m.axis.end);
    r.mark.hidden = arm.alertT === null;
    if (arm.alertT !== null) r.mark.style.left = pct(arm.alertT, m.axis.end);
    r.limit.hidden = arm.T === null;
    if (arm.T !== null) r.limit.style.left = pct(arm.T, m.axis.end);
    if (r.read.textContent !== arm.readout) r.read.textContent = arm.readout;
  }
  // shared axis (cap tick density so labels never collide on narrow tracks)
  const axis = $('race-axis');
  const rawTicks = m.axis.ticks;
  const shownTicks = rawTicks.length > 4
    ? (m.axis.end % 2 === 0 ? [0, m.axis.end / 2, m.axis.end] : [0, m.axis.end])
    : rawTicks;
  const akey = shownTicks.join(',');
  if (axis.__key !== akey) {
    axis.__key = akey;
    clear(axis);
    for (const t of shownTicks) axis.append(h('span', { class: 'race__tick mono', style: `left:${pct(t, m.axis.end)}` }, t === m.axis.end ? `${t} s` : String(t)));
  }
  const syn = $('race-syn');
  syn.hidden = !m.synthetic;
  const stateText = m.state === 'idle' ? 'No stall in progress. Bars fill from the true stall start.'
    : m.state === 'finished' ? `Finished: ${m.arms.filter((x) => x.state === 'alerted').length} of ${m.arms.length} detectors alerted on this run.`
      : isNum(m.elapsed) ? `Engine clock ${f1(m.elapsed)} s since the stall began.` : 'Running.';
  const st = $('race-state');
  if (st.textContent !== stateText) st.textContent = stateText;
  const diff = $('race-diff');
  const dtext = m.diffs.join(' ');
  if (diff.textContent !== dtext) diff.textContent = dtext;
  diff.hidden = !dtext;
  const note = $('race-note');
  const ntext = m.note ? `${m.note.replace(/[.\s]+$/, '')}${m.synthetic ? '. SYNTHETIC data.' : '.'}` : (m.synthetic ? 'SYNTHETIC data.' : '');
  if (note.textContent !== ntext) note.textContent = ntext;
  note.hidden = !ntext;
}
