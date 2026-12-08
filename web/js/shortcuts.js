// shortcuts.js: keyboard shortcuts for the operator console and presenter mode.
// resolveShortcut() is pure (no DOM), so node can test it. installShortcuts() is the thin DOM wrapper.
//
//   C confirm   A approve diversion   D dispatch marshals   X clear
//   Esc dismiss as false alarm (console, asks for a second press)   P presenter mode
//   presenter: Space or ArrowRight next beat, ArrowLeft back, 1 to 6 jump, Esc exit
//
// Rule that matters most: nothing fires while the person is typing in an input, textarea, select or
// editable element, and nothing fires with Ctrl, Alt or Meta held (Ctrl+C is copy, not Confirm).

export const ACTION_KEYS = Object.freeze({
  c: 'confirm',
  a: 'approve_diversion',
  d: 'dispatch_marshals',
  x: 'clear',
});

export const KEY_FOR_ACTION = Object.freeze(Object.fromEntries(Object.entries(ACTION_KEYS).map(([k, v]) => [v, k.toUpperCase()])));

const TYPING_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);
const TYPING_ROLES = new Set(['textbox', 'searchbox', 'combobox', 'spinbutton', 'listbox']);

/** True when a key press on this element is text entry or a native control that owns the keyboard. */
export function isTypingTarget(t) {
  if (!t) return false;
  const tag = String(t.tagName || '').toUpperCase();
  if (TYPING_TAGS.has(tag)) return true;
  if (t.isContentEditable === true) return true;
  const attr = (name) => (typeof t.getAttribute === 'function' ? t.getAttribute(name) : t[name]);
  const ce = attr('contenteditable');
  if (ce === '' || ce === 'true' || ce === 'plaintext-only') return true;
  const role = attr('role');
  return typeof role === 'string' && TYPING_ROLES.has(role.toLowerCase());
}

/**
 * Map a keydown-like event to a shortcut, or null.
 * ev: {key, ctrlKey, altKey, metaKey, repeat, isComposing, defaultPrevented, target}
 * ctx: {presenting: boolean}
 * Returns {kind: 'action', action} | {kind: 'dismiss'} | {kind: 'present-toggle'} | {kind: 'present-next'}
 *   | {kind: 'present-prev'} | {kind: 'present-exit'} | {kind: 'present-goto', beat} | null
 */
export function resolveShortcut(ev, ctx = {}) {
  if (!ev || ev.defaultPrevented) return null;
  if (ev.ctrlKey || ev.altKey || ev.metaKey) return null;
  if (ev.repeat || ev.isComposing) return null;
  if (isTypingTarget(ev.target)) return null;
  const raw = String(ev.key == null ? '' : ev.key);
  const key = raw.length === 1 ? raw.toLowerCase() : raw;
  if (ctx.presenting) {
    if (key === ' ' || key === 'Spacebar' || key === 'ArrowRight') return { kind: 'present-next' };
    if (key === 'ArrowLeft') return { kind: 'present-prev' };
    if (key === 'Escape') return { kind: 'present-exit' };
    if (/^[1-9]$/.test(key)) return { kind: 'present-goto', beat: Number(key) };
  }
  if (key === 'p') return { kind: 'present-toggle' };
  if (key === 'Escape') return { kind: 'dismiss' };
  if (Object.prototype.hasOwnProperty.call(ACTION_KEYS, key)) return { kind: 'action', action: ACTION_KEYS[key] };
  return null;
}

/** Listen on `target` (default document). onShortcut(shortcut, event) runs only for resolved shortcuts. */
export function installShortcuts({ target = globalThis.document, getCtx = () => ({}), onShortcut }) {
  const handler = (ev) => {
    const r = resolveShortcut(ev, getCtx());
    if (!r) return;
    // Space scrolls the page and activates a focused button: in presenter mode it only advances the beat
    if (r.kind.startsWith('present-') && r.kind !== 'present-toggle') ev.preventDefault();
    onShortcut(r, ev);
  };
  target.addEventListener('keydown', handler);
  return () => target.removeEventListener('keydown', handler);
}
