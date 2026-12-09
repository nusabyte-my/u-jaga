#!/usr/bin/env node
/**
 * U-Jaga! dev mock server. Node only, no dependencies, works offline.
 * Lets the web console be built and tested without the real Python server.
 *
 * Usage:
 *   node web/dev/mock-server.mjs [port] [--scenario=S2] [--speed=5]
 *
 *   port        default 8767 (the real server uses 8765, so both can run side by side)
 *   --scenario  start a scripted run right away (S1..S6, or a full id)
 *   --speed     replay speed for that run (default 1)
 *   --feedfault overlay the feed going ok -> stale -> lost on whatever scenario runs
 *   --upload-delay=MS  dev only: hold each /api/netprobe/upload reply so the phone page's progress is visible
 *                      (also spreads a /api/video/upload body over MS so its progress bar can be watched)
 *   --video=ok|notready|disabled|stub|nometa  start with that capability variant (default ok)
 *   --videofail        the video job ends failed with exit code 2 (packages missing) instead of done
 *   --max-mb=N         video upload cap (default 200)
 *
 * Open http://127.0.0.1:8767/ (console), /marshal, /phone.
 * A page URL like http://127.0.0.1:8767/?scenario=S2&speed=5 also starts a run.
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
 *   GET /api/dev/fields?arms=0&stages=0   drop arms_live and/or stages+trace (contract v1.3 fields are optional)
 *   GET /api/dev/fields?routes=0   behave like a v1.3 server: no /api/sites, no site_id, site 1 scenarios only (contract v1.4 is optional)
 *   GET /api/dev/reset   back to idle
 *   GET /api/dev/video?mode=ok|notready|disabled|stub|nometa|missing&fail=0|1&max_mb=N&job_s=N&hostile=0|1&reset=1
 *       video upload (CONTRACT_v1.2): switch the capability variant, the failure case (exit 2), the upload cap,
 *       the seconds a job takes to reach done (default 20) and markup in the log tail. Page URLs do the same:
 *       /?video=notready  /?video=disabled  /?video=stub  /?videofail=1
 *
 * v1.4 routes (web/dev/mock-routes.mjs): /api/sites, /api/site?site_id=, scenarios with site_id, site_short and group,
 * POST /api/eval/run with site_id (a route id or "all"). Two extra layouts unlike site 1: site-mall-bay-02 (no crossing zone)
 * and site-junction-05 (no handover zone). Starting a scenario from another route switches the active site.
 *
 * Everything served here is a FIXTURE. Snapshots carry "mock": true and the
 * console shows a MOCK SERVER chip. Nothing here is measured data.
 */

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';
import * as RT from './mock-routes.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const FX_DIR = path.join(HERE, 'fixtures');

const args = process.argv.slice(2);
const PORT = Number(args.find((a) => /^\d+$/.test(a))) || 8767;
const argOf = (name) => (args.find((a) => a.startsWith(`--${name}=`)) || '').split('=')[1];
const UPLOAD_DELAY_MS = Number(argOf('upload-delay')) || 0; // dev only: slows /api/netprobe/upload so a progress bar can be seen

const load = (name) => JSON.parse(fs.readFileSync(path.join(FX_DIR, `${name}.json`), 'utf8'));
const FX = {};
for (const k of ['normal', 'watch', 'unverified', 'stale', 'lost', 'handover', 'incident', 'bypass', 'response', 'cleared']) FX[k] = load(k);
const SITE = load('site');
const SCENARIOS_SITE1 = load('scenarios');
// v1.4: site 1 entries gain site_id, site_short and group; two more routes add their own scenarios.
// H1 is a mock-only held-out row so the grouped list shows all three groups. "base" is mock-internal (which script to play).
const SCENARIOS_ALL = [
  ...SCENARIOS_SITE1.map((s) => ({ ...s, site_id: RT.DEFAULT_SITE_ID, site_short: 'Hospital A', group: s.id === 'S9_short_blockage' ? 'heldout' : 'regression', base: s.id })),
  { id: 'H1_borderline_stall_35s', stage: 5, title: 'Borderline stall, 35 s (held out)', duration_s: 150, demonstrates: 'MOCK fixture. Not measured.', site_id: RT.DEFAULT_SITE_ID, site_short: 'Hospital A', group: 'heldout', base: 'S2_stalled_vehicle' },
  ...RT.ROUTES.flatMap((r) => r.scenarioList),
];
const SCENARIOS = SCENARIOS_ALL; // resolveScenario and the picker read this
const publicScenario = (s) => { const { base, ...rest } = s; return rest; };
const MARSHAL = load('marshal');
const EVAL_FX = load('eval');
const clone = (o) => JSON.parse(JSON.stringify(o));

// ---------- video upload state (docs/CONTRACT_v1.2_video_upload.md) ----------
// variant: ok | notready | disabled | stub | nometa.  Everything here is a fixture, nothing is analyzed.
const VID_ARG = argOf('video');
const vid = {
  variant: ['ok', 'notready', 'disabled', 'stub', 'nometa', 'missing'].includes(VID_ARG) ? VID_ARG : 'ok',
  fail: args.includes('--videofail') || argOf('videofail') === '1', // the job ends with exit code 2 (packages missing)
  maxMb: Number(argOf('max-mb')) || 200,
  jobSeconds: 20, // wall time from running to done
  hostile: false, // put markup and control characters in the log tail, to prove the UI shows text only
  uploads: new Map(), // id -> {id, name, size_mb, ext, uploaded_at}
  job: null, // {status, video_id, label, started_at, t0, ended, exit_code, message, max_seconds, fps, fail}
  snap: null, // {label, tier, t0}: the engine is showing video data
};
const VID_DEFAULT_VARIANT = vid.variant;
const VID_DEFAULT_FAIL = vid.fail;
const VID_DEFAULT_MAX = vid.maxMb;
const VID_EXT = ['.mp4', '.m4v', '.mov', '.avi', '.mkv', '.webm'];
const VID_OFF_REASON = 'Video upload is off because this server is reachable from other devices. Restart with ./dev.sh (localhost only).';
const VID_FAIL_AFTER_S = 2.5;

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
  stallEnd: null, // engine seconds when the stall ended (cleared or dismissed), null while it goes on
  advT: null, // scenario time of the first advisory
  stageKeys: {}, stageT: {}, trace: [], // pipeline view, same transition rule as the engine
  noArms: false, noStages: false, // dev: drop one of the v1.3 fields
  siteId: RT.DEFAULT_SITE_ID, // the active site; a start from another route switches it, like the real server
  noRoutes: false, // dev: behave like a v1.3 server (no /api/sites, no site_id anywhere, site 1 scenarios only)
  version: 0,
};

const log = (t, kind, text) => {
  mock.timeline.push({ t: Math.round(t * 10) / 10, kind, text });
  if (mock.timeline.length > 50) mock.timeline.shift();
};

// compressed script: [from_t, phase, signal override]
const SCRIPTS = {
  S1_normal_flow: [[0, 'normal']],
  S2_stalled_vehicle: [[0, 'normal'], [12, 'watch'], [34.4, 'incident']],
  S3_red_light_pause: [[0, 'normal'], [8, 'normal', 'red'], [24, 'normal']],
  S4_dropoff_pause: [[0, 'normal'], [10, 'watch'], [28, 'normal']],
  S5_stale_conflicting_sensor: [[0, 'normal'], [10, 'stale'], [22, 'unverified']],
  S6_diversion_crossing_risk: [[0, 'normal'], [12, 'watch'], [34.4, 'incident']],
  S7_handover_long: [[0, 'normal'], [10, 'handover'], [60, 'normal']],
  S8_queue_leader_waits: [[0, 'normal'], [10, 'watch'], [40, 'normal']],
  S9_short_blockage: [[0, 'normal'], [14, 'watch'], [26, 'incident']],
};

function resolveScenario(idOrPrefix) {
  const q = String(idOrPrefix || '');
  return SCENARIOS.find((s) => s.id === q) || SCENARIOS.find((s) => s.id.toLowerCase().startsWith(q.toLowerCase() + '_')) || null;
}
const baseId = (sc) => (sc && (sc.base || sc.id)) || '';
const activeDef = () => RT.routeById(mock.siteId); // null for site 1
const siteBody = (id) => {
  const def = RT.routeById(id);
  const body = def ? { site: clone(def.site), config: clone(SITE.config) } : clone(SITE);
  if (!mock.noRoutes) body.site_id = def ? def.id : RT.DEFAULT_SITE_ID;
  return body;
};

function resetEngine() {
  mock.scenario = null; mock.t = 0; mock.running = false; mock.phase = 'normal';
  mock.incident = null; mock.dismissed = false; mock.falseAdv = 0; mock.latency = null;
  mock.timeline = []; mock.frozen = false; mock.frozenFx = null; mock.variant = null;
  mock.stallEnd = null; mock.advT = null; mock.stageKeys = {}; mock.stageT = {}; mock.trace = [];
  vid.snap = null;
  mock.version++;
}

function startScenario(sc, speed) {
  vidAbort();
  resetEngine();
  mock.scenario = sc;
  mock.siteId = sc.site_id || RT.DEFAULT_SITE_ID;
  mock.speed = speed > 0 ? speed : 1;
  mock.running = true;
  log(0, 'system', `Mock replay of ${sc.id} started at ${mock.speed}x`);
}

function scriptStep() {
  const steps = SCRIPTS[baseId(mock.scenario)] || [[0, 'normal']];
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
    if (phase === 'watch' && baseId(mock.scenario).startsWith('S4')) log(mock.t, 'guard', 'Short stop with a small queue: watching');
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
  const bypass = baseId(mock.scenario).startsWith('S9');
  let inc = clone((bypass ? FX.bypass : FX.incident).incident);
  const def = activeDef();
  inc.opened_t = Math.round(mock.t * 10) / 10;
  inc.age_s = 0;
  if (!bypass && !baseId(mock.scenario).startsWith('S6')) inc.diversion.rejected = [];
  if (def) {
    const wantRejected = bypass || baseId(mock.scenario).startsWith('S6') ? def.diversion.rejected.length : 0;
    inc = RT.remapIncident(def, inc);
    if (!wantRejected) inc.diversion.rejected = [];
  }
  mock.incident = inc;
  mock.variant = bypass ? 'bypass' : null;
  mock.latency = bypass ? 30.0 : 20.0;
  mock.advT = mock.t;
  log(mock.t, 'alert', bypass
    ? 'INCIDENT via bypass: vehicle stopped 30 s, lane ahead clear, 2 vehicles steering around'
    : 'INCIDENT: obstructed access lane, urgency high');
  const dv = inc.diversion;
  log(mock.t, 'diversion', dv.rejected.length
    ? `${dv.proposed.route} route proposed. ${dv.rejected.map((r) => `${r.route} route rejected: ${r.reason}`).join('. ')}`
    : `${dv.proposed.route} route proposed`);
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
      mock.stallEnd = mock.frozen ? now + (Date.now() - mock.forcedAt) / 1000 : now;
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
      mock.stallEnd = mock.frozen ? now + (Date.now() - mock.forcedAt) / 1000 : now;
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
  mock.siteId = RT.DEFAULT_SITE_ID;
  mock.frozenFx = fx;
  mock.scenario = { id: base.scenario.id, title: base.scenario.title, duration_s: base.scenario.duration_s };
  mock.t = base.scenario.t;
  mock.forcedAt = Date.now();
  mock.phase = ['normal', 'watch', 'unverified', 'stale', 'lost', 'handover'].includes(fx) ? fx : 'normal';
  mock.incident = base.incident ? clone(base.incident) : null;
  mock.variant = fx === 'bypass' ? 'bypass' : null;
  mock.timeline = clone(base.timeline);
  mock.latency = base.metrics.detection_latency_s;
  if (mock.incident) mock.advT = mock.incident.opened_t;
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

// ---------- v1.3: arms_live, stages, trace (docs/CONTRACT_v1.3_ux.md) ----------
// All fixture values. The timer limits below are the contract example (41 s and 98 s), not measured.
const ARMS_NOTE = 'Timer limits calibrated on synthetic normal runs';
const TIMER_T = { zone_timer: 41, global_timer: 98 };
const UJAGA_LAT = 22.4;

/** First step that is a stall (watch, handover or incident) and the first normal step after it. */
function stallWindow() {
  if (!mock.scenario) return null;
  const steps = SCRIPTS[baseId(mock.scenario)] || [];
  const i = steps.findIndex((st) => st[1] === 'watch' || st[1] === 'handover' || st[1] === 'incident');
  if (i < 0) return null;
  const end = steps.slice(i + 1).find((st) => st[1] === 'normal');
  return { start: steps[i][0], end: end ? end[0] : null, handover: steps[i][1] === 'handover' };
}

function buildArms(now) {
  const idle = (label, T) => ({ label, T_s: T, status: 'idle', alert_t: null, alert_engine_t: null, would_alert_in_s: null, alerts: 0 });
  const base = {
    label: 'SYNTHETIC', true_start_s: null, note: ARMS_NOTE,
    ujaga: { label: 'U-Jaga!', status: 'idle', alert_t: null, alert_engine_t: null, alerts: 0 },
    zone_timer: idle('Zone timer', TIMER_T.zone_timer), global_timer: idle('Global timer', TIMER_T.global_timer),
  };
  let start = null;
  let end = mock.stallEnd;
  let handover = false;
  if (mock.frozen) {
    if (mock.incident) start = mock.incident.opened_t - UJAGA_LAT;
    else if (mock.phase === 'watch' || mock.phase === 'handover') { start = now - 14; handover = mock.phase === 'handover'; }
  } else {
    const w = stallWindow();
    if (w && now >= w.start) { start = w.start; handover = w.handover; if (end === null && w.end !== null && now >= w.end) end = w.end; }
  }
  if (start === null) return base;
  base.true_start_s = Math.round(start * 10) / 10;
  const elapsed = Math.max(0, Math.min(now, end === null ? now : end) - start);
  if (mock.advT !== null) {
    const rel = Math.round((mock.advT - start) * 10) / 10;
    base.ujaga = { label: 'U-Jaga!', status: 'alerted', alert_t: rel, alert_engine_t: Math.round(mock.advT * 10) / 10, alerts: 1 };
  } else if (mock.phase === 'watch') {
    base.ujaga.status = 'counting';
  }
  for (const k of ['zone_timer', 'global_timer']) {
    if (k === 'zone_timer' && handover) continue; // the zone timer does not watch the handover bay
    const T = TIMER_T[k];
    const a = base[k];
    if (elapsed >= T) { a.status = 'alerted'; a.alert_t = T; a.alert_engine_t = Math.round((start + T) * 10) / 10; a.alerts = 1; }
    else if (end === null) { a.status = 'counting'; a.would_alert_in_s = Math.round((T - elapsed) * 10) / 10; }
  }
  return base;
}

const STAGE_IDS = [['perceive', 'Perceive'], ['detect', 'Detect'], ['verify', 'Verify'], ['analyze', 'Analyze'], ['plan', 'Plan'], ['alert', 'Alert'], ['human', 'Human']];
const GUARD_LINE = {
  dwell_and_queue: 'short stop with a small queue.', signal_phase: 'red light, the queue should clear next cycle.',
  handover_zone: 'patient handover spot, never alerts.', stale_or_conflict: 'input stale or conflicting.',
};

function stageDefs(snap) {
  const inc = snap.incident;
  const open = !!inc && (inc.state === 'INCIDENT' || inc.state === 'RESPONSE');
  const feed = snap.feed || { status: 'ok' };
  const out = {};
  const nTracks = (snap.vehicles || []).length;
  if (!mock.scenario && !mock.frozen) return null;
  out.perceive = feed.status === 'lost' ? ['alert', 'lost', 'FEED LOST: no camera input for ' + (feed.age_ms / 1000).toFixed(1) + ' s.']
    : feed.status === 'stale' ? ['hold', 'stale', 'Camera feed is ' + (feed.age_ms / 1000).toFixed(1) + ' s old: cannot confirm the lane is clear.']
      : ['ok', 'ok', 'Tracking ' + nTracks + ' vehicle(s) from 1 camera(s).'];
  out.detect = open ? ['alert', 'alert' + inc.via, 'Stationary vehicle in ' + inc.zone + ', candidate raised via ' + (inc.via || 'queue') + '.']
    : mock.phase === 'handover' ? ['hold', 'bay', 'Vehicle stationary in the handover bay (never alerts).']
      : mock.phase === 'watch' ? ['hold', 'lane', 'Vehicle stationary in access_zone; below the alert rules so far.']
        : nTracks ? ['ok', 'ok', 'No stationary vehicle in the access lane.'] : ['idle', 'idle', 'Waiting for input.'];
  const gtxt = snap.guard ? (GUARD_LINE[snap.guard] || snap.guard) : null;
  out.verify = open && inc.unverified ? ['hold', 'unv', 'Raised, but the evidence is UNVERIFIED: the camera feed is not fresh.']
    : open ? ['ok', 'conf' + inc.via, 'Confirmed: guards passed, raised via ' + (inc.via || 'queue') + '.']
      : snap.guard === 'stale_or_conflict' ? ['hold', 'unv', 'Cannot verify: an input is stale or conflicting.']
        : gtxt ? ['hold', 'g' + snap.guard, 'Held back by guard ' + snap.guard + ': ' + gtxt]
          : ['idle', 'idle', 'Nothing to verify.'];
  out.analyze = open ? ['ok', 'u' + inc.urgency, 'Urgency ' + String(inc.urgency).toUpperCase() + ' (score ' + inc.score.toFixed(2) + ').'] : ['idle', 'idle', 'No incident to analyse.'];
  const div = open ? inc.diversion : null;
  out.plan = div && div.proposed ? ['ok', div.approved ? 'appr' : 'prop', (div.approved ? 'Diversion ' : 'Proposed ') + div.proposed.route + (div.approved ? ' approved' : ' route') + ' (' + div.proposed.length_m + ' m).' + (div.rejected || []).map((r) => ' Rejected ' + r.route + ': ' + r.reason + '.').join('') + (div.approved ? '' : ' Needs operator approval.')]
    : div ? ['hold', 'none', 'No safe diversion: hold traffic and marshal on site.'] : ['idle', 'idle', 'No diversion needed.'];
  out.alert = open ? ['alert', 'alert' + inc.id, 'Advisory ' + inc.id + ' raised (age ' + Math.round(inc.age_s || 0) + ' s). ' + (inc.state === 'INCIDENT' ? 'Waiting for the operator.' : 'Response under way.')]
    : inc && inc.state === 'CLEARED' ? ['ok', 'closed', 'Advisory ' + inc.id + ' closed.']
      : snap.state === 'WATCH' ? ['hold', 'watch', 'No advisory: held on WATCH.']
        : snap.state === 'UNVERIFIED' ? ['hold', 'unv', 'No advisory: cannot verify. Operator must confirm.']
          : nTracks ? ['ok', 'ok', 'No advisory raised.'] : ['idle', 'idle', 'No advisory raised.'];
  if (open) {
    const d = inc.diversion || {};
    const step = inc.state === 'INCIDENT' && !inc.confirmed ? 'confirm' : inc.state === 'INCIDENT' ? 'approve' : !inc.marshals_dispatched ? 'dispatch' : 'clear';
    const txt = { confirm: 'Waiting for the operator to confirm or dismiss ' + inc.id + '.', approve: 'Confirmed. Waiting for the operator to approve diversion ' + (d.proposed ? d.proposed.route : '') + '.', dispatch: 'Diversion approved. Waiting for the operator to dispatch marshals.', clear: 'Marshals dispatched. Waiting for the operator to confirm the lane is clear on site.' }[step];
    out.human = ['hold', step, txt];
  } else if (inc && inc.state === 'CLEARED') out.human = ['ok', 'cleared', 'Lane confirmed clear by the operator.'];
  else if (mock.dismissed) out.human = ['ok', 'dismissed', 'Advisory dismissed by the operator.'];
  else if (snap.state === 'UNVERIFIED') out.human = ['hold', 'verify', 'Operator must confirm the lane by eye: inputs are not verified.'];
  else out.human = ['idle', 'idle', 'No operator action needed.'];
  return out;
}

function buildStagesAndTrace(snap, now) {
  const defs = stageDefs(snap);
  if (!defs) return { stages: STAGE_IDS.map(([id, label]) => ({ id, label, status: 'idle', text: 'Waiting for input.', t: null })), trace: [] };
  const stages = [];
  for (const [id, label] of STAGE_IDS) {
    const [status, key, text] = defs[id];
    const k = status + '|' + key;
    const old = mock.stageKeys[id];
    if (old !== k) {
      mock.stageKeys[id] = k;
      if (old !== undefined || status !== 'idle') {
        mock.stageT[id] = Math.round(now * 10) / 10;
        mock.trace.push({ t: Math.round(now * 10) / 10, stage: id, status, text });
        if (mock.trace.length > 60) mock.trace.shift();
      }
    }
    stages.push({ id, label, status, text, t: id in mock.stageT ? mock.stageT[id] : null });
  }
  return { stages, trace: mock.trace.slice() };
}

function stripV11(snap) {
  delete snap.tier;
  delete snap.arms_live;
  delete snap.stages;
  delete snap.trace;
  delete snap.feed;
  delete snap.video_job;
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
  if (!mock.scenario && vid.snap) {
    applyVideoSnapshot(snap);
  } else if (!mock.scenario) {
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
  {
    const now = mock.frozen ? mock.t + frozenSecs : snap.ts;
    if (!mock.noArms) snap.arms_live = buildArms(now);
    if (!mock.noStages) { const st = buildStagesAndTrace(snap, now); snap.stages = st.stages; snap.trace = st.trace; }
  }
  snap.video_job = videoJobForSnapshot();
  const def = activeDef();
  if (def && !vid.snap) snap.vehicles = RT.remapVehicles(def, snap.vehicles || []);
  if (!mock.noRoutes) snap.site_id = mock.siteId;
  return mock.legacy ? stripV11(snap) : snap;
}

// ---------- video upload (v1.2) ----------
// Routes under /api/video/*. Nothing is decoded: the "analysis" is a timer that moves running -> done
// (or failed with exit code 2) while snapshots show moving vehicles and tier T2 or T1.

function vidCaps() {
  const v = vid.variant;
  const off = v === 'disabled';
  const notReady = v === 'notready';
  const stub = v === 'stub';
  return {
    enabled: !off,
    reason: off ? VID_OFF_REASON : null,
    loopback_only: !off,
    cv2: !notReady && !off,
    ultralytics: !notReady && !off,
    ready: !off && !notReady,
    stub,
    max_mb: vid.maxMb,
    extensions: VID_EXT,
    install_hint: 'pip install ultralytics opencv-python',
    defaults: { fps: 10, max_seconds: 120, lane_width_m: 3.5, lane_length_m: 20.0, direction: 'toward_camera' },
  };
}

const VID_MAGIC = {
  '.mp4': (b) => b.length >= 8 && b.toString('latin1', 4, 8) === 'ftyp',
  '.m4v': (b) => b.length >= 8 && b.toString('latin1', 4, 8) === 'ftyp',
  '.mov': (b) => b.length >= 8 && b.toString('latin1', 4, 8) === 'ftyp',
  '.avi': (b) => b.length >= 4 && b.toString('latin1', 0, 4) === 'RIFF',
  '.mkv': (b) => b.length >= 4 && b[0] === 0x1a && b[1] === 0x45 && b[2] === 0xdf && b[3] === 0xa3,
  '.webm': (b) => b.length >= 4 && b[0] === 0x1a && b[1] === 0x45 && b[2] === 0xdf && b[3] === 0xa3,
};

/** display name only: strip any path, control characters, cap at 80 characters. The extension is read before the cap. */
function cleanName(raw) {
  const full = String(raw || '').split(/[\\/]/).pop().replace(/[\u0000-\u001f\u007f-\u009f]/g, '').trim();
  return { name: full.slice(0, 80), ext: path.extname(full).toLowerCase() };
}

function vidJob() {
  const j = vid.job;
  if (!j) {
    return { status: 'idle', video_id: null, label: null, started_at: null, elapsed_s: 0, max_seconds: null, exit_code: null, message: 'No analysis has run yet.', log_tail: [], progress: null };
  }
  if (j.status === 'running') {
    const el = (Date.now() - j.t0) / 1000;
    if (j.fail && el >= VID_FAIL_AFTER_S) { j.status = 'failed'; j.ended = j.t0 + VID_FAIL_AFTER_S * 1000; j.exit_code = 2; j.message = 'Python packages are missing: install ultralytics and opencv-python, then try again.'; }
    else if (!j.fail && el >= vid.jobSeconds) { j.status = 'done'; j.ended = Date.now(); j.exit_code = 0; }
  }
  const el = ((j.ended || Date.now()) - j.t0) / 1000;
  const frames = j.fail ? null : Math.floor(Math.min(el, vid.jobSeconds) * j.fps);
  const events = j.fail ? null : Math.floor(frames * 0.8);
  const log = [`[run_video] footage label ${j.label}`, '[run_video] homography ok from 4 image points', `[run_video] reading video at ${j.fps} fps, up to ${j.max_seconds} s`];
  if (j.fail) {
    log.push("[run_video] ModuleNotFoundError: No module named 'ultralytics'", '[run_video] install ultralytics and opencv-python', '[run_video] exit 2');
  } else {
    for (let s = 1; s <= Math.floor(Math.min(el, vid.jobSeconds)); s++) log.push(`[run_video] frame ${s * j.fps} tracks=${3 + (s % 3)} events=${Math.floor(s * j.fps * 0.8)}`);
    if (j.status === 'done') log.push('[run_video] finished');
    if (j.status === 'stopped') log.push('[run_video] terminated');
  }
  if (vid.hostile) log.splice(2, 0, 'note <img src=x onerror=alert(1)> & <b>bold</b> bell\u0007 esc\u001b[31mred');
  let message = j.message;
  if (j.status === 'done') message = `Analysis finished. ${events} events were sent to the engine.`;
  if (j.status === 'running') message = `Analyzing the video. ${frames} frames read so far.`;
  return {
    status: j.status, video_id: j.video_id, label: j.label, started_at: j.started_at, elapsed_s: Math.round(el * 10) / 10, max_seconds: j.max_seconds,
    exit_code: j.exit_code, message, log_tail: log.slice(-20).map((l) => l.slice(0, 300)), progress: j.fail ? null : { frames, events },
  };
}

function setVideoVariant(v) {
  if (!['ok', 'notready', 'disabled', 'stub', 'nometa', 'missing'].includes(v)) return false;
  vid.variant = v;
  return true;
}

/** back to the start-up settings: no uploads, no job, defaults for variant, failure flag and cap */
function vidReset() {
  vid.variant = VID_DEFAULT_VARIANT;
  vid.fail = VID_DEFAULT_FAIL;
  vid.maxMb = VID_DEFAULT_MAX;
  vid.jobSeconds = 20;
  vid.hostile = false;
  vid.uploads.clear();
  vid.job = null;
  vid.snap = null;
}

function videoJobForSnapshot() {
  const j = vidJob();
  return j.status === 'running' ? { status: 'running', video_id: j.video_id, elapsed_s: j.elapsed_s } : null;
}

/** stop any running mock job (a scenario start or an engine reset does this) */
function vidAbort() {
  vidJob(); // settle a job whose time is up
  if (vid.job && vid.job.status === 'running') { vid.job.status = 'stopped'; vid.job.ended = Date.now(); vid.job.exit_code = -15; vid.job.message = 'Analysis stopped by the operator.'; }
}

function applyVideoSnapshot(snap) {
  const j = vidJob();
  const t = j.elapsed_s;
  snap.scenario = null;
  snap.ts = t;
  snap.label = vid.snap.label;
  snap.tier = vid.snap.tier;
  snap.mode = 'video';
  snap.guard = null;
  snap.inputs = [];
  for (const v of snap.vehicles) if (v.speed_kmh > 10) v.y = 100 - ((100 - v.y + t * 5) % 100);
  snap.timeline = [{ t: 0, kind: 'system', text: `Mock video analysis started, labelled ${vid.snap.label}` }];
  if (j.status !== 'running') snap.timeline.push({ t, kind: 'system', text: `Mock video analysis ${j.status}` });
}

function validateAnalyze(b, meta) {
  const bad = (m) => ({ error: m });
  if (!b || typeof b !== 'object') return bad('body must be a JSON object');
  if (b.label !== 'REAL' && b.label !== 'STAGED' && b.label !== 'SYNTHETIC') return bad('label must be REAL, STAGED or SYNTHETIC');
  const pts = b.image_points;
  if (!Array.isArray(pts) || pts.length !== 4) return bad('image_points must hold exactly 4 points');
  for (let i = 0; i < 4; i++) {
    const p = pts[i];
    if (!Array.isArray(p) || p.length !== 2 || !p.every((n) => typeof n === 'number' && Number.isFinite(n))) return bad(`image_points[${i}] must be [x, y] numbers`);
    if (p[0] < 0 || p[0] > meta.width || p[1] < 0 || p[1] > meta.height) return bad(`image_points[${i}] is outside the picture (0..${meta.width}, 0..${meta.height})`);
  }
  const cr = [];
  for (let i = 0; i < 4; i++) {
    const a = pts[i]; const c = pts[(i + 1) % 4]; const d = pts[(i + 2) % 4];
    cr.push((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0]));
  }
  if (cr.some((v) => Math.abs(v) < 1e-9)) return bad('image_points are collinear');
  if (cr.some((v) => Math.sign(v) !== Math.sign(cr[0]))) return bad('image_points must form a convex quadrilateral that does not cross itself');
  const range = (k, lo, hi) => (typeof b[k] === 'number' && Number.isFinite(b[k]) && b[k] >= lo && b[k] <= hi ? null : bad(`${k} must be a number from ${lo} to ${hi}`));
  const e = range('lane_width_m', 0.5, 30) || range('lane_length_m', 2, 200) || range('max_seconds', 5, 900) || range('fps', 2, 30);
  if (e) return e;
  if (b.direction !== 'toward_camera' && b.direction !== 'away_from_camera') return bad('direction must be toward_camera or away_from_camera');
  return null;
}

// A placeholder road scene, generated here as a PNG (no binary in the repo). Perspective road, lane marks, three cars.
let FRAME_PNG = null;
function framePng(W = 1280, H = 720) {
  if (FRAME_PNG) return FRAME_PNG;
  const raw = Buffer.alloc(H * (1 + W * 3));
  const horizon = H * 0.3;
  const cars = [[0.42, 0.50, '#C62828'], [0.58, 0.64, '#2E6FD8'], [0.5, 0.82, '#D9D9D9']]; // [lane position 0..1, t, colour]
  const hex = (s) => [parseInt(s.slice(1, 3), 16), parseInt(s.slice(3, 5), 16), parseInt(s.slice(5, 7), 16)];
  let o = 0;
  for (let y = 0; y < H; y++) {
    raw[o++] = 0;
    const t = (y - horizon) / (H - horizon);
    const left = W * (0.47 + (0.1 - 0.47) * t);
    const right = W * (0.53 + (0.9 - 0.53) * t);
    for (let x = 0; x < W; x++) {
      let c;
      if (y < horizon) c = [34 + (y / horizon) * 18, 44 + (y / horizon) * 20, 60 + (y / horizon) * 22];
      else if (x < left || x > right) c = [38, 52 + t * 14, 40];
      else {
        c = [58, 64, 74];
        const edge = 3 + 7 * t;
        if (x < left + edge || x > right - edge) c = [220, 220, 220];
        const u = (x - left) / (right - left);
        if (Math.abs(u - 0.5) < 0.006 + 0.004 * t && Math.floor(8 / (t + 0.06)) % 2 === 0) c = [230, 200, 70];
      }
      for (const [lane, ct, col] of cars) {
        const cy = horizon + ct * (H - horizon);
        const cw = (right - left) * 0.2 * (0.35 + ct);
        const cx = left + (right - left) * lane;
        const ch = cw * 0.62;
        if (Math.abs(x - cx) < cw / 2 && y > cy - ch && y < cy) {
          c = y < cy - ch * 0.55 ? [143, 182, 255] : hex(col);
          if (Math.abs(x - cx) > cw / 2 - 2 || y > cy - 2) c = [20, 20, 20];
        }
      }
      raw[o++] = c[0]; raw[o++] = c[1]; raw[o++] = c[2];
    }
  }
  const crcTable = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
  const crc = (buf) => { let c = 0xffffffff; for (const b of buf) c = crcTable[(c ^ b) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const td = Buffer.concat([Buffer.from(type, 'latin1'), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(td));
    return Buffer.concat([len, td, sum]);
  };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(W, 0); ihdr.writeUInt32BE(H, 4); ihdr[8] = 8; ihdr[9] = 2;
  FRAME_PNG = Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw, { level: 6 })), chunk('IEND', Buffer.alloc(0))]);
  return FRAME_PNG;
}

/** Read an upload body without keeping it: first bytes for the magic check, a byte count, and an optional slow-down so progress is visible. */
function readUpload(req, total, throttle) {
  return new Promise((resolve, reject) => {
    let n = 0;
    let head = Buffer.alloc(0);
    req.on('data', (c) => {
      n += c.length;
      if (head.length < 16) head = Buffer.concat([head, c.subarray(0, 16 - head.length)]);
      if (throttle && UPLOAD_DELAY_MS && total > 0) {
        req.pause();
        setTimeout(() => req.resume(), (UPLOAD_DELAY_MS * c.length) / total);
      }
    });
    req.on('end', () => resolve({ n, head }));
    req.on('error', reject);
  });
}

async function videoApi(req, res, url) {
  const m = req.method;
  const p = url.pathname;
  const fail = (status, error) => sendJSON(res, status, { ok: false, error });
  if (vid.variant === 'missing') { req.resume(); return fail(404, `no such endpoint ${m} ${p}`); } // an older server: no video routes at all
  if (p === '/api/video/capabilities' && m === 'GET') return sendJSON(res, 200, vidCaps());
  if (vid.variant === 'disabled') { req.resume(); return fail(403, VID_OFF_REASON); }

  if (p === '/api/video/upload' && m === 'POST') {
    const cl = req.headers['content-length'];
    if (cl === undefined || !/^\d+$/.test(cl)) { req.resume(); return fail(411, 'Content-Length is required'); }
    const size = Number(cl);
    const cleaned = cleanName(url.searchParams.get('name'));
    const name = cleaned.name || 'video';
    const ext = cleaned.ext;
    const tooBig = size > vid.maxMb * 1024 * 1024;
    const { n, head } = await readUpload(req, size, !tooBig);
    if (tooBig) return fail(413, `File is larger than the ${vid.maxMb} MB limit`);
    if (!VID_EXT.includes(ext)) return fail(415, `Extension "${ext || 'none'}" is not allowed. Use ${VID_EXT.join(', ')}`);
    if (!VID_MAGIC[ext](head)) return fail(415, 'The file contents do not look like a video of that type');
    const id = crypto.randomBytes(8).toString('hex');
    const video = { id, name, size_mb: Math.round((n / 1048576) * 100) / 100, ext, uploaded_at: new Date().toISOString() };
    vid.uploads.set(id, video);
    return sendJSON(res, 200, { ok: true, video });
  }

  if (p === '/api/video/job' && m === 'GET') return sendJSON(res, 200, vidJob());
  if (p === '/api/video/stop' && m === 'POST') {
    await readBody(req);
    vidAbort();
    mock.version++;
    broadcast(true);
    return sendJSON(res, 200, { ok: true, job: vidJob() });
  }

  const mm = /^\/api\/video\/([0-9a-f]{16})(?:\/(frame|analyze|delete))?$/.exec(p);
  if (!mm) return fail(404, `no such endpoint ${m} ${p}`);
  const [, id, sub] = mm;
  const video = vid.uploads.get(id);
  if (sub === 'analyze' || sub === 'delete') { if (m !== 'POST') return fail(405, 'POST only'); } else if (m !== 'GET') return fail(405, 'GET only');
  const body = m === 'POST' ? await readJSON(req) : null;
  if (!video) return fail(404, `no upload ${id}`);
  const stubValues = vid.variant === 'stub';
  const noCv2 = vid.variant === 'notready' || vid.variant === 'nometa';
  const meta = { id, name: video.name, size_mb: video.size_mb, width: 1280, height: 720, fps: 25, duration_s: stubValues ? null : 48.0, frame_uri: `/api/video/${id}/frame` };

  if (!sub) return noCv2 ? fail(501, 'OpenCV is not installed. pip install opencv-python') : sendJSON(res, 200, meta);
  if (sub === 'frame') {
    if (noCv2) return fail(501, 'OpenCV is not installed. pip install opencv-python');
    const png = framePng();
    res.writeHead(200, { 'Content-Type': 'image/png', 'Content-Length': png.length, 'Cache-Control': 'no-store', 'X-Ujaga-Mock': '1' });
    res.end(png);
    return;
  }
  if (sub === 'delete') {
    vidJob();
    if (vid.job && vid.job.status === 'running' && vid.job.video_id === id) return fail(409, 'That video is being analyzed. Stop the analysis first.');
    vid.uploads.delete(id);
    return sendJSON(res, 200, { ok: true });
  }
  // analyze
  const bad = validateAnalyze(body, meta);
  if (bad) return fail(400, bad.error);
  if (vid.variant === 'notready') return fail(409, 'not ready: install ultralytics and opencv-python');
  vidJob();
  if (vid.job && vid.job.status === 'running') return fail(409, 'An analysis is already running. Stop it first.');
  vidAbort();
  resetEngine();
  vid.job = {
    status: 'running', video_id: id, label: body.label, started_at: new Date().toISOString(), t0: Date.now(), ended: null, exit_code: null,
    message: '', max_seconds: body.max_seconds, fps: body.fps, fail: vid.fail,
  };
  vid.snap = { label: body.label, tier: body.label === 'REAL' ? 'T1' : body.label === 'SYNTHETIC' ? 'T3' : 'T2', t0: Date.now() };
  mock.version++;
  broadcast(true);
  return sendJSON(res, 200, { ok: true, job: vidJob() });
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
  if (p === '/api/sites' && m === 'GET') {
    if (mock.noRoutes) return sendJSON(res, 404, { ok: false, error: 'not found' });
    return sendJSON(res, 200, RT.sitesList(SITE, SCENARIOS_ALL.filter((s) => s.site_id === RT.DEFAULT_SITE_ID), mock.siteId));
  }
  if (p === '/api/site' && m === 'GET') {
    const want = url.searchParams.get('site_id');
    if (want && !mock.noRoutes && want !== RT.DEFAULT_SITE_ID && !RT.routeById(want)) return sendJSON(res, 400, { ok: false, error: `unknown site_id "${want}"` });
    const body = siteBody(want && !mock.noRoutes ? want : mock.siteId);
    if (mock.legacy) { const s0 = stripSite(body); if (body.site_id) s0.site_id = body.site_id; return sendJSON(res, 200, s0); }
    return sendJSON(res, 200, body);
  }
  if (p === '/api/scenarios' && m === 'GET') {
    const list = mock.noRoutes ? SCENARIOS_SITE1 : SCENARIOS_ALL.map(publicScenario);
    return sendJSON(res, 200, list);
  }
  if (p === '/api/state' && m === 'GET') return sendJSON(res, 200, buildSnapshot());
  if (p.startsWith('/api/video/')) return videoApi(req, res, url);

  if (p === '/api/scenario/start' && m === 'POST') {
    const b = await readJSON(req);
    const sc = resolveScenario(b.scenario_id);
    if (!sc || (mock.noRoutes && sc.site_id !== RT.DEFAULT_SITE_ID)) return sendJSON(res, 400, { ok: false, error: `unknown scenario_id "${b.scenario_id}"` });
    startScenario(sc, Number(b.speed) || 1);
    broadcast(true);
    return sendJSON(res, 200, mock.noRoutes ? { ok: true } : { ok: true, site_id: mock.siteId });
  }
  if (p === '/api/scenario/stop' && m === 'POST') {
    vidAbort();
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
    let out = clone(MARSHAL);
    const mdef = activeDef();
    if (mdef) out = RT.marshalFor(mdef, MARSHAL, inc);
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
    const want = b.site_id === undefined || b.site_id === null ? null : String(b.site_id);
    if (want && mock.noRoutes) return sendJSON(res, 400, { ok: false, error: 'site_id is not supported' });
    if (want && want !== 'all' && want !== RT.DEFAULT_SITE_ID && !RT.routeById(want)) return sendJSON(res, 400, { ok: false, error: `unknown site_id "${want}"` });
    const repeat = Math.min(Number(b.repeat) || 20, want === 'all' ? 10 : 50); // the real server caps repeat at 50 and "all" at 10
    const site1 = buildEval(repeat);
    if (want === 'all') mock.evalResult = RT.routesEval(site1, repeat);
    else if (want && want !== RT.DEFAULT_SITE_ID) mock.evalResult = RT.routeEvalResult(RT.routeById(want), site1, repeat);
    else mock.evalResult = want ? { ...site1, site_id: RT.DEFAULT_SITE_ID, short: 'Hospital A', kind: 'emergency_approach' } : site1;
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
  if (p === '/api/dev/fields' && m === 'GET') {
    // dev only: arms=0 drops arms_live, stages=0 drops stages and trace (v1.3 fields are optional)
    if (url.searchParams.has('arms')) mock.noArms = url.searchParams.get('arms') === '0';
    if (url.searchParams.has('stages')) mock.noStages = url.searchParams.get('stages') === '0';
    if (url.searchParams.has('routes')) { mock.noRoutes = url.searchParams.get('routes') === '0'; if (mock.noRoutes) mock.siteId = RT.DEFAULT_SITE_ID; }
    broadcast(true);
    return sendJSON(res, 200, { ok: true, noArms: mock.noArms, noStages: mock.noStages, noRoutes: mock.noRoutes });
  }
  if (p === '/api/dev/log' && m === 'GET') { console.log('[report]', url.searchParams.get('msg')); return sendJSON(res, 200, { ok: true }); }
  if (p === '/api/dev/legacy' && m === 'GET') {
    mock.legacy = url.searchParams.get('on') !== '0';
    mock.evalResult = null;
    broadcast(true);
    return sendJSON(res, 200, { ok: true, legacy: mock.legacy });
  }
  if (p === '/api/dev/reset' && m === 'GET') { mock.legacy = false; mock.noArms = false; mock.noStages = false; mock.noRoutes = false; mock.siteId = RT.DEFAULT_SITE_ID; mock.feedfault = args.includes('--feedfault'); vidReset(); resetEngine(); mock.evalResult = null; broadcast(true); return sendJSON(res, 200, { ok: true }); }
  if (p === '/api/dev/video' && m === 'GET') {
    // dev only: mode=ok|notready|disabled|stub|nometa  fail=0|1  max_mb=N  job_s=N (seconds to done)  hostile=0|1 (markup in the log)  reset=1
    const q = url.searchParams;
    if (q.get('reset') === '1') vidReset();
    if (q.has('mode')) { if (!setVideoVariant(q.get('mode'))) return sendJSON(res, 400, { ok: false, error: 'mode must be ok, notready, disabled, stub, nometa or missing' }); }
    if (q.has('fail')) vid.fail = q.get('fail') === '1';
    if (q.has('max_mb')) vid.maxMb = Math.max(1, Number(q.get('max_mb')) || 200);
    if (q.has('job_s')) vid.jobSeconds = Math.max(1, Number(q.get('job_s')) || 20);
    if (q.has('hostile')) vid.hostile = q.get('hostile') === '1';
    return sendJSON(res, 200, { ok: true, variant: vid.variant, fail: vid.fail, max_mb: vid.maxMb, job_s: vid.jobSeconds, hostile: vid.hostile });
  }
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
    if (req.method === 'GET' && !url.pathname.startsWith('/api/')) {
      // page URL switches for the video panel: /?video=notready|disabled|stub|nometa|ok and /?videofail=1
      if (url.searchParams.has('video')) setVideoVariant(url.searchParams.get('video'));
      if (url.searchParams.has('videofail')) vid.fail = url.searchParams.get('videofail') !== '0';
    }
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
