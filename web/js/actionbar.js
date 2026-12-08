// actionbar.js: the response steps inside the state banner. Four steps (Confirm, Approve diversion,
// Dispatch marshals, Clear) as a stepper with a progress line. Only the current legal step is the primary
// button. Finished steps show a drawn check. "Dismiss as false alarm" is secondary and only legal before Confirm.
// Steps unlock in legal order only (legalActions); the server still has the last word (HTTP 409).
//
// Eight states of a step button: default (todo, dashed), hover, focus-visible (global ring), active (pressed),
// disabled (todo and done, reason shown under it), loading (aria-busy while the POST is in flight),
// empty (the whole bar is hidden when there is no incident), error (a 409 shows as a toast from main.js).

import { legalActions, whyDisabled } from './panels.js';
import { KEY_FOR_ACTION } from './shortcuts.js';

export const STEPS = [
  { action: 'confirm', label: 'Confirm' },
  { action: 'approve_diversion', label: 'Approve diversion' },
  { action: 'dispatch_marshals', label: 'Dispatch marshals' },
  { action: 'clear', label: 'Clear' },
];

/** Which steps are finished, from the incident alone. */
export function doneFlags(inc) {
  const d = (inc && inc.diversion) || {};
  return {
    confirm: !!(inc && inc.confirmed),
    approve_diversion: !!d.approved,
    dispatch_marshals: !!(inc && inc.marshals_dispatched),
    clear: !!(inc && inc.state === 'CLEARED'),
  };
}

/** One model row per step: status todo | current | done, whether the button is enabled, and the reason if not. */
export function stepModel(inc, ctx) {
  const legal = legalActions(inc);
  const done = doneFlags(inc);
  const net = !ctx.connected || !!ctx.pending;
  return STEPS.map((s) => {
    const enabled = !net && !!legal[s.action];
    const status = done[s.action] ? 'done' : legal[s.action] ? 'current' : 'todo';
    return { ...s, status, enabled, why: enabled ? '' : whyDisabled(s.action, inc, ctx) };
  });
}

const $ = (id) => document.getElementById(id);
const setText = (el, text) => { if (el.textContent !== text) el.textContent = text; };

/** Paint the bar. Everything updates in place so keyboard focus is never lost. */
export function renderActionBar(snap, ctx) {
  const inc = snap && snap.incident;
  const bar = $('action-bar');
  bar.hidden = !inc;
  if (!inc) return;
  bar.dataset.incidentState = inc.state;
  const model = stepModel(inc, ctx);
  let doneCount = 0;
  for (const m of model) {
    const li = bar.querySelector(`.astep[data-step="${m.action}"]`);
    const btn = li.querySelector('button');
    li.dataset.status = m.status;
    btn.disabled = !m.enabled;
    btn.setAttribute('aria-busy', ctx.pending === m.action ? 'true' : 'false');
    const why = $(`why-${m.action}`);
    setText(why, m.why);
    why.hidden = !m.why;
    if (m.why) btn.setAttribute('title', m.why); else btn.removeAttribute('title');
    if (m.status === 'done') doneCount++;
  }
  // progress line: one segment per step, filled when that step is done
  const segs = $('abar-progress').children;
  for (let i = 0; i < segs.length; i++) segs[i].dataset.on = i < doneCount ? '1' : '0';

  const legal = legalActions(inc);
  const net = !ctx.connected || !!ctx.pending;
  const dis = bar.querySelector('[data-action="dismiss"]');
  dis.disabled = net || !legal.dismiss;
  dis.setAttribute('aria-busy', ctx.pending === 'dismiss' ? 'true' : 'false');
  const dwhy = dis.disabled ? whyDisabled('dismiss', inc, ctx) : '';
  setText($('why-dismiss'), dwhy);
  $('why-dismiss').hidden = !dwhy;
  if (dwhy) dis.setAttribute('title', dwhy); else dis.removeAttribute('title');

  const cur = model.find((m) => m.status === 'current');
  let hint = '';
  if (!ctx.connected) hint = 'Disconnected: actions are paused until the server is back.';
  else if (inc.state === 'CLEARED') hint = 'All four steps are done. The lane is open.';
  else if (cur) hint = `Press ${KEY_FOR_ACTION[cur.action]} for ${cur.label.toLowerCase()}.${legal.dismiss ? ' Press Esc twice to dismiss it as a false alarm.' : ''}`;
  else hint = 'No step is available right now. Read the reason under each step.';
  setText($('act-hint'), hint);
}
