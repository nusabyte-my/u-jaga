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
  siteId: null, // id of the site the map shows; null when the server sends none (older server)
  siteLoading: null, // site id being fetched, or '' for "the active site"
  siteError: null,
  siteRetryAt: 0,
  sites: null, // /api/sites .sites, null until loaded
  sitesMode: 'loading', // 'loading' | 'ok' | 'error' | 'unsupported' (the server has no /api/sites)
  sitesError: '',
  defaultSite: null,
  routeId: null, // the route chosen in the picker; filters the scenario list and is the target of "This route"
  routeSynced: undefined, // the site id the picker last followed
  scenarios: [],
  evalResult: null,
  evalRunning: false,
  evalScope: null, // 'route' | 'all' | 'default' while an eval runs
  evalError: null,
  connected: false,
  status: { state: 'connecting' },
  pendingAction: null,
  busy: false, // scenario start/stop in flight
  loaded: { site: false, sites: false, scenarios: false, eval: false },
  demoManual: false, // the user opened or closed the Demo drawer: stop deciding for them
  demoOpen: null,
};

const map = createMap($('map'));
let queued = false;
let siteSeq = 0;

const routeInfo = (id) => (app.sites && id ? app.sites.find((r) => r.id === id) || null : null);
const visibleScenarios = () => P.scenariosForRoute(app.scenarios, app.routeId);

/** True while the snapshot belongs to another site than the one drawn on the map (a switch is in flight). */
function siteMismatch(snap) {
  return !!(snap && typeof snap.site_id === 'string' && snap.site_id && snap.site_id !== app.siteId);
}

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
  P.renderEval(app.evalResult, {
    running: app.evalRunning, scope: app.evalScope, connected: app.connected, error: app.evalError,
    routes: app.sitesMode === 'ok', routeShort: (routeInfo(app.routeId) || {}).short || '', defaultSite: app.defaultSite,
  });
  video.update(snap, app.connected);
  // a snapshot from another site than the drawn one means a route switch is under way: fetch that site, and
  // do not draw its vehicles on the old map
  const mismatch = siteMismatch(snap);
  if (mismatch && app.siteLoading === null && Date.now() >= app.siteRetryAt) loadSite(snap.site_id);
  const switching = mismatch || app.siteLoading !== null;
  if (map.hasSite() && snap && !mismatch) map.update(snap);
  P.renderMapEmpty(snap, map.hasSite(), app.connected, switching);
  P.renderRouteTag(routeInfo(app.siteId), switching);
  followActiveRoute();
  // open when nothing is going on, closed while a replay runs or an incident is open (the pill and the action bar take over)
  if (!app.demoManual) setDemo(!liveSource(snap) && !(snap && ((snap.scenario && snap.scenario.running) || snap.incident)));
  const shown = app.loaded.scenarios ? P.renderScenarioList(app.scenarios, snap && snap.scenario && snap.scenario.id, app.sitesMode === 'ok' ? app.routeId : null) : [];
  const noList = !shown.length;
  $('btn-start').disabled = !app.connected || app.busy || noList;
  $('btn-stop').disabled = !app.connected || app.busy;
  $('btn-stop-pill').disabled = !app.connected || app.busy;
  // loading state: both buttons show it while a start or stop request is in flight
  $('btn-start').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  $('btn-stop').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  $('btn-stop-pill').setAttribute('aria-busy', app.busy ? 'true' : 'false');
  P.renderControlReason({ connected: app.connected, busy: app.busy, hasScenarios: !noList });
  P.renderRouteList(app.sites, app.routeId, { mode: app.sitesMode, message: app.sitesError, disabled: app.busy || app.evalRunning });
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

/** Fetch a site's map data. id null means "the active site". Keeps the old map when the fetch fails. */
async function loadSite(id) {
  const seq = ++siteSeq;
  app.siteLoading = id || '';
  schedule();
  try {
    const data = await getJSON(id ? `/api/site?site_id=${encodeURIComponent(id)}` : '/api/site');
    if (seq !== siteSeq) return;
    app.site = data.site;
    app.config = data.config || {};
    app.siteId = data.site_id || id || (app.snap && app.snap.site_id) || null;
    app.siteError = null;
    app.loaded.site = true;
    map.setSite(app.site, app.config);
    P.renderSiteName(app.site);
  } catch (err) {
    if (seq !== siteSeq) return;
    console.warn('site load failed', err.message);
    const first = !app.site;
    app.siteError = err.message;
    app.siteRetryAt = Date.now() + 4000; // retried from render() after this
    if (!first) P.toast(`Could not load the map for this route: ${err.message}. Retrying.`);
  } finally {
    if (seq === siteSeq) app.siteLoading = null;
    schedule();
  }
}

async function loadSites() {
  try {
    const data = await getJSON('/api/sites');
    app.sites = Array.isArray(data && data.sites) ? data.sites : [];
    app.defaultSite = (data && data.default) || (app.sites[0] && app.sites[0].id) || null;
    app.sitesMode = 'ok';
    app.sitesError = '';
    app.loaded.sites = true;
    app.routeSynced = undefined;
    const active = (data && data.active) || app.siteId;
    if (!app.routeId || !routeInfo(app.routeId)) app.routeId = routeInfo(active) ? active : app.defaultSite;
  } catch (err) {
    if (err.status === 404) {
      // an older server: no route list, no site_id. The console works as before.
      app.sitesMode = 'unsupported';
      app.loaded.sites = true;
    } else {
      console.warn('routes load failed', err.message);
      app.sitesMode = 'error';
      app.sitesError = err.message;
    }
  }
}

async function loadStatic() {
  if (!app.loaded.site) {
    await loadSite(null);
  }
  if (!app.loaded.sites) await loadSites();
  if (!app.loaded.scenarios) {
    try {
      app.scenarios = await getJSON('/api/scenarios');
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

/** The picker follows the route on screen, unless the operator is using it. */
function followActiveRoute() {
  if (app.sitesMode !== 'ok' || app.siteId === app.routeSynced) return;
  app.routeSynced = app.siteId;
  if (app.siteId && routeInfo(app.siteId) && document.activeElement !== $('route')) app.routeId = app.siteId;
}

$('route').addEventListener('change', () => {
  app.routeId = $('route').value || app.routeId;
  schedule();
});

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
    const resp = await postJSON(path, body);
    if (okMsg) P.toast(okMsg, 'ok');
    const snap = await getJSON('/api/state');
    if (snap) app.snap = snap;
    // a scenario from another route switches the server's active site: fetch that site so the map, zones and legend follow
    const sc = body && body.scenario_id ? app.scenarios.find((x) => x.id === body.scenario_id) : null;
    const target = (resp && resp.site_id) || (snap && snap.site_id) || (sc && sc.site_id) || null;
    if (target && target !== app.siteId && app.siteLoading === null) loadSite(target);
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

// After picking a reason, hand focus back so Esc and the other shortcuts work again
document.getElementById('dismiss-reason')?.addEventListener('change', (e) => e.target.blur());

async function doAction(action) {
  const inc = app.snap && app.snap.incident;
  if (!inc || app.pendingAction) return;
  const btn = document.querySelector(`#action-bar [data-action="${action}"]`);
  app.pendingAction = action;
  schedule();
  try {
    const body = { action };
    const reasonEl = document.getElementById('dismiss-reason');
    if (action === 'dismiss' && reasonEl?.value) body.reason = reasonEl.value;
    await postJSON(`/api/incident/${encodeURIComponent(inc.id)}/action`, body);
    if (action === 'dismiss' && reasonEl) reasonEl.value = '';   // a reason never carries over to the next alert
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

/**
 * scope 'route': the route chosen in the picker. 'all': every route (the server caps repeat at 10 for this).
 * 'default': no site_id, the default site as before (the presenter's proof beat).
 */
async function runEval(scope = 'route') {
  app.evalRunning = true;
  app.evalScope = scope;
  app.evalError = null;
  schedule();
  try {
    const body = { repeat: scope === 'all' ? 10 : 20 };
    if (scope === 'all') body.site_id = 'all';
    else if (scope === 'route' && app.sitesMode === 'ok' && app.routeId) body.site_id = app.routeId;
    app.evalResult = await postJSON('/api/eval/run', body, { timeout: 300000 });
    app.loaded.eval = true;
  } catch (err) {
    app.evalError = `Eval failed: ${err.message}`;
  } finally {
    app.evalRunning = false;
    app.evalScope = null;
    schedule();
  }
}

$('btn-eval').addEventListener('click', () => runEval('route'));
$('btn-eval-all').addEventListener('click', () => runEval('all'));

// ---------- presenter mode ----------

const presenter = createPresenter({
  getState: () => ({ snap: app.snap, config: app.config, evalResult: app.evalResult, connected: app.connected, defaultSite: app.defaultSite }),
  startScenario: (id, speed) => runControl('/api/scenario/start', { scenario_id: id, speed }),
  runEval: () => { if (!app.evalRunning) runEval('default'); },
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
