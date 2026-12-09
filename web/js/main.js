// main.js: wires the operator console. Data in: SSE snapshots. Data out: POSTs.

import { getJSON, postJSON, connectStream } from './api.js';
import { createMap } from './map.js';
import * as P from './panels.js';

const $ = (id) => document.getElementById(id);

const app = {
  snap: null,
  config: {},
  site: null,
  scenarios: [],
  evalResult: null,
  evalRunning: false,
  evalError: null,
  connected: false,
  status: { state: 'connecting' },
  pendingAction: null,
  busy: false, // scenario start/stop in flight
  loaded: { site: false, scenarios: false, eval: false },
};

const map = createMap($('map'));
let queued = false;

function render() {
  queued = false;
  const snap = app.snap;
  P.renderLabel(snap);
  P.renderBanner(snap);
  P.renderMetrics(snap);
  P.renderApproach(snap, app.config);
  P.renderInputs(snap);
  P.renderTimeline(snap);
  P.renderScenarioStatus(snap);
  P.renderIncident(snap, { connected: app.connected, pending: app.pendingAction, config: app.config });
  P.renderEval(app.evalResult, { running: app.evalRunning, connected: app.connected, error: app.evalError });
  if (map.hasSite() && snap) map.update(snap);
  P.renderMapEmpty(snap, map.hasSite(), app.connected);
  const noList = !app.scenarios.length;
  $('btn-start').disabled = !app.connected || app.busy || noList;
  $('btn-stop').disabled = !app.connected || app.busy;
  // loading state: both buttons show it while a start or stop request is in flight
  $('btn-start').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  $('btn-stop').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  P.renderControlReason({ connected: app.connected, busy: app.busy, hasScenarios: !noList });
  const sel = $('scenario');
  sel.disabled = noList;
  const runId = snap && snap.scenario && snap.scenario.running ? snap.scenario.id : null;
  if (runId && document.activeElement !== sel && sel.value !== runId && [...sel.options].some((o) => o.value === runId)) sel.value = runId;
}

function schedule() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(render);
}

// ---------- static data (site, scenarios, last eval) ----------

async function loadStatic() {
  if (!app.loaded.site) {
    try {
      const data = await getJSON('/api/site');
      app.site = data.site;
      app.config = data.config || {};
      map.setSite(app.site, app.config);
      app.loaded.site = true;
    } catch (err) {
      console.warn('site load failed', err.message);
    }
  }
  if (!app.loaded.scenarios) {
    try {
      app.scenarios = await getJSON('/api/scenarios');
      P.renderScenarioList(app.scenarios, app.snap && app.snap.scenario && app.snap.scenario.id);
      app.loaded.scenarios = true;
    } catch (err) {
      console.warn('scenarios load failed', err.message);
      P.renderScenarioError(err.message);
    }
  }
  if (!app.loaded.eval) {
    try {
      app.evalResult = await getJSON('/api/eval');
      app.loaded.eval = true;
    } catch (err) {
      console.warn('eval load failed', err.message);
    }
  }
  schedule();
}

// ---------- stream ----------

let countdownTimer = null;

function onStatus(status) {
  app.status = status;
  app.connected = status.state === 'live';
  clearInterval(countdownTimer);
  const paint = () => {
    const secs = status.retryAt ? Math.max(0, Math.ceil((status.retryAt - Date.now()) / 1000)) : null;
    P.renderConnection(status, secs);
  };
  paint();
  if (status.state === 'down') countdownTimer = setInterval(paint, 500);
  if (app.connected) loadStatic();
  schedule();
}

const stream = connectStream({
  onSnapshot(snap) {
    app.snap = snap;
    schedule();
  },
  onStatus,
});

$('offline-retry').addEventListener('click', () => stream.retryNow());

// ---------- scenario control ----------

async function control(path, body, okMsg) {
  app.busy = true;
  schedule();
  try {
    await postJSON(path, body);
    if (okMsg) P.toast(okMsg, 'ok');
    const snap = await getJSON('/api/state');
    if (snap) app.snap = snap;
  } catch (err) {
    P.toast(`Could not ${path.endsWith('start') ? 'start' : 'stop'} the scenario: ${err.message}`);
  } finally {
    app.busy = false;
    schedule();
  }
}

$('btn-start').addEventListener('click', () => {
  const id = $('scenario').value;
  if (!id) { P.toast('Pick a scenario first.'); return; }
  const speed = Number(document.querySelector('input[name="speed"]:checked').value) || 1;
  control('/api/scenario/start', { scenario_id: id, speed }, `Started ${id} at ${speed}\u00D7`);
});

$('btn-stop').addEventListener('click', () => {
  control('/api/scenario/stop', {}, 'Scenario stopped and engine reset');
});

// ---------- incident actions ----------

const ACTION_WORDS = {
  confirm: 'Confirmed', dismiss: 'Dismissed', approve_diversion: 'Diversion approved',
  dispatch_marshals: 'Marshals dispatched', clear: 'Cleared',
};

document.querySelector('.actions').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('[data-action]');
  if (!btn || btn.disabled) return;
  const action = btn.dataset.action;
  const inc = app.snap && app.snap.incident;
  if (!inc) return;
  app.pendingAction = action;
  schedule();
  try {
    await postJSON(`/api/incident/${encodeURIComponent(inc.id)}/action`, { action });
    P.toast(`${ACTION_WORDS[action] || action}: ${inc.id}`, 'ok');
  } catch (err) {
    const msg = err.status === 409
      ? `That step is not allowed yet. ${err.message}`
      : `Action failed. ${err.message}`;
    P.toast(msg);
  }
  try {
    const snap = await getJSON('/api/state');
    if (snap) app.snap = snap;
  } catch { /* the stream will catch up */ }
  app.pendingAction = null;
  render();
  // a button that just became disabled drops focus; hand it to the next useful control
  if (document.activeElement === document.body || document.activeElement === btn) {
    const next = document.querySelector('[data-action]:not(:disabled)');
    (next || $('act-hint')).focus();
  }
});

// ---------- demo dock & eval modal ----------

const dockToggle = $('dock-toggle');
const dockBody = $('dock-body');
const dockToggleText = $('dock-toggle-text');
const DOCK_KEY = 'ujaga.dock.open';

function setDockOpen(open) {
  if (!dockToggle || !dockBody) return;
  dockBody.hidden = !open;
  dockToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (dockToggleText) dockToggleText.textContent = open ? 'Hide controls' : 'Scenario controls';
  try { sessionStorage.setItem(DOCK_KEY, open ? '1' : '0'); } catch { /* ignore */ }
}

if (dockToggle && dockBody) {
  let saved = false;
  try { saved = sessionStorage.getItem(DOCK_KEY) === '1'; } catch { saved = false; }
  setDockOpen(saved);
  dockToggle.addEventListener('click', () => setDockOpen(dockBody.hidden));
  $('demo-dock').addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !dockBody.hidden) {
      setDockOpen(false);
      dockToggle.focus();
    }
  });
}

const evalModal = $('eval-modal');
const btnEvalOpen = $('btn-eval-open');
const btnEvalClose = $('btn-eval-close');

if (evalModal && btnEvalOpen) {
  btnEvalOpen.addEventListener('click', () => {
    if (typeof evalModal.showModal === 'function') evalModal.showModal();
    else evalModal.setAttribute('open', '');
  });
  if (btnEvalClose) {
    btnEvalClose.addEventListener('click', () => {
      if (typeof evalModal.close === 'function') evalModal.close();
      else evalModal.removeAttribute('open');
    });
  }
  evalModal.addEventListener('click', (ev) => {
    if (ev.target === evalModal && typeof evalModal.close === 'function') evalModal.close();
  });
}

// ---------- eval ----------

$('btn-eval').addEventListener('click', async () => {
  app.evalRunning = true;
  app.evalError = null;
  schedule();
  try {
    app.evalResult = await postJSON('/api/eval/run', { repeat: 20 }, { timeout: 120000 });
    app.loaded.eval = true;
  } catch (err) {
    app.evalError = `Eval failed: ${err.message}`;
  } finally {
    app.evalRunning = false;
    schedule();
  }
});

render();
