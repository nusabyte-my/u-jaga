/* U-Jaga! virtual beacon (docs/LED_ALERT_WORKFLOW.md).
 * Polls /api/beacon, draws the colour and pattern full screen, and FAILS SAFE: with no valid command inside
 * ttl_ms it shows NO LINK (white and violet, slow alternate). It never keeps showing green when the server is gone.
 * Server text is only ever written with textContent. No network assets. Visual aid, not a safety device. */
(function (root) {
  'use strict';

  var POLL_MS = 500;
  var FETCH_TIMEOUT_MS = 800;
  var DEFAULT_TTL_MS = 3000;
  var TTL_MIN_MS = 1000;
  var TTL_MAX_MS = 10000;      // a server cannot make the page trust a command for longer than this
  var MAX_TEXT = 80;
  var OFF = [3, 3, 3];
  var RED = [255, 0, 0];
  var AMBER = [255, 170, 0];
  var WHITE = [255, 255, 255];
  var VIOLET = [120, 0, 200];
  var STRIPES = 12;

  var PATTERN_WORD = {
    steady: 'STEADY',
    pulse_slow: 'PULSING SLOWLY',
    blink_double: 'DOUBLE BLINK',
    flash_fast: 'FLASHING FAST',
    alternate: 'ALTERNATING',
    chase: 'MOVING LIGHT',
    blink3_then_steady: 'BLINKS, THEN STEADY'
  };
  var FLASHING = { pulse_slow: 1, blink_double: 1, flash_fast: 1, alternate: 1, chase: 1, blink3_then_steady: 1 };
  var BUZZERS = { off: 1, beep_short: 1, beep_every_10s: 1, beep_every_2s: 1 };
  var STATE_WORD = {
    NORMAL: 'NORMAL', WATCH: 'WATCHING', UNVERIFIED: 'NEEDS CONFIRMATION', UNSTABLE: 'UNSTABLE',
    FEED_LOST: 'FEED LOST', INCIDENT: 'INCIDENT', RESPONSE: 'RESPONDING', CLEARED: 'CLEARED'
  };
  var NO_LINK = { state: 'NO_LINK', pattern: 'alternate', color: WHITE, buzzer: 'off', escalated: false, brightness: 150,
                  text: 'Cannot reach the server. Do not assume all clear.' };

  // ------------------------------------------------------------------ pure helpers
  function isInt(v) { return typeof v === 'number' && isFinite(v) && Math.floor(v) === v; }

  /** Returns a normalised command, or null if it is not a valid beacon command. */
  function validate(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) { return null; }
    if (!isInt(raw.seq) || typeof raw.state !== 'string' || raw.state.length > 40) { return null; }
    if (typeof raw.pattern !== 'string' || !Object.prototype.hasOwnProperty.call(PATTERN_WORD, raw.pattern)) { return null; }
    var c = raw.color;
    if (!Array.isArray(c) || c.length !== 3) { return null; }
    for (var i = 0; i < 3; i++) { if (!isInt(c[i]) || c[i] < 0 || c[i] > 255) { return null; } }
    if (!isInt(raw.brightness) || raw.brightness < 1 || raw.brightness > 255) { return null; }
    if (typeof raw.buzzer !== 'string' || !Object.prototype.hasOwnProperty.call(BUZZERS, raw.buzzer)) { return null; }
    if (typeof raw.server_time !== 'number' || !isFinite(raw.server_time)) { return null; }
    var ttl = (isInt(raw.ttl_ms) && raw.ttl_ms > 0) ? raw.ttl_ms : DEFAULT_TTL_MS;
    ttl = Math.min(TTL_MAX_MS, Math.max(TTL_MIN_MS, ttl));
    return {
      seq: raw.seq, state: raw.state, pattern: raw.pattern, color: [c[0], c[1], c[2]], brightness: raw.brightness,
      buzzer: raw.buzzer, escalated: raw.escalated === true, test: raw.test === true,
      text: typeof raw.text === 'string' ? raw.text.slice(0, MAX_TEXT) : '',
      severity: typeof raw.severity === 'string' ? raw.severity.slice(0, 12) : '',
      server_time: raw.server_time, ttl_ms: ttl
    };
  }

  function scale(rgb, level) {
    return [Math.round(rgb[0] * level), Math.round(rgb[1] * level), Math.round(rgb[2] * level)];
  }

  /** Colour for a pattern at t ms after the pattern started. Returns {rgb, stripe} (stripe >= 0 only for chase). */
  function paint(cmd, t, calm) {
    var level = Math.max(0.2, cmd.brightness / 255);
    var base = scale(cmd.color, level);
    var p = cmd.pattern;
    if (calm && FLASHING[p]) {                       // steady colour, the pattern word carries the information
      return { rgb: cmd.state === 'NO_LINK' ? scale(VIOLET, level) : base, stripe: -1 };
    }
    switch (p) {
      case 'pulse_slow':
        return { rgb: scale(cmd.color, level * (0.15 + 0.85 * (Math.sin(2 * Math.PI * t / 1000 - Math.PI / 2) + 1) / 2)), stripe: -1 };
      case 'blink_double': {
        var m = t % 1000;
        return { rgb: (m < 120 || (m >= 240 && m < 360)) ? base : OFF, stripe: -1 };
      }
      case 'flash_fast':
        return { rgb: (Math.floor(t / 250) % 2 === 0) ? base : OFF, stripe: -1 };   // 250 ms half-cycle = 2 flashes/s, under the 3/s photosensitivity limit
      case 'alternate':
        if (cmd.state === 'NO_LINK') {               // 0.5 Hz: one second white, one second violet
          return { rgb: scale(Math.floor(t / 1000) % 2 === 0 ? WHITE : VIOLET, level), stripe: -1 };
        }
        return { rgb: scale(Math.floor(t / 250) % 2 === 0 ? RED : AMBER, level), stripe: -1 };
      case 'chase':
        return { rgb: base, stripe: Math.floor(t / 80) % STRIPES };
      case 'blink3_then_steady':
        if (t < 1200) { return { rgb: (Math.floor(t / 200) % 2 === 0) ? cmd.color : OFF, stripe: -1 }; }
        return { rgb: base, stripe: -1 };
      default:
        return { rgb: base, stripe: -1 };
    }
  }

  function css(rgb) { return 'rgb(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ')'; }

  function stripes(rgb, idx) {
    var dim = scale(rgb, 0.12);
    var w = 100 / STRIPES;
    var parts = [];
    for (var i = 0; i < STRIPES; i++) {
      parts.push(css(i === idx ? rgb : dim) + ' ' + (i * w).toFixed(3) + '% ' + ((i + 1) * w).toFixed(3) + '%');
    }
    return 'linear-gradient(90deg,' + parts.join(',') + ')';
  }

  function wordFor(cmd) {
    if (cmd.state === 'NO_LINK') { return 'NO LINK'; }
    var w = Object.prototype.hasOwnProperty.call(STATE_WORD, cmd.state)
      ? STATE_WORD[cmd.state] : cmd.state.toUpperCase().replace(/[^A-Z0-9 _-]/g, '').slice(0, 24);
    if (cmd.state === 'INCIDENT' && cmd.escalated) { w = 'INCIDENT: ACT NOW'; }
    if (cmd.test) { w += ' (TEST)'; }
    return w;
  }

  // ------------------------------------------------------------------ the page
  function init(env) {
    var doc = env.document;
    var now = env.now;
    var el = function (id) { return doc.getElementById(id); };
    var field = el('field'), wordEl = el('word'), patternEl = el('pattern'), textEl = el('text'), metaEl = el('meta');
    var fsBtn = el('fs'), sndBtn = el('snd'), calmBtn = el('calm');

    var last = null;              // last valid command
    var lastOk = -Infinity;       // local monotonic time it was accepted
    var lastServerTime = null;
    var patternStart = 0;
    var inflight = false;
    var reducedPref = false;
    var calmOn = false;
    var soundOn = false;
    var audio = null;
    var oneShot = false;
    var lastBeep = -Infinity;
    var shown = {};

    function mq() {
      try { return env.matchMedia ? env.matchMedia('(prefers-reduced-motion: reduce)') : null; } catch (e) { return null; }
    }
    var mql = mq();
    if (mql) {
      reducedPref = !!mql.matches;
      calmOn = reducedPref;
      if (mql.addEventListener) {
        mql.addEventListener('change', function (e) { reducedPref = !!e.matches; calmOn = reducedPref; syncControls(); });
      }
    }

    function view(t) {
      var alive = last !== null && (t - lastOk) <= last.ttl_ms;
      if (alive) { return { linked: true, cmd: last, start: patternStart }; }
      return { linked: false, cmd: NO_LINK, start: 0 };
    }

    function setText(key, node, value) {
      if (shown[key] !== value) { shown[key] = value; node.textContent = value; }
    }

    function render(t) {
      var v = view(t);
      var cmd = v.cmd;
      var p = paint(cmd, v.linked ? t - v.start : t, calmOn);
      field.style.backgroundColor = css(p.rgb);
      field.style.backgroundImage = p.stripe >= 0 ? stripes(p.rgb, p.stripe) : 'none';
      if (shown.link !== v.linked) { shown.link = v.linked; field.setAttribute('data-link', v.linked ? 'up' : 'down'); }
      var st = v.linked ? cmd.state : 'NO_LINK';
      if (shown.state !== st) { shown.state = st; field.setAttribute('data-state', st); }
      setText('word', wordEl, wordFor(cmd));
      setText('text', textEl, v.linked ? cmd.text : NO_LINK.text);
      setText('pattern', patternEl, PATTERN_WORD[cmd.pattern]);
      var age = v.linked ? Math.max(0, (t - lastOk) / 1000) : null;
      setText('meta', metaEl, v.linked
        ? 'seq ' + cmd.seq + ' | updated ' + age.toFixed(1) + ' s ago'
        : (last === null ? 'No command received yet' : 'Last command is older than ' + (last.ttl_ms / 1000) + ' s'));
      return v;
    }

    function accept(raw, t) {
      var cmd = validate(raw);
      if (cmd === null) { return false; }
      // A cached or replayed response repeats server_time. It proves nothing about the server being alive.
      if (lastServerTime !== null && cmd.server_time === lastServerTime) { return false; }
      var changed = last === null || cmd.seq !== last.seq || cmd.pattern !== last.pattern;
      lastServerTime = cmd.server_time;
      if (changed) { patternStart = t; }
      if (last === null || cmd.seq !== last.seq) { oneShot = cmd.buzzer === 'beep_short'; }
      last = cmd;
      lastOk = t;
      return true;
    }

    var pollId = 0;
    function poll() {
      if (inflight) { return; }
      inflight = true;
      var myId = ++pollId;
      var ctl = env.AbortController ? new env.AbortController() : null;
      var timer = env.setTimeout(function () {
        if (myId === pollId) { pollId++; inflight = false; }   // late answers from this request are ignored
        if (ctl) { ctl.abort(); }
      }, FETCH_TIMEOUT_MS);
      var finish = function () { env.clearTimeout(timer); if (myId === pollId) { inflight = false; } };
      var opts = { cache: 'no-store', credentials: 'omit' };
      if (ctl) { opts.signal = ctl.signal; }
      var p;
      try { p = env.fetch('/api/beacon', opts); } catch (e) { finish(); return; }
      p.then(function (r) { if (!r || !r.ok) { throw new Error('http'); } return r.json(); })
        .then(function (j) { if (myId === pollId) { accept(j, now()); } finish(); }, function () { finish(); });
    }

    // ---- controls
    function syncControls() {
      if (calmBtn) {
        calmBtn.setAttribute('aria-pressed', calmOn ? 'true' : 'false');
        calmBtn.textContent = calmOn ? 'Flashing: off' : 'Flashing: on';
      }
      if (sndBtn && sndBtn.getAttribute('data-state') !== 'loading' && sndBtn.getAttribute('data-state') !== 'error') {
        sndBtn.setAttribute('aria-pressed', soundOn ? 'true' : 'false');
        sndBtn.textContent = soundOn ? 'Sound: on' : 'Sound: off';
      }
      doc.body.setAttribute('data-calm', calmOn ? 'true' : 'false');
    }

    function audioCtor() { return env.AudioContext || env.webkitAudioContext || null; }

    function beep(ms, freq) {
      if (!audio) { return; }
      try {
        var o = audio.createOscillator(), g = audio.createGain(), t0 = audio.currentTime;
        o.type = 'square'; o.frequency.value = freq || 880;
        g.gain.setValueAtTime(0.0001, t0);
        g.gain.exponentialRampToValueAtTime(0.15, t0 + 0.01);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + ms / 1000);
        o.connect(g); g.connect(audio.destination);
        o.start(t0); o.stop(t0 + ms / 1000 + 0.02);
      } catch (e) { /* a failed beep must never break the display */ }
    }

    function soundTick() {
      var t = now();
      var v = view(t);
      if (!soundOn || !v.linked) { oneShot = oneShot && v.linked; return; }
      var b = v.cmd.buzzer;
      if (b === 'beep_short' && oneShot) { oneShot = false; lastBeep = t; beep(150, 880); return; }
      var gap = b === 'beep_every_2s' ? 2000 : (b === 'beep_every_10s' ? 10000 : 0);
      if (gap && t - lastBeep >= gap) { lastBeep = t; beep(b === 'beep_every_2s' ? 120 : 200, b === 'beep_every_2s' ? 1000 : 700); }
    }

    if (sndBtn) {
      var Ctor = audioCtor();
      if (!Ctor) { sndBtn.disabled = true; sndBtn.setAttribute('title', 'Sound is not supported in this browser'); }
      sndBtn.addEventListener('click', function () {
        if (soundOn) { soundOn = false; sndBtn.removeAttribute('data-state'); syncControls(); return; }
        var C = audioCtor();
        if (!C) { return; }
        sndBtn.setAttribute('data-state', 'loading');
        sndBtn.setAttribute('aria-busy', 'true');
        sndBtn.textContent = 'Starting sound';
        try {
          audio = audio || new C();
          Promise.resolve(audio.resume()).then(function () {
            soundOn = true; sndBtn.removeAttribute('data-state'); sndBtn.removeAttribute('aria-busy'); syncControls();
            beep(120, 660);        // confirms the sound path; the only beep that is not driven by a command
          }, function () {
            sndBtn.setAttribute('data-state', 'error'); sndBtn.removeAttribute('aria-busy');
            sndBtn.textContent = 'Sound unavailable';
          });
        } catch (e) {
          sndBtn.setAttribute('data-state', 'error'); sndBtn.removeAttribute('aria-busy');
          sndBtn.textContent = 'Sound unavailable';
        }
      });
    }
    if (calmBtn) {
      calmBtn.addEventListener('click', function () { calmOn = !calmOn; syncControls(); });
    }
    if (fsBtn) {
      var canFs = !!(doc.documentElement && doc.documentElement.requestFullscreen);
      var syncFs = function () { fsBtn.hidden = !canFs || !!doc.fullscreenElement; };
      syncFs();
      fsBtn.addEventListener('click', function () {
        try {
          var r = doc.documentElement.requestFullscreen();
          if (r && r.catch) { r.catch(function () { fsBtn.setAttribute('data-state', 'error'); }); }
        } catch (e) { fsBtn.setAttribute('data-state', 'error'); }
      });
      doc.addEventListener('fullscreenchange', syncFs);
    }
    syncControls();

    // ---- wake lock (best effort; the page still works without it)
    var lock = null;
    function wake() {
      var nav = env.navigator;
      if (!nav || !nav.wakeLock || !nav.wakeLock.request) { return; }
      try {
        nav.wakeLock.request('screen').then(function (l) { lock = l; l.addEventListener('release', function () { lock = null; }); },
                                            function () { lock = null; });
      } catch (e) { lock = null; }
    }
    wake();
    doc.addEventListener('visibilitychange', function () { if (doc.visibilityState === 'visible' && !lock) { wake(); } });

    // ---- loops
    function frame() { render(now()); env.requestAnimationFrame(frame); }
    env.setInterval(poll, POLL_MS);
    env.setInterval(soundTick, 250);
    poll();
    render(now());
    env.requestAnimationFrame(frame);

    return { view: view, render: render, poll: poll, accept: accept, soundTick: soundTick };
  }

  var api = { init: init, validate: validate, paint: paint, wordFor: wordFor, POLL_MS: POLL_MS,
              FETCH_TIMEOUT_MS: FETCH_TIMEOUT_MS, TTL_MAX_MS: TTL_MAX_MS };
  root.UJagaBeacon = api;

  if (root.document && root.document.getElementById && !root.__UJAGA_BEACON_NO_AUTOSTART) {
    var go = function () {
      root.UJagaBeacon.instance = init({
        document: root.document, now: function () { return root.performance.now(); }, fetch: root.fetch.bind(root),
        AbortController: root.AbortController, setTimeout: root.setTimeout.bind(root),
        clearTimeout: root.clearTimeout.bind(root), setInterval: root.setInterval.bind(root),
        requestAnimationFrame: root.requestAnimationFrame.bind(root), matchMedia: root.matchMedia ? root.matchMedia.bind(root) : null,
        navigator: root.navigator, AudioContext: root.AudioContext, webkitAudioContext: root.webkitAudioContext
      });
    };
    if (root.document.readyState === 'loading') { root.document.addEventListener('DOMContentLoaded', go); } else { go(); }
  }
})(typeof window !== 'undefined' ? window : globalThis);
