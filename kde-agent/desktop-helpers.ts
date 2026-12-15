/**
 * Helper library for desktop_script (WP4 "Speed"). Plain JavaScript, kept as a string so the
 * prelude can carry it in its one line (buildPrelude in desktop-script.ts).
 *
 * It runs inside the prelude, after the guard lines, so every input the helpers send goes
 * through the window allow-list and the takeover gate, as the script's own calls do. Reads
 * are free. Each helper waits and retries inside itself: a script calls one helper where it
 * used to write 5 to 20 steps. Matching is by text (accessibility names, window titles), and
 * screenshots are files: an image reaches the model only when the run sends it (shot, show, or a
 * screenshot the script takes itself). The run's send list is set in desktop-script.ts (guardLines).
 *
 * Rules for this source: full-line comments only (no trailing // comments: the prelude joins
 * the lines), no backslashes and no backticks (it is a String.raw template), no dollar-brace.
 */

export const HELPERS_SOURCE = String.raw`
// Helpers for desktop_script. Each one takes window handles (desktop.window / waitWindow) and
// reads the accessibility tree again before it acts, so no element handle goes stale in between.
const norm = (s) => String(s === undefined || s === null ? '' : s).toLowerCase();
const hasState = (node, s) => Array.isArray(node.states) && node.states.indexOf(s) >= 0;
const isRegExp = (m) => Object.prototype.toString.call(m) === '[object RegExp]';
const describeMatch = (m) => (isRegExp(m) ? String(m) : typeof m === 'function' ? 'a function' : JSON.stringify(String(m)));
const pollFor = async (fn, timeout) => {
  const end = Date.now() + timeout;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() >= end) return null;
    await sleep(200);
  }
};
const STALE = /snapshot|coordinate mapping|cached/;
const FIELD_ROLES = ['entry', 'text box', 'text', 'combo box', 'spin button', 'password text'];
// A title with each run of spaces as one space (no trim). A title match compares both sides this way.
const squeeze = (s) => { let t = String(s === undefined || s === null ? '' : s); while (t.indexOf('  ') >= 0) t = t.split('  ').join(' '); return t; };
const titleKey = (s) => squeeze(s).toLowerCase();
const winTest = (m) => {
  if (!m) throw new Error('needs a window title, app id, RegExp or function');
  if (typeof m === 'function') return (w) => Boolean(m(w));
  if (isRegExp(m)) return (w) => { m.lastIndex = 0; return m.test(String(w.title || '')) || m.test(String(w.app_id || '')); };
  const q = titleKey(m);
  return (w) => [w.title, w.app_id, w.wm_class].some((v) => titleKey(v).indexOf(q) >= 0);
};
// The node named name: exact first, then ignoring case, then (for names of 4+ characters only)
// a substring. A short name such as OK must not match Book. A visible node wins over a hidden one.
const pickNode = (nodes, name, role) => {
  const want = String(name);
  const low = norm(want);
  const roleOk = (n) => !role || norm(n.role).indexOf(norm(role)) >= 0;
  const named = (test) => nodes.filter((n) => roleOk(n) && test(String(n.name || '')));
  let pool = named((s) => s === want);
  if (!pool.length) pool = named((s) => norm(s) === low);
  if (!pool.length && low.length >= 4) pool = named((s) => norm(s).indexOf(low) >= 0);
  if (!pool.length) return null;
  const shown = pool.filter((n) => hasState(n, 'showing') || hasState(n, 'visible'));
  return (shown.length ? shown : pool)[0];
};
const textOf = (n) => {
  const t = n.text;
  if (typeof t === 'string') return t;
  if (t && typeof t === 'object') return String(t.content !== undefined ? t.content : t.text !== undefined ? t.text : '');
  if (n.value !== undefined && n.value !== null) return String(n.value);
  return null;
};
// Window scope. A window handle's tree is the tree of the whole application: every window of the app is
// in it. A helper reads only this window. Its top node is the frame, dialog, window, alert or file chooser
// named as the window's title (spaces collapsed), and the node's descendants come with it. Top-level menus
// and popups (role menu, or no name) stay in scope too. Without such a node, every node stays, except the
// subtrees of top-level frames named as another open window of the same app.
const TOP_ROLE = /frame|dialog|window|alert|file chooser/;
const MENU_ROLE = /^(popup )?menu$/;
const DIALOG_TOP = /dialog|alert|file chooser/;
const collapseTitle = (s) => String(s === undefined || s === null ? '' : s).trim().split(' ').filter((p) => p !== '').join(' ');
const emptyName = (n) => collapseTitle(n.name) === '';
const isStarter = (n) => TOP_ROLE.test(norm(n.role)) || MENU_ROLE.test(norm(n.role));
// The parent position of each node, from parent_index or else from depth (-1 for a root). A flat list has
// neither: then a frame or a menu starts a group, and the nodes after it belong to that group.
const parentsOf = (nodes) => {
  const linked = nodes.some((n) => typeof n.parent_index === 'number' || typeof n.depth === 'number');
  if (!linked) {
    let last = -1;
    const flat = nodes.map((n, i) => {
      if (isStarter(n)) { last = i; return -1; }
      return last;
    });
    return { linked: false, par: flat };
  }
  const at = new Map();
  nodes.forEach((n, i) => at.set(n.index === undefined ? i : n.index, i));
  const lastAt = [];
  const par = nodes.map((n, i) => {
    let p = -1;
    if (typeof n.parent_index === 'number') p = at.has(n.parent_index) ? at.get(n.parent_index) : -1;
    else if (typeof n.depth === 'number' && n.depth > 0 && lastAt[n.depth - 1] !== undefined) p = lastAt[n.depth - 1];
    if (typeof n.depth === 'number') lastAt[n.depth] = i;
    return p;
  });
  return { linked: true, par: par };
};
// The top node of the window: a node of TOP_ROLE named as the title. Of several, the largest. A node under
// a tenth of the window's area is a stray copy (a 100 x 30 dialog), so it is not a candidate.
const pickTop = (nodes, title, wb) => {
  const want = collapseTitle(title);
  if (!want) return -1;
  const area = wb && wb.width > 0 && wb.height > 0 ? wb.width * wb.height : 0;
  let best = -1;
  let bestArea = -1;
  nodes.forEach((n, i) => {
    if (!TOP_ROLE.test(norm(n.role)) || collapseTitle(n.name) !== want) return;
    const b = n.bounds;
    const a = b ? b.width * b.height : 0;
    if (area > 0 && b && a < area / 10) return;
    if (a > bestArea) {
      best = i;
      bestArea = a;
    }
  });
  return best;
};
// keep[i]: node i belongs to the window. top: the position of the window's top node, or -1. list: the open
// windows, or null (the first pass reads none). Without a top node, the subtrees of top-level frames named
// as another open window of the same app are dropped.
const scopeCut = (nodes, win, list) => {
  const shape = parentsOf(nodes);
  const par = shape.par;
  const isTop = (i) => par[i] < 0 || norm(nodes[par[i]].role) === 'application';
  const frames = nodes.some((n, i) => isTop(i) && TOP_ROLE.test(norm(n.role)));
  const keep = [];
  let top = pickTop(nodes, win.title, win.bounds);
  const live = list ? list.find((w) => w.window_id === win.window_id) : null;
  if (top < 0 && live && collapseTitle(live.title) !== collapseTitle(win.title)) top = pickTop(nodes, live.title, win.bounds);
  if (top >= 0) {
    nodes.forEach((n, i) => {
      const role = norm(n.role);
      const extra = isTop(i) && role !== 'application' && (role.indexOf('menu') >= 0 || emptyName(n)) && (shape.linked || isStarter(n));
      keep[i] = i === top || extra || (par[i] >= 0 && keep[par[i]] === true);
    });
    return { top: top, keep: keep, frames: frames };
  }
  const own = collapseTitle(win.title);
  const others = [];
  for (const w of list || []) {
    const t = collapseTitle(w.title);
    if (w.window_id !== win.window_id && (w.app_id || '') === (win.app_id || '') && t && t !== own && others.indexOf(t) < 0) others.push(t);
  }
  const drop = [];
  nodes.forEach((n, i) => {
    const named = isTop(i) && TOP_ROLE.test(norm(n.role)) && others.indexOf(collapseTitle(n.name)) >= 0;
    drop[i] = named || (par[i] >= 0 && drop[par[i]] === true);
    keep[i] = !drop[i];
  });
  return { top: -1, keep: keep, frames: frames };
};
// The window's nodes and its top node. The open windows are read once, and only when the tree has top-level
// frames that the window's own title does not pick (the fallback).
const scopeNodes = async (win, nodes) => {
  let cut = scopeCut(nodes, win, null);
  if (cut.top < 0 && cut.frames) {
    let list = null;
    try { list = await d.windows(); } catch (e) { list = null; }
    cut = scopeCut(nodes, win, list);
  }
  return { nodes: nodes.filter((n, i) => cut.keep[i]), top: cut.top >= 0 ? nodes[cut.top] : null };
};
const rawFinder = (win, key) => (win.__gcRaw && win.__gcRaw[key] ? win.__gcRaw[key] : win[key]);
// Every node of the application's tree (one read), as element handles. The raw finder: no scope.
const allNodesOf = (win) => rawFinder(win, 'findAll').call(win, {}, { interactive_only: false });
// The window's nodes (scope false: all the application's nodes), its top node, and every node read (all).
// Each node remembers the lookup that finds it again (__gcFind), for an element that goes stale.
const scopedTree = async (win, opts) => {
  const all = (await allNodesOf(win)) || [];
  const whole = !!opts && opts.scope === false;
  const sc = whole ? { nodes: all, top: null } : await scopeNodes(win, all);
  if (sc.top) sc.nodes.forEach((el) => setOwn(el, '__gcTop', String(sc.top.role)));
  const lookup = whole ? { interactive_only: false, scope: false } : { interactive_only: false };
  return { all: all, nodes: tracked(win, {}, lookup, sc.nodes), top: sc.top };
};
const treeOf = async (win, opts) => (await scopedTree(win, opts)).nodes;
// The names an error shows: up to 25 distinct names of the nodes that pass keep, in tree order.
const NAME_LIST = 25;
const listNames = (nodes, keep) => {
  const seen = [];
  for (const n of nodes) {
    if (!keep(n)) continue;
    const s = String(n.name === undefined || n.name === null ? '' : n.name).trim();
    if (s && seen.indexOf(s) < 0) seen.push(s);
  }
  if (!seen.length) return '(none)';
  return seen.slice(0, NAME_LIST).map((s) => JSON.stringify(s)).join(', ') + (seen.length > NAME_LIST ? ', ...' : '');
};
// The names of the nodes with the role (any role: the named nodes with actions, else all named ones).
const namesHere = (nodes, role) => {
  if (role) return listNames(nodes, (n) => norm(n.role).indexOf(norm(role)) >= 0);
  const acted = listNames(nodes, (n) => Array.isArray(n.actions) && n.actions.length > 0);
  return acted !== '(none)' ? acted : listNames(nodes, () => true);
};
const isFieldNode = (n) => /entry|text|combo|check|spin/.test(norm(n.role));
const winById = async (id) => (await d.windows()).find((w) => w.window_id === id) || null;
g.windowIds = async () => (await d.windows()).map((w) => w.window_id);

g.waitWindow = async (m, opts) => {
  const o = opts || {};
  const test = winTest(m);
  const timeout = o.timeout === undefined ? 10000 : o.timeout;
  const skip = o.exclude || [];
  const hits = await pollFor(async () => {
    const found = (await d.windows()).filter((w) => test(w) && skip.indexOf(w.window_id) < 0);
    return found.length ? found : null;
  }, timeout);
  if (!hits) throw new Error('no window matches ' + describeMatch(m) + ' after ' + timeout + ' ms; open: ' + (await d.windows()).map((w) => w.title).join(' | '));
  return hits[0];
};

// A modal dialog keeps its window from the focus: while one of the same app holds it, win.focus() is refused. That
// case is named, so the script closes the dialog (or lists it) instead of reading the REPL's refusal.
g.focusAndCheck = async (win, opts) => {
  const tries = (opts && opts.tries) || 3;
  let last = '';
  let f = null;
  for (let i = 0; i < tries; i += 1) {
    try { await win.focus(); } catch (e) { last = String((e && e.message) || e).slice(0, 160); }
    await sleep(150 * (i + 1));
    f = await d.focused();
    if (f && f.window_id === win.window_id) return win;
    last = last || 'focused: ' + (f ? f.title : 'nothing');
  }
  if (f && f.window_id !== win.window_id && sameAppAs(f, win)) {
    throw new Error('focus not on "' + win.title + '": "' + f.title + '", a window of the same app, has it (a dialog is open over it; close that dialog first)');
  }
  throw new Error('focus not on "' + win.title + '" (' + last + ')');
};

g.dialog = async (m, opts) => {
  const o = opts || {};
  const test = winTest(m);
  const since = o.since || [];
  const timeout = o.timeout === undefined ? 8000 : o.timeout;
  const hits = await pollFor(async () => {
    const found = (await d.windows()).filter((w) => test(w) && since.indexOf(w.window_id) < 0);
    return found.length ? found : null;
  }, timeout);
  if (!hits) throw new Error('no new window matches ' + describeMatch(m));
  for (const w of hits) {
    try { await g.focusAndCheck(w, { tries: 2 }); return w; } catch (e) { /* a stale duplicate: try the next */ }
  }
  return hits[0];
};

g.clickByName = async (win, name, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    let seen = [];
    const el = await pollFor(async () => { seen = await treeOf(win, o); return pickNode(seen, name, o.role); }, timeout);
    if (!el) throw new Error('no element named "' + name + '"' + (o.role ? ' (role ' + o.role + ')' : '') + ' in "' + win.title + '". Names here: ' + namesHere(seen, o.role));
    try {
      await el.click();
      return el.name;
    } catch (e) {
      if (attempt === 0 && STALE.test(String((e && e.message) || ''))) continue;
      throw e;
    }
  }
  return null;
};

const anyField = (nodes) => nodes.find((n) => FIELD_ROLES.indexOf(String(n.role)) >= 0) || null;
const labelField = (label) => (nodes) => pickNode(nodes.filter((n) => FIELD_ROLES.indexOf(String(n.role)) >= 0), label, null);

// Write value into the field that finder returns (re-found each time). Written through the
// accessibility text first; read back; if that did not stick, click, select all and type.
const setIn = async (win, finder, value, timeout, what) => {
  const first = await pollFor(async () => finder(await treeOf(win)), timeout);
  if (!first) throw new Error('no ' + what + ' in "' + win.title + '"');
  let wrote = true;
  try { await first.setValue(value); } catch (e) { wrote = false; }
  const back = await pollFor(async () => finder(await treeOf(win)), 2000);
  const got = back ? textOf(back) : undefined;
  if (got === value) return 'ok';
  if (wrote && got === null) return 'unverified';
  const again = back || first;
  await again.click();
  await sleep(200);
  await win.hotkey(['Control', 'a']);
  await win.type(value);
  await sleep(200);
  const final = await pollFor(async () => finder(await treeOf(win)), 2000);
  const now = final ? textOf(final) : undefined;
  if (now === value) return 'ok';
  if (now === null) return 'unverified';
  throw new Error(what + ' reads "' + now + '", not "' + value + '"');
};

const setCombo = async (win, label, combo, value, timeout) => {
  await combo.click();
  await sleep(300);
  const option = await pollFor(async () => pickNode((await treeOf(win)).filter((n) => norm(n.role).indexOf('combo') < 0), value, null), timeout);
  if (!option) throw new Error('no option "' + value + '" in the list of "' + label + '"');
  try { await option.performAction('select'); } catch (e) { await option.click(); }
  await sleep(300);
  const nodes = await treeOf(win);
  const box = pickNode(nodes.filter((n) => norm(n.role).indexOf('combo') >= 0), label, null);
  const got = box ? textOf(box) : null;
  if (got === value) return 'ok';
  const picked = pickNode(nodes, value, null);
  if (picked && hasState(picked, 'selected')) return 'ok';
  if (got === null) return 'unverified';
  throw new Error('"' + label + '" shows "' + got + '", not "' + value + '"');
};

const setCheck = async (win, label, want, timeout) => {
  let seen = [];
  const finder = async () => {
    seen = await treeOf(win);
    return pickNode(seen.filter((n) => norm(n.role).indexOf('check') >= 0), label, null);
  };
  const el = await pollFor(finder, timeout);
  if (!el) throw new Error('no check box "' + label + '" in "' + win.title + '". Names here: ' + listNames(seen, (n) => norm(n.role).indexOf('check') >= 0));
  if (hasState(el, 'checked') === want) return 'ok';
  await el.click();
  await sleep(250);
  const after = await finder();
  if (!after) return 'unverified';
  if (hasState(after, 'checked') === want) return 'ok';
  throw new Error('check box "' + label + '" did not change');
};

g.fill = async (win, values, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  const out = {};
  for (const label of Object.keys(values || {})) {
    const want = values[label];
    if (typeof want === 'boolean') {
      out[label] = await setCheck(win, label, want, timeout);
      continue;
    }
    const finder = labelField(label);
    let seen = [];
    const first = await pollFor(async () => { seen = await treeOf(win); return finder(seen); }, timeout);
    if (!first) throw new Error('no field named "' + label + '" in "' + win.title + '". Names here: ' + listNames(seen, isFieldNode));
    if (norm(first.role).indexOf('combo') >= 0) out[label] = await setCombo(win, label, first, String(want), timeout);
    else out[label] = await setIn(win, finder, String(want), timeout, 'field "' + label + '"');
  }
  return out;
};

// What is on the screen, as one line of names and texts (the first 300 characters).
const onScreen = (nodes) => {
  const shown = nodes.filter((n) => hasState(n, 'showing') || hasState(n, 'visible'));
  const pool = shown.length ? shown : nodes;
  const bits = [];
  for (const n of pool) {
    const s = String(n.name || '') || String(textOf(n) || '');
    if (s) bits.push(s);
  }
  return bits.join(' | ').slice(0, 300);
};
g.expectText = async (win, text, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  const want = norm(text);
  if (!want) throw new Error('expectText needs some text');
  const end = Date.now() + timeout;
  let title = win.title;
  let nodes = [];
  for (;;) {
    const me = await winById(win.window_id);
    if (me) title = me.title;
    if (norm(title).indexOf(want) >= 0) return { where: 'title', title: title };
    nodes = await treeOf(win, o);
    const hit = nodes.find((n) => norm(n.name).indexOf(want) >= 0 || norm(textOf(n) || '').indexOf(want) >= 0 || norm(n.description).indexOf(want) >= 0);
    if (hit) return { where: 'node', role: hit.role, name: hit.name || textOf(hit) };
    if (Date.now() >= end) break;
    await sleep(300);
  }
  throw new Error('expected text not found: "' + text + '" (window title: "' + title + '"). On screen: ' + onScreen(nodes));
};

const menuItem = (win, name, timeout) => pollFor(async () => pickNode((await treeOf(win)).filter((n) => norm(n.role).indexOf('menu') >= 0), name, null), timeout);
const menuNames = async (win) => {
  try {
    return listNames(await treeOf(win), (n) => norm(n.role).indexOf('menu') >= 0);
  } catch (e) {
    return '(none)';
  }
};

g.menu = async (win, path, opts) => {
  const o = opts || {};
  const names = Array.isArray(path) ? path.map(String) : [String(path)];
  if (!names.length) throw new Error('menu needs a path, e.g. ["View", "Show Line Numbers"]');
  const leafName = names[names.length - 1];
  const timeout = o.timeout === undefined ? 4000 : o.timeout;
  const reveal = async () => {
    let leaf = await menuItem(win, leafName, 400);
    if (!leaf) {
      for (const parent of names.slice(0, -1)) {
        const p = await menuItem(win, parent, timeout);
        if (!p) throw new Error('menu item "' + parent + '" not found in "' + win.title + '". Names here: ' + await menuNames(win));
        await p.click();
        await sleep(250);
      }
      leaf = await menuItem(win, leafName, timeout);
    }
    if (!leaf) throw new Error('menu item "' + leafName + '" not found (' + names.join(' > ') + '). Names here: ' + await menuNames(win));
    return leaf;
  };
  // The result is a boolean: the check item's state after the action. A plain item (no check state) is chosen, and
  // the result is true. A state that cannot be read after the click is an error, not a guess.
  const leaf = await reveal();
  const checkable = hasState(leaf, 'checkable') || hasState(leaf, 'checked');
  const was = hasState(leaf, 'checked');
  if (typeof o.set === 'boolean') {
    if (!checkable) {
      await win.press('Escape');
      throw new Error('"' + leafName + '" is not a check item');
    }
    if (was === o.set) {
      await win.press('Escape');
      return was;
    }
  }
  await leaf.click();
  await sleep(300);
  if (!checkable) return true;
  // The menu is opened again when the click closed it, the item is read, and the menu is closed with Escape.
  let again = null;
  try {
    again = await reveal();
  } catch (e) {
    await win.press('Escape');
    throw new Error('the checked state of "' + leafName + '" cannot be read after the click: ' + String((e && e.message) || e));
  }
  const readable = hasState(again, 'checkable') || hasState(again, 'checked');
  const now = hasState(again, 'checked');
  await win.press('Escape');
  if (!readable) throw new Error('the checked state of "' + leafName + '" cannot be read after the click (the item shows no check state)');
  if (typeof o.set === 'boolean' && now !== o.set) throw new Error('"' + leafName + '" is ' + (now ? 'on' : 'off') + ' after the click; wanted ' + (o.set ? 'on' : 'off'));
  return now;
};

// The window's editor: the editable text area that is shown and largest (else the largest editable one; a tie goes to
// the focused one). Kate's editor has no bounds and no showing state, so it is picked as the only editable text area.
const EDITOR_ROLES = ['text', 'entry', 'text box', 'document text', 'editable text', 'password text'];
const editorOf = (nodes) => {
  const eds = nodes.filter((n) => EDITOR_ROLES.indexOf(norm(n.role)) >= 0 && hasState(n, 'editable'));
  if (!eds.length) return null;
  const shown = eds.filter((n) => hasState(n, 'showing') || hasState(n, 'visible'));
  const pool = shown.length ? shown : eds;
  const area = (n) => (n.bounds ? n.bounds.width * n.bounds.height : 0);
  return pool.slice().sort((a, b) => (area(b) - area(a)) || (Number(hasState(b, 'focused')) - Number(hasState(a, 'focused'))))[0];
};
// The character count the text interface reports (Kate reports it without the text), or null.
const countOf = (n) => (n.text && typeof n.text === 'object' && typeof n.text.character_count === 'number' ? n.text.character_count : null);
const occurrences = (s, t) => (s ? s.split(t).length - 1 : 0);
// Types text into the window's editor. The text goes through the editor's own text route (el.type: AT-SPI, no keyboard
// focus). The editor is not clicked first: a click on an editor with no action takes the focus. The result is checked: the
// editor's text holds one more copy of the text, or its character count grew, or the window title changed (Kate marks a
// changed document with a star). When the route refuses and nothing landed, the window is focused, the editor is clicked
// when it has bounds, and the text is typed with the focus. Otherwise it throws.
g.typeInto = async (win, text, opts) => {
  const o = opts || {};
  const want = text === undefined || text === null ? '' : String(text);
  if (!want) throw new Error('typeInto needs some text');
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  const verifyMs = o.verifyMs === undefined ? 4000 : o.verifyMs;
  let seen = [];
  const el = await pollFor(async () => { seen = await treeOf(win); return editorOf(seen); }, timeout);
  if (!el) throw new Error('no editable text area in "' + win.title + '". Names here: ' + namesHere(seen, null));
  const snapshot = async () => {
    const e = editorOf(await treeOf(win));
    const me = await winById(win.window_id);
    return { text: e ? textOf(e) : null, count: e ? countOf(e) : null, title: me ? String(me.title) : String(win.title) };
  };
  const before = await snapshot();
  const settle = async () => {
    const end = Date.now() + verifyMs;
    for (;;) {
      await sleep(300);
      const now = await snapshot();
      if (now.text !== null && occurrences(now.text, want) > occurrences(before.text, want)) return { done: { typed: want, verified: 'text' } };
      if (before.count !== null && now.count !== null && now.count > before.count) return { done: { typed: want, verified: 'count' } };
      if (now.title !== before.title) return { done: { typed: want, verified: 'title' } };
      if (Date.now() >= end) return { now: now };
    }
  };
  let refused = null;
  try {
    await el.type(want);
  } catch (e) {
    refused = e;
  }
  let out = await settle();
  if (!out.done && refused) {
    await g.focusAndCheck(win);
    if (el.bounds) await el.click();
    await sleep(200);
    await win.type(want);
    out = await settle();
  }
  if (out.done) return out.done;
  const route = refused ? '; the editor text route failed: ' + String((refused && refused.message) || refused).slice(0, 160) : '';
  throw new Error('typeInto: the text did not show in "' + win.title + '" (the editor text, its count and the title did not change; the title is "' + out.now.title + '")' + route);
};

g.saveAs = async (win, path, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 10000 : o.timeout;
  const base = String(path).split('/').pop();
  if (!base) throw new Error('saveAs needs a file path');
  await g.focusAndCheck(win);
  const before = await g.windowIds();
  await win.hotkey('Ctrl+S');
  // The dialog is new, has "save" in its title, and belongs to the same app as the document.
  const dlg = await pollFor(async () => (await d.windows()).find((w) => before.indexOf(w.window_id) < 0 && /save/i.test(String(w.title || '')) && sameAppAs(w, win)) || null, 1500);
  if (dlg) {
    await g.focusAndCheck(dlg, { tries: 2 }).catch(() => null);
    await dlg.press('Control+a');
    await sleep(150);
    await dlg.type(String(path));
    await sleep(250);
    const seen = await g.expectText(dlg, base, { timeout: 1500 }).catch(() => null);
    if (!seen) throw new Error('the file name is not in the save dialog after typing "' + path + '"');
    await dlg.press('Return');
    const question = await pollFor(async () => (await d.windows()).find((w) => before.indexOf(w.window_id) < 0 && w.window_id !== dlg.window_id && /overwrite|already exists|replace/i.test(String(w.title || ''))) || null, 1500);
    if (question) await g.clickByName(question, 'Overwrite', { role: 'push button', timeout: 3000 });
    else if (pickNode(await treeOf(dlg).catch(() => []), 'Overwrite', 'push button')) await g.clickByName(dlg, 'Overwrite', { role: 'push button', timeout: 3000 });
  } else {
    // No dialog: a named document saves at once. The title check below says whether it did.
  }
  const titled = await pollFor(async () => {
    const me = await winById(win.window_id);
    return me && norm(me.title).indexOf(norm(base)) >= 0 ? me : null;
  }, timeout);
  if (!titled) throw new Error('the window title does not show "' + base + '" after saving');
  return { saved: String(path), title: titled.title };
};

// The view of a file manager: the layered pane named Location View (Dolphin), else the window's frame. Tree coordinates.
const viewRectOf = (nodes, top) => {
  const view = nodes.find((n) => /location view/i.test(String(n.name || '')) && n.bounds);
  if (view) return view.bounds;
  return top && top.bounds ? top.bounds : null;
};
// True when the box b lies inside the box r (both in tree coordinates).
const within = (b, r) => !!b && !!r && b.x >= r.x && b.y >= r.y && b.x + b.width <= r.x + r.width && b.y + b.height <= r.y + r.height;
// The file is selected by a click when its box lies fully in the view. A file scrolled out of view is selected by
// typing its name: the view's type-ahead selects it and scrolls it into view. No click is made outside the window.
g.dolphinRename = async (win, from, to, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  await g.focusAndCheck(win);
  let seen = [];
  let top = null;
  // The file's node: the one in the view when there is one (a Places entry may have the same name), else any.
  const findItem = async () => {
    const sc = await scopedTree(win);
    seen = sc.nodes;
    top = sc.top;
    const box = viewRectOf(sc.nodes, sc.top);
    return pickNode(sc.nodes.filter((n) => within(n.bounds, box)), from, null) || pickNode(sc.nodes, from, null);
  };
  const item = await pollFor(findItem, timeout);
  if (!item) {
    const items = listNames(seen, (n) => /item|cell/.test(norm(n.role)));
    throw new Error('no item named "' + from + '" in the view (it may be off screen, or not in the accessibility tree). Names here: ' + (items !== '(none)' ? items : listNames(seen, () => true)));
  }
  const view = viewRectOf(seen, top);
  const offView = !!item.bounds && !!view && !within(item.bounds, view);
  if (!offView) {
    await item.click();
  } else {
    // A file in the view that has the keyboard focus gives the view the focus; otherwise one click on a shown file does.
    const shown = seen.filter((n) => /item|cell|row/.test(norm(n.role)) && n.name !== from && within(n.bounds, view));
    if (shown.length > 0 && !shown.some((n) => hasState(n, 'focused'))) await shown[0].click();
    await win.type(String(from));
    const picked = await pollFor(async () => { const hit = await findItem(); return hit && hasState(hit, 'selected') ? hit : null; }, 3000);
    if (!picked) throw new Error('"' + from + '" is out of view, and typing its name did not select it. Selected: ' + listNames(seen, (n) => hasState(n, 'selected')));
  }
  // The names are counted before and after: a Places entry may keep the old name, so the old name being present is
  // not the proof. The rename is applied when one node less has the old name and one more has the new name.
  const countNamed = (nodes, name) => nodes.filter((n) => String(n.name || '') === String(name)).length;
  const start = { from: countNamed(seen, from), to: countNamed(seen, to) };
  await sleep(300);
  await win.press('F2');
  await sleep(500);
  await win.hotkey(['Control', 'a']);
  await sleep(150);
  await win.type(String(to));
  await sleep(200);
  await win.press('Return');
  const end = Date.now() + 4000;
  for (;;) {
    const nodes = await treeOf(win);
    const nowFrom = countNamed(nodes, from);
    const nowTo = countNamed(nodes, to);
    if (nowTo > start.to && nowFrom < start.from) return { renamed: String(to), verified: true };
    if (Date.now() >= end) {
      if (nowFrom >= start.from) throw new Error('rename not applied: "' + from + '" is still in the view');
      return { renamed: String(to), verified: false };
    }
    await sleep(300);
  }
};

// A Create New Folder dialog that an earlier run left open holds the focus (a modal dialog keeps its window from the
// focus), so the folder cannot start. When the task names that dialog, it is cancelled with Escape first.
const closeLeftover = async (win, title) => {
  const left = (await d.windows()).find((w) => w.window_id !== win.window_id && title.test(String(w.title || '')) && sameAppAs(w, win));
  if (!left) return null;
  try {
    await g.focusAndCheck(left, { tries: 2 });
    await left.press('Escape');
  } catch (e) {
    const msg = String((e && e.message) || e);
    if (/not in allow-list/.test(msg)) throw new Error('"' + left.title + '" is still open from an earlier run and holds the focus: add its title to windows, so this run can close it. ' + msg);
    throw e;
  }
  const gone = await pollFor(async () => !(await winById(left.window_id)), 3000);
  if (!gone) throw new Error('"' + left.title + '" did not close after Escape');
  console.log('closed "' + left.title + '" left open by an earlier run');
  return left.title;
};
g.dolphinNewFolder = async (win, name, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  await closeLeftover(win, /create new folder/i);
  await g.focusAndCheck(win);
  const since = await g.windowIds();
  await win.hotkey(['Control', 'Shift', 'N']);
  const dlg = await g.dialog(/create new folder/i, { since: since, timeout: timeout });
  await g.focusAndCheck(dlg, { tries: 2 }).catch(() => null);
  const field = await pollFor(async () => anyField(await treeOf(dlg)), 3000);
  if (field) await setIn(dlg, anyField, String(name), 3000, 'name field');
  else await dlg.type(String(name));
  await g.clickByName(dlg, 'OK', { role: 'push button', timeout: 2000 }).catch(() => dlg.press('Return'));
  const gone = await pollFor(async () => !(await winById(dlg.window_id)), 5000);
  if (!gone) throw new Error('the New Folder dialog did not close');
  const seen = await g.expectText(win, name, { timeout: 2000 }).then(() => true, () => false);
  return { created: String(name), seen: seen };
};

// An outline of a window: one line per node that has a name, a text or actions, in tree order:
// [index] role "name" = "text" {checked,focused} (x,y,w,h). Bounds are tree (client) coordinates.
// At most max lines (default 120) and LOOK_CHARS characters; role keeps the roles that contain it.
const LOOK_CHARS = 3500;
const LOOK_STATES = ['checked', 'focused', 'selected', 'expanded', 'pressed'];
g.look = async (win, opts) => {
  const o = opts || {};
  const max = o.max === undefined ? 120 : o.max;
  const want = norm(o.role);
  // An element (from find): the outline of its window, kept to the nodes inside the element's box.
  const found = win && typeof win === 'object' && win.__gcFind ? win.__gcFind : null;
  const box = found ? win.bounds : null;
  const within = found ? ' inside ' + String(win.role) + (win.name ? ' "' + String(win.name) + '"' : '') : '';
  if (found && !box) throw new Error('look: the element "' + String(win.name || win.role) + '" has no bounds; call look(win) on its window');
  if (found) win = found.win;
  const sc = await scopedTree(win, o);
  const inside = (n) => !box || (n.bounds && n.bounds.x >= box.x && n.bounds.y >= box.y &&
    n.bounds.x + n.bounds.width <= box.x + box.width && n.bounds.y + n.bounds.height <= box.y + box.height);
  const nodes = sc.nodes.filter(inside);
  const rows = [];
  let chars = 0;
  let left = 0;
  for (const n of nodes) {
    if (want && norm(n.role).indexOf(want) < 0) continue;
    const name = n.name === undefined || n.name === null ? '' : String(n.name);
    const text = textOf(n);
    const acts = Array.isArray(n.actions) ? n.actions : [];
    if (!name && !text && !acts.length) continue;
    const parts = ['[' + (n.index === undefined ? rows.length : n.index) + ']', String(n.role)];
    if (name) parts.push(JSON.stringify(name));
    if (text) parts.push('= ' + JSON.stringify(text.slice(0, 80)));
    const flags = LOOK_STATES.filter((st) => hasState(n, st));
    if (flags.length) parts.push('{' + flags.join(',') + '}');
    if (n.bounds) parts.push('(' + [n.bounds.x, n.bounds.y, n.bounds.width, n.bounds.height].join(',') + ')');
    const line = parts.join(' ');
    if (rows.length >= max || chars + line.length > LOOK_CHARS) {
      left += 1;
      continue;
    }
    rows.push(line);
    chars += line.length + 1;
  }
  const scoped = sc.top ? 'scoped to ' + String(sc.top.role) + ' "' + String(sc.top.name) + '"' : 'not scoped';
  const head = '# ' + String(win.title) + (win.app_id ? ' (' + win.app_id + ')' : '') + ' ' + scoped + within;
  const tail = left > 0 ? ['... ' + left + ' more node(s) (use max or role)'] : [];
  return [head].concat(rows, tail).join(String.fromCharCode(10));
};

// A point in tree coordinates (an element's bounds) clicked on the window. The window's top node (the scoped
// frame) sits at (x, y) in the tree. Inside the window rectangle its left margin is (width - w) / 2 and its top
// margin is the rest (the title bar). win.click takes window pixels, so the margins minus the node's own
// position are the offset. Without a top node or window bounds the point is clicked as it is.
g.clickTree = async (win, x, y) => {
  const sc = await scopedTree(win);
  const wb = win.bounds;
  if (!sc.top || !sc.top.bounds || !wb) {
    console.log('clickTree: no root frame node or window bounds, so the point is not moved');
    const qx = Math.round(x);
    const qy = Math.round(y);
    await win.click(qx, qy);
    return { x: qx, y: qy };
  }
  const tb = sc.top.bounds;
  const left = Math.round((wb.width - tb.width) / 2);
  const topBorder = wb.height - tb.height - left;
  const px = Math.round(x + Math.max(0, left) - tb.x);
  const py = Math.round(y + Math.max(0, topBorder) - tb.y);
  if (px < 0 || py < 0 || px >= wb.width || py >= wb.height) {
    throw new Error('clickTree: the point (' + px + ',' + py + ') is outside the window (' + wb.width + 'x' + wb.height + '). The tree point is (' + x + ',' + y + ') and the frame is at (' + tb.x + ',' + tb.y + ') with size ' + tb.width + 'x' + tb.height);
  }
  await win.click(px, py);
  return { x: px, y: py };
};

let shotCount = 0;
const fileFor = (name, ext) => {
  if (name) {
    const file = String(name).indexOf('/') >= 0 ? String(name) : SHOT_DIR + '/' + String(name);
    if (file.indexOf(SHOT_DIR + '/') !== 0 || file.indexOf('..') >= 0) throw new Error('a file must be inside ' + SHOT_DIR);
    return file;
  }
  shotCount += 1;
  return SHOT_DIR + '/' + Date.now().toString(36) + '-' + shotCount + '-' + Math.floor(Math.random() * 1000000).toString(36) + '.' + ext;
};
// A region is [x, y, w, h] in window pixels. An element's bounds may be desktop coordinates (the
// window's rectangle is known and holds the element) or window coordinates. Anything else is
// refused: the caller passes the box instead of a guess.
const boxOf = (region, win) => {
  let r = region;
  if (r && !Array.isArray(r) && r.bounds) {
    const b = r.bounds;
    const wb = win && win.bounds;
    const inside = wb && b.x >= wb.x && b.y >= wb.y && b.x + b.width <= wb.x + wb.width && b.y + b.height <= wb.y + wb.height;
    if (inside) r = [b.x - wb.x, b.y - wb.y, b.width, b.height];
    else if (b.x >= 0 && b.y >= 0 && (!wb || (b.x + b.width <= wb.width && b.y + b.height <= wb.height))) r = [b.x, b.y, b.width, b.height];
    else throw new Error('the element bounds do not match the window; pass region as [x, y, w, h] in window pixels');
  }
  if (!Array.isArray(r) || r.length !== 4 || r.some((v) => typeof v !== 'number' || !isFinite(v))) throw new Error('region is [x, y, w, h] in window pixels, or an element with bounds');
  if (r[2] <= 0 || r[3] <= 0) throw new Error('region has no size');
  return r;
};
const toImageBox = (r, m) => {
  const k = m.coordinate_width ? m.width / m.coordinate_width : 1;
  return r.map((v) => Math.round(v * k));
};
// A screenshot the script takes itself (win.screenshot, desktop.screenshot) gets a file in the shots
// folder and no image in the result: the file is sent with the run's other images.
st.rawShot = async (args, options) => {
  const a = args && typeof args === 'object' ? args : {};
  const raising = a.window_id !== undefined && a.window_id !== null && a.raise_window !== false && (await st.focusedId()) !== a.window_id;
  if (raising) st.note('screenshot', 'screenshot raises the window');
  try { return await st.captureRaw(a, args, options); } finally { if (raising) st.known = await st.focusedId().catch(() => st.known); }
};
st.captureRaw = async (a, args, options) => {
  if (a.screenshot_file_path !== undefined && a.screenshot_file_path !== null) return st.origCall('screenshot', args, options);
  const file = fileFor(null, a.format === 'jpeg' ? 'jpg' : 'png');
  const reply = await st.origCall('screenshot', Object.assign({}, a, { screenshot_file_path: file, attach: false }), options);
  st.sendFile(file);
  return reply;
};
// A window that is not focused exactly refuses a capture: focus it, then capture once more.
const captureWin = async (win, args) => {
  try {
    return await win.screenshot(args);
  } catch (e) {
    if (!/could not be focused exactly/.test(String((e && e.message) || e))) throw e;
    await st.withWhy('a capture needs the window focused', () => g.focusAndCheck(win));
    return win.screenshot(args);
  }
};
const pixelCall = async (op, req) => {
  const ch = st.channel;
  if (!ch) throw new Error('the pixel check needs the takeover watcher (KDE_AGENT_TAKEOVER=off or no launcher)');
  const reply = await ch.query(Object.assign({ op: op }, req));
  if (!reply || reply.ok !== true) throw new Error(op + ' failed: ' + String((reply && reply.error) || 'no answer'));
  return reply;
};

g.shot = async (opts) => {
  const o = opts || {};
  if (!o.win) throw new Error("shot needs {win: <window>}: get one with await waitWindow('part of the title') or await desktop.focused()");
  if (o.afterMs) await sleep(Math.min(Number(o.afterMs) || 0, 30000));
  const quality = o.quality || 70;
  let out;
  if (o.region === undefined) {
    const scale = o.scale === undefined ? 0.6 : o.scale;
    const file = fileFor(o.file, 'jpg');
    const m = await captureWin(o.win, { format: 'jpeg', quality: quality, scale: scale, attach: false, screenshot_file_path: file });
    out = { file: file, width: m.width, height: m.height, scale: scale, cropped: false, bytes: m.bytes };
  } else {
    const region = boxOf(o.region, o.win);
    const full = fileFor(null, 'jpg');
    const m = await captureWin(o.win, { format: 'jpeg', quality: quality, scale: 1, attach: false, screenshot_file_path: full });
    // The crop is a convenience: when the watcher cannot crop, the script still gets the window.
    out = { file: full, width: m.width, height: m.height, cropped: false, why: 'no pixel watcher: the file is the whole window', region: region };
    if (st.channel) {
      const scale = o.scale === undefined ? 1 : o.scale;
      const file = fileFor(o.file, 'jpg');
      try {
        const reply = await pixelCall('crop', { src: full, dst: file, box: toImageBox(region, m), scale: scale, quality: quality });
        out = { file: file, width: reply.width, height: reply.height, scale: scale, cropped: true, region: region, bytes: reply.bytes };
      } catch (e) {
        out = { file: full, width: m.width, height: m.height, cropped: false, why: String((e && e.message) || e), region: region };
      }
    }
  }
  if (o.send !== false) st.sendFile(out.file);
  return out;
};

g.changed = async (win, region, fn, opts) => {
  const o = opts || {};
  if (!st.channel) throw new Error('changed needs the pixel check, which needs the takeover watcher (KDE_AGENT_TAKEOVER=off or no launcher). Use expectText, or shot and show.');
  const r = boxOf(region, win);
  const a = fileFor(null, 'jpg');
  const ma = await captureWin(win, { format: 'jpeg', quality: 80, scale: 1, attach: false, screenshot_file_path: a });
  if (typeof fn === 'function') await fn();
  await sleep(o.afterMs === undefined ? 700 : Math.min(Number(o.afterMs) || 0, 30000));
  const b = fileFor(null, 'jpg');
  await captureWin(win, { format: 'jpeg', quality: 80, scale: 1, attach: false, screenshot_file_path: b });
  const reply = await pixelCall('diff', { a: a, b: b, box: toImageBox(r, ma), threshold: o.threshold === undefined ? 24 : o.threshold });
  const yes = reply.ratio >= (o.minRatio === undefined ? 0.01 : o.minRatio);
  console.log('changed ' + r.join(',') + ': ' + (yes ? 'yes' : 'no') + ' (' + (reply.ratio * 100).toFixed(2) + '% of the pixels)');
  return yes;
};

// show takes a file path, a shot() result, or a screenshot result with file_path. The file is sent
// with the run's images (at most three), and the value shows it as [image: file].
const SHOW_FILE_KEYS = ['file', 'file_path', 'screenshot_file_path'];
const describeArg = (x) => {
  if (x === null) return 'null';
  if (x === undefined) return 'undefined';
  if (typeof x === 'function') return 'a function';
  if (Array.isArray(x)) return 'an array';
  if (typeof x === 'object') return 'an object with keys ' + (Object.keys(x).slice(0, 8).join(', ') || 'none');
  return typeof x + ' ' + JSON.stringify(x);
};
g.show = (x) => {
  if (x && typeof x.then === 'function') throw new Error('show got a promise: write await first, as in show(await shot({win}))');
  let file = '';
  if (typeof x === 'string') file = x;
  else if (x && typeof x === 'object') file = SHOW_FILE_KEYS.map((k) => x[k]).find((v) => typeof v === 'string' && v) || '';
  if (!file) throw new Error('show needs a file path, a shot() result, or a screenshot result with file_path (got ' + describeArg(x) + ')');
  st.sendFile(file);
  return { __gcShow: file };
};

// Helpers as methods: desktop.fill is fill, and a window handle's win.fill(values) is fill(win, values).
// A method is added to a handle once, without enumerable: JSON of the handle does not change. A
// method the handle already has is left alone. The window and element calls of a shielded (terminal)
// handle stay refused, because the methods go through the same gated calls.
const setOwn = (obj, key, value) => {
  try { Object.defineProperty(obj, key, { value: value, configurable: true, writable: true, enumerable: false }); } catch (e) { /* not extensible: no method */ }
};
// A click the REPL refuses for an element's bounds is retried at the element's centre, in tree
// coordinates (clickTree), when the element has bounds. The log says so. A centre outside the window (the
// element is scrolled out of view) is not clicked: the error says so.
const CLICK_FALLBACK = /No clickable bounds|click-equivalent|coordinate mapping failed/;
// The element actions that take an element index. The REPL refuses one whose snapshot a later read replaced.
const ELEMENT_ACTIONS = ['click', 'doubleClick', 'rightClick', 'setValue', 'type', 'press', 'performAction'];
const STALE_SNAPSHOT = /is not the cached snapshot/;
// The lookup that found el, run again on a fresh read: the same role, name and bounds, the same index if it has one.
const refindEl = async (el) => {
  const meta = el.__gcFind;
  const hits = await scopedFindAll(meta.win, meta.matcher, meta.opts);
  const same = hits.filter((h) => h.role === el.role && h.name === el.name && JSON.stringify(h.bounds || null) === JSON.stringify(el.bounds || null));
  if (!same.length) throw new Error('the element "' + String(el.name || el.role) + '" is no longer in the window (it changed or went away); look it up again');
  return same.find((h) => typeof el.index === 'number' && h.index === el.index) || same[0];
};
const clickNode = async (w, el, args) => {
  // A push button of a dialog is clicked at its centre with the pointer. The AT-SPI action of such a button
  // can block the REPL when the action opens or closes a modal dialog. Without bounds, el.click is used.
  if (args.length === 0 && el.__gcTop && DIALOG_TOP.test(norm(el.__gcTop)) && norm(el.role) === 'push button' && el.bounds) {
    const pb = el.bounds;
    console.log('pointer click: ' + String(el.name || ''));
    return g.clickTree(w, Math.round(pb.x + pb.width / 2), Math.round(pb.y + pb.height / 2));
  }
  try {
    return await el.__gcRawAct.click.apply(el, args);
  } catch (e) {
    const msg = String((e && e.message) || e);
    if (!CLICK_FALLBACK.test(msg) || !el.bounds) throw e;
    const b = el.bounds;
    const x = Math.round(b.x + b.width / 2);
    const y = Math.round(b.y + b.height / 2);
    console.log('click fallback: tree point (' + x + ',' + y + ')');
    try {
      return await g.clickTree(w, x, y);
    } catch (ce) {
      throw new Error('"' + String(el.name || el.role) + '" is not on screen (scrolled out of view), so it was not clicked: ' + String((ce && ce.message) || ce));
    }
  }
};
const runAct = (w, el, key, args) => (key === 'click' ? clickNode(w, el, args) : el.__gcRawAct[key].apply(el, args));
const fixEl = (w, el) => {
  if (!el || typeof el !== 'object' || typeof el.click !== 'function' || el.__gcClick) return el;
  const raw = {};
  for (const key of ELEMENT_ACTIONS) {
    if (typeof el[key] === 'function') raw[key] = el[key];
  }
  setOwn(el, '__gcClick', true);
  setOwn(el, '__gcRawAct', raw);
  // An action the REPL refuses as stale runs once more on the element found again (a fresh read).
  for (const key of Object.keys(raw)) {
    setOwn(el, key, async (...args) => {
      try {
        return await runAct(w, el, key, args);
      } catch (e) {
        if (!STALE_SNAPSHOT.test(String((e && e.message) || e)) || !el.__gcFind) throw e;
        const fresh = await refindEl(el);
        return runAct(w, fresh, key, args);
      }
    });
  }
  return el;
};
// The elements of one lookup, each with the lookup that found it (for refindEl) and the window's helpers.
const tracked = (win, matcher, opts, list) => list.map((el) => {
  if (el && typeof el === 'object') setOwn(el, '__gcFind', { win: win, matcher: matcher, opts: opts });
  return fixEl(win, el);
});
// A node's key: its index when it has one, else its role, name and bounds.
const keyOf = (n) => (typeof n.index === 'number' ? 'i' + n.index : 'r' + JSON.stringify([n.role, n.name, n.bounds || null]));
// findAll keeps the matches whose index is in the window's scope. The scope is read first and the matches last, so
// the handles returned are from the latest read (a read after them would make them stale). A tree that changed
// between the two reads is read again.
const scopedFindAll = async (win, matcher, opts) => {
  const o = opts || {};
  const pass = Object.assign({}, o);
  delete pass.scope;
  const findAllRaw = rawFinder(win, 'findAll');
  if (o.scope === false) return tracked(win, matcher, o, (await findAllRaw.call(win, matcher, pass)) || []);
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const sc = await scopedTree(win);
    const hits = (await findAllRaw.call(win, matcher, pass)) || [];
    if (!hits.every((h) => sc.all.some((n) => keyOf(n) === keyOf(h) && n.role === h.role && n.name === h.name))) continue;
    const kept = new Set(sc.nodes.map(keyOf));
    const out = hits.filter((h) => kept.has(keyOf(h)));
    if (sc.top) out.forEach((h) => setOwn(h, '__gcTop', String(sc.top.role)));
    return tracked(win, matcher, o, out);
  }
  throw new Error('the window tree changed during the lookup; run it again');
};
const scopedFind = async (win, matcher, opts) => {
  const hits = await scopedFindAll(win, matcher, opts);
  return hits.length ? hits[0] : null;
};
// waitFor polls the scoped find until the element shows, or the timeout (timeoutMs, else timeout, else 10 s).
const scopedWaitFor = async (win, matcher, opts) => {
  const o = opts || {};
  const pass = Object.assign({}, o);
  delete pass.scope;
  if (o.scope === false) {
    const hit = await rawFinder(win, 'waitFor').call(win, matcher, pass);
    return hit ? tracked(win, matcher, o, [hit])[0] : hit;
  }
  const timeout = o.timeoutMs !== undefined ? o.timeoutMs : o.timeout !== undefined ? o.timeout : 10000;
  const end = Date.now() + timeout;
  for (;;) {
    const hit = await scopedFind(win, matcher, pass);
    if (hit) return hit;
    if (Date.now() >= end) throw new Error('waitFor element timed out after ' + timeout + 'ms');
    await sleep(200);
  }
};
// The finders of a handle: find, findAll and waitFor see the window's own nodes, and their elements have the
// click fallback and the pointer click of dialog buttons.
const wrapFinders = (w) => {
  const raw = {};
  for (const key of ['findAll', 'waitFor']) {
    if (typeof w[key] === 'function') raw[key] = w[key];
  }
  setOwn(w, '__gcRaw', raw);
  setOwn(w, 'findAll', (matcher, opts) => scopedFindAll(w, matcher, opts));
  setOwn(w, 'find', (matcher, opts) => scopedFind(w, matcher, opts));
  setOwn(w, 'waitFor', (matcher, opts) => scopedWaitFor(w, matcher, opts));
};
const addHelpers = (w) => {
  if (!w || typeof w !== 'object' || w.__gcAug) return w;
  setOwn(w, '__gcAug', true);
  // A window handle reads as its title in a string (a scan of desktop.windows() that tests the titles works).
  setOwn(w, 'toString', () => String(w.title || ''));
  const extra = {
    look: (opts) => g.look(w, opts),
    clickTree: (x, y) => g.clickTree(w, x, y),
    fill: (values, opts) => g.fill(w, values, opts),
    menu: (path, opts) => g.menu(w, path, opts),
    saveAs: (path, opts) => g.saveAs(w, path, opts),
    clickByName: (name, opts) => g.clickByName(w, name, opts),
    expectText: (text, opts) => g.expectText(w, text, opts),
    dolphinRename: (from, to, opts) => g.dolphinRename(w, from, to, opts),
    dolphinNewFolder: (name, opts) => g.dolphinNewFolder(w, name, opts),
    typeInto: (text, opts) => g.typeInto(w, text, opts),
    focusAndCheck: (opts) => g.focusAndCheck(w, opts),
    shot: (opts) => g.shot(Object.assign({}, opts || {}, { win: w })),
  };
  for (const key of Object.keys(extra)) {
    if (!(key in w)) setOwn(w, key, extra[key]);
  }
  wrapFinders(w);
  return w;
};
// desktop.window(title) (and app, getWindow) also match a title whose runs of spaces differ. The fallback runs only
// when the REPL finds nothing, and a terminal window it finds is refused as the guard refuses it.
const titleHit = async (q) => {
  const want = titleKey(q);
  return (await d.windows()).find((w) => [w.title, w.app_id, w.wm_class].some((v) => titleKey(v).indexOf(want) >= 0)) || null;
};
if (!d.__gcTitles) {
  Object.defineProperty(d, '__gcTitles', { value: true });
  for (const key of ['window', 'app', 'getWindow']) {
    if (typeof d[key] !== 'function') continue;
    const prev = d[key].bind(d);
    d[key] = async (q) => {
      try {
        return await prev(q);
      } catch (e) {
        if (typeof q !== 'string' || !/no matching window/i.test(String((e && e.message) || e))) throw e;
        const hit = await titleHit(q);
        if (!hit) throw e;
        if (GUARD_TERM && isTerm(hit)) throw new Error(OFF + ' (' + (hit.app_id || hit.wm_class || 'unknown app') + ')');
        return hit;
      }
    };
  }
}
if (!d.__gcHandles) {
  Object.defineProperty(d, '__gcHandles', { value: true });
  const prevWindow = d.window.bind(d);
  const prevWindows = d.windows.bind(d);
  const prevFocused = d.focused.bind(d);
  d.window = async (q) => addHelpers(await prevWindow(q));
  d.windows = async () => (await prevWindows()).map((w) => addHelpers(w));
  d.focused = async () => addHelpers(await prevFocused());
  for (const key of ['app', 'getWindow']) {
    if (typeof d[key] !== 'function') continue;
    const prev = d[key].bind(d);
    d[key] = async (q) => addHelpers(await prev(q));
  }
}
const HELPER_NAMES = ['waitWindow', 'focusAndCheck', 'dialog', 'clickByName', 'fill', 'menu', 'expectText', 'saveAs', 'dolphinRename', 'dolphinNewFolder', 'typeInto', 'shot', 'changed', 'show', 'windowIds', 'look', 'clickTree'];
for (const name of HELPER_NAMES) setOwn(d, name, g[name]);
`;

/**
 * The helper source as the prelude carries it: blank lines and full-line comments dropped,
 * each line trimmed. Every line of the result is code, so joining them with a space is safe.
 */
export function helperLines(source: string = HELPERS_SOURCE): string[] {
	return source
		.split("\n")
		.map((line) => line.trim())
		.filter((line) => line !== "" && !line.startsWith("//"));
}
