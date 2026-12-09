// phone.js: measures phone -> server RTT (10 pings) and uplink (512 KB POST),
// then reports to /api/netprobe. Honest about failures; never fills in a number
// it did not measure.

import { getJSON, postJSON, postRaw, ApiError } from './api.js';
import { clear, h, isNum, median, na, numNode } from './format.js';

const $ = (id) => document.getElementById(id);
const PINGS = 10;
const UPLOAD_BYTES = 512 * 1024;

const result = { rtt: null, rttMin: null, samples: [], uplink: null };
let running = false;

function setStatus(text) { $('p-status').textContent = text; }

function showError(msg) {
  const el = $('p-error');
  el.hidden = !msg;
  el.textContent = msg || '';
}

function put(id, node) {
  const t = $(id);
  clear(t);
  t.append(node);
}

function paint() {
  put('p-rtt', numNode(result.rtt, 1, 'ms'));
  put('p-rtt-min', numNode(result.rttMin, 1, 'ms'));
  put('p-up', numNode(result.uplink, 2, 'Mbps'));
  const sm = $('p-samples');
  sm.hidden = !result.samples.length;
  sm.textContent = result.samples.length ? `Pings (ms): ${result.samples.map((x) => x.toFixed(1)).join(', ')}` : '';
  $('p-send').disabled = running || !isNum(result.rtt);
}

function explain(err, what) {
  if (err instanceof ApiError && err.status === 0) {
    return `${what} failed: ${err.message}. Check that the phone can reach this server (same network or a reachable address) and try again.`;
  }
  if (err instanceof ApiError) return `${what} failed: the server answered ${err.status}. ${err.message}`;
  return `${what} failed: ${err && err.message ? err.message : 'unknown error'}.`;
}

async function measureRtt() {
  const samples = [];
  for (let i = 0; i < PINGS; i++) {
    setStatus(`Round trip: ping ${i + 1} of ${PINGS}\u2026`);
    const t0 = performance.now();
    try {
      await getJSON(`/api/netprobe/ping?i=${i}&_=${Date.now()}`, { timeout: 5000 });
    } catch (err) {
      throw new Error(explain(err, `Ping ${i + 1} of ${PINGS}`));
    }
    samples.push(performance.now() - t0);
  }
  return samples;
}

function randomBytes(n) {
  const buf = new Uint8Array(n);
  // getRandomValues is capped at 65536 bytes per call; random data cannot be compressed away
  for (let off = 0; off < n; off += 65536) crypto.getRandomValues(buf.subarray(off, Math.min(off + 65536, n)));
  return buf;
}

async function measureUplink() {
  const bytes = randomBytes(UPLOAD_BYTES);
  setStatus('Uplink: uploading 512 KB\u2026');
  const t0 = performance.now();
  let res;
  try {
    res = await postRaw('/api/netprobe/upload', bytes, { timeout: 30000 });
  } catch (err) {
    throw new Error(explain(err, 'Upload'));
  }
  const secs = (performance.now() - t0) / 1000;
  if (res && isNum(res.bytes) && res.bytes !== UPLOAD_BYTES) {
    throw new Error(`Upload failed: the server received ${res.bytes} bytes instead of ${UPLOAD_BYTES}.`);
  }
  if (!(secs > 0)) throw new Error('Upload failed: the timer returned no usable time.');
  return (UPLOAD_BYTES * 8) / secs / 1e6;
}

async function run() {
  if (running) return;
  running = true;
  showError('');
  $('p-sent').textContent = '';
  $('p-run').disabled = true;
  $('p-run').setAttribute('aria-busy', 'true');
  result.rtt = result.rttMin = result.uplink = null;
  result.samples = [];
  paint();
  const problems = [];
  try {
    const samples = await measureRtt();
    result.samples = samples;
    result.rtt = median(samples);
    result.rttMin = Math.min(...samples);
    paint();
  } catch (err) {
    problems.push(err.message);
  }
  if (!problems.length) {
    try {
      result.uplink = await measureUplink();
    } catch (err) {
      problems.push(err.message);
    }
  }
  running = false;
  $('p-run').disabled = false;
  $('p-run').setAttribute('aria-busy', 'false');
  $('p-run').textContent = 'Measure again';
  paint();
  if (problems.length) {
    showError(problems.join(' ') + (isNum(result.rtt) ? ' Round trip was measured, so you can still send that alone.' : ''));
    setStatus('Finished with a problem.');
  } else if ($('p-autosend') && $('p-autosend').checked) {
    setStatus('Done. Auto-sending to console\u2026');
    await send();
    setStatus('Done and sent to the console.');
  } else {
    setStatus('Done. Check the numbers, then send them.');
  }
}

function syncPresets() {
  const val = ($('p-network').value || '').trim();
  for (const chip of document.querySelectorAll('[data-net-preset]')) {
    const active = chip.dataset.netPreset === val;
    chip.setAttribute('aria-pressed', active ? 'true' : 'false');
    chip.classList.toggle('is-active', active);
  }
}

for (const chip of document.querySelectorAll('[data-net-preset]')) {
  chip.addEventListener('click', () => {
    $('p-network').value = chip.dataset.netPreset;
    syncPresets();
  });
}
$('p-network').addEventListener('input', syncPresets);

async function send() {
  if (!isNum(result.rtt)) return;
  const btn = $('p-send');
  btn.disabled = true;
  $('p-sent').textContent = 'Sending\u2026';
  const body = { rtt_ms: Math.round(result.rtt * 10) / 10 };
  if (isNum(result.uplink)) body.uplink_mbps = Math.round(result.uplink * 100) / 100;
  const label = $('p-network').value.trim();
  if (label) body.network_label = label;
  try {
    await postJSON('/api/netprobe', body);
    $('p-sent').textContent = `Sent: RTT ${body.rtt_ms} ms${isNum(body.uplink_mbps) ? `, uplink ${body.uplink_mbps} Mbps` : ', uplink not measured'}${label ? `, label "${label}"` : ', no label'}. The console now shows it.`;
  } catch (err) {
    $('p-sent').textContent = explain(err, 'Sending');
  } finally {
    btn.disabled = false;
  }
}

$('p-run').addEventListener('click', run);
$('p-send').addEventListener('click', send);
paint();
