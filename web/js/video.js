// video.js: the "Analyze a video" panel on the operator console (docs/CONTRACT_v1.2_video_upload.md).
// Flow: capabilities -> pick file -> upload (XHR, real progress) -> first frame -> mark 4 ground
// points -> analyze -> job panel. Every server field is optional: when /api/video/capabilities is
// missing the whole card stays hidden and nothing else on the page changes.
// Server text (file names, log lines, messages) is only ever inserted with textContent.

import { getJSON, postJSON, BASE } from './api.js';
import { h, clear, icon, isNum, na, tierText } from './format.js';
import {
  POINT_NAMES, clientToImage, imageToCss, hitTest, validateQuad, orderHint, validateParams, checkFile,
  missingPackages, sanitizeLogLine, fmtElapsed, fmtMB, buildAnalyzeBody, DEFAULT_EXTENSIONS,
} from './video-geom.js';

const $ = (id) => document.getElementById(id);
const ID_RE = /^[0-9a-f]{16}$/;
const FALLBACK_OFF = 'Video upload is off because this server is reachable from other devices. Restart with ./dev.sh (localhost only).';
const UPLOAD_ERRORS = {
  403: 'Video upload is switched off on this server.',
  411: 'The server needs to know the file size before it accepts an upload.',
  413: 'The file is larger than the server limit.',
  415: 'The server does not accept this kind of file. Check the extension and that it is a real video.',
  507: 'The server could not write the file. The disk may be full.',
};
const STATUS_ICON = { running: 'play', done: 'check', failed: 'triangle', stopped: 'square', idle: 'ring' };
const STATUS_WORD = { running: 'Running', done: 'Done', failed: 'Failed', stopped: 'Stopped', idle: 'Idle' };

export function initVideo({ toast = () => {} } = {}) {
  const st = {
    caps: null,
    capsPhase: 'idle', // idle | loading | ok | hidden | retry
    connected: false,
    snap: null,
    file: null,
    fileDrop: null, // notice about extra dropped files
    up: { phase: 'idle', loaded: 0, total: 0, error: null, xhr: null }, // idle | uploading | saving | done | error
    video: null, // {id, name, size_mb, ...} of the upload being used
    uploads: [], // [{id, name, size_mb, current}] made from this page
    frame: { phase: 'idle', error: null, img: null, w: 0, h: 0 }, // idle | loading | ready | error
    points: [null, null, null, null], // image pixels, set by click, drag or typing
    order: [], // slot numbers in placement order, for Undo
    drag: -1,
    dragOffset: [0, 0],
    hover: -1,
    job: null,
    jobErr: null,
    polling: false,
    lastPoll: 0,
    pollTimer: null,
    starting: false,
    startErr: null,
    stopping: false,
    stopErr: null,
    deleting: new Set(),
    seen: { frameToken: 0 },
  };

  const el = {
    card: $('video-card'), details: $('video-panel'), sumStatus: $('vid-sum-status'),
    note: $('vid-note'), noteIcon: $('vid-note-icon'), noteTitle: $('vid-note-title'), noteText: $('vid-note-text'), noteCode: $('vid-note-code'),
    controls: $('vid-controls'), drop: $('vid-drop'), pick: $('vid-pick'), file: $('vid-file'), dropText: $('vid-drop-text'),
    limits: $('vid-limits'), fileinfo: $('vid-fileinfo'), fileerr: $('vid-fileerr'), label: $('vid-label'),
    upload: $('vid-upload'), uploadText: $('vid-upload-text'), cancel: $('vid-cancel'), uploadWhy: $('vid-upload-why'),
    up: $('vid-up'), upText: $('vid-up-text'), upBar: $('vid-up-bar'), upErr: $('vid-up-err'),
    stage: $('vid-stage'), canvas: $('vid-canvas'), stageText: $('vid-stage-text'), frameRetry: $('vid-frame-retry'),
    next: $('vid-next'), quadErr: $('vid-quad-err'), undo: $('vid-undo'), reset: $('vid-reset'), ptsWhy: $('vid-pts-why'),
    coordsGrid: $('vid-coords-grid'),
    width: $('vid-width'), length: $('vid-length'), maxs: $('vid-maxs'), fps: $('vid-fps'), paramsErr: $('vid-params-err'),
    start: $('vid-start'), startText: $('vid-start-text'), startWhy: $('vid-start-why'), startErr: $('vid-start-err'),
    job: $('vid-job'), jobChip: $('vid-job-chip'), jobElapsed: $('vid-job-elapsed'), jobMsg: $('vid-job-msg'), jobHint: $('vid-job-hint'),
    jobFrames: $('vid-job-frames'), jobEvents: $('vid-job-events'), jobTier: $('vid-job-tier'), jobPoint: $('vid-job-point'),
    stop: $('vid-stop'), stopWhy: $('vid-stop-why'), stopErr: $('vid-stop-err'), log: $('vid-log'),
    ulist: $('vid-ulist'), live: $('vid-live'), chip: $('video-chip'),
  };

  const ctx2d = el.canvas.getContext ? el.canvas.getContext('2d') : null;

  // ---------- small helpers ----------

  const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  function show(node, text) { node.hidden = !text; setText(node, text || ''); }
  const announce = (msg) => { setText(el.live, ''); setTimeout(() => setText(el.live, msg), 30); };
  const space = () => ({ w: st.frame.w, h: st.frame.h });
  const caps = () => st.caps || {};
  const blockedReason = () => {
    const c = st.caps;
    if (!c) return 'Video analysis is not available yet.';
    if (c.enabled === false) return c.reason || FALLBACK_OFF;
    if (c.ready === false && !c.stub) {
      const miss = missingPackages(c);
      return `Not ready: the server is missing ${miss.length ? miss.join(' and ') : 'packages it needs'}.`;
    }
    return null;
  };
  const isRunning = () => !!(st.job && st.job.status === 'running');

  function readParams() {
    return {
      lane_width_m: el.width.value, lane_length_m: el.length.value, max_seconds: el.maxs.value, fps: el.fps.value,
      direction: (document.querySelector('input[name="vid-dir"]:checked') || {}).value,
    };
  }

  /** Typed coordinate problems, per slot: text when both boxes hold numbers but one is outside the picture. */
  function coordProblem(i) {
    const xi = $(`vid-x${i}`);
    const yi = $(`vid-y${i}`);
    if (!xi || !yi) return null;
    const { w, h: hh } = space();
    for (const [inp, max, nm] of [[xi, w, 'x'], [yi, hh, 'y']]) {
      if (inp.value === '') continue;
      const v = Number(inp.value);
      if (!Number.isFinite(v) || v < 0 || (max > 0 && v > max)) return `Point ${i + 1}: ${nm} must be from 0 to ${max || 'the picture size'}.`;
    }
    return null;
  }

  // ---------- coordinate inputs (the keyboard path) ----------

  function buildCoords() {
    clear(el.coordsGrid);
    for (let i = 0; i < 4; i++) {
      const mk = (axis) => h('div', { class: 'vid-coord__f' },
        h('label', { for: `vid-${axis}${i}` }, h('span', { class: 'sr-only' }, `Point ${i + 1} ${POINT_NAMES[i]}, `), axis),
        h('input', {
          id: `vid-${axis}${i}`, class: 'input mono', type: 'number', inputmode: 'numeric', step: 1, min: 0, placeholder: 'n/a',
          'data-slot': i, 'data-axis': axis,
        }));
      el.coordsGrid.append(h('div', { class: 'vid-coord' },
        h('p', { class: 'vid-coord__name' }, h('span', { class: 'vid-pin', 'aria-hidden': 'true' }, String(i + 1)), ` ${POINT_NAMES[i]}`),
        mk('x'), mk('y')));
    }
    el.coordsGrid.addEventListener('input', onCoordInput);
  }

  function onCoordInput(ev) {
    const inp = ev.target;
    const i = Number(inp.dataset.slot);
    if (!Number.isInteger(i)) return;
    const xi = $(`vid-x${i}`);
    const yi = $(`vid-y${i}`);
    const { w, h: hh } = space();
    const x = xi.value === '' ? NaN : Number(xi.value);
    const y = yi.value === '' ? NaN : Number(yi.value);
    const good = Number.isFinite(x) && Number.isFinite(y) && x >= 0 && y >= 0 && (!w || x <= w) && (!hh || y <= hh);
    const had = !!st.points[i];
    st.points[i] = good ? [Math.round(x), Math.round(y)] : null;
    if (good && !had) st.order.push(i);
    if (!good && had) st.order = st.order.filter((s) => s !== i);
    paint();
  }

  /** Copy the points into the boxes. Called after click, drag, undo and reset, never while typing. */
  function syncCoords() {
    for (let i = 0; i < 4; i++) {
      const p = st.points[i];
      const xi = $(`vid-x${i}`);
      const yi = $(`vid-y${i}`);
      if (!xi) continue;
      const nx = p ? String(p[0]) : '';
      const ny = p ? String(p[1]) : '';
      if (xi.value !== nx) xi.value = nx;
      if (yi.value !== ny) yi.value = ny;
    }
  }

  // ---------- capabilities ----------

  /** Server-suggested starting values. Only fills a box the operator has not touched. */
  function applyDefaults(d) {
    if (!d || typeof d !== 'object') return;
    const set = (inp, v) => { if (isNum(v) && !inp.dataset.touched) inp.value = String(v); };
    set(el.width, d.lane_width_m); set(el.length, d.lane_length_m); set(el.maxs, d.max_seconds); set(el.fps, d.fps);
    const r = document.querySelector(`input[name="vid-dir"][value="${d.direction === 'away_from_camera' ? 'away_from_camera' : 'toward_camera'}"]`);
    if (r && d.direction && ![...document.querySelectorAll('input[name="vid-dir"]')].some((x) => x.dataset.touched)) r.checked = true;
  }

  async function load() {
    if (st.capsPhase === 'loading' || st.capsPhase === 'ok' || st.capsPhase === 'hidden') return;
    st.capsPhase = 'loading';
    try {
      const c = await getJSON('/api/video/capabilities', { timeout: 5000 });
      if (!c || typeof c !== 'object' || typeof c.enabled !== 'boolean') throw Object.assign(new Error('not a capabilities reply'), { status: 404 });
      st.caps = c;
      st.capsPhase = 'ok';
      applyDefaults(c.defaults);
      if (c.enabled) restoreJob();
    } catch (err) {
      // 404 or anything the server answers: an older server, hide for good. No answer at all: try again on reconnect.
      st.capsPhase = err && err.status === 0 ? 'retry' : 'hidden';
      if (st.capsPhase === 'hidden') console.info('video panel hidden:', err && err.message);
    }
    paint();
  }

  async function restoreJob() {
    try {
      const j = await getJSON('/api/video/job', { timeout: 5000 });
      if (j && j.status && j.status !== 'idle') {
        st.job = j;
        if (ID_RE.test(String(j.video_id || '')) && !st.uploads.some((u) => u.id === j.video_id)) {
          st.uploads.push({ id: j.video_id, name: 'Upload from an earlier page load', size_mb: null, current: false });
        }
        if (j.status === 'running') { el.details.open = true; startPolling(); }
      }
    } catch { /* the panel works without it */ }
    paint();
  }

  // ---------- file selection ----------

  function setFile(file, extra) {
    abortUpload(true);
    st.file = file || null;
    st.fileDrop = extra || null;
    st.up = { phase: 'idle', loaded: 0, total: 0, error: null, xhr: null };
    forgetVideo();
    paint();
  }

  function forgetVideo() {
    st.video = null;
    st.uploads.forEach((u) => { u.current = false; });
    st.frame = { phase: 'idle', error: null, img: null, w: 0, h: 0 };
    st.seen.frameToken++;
    st.points = [null, null, null, null];
    st.order = [];
    st.drag = -1;
    st.startErr = null;
    syncCoords();
  }

  el.pick.addEventListener('click', () => el.file.click());
  el.file.addEventListener('change', () => {
    const f = el.file.files && el.file.files[0];
    if (f) setFile(f, el.file.files.length > 1 ? 'Only one file is used at a time.' : null);
    el.file.value = ''; // picking the same file again must fire change
  });

  for (const type of ['dragenter', 'dragover']) {
    el.drop.addEventListener(type, (ev) => {
      ev.preventDefault();
      if (el.controls.disabled || st.up.phase === 'uploading' || st.up.phase === 'saving') { ev.dataTransfer.dropEffect = 'none'; return; }
      ev.dataTransfer.dropEffect = 'copy';
      el.drop.dataset.state = 'over';
      setText(el.dropText, 'Release to use this file');
    });
  }
  el.drop.addEventListener('dragleave', (ev) => {
    if (el.drop.contains(ev.relatedTarget)) return;
    el.drop.dataset.state = 'idle';
    paint();
  });
  el.drop.addEventListener('drop', (ev) => {
    ev.preventDefault();
    el.drop.dataset.state = 'idle';
    paint();
    if (el.controls.disabled || st.up.phase === 'uploading' || st.up.phase === 'saving') return;
    const files = ev.dataTransfer && ev.dataTransfer.files;
    if (files && files.length) setFile(files[0], files.length > 1 ? 'Only one file is used at a time. Using the first.' : null);
  });

  // ---------- upload ----------

  function uploadReason() {
    const b = blockedReason();
    if (b) return b;
    if (!st.connected) return 'The server is disconnected.';
    if (st.up.phase === 'uploading' || st.up.phase === 'saving') return 'Upload in progress.';
    if (st.up.phase === 'done') return 'Uploaded. Choose a different file to replace it.';
    const chk = checkFile(st.file, caps());
    if (chk.ok) return null;
    return st.file ? 'This file cannot be uploaded. See the message above, or choose another file.' : chk.reason;
  }

  function abortUpload(silent) {
    const x = st.up.xhr;
    if (x) { x.__silent = !!silent; x.abort(); }
  }

  function startUpload() {
    if (uploadReason() && st.up.phase !== 'error') return;
    const file = st.file;
    if (!file) return;
    const xhr = new XMLHttpRequest();
    st.up = { phase: 'uploading', loaded: 0, total: file.size, error: null, xhr };
    xhr.open('POST', `${BASE}/api/video/upload?name=${encodeURIComponent(file.name)}`);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = (e) => {
      st.up.loaded = e.loaded;
      if (e.lengthComputable) st.up.total = e.total;
      paintUpload();
    };
    xhr.upload.onload = () => { st.up.phase = 'saving'; st.up.loaded = st.up.total; paint(); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300 && data && data.ok && data.video && ID_RE.test(String(data.video.id))) {
        st.up = { phase: 'done', loaded: file.size, total: file.size, error: null, xhr: null };
        st.video = data.video;
        st.uploads.forEach((u) => { u.current = false; });
        st.uploads.unshift({ id: data.video.id, name: String(data.video.name || file.name), size_mb: data.video.size_mb, current: true });
        announce(`Uploaded ${data.video.name || file.name}. Loading the first frame.`);
        loadFrame(data.video);
      } else {
        const why = (data && (data.error || data.message)) || UPLOAD_ERRORS[xhr.status] || `The server answered HTTP ${xhr.status}.`;
        st.up = { phase: 'error', loaded: 0, total: file.size, error: `Upload failed: ${why}`, xhr: null };
      }
      paint();
    };
    xhr.onerror = () => {
      st.up = { phase: 'error', loaded: 0, total: file.size, error: 'Upload failed: could not reach the server, or it closed the connection. Check the size limit, then try again.', xhr: null };
      paint();
    };
    xhr.onabort = () => {
      if (!xhr.__silent) st.up = { phase: 'idle', loaded: 0, total: 0, error: 'Upload cancelled. Nothing was kept.', xhr: null };
      paint();
    };
    xhr.send(file);
    paint();
  }

  el.upload.addEventListener('click', startUpload);
  el.cancel.addEventListener('click', () => abortUpload(false));

  // ---------- first frame ----------

  async function loadFrame(video) {
    const token = ++st.seen.frameToken;
    st.frame = { phase: 'loading', error: null, img: null, w: 0, h: 0 };
    paint();
    let meta = null;
    try {
      meta = await getJSON(`/api/video/${video.id}`, { timeout: 20000 });
    } catch (err) {
      if (token !== st.seen.frameToken) return;
      st.frame = { phase: 'error', error: err.message || 'Could not read the video details.', img: null, w: 0, h: 0 };
      paint();
      return;
    }
    if (token !== st.seen.frameToken) return;
    const img = new Image();
    img.onload = () => {
      if (token !== st.seen.frameToken) return;
      // image space = the video's own size when the server reports it, else the preview's natural size
      const mw = meta && isNum(meta.width) && meta.width > 0 ? meta.width : img.naturalWidth;
      const mh = meta && isNum(meta.height) && meta.height > 0 ? meta.height : img.naturalHeight;
      if (!(mw > 0 && mh > 0)) { st.frame = { phase: 'error', error: 'The first frame has no size.', img: null, w: 0, h: 0 }; paint(); return; }
      st.frame = { phase: 'ready', error: null, img, w: mw, h: mh };
      el.canvas.style.aspectRatio = `${mw} / ${mh}`;
      for (let i = 0; i < 4; i++) { $(`vid-x${i}`).max = mw; $(`vid-y${i}`).max = mh; }
      announce('First frame ready. Mark the four ground points.');
      paint();
    };
    img.onerror = () => {
      if (token !== st.seen.frameToken) return;
      st.frame = { phase: 'error', error: 'The first frame could not be loaded.', img: null, w: 0, h: 0 };
      paint();
    };
    img.src = `${BASE}/api/video/${video.id}/frame`;
  }

  el.frameRetry.addEventListener('click', () => { if (st.video) loadFrame(st.video); });

  // ---------- canvas: draw ----------

  const cssVar = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

  function sizeCanvas() {
    if (st.frame.phase !== 'ready') return null;
    const rect = el.canvas.getBoundingClientRect();
    if (!(rect.width > 0)) return null;
    const dpr = Math.min(3, globalThis.devicePixelRatio || 1);
    const cw = Math.round(rect.width * dpr);
    const ch = Math.round((cw * st.frame.h) / st.frame.w);
    if (el.canvas.width !== cw) el.canvas.width = cw;
    if (el.canvas.height !== ch) el.canvas.height = ch;
    return { rect, dpr };
  }

  function drawStage() {
    if (!ctx2d || st.frame.phase !== 'ready') return;
    const sz = sizeCanvas();
    if (!sz) return;
    const { rect, dpr } = sz;
    const { w, h: hh } = space();
    const drawKey = JSON.stringify([st.points, st.drag, st.hover, rect.width, dpr, st.seen.frameToken, readParams().direction, document.documentElement.dataset.theme || '']);
    if (st.drawKey === drawKey) return;
    st.drawKey = drawKey;
    const cssW = rect.width;
    const cssH = (rect.width * hh) / w;
    const c = ctx2d;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, cssW, cssH);
    c.drawImage(st.frame.img, 0, 0, cssW, cssH);
    const accent = cssVar('--accent', '#FF6A00');
    const live = cssVar('--live', '#22D3EE');
    const bad = cssVar('--incident', '#FF5C5C');
    const ink = cssVar('--ink', '#030303');
    const light = cssVar('--text', '#E8EAED');
    const onAccent = cssVar('--on-accent', '#030303');
    const css = st.points.map((p) => (p ? imageToCss(p, { width: cssW, height: cssH }, w, hh) : null));
    const placed = css.filter(Boolean);
    const quad = validateQuad(st.points, w, hh);
    const complete = placed.length === 4;
    const line = (a, b, width, colour, dash) => {
      c.beginPath(); c.moveTo(a[0], a[1]); c.lineTo(b[0], b[1]);
      c.lineWidth = width; c.strokeStyle = colour; c.setLineDash(dash || []); c.stroke(); c.setLineDash([]);
    };
    if (placed.length >= 2) {
      // dark under-stroke first so the outline reads on bright and dark frames
      const path = () => {
        c.beginPath();
        css.forEach((p, i) => { if (p) { if (i === 0 || !css[i - 1]) c.moveTo(p[0], p[1]); else c.lineTo(p[0], p[1]); } });
        if (complete) c.closePath();
      };
      if (complete) { path(); c.fillStyle = quad.ok ? `${accent}33` : `${bad}33`; c.fill(); }
      path(); c.lineWidth = 5; c.strokeStyle = `${ink}CC`; c.stroke();
      path(); c.lineWidth = 2; c.strokeStyle = quad.ok || !complete ? accent : bad; c.setLineDash(quad.ok || !complete ? [] : [6, 4]); c.stroke(); c.setLineDash([]);
      if (css[0] && css[1]) line(css[0], css[1], 4, quad.ok || !complete ? accent : bad); // near edge, drawn heavier
    }
    if (complete && quad.ok) {
      // traffic arrow: from the far edge toward the near edge, or the reverse
      const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      const near = mid(css[0], css[1]);
      const far = mid(css[2], css[3]);
      const toward = readParams().direction !== 'away_from_camera';
      const [from, to] = toward ? [far, near] : [near, far];
      const ang = Math.atan2(to[1] - from[1], to[0] - from[0]);
      const tip = [from[0] + (to[0] - from[0]) * 0.8, from[1] + (to[1] - from[1]) * 0.8];
      const tail = [from[0] + (to[0] - from[0]) * 0.2, from[1] + (to[1] - from[1]) * 0.2];
      line(tail, tip, 5, `${ink}CC`);
      line(tail, tip, 3, live);
      c.beginPath();
      c.moveTo(tip[0] + Math.cos(ang) * 10, tip[1] + Math.sin(ang) * 10);
      c.lineTo(tip[0] + Math.cos(ang + 2.5) * 10, tip[1] + Math.sin(ang + 2.5) * 10);
      c.lineTo(tip[0] + Math.cos(ang - 2.5) * 10, tip[1] + Math.sin(ang - 2.5) * 10);
      c.closePath(); c.fillStyle = live; c.strokeStyle = `${ink}CC`; c.lineWidth = 1.5; c.stroke(); c.fill();
    }
    css.forEach((p, i) => {
      if (!p) return;
      const active = st.drag === i || st.hover === i;
      if (active) { c.beginPath(); c.arc(p[0], p[1], 18, 0, Math.PI * 2); c.lineWidth = 3; c.strokeStyle = live; c.stroke(); }
      c.beginPath(); c.arc(p[0], p[1], 13, 0, Math.PI * 2); c.fillStyle = light; c.fill();
      c.beginPath(); c.arc(p[0], p[1], 11, 0, Math.PI * 2); c.fillStyle = accent; c.fill();
      c.lineWidth = 1.5; c.strokeStyle = ink; c.stroke();
      c.fillStyle = onAccent; c.font = `600 13px ${cssVar('--font-mono', 'monospace')}`; c.textAlign = 'center'; c.textBaseline = 'middle';
      c.fillText(String(i + 1), p[0], p[1] + 0.5);
    });
  }

  // ---------- canvas: pointer ----------

  const localPos = (ev) => {
    const r = el.canvas.getBoundingClientRect();
    return { rect: r, x: ev.clientX - r.left, y: ev.clientY - r.top };
  };
  const hitRadius = (ev) => (ev.pointerType === 'touch' ? 26 : 16);

  el.canvas.addEventListener('pointerdown', (ev) => {
    if (st.frame.phase !== 'ready' || el.controls.disabled) return;
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    const { rect, x, y } = localPos(ev);
    const { w, h: hh } = space();
    const cur = clientToImage(ev.clientX, ev.clientY, rect, w, hh);
    if (!cur) return;
    let slot = hitTest(st.points, x, y, rect, w, hh, hitRadius(ev));
    if (slot >= 0) {
      st.dragOffset = [st.points[slot][0] - cur[0], st.points[slot][1] - cur[1]];
    } else {
      slot = st.points.indexOf(null);
      if (slot < 0) { announce('All four points are placed. Drag a point to move it.'); return; }
      st.points[slot] = cur;
      st.order.push(slot);
      st.dragOffset = [0, 0];
    }
    st.drag = slot;
    st.startErr = null;
    try { el.canvas.setPointerCapture(ev.pointerId); } catch { /* pointer already gone */ }
    ev.preventDefault();
    syncCoords();
    paint();
  });

  el.canvas.addEventListener('pointermove', (ev) => {
    if (st.frame.phase !== 'ready') return;
    const { rect, x, y } = localPos(ev);
    const { w, h: hh } = space();
    if (st.drag >= 0) {
      const cur = clientToImage(ev.clientX, ev.clientY, rect, w, hh);
      if (!cur) return;
      st.points[st.drag] = [Math.min(w, Math.max(0, cur[0] + st.dragOffset[0])), Math.min(hh, Math.max(0, cur[1] + st.dragOffset[1]))];
      syncCoords();
      paint();
      return;
    }
    const hov = hitTest(st.points, x, y, rect, w, hh, hitRadius(ev));
    if (hov !== st.hover) { st.hover = hov; el.canvas.dataset.over = hov >= 0 ? 'point' : 'empty'; drawStage(); }
  });
  const endDrag = () => { if (st.drag >= 0) { st.drag = -1; paint(); } };
  el.canvas.addEventListener('pointerup', endDrag);
  el.canvas.addEventListener('pointercancel', endDrag);
  el.canvas.addEventListener('pointerleave', () => { if (st.hover !== -1 && st.drag < 0) { st.hover = -1; el.canvas.dataset.over = 'empty'; drawStage(); } });

  el.undo.addEventListener('click', () => {
    const slot = st.order.pop();
    if (slot === undefined) return;
    st.points[slot] = null;
    st.startErr = null;
    syncCoords();
    paint();
  });
  el.reset.addEventListener('click', () => {
    st.points = [null, null, null, null];
    st.order = [];
    st.startErr = null;
    syncCoords();
    announce('All points cleared.');
    paint();
  });

  if (globalThis.ResizeObserver) new ResizeObserver(() => drawStage()).observe(el.stage);

  // ---------- start ----------

  function startReason() {
    const b = blockedReason();
    if (b) return b;
    if (!st.connected) return 'The server is disconnected.';
    if (isRunning()) return 'An analysis is already running. Stop it first.';
    if (!st.video) return st.up.phase === 'uploading' || st.up.phase === 'saving' ? 'Wait for the upload to finish.' : 'Upload a video first.';
    if (st.frame.phase === 'loading') return 'Wait for the first frame to load.';
    if (st.frame.phase !== 'ready') return 'The first frame is not available, so points cannot be marked.';
    if (!el.label.value) return 'Choose whether this footage is staged or real.';
    const q = validateQuad(st.points, st.frame.w, st.frame.h);
    if (!q.ok) return q.reason;
    for (let i = 0; i < 4; i++) { const p = coordProblem(i); if (p) return p; }
    const pv = validateParams(readParams());
    if (!pv.ok) return Object.values(pv.errors)[0];
    return null;
  }

  async function startAnalysis() {
    if (startReason() || st.starting) return;
    const pv = validateParams(readParams());
    const body = buildAnalyzeBody({ label: el.label.value, points: st.points, values: pv.values, direction: readParams().direction });
    st.starting = true;
    st.startErr = null;
    paint();
    try {
      const res = await postJSON(`/api/video/${st.video.id}/analyze`, body, { timeout: 20000 });
      st.job = (res && res.job) || { status: 'running', video_id: st.video.id, label: body.label, elapsed_s: 0, log_tail: [] };
      st.jobErr = null;
      el.details.open = true;
      toast(`Analysis started as ${body.label === 'REAL' ? 'real footage (T1)' : body.label === 'SYNTHETIC' ? 'a generated clip (T3 simulation)' : 'staged test (T2)'}`, 'ok');
      announce('Analysis started. Watch the map and banner above.');
      startPolling();
    } catch (err) {
      st.startErr = err.status === 409 ? `Could not start: ${err.message}` : `Could not start the analysis: ${err.message}`;
    } finally {
      st.starting = false;
      paint();
    }
  }
  el.start.addEventListener('click', startAnalysis);

  for (const inp of [el.width, el.length, el.maxs, el.fps, el.label]) inp.addEventListener('input', () => { inp.dataset.touched = '1'; st.startErr = null; paint(); });
  for (const r of document.querySelectorAll('input[name="vid-dir"]')) r.addEventListener('change', () => { r.dataset.touched = '1'; paint(); });

  // ---------- job polling ----------

  function startPolling() {
    if (st.polling) return;
    st.polling = true;
    const tick = async () => {
      let again = false;
      st.lastPoll = Date.now();
      try {
        const prev = st.job && st.job.status;
        const j = await getJSON('/api/video/job', { timeout: 5000 });
        if (j) {
          st.job = j;
          st.jobErr = null;
          if (prev === 'running' && j.status !== 'running') {
            const word = STATUS_WORD[j.status] || j.status;
            if (j.status === 'done') toast('Video analysis finished', 'ok');
            else toast(`Video analysis ${String(word).toLowerCase()}. ${sanitizeLogLine(j.message || '', 160)}`, j.status === 'failed' ? 'error' : 'ok');
            announce(`Video analysis ${String(word).toLowerCase()}.`);
          }
          again = j.status === 'running';
        }
      } catch (err) {
        st.jobErr = `Could not read the job status: ${err.message}`;
        again = isRunning() && err.status !== 404;
      }
      paint();
      if (again) st.pollTimer = setTimeout(tick, 1000);
      else st.polling = false;
    };
    tick();
  }

  async function stopJob() {
    if (st.stopping || !isRunning()) return;
    st.stopping = true;
    st.stopErr = null;
    paint();
    try {
      const res = await postJSON('/api/video/stop', {});
      if (res && res.job) st.job = res.job;
      toast('Analysis stopped', 'ok');
    } catch (err) {
      st.stopErr = `Could not stop: ${err.message}`;
    } finally {
      st.stopping = false;
      startPolling();
      paint();
    }
  }
  el.stop.addEventListener('click', stopJob);

  // ---------- delete ----------

  async function deleteUpload(u) {
    if (st.deleting.has(u.id)) return;
    st.deleting.add(u.id);
    paint();
    try {
      await postJSON(`/api/video/${u.id}/delete`, {});
      st.uploads = st.uploads.filter((x) => x.id !== u.id);
      if (st.video && st.video.id === u.id) { st.up = { phase: 'idle', loaded: 0, total: 0, error: null, xhr: null }; st.file = null; forgetVideo(); }
      toast(`Deleted ${u.name}`, 'ok');
    } catch (err) {
      toast(`Could not delete ${u.name}: ${err.message}`);
    } finally {
      st.deleting.delete(u.id);
      paint();
    }
  }

  // ---------- paint ----------

  function paintNote() {
    const c = st.caps;
    let kind = null;
    let title = '';
    let text = '';
    let code = '';
    if (c && c.enabled === false) {
      kind = 'off'; title = 'Video upload is off';
      text = c.reason || FALLBACK_OFF;
    } else if (c && c.ready === false && !c.stub) {
      kind = 'notready'; title = 'Not ready: the analysis packages are missing';
      const miss = missingPackages(c);
      text = miss.length ? `The server cannot find ${miss.join(' and ')}. Install them, then restart the server.` : 'The server reports it is not ready to analyze video. Install the packages below, then restart the server.';
      code = c.install_hint || 'pip install ultralytics opencv-python';
    } else if (c && c.stub) {
      kind = 'stub'; title = 'STUB: fake detections, not your video';
      text = 'The server is running in stub mode. Vehicles and events on the map are generated, and nothing is read from the file you upload.';
    }
    el.note.hidden = !kind;
    el.note.dataset.kind = kind || '';
    if (!kind) return;
    if (el.note.__k !== kind) {
      el.note.__k = kind;
      clear(el.noteIcon);
      el.noteIcon.append(icon(kind === 'off' ? 'square' : 'triangle', 18));
    }
    setText(el.noteTitle, title);
    setText(el.noteText, text);
    show(el.noteCode, code);
  }

  function paintFileRow() {
    const blocked = blockedReason();
    const c = caps();
    const exts = Array.isArray(c.extensions) && c.extensions.length ? c.extensions : DEFAULT_EXTENSIONS;
    const limit = isNum(c.max_mb) ? `Up to ${c.max_mb} MB. ` : '';
    setText(el.limits, blocked ? 'Unavailable. See the notice above.' : `${limit}Accepted: ${exts.join(', ')}.`);
    if (el.drop.dataset.state !== 'over' || blocked) {
      el.drop.dataset.state = blocked ? 'disabled' : (st.file && !checkFile(st.file, c).ok) || st.up.phase === 'error' ? 'error' : st.file ? 'filled' : 'idle';
    }
    setText(el.dropText, st.file ? 'or drop a different file here' : 'or drop it here');
    setText(el.pick, st.file ? 'Choose a different file' : 'Choose a video file');
    const busy = st.up.phase === 'uploading' || st.up.phase === 'saving';
    el.pick.disabled = busy;
    if (st.file) { el.fileinfo.hidden = false; setText(el.fileinfo, `${st.file.name}  \u00B7  ${fmtMB(st.file.size)}`); } else el.fileinfo.hidden = true;
    const chk = st.file ? checkFile(st.file, c) : { ok: true };
    show(el.fileerr, !chk.ok ? chk.reason : st.fileDrop);
    el.fileerr.dataset.kind = chk.ok ? 'info' : 'error';
  }

  function paintUpload() {
    const busy = st.up.phase === 'uploading' || st.up.phase === 'saving';
    const reason = uploadReason();
    const retry = st.up.phase === 'error';
    const canRetry = retry && !blockedReason() && st.connected && st.file && checkFile(st.file, caps()).ok;
    el.upload.disabled = retry ? !canRetry : !!reason;
    el.upload.setAttribute('aria-busy', busy ? 'true' : 'false');
    setText(el.uploadText, busy ? (st.up.phase === 'saving' ? 'Saving' : 'Uploading') : st.up.phase === 'done' ? 'Uploaded' : retry ? 'Retry upload' : 'Upload');
    const why = busy ? '' : el.upload.disabled ? reason || '' : '';
    show(el.uploadWhy, why);
    el.cancel.hidden = !busy;
    const showBar = busy || st.up.phase === 'done';
    el.up.hidden = !showBar;
    if (showBar) {
      const pct = st.up.total > 0 ? Math.min(100, (st.up.loaded / st.up.total) * 100) : 0;
      el.upBar.style.width = `${pct.toFixed(1)}%`;
      el.upBar.parentElement.setAttribute('aria-valuenow', String(Math.round(pct)));
      setText(el.upText, st.up.phase === 'saving' ? `Sent ${fmtMB(st.up.total)}. Waiting for the server to save it\u2026`
        : st.up.phase === 'done' ? `Uploaded ${fmtMB(st.up.total)}`
        : `Uploading ${fmtMB(st.up.loaded)} of ${fmtMB(st.up.total)} (${Math.round(pct)}%)`);
    }
    show(el.upErr, st.up.error);
    el.upErr.dataset.kind = st.up.phase === 'error' ? 'error' : 'info';
  }

  function paintStage() {
    const b = blockedReason();
    const phase = b ? 'disabled' : st.frame.phase === 'idle' ? 'empty' : st.frame.phase;
    el.stage.dataset.state = phase;
    el.stage.setAttribute('aria-busy', phase === 'loading' ? 'true' : 'false');
    const msgBox = el.stageText.parentElement;
    msgBox.hidden = phase === 'ready';
    el.canvas.hidden = phase !== 'ready';
    el.frameRetry.hidden = phase !== 'error';
    if (phase === 'disabled') setText(el.stageText, 'Unavailable. See the notice above.');
    else if (phase === 'empty') setText(el.stageText, st.up.phase === 'uploading' || st.up.phase === 'saving' ? 'Uploading. The first frame appears here when it is saved.' : 'Upload a video to see its first frame here.');
    else if (phase === 'loading') setText(el.stageText, 'Loading the first frame\u2026');
    else if (phase === 'error') setText(el.stageText, st.frame.error || 'The first frame could not be loaded.');
    if (phase === 'ready') drawStage();
  }

  function paintPoints() {
    const ready = st.frame.phase === 'ready';
    const placed = st.points.filter(Boolean).length;
    const next = st.points.indexOf(null);
    const { w, h: hh } = space();
    let msg = '';
    if (!ready) msg = 'Points can be marked once the first frame is loaded.';
    else if (next >= 0) msg = `Click point ${next + 1} of 4: ${POINT_NAMES[next]}. ${placed ? 'Drag a placed point to adjust it.' : ''}`.trim();
    else msg = 'All four points are placed. Drag any point to adjust it.';
    setText(el.next, msg);
    const probs = [0, 1, 2, 3].map(coordProblem).filter(Boolean);
    const q = ready && placed === 4 ? validateQuad(st.points, w, hh) : { ok: true };
    const hint = ready && placed === 4 && q.ok ? orderHint(st.points) : null;
    show(el.quadErr, probs[0] || (!q.ok ? q.reason : hint));
    el.quadErr.dataset.kind = probs[0] || !q.ok ? 'error' : 'info';
    const lock = el.controls.disabled || !ready;
    el.undo.disabled = lock || !st.order.length;
    el.reset.disabled = lock || !placed;
    show(el.ptsWhy, !ready ? '' : !placed ? 'Nothing to undo or reset yet.' : '');
    document.querySelectorAll('#vid-coords-grid input').forEach((inp) => {
      inp.disabled = el.controls.disabled || !ready;
      const i = Number(inp.dataset.slot);
      const bad = !!coordProblem(i);
      if (bad) inp.setAttribute('aria-invalid', 'true'); else inp.removeAttribute('aria-invalid');
    });
    $('vid-coords').disabled = !ready;
  }

  function paintParams() {
    const pv = validateParams(readParams());
    for (const [key, inp] of [['lane_width_m', el.width], ['lane_length_m', el.length], ['max_seconds', el.maxs], ['fps', el.fps]]) {
      if (pv.errors[key]) inp.setAttribute('aria-invalid', 'true'); else inp.removeAttribute('aria-invalid');
    }
    const first = Object.values(pv.errors)[0] || '';
    show(el.paramsErr, first);
  }

  function paintStart() {
    const reason = startReason();
    el.start.disabled = !!reason || st.starting;
    el.start.setAttribute('aria-busy', st.starting ? 'true' : 'false');
    setText(el.startText, st.starting ? 'Starting' : 'Start analysis');
    show(el.startWhy, el.start.disabled && !st.starting ? reason : '');
    show(el.startErr, st.startErr);
  }

  function chipFill(node, status) {
    const key = `${status}`;
    if (node.__k !== key) {
      node.__k = key;
      clear(node);
      node.dataset.status = status;
      node.append(icon(STATUS_ICON[status] || 'ring', 12), h('span', {}, STATUS_WORD[status] || status));
    }
  }

  function paintJob() {
    const j = st.job;
    const visible = !!(j && j.status && j.status !== 'idle');
    el.job.hidden = !visible;
    if (!visible) return;
    chipFill(el.jobChip, j.status);
    setText(el.jobElapsed, `elapsed ${fmtElapsed(j.elapsed_s)}`);
    const msg = j.message || (j.status === 'running' ? `Running the detector on the video${j.label ? `, labelled ${j.label}` : ''}.` : '');
    setText(el.jobMsg, msg);
    el.jobMsg.dataset.status = j.status;
    const wantsHint = j.status === 'failed' && (j.exit_code === 2 || /install|missing|module/i.test(String(j.message || '')));
    show(el.jobHint, wantsHint ? caps().install_hint || 'pip install ultralytics opencv-python' : '');
    const pr = j.progress && typeof j.progress === 'object' ? j.progress : null;
    const tt = tierText(st.snap && st.snap.tier);
    const statKey = JSON.stringify([pr && pr.frames, pr && pr.events, tt]);
    if (el.jobFrames.__k !== statKey) {
      el.jobFrames.__k = statKey;
      for (const [node, v] of [[el.jobFrames, pr && pr.frames], [el.jobEvents, pr && pr.events]]) {
        clear(node);
        if (isNum(v)) node.append(String(v)); else node.append(na());
      }
      clear(el.jobTier);
      if (tt) el.jobTier.append(tt); else el.jobTier.append(na());
    }
    el.jobPoint.hidden = j.status !== 'running';
    const running = j.status === 'running';
    el.stop.disabled = !running || st.stopping || !st.connected;
    el.stop.setAttribute('aria-busy', st.stopping ? 'true' : 'false');
    show(el.stopWhy, el.stop.disabled && !st.stopping ? (!running ? 'Nothing is running.' : 'The server is disconnected.') : '');
    show(el.stopErr, st.stopErr || st.jobErr);
    const lines = Array.isArray(j.log_tail) ? j.log_tail.slice(-20).map((l) => sanitizeLogLine(l)) : [];
    const text = lines.length ? lines.join('\n') : 'No output yet.';
    if (el.log.textContent !== text) {
      const atEnd = el.log.scrollTop + el.log.clientHeight >= el.log.scrollHeight - 8;
      el.log.textContent = text;
      if (atEnd) el.log.scrollTop = el.log.scrollHeight;
    }
  }

  function paintUploads() {
    const key = JSON.stringify([st.uploads, [...st.deleting], st.job && st.job.status, st.job && st.job.video_id]);
    if (el.ulist.__k === key) return;
    el.ulist.__k = key;
    clear(el.ulist);
    if (!st.uploads.length) { el.ulist.append(h('li', { class: 'empty' }, 'No uploads in this session.')); return; }
    for (const u of st.uploads) {
      const inUse = isRunning() && st.job.video_id === u.id;
      const busy = st.deleting.has(u.id);
      const whyId = `vid-uw-${u.id}`;
      el.ulist.append(h('li', { class: 'vid-u' },
        h('div', { class: 'vid-u__main' },
          h('p', { class: 'vid-u__name' }, u.name),
          h('p', { class: 'vid-u__meta mono' }, `${isNum(u.size_mb) ? `${u.size_mb} MB` : 'size n/a'}  \u00B7  ${u.id}${u.current ? '  \u00B7  in use here' : ''}`),
          inUse ? h('p', { id: whyId, class: 'why' }, 'The running analysis is reading this file.') : null),
        h('button', {
          class: 'btn btn--small', type: 'button', disabled: inUse || busy || !st.connected ? true : null, 'aria-busy': busy ? 'true' : 'false',
          'aria-label': `Delete ${u.name} from this computer`, 'aria-describedby': inUse ? whyId : null, onclick: () => deleteUpload(u),
        }, 'Delete')));
    }
  }

  function paintSummary() {
    const j = st.job;
    const b = blockedReason();
    const want = j && j.status && j.status !== 'idle' ? `job:${j.status}` : b ? 'blocked' : '';
    if (el.sumStatus.__k === want) return;
    el.sumStatus.__k = want;
    clear(el.sumStatus);
    if (want.startsWith('job:')) {
      const chip = h('span', { class: 'vid-chip', 'data-status': j.status });
      chipFill(chip, j.status);
      el.sumStatus.append(chip);
    } else if (b) {
      el.sumStatus.append(h('span', { class: 'vid-chip', 'data-status': 'blocked' }, icon('square', 12), h('span', {}, 'Unavailable')));
    }
  }

  function paint() {
    el.card.hidden = st.capsPhase !== 'ok';
    if (st.capsPhase !== 'ok') return;
    const b = blockedReason();
    el.controls.disabled = !!b;
    paintNote();
    paintFileRow();
    paintUpload();
    paintStage();
    paintPoints();
    paintParams();
    paintStart();
    paintJob();
    paintUploads();
    paintSummary();
    paintChip();
  }

  // ---------- header chip and snapshot hook ----------

  function paintChip() {
    const vj = st.snap && st.snap.video_job;
    const running = !!(vj && (vj.status === 'running' || vj.status === undefined));
    const key = running ? `on:${isNum(vj.elapsed_s) ? Math.floor(vj.elapsed_s) : 'n'}` : 'off';
    if (el.chip.__k === key) return;
    el.chip.__k = key;
    el.chip.hidden = !running;
    clear(el.chip);
    if (!running) return;
    el.chip.append(icon('play', 12, 'chip__icon'), h('strong', {}, 'Analyzing video'),
      isNum(vj.elapsed_s) ? h('span', { class: 'chip__sub mono' }, `${Math.floor(vj.elapsed_s)} s`) : null);
    el.chip.title = 'A video file is being analyzed. See the Analyze a video panel.';
  }

  /** Called from render() in main.js on every snapshot. Safe when the video routes do not exist. */
  function update(snap, connected) {
    st.snap = snap || null;
    st.connected = !!connected;
    const now = !!(snap && snap.video_job);
    const stale = !now && st.job && st.job.status === 'running'; // snapshot says it ended, the job panel has not caught up
    if ((now || stale) && !st.polling && Date.now() - st.lastPoll > 1500) startPolling();
    if (st.capsPhase === 'ok') paint();
    else paintChip();
  }

  buildCoords();
  paint();

  return { load, update };
}
