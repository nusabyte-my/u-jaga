#!/usr/bin/env node
/**
 * U-Jaga! dev mock server. Node only, no dependencies, works offline.
 * Lets the web console be built and tested without the real Python server.
 *
 * Usage:
 *   node web/dev/mock-server.mjs [port] [--scenario=S2] [--speed=5]
 *
 *   port        default 8766 (the real server uses 8765, so both can run side by side)
 *   --scenario  start a scripted run right away (S1..S6, or a full id)
 *   --speed     replay speed for that run (default 1)
 *   --feedfault overlay the feed going ok -> stale -> lost on whatever scenario runs
 *   --upload-delay=MS  dev only: hold each /api/netprobe/upload reply so the phone page's progress is visible
 *
 * Open http://127.0.0.1:8766/ (console), /marshal, /phone.
 * A page URL like http://127.0.0.1:8766/?scenario=S2&speed=5 also starts a run.
 *
 * Scripted runs step through the fixtures in web/dev/fixtures/ over SSE
 * (/api/stream), on a compressed timeline:
 *   S1 NORMAL throughout                 S4 NORMAL, WATCH (drop-off), NORMAL
 *   S2 NORMAL, WATCH, INCIDENT           S5 feed ok -> STALE -> FEED LOST (UNVERIFIED both)
 *   S3 NORMAL with red-light guard       S6 NORMAL, WATCH, INCIDENT with a rejected route
 *   S7 WATCH at the handover spot (guard handover_zone), never an incident
 *   S8 handover WATCH, then NORMAL       S9 INCIDENT raised via the bypass path
 * Any scenario can also show the feed fault: add &feedfault=1 to the page URL (or
 * --feedfault) and the feed goes ok -> stale (from t=20) -> lost (from t=30).
 * Once an incident opens, the operator drives it with the real legal order:
 *   confirm -> approve_diversion -> dispatch_marshals -> clear   (dismiss only before confirm)
 * Illegal order returns HTTP 409 {ok:false,error}.
 *
 * Dev helpers (not part of the contract):
 *   GET /api/dev/force?fx=normal|watch|unverified|stale|lost|handover|incident|bypass|response|cleared
 *       freeze the mock in that fixture (an incident is loaded so actions work).
 *       Alert age and feed age keep counting up from the fixture value while frozen.
 *   GET /api/dev/legacy?on=1   strip every v1.1 field (tier, feed, site.name, labels, age_s, via,
 *       unverified, eval arms and note, upload_* metrics) to prove the UI copes with an older server
 *   GET /api/dev/reset   back to idle
 *
 * Everything served here is a FIXTURE. Snapshots carry "mock": true and the
 * console shows a MOCK SERVER chip. Nothing here is measured data.
 */

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const FX_DIR = path.join(HERE, 'fixtures');

const args = process.argv.slice(2);
const PORT = Number(args.find((a) => /^\d+$/.test(a))) || 8766;
const argOf = (name) => (args.find((a) => a.startsWith(`--${name}=`)) || '').split('=')[1];
const UPLOAD_DELAY_MS = Number(argOf('upload-delay')) || 0; // dev only: slows /api/netprobe/upload so a progress bar can be seen

const load = (name) => JSON.parse(fs.readFileSync(path.join(FX_DIR, `${name}.json`), 'utf8'));
const FX = {};
for (const k of ['normal', 'watch', 'unverified', 'stale', 'lost', 'handover', 'incident', 'bypass', 'response', 'cleared']) FX[k] = load(k);
const SITE = load('site');
const SCENARIOS = load('scenarios');
const MARSHAL = load('marshal');
const EVAL_FX = load('eval');
const clone = (o) => JSON.parse(JSON.stringify(o));

function stripSite(site) {
  const s = clone(site);
  delete s.site.name;
  delete s.site.zones.handover_zone;
  for (const z of Object.values(s.site.zones)) delete z.label;
  for (const k of ['feed_lost_after_ms', 'baseline_margin_s', 'bypass_dwell_s', 'bypass_min_vehicles', 'bypass_window_s']) delete s.config[k];
  return s;
}

/** One honest sentence, computed from the arms numbers. Never typed in. */
function evalNote(arms) {
  const u = arms.ujaga;
  const others = [arms.zone_timer, arms.global_timer];
  const f2 = (v) => v.toFixed(2);
  const parts = others.map((a) => {
    const rec = a.recall === u.recall ? `matches ${u.label} on recall (${f2(a.recall)})` : `has recall ${f2(a.recall)} against ${f2(u.recall)}`;
    return `${a.label} ${rec} and raised ${a.false_alerts} false alerts against ${u.false_alerts} (${f2(a.false_alerts_per_normal_run)} per normal run)`;
  });
  return `${parts.join('. ')}. Mean detection latency in seconds: ${u.label} ${u.latency_s.mean.toFixed(1)}, ${others.map((a) => `${a.label} ${a.latency_s.mean.toFixed(1)}`).join(', ')}. Timer limits come from normal-only calibration runs.`;
}

function buildEval(repeat) {
  const e = { ...clone(EVAL_FX), repeat };
  e.note = evalNote(e.arms);
  if (mock.legacy) {
    delete e.arms;
    delete e.note;
    for (const r of e.scenarios) delete r.arms;
  }
  return e;
}

// ---------- mock engine ----------

const mock = {
  scenario: null, // {id,title,duration_s}
  t: 0,
  speed: 1,
  running: false,
  phase: 'normal', // normal|watch|unverified (before an incident exists)
  incident: null,
  dismissed: false,
  falseAdv: 0,
  latency: null,
  timeline: [],
  net: { network_rtt_ms: null, uplink_mbps: null, network_label: null, upload_p50_ms: null, upload_p95_ms: null, upload_runs: null, upload_failures: null, payload_kb: null },
  evalResult: null,
  frozen: false, // true after /api/dev/force
  frozenFx: null,
  forcedAt: 0, // Date.now() when frozen, so ages keep counting
  feedfault: args.includes('--feedfault'), // overlay ok -> stale -> lost on any scenario
  legacy: false, // strip v1.1 fields
  variant: null, // 'bypass' while the open incident is the S9 one
  version: 0,
};

const log = (t, kind, text) => {
  mock.timeline.push({ t: Math.round(t * 10) / 10, kind, text });
  if (mock.timeline.length > 50) mock.timeline.shift();
};

// compressed script: [from_t, phase, signal override]
const SCRIPTS = {
  S1_normal_flow: [[0, 'normal']],
  S2_stalled_vehicle: [[0, 'normal'], [12, 'watch'], [22, 'incident']],
  S3_red_light_pause: [[0, 'normal'], [8, 'normal', 'red'], [24, 'normal']],
  S4_dropoff_pause: [[0, 'normal'], [10, 'watch'], [28, 'normal']],
  S5_stale_conflicting_sensor: [[0, 'normal'], [10, 'stale'], [22, 'unverified']],
  S6_diversion_crossing_risk: [[0, 'normal'], [12, 'watch'], [22, 'incident']],
  S7_handover_long: [[0, 'normal'], [10, 'handover'], [60, 'normal']],
  S8_queue_leader_waits: [[0, 'normal'], [10, 'handover'], [40, 'normal']],
  S9_short_blockage: [[0, 'normal'], [14, 'watch'], [26, 'incident']],
};

function resolveScenario(idOrPrefix) {
  const q = String(idOrPrefix || '');
  return SCENARIOS.find((s) => s.id === q) || SCENARIOS.find((s) => s.id.toLowerCase().startsWith(q.toLowerCase() + '_')) || null;
}

function resetEngine() {
  mock.scenario = null; mock.t = 0; mock.running = false; mock.phase = 'normal';
  mock.incident = null; mock.dismissed = false; mock.falseAdv = 0; mock.latency = null;
  mock.timeline = []; mock.frozen = false; mock.frozenFx = null; mock.variant = null;
  mock.version++;
}

function startScenario(sc, speed) {
  resetEngine();
  mock.scenario = sc;
  mock.speed = speed > 0 ? speed : 1;
  mock.running = true;
  log(0, 'system', `Mock replay of ${sc.id} started at ${mock.speed}x`);
}

function scriptStep() {
  const steps = SCRIPTS[mock.scenario.id] || [[0, 'normal']];
  let cur = steps[0];
  for (const st of steps) if (mock.t >= st[0]) cur = st;
  return cur;
}

function advance(dt) {
  if (!mock.running || !mock.scenario) return;
  mock.t += dt * mock.speed;
  const [, phase] = scriptStep();
  if (phase !== mock.phase && !mock.incident) {
    if (phase === 'watch') log(mock.t, 'state', 'Stationary vehicle in access_zone');
    if (phase === 'watch' && mock.scenario.id.startsWith('S4')) log(mock.t, 'guard', 'Short stop with a small queue: watching');
    if (phase === 'stale') { log(mock.t, 'system', 'cam-1 frame is 3200 ms old'); log(mock.t, 'guard', 'Input stale or conflicting: needs human confirmation'); }
    if (phase === 'unverified') { log(mock.t, 'system', 'cam-1 frame is 12000 ms old: FEED LOST'); log(mock.t, 'guard', 'Input stale or conflicting: needs human confirmation'); }
    if (phase === 'handover') { log(mock.t, 'state', 'Stationary vehicle in handover_zone'); log(mock.t, 'guard', 'Patient handover spot: shown, never alerts. The guard judges intent.'); }
    if (phase === 'normal' && mock.phase === 'watch') log(mock.t, 'state', 'Vehicle left the access lane. Back to normal');
    mock.phase = phase;
  }
  if (phase === 'incident' && !mock.incident && !mock.dismissed) openIncident();
  if (mock.t >= mock.scenario.duration_s) {
    mock.running = false;
    log(mock.t, 'system', 'Replay finished');
  }
  mock.version++;
}

function openIncident() {
  const bypass = mock.scenario.id.startsWith('S9');
  const inc = clone((bypass ? FX.bypass : FX.incident).incident);
  inc.opened_t = Math.round(mock.t * 10) / 10;
  inc.age_s = 0;
  if (!bypass && !mock.scenario.id.startsWith('S6')) inc.diversion.rejected = [];
  mock.incident = inc;
  mock.variant = bypass ? 'bypass' : null;
  mock.latency = bypass ? 30.0 : 20.0;
  log(mock.t, 'alert', bypass
    ? 'INCIDENT via bypass: vehicle stopped 30 s, lane ahead clear, 2 vehicles steering around'
    : 'INCIDENT: obstructed access lane, urgency high');
  log(mock.t, 'diversion', inc.diversion.rejected.length
    ? 'East route proposed. West route rejected: ped_exposure on w3'
    : 'East route proposed');
}

function transition(action) {
  const inc = mock.incident;
  const d = inc.diversion || {};
  const fail = (why) => { const e = new Error(why); e.status = 409; throw e; };
  const now = mock.t;
  switch (action) {
    case 'confirm':
      if (inc.state !== 'INCIDENT' || inc.confirmed) fail('confirm is only legal once, while the incident is open');
      inc.confirmed = true;
      inc.evidence.snapshot_uri = '/evidence/mock-INC-001.svg'; // mock only: pretend an edge snapshot arrived
      log(now, 'operator', `Operator confirmed ${inc.id}`);
      break;
    case 'dismiss':
      if (inc.state !== 'INCIDENT' || inc.confirmed) fail('dismiss is only legal before confirm');
      log(now, 'operator', `Operator dismissed ${inc.id} as a false alarm`);
      mock.incident = null; mock.dismissed = true; mock.falseAdv += 1; mock.phase = 'normal';
      break;
    case 'approve_diversion':
      if (!inc.confirmed) fail('approve_diversion requires confirm first');
      if (!d.proposed) fail('approve_diversion requires a proposed diversion');
      if (d.approved) fail('diversion already approved');
      d.approved = true; inc.state = 'RESPONSE';
      log(now, 'operator', `Operator approved the ${d.proposed.route} diversion`);
      break;
    case 'dispatch_marshals':
      if (!d.approved) fail('dispatch_marshals requires approve_diversion first');
      if (inc.marshals_dispatched) fail('marshals already dispatched');
      inc.marshals_dispatched = true;
      log(now, 'operator', 'Operator dispatched marshals');
      break;
    case 'clear':
      if (!inc.marshals_dispatched) fail('clear requires dispatch_marshals first');
      if (inc.state === 'CLEARED') fail('incident already cleared');
      inc.state = 'CLEARED';
      log(now, 'state', 'CLEARED: lane reopened');
      break;
    default: {
      const e = new Error(`unknown action "${action}"`); e.status = 400; throw e;
    }
  }
  mock.version++;
  return mock.incident || { id: inc.id, state: 'DISMISSED' };
}

function force(fx) {
  resetEngine();
  const base = FX[fx];
  mock.frozen = true;
  mock.frozenFx = fx;
  mock.scenario = { id: base.scenario.id, title: base.scenario.title, duration_s: base.scenario.duration_s };
  mock.t = base.scenario.t;
  mock.forcedAt = Date.now();
  mock.phase = ['normal', 'watch', 'unverified', 'stale', 'lost', 'handover'].includes(fx) ? fx : 'normal';
  mock.incident = base.incident ? clone(base.incident) : null;
  mock.variant = fx === 'bypass' ? 'bypass' : null;
  mock.timeline = clone(base.timeline);
  mock.latency = base.metrics.detection_latency_s;
  mock.version++;
}

const FEED_TEXT = { stale: 'Cannot confirm lane is clear', lost: 'FEED LOST' };

/** feedfault overlay: ok until t=20, stale until t=30, lost after. Scenario time, so it follows the speed. */
function feedFaultStatus() {
  if (!mock.feedfault || !mock.scenario) return null;
  if (mock.t >= 30) return 'lost';
  if (mock.t >= 20) return 'stale';
  return null;
}

function applyFeedFault(snap, status) {
  const base = FX[status === 'lost' ? 'lost' : 'stale'];
  snap.feed = { ...base.feed };
  snap.feed.age_ms = status === 'lost' ? 10000 + Math.round((mock.t - 30) * 1000) : 3000 + Math.round((mock.t - 20) * 1000);
  snap.feed.since_s = Math.round((mock.t - (status === 'lost' ? 30 : 20)) * 10) / 10;
  snap.inputs = (snap.inputs || []).map((i) => (i.kind === 'camera' ? { ...i, age_ms: snap.feed.age_ms, status: 'stale' } : i));
  if (!snap.incident) { snap.state = 'UNVERIFIED'; snap.guard = 'stale_or_conflict'; }
}

function stripV11(snap) {
  delete snap.tier;
  delete snap.feed;
  if (snap.incident) { delete snap.incident.age_s; delete snap.incident.via; delete snap.incident.unverified; }
  for (const k of ['upload_p50_ms', 'upload_p95_ms', 'upload_runs', 'upload_failures', 'payload_kb']) delete snap.metrics[k];
  if (snap.guard === 'handover_zone') snap.guard = 'dwell_and_queue';
  return snap;
}

function buildSnapshot() {
  let key = mock.incident ? (mock.incident.state === 'INCIDENT' && mock.variant ? mock.variant : mock.incident.state.toLowerCase()) : mock.phase;
  if (!FX[key]) key = 'normal';
  const snap = clone(FX[key]);
  snap.mock = true;
  if (!mock.scenario) {
    snap.scenario = null;
    snap.ts = 0;
    snap.timeline = [];
    snap.guard = null;
    snap.approach = { speed_kmh: null, baseline_kmh: 31, queue_len: null, signal: null, pedestrians: null };
    snap.vehicles = [];
    snap.inputs = [];
  } else {
    snap.scenario = { id: mock.scenario.id, title: mock.scenario.title, t: Math.round(mock.t * 10) / 10, duration_s: mock.scenario.duration_s, running: mock.running, speed: mock.speed };
    snap.ts = snap.scenario.t;
    snap.timeline = clone(mock.timeline);
    // moving vehicles drift south so the map visibly moves
    for (const v of snap.vehicles) {
      if (v.speed_kmh > 10 && !mock.frozen) v.y = 100 - ((100 - v.y + mock.t * 5) % 100);
    }
    if (!mock.incident) {
      const step = scriptStep();
      if (step[2] === 'red') {
        snap.approach = { speed_kmh: 0.0, baseline_kmh: 31, queue_len: 6, signal: 'red', pedestrians: 5 };
        snap.guard = 'signal_phase';
        for (const v of snap.vehicles) if (v.y < 100 && v.y > 56) v.speed_kmh = 0;
      }
    }
  }
  if (mock.incident) {
    snap.incident = clone(mock.incident);
    snap.state = mock.incident.state;
    snap.guard = null;
  }
  snap.metrics = { detection_latency_s: mock.latency, false_advisories: mock.falseAdv, ...mock.net };
  const faultNow = feedFaultStatus();
  const frozenSecs = mock.frozen ? (Date.now() - mock.forcedAt) / 1000 : 0;
  if (faultNow) {
    applyFeedFault(snap, faultNow);
  } else if (!mock.scenario) {
    snap.feed = { status: 'ok', age_ms: null, since_s: null, text: null }; // idle: no source has connected, no fault claimed
  } else if (mock.frozen && snap.feed && snap.feed.status !== 'ok') {
    snap.feed.age_ms += Math.round(frozenSecs * 1000); // keep counting while frozen
    snap.inputs = (snap.inputs || []).map((i) => (i.kind === 'camera' ? { ...i, age_ms: snap.feed.age_ms } : i));
  }
  if (snap.feed && snap.feed.status !== 'ok' && !snap.feed.text) snap.feed.text = FEED_TEXT[snap.feed.status] || null;
  if (snap.incident) {
    // age_s: seconds since opened_t on the engine clock; while frozen the clock is the wall clock
    snap.incident.age_s = mock.frozen ? Math.round(((mock.incident.age_s || 0) + frozenSecs) * 10) / 10
      : Math.max(0, Math.round((mock.t - snap.incident.opened_t) * 10) / 10);
    if (faultNow) snap.incident.unverified = true;
  }
  return mock.legacy ? stripV11(snap) : snap;
}

// ---------- SSE ----------

const clients = new Set();
let lastSent = '';

function broadcast(force0 = false) {
  const payload = JSON.stringify({ type: 'snapshot', data: buildSnapshot() });
  if (!force0 && payload === lastSent) return;
  lastSent = payload;
  for (const res of clients) res.write(`data: ${payload}\n\n`);
}

setInterval(() => { advance(0.2); broadcast(); }, 200);
setInterval(() => { for (const res of clients) res.write(': heartbeat\n\n'); }, 15000);

// ---------- http ----------

const MIME = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.ico': 'image/x-icon', '.txt': 'text/plain; charset=utf-8',
};

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
  'X-Ujaga-Mock': '1',
};

function sendJSON(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...CORS });
  res.end(text);
}

function readBody(req, limit = 8 * 1024 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let n = 0;
    req.on('data', (c) => {
      n += c.length;
      if (n <= limit) chunks.push(c); // past the cap: keep draining (so the client can read the 413), store nothing
    });
    req.on('end', () => (n > limit ? reject(Object.assign(new Error('body too large: the cap is 8 MB'), { status: 413 })) : resolve(Buffer.concat(chunks))));
    req.on('error', reject);
  });
}

async function readJSON(req) {
  const buf = await readBody(req);
  if (!buf.length) return {};
  try { return JSON.parse(buf.toString('utf8')); } catch { throw Object.assign(new Error('invalid JSON'), { status: 400 }); }
}

const MOCK_EVIDENCE_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200" role="img" aria-label="Mock evidence frame">
<rect width="320" height="200" fill="#2B3038"/><rect x="0" y="120" width="320" height="80" fill="#3A414B"/>
<rect x="120" y="96" width="76" height="40" rx="6" fill="#C62828" stroke="#fff" stroke-width="2"/>
<rect x="132" y="104" width="52" height="14" rx="3" fill="#8FB6FF"/>
<rect x="104" y="80" width="108" height="72" fill="none" stroke="#FF6A00" stroke-width="3" stroke-dasharray="8 5"/>
<text x="12" y="24" fill="#fff" font-family="monospace" font-size="11">MOCK EVIDENCE FRAME (not a real camera)</text>
<text x="12" y="188" fill="#FFB27A" font-family="monospace" font-size="12">cam-1 / access_zone / SYNTHETIC</text></svg>`;

function serveStatic(req, res, urlPath) {
  let p = decodeURIComponent(urlPath);
  if (p === '/') p = '/index.html';
  else if (p === '/marshal') p = '/marshal.html';
  else if (p === '/phone') p = '/phone.html';
  const file = path.normalize(path.join(WEB, p));
  if (file !== WEB && !file.startsWith(WEB + path.sep)) { res.writeHead(403); res.end('forbidden'); return; }
  fs.stat(file, (err, st) => {
    if (err || !st.isFile()) { res.writeHead(404, { 'Content-Type': 'text/plain' }); res.end('not found: ' + p); return; }
    res.writeHead(200, { 'Content-Type': MIME[path.extname(file).toLowerCase()] || 'application/octet-stream', 'Cache-Control': 'no-store' });
    fs.createReadStream(file).pipe(res);
  });
}

async function api(req, res, url) {
  const m = req.method;
  const p = url.pathname;

  if (p === '/api/stream' && m === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store', Connection: 'keep-alive', ...CORS });
    res.write(`data: ${JSON.stringify({ type: 'snapshot', data: buildSnapshot() })}\n\n`);
    clients.add(res);
    req.on('close', () => clients.delete(res));
    return;
  }
  if (p === '/api/site' && m === 'GET') return sendJSON(res, 200, mock.legacy ? stripSite(SITE) : SITE);
  if (p === '/api/scenarios' && m === 'GET') return sendJSON(res, 200, SCENARIOS);
  if (p === '/api/state' && m === 'GET') return sendJSON(res, 200, buildSnapshot());

  if (p === '/api/scenario/start' && m === 'POST') {
    const b = await readJSON(req);
    const sc = resolveScenario(b.scenario_id);
    if (!sc) return sendJSON(res, 400, { ok: false, error: `unknown scenario_id "${b.scenario_id}"` });
    startScenario(sc, Number(b.speed) || 1);
    broadcast(true);
    return sendJSON(res, 200, { ok: true });
  }
  if (p === '/api/scenario/stop' && m === 'POST') {
    resetEngine();
    broadcast(true);
    return sendJSON(res, 200, { ok: true });
  }
  if (p === '/api/ingest' && m === 'POST') {
    const b = await readJSON(req);
    return sendJSON(res, 200, { ok: true, accepted: Array.isArray(b) ? b.length : 1 });
  }

  let mm = /^\/api\/incident\/([^/]+)\/action$/.exec(p);
  if (mm && m === 'POST') {
    const id = decodeURIComponent(mm[1]);
    const b = await readJSON(req);
    if (!mock.incident || mock.incident.id !== id) return sendJSON(res, 404, { ok: false, error: `no open incident ${id}` });
    try {
      const out = transition(String(b.action));
      broadcast(true);
      return sendJSON(res, 200, { ok: true, incident: out });
    } catch (e) {
      return sendJSON(res, e.status || 500, { ok: false, error: e.message });
    }
  }

  if (p === '/api/marshal' && m === 'GET') {
    const inc = mock.incident;
    if (!inc || !inc.marshals_dispatched) return sendJSON(res, 200, { active: false });
    const out = clone(MARSHAL);
    out.active = inc.state === 'RESPONSE';
    out.incident_id = inc.id;
    out.urgency = inc.urgency;
    return sendJSON(res, 200, out);
  }

  if (p === '/api/netprobe' && m === 'POST') {
    const b = await readJSON(req);
    if (typeof b.rtt_ms !== 'number') return sendJSON(res, 400, { ok: false, error: 'rtt_ms (number) is required' });
    mock.net = {
      network_rtt_ms: b.rtt_ms,
      uplink_mbps: typeof b.uplink_mbps === 'number' ? b.uplink_mbps : null,
      network_label: typeof b.network_label === 'string' && b.network_label ? b.network_label.slice(0, 60) : null,
    };
    // v1.1: optional clip uplink fields, null when absent. Not stored anywhere else.
    for (const k of ['upload_p50_ms', 'upload_p95_ms', 'upload_runs', 'upload_failures', 'payload_kb']) {
      mock.net[k] = typeof b[k] === 'number' && Number.isFinite(b[k]) ? b[k] : null;
    }
    mock.version++;
    broadcast(true);
    return sendJSON(res, 200, { ok: true });
  }
  if (p === '/api/netprobe/ping' && m === 'GET') return sendJSON(res, 200, { ts: Date.now() / 1000 });
  if (p === '/api/netprobe/upload' && m === 'POST') {
    const t0 = process.hrtime.bigint();
    const buf = await readBody(req);
    if (UPLOAD_DELAY_MS) await new Promise((r) => setTimeout(r, UPLOAD_DELAY_MS));
    const ms = Number(process.hrtime.bigint() - t0) / 1e6;
    return sendJSON(res, 200, { bytes: buf.length, ms: Math.round(ms * 100) / 100 });
  }

  if (p === '/api/eval/run' && m === 'POST') {
    const b = await readJSON(req);
    mock.evalResult = buildEval(Number(b.repeat) || 20);
    return sendJSON(res, 200, mock.evalResult);
  }
  if (p === '/api/eval' && m === 'GET') return sendJSON(res, 200, mock.evalResult);

  if (p === '/api/dev/force' && m === 'GET') {
    const fx = url.searchParams.get('fx');
    if (!FX[fx]) return sendJSON(res, 400, { ok: false, error: 'fx must be one of ' + Object.keys(FX).join(', ') });
    force(fx);
    broadcast(true);
    return sendJSON(res, 200, { ok: true, fx });
  }
  if (p === '/api/dev/log' && m === 'GET') { console.log('[report]', url.searchParams.get('msg')); return sendJSON(res, 200, { ok: true }); }
  if (p === '/api/dev/legacy' && m === 'GET') {
    mock.legacy = url.searchParams.get('on') !== '0';
    mock.evalResult = null;
    broadcast(true);
    return sendJSON(res, 200, { ok: true, legacy: mock.legacy });
  }
  if (p === '/api/dev/reset' && m === 'GET') { mock.legacy = false; mock.feedfault = args.includes('--feedfault'); resetEngine(); mock.evalResult = null; broadcast(true); return sendJSON(res, 200, { ok: true }); }
  if (p === '/api/dev/slow' && m === 'GET') {
    // holds the response so a screenshot harness can delay a page's load event
    const ms = Math.min(15000, Number(url.searchParams.get('ms')) || 1000);
    await new Promise((r) => setTimeout(r, ms));
    res.writeHead(200, { 'Content-Type': 'image/gif', 'Cache-Control': 'no-store' });
    res.end(Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'));
    return;
  }

  return sendJSON(res, 404, { ok: false, error: `no such endpoint ${m} ${p}` });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  try {
    if (url.searchParams.has('feedfault') && req.method === 'GET') mock.feedfault = url.searchParams.get('feedfault') !== '0';
    if (url.searchParams.has('scenario') && !url.pathname.startsWith('/api/stream') && req.method === 'GET') {
      const sc = resolveScenario(url.searchParams.get('scenario'));
      if (sc && !(mock.running && mock.scenario && mock.scenario.id === sc.id)) {
        startScenario(sc, Number(url.searchParams.get('speed')) || 1);
        broadcast(true);
      }
    }
    if (url.pathname.startsWith('/api/')) {
      if (req.method === 'OPTIONS') { res.writeHead(204, CORS); res.end(); return; }
      await api(req, res, url);
      return;
    }
    if (url.pathname === '/evidence/mock-INC-001.svg') {
      res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'no-store' });
      res.end(MOCK_EVIDENCE_SVG);
      return;
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') { res.writeHead(405); res.end('method not allowed'); return; }
    serveStatic(req, res, url.pathname);
  } catch (e) {
    if (!res.headersSent) sendJSON(res, e.status || 500, { ok: false, error: e.message || 'server error' });
    else res.end();
  }
});

const initial = argOf('scenario');
if (initial) {
  const sc = resolveScenario(initial);
  if (sc) startScenario(sc, Number(argOf('speed')) || 1);
  else console.warn(`Unknown --scenario=${initial}`);
}

server.listen(PORT, '127.0.0.1', () => {
  console.log(`U-Jaga! MOCK server on http://127.0.0.1:${PORT}/  (fixtures only, not real data)`);
});

for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { server.close(); process.exit(0); });
