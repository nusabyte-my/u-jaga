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
  ok(ev.status === 200 && ev.data.scenarios.length === 6, 'POST /api/eval/run returns 6 scenarios');
  await api('GET', '/api/dev/reset');
}

console.log(failures ? `\n${failures} check(s) FAILED` : '\nAll checks passed');
process.exit(failures ? 1 : 0);
