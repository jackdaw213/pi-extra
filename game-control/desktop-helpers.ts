/**
 * Helper library for desktop_script (WP4 "Speed"). Plain JavaScript, kept as a string so the
 * prelude can carry it in its one line (buildPrelude in desktop-script.ts).
 *
 * It runs inside the prelude, after the guard lines, so every input the helpers send goes
 * through the window allow-list and the takeover gate, as the script's own calls do. Reads
 * are free. Each helper waits and retries inside itself: a script calls one helper where it
 * used to write 5 to 20 steps. Matching is by text (accessibility names, window titles), and
 * screenshots are files: nothing reaches the model unless the script returns show(file).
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
const winTest = (m) => {
  if (!m) throw new Error('needs a window title, app id, RegExp or function');
  if (typeof m === 'function') return (w) => Boolean(m(w));
  if (isRegExp(m)) return (w) => { m.lastIndex = 0; return m.test(String(w.title || '')) || m.test(String(w.app_id || '')); };
  const q = norm(m);
  return (w) => [w.title, w.app_id, w.wm_class].some((v) => norm(v).indexOf(q) >= 0);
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
const treeOf = (win) => win.findAll({}, { interactive_only: false });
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

g.focusAndCheck = async (win, opts) => {
  const tries = (opts && opts.tries) || 3;
  let last = '';
  for (let i = 0; i < tries; i += 1) {
    try { await win.focus(); } catch (e) { last = String((e && e.message) || e).slice(0, 160); }
    await sleep(150 * (i + 1));
    const f = await d.focused();
    if (f && f.window_id === win.window_id) return win;
    last = last || 'focused: ' + (f ? f.title : 'nothing');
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
    const el = await pollFor(async () => pickNode(await treeOf(win), name, o.role), timeout);
    if (!el) throw new Error('no element named "' + name + '"' + (o.role ? ' (role ' + o.role + ')' : '') + ' in "' + win.title + '"');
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
  const finder = async () => pickNode((await treeOf(win)).filter((n) => norm(n.role).indexOf('check') >= 0), label, null);
  const el = await pollFor(finder, timeout);
  if (!el) throw new Error('no check box "' + label + '" in "' + win.title + '"');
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
    const first = await pollFor(async () => finder(await treeOf(win)), timeout);
    if (!first) throw new Error('no field named "' + label + '" in "' + win.title + '"');
    if (norm(first.role).indexOf('combo') >= 0) out[label] = await setCombo(win, label, first, String(want), timeout);
    else out[label] = await setIn(win, finder, String(want), timeout, 'field "' + label + '"');
  }
  return out;
};

g.expectText = async (win, text, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  const want = norm(text);
  if (!want) throw new Error('expectText needs some text');
  const end = Date.now() + timeout;
  let title = win.title;
  for (;;) {
    const me = await winById(win.window_id);
    if (me) title = me.title;
    if (norm(title).indexOf(want) >= 0) return { where: 'title', title: title };
    const st = await win.state({ interactive_only: false });
    const nodes = Array.isArray(st.accessibility_tree) ? st.accessibility_tree : [];
    const hit = nodes.find((n) => norm(n.name).indexOf(want) >= 0 || norm(textOf(n) || '').indexOf(want) >= 0 || norm(n.description).indexOf(want) >= 0);
    if (hit) return { where: 'node', role: hit.role, name: hit.name || textOf(hit) };
    if (Date.now() >= end) break;
    await sleep(300);
  }
  throw new Error('expected text not found: "' + text + '" (window title: "' + title + '")');
};

const menuItem = (win, name, timeout) => pollFor(async () => pickNode((await treeOf(win)).filter((n) => norm(n.role).indexOf('menu') >= 0), name, null), timeout);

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
        if (!p) throw new Error('menu item "' + parent + '" not found in "' + win.title + '"');
        await p.click();
        await sleep(250);
      }
      leaf = await menuItem(win, leafName, timeout);
    }
    if (!leaf) throw new Error('menu item "' + leafName + '" not found (' + names.join(' > ') + ')');
    return leaf;
  };
  const leaf = await reveal();
  const was = hasState(leaf, 'checked') ? true : hasState(leaf, 'checkable') ? false : null;
  if (typeof o.set === 'boolean') {
    if (was === null) {
      await win.press('Escape');
      throw new Error('"' + leafName + '" is not a check item');
    }
    if (was === o.set) {
      await win.press('Escape');
      return { item: leafName, checked: was, changed: false };
    }
  }
  await leaf.click();
  await sleep(300);
  if (typeof o.set !== 'boolean') return { item: leafName, checked: was, changed: true };
  const again = await reveal();
  const now = hasState(again, 'checked');
  await win.press('Escape');
  if (now !== o.set) throw new Error('"' + leafName + '" is ' + (now ? 'on' : 'off') + ' after the click; wanted ' + (o.set ? 'on' : 'off'));
  return { item: leafName, checked: now, changed: true };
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
  const sameApp = (w) => (w.app_id || '') === (win.app_id || '') && (w.pid === undefined || win.pid === undefined || w.pid === win.pid);
  const dlg = await pollFor(async () => (await d.windows()).find((w) => before.indexOf(w.window_id) < 0 && /save/i.test(String(w.title || '')) && sameApp(w)) || null, 1500);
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

g.dolphinRename = async (win, from, to, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
  await g.focusAndCheck(win);
  const item = await pollFor(async () => pickNode(await treeOf(win), from, null), timeout);
  if (!item) throw new Error('no item named "' + from + '" in the view (it may be off screen, or not in the accessibility tree)');
  await item.click();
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
    const sawTo = nodes.some((n) => String(n.name || '') === String(to));
    const sawFrom = nodes.some((n) => String(n.name || '') === String(from));
    if (sawTo && !sawFrom) return { renamed: String(to), verified: true };
    if (Date.now() >= end) {
      if (sawFrom) throw new Error('rename not applied: "' + from + '" is still in the view');
      return { renamed: String(to), verified: false };
    }
    await sleep(300);
  }
};

g.dolphinNewFolder = async (win, name, opts) => {
  const o = opts || {};
  const timeout = o.timeout === undefined ? 5000 : o.timeout;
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
const pixelCall = async (op, req) => {
  const ch = st.channel;
  if (!ch) throw new Error('the pixel check needs the takeover watcher (GAME_CONTROL_TAKEOVER=off or no launcher)');
  const reply = await ch.query(Object.assign({ op: op }, req));
  if (!reply || reply.ok !== true) throw new Error(op + ' failed: ' + String((reply && reply.error) || 'no answer'));
  return reply;
};

g.shot = async (opts) => {
  const o = opts || {};
  if (!o.win) throw new Error('shot needs {win: <window>}');
  if (o.afterMs) await sleep(Math.min(Number(o.afterMs) || 0, 30000));
  const quality = o.quality || 70;
  if (o.region === undefined) {
    const scale = o.scale === undefined ? 0.6 : o.scale;
    const file = fileFor(o.file, 'jpg');
    const m = await o.win.screenshot({ format: 'jpeg', quality: quality, scale: scale, attach: false, screenshot_file_path: file });
    return { file: file, width: m.width, height: m.height, scale: scale, cropped: false, bytes: m.bytes };
  }
  const region = boxOf(o.region, o.win);
  const full = fileFor(null, 'jpg');
  const m = await o.win.screenshot({ format: 'jpeg', quality: quality, scale: 1, attach: false, screenshot_file_path: full });
  if (!st.channel) return { file: full, width: m.width, height: m.height, cropped: false, why: 'no pixel watcher: the file is the whole window', region: region };
  const scale = o.scale === undefined ? 1 : o.scale;
  const file = fileFor(o.file, 'jpg');
  // The crop is a convenience: when the watcher cannot crop, the script still gets the window.
  try {
    const reply = await pixelCall('crop', { src: full, dst: file, box: toImageBox(region, m), scale: scale, quality: quality });
    return { file: file, width: reply.width, height: reply.height, scale: scale, cropped: true, region: region, bytes: reply.bytes };
  } catch (e) {
    return { file: full, width: m.width, height: m.height, cropped: false, why: String((e && e.message) || e), region: region };
  }
};

g.changed = async (win, region, fn, opts) => {
  const o = opts || {};
  if (!st.channel) throw new Error('changed needs the pixel check, which needs the takeover watcher (GAME_CONTROL_TAKEOVER=off or no launcher). Use expectText, or shot and show.');
  const r = boxOf(region, win);
  const a = fileFor(null, 'jpg');
  const ma = await win.screenshot({ format: 'jpeg', quality: 80, scale: 1, attach: false, screenshot_file_path: a });
  if (typeof fn === 'function') await fn();
  await sleep(o.afterMs === undefined ? 700 : Math.min(Number(o.afterMs) || 0, 30000));
  const b = fileFor(null, 'jpg');
  await win.screenshot({ format: 'jpeg', quality: 80, scale: 1, attach: false, screenshot_file_path: b });
  const reply = await pixelCall('diff', { a: a, b: b, box: toImageBox(r, ma), threshold: o.threshold === undefined ? 24 : o.threshold });
  const yes = reply.ratio >= (o.minRatio === undefined ? 0.01 : o.minRatio);
  console.log('changed ' + r.join(',') + ': ' + (yes ? 'yes' : 'no') + ' (' + (reply.ratio * 100).toFixed(2) + '% of the pixels)');
  return yes;
};

g.show = (x) => {
  const file = typeof x === 'string' ? x : x && typeof x.file === 'string' ? x.file : '';
  if (!file) throw new Error('show needs a file path or a shot result');
  return { __gcShow: file };
};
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
