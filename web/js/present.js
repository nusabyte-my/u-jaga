// present.js: presenter mode (?present=1 or key P). Six numbered beats from present-script.js.
// Each beat starts its scenario with POST /api/scenario/start at the speed the script gives, shows the sentence
// to say and what to look at, plus one live line built from the snapshot. Chrome is hidden by CSS
// (body.is-present); the action bar, pipeline strip and race bar stay.
//
// Eight states of the beat buttons: default, hover, focus-visible (global ring), active, disabled (Back on beat 1,
// Next on beat 6), loading (aria-busy while a scenario starts), empty n/a (six beats always exist),
// error (the start failed: the red line under the caption and a toast; the beat stays selected so Next retries it).

import { h, clear } from './format.js';
import { BEATS, footerText } from './present-script.js';

const $ = (id) => document.getElementById(id);

export function createPresenter({ getState, startScenario, runEval, toast }) {
  let on = false;
  let beat = 1; // 1-based
  let busy = false;
  let pendingEnter = null; // {beat} while waiting for the first connection

  const qs = () => new URLSearchParams(globalThis.location ? location.search : '');
  const syncUrl = () => {
    if (!globalThis.history || !history.replaceState) return;
    const q = qs();
    if (on) { q.set('present', '1'); q.set('beat', String(beat)); } else { q.delete('present'); q.delete('beat'); }
    const s = q.toString();
    history.replaceState(null, '', location.pathname + (s ? `?${s}` : '') + location.hash);
  };

  function buildSteps() {
    const ol = $('pbar-steps');
    clear(ol);
    for (const b of BEATS) {
      ol.append(h('li', {},
        h('button', { class: 'pstep', type: 'button', 'data-beat': b.n, onclick: () => goto(b.n) },
          h('span', { class: 'pstep__n', 'aria-hidden': 'true' }, String(b.n)),
          h('span', { class: 'pstep__t' }, b.title))));
    }
  }

  function paintStatic() {
    const b = BEATS[beat - 1];
    document.body.dataset.beat = String(beat);
    for (const btn of $('pbar-steps').querySelectorAll('.pstep')) {
      const active = Number(btn.dataset.beat) === beat;
      if (active) btn.setAttribute('aria-current', 'step'); else btn.removeAttribute('aria-current');
      btn.dataset.done = Number(btn.dataset.beat) < beat ? '1' : '0';
    }
    $('pcap-beat').textContent = `Beat ${beat} of ${BEATS.length}: ${b.title}`;
    $('pcap-say').textContent = b.say;
    $('pcap-look').textContent = b.look;
    $('pbar-prev').disabled = beat <= 1 || busy;
    $('pbar-next').disabled = beat >= BEATS.length || busy;
    for (const id of ['pbar-prev', 'pbar-next']) $(id).setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  /** Called on every render: the live line and the footer follow the snapshot. */
  function paintLive() {
    if (!on) return;
    const st = getState();
    const b = BEATS[beat - 1];
    const text = b.live(st);
    const el = $('pcap-live');
    if (el.textContent !== text) el.textContent = text;
    const foot = footerText(st.snap);
    const fe = $('pfoot-text');
    if (fe.textContent !== foot) fe.textContent = foot;
  }

  async function goto(n, { resume = false } = {}) {
    if (!on || busy) return;
    const target = Math.max(1, Math.min(BEATS.length, Number(n) || 1));
    beat = target;
    syncUrl();
    const err = $('pcap-err');
    err.hidden = true;
    const b = BEATS[beat - 1];
    paintStatic();
    if (b.scenario) {
      const st = getState();
      const sc = st.snap && st.snap.scenario;
      if (resume && sc && sc.running && sc.id === b.scenario) { paintLive(); return; }
      busy = true;
      paintStatic();
      try {
        await startScenario(b.scenario, b.speed);
      } catch (e) {
        err.textContent = `Could not start ${b.scenario}: ${e && e.message ? e.message : 'unknown error'}. Press Next to try again.`;
        err.hidden = false;
        toast(err.textContent);
      } finally {
        busy = false;
        paintStatic();
      }
    } else {
      const st = getState();
      if (!st.evalResult && st.connected) runEval();
    }
    paintLive();
    if (globalThis.scrollTo) globalThis.scrollTo({ top: 0 });
  }

  function enter(startBeat = 1, opts = {}) {
    if (on) return;
    const st = getState();
    if (!st.connected && !opts.force) { pendingEnter = { beat: startBeat }; paintPending(true); return; }
    on = true;
    pendingEnter = null;
    document.body.classList.add('is-present');
    $('present-btn').setAttribute('aria-pressed', 'true');
    for (const id of ['present-bar', 'present-cap', 'present-foot']) $(id).hidden = false;
    buildSteps();
    goto(startBeat, { resume: !!opts.resume });
    const nb = $('pbar-next');
    if (nb && nb.focus && !opts.resume) nb.focus({ preventScroll: true });
  }

  function paintPending(wait) {
    $('present-btn').setAttribute('aria-pressed', wait ? 'true' : 'false');
  }

  function exit() {
    pendingEnter = null;
    if (!on) { paintPending(false); return; }
    on = false;
    document.body.classList.remove('is-present');
    delete document.body.dataset.beat;
    $('present-btn').setAttribute('aria-pressed', 'false');
    for (const id of ['present-bar', 'present-cap', 'present-foot']) $(id).hidden = true;
    syncUrl();
    const btn = $('present-btn');
    if (btn && btn.focus) btn.focus({ preventScroll: true });
  }

  return {
    isPresenting: () => on,
    toggle: () => (on || pendingEnter ? exit() : enter(1)),
    enter, exit,
    next: () => goto(beat + 1),
    prev: () => goto(beat - 1),
    goto: (n) => goto(n),
    beat: () => beat,
    /** render hook: starts a deferred enter once the server is reachable, then refreshes the live line */
    update() {
      if (pendingEnter && getState().connected) {
        const p = pendingEnter;
        pendingEnter = null;
        enter(p.beat, { resume: true });
      }
      paintLive();
    },
    /** read ?present=1 and ?beat=N on page load */
    fromUrl() {
      const q = qs();
      if (q.get('present') === '1') enter(Math.max(1, Math.min(BEATS.length, Number(q.get('beat')) || 1)), { resume: true });
    },
  };
}
