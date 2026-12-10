// hotspots.js: polls /api/hotspots and renders per-zone incident counts as plain text.

import { getJSON } from './api.js';

const POLL_MS = 15000;

export function formatHotspotRow(entry) {
  const zone = entry && entry.zone ? String(entry.zone) : 'unknown';
  const incidents = Number.isFinite(entry && entry.incidents) ? entry.incidents : 0;
  const dismissed = Number.isFinite(entry && entry.dismissed) ? entry.dismissed : 0;
  return `${zone} \u00B7 ${incidents} incident${incidents === 1 ? '' : 's'} \u00B7 ${dismissed} dismissed`;
}

export function renderHotspots(listEl, data) {
  if (!listEl) return;
  const zones = data && Array.isArray(data.zones) ? data.zones : [];
  listEl.replaceChildren();
  if (!zones.length) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = 'No hotspots yet.';
    listEl.appendChild(empty);
    return;
  }
  for (const entry of zones) {
    const li = document.createElement('li');
    li.className = 'tl';
    li.textContent = formatHotspotRow(entry);
    listEl.appendChild(li);
  }
}

export function initHotspots(listEl) {
  if (!listEl) return null;
  let loadedOnce = false;

  async function refresh() {
    try {
      const data = await getJSON('/api/hotspots');
      loadedOnce = true;
      renderHotspots(listEl, data);
    } catch {
      if (!loadedOnce) {
        listEl.replaceChildren();
        const empty = document.createElement('li');
        empty.className = 'empty';
        empty.textContent = 'Hotspots unavailable.';
        listEl.appendChild(empty);
      }
    }
  }

  refresh();
  const timer = setInterval(refresh, POLL_MS);
  return { refresh, stop: () => clearInterval(timer) };
}

if (typeof document !== 'undefined') {
  const el = document.getElementById('hotspots');
  if (el) initHotspots(el);
}
