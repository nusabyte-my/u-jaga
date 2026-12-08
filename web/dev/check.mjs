#!/usr/bin/env node
/**
 * Smoke check for the web console. Works against the mock server or the real one.
 *   node web/dev/check.mjs [baseUrl]        default http://127.0.0.1:8766
 *   node web/dev/check.mjs [baseUrl] --mock also run the mock-only action-order tests
 *
 * 1. Every page, and every src/href/import/url() reachable from it, returns 200.
 * 2. No page, script or stylesheet references an external http(s) URL (offline rule).
 * 3. With --mock: legal and illegal incident action order, SSE, netprobe, eval.
 */

const base = (process.argv.find((a) => /^https?:/.test(a)) || 'http://127.0.0.1:8766').replace(/\/$/, '');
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
  r = await post({ ...good(), label: 'SYNTHETIC' });
  ok(r.status === 400, `video: label SYNTHETIC -> ${r.status}`);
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
} else {
  // Real server: report the v1.1 fields without failing, so this works before and after Track D lands them.
  const note = (cond, msg) => console.log(`${cond ? 'PASS' : 'NOTE'}  v1.1 ${msg}${cond ? '' : ' (not served yet)'}`);
  note(typeof site.data.site.name === 'string', 'site.name');
  note(!!(site.data.site.zones && site.data.site.zones.handover_zone), 'site.zones.handover_zone');
  note(typeof st.data.tier === 'string', 'snapshot.tier');
  note(!!(st.data.feed && typeof st.data.feed.status === 'string'), 'snapshot.feed');
  note(!!st.data.metrics && 'upload_p50_ms' in st.data.metrics, 'snapshot.metrics.upload_*');
  const ev0 = await api('GET', '/api/eval');
  note(!!(ev0.data && ev0.data.arms), 'GET /api/eval arms');
  note(!!(ev0.data && typeof ev0.data.note === 'string'), 'GET /api/eval note');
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
