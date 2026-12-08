// main.js: wires the operator console. Data in: SSE snapshots. Data out: POSTs.

import { getJSON, postJSON, connectStream } from './api.js';
import { createMap } from './map.js';
import * as P from './panels.js';
import { renderActionBar } from './actionbar.js';
import { renderPipeline } from './pipeline.js';
import { renderRace } from './race.js';
import { installShortcuts } from './shortcuts.js';
import { createPresenter } from './present.js';
import { initVideo } from './video.js';

const $ = (id) => document.getElementById(id);
const video = initVideo({ toast: P.toast });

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
  demoManual: false, // the user opened or closed the Demo drawer: stop deciding for them
  demoOpen: null,
};

const map = createMap($('map'));
let queued = false;

// ---------- demo drawer ----------
// Closed by default when a live source is connected, open otherwise. A click on the Demo button, or on Start,
// takes over from the automatic choice.

function liveSource(snap) {
  return !!snap && (snap.mode === 'live' || snap.mode === 'video');
}

function setDemo(open) {
  if (app.demoOpen === open) return;
  app.demoOpen = open;
  $('demo-drawer').hidden = !open;
  $('demo-toggle').setAttribute('aria-expanded', open ? 'true' : 'false');
}

$('demo-toggle').addEventListener('click', () => {
  app.demoManual = true;
  setDemo(!app.demoOpen);
});

// ---------- render ----------

function render() {
  queued = false;
  const snap = app.snap;
  P.renderLabel(snap);
  P.renderBanner(snap);
  renderActionBar(snap, { connected: app.connected, pending: app.pendingAction });
  renderPipeline(snap);
  renderRace(snap);
  P.renderMetrics(snap);
  P.renderApproach(snap, app.config);
  P.renderInputs(snap);
  P.renderTimeline(snap);
  P.renderScenarioStatus(snap);
  P.renderReplayPill(snap);
  P.renderIncident(snap, { connected: app.connected, pending: app.pendingAction, config: app.config });
  P.renderEval(app.evalResult, { running: app.evalRunning, connected: app.connected, error: app.evalError });
  video.update(snap, app.connected);
  if (map.hasSite() && snap) map.update(snap);
  P.renderMapEmpty(snap, map.hasSite(), app.connected);
  // open when nothing is going on, closed while a replay runs or an incident is open (the pill and the action bar take over)
  if (!app.demoManual) setDemo(!liveSource(snap) && !(snap && ((snap.scenario && snap.scenario.running) || snap.incident)));
  const noList = !app.scenarios.length;
  $('btn-start').disabled = !app.connected || app.busy || noList;
  $('btn-stop').disabled = !app.connected || app.busy;
  $('btn-stop-pill').disabled = !app.connected || app.busy;
  // loading state: both buttons show it while a start or stop request is in flight
  $('btn-start').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  $('btn-stop').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  $('btn-stop-pill').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  P.renderControlReason({ connected: app.connected, busy: app.busy, hasScenarios: !noList });
  const sel = $('scenario');
  sel.disabled = noList;
  const runId = snap && snap.scenario && snap.scenario.running ? snap.scenario.id : null;
  if (runId && document.activeElement !== sel && sel.value !== runId && [...sel.options].some((o) => o.value === runId)) sel.value = runId;
  presenter.update();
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
      P.renderSiteName(app.site);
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
  if (app.connected) video.load();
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

/** POST a scenario command, refresh the snapshot, rethrow so a caller can show its own error. */
async function runControl(path, body, okMsg) {
  app.busy = true;
  schedule();
  try {
    await postJSON(path, body);
    if (okMsg) P.toast(okMsg, 'ok');
    const snap = await getJSON('/api/state');
    if (snap) app.snap = snap;
  } finally {
    app.busy = false;
    schedule();
  }
}

async function control(path, body, okMsg) {
  try {
    await runControl(path, body, okMsg);
  } catch (err) {
    P.toast(`Could not ${path.endsWith('start') ? 'start' : 'stop'} the scenario: ${err.message}`);
  }
}

$('btn-start').addEventListener('click', () => {
  const id = $('scenario').value;
  if (!id) { P.toast('Pick a scenario first.'); return; }
  const speed = Number(document.querySelector('input[name="speed"]:checked').value) || 1;
  control('/api/scenario/start', { scenario_id: id, speed }, `Started ${id} at ${speed}\u00D7`);
  // the replay pill takes over from here, so the drawer gets out of the way
  app.demoManual = true;
  setDemo(false);
});

const stopScenario = () => control('/api/scenario/stop', {}, 'Scenario stopped and engine reset');
$('btn-stop').addEventListener('click', stopScenario);
$('btn-stop-pill').addEventListener('click', stopScenario);

// ---------- incident actions ----------

const ACTION_WORDS = {
  confirm: 'Confirmed', dismiss: 'Dismissed', approve_diversion: 'Diversion approved',
  dispatch_marshals: 'Marshals dispatched', clear: 'Cleared',
};

async function doAction(action) {
  const inc = app.snap && app.snap.incident;
  if (!inc || app.pendingAction) return;
  const btn = document.querySelector(`#action-bar [data-action="${action}"]`);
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
    const next = document.querySelector('#action-bar [data-action]:not(:disabled)');
    (next || $('act-hint')).focus({ preventScroll: true });
  }
}

$('action-bar').addEventListener('click', (ev) => {
  const btn = ev.target.closest('[data-action]');
  if (!btn || btn.disabled) return;
  doAction(btn.dataset.action);
});

// ---------- eval ----------

async function runEval() {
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
}

$('btn-eval').addEventListener('click', runEval);

// ---------- presenter mode ----------

const presenter = createPresenter({
  getState: () => ({ snap: app.snap, config: app.config, evalResult: app.evalResult, connected: app.connected }),
  startScenario: (id, speed) => runControl('/api/scenario/start', { scenario_id: id, speed }),
  runEval: () => { if (!app.evalRunning) runEval(); },
  toast: P.toast,
});

$('present-btn').addEventListener('click', () => presenter.toggle());
$('pbar-next').addEventListener('click', () => presenter.next());
$('pbar-prev').addEventListener('click', () => presenter.prev());
$('pbar-exit').addEventListener('click', () => presenter.exit());

// ---------- keyboard ----------

let escArmedAt = 0;
const ESC_WINDOW_MS = 2500;
const ACTION_LABEL = { confirm: 'Confirm', approve_diversion: 'Approve diversion', dispatch_marshals: 'Dispatch marshals', clear: 'Clear', dismiss: 'Dismiss' };

function tryAction(action) {
  const inc = app.snap && app.snap.incident;
  const btn = document.querySelector(`#action-bar [data-action="${action}"]`);
  if (!inc) { P.toast('No open incident, so there is nothing to do yet.', 'ok'); return; }
  if (!btn || btn.disabled) {
    const why = P.whyDisabled(action, inc, { connected: app.connected, pending: app.pendingAction }) || 'Not available now.';
    P.toast(`${ACTION_LABEL[action] || action}: ${why}`);
    return;
  }
  doAction(action);
}

installShortcuts({
  getCtx: () => ({ presenting: presenter.isPresenting() }),
  onShortcut(sc) {
    switch (sc.kind) {
      case 'action': tryAction(sc.action); break;
      case 'dismiss': {
        // Esc is easy to hit by accident and Dismiss throws an alert away, so it needs a second press
        const now = Date.now();
        if (now - escArmedAt <= ESC_WINDOW_MS) { escArmedAt = 0; tryAction('dismiss'); break; }
        const inc = app.snap && app.snap.incident;
        const legal = inc ? P.legalActions(inc) : null;
        if (legal && legal.dismiss) { escArmedAt = now; P.toast('Press Esc again to dismiss this alert as a false alarm.', 'ok'); } else if (inc) tryAction('dismiss');
        break;
      }
      case 'present-toggle': presenter.toggle(); break;
      case 'present-next': presenter.next(); break;
      case 'present-prev': presenter.prev(); break;
      case 'present-exit': presenter.exit(); break;
      case 'present-goto': presenter.goto(sc.beat); break;
      default: break;
    }
  },
});

// Space on a focused button fires the click on keyup in some browsers. In presenter mode Space only advances.
document.addEventListener('keyup', (ev) => {
  if (presenter.isPresenting() && ev.key === ' ' && !ev.ctrlKey && !ev.altKey && !ev.metaKey) {
    const t = ev.target;
    if (!(t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) ev.preventDefault();
  }
});

presenter.fromUrl();
render();
