// theme.js: dark is the default. ?theme=light (or ?theme=dark) overrides and persists,
// otherwise uses saved preference. Loaded in <head> so the right theme paints on frame 1.
(function () {
  var KEY = 'ujaga.theme';
  var root = document.documentElement;

  function readInitial() {
    var q = new URLSearchParams(location.search).get('theme');
    if (q === 'light' || q === 'dark') {
      try { localStorage.setItem(KEY, q); } catch (_) { /* ignore */ }
      return q;
    }
    try {
      var saved = localStorage.getItem(KEY);
      if (saved === 'light' || saved === 'dark') return saved;
    } catch (_) { /* ignore */ }
    return 'dark';
  }

  function syncButtons(mode) {
    var btns = document.querySelectorAll('[data-theme-toggle]');
    for (var i = 0; i < btns.length; i++) {
      var btn = btns[i];
      var next = mode === 'light' ? 'dark' : 'light';
      btn.setAttribute('aria-pressed', mode === 'light' ? 'true' : 'false');
      btn.setAttribute('title', 'Switch to ' + next + ' theme (hotkey: T)');
      var lbl = btn.querySelector('[data-theme-label]');
      if (lbl) lbl.textContent = mode === 'light' ? 'Dark' : 'Light';
    }
  }

  function apply(mode, persist) {
    var isLight = mode === 'light';
    if (isLight) root.setAttribute('data-theme', 'light');
    else root.removeAttribute('data-theme');
    var cs = document.querySelector('meta[name="color-scheme"]');
    if (cs) cs.setAttribute('content', isLight ? 'light' : 'dark');
    var tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.setAttribute('content', isLight ? '#F3F4F6' : '#030303');
    if (persist) {
      try { localStorage.setItem(KEY, isLight ? 'light' : 'dark'); } catch (_) { /* ignore */ }
    }
    syncButtons(isLight ? 'light' : 'dark');
  }

  function current() {
    return root.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
  }

  function toggle() {
    apply(current() === 'light' ? 'dark' : 'light', true);
  }

  window.ujagaTheme = { get: current, set: function (m) { apply(m, true); }, toggle: toggle };
  apply(readInitial(), false);

  document.addEventListener('DOMContentLoaded', function () {
    syncButtons(current());
    document.addEventListener('click', function (ev) {
      if (ev.target && ev.target.closest && ev.target.closest('[data-theme-toggle]')) toggle();
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.key !== 't' && ev.key !== 'T') return;
      var el = document.activeElement;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)) return;
      toggle();
    });
  });
})();
