// theme.js: dark is the default. ?theme=light switches to the light fallback for bright projectors.
// Loaded as a plain script in <head> so the right theme paints on the first frame.
(function () {
  var theme = new URLSearchParams(location.search).get('theme');
  if (theme !== 'light') return;
  document.documentElement.setAttribute('data-theme', 'light');
  var meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute('content', 'light');
})();
