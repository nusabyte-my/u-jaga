#!/usr/bin/env node
/**
 * Smoke check for the web console. Works against the mock server or the real one.
 *   node web/dev/check.mjs [baseUrl]        default http://127.0.0.1:8767
 *   node web/dev/check.mjs [baseUrl] --mock also run the mock-only action-order tests
 *
 * 1. Every page, and every src/href/import/url() reachable from it, returns 200.
 * 2. No page, script or stylesheet references an external http(s) URL (offline rule).
 * 3. With --mock: legal and illegal incident action order, SSE, netprobe, eval, the v1.3 fields (arms_live, stages, trace) and legacy mode.
 * 4. Unit checks of the v1.3 modules (race, pipeline, action bar, presenter script, shortcuts) run first and need no server.
 */

const base = (process.argv.find((a) => /^https?:/.test(a)) || 'http://127.0.0.1:8767').replace(/\/$/, '');
const mockMode = process.argv.includes('--mock');
let failures = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'}  ${msg}`); if (!cond) failures++; };

// ---- unit checks: the pure geometry behind the video panel (no server needed)
{
  const G = await import(new URL('../js/video-geom.js', import.meta.url));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const rect = { left: 100, top: 50, width: 640, height: 360 }; // canvas box on screen, showing a 1280 x 720 frame
  ok(same(G.clientToImage(100, 50, rect, 1280, 720), [0, 0]), 'clientToImage: top-left corner of the box is image (0, 0)');
  ok(same(G.clientToImage(740, 410, rect, 1280, 720), [1280, 720]), 'clientToImage: bottom-right corner is image (1280, 720)');
  ok(same(G.clientToImage(420, 230, rect, 1280, 720), [640, 360]), 'clientToImage: the middle of the box is the middle of the frame');
  ok(same(G.clientToImage(110, 59, rect, 1280, 720), [20, 18]), 'clientToImage: 10 css px right and 9 down is 20 and 18 image px (2x scale)');
  ok(same(G.clientToImage(0, 0, rect, 1280, 720), [0, 0]) && same(G.clientToImage(5000, 5000, rect, 1280, 720), [1280, 720]), 'clientToImage: positions outside the box clamp to the frame');
  ok(same(G.clientToImage(300, 200, { left: 0, top: 0, width: 320, height: 240 }, 1920, 1080), [1800, 900]), 'clientToImage: a 320 x 240 box over a 1920 x 1080 frame scales x by 6 and y by 4.5');
  ok(G.clientToImage(1, 1, { left: 0, top: 0, width: 0, height: 0 }, 1280, 720) === null && G.clientToImage(1, 1, rect, 0, 720) === null, 'clientToImage: a zero-size box or frame gives null, never NaN');
  const back = G.imageToCss([640, 360], rect, 1280, 720);
  ok(same(back, [320, 180]), 'imageToCss is the inverse (image 640, 360 is css 320, 180 inside the box)');
  const p = [[100, 600], [1100, 600], [900, 300], [300, 300]];
  ok(G.hitTest(p, 52, 300, { width: 640, height: 360 }, 1280, 720, 16) === 0 && G.hitTest(p, 200, 100, { width: 640, height: 360 }, 1280, 720, 16) === -1, 'hitTest: finds the marker under the pointer and none when away');
  ok(G.hitTest([null, p[1], null, null], 550, 300, { width: 640, height: 360 }, 1280, 720, 16) === 1, 'hitTest: skips slots that are not placed yet');
  ok(G.validateQuad(p, 1280, 720).ok, 'validateQuad: a trapezoid in order is accepted');
  ok(!G.validateQuad([p[0], p[1], p[3], p[2]], 1280, 720).ok, 'validateQuad: a crossed (bow-tie) outline is refused');
  ok(!G.validateQuad([[0, 0], [10, 10], [20, 20], [30, 30]], 1280, 720).ok, 'validateQuad: four collinear points are refused');
  ok(!G.validateQuad([p[0], p[1], p[2], null], 1280, 720).ok && /3 of 4/.test(G.validateQuad([p[0], p[1], p[2], null], 1280, 720).reason), 'validateQuad: 3 points say "3 of 4 placed"');
  ok(!G.validateQuad([[0, 0], [2000, 0], [2000, 700], [0, 700]], 1280, 720).ok, 'validateQuad: a point outside the frame is refused');
  ok(!G.validateQuad([[100, 100], [100.5, 100], [100.5, 100.5], [100, 100.5]], 1280, 720).ok, 'validateQuad: a speck-sized quad is refused');
  ok(G.orderHint([[100, 100], [200, 100], [200, 400], [100, 400]]) !== null && G.orderHint(p) === null, 'orderHint: warns when points 1 and 2 are higher than 3 and 4, silent otherwise');
  ok(G.validateParams({ lane_width_m: '3.5', lane_length_m: '20', max_seconds: '120', fps: '10', direction: 'toward_camera' }).ok, 'validateParams: the defaults are valid');
  const bad = G.validateParams({ lane_width_m: '0.4', lane_length_m: '201', max_seconds: '4', fps: '31', direction: 'sideways' });
  ok(['lane_width_m', 'lane_length_m', 'max_seconds', 'fps', 'direction'].every((k) => bad.errors[k]), 'validateParams: every out-of-range value and a bad direction is reported');
  ok(G.validateParams({ lane_width_m: '', lane_length_m: 'x', max_seconds: '10', fps: '10', direction: 'toward_camera' }).errors.lane_width_m !== undefined, 'validateParams: blank and non-numeric boxes are errors');
  const exts = ['.mp4', '.mov'];
  ok(G.checkFile({ name: 'a.mp4', size: 5 }, { extensions: exts, max_mb: 1 }).ok && !G.checkFile({ name: 'a.exe', size: 5 }, { extensions: exts, max_mb: 1 }).ok, 'checkFile: extension allow-list');
  ok(!G.checkFile({ name: 'a.mp4', size: 1024 * 1024 + 1 }, { extensions: exts, max_mb: 1 }).ok && G.checkFile({ name: 'A.MP4', size: 1024 * 1024 }, { extensions: exts, max_mb: 1 }).ok, 'checkFile: size cap in MB, extension case-insensitive');
  ok(!G.checkFile({ name: 'noext', size: 5 }, null).ok && !G.checkFile({ name: 'a.mp4', size: 0 }, null).ok, 'checkFile: no extension and empty file are refused');
  ok(same(G.missingPackages({ cv2: false, ultralytics: false }), ['opencv-python', 'ultralytics']) && same(G.missingPackages({ cv2: true, ultralytics: true }), []), 'missingPackages names the pip packages');
  ok(G.sanitizeLogLine('a\u0007b\u001b[31m  c\u0000') === 'a b [31m c' && G.sanitizeLogLine('x'.repeat(400)).length === 300, 'sanitizeLogLine: control characters become spaces, 300 character cap');
  const body = G.buildAnalyzeBody({ label: 'STAGED', points: p, values: { lane_width_m: 3.5, lane_length_m: 20, max_seconds: 120, fps: 10 }, direction: 'toward_camera' });
  ok(body.label === 'STAGED' && body.image_points.length === 4 && body.image_points[0][0] === 100 && body.direction === 'toward_camera' && body.fps === 10, 'buildAnalyzeBody matches the contract body');
}

// ---- unit checks: contract v1.3 modules (pure functions, no server, no DOM)
{
  const S = await import(new URL('./shortcuts.test.mjs', import.meta.url));
  ok(S.failures === 0, `shortcuts: every key-handling check passes (${S.failures} failed; none fire while typing in an input, textarea or select)`);

  const R = await import(new URL('../js/race.js', import.meta.url));
  // the contract example, no true_start_s: elapsed comes from what is known
  const ex = { ts: 120, label: 'SYNTHETIC', arms_live: { note: 'Timer limits calibrated on synthetic normal runs', ujaga: { alert_t: 22.4 }, zone_timer: { T_s: 41, alert_t: null, would_alert_in_s: 18.6 }, global_timer: { T_s: 98, alert_t: null, would_alert_in_s: 75.6 } } };
  const m1 = R.raceModel(ex);
  ok(m1 && m1.arms.length === 3 && m1.synthetic && m1.note === 'Timer limits calibrated on synthetic normal runs', 'race: contract example gives three arms, SYNTHETIC and the note');
  ok(Math.abs(m1.elapsed - 22.4) < 1e-9, `race: with no true_start_s the clock falls back to the largest known time (${m1.elapsed})`);
  ok(m1.arms[1].readout === 'Would alert in 18.6 s' && m1.arms[1].limitText === 'limit T = 41.0 s' && m1.arms[0].readout === 'Alerted at 22.4 s', 'race: readouts are "Would alert in 18.6 s", "limit T = 41.0 s", "Alerted at 22.4 s"');
  ok(m1.axis.end === 100 && m1.arms[2].fillTo > 0 && m1.arms[1].fillTo === m1.elapsed, `race: shared axis ends at ${m1.axis.end} s and running bars fill to the clock`);
  ok(m1.diffs.length === 0, 'race: no "earlier" sentence until a timer has alerted');
  const fin = { ts: 150, arms_live: { label: 'SYNTHETIC', true_start_s: 12, ujaga: { alert_t: 22.4 }, zone_timer: { T_s: 41, alert_t: 41, would_alert_in_s: null }, global_timer: { T_s: 98, alert_t: 98, would_alert_in_s: null } } };
  const m2 = R.raceModel(fin);
  ok(m2.state === 'finished' && m2.axis.end === 100, `race: finished state, axis stays at ${m2.axis.end} s although the clock reads ${m2.elapsed} s`);
  ok(m2.diffs[0] === 'U-Jaga! alerted 18.6 s earlier than the zone timer on this run.' && m2.diffs[1].includes('75.6 s earlier than the global timer'), `race: the difference is plain text (${m2.diffs[0]})`);
  ok(R.gapText({ alertT: 30, label: 'U-Jaga!' }, { alertT: 20, label: 'Zone timer' }).includes('later') && R.gapText({ alertT: null }, { alertT: 20, label: 'Zone timer' }).includes('has not alerted'), 'race: "later" and "has not alerted" are said when true');
  ok(R.raceModel({}) === null && R.raceModel({ arms_live: null }) === null && R.raceModel({ arms_live: {} }) === null, 'race: no arms_live gives null (the card hides)');
  const idle = R.raceModel({ ts: 5, arms_live: { true_start_s: null, ujaga: { status: 'idle', alert_t: null }, zone_timer: { T_s: 41, status: 'idle' }, global_timer: { T_s: 98, status: 'idle' } } });
  ok(idle.state === 'idle' && idle.elapsed === null && idle.arms.every((x) => x.fillTo === 0), 'race: idle snapshot has empty bars and no clock');
  ok(R.raceModel({ label: 'LIVE INGEST', arms_live: { ujaga: { alert_t: 1 } } }).synthetic === false, 'race: not labelled SYNTHETIC when the engine label is not synthetic');

  const PL = await import(new URL('../js/pipeline.js', import.meta.url));
  const st = PL.cleanStages([{ id: 'perceive', label: 'Perceive', status: 'ok', text: 'x', t: 1 }, { id: 'detect', label: 'Detect', status: 'hold', text: 'y', t: null }, { id: 'verify', label: 'Verify', status: 'weird', text: 'z', t: 2 }, { id: 'plan', label: 'Plan', status: 'alert', t: 3 }, null, { nope: 1 }]);
  ok(st.length === 4 && st[2].status === 'idle' && st[1].t === null, 'pipeline: cleanStages drops junk, unknown status becomes idle, null t stays null');
  ok(PL.summarize(st).text === '1 of 4 clear, 1 holding, 1 alerting, 1 idle', `pipeline: header computed from rows ("${PL.summarize(st).text}")`);
  ok(PL.summarize(PL.cleanStages([{ id: 'a', status: 'ok' }, { id: 'b', status: 'ok' }, { id: 'c', status: 'hold' }])).text === '2 of 3 clear, 1 holding', 'pipeline: "2 of 3 clear, 1 holding"');
  ok(PL.decidingStage(st) === 'plan' && PL.decidingStage([{ id: 'a', status: 'hold' }]) === null, 'pipeline: only an alerting stage is deciding (a hold does not animate)');
  const ep = PL.createEpisodes();
  ep.feed(PL.cleanStages([{ id: 'verify', label: 'Verify', status: 'hold', t: 10 }]));
  ep.feed(PL.cleanStages([{ id: 'verify', label: 'Verify', status: 'ok', t: 44 }]));
  ok(ep.last().text === 'Verify held for 34.0 s, then clear.', `pipeline: one-line summary of a finished hold ("${ep.last() && ep.last().text}")`);
  const ep2 = PL.createEpisodes();
  ep2.feed(PL.cleanStages([{ id: 'verify', label: 'Verify', status: 'hold', t: null }]));
  ep2.feed(PL.cleanStages([{ id: 'verify', label: 'Verify', status: 'ok', t: null }]));
  ok(!/\d/.test(ep2.last().text), 'pipeline: no duration is shown when t is null');
  const dsc = PL.createDisclosure();
  ok(dsc.auto(true) === 'open' && dsc.open && dsc.auto(true) === 'keep' && dsc.auto(false) === 'close-soon' && dsc.forceClose() === false, 'pipeline: opens while live, then asks to close once it resolves');
  ok(PL.COLLAPSE_DELAY_MS === 600, 'pipeline: collapse delay is 600 ms');
  const d2 = PL.createDisclosure();
  d2.auto(true); d2.toggle();
  ok(d2.auto(false) === null && d2.open === false && d2.auto(true) === null && d2.manual, 'pipeline: a manual toggle stops the automatic behaviour');

  const AB = await import(new URL('../js/actionbar.js', import.meta.url));
  const inc = (o) => ({ id: 'INC-1', state: 'INCIDENT', confirmed: false, marshals_dispatched: false, diversion: { proposed: { route: 'east' }, approved: false }, ...o });
  const net = { connected: true, pending: null };
  let sm = AB.stepModel(inc(), net);
  ok(sm.map((x) => x.status).join() === 'current,todo,todo,todo' && sm[0].enabled && !sm[1].enabled && /Confirm the incident first/.test(sm[1].why), 'actionbar: only Confirm is current at the start, others say why');
  sm = AB.stepModel(inc({ confirmed: true }), net);
  ok(sm.map((x) => x.status).join() === 'done,current,todo,todo', 'actionbar: after Confirm, Approve is the current step');
  sm = AB.stepModel(inc({ confirmed: true, state: 'RESPONSE', marshals_dispatched: true, diversion: { proposed: { route: 'east' }, approved: true } }), net);
  ok(sm.map((x) => x.status).join() === 'done,done,done,current', 'actionbar: after Dispatch, Clear is current');
  sm = AB.stepModel(inc({ state: 'CLEARED', confirmed: true, marshals_dispatched: true, diversion: { approved: true } }), net);
  ok(sm.every((x) => x.status === 'done' && !x.enabled), 'actionbar: a cleared incident has four finished steps and nothing enabled');
  sm = AB.stepModel(inc(), { connected: false, pending: null });
  ok(sm.every((x) => !x.enabled) && sm[0].why === 'Server disconnected.', 'actionbar: disconnected disables every step with a reason');
  sm = AB.stepModel(inc(), { connected: true, pending: 'confirm' });
  ok(sm.every((x) => !x.enabled), 'actionbar: nothing is enabled while a step is in flight');

  const PN = await import(new URL('../js/panels.js', import.meta.url));
  const none = PN.metricCells({ detection_latency_s: null, false_advisories: null, network_rtt_ms: null, uplink_mbps: null, network_label: null });
  ok(none.cells.length === 0 && none.linkMeasured === false, 'metrics: with no data there are no cells, only the "Link not measured yet" line');
  const some = PN.metricCells({ detection_latency_s: 20, false_advisories: 0, network_rtt_ms: 12.5, uplink_mbps: null, network_label: 'U Mobile 5G', upload_p50_ms: 410, upload_p95_ms: 620, payload_kb: 3072, upload_runs: 20, upload_failures: 0 });
  ok(some.cells.map((c) => c.label).join('|') === 'Detection latency|False advisories|Network RTT|Network|Clip uplink p50 / p95' && some.linkMeasured, 'metrics: only cells that have data (uplink is missing, so no Uplink cell)');

  const PS = await import(new URL('../js/present-script.js', import.meta.url));
  ok(PS.BEATS.length === 6 && PS.BEATS.map((b) => b.n).join() === '1,2,3,4,5,6', 'present: six numbered beats');
  ok(PS.BEATS.map((b) => b.scenario).join() === 'S7_handover_long,S8_queue_leader_waits,S2_stalled_vehicle,S6_diversion_crossing_risk,S5_stale_conflicting_sensor,' && PS.BEATS.slice(0, 5).every((b) => b.speed === 8), 'present: scenarios and speed 8 match the contract, beat 6 has no scenario');
  ok(PS.BEATS.every((b) => !/\d/.test(b.say) && !/\d/.test(b.look) && !/\d/.test(b.title)), 'present: no digit appears in any sentence to say, look-at line or title (numbers come from the snapshot)');
  ok(PS.BEATS.every((b) => typeof b.live({ snap: null, config: {}, evalResult: null }) === 'string'), 'present: every live line copes with no snapshot');
  const snapI = { state: 'INCIDENT', incident: { id: 'INC-9', urgency: 'high', score: 0.82, age_s: 12.4, diversion: { proposed: { route: 'east', length_m: 168 }, rejected: [{ route: 'west', reason: 'ped_exposure on w3' }] } }, ...ex, feed: { status: 'lost', age_ms: 12000 }, stages: [{ id: 'verify', status: 'hold', text: 'Held back by guard x.' }], approach: { queue_len: 6 } };
  ok(/INC-9: urgency high, score 0.82, alert age 12 s/.test(PS.BEATS[2].live({ snap: snapI })) && /Zone timer: Would alert in 18.6 s/.test(PS.BEATS[2].live({ snap: snapI })), 'present: beat 3 line is built from the snapshot (incident and race numbers)');
  ok(/Rejected: west, ped_exposure on w3/.test(PS.BEATS[3].live({ snap: snapI })) && /Proposed: east route, 168 m/.test(PS.BEATS[3].live({ snap: snapI })), 'present: beat 4 line names the proposed and rejected routes from the incident');
  ok(/Feed: lost, 12.0 s old/.test(PS.BEATS[4].live({ snap: snapI })) && /Queue: 6/.test(PS.BEATS[1].live({ snap: snapI })), 'present: beats 2 and 5 read the queue and the feed');
  ok(/recall n\/a/.test(PS.BEATS[5].live({ evalResult: { arms: { ujaga: { label: 'U-Jaga!' } } } })), 'present: a missing eval number is shown as n/a');
  ok(PS.footerText({ label: 'SYNTHETIC', tier: 'T3' }) === 'Simulated data, tier T3' && PS.footerText({ label: 'REAL', tier: 'T1' }) === 'Real, tier T1', `present: footer follows the live tier ("${PS.footerText({ label: 'REAL', tier: 'T1' })}")`);
  const evAll = { sites: { 'site-demo-01': { arms: { ujaga: { label: 'U-Jaga!', recall: 0.5, false_alerts_per_normal_run: 0.25 } } }, 'site-x': { arms: { ujaga: { label: 'U-Jaga!', recall: 1 } } } }, summary: [] };
  ok(/recall 0\.50/.test(PS.BEATS[5].live({ evalResult: evAll, defaultSite: 'site-demo-01' })) && /recall 1\.00/.test(PS.BEATS[5].live({ evalResult: evAll, defaultSite: 'site-x' })) && /recall 0\.50/.test(PS.BEATS[5].live({ evalResult: evAll, defaultSite: 'nope' })), 'present: the proof beat reads the default route out of an all-routes eval result, else the first');
}

// ---- unit checks: contract v1.4 routes (map, route picker, grouped scenarios, per-route eval) with a fake DOM, no server
{
  const RTT = await import(new URL('./routes.test.mjs', import.meta.url));
  ok(RTT.failures === 0, `routes: every map, picker and eval-panel check passes (${RTT.failures} failed)`);
}


async function get(url) {
  const r = await fetch(url);
  return { status: r.status, text: await r.text(), type: r.headers.get('content-type') || '' };
}

const seen = new Map();
const externals = [];

function refsIn(text, kind, from) {
  const out = [];
  if (kind === 'html') {
    for (const m of text.matchAll(/\b(?:src|href)\s*=\s*"([^"]+)"/g)) out.push(m[1]);
  } else if (kind === 'js') {
    for (const m of text.matchAll(/\bimport\s+(?:[^'"()]*?\sfrom\s+)?['"]([^'"]+)['"]/g)) out.push(m[1]);
    for (const m of text.matchAll(/\bimport\(\s*['"]([^'"]+)['"]\s*\)/g)) out.push(m[1]);
  } else if (kind === 'css') {
    for (const m of text.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g)) out.push(m[1]);
    for (const m of text.matchAll(/@import\s+['"]([^'"]+)['"]/g)) out.push(m[1]);
  }
  return out.filter((r) => !r.startsWith('#') && !r.startsWith('data:') && !r.startsWith('mailto:') && !r.startsWith('javascript:'))
    .map((r) => ({ ref: r, from }));
}

async function crawl(url, from) {
  if (seen.has(url)) return;
  const res = await get(url);
  seen.set(url, res.status);
  ok(res.status === 200, `${res.status} ${url.replace(base, '') || '/'}${from ? `  (from ${from.replace(base, '') || '/'})` : ''}`);
  if (res.status !== 200) return;
  const kind = /html/.test(res.type) ? 'html' : /css/.test(res.type) ? 'css' : /javascript/.test(res.type) ? 'js' : null;
  if (!kind) return;
  // external URLs (the SVG namespace string is not a fetch)
  for (const m of res.text.matchAll(/https?:\/\/[^\s"'`)<>]+/g)) {
    if (/^https?:\/\/www\.w3\.org\/2000\/svg/.test(m[0])) continue;
    if (m[0].startsWith(base) || /^https?:\/\/(localhost|127\.0\.0\.1)/.test(m[0])) continue;
    externals.push(`${url.replace(base, '')}: ${m[0]}`);
  }
  for (const { ref } of refsIn(res.text, kind, url)) {
    if (/^https?:\/\//.test(ref)) { externals.push(`${url.replace(base, '')}: ${ref}`); continue; }
    await crawl(new URL(ref, url).toString(), url);
  }
}

console.log(`Checking ${base}`);
for (const page of ['/', '/marshal', '/phone']) await crawl(base + page, null);
ok(externals.length === 0, `no external http(s) references${externals.length ? ': ' + externals.join(' | ') : ''}`);

const api = async (method, path, body) => {
  const r = await fetch(base + path, { method, headers: body === undefined ? {} : { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  return { status: r.status, data };
};

// contract endpoints that exist on both servers
const site = await api('GET', '/api/site');
ok(site.status === 200 && site.data && site.data.site && site.data.site.zones && site.data.site.road_graph, 'GET /api/site has site.zones and site.road_graph');
const scs = await api('GET', '/api/scenarios');
ok(scs.status === 200 && Array.isArray(scs.data) && scs.data.length >= 6, `GET /api/scenarios returns ${scs.data && scs.data.length} scenarios`);
const st = await api('GET', '/api/state');
ok(st.status === 200 && st.data && typeof st.data.state === 'string', `GET /api/state state=${st.data && st.data.state}`);
const mar = await api('GET', '/api/marshal');
ok(mar.status === 200 && typeof mar.data.active === 'boolean', `GET /api/marshal active=${mar.data && mar.data.active}`);
const ping = await api('GET', '/api/netprobe/ping');
ok(ping.status === 200 && ping.data && 'ts' in ping.data, 'GET /api/netprobe/ping returns {ts}');
const up = await (await fetch(base + '/api/netprobe/upload', { method: 'POST', body: new Uint8Array(512 * 1024), headers: { 'Content-Type': 'application/octet-stream' } })).json();
ok(up.bytes === 512 * 1024, `POST /api/netprobe/upload counted ${up.bytes} bytes`);

// SSE: first message is a snapshot
{
  const ctrl = new AbortController();
  const r = await fetch(base + '/api/stream', { signal: ctrl.signal });
  const reader = r.body.getReader();
  let buf = '';
  const t0 = Date.now();
  while (!/\n\n/.test(buf) && Date.now() - t0 < 4000) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += new TextDecoder().decode(value);
  }
  ctrl.abort();
  const line = buf.split('\n').find((l) => l.startsWith('data:'));
  let msg = null;
  try { msg = JSON.parse(line.slice(5)); } catch { /* none */ }
  ok(r.headers.get('content-type').includes('text/event-stream') && msg && msg.type === 'snapshot' && msg.data && typeof msg.data.state === 'string', 'GET /api/stream sends a snapshot message');
}

if (mockMode) {
  const act = (id, action) => api('POST', `/api/incident/${id}/action`, { action });
  const start = async (id) => { await api('POST', '/api/scenario/stop', {}); return api('POST', '/api/scenario/start', { scenario_id: id, speed: 5 }); };
  const waitState = async (want, ms = 12000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      const s = (await api('GET', '/api/state')).data;
      if (s.state === want) return s;
      await new Promise((r) => setTimeout(r, 200));
    }
    return (await api('GET', '/api/state')).data;
  };

  await api('GET', '/api/dev/reset');
  const s0 = (await api('GET', '/api/state')).data;
  ok(s0.mock === true && s0.label === 'SYNTHETIC', 'mock snapshots carry mock:true and label SYNTHETIC');

  // ---- v1.4 routes
  {
    const DEF = 'site-demo-01';
    const sj = await api('GET', '/api/sites');
    const d = sj.data || {};
    ok(sj.status === 200 && d.default === DEF && d.active === DEF && Array.isArray(d.sites) && d.sites.length >= 3
      && d.sites.every((x) => x.id && x.name && x.short && x.kind && Number.isFinite(x.scenario_count) && typeof x.critical_access === 'boolean'), `routes: GET /api/sites has default, active and ${d.sites && d.sites.length} routes with id, name, short, kind, scenario_count, critical_access`);
    const all = (await api('GET', '/api/scenarios')).data;
    ok(all.every((x) => x.site_id && x.site_short && ['regression', 'heldout', 'transfer'].includes(x.group)), 'routes: every scenario carries site_id, site_short and a group');
    ok(new Set(all.map((x) => x.group)).size === 3 && all[0].site_id === DEF, 'routes: all three groups exist and site 1 comes first');
    ok(d.sites.every((x) => all.filter((sc) => sc.site_id === x.id).length === x.scenario_count), 'routes: scenario_count matches the scenario list for every route');
    const siteBy = async (id) => (await api('GET', `/api/site?site_id=${id}`)).data;
    const bodies = await Promise.all(d.sites.map((x) => siteBy(x.id)));
    ok(bodies.every((b, i) => b.site_id === d.sites[i].id && b.site.zones && b.site.road_graph), 'routes: GET /api/site?site_id= returns that route, with site_id at the top');
    ok(new Set(bodies.map((b) => JSON.stringify(Object.keys(b.site.zones)))).size >= 3 && !bodies.slice(1).some((b) => 'N_IN' in b.site.road_graph.nodes), 'routes: the other layouts differ in zones and graph (no N_IN)');
    ok(bodies.some((b) => !b.site.zones.handover_zone) && bodies.some((b) => !b.site.zones.crossing_zone), 'routes: one layout has no handover_zone and another has no crossing_zone');
    ok((await api('GET', '/api/site?site_id=nowhere')).status === 400, 'routes: unknown site_id gives 400');
    ok((await api('GET', '/api/site')).data.site_id === DEF, 'routes: GET /api/site with no argument is the active site');

    const other = d.sites.find((x) => x.id !== DEF && !bodies[d.sites.indexOf(x)].site.zones.crossing_zone);
    const oSc = all.find((x) => x.site_id === other.id && /stalled/.test(x.id));
    await api('POST', '/api/scenario/stop', {});
    const r0 = await api('POST', '/api/scenario/start', { scenario_id: oSc.id, speed: 5 });
    ok(r0.status === 200 && r0.data.site_id === other.id, `routes: starting ${oSc.id} switches the active site (response site_id ${r0.data.site_id})`);
    const sOther = (await api('GET', '/api/state')).data;
    ok(sOther.site_id === other.id && (await api('GET', '/api/sites')).data.active === other.id && (await api('GET', '/api/site')).data.site_id === other.id, 'routes: /api/state, /api/sites and /api/site all report the new active site');
    const zoneKeys = new Set(Object.keys(bodies[d.sites.indexOf(other)].site.zones));
    ok(sOther.vehicles.length > 0 && sOther.vehicles.every((v) => v.zone === null || zoneKeys.has(v.zone)), 'routes: vehicles on the other route report only zones that route has');
    const sInc = await waitState('INCIDENT');
    const geo = bodies[d.sites.indexOf(other)].site;
    const onGraph = (p) => Object.values(geo.road_graph.nodes).some((n) => n.xy[0] === p[0] && n.xy[1] === p[1]);
    ok(sInc.state === 'INCIDENT' && sInc.incident.diversion.proposed.polyline.every(onGraph), 'routes: the incident on the other route proposes a path made of that route\'s own nodes');
    const mOther = (await api('POST', '/api/incident/INC-001/action', { action: 'confirm' }));
    await api('POST', '/api/incident/INC-001/action', { action: 'approve_diversion' });
    await api('POST', '/api/incident/INC-001/action', { action: 'dispatch_marshals' });
    const mar2 = (await api('GET', '/api/marshal')).data;
    ok(mOther.status === 200 && mar2.active && mar2.route.polyline.every(onGraph), 'routes: /api/marshal follows the active route (route polyline on that route\'s nodes)');
    await start('S1_normal_flow');
    ok((await api('GET', '/api/state')).data.site_id === DEF, 'routes: starting a site 1 scenario switches back');

    const ev1 = (await api('POST', '/api/eval/run', { repeat: 20, site_id: other.id })).data;
    ok(ev1.site_id === other.id && ev1.short === other.short && Array.isArray(ev1.scenarios) && ev1.scenarios.length === other.scenario_count, 'routes: eval for one route returns that route\'s result with site_id and short');
    const evAll = (await api('POST', '/api/eval/run', { repeat: 50, site_id: 'all' })).data;
    ok(evAll.sites && Object.keys(evAll.sites).length === d.sites.length && Array.isArray(evAll.summary) && evAll.summary.length === d.sites.length && evAll.repeat <= 10, `routes: eval "all" returns the run_routes shape (sites, summary) and caps repeat at ${evAll.repeat}`);
    ok((await api('GET', '/api/eval')).data.sites !== undefined, 'routes: GET /api/eval returns the last result of whichever kind was run');
    ok((await api('POST', '/api/eval/run', { site_id: 'nowhere' })).status === 400, 'routes: eval for an unknown site_id gives 400');
    const ev0 = (await api('POST', '/api/eval/run', { repeat: 20 })).data;
    ok(ev0.arms && !ev0.sites, 'routes: eval with no site_id is the unchanged default-route result');

    // an older server: nothing of v1.4 is served, and the console must still work
    await api('GET', '/api/dev/fields?routes=0');
    const old = await api('GET', '/api/sites');
    const oldSc = (await api('GET', '/api/scenarios')).data;
    const oldState = (await api('GET', '/api/state')).data;
    ok(old.status === 404 && oldSc.every((x) => !('site_id' in x)) && !('site_id' in oldState) && !('site_id' in (await api('GET', '/api/site')).data), 'routes: with routes=0 the mock acts like a v1.3 server (404 on /api/sites, no site_id anywhere)');
    await api('GET', '/api/dev/fields?routes=1');
    await api('GET', '/api/dev/reset');
  }

  // dismiss path
  await start('S6_diversion_crossing_risk');
  let s = await waitState('INCIDENT');
  ok(s.state === 'INCIDENT' && s.incident && s.incident.id === 'INC-001', 'S6 reaches INCIDENT');
  ok(s.incident.diversion.rejected.length === 1 && s.incident.diversion.proposed.route === 'east', 'S6 incident has proposed east and one rejected route');
  let r = await act('INC-001', 'approve_diversion');
  ok(r.status === 409 && r.data.ok === false, `approve before confirm -> ${r.status} "${r.data.error}"`);
  r = await act('INC-001', 'dispatch_marshals');
  ok(r.status === 409, `dispatch before approve -> ${r.status}`);
  r = await act('INC-001', 'clear');
  ok(r.status === 409, `clear before dispatch -> ${r.status}`);
  r = await act('INC-001', 'confirm');
  ok(r.status === 200 && r.data.ok && r.data.incident.confirmed === true, 'confirm -> 200');
  r = await act('INC-001', 'confirm');
  ok(r.status === 409, `confirm twice -> ${r.status}`);
  r = await act('INC-001', 'dismiss');
  ok(r.status === 409, `dismiss after confirm -> ${r.status}`);
  let m = (await api('GET', '/api/marshal')).data;
  ok(m.active === false, '/api/marshal inactive before dispatch');
  r = await act('INC-001', 'approve_diversion');
  ok(r.status === 200 && r.data.incident.state === 'RESPONSE' && r.data.incident.diversion.approved, 'approve_diversion -> RESPONSE');
  m = (await api('GET', '/api/marshal')).data;
  ok(m.active === false, '/api/marshal still inactive after approve, before dispatch');
  r = await act('INC-001', 'clear');
  ok(r.status === 409, `clear before dispatch (after approve) -> ${r.status}`);
  r = await act('INC-001', 'dispatch_marshals');
  ok(r.status === 200 && r.data.incident.marshals_dispatched === true, 'dispatch_marshals -> 200');
  m = (await api('GET', '/api/marshal')).data;
  ok(m.active === true && m.route && m.route.turns.length > 0 && m.route.polyline.length > 1 && m.stand_points.length > 0, '/api/marshal active with route.turns, route.polyline and stand_points');
  r = await act('INC-001', 'clear');
  ok(r.status === 200 && r.data.incident.state === 'CLEARED', 'clear -> CLEARED');
  s = (await api('GET', '/api/state')).data;
  ok(s.state === 'CLEARED', 'snapshot state CLEARED');
  r = await act('NOPE', 'confirm');
  ok(r.status === 404, `unknown incident -> ${r.status}`);

  // dismiss path
  await start('S2_stalled_vehicle');
  s = await waitState('INCIDENT');
  r = await act('INC-001', 'dismiss');
  ok(r.status === 200, 'dismiss before confirm -> 200');
  s = (await api('GET', '/api/state')).data;
  ok(s.state !== 'INCIDENT' && s.incident === null && s.metrics.false_advisories === 1, `after dismiss state=${s.state}, false_advisories=${s.metrics.false_advisories}`);

  // guards in other scenarios
  await start('S5_stale_conflicting_sensor');
  s = await waitState('UNVERIFIED');
  ok(s.state === 'UNVERIFIED' && s.guard === 'stale_or_conflict' && s.inputs.some((i) => i.status === 'stale'), 'S5 reaches UNVERIFIED with a stale input');
  await start('S4_dropoff_pause');
  s = await waitState('WATCH');
  ok(s.state === 'WATCH' && s.guard === 'dwell_and_queue', 'S4 reaches WATCH with dwell_and_queue guard');
  await api('POST', '/api/scenario/stop', {});

  // netprobe, eval
  r = await api('POST', '/api/netprobe', { rtt_ms: 21.5, uplink_mbps: 48.2, network_label: 'U Mobile 5G' });
  ok(r.status === 200, 'POST /api/netprobe -> 200');
  s = (await api('GET', '/api/state')).data;
  ok(s.metrics.network_rtt_ms === 21.5 && s.metrics.network_label === 'U Mobile 5G', 'netprobe values appear in snapshot.metrics');
  let ev = await api('GET', '/api/eval');
  ok(ev.status === 200 && ev.data === null, 'GET /api/eval null before a run');
  ev = await api('POST', '/api/eval/run', { repeat: 20 });
  ok(ev.status === 200 && ev.data.scenarios.length === 9, 'POST /api/eval/run returns 9 scenarios (S1 to S9)');

  // ---- v1.1 fields on the mock (docs/CONTRACT_v1.1.md)
  const forceFx = (fx) => api('GET', `/api/dev/force?fx=${fx}`);
  await forceFx('normal');
  s = (await api('GET', '/api/state')).data;
  ok(s.tier === 'T3' && s.feed && s.feed.status === 'ok' && s.feed.text === null, 'normal: tier T3 and feed ok with null text');
  ok(['upload_p50_ms', 'upload_p95_ms', 'upload_runs', 'upload_failures', 'payload_kb'].every((k) => k in s.metrics), 'metrics carry the five upload_* keys');
  await forceFx('stale');
  s = (await api('GET', '/api/state')).data;
  ok(s.state === 'UNVERIFIED' && s.guard === 'stale_or_conflict' && s.feed.status === 'stale' && s.feed.text === 'Cannot confirm lane is clear' && s.feed.age_ms > 3000 && s.feed.age_ms <= 10000, 'stale: UNVERIFIED, guard stale_or_conflict, feed.text "Cannot confirm lane is clear", age 3 to 10 s');
  await forceFx('lost');
  s = (await api('GET', '/api/state')).data;
  ok(s.state === 'UNVERIFIED' && s.feed.status === 'lost' && s.feed.text === 'FEED LOST' && s.feed.age_ms > 10000, 'lost: UNVERIFIED, feed.text "FEED LOST", age over 10 s');
  await forceFx('handover');
  s = (await api('GET', '/api/state')).data;
  ok(s.state === 'WATCH' && s.guard === 'handover_zone' && s.incident === null, 'handover: WATCH with guard handover_zone, no incident');
  await forceFx('bypass');
  s = (await api('GET', '/api/state')).data;
  const a0 = s.incident && s.incident.age_s;
  ok(s.state === 'INCIDENT' && s.incident.via === 'bypass' && s.incident.unverified === false && typeof a0 === 'number', 'bypass: INCIDENT via bypass with age_s and unverified:false');
  await new Promise((r) => setTimeout(r, 1200));
  s = (await api('GET', '/api/state')).data;
  ok(s.incident.age_s > a0, `incident.age_s grows between snapshots (${a0} -> ${s.incident.age_s})`);
  const site11 = (await api('GET', '/api/site')).data;
  ok(typeof site11.site.name === 'string' && site11.site.zones.handover_zone && site11.site.zones.handover_zone.never_alerts === true && site11.site.zones.access_zone.label === 'L  ETD approach lane', 'site.name, zone labels and handover_zone (never_alerts) are served');
  ok(site11.config.feed_lost_after_ms === 10000, 'config.feed_lost_after_ms is served');
  const e11 = ev.data;
  ok(e11.arms && ['ujaga', 'zone_timer', 'global_timer'].every((k) => e11.arms[k] && typeof e11.arms[k].label === 'string' && 'recall' in e11.arms[k] && 'false_alerts_per_normal_run' in e11.arms[k] && 'latency_s' in e11.arms[k]), 'eval.arms has ujaga, zone_timer, global_timer');
  ok(typeof e11.arms.zone_timer.T_s === 'number' && typeof e11.arms.global_timer.T_s === 'number', 'timer arms carry the calibrated T_s');
  ok(e11.scenarios.every((r) => r.arms && r.arms.ujaga && r.arms.zone_timer && r.arms.global_timer && 'advisories' in r.arms.ujaga && 'false_alerts' in r.arms.ujaga && 'latency_s' in r.arms.ujaga), 'every scenario row has arms with advisories, false_alerts, latency_s');
  ok(typeof e11.note === 'string' && e11.note.includes(String(e11.arms.zone_timer.false_alerts)), 'eval.note is a string built from the arms numbers');
  r = await api('POST', '/api/netprobe', { rtt_ms: 12.5, uplink_mbps: 40, network_label: 'U Mobile 5G', upload_p50_ms: 410, upload_p95_ms: 620, upload_runs: 20, upload_failures: 0, payload_kb: 3072 });
  s = (await api('GET', '/api/state')).data;
  ok(r.status === 200 && s.metrics.upload_p50_ms === 410 && s.metrics.upload_p95_ms === 620 && s.metrics.upload_runs === 20 && s.metrics.upload_failures === 0 && s.metrics.payload_kb === 3072, 'netprobe upload_* fields appear in snapshot.metrics');
  r = await api('POST', '/api/netprobe', { rtt_ms: 9 });
  s = (await api('GET', '/api/state')).data;
  ok(s.metrics.upload_p50_ms === null && s.metrics.payload_kb === null, 'upload_* keys go back to null when absent');
  const big = await fetch(base + '/api/netprobe/upload', { method: 'POST', body: new Uint8Array(8 * 1024 * 1024 + 1024), headers: { 'Content-Type': 'application/octet-stream' } });
  ok(big.status === 413, `upload above 8 MB -> ${big.status}`);
  const fiveMb = await (await fetch(base + '/api/netprobe/upload', { method: 'POST', body: new Uint8Array(5 * 1024 * 1024), headers: { 'Content-Type': 'application/octet-stream' } })).json();
  ok(fiveMb.bytes === 5 * 1024 * 1024, `upload of 5 MB is accepted (${fiveMb.bytes} bytes)`);
  // idle: no feed fault claimed
  await api('GET', '/api/dev/reset');
  s = (await api('GET', '/api/state')).data;
  ok(s.feed && s.feed.status === 'ok' && s.feed.age_ms === null && s.feed.text === null, 'idle mock: feed ok with age_ms null and text null');
  // scripted S5: ok -> stale -> lost
  await start('S5_stale_conflicting_sensor');
  const seenFeed = new Set();
  for (let i = 0; i < 60 && !seenFeed.has('lost'); i++) {
    seenFeed.add((await api('GET', '/api/state')).data.feed.status);
    await new Promise((r2) => setTimeout(r2, 250));
  }
  ok(['ok', 'stale', 'lost'].every((k) => seenFeed.has(k)), `S5 script shows the feed going ${[...seenFeed].join(' -> ')}`);
  await api('POST', '/api/scenario/stop', {});
  await api('GET', '/api/dev/reset');

  // ---- v1.2 video upload on the mock (docs/CONTRACT_v1.2_video_upload.md)
  const dev = (q) => api('GET', `/api/dev/video?${q}`);
  const fakeMp4 = (n) => { const b = Buffer.alloc(n); b.writeUInt32BE(24, 0); b.write('ftyp', 4, 'latin1'); b.write('isom', 8, 'latin1'); return b; };
  const upload = async (name, body, headers = {}) => {
    const r = await fetch(`${base}/api/video/upload?name=${encodeURIComponent(name)}`, { method: 'POST', body, headers: { 'Content-Type': 'application/octet-stream', ...headers } });
    let data = null;
    try { data = await r.json(); } catch { /* empty */ }
    return { status: r.status, data };
  };
  const good = () => ({ label: 'STAGED', image_points: [[120, 640], [1180, 640], [900, 300], [380, 300]], lane_width_m: 3.5, lane_length_m: 20, direction: 'toward_camera', max_seconds: 120, fps: 10 });
  const waitJob = async (pred, ms = 9000) => {
    const t0 = Date.now();
    let j;
    while (Date.now() - t0 < ms) { j = (await api('GET', '/api/video/job')).data; if (pred(j)) return j; await new Promise((r2) => setTimeout(r2, 150)); }
    return j;
  };

  await dev('reset=1&job_s=3');
  let cap = (await api('GET', '/api/video/capabilities')).data;
  ok(cap.enabled === true && cap.ready === true && cap.stub === false && cap.max_mb === 200 && Array.isArray(cap.extensions) && cap.extensions.includes('.mp4') && typeof cap.install_hint === 'string' && cap.defaults.lane_width_m === 3.5, 'video: capabilities (ok variant) has enabled, ready, stub, max_mb, extensions, install_hint, defaults');
  let jb = (await api('GET', '/api/video/job')).data;
  ok(jb.status === 'idle' && Array.isArray(jb.log_tail) && jb.video_id === null, 'video: job is idle before any analysis');
  s = (await api('GET', '/api/state')).data;
  ok(s.video_job === null, 'video: snapshot.video_job is null when idle');

  // upload: happy path, name sanitising, and every refusal
  r = await upload('clip.mp4', fakeMp4(300 * 1024));
  const vid1 = r.data && r.data.video;
  ok(r.status === 200 && r.data.ok && /^[0-9a-f]{16}$/.test(vid1.id) && vid1.name === 'clip.mp4' && vid1.ext === '.mp4' && typeof vid1.size_mb === 'number' && typeof vid1.uploaded_at === 'string', `video: upload ok -> ${r.status} id ${vid1 && vid1.id}`);
  r = await upload('../../etc/<b>evil</b>\u0007.mp4', fakeMp4(2048));
  ok(r.status === 200 && !/[\\/\u0000-\u001f]/.test(r.data.video.name) && r.data.video.name.endsWith('.mp4'), `video: upload name is stripped of paths and control characters (${JSON.stringify(r.data && r.data.video && r.data.video.name)})`);
  const evilId = r.data.video.id;
  r = await upload('a'.repeat(120) + '.mp4', fakeMp4(2048));
  ok(r.status === 200 && r.data.video.name.length <= 80, `video: upload name capped at 80 characters (${r.data.video && r.data.video.name.length})`);
  r = await upload('virus.exe', fakeMp4(2048));
  ok(r.status === 415, `video: wrong extension -> ${r.status}`);
  r = await upload('fake.mp4', Buffer.from('this is not a video at all'));
  ok(r.status === 415, `video: bad magic bytes -> ${r.status}`);
  {
    const http = await import('node:http');
    const status = await new Promise((resolve) => {
      const rq = http.request({ host: new URL(base).hostname, port: new URL(base).port, path: '/api/video/upload?name=x.mp4', method: 'POST', headers: { 'Transfer-Encoding': 'chunked', 'Content-Type': 'application/octet-stream' } }, (rs) => { rs.resume(); resolve(rs.statusCode); });
      rq.on('error', () => resolve(0));
      rq.write(fakeMp4(100)); rq.end();
    });
    ok(status === 411, `video: no Content-Length -> ${status}`);
  }
  await dev('max_mb=1');
  r = await upload('big.mp4', fakeMp4(1.5 * 1024 * 1024));
  ok(r.status === 413, `video: over the size cap -> ${r.status}`);
  r = await upload('small.mp4', fakeMp4(0.5 * 1024 * 1024));
  ok(r.status === 200, `video: under a 1 MB cap -> ${r.status}`);
  await dev('max_mb=200');

  // metadata and frame
  r = await api('GET', `/api/video/${vid1.id}`);
  ok(r.status === 200 && r.data.width === 1280 && r.data.height === 720 && r.data.fps > 0 && r.data.duration_s > 0 && r.data.frame_uri === `/api/video/${vid1.id}/frame` && r.data.name === 'clip.mp4', 'video: metadata has width, height, fps, duration_s and frame_uri');
  const fr = await fetch(`${base}/api/video/${vid1.id}/frame`);
  const frBytes = Buffer.from(await fr.arrayBuffer());
  ok(fr.status === 200 && /^image\//.test(fr.headers.get('content-type')) && frBytes.length > 1000 && frBytes.subarray(1, 4).toString() === 'PNG', `video: frame is an image (${fr.headers.get('content-type')}, ${frBytes.length} bytes, generated in code)`);
  r = await api('GET', '/api/video/0123456789abcdef');
  ok(r.status === 404, `video: unknown id -> ${r.status}`);

  // analyze: validation
  const post = (b) => api('POST', `/api/video/${vid1.id}/analyze`, b);
  r = await post({ ...good(), image_points: good().image_points.slice(0, 3) });
  ok(r.status === 400 && /4 points/.test(r.data.error), `video: 3 points -> ${r.status} "${r.data.error}"`);
  r = await post({ ...good(), label: 'FAKE' });
  ok(r.status === 400, `video: unknown label -> ${r.status}`);
  r = await post({ ...good(), image_points: [[120, 640], [1180, 640], [900, 300], [380, 9999]] });
  ok(r.status === 400, `video: point outside the frame -> ${r.status}`);
  r = await post({ ...good(), image_points: [[0, 0], [10, 10], [20, 20], [30, 30]] });
  ok(r.status === 400, `video: collinear points -> ${r.status}`);
  r = await post({ ...good(), image_points: [[120, 640], [1180, 640], [380, 300], [900, 300]] });
  ok(r.status === 400, `video: crossing outline -> ${r.status}`);
  r = await post({ ...good(), lane_width_m: 99 });
  ok(r.status === 400, `video: lane width out of range -> ${r.status}`);
  r = await post({ ...good(), fps: 1 });
  ok(r.status === 400, `video: fps out of range -> ${r.status}`);
  r = await post({ ...good(), direction: 'sideways' });
  ok(r.status === 400, `video: bad direction -> ${r.status}`);
  r = await api('POST', '/api/video/0123456789abcdef/analyze', good());
  ok(r.status === 404, `video: analyze on an unknown id -> ${r.status}`);

  // analyze: a staged run goes running -> done, snapshots show T2 and vehicles
  r = await post(good());
  ok(r.status === 200 && r.data.ok && r.data.job.status === 'running' && r.data.job.video_id === vid1.id && r.data.job.label === 'STAGED', 'video: analyze -> 200 with a running job');
  r = await post(good());
  ok(r.status === 409, `video: second analyze while running -> ${r.status} "${r.data.error}"`);
  r = await api('POST', `/api/video/${vid1.id}/delete`, {});
  ok(r.status === 409, `video: delete while that video is running -> ${r.status}`);
  s = (await api('GET', '/api/state')).data;
  ok(s.video_job && s.video_job.status === 'running' && s.video_job.video_id === vid1.id && typeof s.video_job.elapsed_s === 'number', 'video: snapshot.video_job while running');
  ok(s.tier === 'T2' && s.label === 'STAGED' && s.vehicles.length > 0 && s.state === 'NORMAL', `video: running snapshot shows tier ${s.tier}, label ${s.label}, ${s.vehicles.length} vehicles`);
  jb = (await api('GET', '/api/video/job')).data;
  ok(jb.status === 'running' && jb.log_tail.length >= 3 && jb.log_tail.length <= 20 && jb.log_tail.every((l) => l.length <= 300) && jb.progress && typeof jb.progress.frames === 'number', 'video: running job has log_tail (3 to 20 lines) and progress counts');
  jb = await waitJob((j) => j.status !== 'running');
  ok(jb.status === 'done' && jb.exit_code === 0 && /finished/i.test(jb.message), `video: job reached ${jb.status} (exit ${jb.exit_code}) "${jb.message}"`);
  s = (await api('GET', '/api/state')).data;
  ok(s.video_job === null && s.tier === 'T2' && s.vehicles.length > 0, 'video: after done, video_job is null and the tier stays T2');
  r = await api('POST', `/api/video/${vid1.id}/delete`, {});
  ok(r.status === 200 && r.data.ok, 'video: delete after the job -> 200');
  r = await api('GET', `/api/video/${vid1.id}`);
  ok(r.status === 404, `video: deleted upload is gone -> ${r.status}`);

  // REAL label gives T1, and Stop is safe whether or not a job runs
  await dev('job_s=20');
  r = await api('POST', `/api/video/${evilId}/analyze`, { ...good(), label: 'REAL' });
  s = (await api('GET', '/api/state')).data;
  ok(r.status === 200 && s.tier === 'T1' && s.label === 'REAL', `video: label REAL -> tier ${s.tier}`);
  r = await api('POST', '/api/video/stop', {});
  ok(r.status === 200 && r.data.ok && r.data.job.status === 'stopped', `video: stop -> job ${r.data.job && r.data.job.status}`);
  r = await api('POST', '/api/video/stop', {});
  ok(r.status === 200 && r.data.ok, 'video: stop when nothing runs is safe');
  s = (await api('GET', '/api/state')).data;
  ok(s.video_job === null, 'video: snapshot.video_job is null after stop');

  // failure case: exit code 2 with the install hint
  await dev('fail=1&job_s=20&hostile=1');
  r = await api('POST', `/api/video/${evilId}/analyze`, good());
  jb = await waitJob((j) => j.status !== 'running');
  ok(r.status === 200 && jb.status === 'failed' && jb.exit_code === 2 && /install/i.test(jb.message), `video: failure case -> ${jb.status}, exit ${jb.exit_code}, "${jb.message}"`);
  ok(jb.log_tail.some((l) => l.includes('<img')), 'video: hostile log lines are served as plain strings (the UI must show them as text)');
  await dev('fail=0&hostile=0');

  // variants
  await dev('mode=notready');
  cap = (await api('GET', '/api/video/capabilities')).data;
  ok(cap.enabled === true && cap.ready === false && cap.cv2 === false && cap.ultralytics === false && /pip install/.test(cap.install_hint), 'video: ?video=notready -> ready false with the install hint');
  r = await api('GET', `/api/video/${evilId}`);
  ok(r.status === 501 && /OpenCV/.test(r.data.error), `video: notready metadata -> ${r.status} "${r.data.error}"`);
  r = await api('POST', `/api/video/${evilId}/analyze`, good());
  ok(r.status === 409 && /not ready/.test(r.data.error), `video: notready analyze -> ${r.status} "${r.data.error}"`);
  await dev('mode=stub');
  cap = (await api('GET', '/api/video/capabilities')).data;
  r = await api('GET', `/api/video/${evilId}`);
  ok(cap.stub === true && cap.ready === true && r.status === 200 && r.data.duration_s === null && r.data.width === 1280, 'video: stub variant -> stub true, ready true, fixed 1280x720 and duration null');
  await dev('mode=disabled');
  cap = (await api('GET', '/api/video/capabilities')).data;
  ok(cap.enabled === false && cap.loopback_only === false && /localhost only/.test(cap.reason), `video: ?video=disabled -> enabled false, reason "${cap.reason}"`);
  const upD = await upload('x.mp4', fakeMp4(100));
  const metaD = await api('GET', `/api/video/${evilId}`);
  const jobD = await api('GET', '/api/video/job');
  const stopD = await api('POST', '/api/video/stop', {});
  const anaD = await api('POST', `/api/video/${evilId}/analyze`, good());
  const delD = await api('POST', `/api/video/${evilId}/delete`, {});
  ok([upD, metaD, jobD, stopD, anaD, delD].every((x) => x.status === 403), `video: every route except capabilities is 403 when disabled (${[upD, metaD, jobD, stopD, anaD, delD].map((x) => x.status).join(' ')})`);
  await dev('reset=1');
  await api('GET', '/api/dev/reset');
  // page URL switches (the same toggles the mock accepts on a page GET)
  await fetch(`${base}/?video=notready`);
  cap = (await api('GET', '/api/video/capabilities')).data;
  ok(cap.ready === false, 'video: page URL /?video=notready switches the variant');
  await fetch(`${base}/?video=ok&videofail=0`);
  cap = (await api('GET', '/api/video/capabilities')).data;
  ok(cap.ready === true, 'video: page URL /?video=ok switches it back');

  // ---- v1.3 fields on the mock (docs/CONTRACT_v1.3_ux.md): arms_live, stages, trace
  await api('GET', '/api/dev/reset');
  s = (await api('GET', '/api/state')).data;
  ok(s.arms_live && s.arms_live.ujaga && s.arms_live.zone_timer && s.arms_live.global_timer && typeof s.arms_live.note === 'string', 'v1.3: snapshot carries arms_live with ujaga, zone_timer, global_timer and a note');
  ok(Array.isArray(s.stages) && s.stages.length === 7 && s.stages.map((x) => x.id).join() === 'perceive,detect,verify,analyze,plan,alert,human' && s.stages.every((x) => x.status === 'idle' && x.t === null), 'v1.3: idle snapshot has seven stages, all idle, t null');
  ok(Array.isArray(s.trace) && s.trace.length === 0, 'v1.3: idle trace is empty');
  // scripted S2: the stall starts, hold, then alert; the timers fill and alert on the engine clock
  await api('POST', '/api/scenario/stop', {});
  await api('POST', '/api/scenario/start', { scenario_id: 'S2_stalled_vehicle', speed: 20 });
  const seen = { holdDetect: false, alertDetect: false, counting: false, uj: null, zone: null, global: null, wouldDrops: false };
  let prevWould = null;
  for (let i = 0; i < 160; i++) {
    const sn = (await api('GET', '/api/state')).data;
    const a = sn.arms_live;
    const stg = Object.fromEntries(sn.stages.map((x) => [x.id, x]));
    if (stg.detect.status === 'hold' && sn.state === 'WATCH') seen.holdDetect = true;
    if (stg.detect.status === 'alert' && stg.alert.status === 'alert' && stg.human.status === 'hold') seen.alertDetect = true;
    if (a.zone_timer.would_alert_in_s !== null) { seen.counting = true; if (prevWould !== null && a.zone_timer.would_alert_in_s < prevWould) seen.wouldDrops = true; prevWould = a.zone_timer.would_alert_in_s; }
    seen.uj = a.ujaga.alert_t ?? seen.uj; seen.zone = a.zone_timer.alert_t ?? seen.zone; seen.global = a.global_timer.alert_t ?? seen.global;
    if (seen.global !== null) break;
    await new Promise((r2) => setTimeout(r2, 100));
  }
  ok(seen.holdDetect, 'v1.3: during the stall Detect is hold while the state is WATCH');
  ok(seen.alertDetect, 'v1.3: after the alert, Detect and Alert are alert and Human is hold (waiting for the operator)');
  ok(seen.counting && seen.wouldDrops, 'v1.3: zone_timer.would_alert_in_s counts down during the stall');
  ok(typeof seen.uj === 'number' && seen.zone === 41 && seen.global === 98 && seen.uj < seen.zone && seen.zone < seen.global, `v1.3: alert_t fills in order: U-Jaga! ${seen.uj}, zone timer ${seen.zone}, global timer ${seen.global}`);
  s = (await api('GET', '/api/state')).data;
  ok(s.arms_live.zone_timer.T_s === 41 && s.arms_live.global_timer.T_s === 98 && s.arms_live.zone_timer.would_alert_in_s === null && typeof s.arms_live.true_start_s === 'number', 'v1.3: T_s always present, would_alert_in_s null once alerted, true_start_s present');
  ok(s.trace.length >= 7 && s.trace.every((x) => typeof x.t === 'number' && typeof x.stage === 'string' && typeof x.text === 'string') && s.stages.every((x) => x.t === null || typeof x.t === 'number'), `v1.3: trace has ${s.trace.length} entries with t, stage, text`);
  await api('POST', '/api/scenario/stop', {});
  // S7: a stall that never alerts. Verify holds, nothing alerts.
  await api('POST', '/api/scenario/start', { scenario_id: 'S7_handover_long', speed: 20 });
  await waitState('WATCH', 8000);
  await new Promise((r2) => setTimeout(r2, 500));
  s = (await api('GET', '/api/state')).data;
  ok(s.stages.find((x) => x.id === 'verify').status === 'hold' && s.stages.every((x) => x.status !== 'alert') && s.arms_live.ujaga.alert_t === null && s.arms_live.zone_timer.status === 'idle', 'v1.3: S7 handover bay: Verify holds, no stage alerts, zone timer idle');
  await api('POST', '/api/scenario/stop', {});
  await api('GET', '/api/dev/legacy?on=1');
  await forceFx('incident');
  s = (await api('GET', '/api/state')).data;
  ok(!('arms_live' in s) && !('stages' in s) && !('trace' in s) && !('tier' in s) && !('feed' in s), 'v1.3: legacy mode strips arms_live, stages, trace and the v1.1 fields');
  await api('GET', '/api/dev/legacy?on=0');
  await api('GET', '/api/dev/fields?arms=0');
  s = (await api('GET', '/api/state')).data;
  ok(!('arms_live' in s) && Array.isArray(s.stages), 'v1.3: /api/dev/fields?arms=0 drops only arms_live');
  await api('GET', '/api/dev/fields?arms=1&stages=0');
  s = (await api('GET', '/api/state')).data;
  ok(!('stages' in s) && !('trace' in s) && !!s.arms_live, 'v1.3: /api/dev/fields?stages=0 drops only stages and trace');
  await api('GET', '/api/dev/reset');
} else {
  // Real server: report the v1.1 fields without failing, so this works before and after Track D lands them.
  const note = (cond, msg) => console.log(`${cond ? 'PASS' : 'NOTE'}  v1.1 ${msg}${cond ? '' : ' (not served yet)'}`);
  note(typeof site.data.site.name === 'string', 'site.name');
  note(!!(site.data.site.zones && site.data.site.zones.handover_zone), 'site.zones.handover_zone');
  note(typeof st.data.tier === 'string', 'snapshot.tier');
  note(!!(st.data.feed && typeof st.data.feed.status === 'string'), 'snapshot.feed');
  note(!!st.data.metrics && 'upload_p50_ms' in st.data.metrics, 'snapshot.metrics.upload_*');
  const ev0 = await api('GET', '/api/eval');
  // v1.4 routes: strict when the server serves them, a NOTE when it does not yet
  const rs = await api('GET', '/api/sites');
  console.log(`${rs.status === 200 ? 'PASS' : 'NOTE'}  v1.4 GET /api/sites${rs.status === 200 ? '' : ' (not served yet)'}`);
  if (rs.status === 200) {
    const sites = rs.data.sites || [];
    ok(typeof rs.data.default === 'string' && sites.length >= 1 && sites.every((x) => x.id && x.short && Number.isFinite(x.scenario_count)), `real /api/sites: default and ${sites.length} routes with id, short, scenario_count`);
    const scr = (await api('GET', '/api/scenarios')).data;
    ok(scr.every((x) => x.site_id && x.site_short && ['regression', 'heldout', 'transfer'].includes(x.group)), 'real scenarios carry site_id, site_short and group');
    for (const x of sites) {
      const sb = await api('GET', `/api/site?site_id=${encodeURIComponent(x.id)}`);
      ok(sb.status === 200 && sb.data.site_id === x.id && sb.data.site && sb.data.site.zones && sb.data.site.road_graph, `real /api/site?site_id=${x.id} returns that route`);
    }
  }
  note(!!(ev0.data && ev0.data.arms), 'GET /api/eval arms');
  note(!!(ev0.data && typeof ev0.data.note === 'string'), 'GET /api/eval note');
  // v1.3 fields: strict when the server serves them (the shape must match the contract), a NOTE when it does not yet
  const n13 = (cond, msg) => console.log(`${cond ? 'PASS' : 'NOTE'}  v1.3 ${msg}${cond ? '' : ' (not served yet)'}`);
  const sa = st.data;
  n13(Array.isArray(sa.stages), 'snapshot.stages');
  if (Array.isArray(sa.stages)) {
    ok(sa.stages.length === 7 && sa.stages.map((x) => x.id).join() === 'perceive,detect,verify,analyze,plan,alert,human', `real stages: seven, in order (${sa.stages.map((x) => x.id).join(' ')})`);
    ok(sa.stages.every((x) => ['idle', 'ok', 'hold', 'alert'].includes(x.status) && typeof x.text === 'string' && (x.t === null || typeof x.t === 'number') && typeof x.label === 'string'), 'real stages: status is idle, ok, hold or alert; text is a string; t is a number or null');
  }
  n13(Array.isArray(sa.trace), 'snapshot.trace');
  if (Array.isArray(sa.trace)) ok(sa.trace.every((x) => typeof x.t === 'number' && typeof x.stage === 'string' && typeof x.text === 'string'), 'real trace entries have t, stage, text');
  n13(sa.arms_live !== undefined, 'snapshot.arms_live');
  if (sa.arms_live) {
    const al = sa.arms_live;
    ok(al.ujaga && al.zone_timer && al.global_timer && typeof al.note === 'string', 'real arms_live: ujaga, zone_timer, global_timer and a note');
    ok(['zone_timer', 'global_timer'].every((k) => typeof al[k].T_s === 'number' || al[k].T_s === null), 'real arms_live: timers carry T_s');
    ok([al.ujaga, al.zone_timer, al.global_timer].every((a) => a.alert_t === null || typeof a.alert_t === 'number'), 'real arms_live: alert_t is a number or null');
  }
  // v1.2 video routes: read-only probes, nothing is stored or started
  const vcap = await api('GET', '/api/video/capabilities');
  const vnote = (cond, msg) => console.log(`${cond ? 'PASS' : 'NOTE'}  v1.2 ${msg}${cond ? '' : ' (not served yet)'}`);
  vnote(vcap.status === 200 && typeof vcap.data.enabled === 'boolean', 'GET /api/video/capabilities');
  if (vcap.status === 200) {
    const d = vcap.data;
    ok(['enabled', 'ready', 'stub', 'max_mb', 'extensions', 'install_hint', 'defaults'].every((k) => k in d), `real video capabilities carry the contract keys (enabled ${d.enabled}, ready ${d.ready}, stub ${d.stub}, max ${d.max_mb} MB)`);
    const vj = await api('GET', '/api/video/job');
    ok(d.enabled ? vj.status === 200 && ['idle', 'running', 'done', 'failed', 'stopped'].includes(vj.data.status) : vj.status === 403, `real GET /api/video/job -> ${vj.status} ${vj.data && vj.data.status}`);
    const un = await api('GET', '/api/video/0123456789abcdef');
    ok(d.enabled ? un.status === 404 : un.status === 403, `real GET /api/video/<unknown id> -> ${un.status}`);
    if (d.enabled) {
      const bx = await fetch(base + '/api/video/upload?name=probe.exe', { method: 'POST', body: new Uint8Array(64), headers: { 'Content-Type': 'application/octet-stream' } });
      ok(bx.status === 415, `real upload with a wrong extension -> ${bx.status}`);
    }
    const sj = await api('GET', '/api/state');
    ok(!('video_job' in sj.data) || sj.data.video_job === null || typeof sj.data.video_job.status === 'string', 'real snapshot.video_job is null or an object with a status');
  }
}

console.log(failures ? `\n${failures} check(s) FAILED` : '\nAll checks passed');
process.exit(failures ? 1 : 0);
