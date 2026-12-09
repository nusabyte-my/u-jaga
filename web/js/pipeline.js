// pipeline.js: the agent pipeline strip. Seven stages from snapshot.stages (CONTRACT v1.3):
// Perceive, Detect, Verify, Analyze, Plan, Alert, Human. Hidden when the snapshot has no stages.
//
// Rules (docs/UI_PATTERNS.md): only the stage that is deciding animates; counts in the header are computed
// from the rows; the trace is a disclosure that opens while something is live, collapses about 600 ms after
// it resolves and keeps a one-line summary; a manual toggle stops the automatic behaviour.
// Stage timings come from stage.t. When t is null nothing is shown. Nothing is invented.

import { h, clear, isNum, icon } from './format.js';

export const STATUS_WORD = { idle: 'Idle', ok: 'Clear', hold: 'Held', alert: 'Alert' };
const STATUSES = new Set(['idle', 'ok', 'hold', 'alert']);
export const COLLAPSE_DELAY_MS = 600;

const norm = (s) => (STATUSES.has(s) ? s : 'idle');

/** Only well-formed stages, status coerced to one of the four known values. */
export function cleanStages(stages) {
  if (!Array.isArray(stages)) return [];
  return stages.filter((x) => x && typeof x === 'object' && typeof x.id === 'string')
    .map((x) => ({ id: x.id, label: typeof x.label === 'string' && x.label ? x.label : x.id, status: norm(x.status), text: typeof x.text === 'string' ? x.text : '', t: isNum(x.t) ? x.t : null }));
}

/** "5 of 7 clear, 1 holding". Computed from the rows only. */
export function summarize(stages) {
  const n = stages.length;
  const count = (s) => stages.filter((x) => x.status === s).length;
  const ok = count('ok');
  const hold = count('hold');
  const alert = count('alert');
  const idle = count('idle');
  const parts = [`${ok} of ${n} clear`];
  if (hold) parts.push(`${hold} holding`);
  if (alert) parts.push(`${alert} alerting`);
  if (idle) parts.push(`${idle} idle`);
  return { n, ok, hold, alert, idle, text: n ? parts.join(', ') : '' };
}

/** The one stage that is deciding right now: the last stage in alert. None when nothing is alerting. */
export function decidingStage(stages) {
  for (let i = stages.length - 1; i >= 0; i--) if (stages[i].status === 'alert') return stages[i].id;
  return null;
}

/** Something needs attention: a stage is holding or alerting. */
export function isLive(stages, snap) {
  const inc = snap && snap.incident;
  return stages.some((x) => x.status === 'hold' || x.status === 'alert') || (!!inc && (inc.state === 'INCIDENT' || inc.state === 'RESPONSE'));
}

/**
 * Remembers hold and alert episodes by stage so a one-line summary can say how long a stage was held.
 * feed(stages) after each snapshot; last() is the newest finished episode or null.
 */
export function createEpisodes() {
  const open = new Map(); // stage id -> {label, status, t0}
  let lastDone = null;
  return {
    feed(stages) {
      for (const s of stages) {
        const o = open.get(s.id);
        if (s.status === 'hold' || s.status === 'alert') {
          if (!o) open.set(s.id, { label: s.label, status: s.status, t0: s.t });
          else if (o.status !== s.status) { o.status = s.status; }
        } else if (o) {
          open.delete(s.id);
          const dur = isNum(o.t0) && isNum(s.t) && s.t >= o.t0 ? s.t - o.t0 : null;
          const verb = o.status === 'hold' ? 'held' : 'alerted';
          lastDone = { id: s.id, text: dur !== null ? `${o.label} ${verb} for ${dur.toFixed(1)} s, then ${STATUS_WORD[s.status].toLowerCase()}.` : `${o.label} ${verb}, now ${STATUS_WORD[s.status].toLowerCase()}.` };
        }
      }
    },
    last: () => lastDone,
    reset() { open.clear(); lastDone = null; },
  };
}

/**
 * Auto open/close with a manual override. step({live, now}) returns 'open', 'close-soon' or null (no change).
 * The caller owns the timer so this stays testable.
 */
export function createDisclosure() {
  const st = { open: false, manual: false };
  return {
    get open() { return st.open; },
    get manual() { return st.manual; },
    /** user clicked: from now on the strip does not decide for them */
    toggle() { st.manual = true; st.open = !st.open; return st.open; },
    /** a new run starts: automatic behaviour is allowed again */
    resetManual() { st.manual = false; },
    /** decide what the automatic behaviour wants */
    auto(live) {
      if (st.manual) return null;
      if (live && !st.open) { st.open = true; return 'open'; }
      if (live) return 'keep';
      if (!live && st.open) return 'close-soon';
      return null;
    },
    forceClose() { if (!st.manual) st.open = false; return st.open; },
  };
}

// ---------- DOM ----------

const $ = (id) => document.getElementById(id);
const disclosure = createDisclosure();
const episodes = createEpisodes();
let closeTimer = null;
let lastScenario = null;
let lastT = null;
let stagesKey = '';
let detailKey = '';

function applyOpen() {
  const open = disclosure.open;
  $('pipe-detail').dataset.open = open ? 'true' : 'false';
  const btn = $('pipe-toggle');
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  $('pipe-toggle-text').textContent = open ? 'Hide why' : 'Why';
}

function onToggle() {
  clearTimeout(closeTimer);
  disclosure.toggle();
  applyOpen();
}

let wired = false;
function wire() {
  if (wired) return;
  wired = true;
  $('pipe-toggle').addEventListener('click', onToggle);
}

function glyph(status) {
  return icon(status === 'ok' ? 'check' : status === 'hold' ? 'pause' : status === 'alert' ? 'square' : 'ring', 16);
}

/** Paint the strip. Hidden when stages are absent. */
export function renderPipeline(snap) {
  wire();
  const root = $('pipeline');
  const stages = cleanStages(snap && snap.stages);
  // Calm default: an empty strip is noise until a scenario runs, an incident exists, or a stage needs attention.
  const idle = !(snap && snap.scenario && snap.scenario.id) && !(snap && snap.incident) && !isLive(stages, snap);
  root.hidden = !stages.length || idle;
  if (!stages.length || idle) return;

  const sc = snap.scenario && snap.scenario.id ? `${snap.scenario.id}` : null;
  const st = snap.scenario && isNum(snap.scenario.t) ? snap.scenario.t : null;
  const rewound = st !== null && lastT !== null && st < lastT - 0.5; // same scenario started again
  lastT = st;
  if (sc !== lastScenario || rewound) {
    lastScenario = sc;
    episodes.reset();
    disclosure.resetManual();
  }
  episodes.feed(stages);

  const sum = summarize(stages);
  const deciding = decidingStage(stages);
  const live = isLive(stages, snap);

  const sumEl = $('pipe-sum');
  if (sumEl.textContent !== sum.text) sumEl.textContent = sum.text;

  const key = JSON.stringify([stages.map((x) => [x.id, x.status, x.t]), deciding]);
  if (key !== stagesKey) {
    stagesKey = key;
    const ol = $('pipe-stages');
    clear(ol);
    for (const s of stages) {
      ol.append(h('li', { class: `stage${s.id === deciding ? ' is-deciding' : ''}`, 'data-status': s.status, 'data-stage': s.id },
        h('span', { class: 'stage__glyph' }, glyph(s.status)),
        h('span', { class: 'stage__body' },
          h('span', { class: 'stage__label' }, s.label),
          h('span', { class: 'stage__word' }, STATUS_WORD[s.status]),
          s.t !== null ? h('span', { class: 'stage__t mono' }, `t+${s.t.toFixed(1)} s`) : null)));
    }
  }

  // one-line summary: what is deciding now, else the last finished hold, else nothing
  const lineEl = $('pipe-line');
  const focus = stages.find((x) => x.id === deciding) || stages.find((x) => x.status === 'hold');
  const line = focus ? `${focus.label}: ${focus.text}` : (episodes.last() ? episodes.last().text : '');
  if (lineEl.textContent !== line) lineEl.textContent = line;
  lineEl.hidden = !line;

  // detail: what each stage says, then the trace (newest first, 10 rows)
  const trace = Array.isArray(snap.trace) ? snap.trace.filter((x) => x && typeof x.text === 'string') : [];
  const dKey = JSON.stringify([stages.map((x) => x.text), trace.slice(-7)]);
  if (dKey !== detailKey) {
    detailKey = dKey;
    const texts = $('pipe-texts');
    clear(texts);
    for (const s of stages) {
      texts.append(h('li', { 'data-status': s.status },
        h('span', { class: 'pipe__tl' }, glyph(s.status), s.label),
        h('span', { class: 'pipe__tx' }, s.text || '')));
    }
    const tr = $('pipe-trace');
    clear(tr);
    if (!trace.length) tr.append(h('li', { class: 'empty' }, 'No stage has changed yet.'));
    const labels = new Map(stages.map((x) => [x.id, x.label]));
    for (const e of trace.slice(-7).reverse()) {
      tr.append(h('li', {},
        h('span', { class: 'pipe__tt mono' }, isNum(e.t) ? `t+${e.t.toFixed(1)} s` : ''),
        h('span', { class: 'pipe__ts' }, labels.get(e.stage) || String(e.stage || '')),
        h('span', { class: 'pipe__tx' }, e.text)));
    }
  }

  // automatic open and close
  const act = disclosure.auto(live);
  if (act === 'open') { clearTimeout(closeTimer); applyOpen(); }
  else if (act === 'keep') { clearTimeout(closeTimer); closeTimer = null; }
  else if (act === 'close-soon' && !closeTimer) {
    closeTimer = setTimeout(() => {
      closeTimer = null;
      disclosure.forceClose();
      applyOpen();
    }, COLLAPSE_DELAY_MS);
  }
  if ($('pipe-detail').dataset.open !== (disclosure.open ? 'true' : 'false') && !closeTimer) applyOpen();
}
