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
}

console.log(failures ? `\n${failures} check(s) FAILED` : '\nAll checks passed');
process.exit(failures ? 1 : 0);
