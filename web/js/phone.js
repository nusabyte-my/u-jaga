// phone.js: measures phone -> server RTT (10 pings) and uplink (512 KB POST), runs the optional
// clip uplink test (sequential 1/3/5 MB uploads, p50, p95, failures), then reports everything to
// /api/netprobe. Honest about failures; never fills in a number it did not measure.

import { getJSON, postJSON, postRaw, ApiError } from './api.js';
import { clear, h, isNum, median, na, numNode } from './format.js';

const $ = (id) => document.getElementById(id);
const PINGS = 10;
const UPLOAD_BYTES = 512 * 1024;
const CLIP_TIMEOUT_MS = 60000;
const CLIP_MAX_FAILS_IN_A_ROW = 3;

const result = { rtt: null, rttMin: null, samples: [], uplink: null };
let running = false;

// clip uplink test state. `times` holds only successful uploads, in milliseconds.
const clip = {
  running: false, cancelled: false, abort: null,
  sizeMb: null, runsWanted: 0, attempts: 0, failures: 0, times: [], lastError: '', stopped: '', finished: false,
};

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

function explain(err, what) {
  if (err instanceof ApiError && err.status === 0) {
    return `${what} failed: ${err.message}. Check that the phone can reach this server (same network or a reachable address) and try again.`;
  }
  if (err instanceof ApiError && err.status === 413) return `${what} failed: the server refused the size (413, the limit is 8 MB).`;
  if (err instanceof ApiError) return `${what} failed: the server answered ${err.status}. ${err.message}`;
  return `${what} failed: ${err && err.message ? err.message : 'unknown error'}.`;
}

function randomBytes(n) {
  const buf = new Uint8Array(n);
  // getRandomValues is capped at 65536 bytes per call; random data cannot be compressed away
  for (let off = 0; off < n; off += 65536) crypto.getRandomValues(buf.subarray(off, Math.min(off + 65536, n)));
  return buf;
}

/** Nearest-rank percentile of an ascending array. Null when empty. */
function percentile(sorted, p) {
  if (!sorted.length) return null;
  return sorted[Math.max(0, Math.ceil(p * sorted.length) - 1)];
}

// ---------- step 2: RTT and a 512 KB uplink ----------

function paint() {
  put('p-rtt', numNode(result.rtt, 1, 'ms'));
  put('p-rtt-min', numNode(result.rttMin, 1, 'ms'));
  put('p-up', numNode(result.uplink, 2, 'Mbps'));
  const sm = $('p-samples');
  sm.hidden = !result.samples.length;
  sm.textContent = result.samples.length ? `Pings (ms): ${result.samples.map((x) => x.toFixed(1)).join(', ')}` : '';
  $('p-run').disabled = running || clip.running;
  const sendOff = running || clip.running || !isNum(result.rtt);
  $('p-send').disabled = sendOff;
  const why = $('p-send-why');
  const reason = clip.running ? 'The clip test is running. Send when it finishes or is cancelled.'
    : running ? 'The measurement is running.'
    : !isNum(result.rtt) ? 'Send needs the round trip from step 2. Press Measure now first.'
    : '';
  why.hidden = !reason;
  why.textContent = reason;
  paintClipControls();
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
  if (running || clip.running) return;
  running = true;
  showError('');
  $('p-sent').textContent = '';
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

// ---------- step 3: clip uplink test ----------

const pickedSize = () => Number(document.querySelector('input[name="clip-size"]:checked').value);
const pickedRuns = () => Number(document.querySelector('input[name="clip-runs"]:checked').value);

function clipStats() {
  const sorted = clip.times.slice().sort((a, b) => a - b);
  return { p50: percentile(sorted, 0.5), p95: percentile(sorted, 0.95), n: sorted.length, sorted };
}

function paintClipControls() {
  const busy = clip.running;
  for (const r of document.querySelectorAll('input[name="clip-size"], input[name="clip-runs"]')) r.disabled = busy;
  const start = $('c-start');
  start.disabled = busy || running;
  start.setAttribute('aria-busy', busy ? 'true' : 'false');
  start.textContent = busy ? 'Testing' : clip.finished ? 'Run the clip test again' : 'Start clip test';
  $('c-cancel').disabled = !busy;
  const why = $('c-why');
  const reason = busy ? 'Size and count are locked while the test runs. Cancel stops it and keeps the results so far.'
    : running ? 'Wait for step 2 to finish, so the two tests do not share the link.'
    : '';
  why.hidden = !reason;
  why.textContent = reason;
  const mb = pickedSize() * pickedRuns();
  $('c-total').textContent = `This will upload up to ${mb} MB in total (${pickedRuns()} \u00D7 ${pickedSize()} MB).`;
}

function paintClip() {
  const st = clipStats();
  const attempted = clip.attempts > 0;
  put('c-p50', numNode(st.p50, 0, 'ms'));
  put('c-p95', numNode(st.p95, 0, 'ms'));
  put('c-fail', attempted ? numNode(clip.failures, 0, clip.running ? `of ${clip.attempts} so far` : `of ${clip.attempts}`) : na());
  const sm = $('c-samples');
  sm.hidden = !st.n;
  sm.textContent = st.n ? `Upload times (ms, in order): ${clip.times.map((x) => Math.round(x)).join(', ')}` : '';
  const pct = clip.runsWanted ? Math.round((clip.attempts / clip.runsWanted) * 100) : 0;
  $('c-bar').style.width = pct + '%';
  $('c-barwrap').setAttribute('aria-valuenow', String(pct));
  paintClipControls();
}

function clipError(msg) {
  const el = $('c-error');
  el.hidden = !msg;
  el.textContent = msg || '';
}

async function runClip() {
  if (clip.running || running) return;
  const sizeMb = pickedSize();
  const total = pickedRuns();
  Object.assign(clip, {
    running: true, cancelled: false, abort: new AbortController(), sizeMb, runsWanted: total,
    attempts: 0, failures: 0, times: [], lastError: '', stopped: '', finished: false,
  });
  $('p-sent').textContent = '';
  clipError('');
  paint();
  paintClip();
  $('c-status').textContent = `Preparing a ${sizeMb} MB clip of random bytes\u2026`;
  let bytes;
  try {
    bytes = randomBytes(sizeMb * 1024 * 1024);
  } catch (err) {
    clip.running = false;
    clipError(`Could not prepare the clip: ${err && err.message ? err.message : 'out of memory'}. Try a smaller size.`);
    $('c-status').textContent = 'Not run.';
    paint();
    return;
  }
  let inARow = 0;
  for (let i = 0; i < total && !clip.cancelled; i++) {
    $('c-status').textContent = `Upload ${i + 1} of ${total}, ${sizeMb} MB each\u2026`;
    const t0 = performance.now();
    try {
      const res = await postRaw('/api/netprobe/upload', bytes, { timeout: CLIP_TIMEOUT_MS, signal: clip.abort.signal });
      const ms = performance.now() - t0;
      if (res && isNum(res.bytes) && res.bytes !== bytes.length) throw new Error(`the server received ${res.bytes} bytes instead of ${bytes.length}`);
      clip.times.push(ms);
      inARow = 0;
    } catch (err) {
      if (clip.cancelled) break; // a cancelled upload is not counted as a failure
      clip.failures++;
      inARow++;
      clip.lastError = explain(err, `Upload ${i + 1}`);
    }
    clip.attempts++;
    paintClip();
    if (inARow >= CLIP_MAX_FAILS_IN_A_ROW) {
      clip.stopped = `Stopped after ${CLIP_MAX_FAILS_IN_A_ROW} failed uploads in a row.`;
      break;
    }
  }
  clip.running = false;
  clip.finished = true;
  clip.abort = null;
  const st = clipStats();
  const lines = [];
  if (clip.cancelled) lines.push(`Cancelled after ${clip.attempts} of ${total} uploads. Partial results below.`);
  else if (clip.stopped) lines.push(`${clip.stopped} Partial results below.`);
  else lines.push(`Done: ${clip.attempts} of ${total} uploads, ${clip.failures} failed.`);
  $('c-status').textContent = lines.join(' ');
  clipError(clip.failures ? `${clip.failures} of ${clip.attempts} uploads failed. Last problem: ${clip.lastError}` : '');
  paint();
  paintClip();
  if (!st.n && !clip.cancelled) $('c-status').textContent += ' No upload succeeded, so there is no p50 or p95.';
}

function cancelClip() {
  if (!clip.running) return;
  clip.cancelled = true;
  if (clip.abort) clip.abort.abort();
  $('c-status').textContent = 'Cancelling\u2026';
}

// ---------- step 4: send ----------

async function send() {
  if (!isNum(result.rtt)) return;
  const btn = $('p-send');
  btn.disabled = true;
  btn.setAttribute('aria-busy', 'true');
  $('p-sent').textContent = 'Sending\u2026';
  const body = { rtt_ms: Math.round(result.rtt * 10) / 10 };
  if (isNum(result.uplink)) body.uplink_mbps = Math.round(result.uplink * 100) / 100;
  const label = $('p-network').value.trim();
  if (label) body.network_label = label;
  const st = clipStats();
  const hasClip = clip.attempts > 0 && isNum(clip.sizeMb);
  if (hasClip) {
    body.upload_runs = clip.attempts;
    body.upload_failures = clip.failures;
    body.payload_kb = clip.sizeMb * 1024;
    if (isNum(st.p50)) body.upload_p50_ms = Math.round(st.p50);
    if (isNum(st.p95)) body.upload_p95_ms = Math.round(st.p95);
  }
  try {
    await postJSON('/api/netprobe', body);
    const parts = [`RTT ${body.rtt_ms} ms`, isNum(body.uplink_mbps) ? `uplink ${body.uplink_mbps} Mbps` : 'uplink not measured'];
    parts.push(hasClip
      ? `clip test ${body.upload_runs} \u00D7 ${clip.sizeMb} MB, p50 ${isNum(body.upload_p50_ms) ? body.upload_p50_ms + ' ms' : 'n/a'}, p95 ${isNum(body.upload_p95_ms) ? body.upload_p95_ms + ' ms' : 'n/a'}, ${body.upload_failures} failed${clip.cancelled ? ' (cancelled, partial)' : ''}`
      : 'clip test not run');
    parts.push(label ? `label "${label}"` : 'no label');
    $('p-sent').textContent = `Sent: ${parts.join(', ')}. The console now shows it.`;
  } catch (err) {
    $('p-sent').textContent = explain(err, 'Sending');
  } finally {
    btn.removeAttribute('aria-busy');
    paint();
  }
}

$('p-run').addEventListener('click', run);
$('p-send').addEventListener('click', send);
$('c-start').addEventListener('click', runClip);
$('c-cancel').addEventListener('click', cancelClip);
for (const r of document.querySelectorAll('input[name="clip-size"], input[name="clip-runs"]')) r.addEventListener('change', paintClipControls);
paint();
