// video-geom.js: pure helpers for the "Analyze a video" panel. No DOM, no network.
// Imported by js/video.js in the browser and unit-checked in node (web/dev/check.mjs).
// Image space is the video frame in pixels: x right, y down, origin top-left.

export const POINT_NAMES = ['near-left', 'near-right', 'far-right', 'far-left'];
export const DEFAULT_EXTENSIONS = ['.mp4', '.m4v', '.mov', '.avi', '.mkv', '.webm'];
export const LIMITS = {
  lane_width_m: [0.5, 30],
  lane_length_m: [2, 200],
  max_seconds: [5, 900],
  fps: [2, 30],
};
export const PARAM_LABELS = {
  lane_width_m: 'Lane width',
  lane_length_m: 'Lane length',
  max_seconds: 'Max seconds',
  fps: 'Frames per second',
};
export const PARAM_UNITS = { lane_width_m: 'm', lane_length_m: 'm', max_seconds: 's', fps: 'fps' };

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/**
 * Pointer position on screen -> image pixel. `rect` is the canvas's getBoundingClientRect()
 * (left, top, width, height in CSS px); natW and natH are the frame's size in image pixels.
 * The canvas shows the whole frame stretched to its box, so this is a plain proportion.
 * The result is rounded to whole pixels and clamped to 0..natW and 0..natH.
 * Returns null when any size is not positive.
 */
export function clientToImage(clientX, clientY, rect, natW, natH) {
  if (!rect || !(rect.width > 0) || !(rect.height > 0) || !(natW > 0) || !(natH > 0)) return null;
  if (!isNum(clientX) || !isNum(clientY)) return null;
  const x = ((clientX - rect.left) * natW) / rect.width;
  const y = ((clientY - rect.top) * natH) / rect.height;
  return [Math.round(clamp(x, 0, natW)), Math.round(clamp(y, 0, natH))];
}

/** Image pixel -> CSS pixel offset inside the canvas box. Inverse of clientToImage (before rounding). */
export function imageToCss(pt, rect, natW, natH) {
  if (!pt || !rect || !(natW > 0) || !(natH > 0)) return null;
  return [(pt[0] * rect.width) / natW, (pt[1] * rect.height) / natH];
}

/**
 * Index of the placed point nearest to a canvas-local CSS position, within `radius` CSS px.
 * `points` may hold null for slots not placed yet. Returns -1 when none is close enough.
 */
export function hitTest(points, cssX, cssY, rect, natW, natH, radius) {
  let best = -1;
  let bestD = radius * radius;
  points.forEach((p, i) => {
    if (!p) return;
    const c = imageToCss(p, rect, natW, natH);
    if (!c) return;
    const d = (c[0] - cssX) ** 2 + (c[1] - cssY) ** 2;
    if (d <= bestD) { bestD = d; best = i; }
  });
  return best;
}

/**
 * Four ground points must be placed, inside the frame, and form a convex four-sided shape that does
 * not cross itself and is not a straight line. Mirrors the server rules, which stay the authority.
 * Returns {ok, reason}. `reason` is a plain sentence when not ok.
 */
export function validateQuad(points, w, h) {
  if (!Array.isArray(points) || points.length !== 4 || points.some((p) => !p)) {
    const placed = Array.isArray(points) ? points.filter(Boolean).length : 0;
    return { ok: false, reason: `Mark all 4 ground points (${placed} of 4 placed).` };
  }
  for (let i = 0; i < 4; i++) {
    const [x, y] = points[i];
    if (!isNum(x) || !isNum(y)) return { ok: false, reason: `Point ${i + 1} needs a number for x and for y.` };
    if (x < 0 || y < 0 || (w > 0 && x > w) || (h > 0 && y > h)) {
      return { ok: false, reason: `Point ${i + 1} is outside the picture (x 0 to ${w}, y 0 to ${h}).` };
    }
  }
  const cross = [];
  for (let i = 0; i < 4; i++) {
    const a = points[i];
    const b = points[(i + 1) % 4];
    const c = points[(i + 2) % 4];
    cross.push((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]));
  }
  if (cross.some((v) => Math.abs(v) < 1e-9)) {
    return { ok: false, reason: 'Three of the points are in a straight line. Spread the corners out to form a rectangle shape.' };
  }
  const sign = Math.sign(cross[0]);
  if (cross.some((v) => Math.sign(v) !== sign)) {
    return { ok: false, reason: 'The outline crosses itself or bends inward. Go around the corners in order: 1, 2, 3, 4.' };
  }
  let area2 = 0;
  for (let i = 0; i < 4; i++) {
    const a = points[i];
    const b = points[(i + 1) % 4];
    area2 += a[0] * b[1] - b[0] * a[1];
  }
  if (Math.abs(area2) / 2 < 16) return { ok: false, reason: 'The four points are almost on top of each other. Spread them out.' };
  return { ok: true, reason: null };
}

/**
 * Soft hint, never blocks. Points 1 and 2 should be the edge nearest the camera, which is lower in
 * the picture than points 3 and 4. Returns a sentence or null.
 */
export function orderHint(points) {
  if (!Array.isArray(points) || points.length !== 4 || points.some((p) => !p)) return null;
  const near = (points[0][1] + points[1][1]) / 2;
  const far = (points[2][1] + points[3][1]) / 2;
  if (near < far) return 'Points 1 and 2 are higher in the picture than 3 and 4. They should be the edge closest to the camera. Check the order.';
  return null;
}

/** Read the four numeric fields. Returns {ok, errors:{field:message}, values:{field:number|null}}. */
export function validateParams(raw) {
  const errors = {};
  const values = {};
  for (const key of Object.keys(LIMITS)) {
    const [lo, hi] = LIMITS[key];
    const text = raw[key];
    const v = typeof text === 'number' ? text : Number(String(text ?? '').trim());
    const label = PARAM_LABELS[key];
    if (text === '' || text === null || text === undefined || !isNum(v)) {
      values[key] = null;
      errors[key] = `${label}: enter a number from ${lo} to ${hi}.`;
    } else if (v < lo || v > hi) {
      values[key] = v;
      errors[key] = `${label}: ${v} is out of range, use ${lo} to ${hi} ${PARAM_UNITS[key]}.`;
    } else {
      values[key] = v;
    }
  }
  if (raw.direction !== 'toward_camera' && raw.direction !== 'away_from_camera') errors.direction = 'Pick the traffic direction.';
  return { ok: Object.keys(errors).length === 0, errors, values };
}

export function extOf(name) {
  const m = /\.([A-Za-z0-9]{1,8})$/.exec(String(name ?? ''));
  return m ? `.${m[1].toLowerCase()}` : '';
}

export const bytesToMB = (n) => n / (1024 * 1024);
export const fmtMB = (n) => (isNum(n) ? `${bytesToMB(n).toFixed(bytesToMB(n) < 10 ? 2 : 1)} MB` : 'n/a');

/** Client-side file screening before any bytes are sent. The server repeats every check. */
export function checkFile(file, caps) {
  if (!file) return { ok: false, reason: 'Choose a video file first.' };
  const exts = caps && Array.isArray(caps.extensions) && caps.extensions.length ? caps.extensions : DEFAULT_EXTENSIONS;
  const ext = extOf(file.name);
  if (!exts.includes(ext)) {
    return { ok: false, reason: `${ext ? `"${ext}" files are` : 'Files without an extension are'} not accepted. Use ${exts.join(', ')}.` };
  }
  if (!(file.size > 0)) return { ok: false, reason: 'This file is empty.' };
  const maxMB = caps && isNum(caps.max_mb) ? caps.max_mb : null;
  if (maxMB !== null && file.size > maxMB * 1024 * 1024) {
    return { ok: false, reason: `This file is ${bytesToMB(file.size).toFixed(1)} MB. The limit is ${maxMB} MB.` };
  }
  return { ok: true, reason: null };
}

/** Which of the two packages the server reports missing, by pip name. */
export function missingPackages(caps) {
  const out = [];
  if (caps && caps.cv2 === false) out.push('opencv-python');
  if (caps && caps.ultralytics === false) out.push('ultralytics');
  return out;
}

/** Log lines are untrusted text: drop control characters, collapse spaces, cap the length. */
export function sanitizeLogLine(line, max = 300) {
  const t = String(line ?? '').replace(/[\u0000-\u001f\u007f-\u009f]/g, ' ').replace(/ {2,}/g, ' ').trim();
  return t.length > max ? `${t.slice(0, max - 1)}\u2026` : t;
}

export function fmtElapsed(sec) {
  if (!isNum(sec) || sec < 0) return 'n/a';
  if (sec < 60) return `${sec.toFixed(1)} s`;
  const m = Math.floor(sec / 60);
  return `${m} min ${Math.round(sec - m * 60)} s`;
}

/** The JSON body for POST /api/video/<id>/analyze. Values must already be validated. */
export function buildAnalyzeBody({ label, points, values, direction }) {
  return {
    label,
    image_points: points.map((p) => [p[0], p[1]]),
    lane_width_m: values.lane_width_m,
    lane_length_m: values.lane_length_m,
    direction,
    max_seconds: values.max_seconds,
    fps: values.fps,
  };
}
