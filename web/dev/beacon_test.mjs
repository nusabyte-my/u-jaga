// Fail-safe test for web/js/beacon.js, run with: node web/dev/beacon_test.mjs
// Loads the real script into a vm context with a fake DOM, fake timers and a fake fetch.
// Rule under test: no valid command inside ttl_ms means NO LINK (white and violet). Never green.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const SRC = fs.readFileSync(path.join(here, '..', 'js', 'beacon.js'), 'utf8');

function el(id) {
  const attrs = {};
  const node = {
    id, textContent: '', style: {}, hidden: false, disabled: false, listeners: {},
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    click() { (this.listeners.click || []).forEach((f) => f()); },
  };
  let inner = null;
  Object.defineProperty(node, 'innerHTML', { get() { return inner; }, set(v) { inner = v; throw new Error('innerHTML must not be used'); } });
  return node;
}

function makeEnv({ reduced = false, audio = false } = {}) {
  let t = 1000;
  let nextId = 1;
  const timers = new Map();
  const raf = [];
  const ids = ['field', 'word', 'pattern', 'text', 'meta', 'fs', 'snd', 'calm'];
  const nodes = Object.fromEntries(ids.map((i) => [i, el(i)]));
  const docListeners = {};
  const doc = {
    readyState: 'complete', body: el('body'), fullscreenElement: null, visibilityState: 'visible',
    documentElement: { requestFullscreen() { doc.fullscreenElement = {}; return Promise.resolve(); } },
    getElementById: (i) => nodes[i] || null,
    addEventListener(ev, fn) { (docListeners[ev] = docListeners[ev] || []).push(fn); },
  };
  const server = { mode: 'ok', cmd: null, n: 0, aborts: 0, calls: 0, fixedTime: null };
  function fetchFake(url, opts) {
    server.calls++;
    assert.equal(url, '/api/beacon');
    assert.equal(opts.cache, 'no-store');
    return new Promise((resolve, reject) => {
      const sig = opts.signal;
      if (sig) sig.addEventListener('abort', () => { server.aborts++; reject(new Error('aborted')); });
      if (server.mode === 'hang') return;
      if (server.mode === 'refuse') return reject(new Error('ECONNREFUSED'));
      if (server.mode === 'http500') return resolve({ ok: false, status: 500, json: async () => ({}) });
      const body = { ...server.cmd };
      server.n += 1;
      body.server_time = server.fixedTime !== null ? server.fixedTime : 1.7e9 + server.n * 0.5;
      resolve({ ok: true, status: 200, json: async () => body });
    });
  }
  function addTimer(fn, ms, every) { const id = nextId++; timers.set(id, { fn, due: t + ms, every: every ? ms : 0 }); return id; }
  const ctx = vm.createContext({
    document: doc, performance: { now: () => t }, fetch: fetchFake, AbortController,
    setTimeout: (fn, ms) => addTimer(fn, ms, false), clearTimeout: (id) => timers.delete(id),
    setInterval: (fn, ms) => addTimer(fn, ms, true), requestAnimationFrame: (fn) => { raf.push(fn); return raf.length; },
    matchMedia: () => ({ matches: reduced, addEventListener() {} }), navigator: {}, console, Promise,
  });
  ctx.window = ctx;
  const audios = [];
  if (audio) ctx.AudioContext = function () { audios.push(this); this.resume = () => Promise.resolve(); this.currentTime = 0; this.destination = {};
    this.createOscillator = () => ({ frequency: {}, connect() {}, start() {}, stop() {} });
    this.createGain = () => ({ gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {} }); };
  vm.runInContext(SRC, ctx, { filename: 'beacon.js' });

  async function flush() { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); }
  async function advance(ms, step = 50) {
    const end = t + ms;
    while (t < end) {
      t = Math.min(end, t + step);
      for (const [id, tm] of [...timers]) {
        if (tm.due <= t) { if (tm.every) tm.due += tm.every; else timers.delete(id); tm.fn(); }
      }
      await flush();
      const frames = raf.splice(0); frames.forEach((f) => f());
    }
  }
  const bg = () => nodes.field.style.backgroundColor;
  const rgb = () => bg().match(/\d+/g).map(Number);
  const isGreenish = () => { const [r, g, b] = rgb(); return g > r && g > b; };
  const state = () => nodes.field.getAttribute('data-state');
  const link = () => nodes.field.getAttribute('data-link');
  return { ctx, nodes, doc, docListeners, server, advance, bg, rgb, isGreenish, state, link, audios, now: () => t, B: ctx.UJagaBeacon };
}

const NORMAL = { seq: 1, state: 'NORMAL', severity: 'none', pattern: 'steady', color: [0, 200, 80], brightness: 90,
                 buzzer: 'off', escalated: false, text: 'All clear', ttl_ms: 3000 };
const INCIDENT = { seq: 2, state: 'INCIDENT', severity: 'high', pattern: 'flash_fast', color: [255, 0, 0], brightness: 200,
                   buzzer: 'off', escalated: false, text: 'Access lane blocked 24 s, 6 queued', ttl_ms: 3000 };

let passed = 0;
async function test(name, fn) {
  try { await fn(); passed++; console.log('ok   ' + name); } catch (e) { console.log('FAIL ' + name + '\n' + (e.stack || e)); process.exitCode = 1; }
}

// Samples the page every 100 ms and checks that it never shows green and that it is NO LINK throughout.
async function assertNoLinkFor(e, ms) {
  for (let i = 0; i < ms / 100; i++) {
    await e.advance(100);
    assert.equal(e.nodes.word.textContent, 'NO LINK');
    assert.equal(e.link(), 'down');
    assert.ok(!e.isGreenish(), 'green shown while NO LINK: ' + e.bg());
    const [r, g, b] = e.rgb();
    const white = r === g && g === b && r > 100;
    const violet = r > 40 && g === 0 && b > r;
    assert.ok(white || violet, 'not white or violet: ' + e.bg());
  }
}

await test('before the first command the page is NO LINK, not green', async () => {
  const e = makeEnv(); e.server.mode = 'refuse';
  await e.advance(200);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  assert.equal(e.state(), 'NO_LINK');
  assert.ok(!e.isGreenish());
});

await test('valid command is shown, then NO LINK within ttl after the server vanishes', async () => {
  const e = makeEnv(); e.server.cmd = NORMAL;
  await e.advance(1200);
  assert.equal(e.nodes.word.textContent, 'NORMAL');
  assert.equal(e.link(), 'up');
  assert.ok(e.isGreenish());
  e.server.mode = 'refuse';
  await e.advance(2200);                       // 2.2 s of silence is still inside the 3 s ttl
  assert.equal(e.nodes.word.textContent, 'NORMAL');
  await e.advance(1400);                       // now 3.6 s without a valid answer
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  await assertNoLinkFor(e, 6000);
});

await test('hanging server: fetch is aborted at 800 ms, page goes NO LINK, never green', async () => {
  const e = makeEnv(); e.server.cmd = NORMAL;
  await e.advance(1000);
  assert.ok(e.isGreenish());
  e.server.mode = 'hang';
  await e.advance(4000);
  assert.ok(e.server.aborts >= 3, 'aborts: ' + e.server.aborts);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  await assertNoLinkFor(e, 3000);
  assert.ok(e.server.calls < 30, 'polling must not stampede: ' + e.server.calls);
});

await test('HTTP 500 and garbage never keep the link alive', async () => {
  const e = makeEnv(); e.server.cmd = NORMAL;
  await e.advance(1000);
  e.server.mode = 'http500';
  await e.advance(4000);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  e.server.mode = 'ok';
  for (const bad of [{ ...NORMAL, pattern: 'rainbow' }, { ...NORMAL, color: [0, 300, 0] }, { ...NORMAL, color: [0, 1] },
                     { ...NORMAL, brightness: 0 }, { ...NORMAL, buzzer: 'siren' }, { ...NORMAL, seq: 'x' }, {}, []]) {
    e.server.cmd = bad;
    await e.advance(1500);
    assert.equal(e.nodes.word.textContent, 'NO LINK', JSON.stringify(bad));
  }
});

await test('a replayed identical response (same server_time) does not keep the link alive', async () => {
  const e = makeEnv(); e.server.cmd = NORMAL;
  await e.advance(1000);
  assert.ok(e.isGreenish());
  e.server.fixedTime = 1.7e9 + 999;            // a cache or proxy answering with one frozen body
  await e.advance(500);                        // first frozen body may differ from the last live one
  await e.advance(4000);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  assert.ok(!e.isGreenish());
});

await test('a huge ttl_ms is clamped to 10 s', async () => {
  const e = makeEnv(); e.server.cmd = { ...NORMAL, ttl_ms: 1e9 };
  await e.advance(1000);
  assert.ok(e.isGreenish());
  e.server.mode = 'refuse';
  await e.advance(9000);
  assert.equal(e.nodes.word.textContent, 'NORMAL');
  await e.advance(2500);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
});

await test('recovers when the server comes back', async () => {
  const e = makeEnv(); e.server.cmd = NORMAL; e.server.mode = 'refuse';
  await e.advance(4000);
  assert.equal(e.nodes.word.textContent, 'NO LINK');
  e.server.mode = 'ok';
  await e.advance(1200);
  assert.equal(e.nodes.word.textContent, 'NORMAL');
  assert.equal(e.link(), 'up');
});

await test('server text is shown as text only (no innerHTML, no markup)', async () => {
  const e = makeEnv(); e.server.cmd = { ...INCIDENT, text: '<img src=x onerror=alert(1)>' };
  await e.advance(1200);                       // would throw if innerHTML were ever assigned
  assert.equal(e.nodes.text.textContent, '<img src=x onerror=alert(1)>');
  assert.equal(e.nodes.word.textContent, 'INCIDENT');
  e.server.cmd = { ...INCIDENT, seq: 3, escalated: true };
  await e.advance(1200);
  assert.equal(e.nodes.word.textContent, 'INCIDENT: ACT NOW');
});

await test('flash_fast alternates colour and dark every 250 ms and never exceeds 3 flashes per second', async () => {
  const e = makeEnv(); e.server.cmd = INCIDENT;
  await e.advance(1000);
  const seen = new Set();
  let changes = 0, last = null;
  for (let i = 0; i < 40; i++) { await e.advance(50); const c = e.bg(); seen.add(c); if (last !== null && c !== last) changes++; last = c; }
  assert.ok(seen.size >= 2, 'expected on and off frames');
  // 40 samples of 50 ms is 2 s; two flashes per second means about 8 colour changes. Fewer than 12 means under 3 flashes per second.
  assert.ok(changes <= 11, 'too many colour changes in 2 s: ' + changes);
});

await test('prefers-reduced-motion: steady colour on every frame, pattern word shown', async () => {
  const e = makeEnv({ reduced: true }); e.server.cmd = INCIDENT;
  await e.advance(1000);
  const seen = new Set();
  for (let i = 0; i < 30; i++) { await e.advance(50); seen.add(e.bg()); }
  assert.equal(seen.size, 1, 'colour must be steady: ' + [...seen]);
  assert.equal(e.nodes.pattern.textContent, 'FLASHING FAST');
  assert.equal(e.doc.body.getAttribute('data-calm'), 'true');
  assert.equal(e.nodes.calm.getAttribute('aria-pressed'), 'true');
  e.server.mode = 'refuse';
  await e.advance(5000);
  assert.equal(e.nodes.word.textContent, 'NO LINK');   // reduced motion never hides NO LINK
});

await test('sound is off by default and only starts after a click', async () => {
  const e = makeEnv({ audio: true }); e.server.cmd = { ...INCIDENT, escalated: true, buzzer: 'beep_every_2s' };
  await e.advance(3000);
  assert.equal(e.audios.length, 0, 'no AudioContext before a user click');
  assert.equal(e.nodes.snd.getAttribute('aria-pressed'), 'false');
  e.nodes.snd.click();
  await e.advance(300);
  assert.equal(e.audios.length, 1);
  assert.equal(e.nodes.snd.getAttribute('aria-pressed'), 'true');
});

await test('sound unsupported: button disabled', async () => {
  const e = makeEnv({ audio: false });
  assert.equal(e.nodes.snd.disabled, true);
});

await test('fullscreen button hides once fullscreen', async () => {
  const e = makeEnv();
  assert.equal(e.nodes.fs.hidden, false);
  e.nodes.fs.click();
  await e.advance(100);
  (e.docListeners.fullscreenchange || []).forEach((f) => f());
  assert.equal(e.nodes.fs.hidden, true);
});

await test('validate() accepts the documented command and rejects near misses', async () => {
  const { B } = makeEnv();
  const ok = { seq: 42, state: 'INCIDENT', severity: 'high', pattern: 'flash_fast', color: [255, 0, 0], brightness: 255,
               buzzer: 'off', escalated: false, text: 'Access lane blocked 24 s, 6 queued', server_time: 1765200000.12, ttl_ms: 3000 };
  assert.ok(B.validate(ok));
  assert.equal(B.validate({ ...ok, server_time: undefined }), null);
  assert.equal(B.validate({ ...ok, ttl_ms: 5 }).ttl_ms, 1000);
});

console.log(passed + ' passed' + (process.exitCode ? ', some FAILED' : ''));
