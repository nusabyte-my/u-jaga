// api.js: fetch helpers and the SSE stream with reconnect and backoff.
// All paths are relative to the page origin. Add ?api=ORIGIN to the page URL to point
// any page at another server origin (the server sends CORS * on /api/*).

const params = new URLSearchParams(globalThis.location ? location.search : '');
// Only same-hostname overrides are honoured (different port is fine), so a crafted link cannot
// point the console at someone else's server. Cross-origin POSTs are refused by the server anyway.
export const BASE = (() => {
  const raw = params.get('api');
  if (!raw || !globalThis.location) return '';
  try {
    const u = new URL(raw);
    return u.hostname === location.hostname ? u.origin : '';
  } catch {
    return '';
  }
})();

export class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.name = 'ApiError';
    this.status = status; // 0 means the network failed
    this.data = data;
  }
}

async function request(method, path, body, { timeout = 8000, raw = false, signal = null } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  if (signal) { if (signal.aborted) ctrl.abort(); else signal.addEventListener('abort', () => ctrl.abort(), { once: true }); } // caller cancel
  let res;
  try {
    const init = { method, cache: 'no-store', signal: ctrl.signal, headers: {} };
    if (body !== undefined) {
      if (raw) {
        init.body = body;
        init.headers['Content-Type'] = 'application/octet-stream';
      } else {
        init.body = JSON.stringify(body);
        init.headers['Content-Type'] = 'application/json';
      }
    }
    res = await fetch(BASE + path, init);
  } catch (err) {
    const why = err && err.name === 'AbortError' ? 'timed out' : 'could not reach the server';
    throw new ApiError(`Request ${why}`, 0, null);
  } finally {
    clearTimeout(timer);
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (!res.ok || (data && data.ok === false)) {
    const msg = (data && (data.error || data.message)) || `HTTP ${res.status}`;
    throw new ApiError(String(msg), res.status, data);
  }
  return data;
}

export const getJSON = (path, opts) => request('GET', path, undefined, opts);
export const postJSON = (path, body, opts) => request('POST', path, body ?? {}, opts);
export const postRaw = (path, bytes, opts) => request('POST', path, bytes, { ...opts, raw: true });

/**
 * Open /api/stream. onStatus gets {state:'connecting'|'live'|'down', retryAt?}.
 * Reconnects with exponential backoff (1 s .. 10 s, jittered). Falls back to
 * polling /api/state when EventSource is not available.
 */
export function connectStream({ onSnapshot, onStatus }) {
  let es = null;
  let timer = null;
  let attempt = 0;
  let closed = false;
  let poller = null;

  const prime = () => {
    getJSON('/api/state').then((snap) => { if (!closed && snap) onSnapshot(snap); }).catch(() => {});
  };

  const schedule = () => {
    if (closed) return;
    const base = Math.min(10000, 1000 * 2 ** attempt);
    const delay = Math.round(base * (0.85 + Math.random() * 0.3));
    attempt += 1;
    onStatus({ state: 'down', retryAt: Date.now() + delay, attempt });
    timer = setTimeout(open, delay);
  };

  function open() {
    if (closed) return;
    clearTimeout(timer);
    onStatus({ state: 'connecting', attempt });
    if (typeof EventSource === 'undefined') return startPolling();
    es = new EventSource(BASE + '/api/stream');
    es.onopen = () => {
      attempt = 0;
      onStatus({ state: 'live' });
      prime();
    };
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg && msg.type === 'snapshot' && msg.data) onSnapshot(msg.data);
      } catch (e) {
        console.warn('Bad stream message', e);
      }
    };
    es.onerror = () => {
      if (es) { es.close(); es = null; }
      schedule();
    };
  }

  function startPolling() {
    const tick = async () => {
      if (closed) return;
      try {
        const snap = await getJSON('/api/state', { timeout: 4000 });
        attempt = 0;
        onStatus({ state: 'live' });
        if (snap) onSnapshot(snap);
        poller = setTimeout(tick, 1000);
      } catch {
        schedule();
      }
    };
    tick();
  }

  open();

  return {
    retryNow() {
      if (closed) return;
      if (es) { es.close(); es = null; }
      clearTimeout(timer);
      clearTimeout(poller);
      attempt = 0;
      open();
    },
    close() {
      closed = true;
      clearTimeout(timer);
      clearTimeout(poller);
      if (es) es.close();
    },
  };
}
