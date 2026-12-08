#!/usr/bin/env node
// Tests for js/shortcuts.js. Pure node, no DOM, no server.  node web/dev/shortcuts.test.mjs
// check.mjs imports this file and reads `failures`.

import { pathToFileURL } from 'node:url';
import { resolveShortcut, isTypingTarget, ACTION_KEYS } from '../js/shortcuts.js';

export let failures = 0;
const ok = (cond, msg) => { console.log(`${cond ? 'PASS' : 'FAIL'}  shortcuts: ${msg}`); if (!cond) failures++; };

const el = (tagName, extra = {}) => ({ tagName, ...extra });
const key = (k, target = el('BODY'), more = {}) => ({ key: k, target, ...more });

// ---- the rule: nothing fires while typing in an input, textarea or select
const typing = {
  'text input': el('INPUT', { type: 'text' }),
  'number input': el('INPUT', { type: 'number' }),
  'radio input': el('INPUT', { type: 'radio' }),
  'file input': el('INPUT', { type: 'file' }),
  'lowercase tag name': el('input'),
  textarea: el('TEXTAREA'),
  select: el('SELECT'),
  'contenteditable element': el('DIV', { isContentEditable: true }),
  'contenteditable attribute': el('DIV', { getAttribute: (n) => (n === 'contenteditable' ? 'true' : null) }),
  'role=textbox': el('DIV', { getAttribute: (n) => (n === 'role' ? 'textbox' : null) }),
};
const everyKey = ['c', 'a', 'd', 'x', 'C', 'A', 'D', 'X', 'p', 'P', 'Escape', ' ', 'ArrowRight', 'ArrowLeft', '1', '6'];
for (const [name, target] of Object.entries(typing)) {
  ok(isTypingTarget(target), `${name} counts as a typing target`);
  for (const presenting of [false, true]) {
    const fired = everyKey.filter((k) => resolveShortcut(key(k, target), { presenting }) !== null);
    ok(fired.length === 0, `no shortcut fires in a ${name}${presenting ? ' while presenting' : ''}${fired.length ? ` (fired: ${fired.join(' ')})` : ''}`);
  }
}

// ---- outside a field the shortcuts work
const body = el('BODY');
ok(['c', 'a', 'd', 'x'].every((k) => resolveShortcut(key(k), {}).kind === 'action'), 'C, A, D, X map to actions');
ok(JSON.stringify(Object.values(ACTION_KEYS)) === JSON.stringify(['confirm', 'approve_diversion', 'dispatch_marshals', 'clear']), 'the four actions are confirm, approve_diversion, dispatch_marshals, clear, in order');
ok(resolveShortcut(key('c'), {}).action === 'confirm' && resolveShortcut(key('a'), {}).action === 'approve_diversion'
  && resolveShortcut(key('d'), {}).action === 'dispatch_marshals' && resolveShortcut(key('x'), {}).action === 'clear', 'each key gives its own action');
ok(resolveShortcut(key('C'), {}).action === 'confirm', 'capital letters (Caps Lock or Shift) work too');
ok(resolveShortcut(key('Escape'), {}).kind === 'dismiss', 'Esc is dismiss in the console');
ok(resolveShortcut(key('p'), {}).kind === 'present-toggle' && resolveShortcut(key('P'), { presenting: true }).kind === 'present-toggle', 'P toggles presenter mode, in and out');
ok(resolveShortcut(key('q'), {}) === null && resolveShortcut(key('Enter'), {}) === null && resolveShortcut(key('Tab'), {}) === null, 'other keys do nothing');
ok(resolveShortcut(key('Space'), {}) === null && resolveShortcut(key(' '), {}) === null, 'Space does nothing in the console (it scrolls and presses buttons)');
ok(resolveShortcut(key('c', el('BUTTON')), {}).kind === 'action', 'a focused button does not block the shortcuts');
ok(resolveShortcut(key('c', el('A')), {}).kind === 'action', 'a focused link does not block the shortcuts');
ok(resolveShortcut({ key: 'c' }, {}).kind === 'action', 'an event with no target still resolves');

// ---- never with modifiers, repeats or composition
for (const mod of ['ctrlKey', 'altKey', 'metaKey']) {
  ok(['c', 'a', 'd', 'x', 'p', 'Escape'].every((k) => resolveShortcut(key(k, body, { [mod]: true }), {}) === null), `${mod} held: nothing fires (Ctrl+C is copy)`);
}
ok(resolveShortcut(key('c', body, { repeat: true }), {}) === null, 'a held-down key (repeat) fires nothing');
ok(resolveShortcut(key('c', body, { isComposing: true }), {}) === null, 'IME composition fires nothing');
ok(resolveShortcut(key('c', body, { defaultPrevented: true }), {}) === null, 'an event something else already handled fires nothing');
ok(resolveShortcut(key('c', body, { shiftKey: true }), {}).kind === 'action', 'Shift alone does not block a letter');

// ---- presenter mode
const P = { presenting: true };
ok(resolveShortcut(key(' '), P).kind === 'present-next' && resolveShortcut(key('ArrowRight'), P).kind === 'present-next', 'Space and ArrowRight go to the next beat');
ok(resolveShortcut(key('ArrowLeft'), P).kind === 'present-prev', 'ArrowLeft goes back');
ok(resolveShortcut(key('Escape'), P).kind === 'present-exit', 'Esc exits presenter mode (it does not dismiss an incident)');
ok(resolveShortcut(key('3'), P).kind === 'present-goto' && resolveShortcut(key('3'), P).beat === 3, 'a digit jumps to that beat');
ok(resolveShortcut(key('3'), {}) === null && resolveShortcut(key('ArrowRight'), {}) === null, 'beat keys do nothing outside presenter mode');
ok(resolveShortcut(key('c'), P).kind === 'action', 'the action keys still work in presenter mode');
ok(resolveShortcut(key(' ', body, { ctrlKey: true }), P) === null, 'Ctrl+Space does not advance a beat');

console.log(failures ? `\n${failures} shortcut check(s) FAILED` : '\nshortcuts: all checks passed');
if (import.meta.url === `file://${process.argv[1]}`) process.exit(failures ? 1 : 0);
