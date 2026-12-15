/**
 * desktop_script: one JavaScript plan per call, run on the real desktop.
 *
 * A slow local model writes the whole task as one script. The script runs in
 * the computer-use-linux REPL (the `js` tool of `computer-use-linux mcp`,
 * started with COMPUTER_USE_LINUX_REPL_ONLY=1), so each step runs at native
 * speed instead of one model turn per click.
 *
 * - One REPL process per pi session, started on the first call.
 * - Calls are serialized: desktop input is stateful.
 * - A prelude runs before every script: check(), waitUntil(), a window
 *   allow-list and a terminal guard, then the helper library (desktop-helpers.ts:
 *   waitWindow, clickByName, fill, menu, saveAs, shot, changed, show, ...). Every
 *   input, helper or not, needs its window on the script's `windows` list (the
 *   titles or app ids the task names). Reads are not limited. The terminal guard
 *   refuses terminal windows (Konsole, kitty, ...), where pi itself may run.
 *   KDE_AGENT_ALLOW_TERMINAL=1 turns that guard off; the allow-list still applies.
 * - Screenshots are files in <state dir>/shots. The images a run sends (shot, show, and
 *   the screenshots the script takes itself) come back in its result, at most three;
 *   the REPL's own image attachments do not.
 * - A dialog that opens during the run from the same app as a listed window (same app id and pid) is
 *   allowed too, once it is checked to be a dialog. Terminals are never allowed this way.
 * - Before each input the prelude waits while the operator is using the input
 *   (the takeover pause), then sends it by a route that takes no keyboard focus where
 *   one exists (an AT-SPI action, element text, a pointer tap). Keys sent to a window
 *   focus that window first and check the focus. It records each input's span. See
 *   takeover-setup.ts and the README.
 * - The focus goes back: a run records the window that has the focus when it starts (in agent
 *   mode, the window the operator's prompt started with) and activates it again at the end, unless
 *   keep_focus is true. The focus line counts the activations and reports a move the app made.
 * - A process that exits or stops answering is replaced on the next call.
 */

import { spawn } from "node:child_process";
import { lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, extname, join, resolve, sep } from "node:path";
import type { ChildProcess, SpawnOptions } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { AgentToolResult } from "@earendil-works/pi-agent-core";
import { helperLines } from "./desktop-helpers.ts";
import { agentMode, islandWanted } from "./pill.ts";

/** The typebox builder, passed in by index.ts so this module imports no runtime deps. */
type TypeBox = typeof import("typebox").Type;

export const DEFAULT_TIMEOUT_S = 90;
export const MAX_TIMEOUT_S = 600;
/** The longest `label` a run may send (the pill shows at most 60 characters of it). */
export const LABEL_MAX_CHARS = 80;

/** The REPL clamps timeout_ms to this range. */
const REPL_MIN_MS = 1_000;
const REPL_MAX_MS = 120_000;
/** Host backstop: how long past the REPL timeout the process gets before it is stopped. */
const HOST_GRACE_MS = 5_000;
const INIT_TIMEOUT_MS = 30_000;
const MAX_IMAGES = 2;
const VALUE_CHARS = 4_000;
const LOG_CHARS = 2_000;
const ERROR_CHARS = 2_000;
const STDERR_CHARS = 1_000;
const PROTOCOL_VERSION = "2025-06-18";
/** The REPL's own message when a run hits timeout_ms (not the waitUntil one). */
const TIMEOUT_RE = /REPL execution timed out after \d+ ?ms/;

export const DESCRIPTION = [
	"Run ONE JavaScript plan on the KDE desktop: the whole task, one call.",
	"",
	"Rules:",
	"- windows: only the windows the task names, and a dialog that opens during the run from one of them. Other windows refuse input. Reads are free.",
	"- await every desktop call (a missing await is added, and the result says so). win.title is a property, not a method.",
	"- Matchers {role, name, text, state}: case-insensitive substrings (exactName, exactRole: exact). No wildcards. Menu, label and list items need {interactive_only: false}.",
	"- Find a window: waitWindow('title or app id'); desktop.window(/re/) needs an exact match.",
	"- Top-level input and hotkey go to the last window used: name one first. Prefer element actions (el.setValue, el.press('Enter'), el.click): they take no focus.",
	"- check(cond, msg) throws msg if cond is false. End with return {...}. Terminal windows are off limits. Runs stop at 120 s.",
	"- keep_focus: true keeps the focus the run takes; by default it goes back to the earlier window.",
	"",
	"Recipes: use these helpers FIRST; write low-level steps only when no helper fits or the helper failed (its error lists what it saw).",
	"- save a file: await saveAs(win, '/path/file.txt')",
	"- menu item on/off: await menu(win, ['View', 'Show Line Numbers'], {set: true})",
	"- fill a form: await fill(win, {Name: 'Ada', 'I agree': true}); then await clickByName(win, 'Send')",
	"- type into the editor: await typeInto(win, 'text'); it checks the text landed.",
	"- rename in Dolphin: await dolphinRename(win, 'a.txt', 'b.txt'); new folder: await dolphinNewFolder(win, 'x')",
	"- see: return await look(win) (text outline), or await shot({win}) (the image comes back in the result)",
	"- click: await clickByName(win, 'OK') or el.click(); a point from el.bounds: await clickTree(win, x, y)",
	"- shot() and win.screenshot() images come back in the result (the last 3). Never read a shot file.",
	"",
	"Helpers (each waits and retries):",
	"- waitWindow(m, {timeout}) -> win. dialog(m, {since: await windowIds()}) -> win. focusAndCheck(win).",
	"- clickByName(win, name, {role}). fill(win, {Label: 'text' | true/false}) -> ok | unverified.",
	"- menu(win, path, {set}) -> true|false (the check state after). expectText(win, text) throws unless the title or tree has it.",
	"- shot({win, region, scale, afterMs}) -> {file}. show(file or shot result) sends an image. changed(win, region, fn) -> true/false.",
	"- look(win or el, {role, max}) -> text outline. clickTree(win, x, y): a tree point.",
	"Verify with text first (expectText, titles, names, states); shot, changed only when text cannot tell.",
	"",
	"API: desktop.windows()|focused(); win.focus|find|findAll|waitFor(m, {timeoutMs}); el.click|setValue(v)|type(t)|press(k); win.type|hotkey(keys). Helpers: check, waitUntil(fn), sleep(ms). More: desktop.help().",
	"",
	"Example (windows: [\"KCalc\"]):",
	"// bash first: host-run kcalc",
	"const win = await waitWindow('KCalc');",
	"for (const n of ['Two', 'Multiply', 'Three', 'Equals']) await clickByName(win, n, { role: 'push button' });",
	"const shown = await win.waitFor({ role: 'label', exactName: '6' }, { interactive_only: false });",
	"check(shown, 'no 6 on display');",
	"return { result: shown.name };",
].join("\n");

// ---------------------------------------------------------------------------
// Prelude: runs before every script, in the same REPL call. Written as one
// line with no comments, so the user's line numbers stay right.
// ---------------------------------------------------------------------------

const PRELUDE_CORE = [
	"(() => {",
	"const g = globalThis;",
	"g.check = (cond, msg) => { if (!cond) throw new Error(msg === undefined ? 'check failed' : String(msg)); return cond; };",
	"g.waitUntil = async (fn, opts) => { const o = opts || {}; const timeout = o.timeout === undefined ? 10000 : o.timeout; const interval = o.interval === undefined ? 250 : o.interval; const end = Date.now() + timeout; for (;;) { const value = await fn(); if (value) return value; if (Date.now() >= end) throw new Error('waitUntil timed out after ' + timeout + ' ms'); await sleep(interval); } };",
];

/**
 * Takeover pause (README "Takeover pause"): before each input the REPL waits while the operator
 * is using the input. The wait counts against the REPL limit, so a pause that leaves less than
 * this much of the limit ends the script instead.
 */
export const PAUSE_BUDGET_RESERVE_MS = 10_000;
/** The log line when the REPL has no takeover channel. */
const NO_CHANNEL_NOTE = "takeover pause unavailable: no takeover channel in this REPL (the launcher or the node wrapper is off)";
const TOP_HINT = "top-level input needs a window the script has targeted first: use a window handle (const win = await desktop.window(...); then win.click(...)).";
/** The log line the prelude writes for each window activation it sends: "<tool>|<reason>". Taken out of the logs. */
export const FOCUS_MARK = "__gcFocus:";
/** The log line for a focus change that no FOCUS_MARK note explains (the app moved the focus): "<window title>". Taken out of the logs. */
export const FOCUS_MOVED_MARK = "__gcMoved:";
/** The log line for a result note of the prelude (the focus give-back): "<text>". Taken out of the logs. */
export const NOTE_MARK = "__gcNote:";

/**
 * Identity lines, top level of the prelude (outside the gate block), so the helpers use the same
 * test for "the same app". A window is the same app as another when its app ids match and, when both
 * have a pid, the pids match too (sameAppAs).
 */
const IDENTITY_LINES = [
	"const lc = (s) => String(s === undefined || s === null ? '' : s).toLowerCase();",
	"const squeezeKey = (s) => lc(s).split(' ').filter((p) => p !== '').join(' ');",
	"const sameAppAs = (x, w) => { const xa = String(x.app_id || ''); const wa = String(w.app_id || ''); if (xa && wa && xa !== wa) return false; if (x.pid !== undefined && x.pid !== null && w.pid !== undefined && w.pid !== null) return x.pid === w.pid; return xa !== '' && xa === wa; };",
];

/**
 * Guard lines, run in the same REPL call as the user's code. Every desktop call
 * reaches api.call(tool, args): the RPC that window handles, element handles,
 * the top-level input functions, clickAll, fillForm and desktop.call() all use.
 * The gate wraps that one function, so no input path skips it. `cua` is the same
 * object as `desktop`. The wrappers are installed once; the allow-list, the
 * deadline, the channel and the focus plan are set on every call. Written as one
 * line with no comments (see buildPrelude).
 *
 * Input (INPUT) goes through st.inputCall, which picks a route for the call (routeOf):
 * - atspi: set_value and perform_action on an element, and a click on an element with
 *   no point whose cached node has a first action click, press or toggle, a plain left
 *   click. No focus. The prelude keeps the nodes of each tree read it sees (get_app_state,
 *   get_tree_page), keyed by snapshot_id; the latest four snapshots are kept.
 * - element: type_text, and press_key with Enter or space, on an element. The call adds
 *   delivery "background". A no-route notice gets the fallback below.
 * - pointer: click, scroll or drag at a point of a window handle. The call adds delivery
 *   "background" (a pen tap; the user's pointer stays). A no-route notice gets the fallback below.
 * - focus: every other input (keys with no element, top-level input, and an element click
 *   that has no click action on its node, which uses the pointer). The window is focused
 *   and checked, then the input is sent.
 * Fallback: the window is focused and checked, then the input is sent without delivery.
 * The takeover wait runs before each input, except an atspi or element input on a window
 * that is not focused. The server sends later no-route input with focus, so after one
 * notice (st.noRoute) an element input waits for the operator first, as focused input does.
 * Each activation is logged with FOCUS_MARK and reported in the result. A journal span
 * covers each input (input/takeover.py).
 *
 * The focus give-back: st.begin records the window that has the focus when the run starts
 * (or the plan's baseline: the window of the operator's prompt, in agent mode). st.end runs
 * in the finally that runBody adds to the run. It logs FOCUS_MOVED_MARK when the focus is
 * not where the run left it, and, unless keep_focus is set, activates the recorded window
 * again (internal call: the allow-list does not apply). It logs NOTE_MARK for each outcome.
 */
const GATE_LINES = [
	"const INPUT = new Set(['click', 'type_text', 'press_key', 'perform_action', 'set_value', 'scroll', 'drag', 'activate_window', 'move_window', 'resize_window']);",
	"const READ = new Set(['list_windows', 'focused_window', 'list_apps', 'doctor', 'get_app_state', 'get_tree_page', 'screenshot', 'setup_accessibility', 'setup_window_targeting']);",
	"const TARGET = ['element_index', 'element_identifier', 'name', 'role', 'states', 'title', 'app_id', 'wm_class', 'pid', 'window_title', 'app_name_or_bundle_identifier', 'tty', 'terminal_pid', 'terminal_command', 'terminal_cwd', 'browser_tab', 'snapshot_id'];",
	"const notListed = (what) => new Error('window not in allow-list: ' + what + ' (allowed: ' + (st.allow || []).join(', ') + '). tip: use a short stable part of the title or the app id (e.g. \"org.kde.kate\")');",
	"const DLG_ROLE = /dialog|alert|file chooser/;",
	"const listed = (w) => st.allow.some((p) => squeezeKey(w.title).indexOf(squeezeKey(p)) >= 0 || lc(w.app_id).indexOf(lc(p)) >= 0);",
	"const isDialogWin = async (w) => { try { const res = await st.origCall('get_app_state', { window_id: w.window_id, interactive_only: false, include_screenshot: false, max_nodes: 10000 }); const nodes = (res && res.accessibility_tree) || []; const want = squeezeKey(w.title); return nodes.some((n) => !!n && DLG_ROLE.test(lc(n.role)) && squeezeKey(n.name) === want); } catch (e) { return false; } };",
	"const newDialogOf = async (w, list) => { if (st.dlgOk[w.window_id]) return true; if (!st.baseline || st.baseline.indexOf(w.window_id) >= 0 || isTerm(w)) return false; const parent = list.find((x) => x.window_id !== w.window_id && !isTerm(x) && listed(x) && sameAppAs(x, w)); if (!parent || !(await isDialogWin(w))) return false; st.dlgOk[w.window_id] = true; console.log('allowed dialog: ' + String(w.title) + ' (same app as ' + String(parent.title) + ')'); return true; };",
	"const judge = async (w, list) => { if (GUARD_TERM && isTerm(w)) throw new Error(OFF + ' (' + (w.app_id || w.wm_class || 'unknown app') + ')'); if (listed(w) || (await newDialogOf(w, list))) return; throw notListed(String(w.title || w.app_id || 'unknown window')); };",
	"const judgeId = async (wid) => { const res = await st.listWindows(); const list = (res && res.windows) || []; const w = list.find((x) => x.window_id === wid); if (!w) throw notListed('window ' + wid + ' is not on the desktop'); await judge(w, list); return w; };",
	"const gate = async (tool, args) => { const a = args && typeof args === 'object' ? args : {}; const has = a.window_id !== undefined && a.window_id !== null; if (READ.has(tool)) { if (has) st.lastTarget = a.window_id; return; } if (!INPUT.has(tool)) throw new Error('tool not allowed in desktop_script: ' + String(tool)); if (!Array.isArray(st.allow) || st.allow.length === 0) throw notListed(String(tool)); if (has) { await judgeId(a.window_id); st.lastTarget = a.window_id; return; } if (TARGET.some((k) => a[k] !== undefined && a[k] !== null)) throw notListed(String(tool) + ' needs a window_id'); if (st.lastTarget === null || st.lastTarget === undefined) throw new Error(" + JSON.stringify(TOP_HINT) + "); await judgeId(st.lastTarget); };",
	"const gcNote = (msg) => { if (!st.noted) { st.noted = true; console.log(msg); } };",
	"st.gcPause = async () => { const ch = st.channel; if (!ch) { gcNote(" + JSON.stringify(NO_CHANNEL_NOTE) + "); return; } let heartbeat = false; for (;;) { const manual = ch.paused(); let reply; try { reply = await ch.query({ op: 'check', wait: heartbeat, manual, pill: !!st.pillShown }); } catch (err) { reply = { ok: false, error: String((err && err.message) || err) }; } if (!reply || typeof reply !== 'object') reply = { ok: false, error: 'bad reply' }; if (reply.ok === false) gcNote('takeover pause unavailable: ' + String(reply.error || 'no answer')); const takeover = reply.ok !== false && reply.remaining > 0; if (!manual && !takeover) return; if (Date.now() >= st.deadline) throw new Error('paused by the user; run the script again'); heartbeat = true; await sleep(200); } };",
	"const ELEMENT_KEYS = ['element_index', 'element_identifier', 'role', 'name'];",
	"const ROUTE_KEY = /^(enter|return|kp_enter|space| )$/i;",
	"const POINTER_TOOLS = new Set(['click', 'scroll', 'drag']);",
	"const hasSet = (a, keys) => keys.some((k) => a[k] !== undefined && a[k] !== null);",
	"const ATSPI_CLICK = new Set(['click', 'press', 'toggle']);",
	"const plainClick = (a) => (a.button === undefined || a.button === null || lc(a.button) === 'left') && (a.click_count === undefined || a.click_count === null || Number(a.click_count) === 1);",
	"const cachedNode = (a) => { if (hasSet(a, ['object_ref']) || a.element_index === undefined || a.element_index === null) return null; const id = hasSet(a, ['snapshot_id']) ? a.snapshot_id : st.latestSnap; const list = st.snaps[id]; return list ? (list.find((n) => !!n && Number(n.index) === Number(a.element_index)) || null) : null; };",
	"const atSpiClick = (a) => { if (!plainClick(a)) return false; const n = cachedNode(a); if (!n || !Array.isArray(n.actions) || n.actions.length === 0) return false; const first = n.actions[0]; return ATSPI_CLICK.has(lc(first && typeof first === 'object' ? first.name : first)); };",
	"const routeOf = (tool, a) => { if (a.delivery === 'focus') return 'focus'; const elem = hasSet(a, ELEMENT_KEYS); const coords = hasSet(a, [tool === 'drag' ? 'start_x' : 'x']); if (tool === 'set_value' || tool === 'perform_action') return elem ? 'atspi' : 'focus'; if (tool === 'click' && (elem || hasSet(a, ['object_ref'])) && !coords) return atSpiClick(a) ? 'atspi' : 'focus'; if (tool === 'type_text' && elem) return 'element'; if (tool === 'press_key' && elem) return ROUTE_KEY.test(String(a.key)) ? 'element' : 'focus'; if (POINTER_TOOLS.has(tool) && coords && !elem && hasSet(a, ['window_id'])) return 'pointer'; return 'focus'; };",
	"const bgOf = (reply) => (reply && typeof reply === 'object' && reply.background && typeof reply.background === 'object' ? reply.background : null);",
	"const bgUsed = (reply) => { const b = bgOf(reply); return !!b && b.used === true; };",
	"const bgNotice = (reply) => { const b = bgOf(reply); return !!b && b.used !== true && b.retry_to_continue === true; };",
	"st.why = null;",
	"st.noRoute = false;",
	"st.note = (tool, why) => console.log(" + JSON.stringify(FOCUS_MARK) + " + tool + '|' + (st.why || why));",
	"st.plain = (args) => { if (!args || typeof args !== 'object' || args.delivery === undefined) return args; const out = Object.assign({}, args); delete out.delivery; return out; };",
	"st.withWhy = async (text, fn) => { const prev = st.why; st.why = text; try { return await fn(); } finally { st.why = prev; } };",
	"st.focusNow = async () => { const cur = await st.origCall('focused_window', {}); return cur && cur.focused_window ? cur.focused_window : null; };",
	"st.focusedId = async () => { const w = await st.focusNow(); return w ? w.window_id : null; };",
	"st.pauseIfFocused = async (wid) => { if ((await st.focusedId()) === wid) await st.gcPause(); };",
	"st.gcFocus = async (wid, tool, why) => { if ((await st.focusedId()) === wid) { st.known = wid; return; } st.note(tool, why); await st.origCall('activate_window', { window_id: wid }); const after = await st.origCall('focused_window', {}); if (!(after && after.focused_window && after.focused_window.window_id === wid)) throw new Error('could not focus the window the script targets (focus not verified); no input sent'); st.known = wid; };",
	"st.focusThenSend = async (wid, tool, args, options, why) => { await st.gcFocus(wid, tool, why); return st.origCall(tool, st.plain(args), options); };",
	"st.routeFirst = async (kind, target, tool, a, args, options) => { const before = kind === 'pointer' ? await st.focusedId() : null; if (kind === 'element' && st.noRoute) await st.gcPause(); const reply = await st.origCall(tool, Object.assign({}, a, { delivery: 'background' }), options); if (bgUsed(reply)) { if (kind === 'pointer') { const after = await st.focusedId(); if (after !== before) st.note(tool, 'pen tap gives the window focus'); st.known = after; } return reply; } st.noRoute = true; if (!bgNotice(reply)) { st.known = await st.focusedId(); st.note(tool, 'sent with focus, no background route'); return reply; } if (kind === 'element') await st.gcPause(); return st.focusThenSend(target, tool, args, options, 'no background route'); };",
	"st.focusedInput = async (target, tool, a, args, options) => { const why = tool === 'activate_window' ? 'script asked for focus' : tool === 'click' && (hasSet(a, ELEMENT_KEYS) || hasSet(a, ['object_ref'])) ? 'element click uses the pointer' : hasSet(a, ELEMENT_KEYS) ? 'no background route' : (tool === 'press_key' || tool === 'type_text') ? 'keys need the focus' : 'input needs the focus'; await st.gcFocus(target, tool, why); return st.origCall(tool, st.plain(args), options); };",
	"st.inputCall = async (tool, args, options) => { const a = args && typeof args === 'object' ? args : {}; const target = (a.window_id !== undefined && a.window_id !== null) ? a.window_id : st.lastTarget; const kind = routeOf(tool, a); if (kind === 'atspi' || kind === 'element') await st.pauseIfFocused(target); else await st.gcPause(); const began = Date.now() / 1000; try { if (kind === 'atspi') return await st.origCall(tool, st.plain(args), options); if (kind === 'element' || kind === 'pointer') return await st.routeFirst(kind, target, tool, a, args, options); return await st.focusedInput(target, tool, a, args, options); } finally { if (st.channel) st.channel.span(began, Date.now() / 1000); } };",
	"st.noteList = (res) => { if (!st.baseline) st.baseline = ((res && res.windows) || []).map((x) => x.window_id); return res; };",
	"st.listWindows = async () => st.noteList(await st.origCall('list_windows', {}));",
	"const TREE_READS = new Set(['get_app_state', 'get_tree_page']);",
	"const SNAP_KEEP = 4;",
	"st.snaps = {};",
	"st.snapIds = [];",
	"st.latestSnap = null;",
	"st.keepTree = (tool, args, reply) => { const r = reply && typeof reply === 'object' ? reply : {}; const list = Array.isArray(r.accessibility_tree) ? r.accessibility_tree : (Array.isArray(r.nodes) ? r.nodes : null); if (!list) return; const a = args && typeof args === 'object' ? args : {}; const id = tool === 'get_app_state' ? r.snapshot_id : (hasSet(a, ['snapshot_id']) ? a.snapshot_id : (r.snapshot_id !== undefined ? r.snapshot_id : st.latestSnap)); if (id === undefined || id === null) return; if (!st.snaps[id]) { st.snaps[id] = []; st.snapIds.push(id); while (st.snapIds.length > SNAP_KEEP) delete st.snaps[st.snapIds.shift()]; } st.snaps[id] = st.snaps[id].concat(list); if (tool === 'get_app_state') st.latestSnap = id; };",
	"const oneLine = (s) => String(s === undefined || s === null ? '' : s).replace(/\\s+/g, ' ').trim();",
	"st.begin = async () => { st.known = undefined; st.keep = !!(st.plan && st.plan.keep); let now = null; try { now = await st.focusNow(); st.known = now ? now.window_id : null; } catch (e) { now = null; } try { await st.listWindows(); } catch (e) { } const base = st.plan && st.plan.baseline; st.rec = base ? { window_id: base.window_id, title: base.title } : (now ? { window_id: now.window_id, title: now.title } : null); };",
	"st.end = async () => { const note = (text) => console.log(" + JSON.stringify(NOTE_MARK) + " + text); try { const now = await st.focusNow(); if (!now) return; if (st.known !== undefined && now.window_id !== st.known) console.log(" + JSON.stringify(FOCUS_MOVED_MARK) + " + oneLine(now.title || now.app_id || 'unknown window')); if (st.keep || !st.rec || now.window_id === st.rec.window_id) return; const name = oneLine(st.rec.title || st.rec.window_id); const list = ((await st.origCall('list_windows', {})) || {}).windows || []; if (!list.some((w) => w.window_id === st.rec.window_id)) { note('focus not given back: \"' + name + '\" is gone'); return; } const ours = listed(now) || !!st.dlgOk[now.window_id] || (Array.isArray(st.baseline) && st.baseline.indexOf(now.window_id) < 0) || list.some((w) => w.window_id !== now.window_id && listed(w) && sameAppAs(w, now)); if (!ours) { note('focus not given back: \"' + oneLine(now.title || now.app_id || 'unknown window') + '\" has it, and the run did not put it there'); return; } await st.origCall('activate_window', { window_id: st.rec.window_id }); const after = await st.focusNow(); if (after && after.window_id === st.rec.window_id) { st.known = st.rec.window_id; note('focus given back to \"' + name + '\"'); } else note('could not give the focus back to \"' + name + '\" (focus not verified)'); } catch (err) { note('could not give the focus back: ' + oneLine((err && err.message) || err)); } };",
	"d.call = async (tool, args, options) => { await gate(tool, args); if (READ.has(tool)) { if (tool === 'screenshot') return st.rawShot(args, options); const reply = await st.origCall(tool, args, options); if (tool === 'list_windows') st.noteList(reply); if (TREE_READS.has(tool)) st.keepTree(tool, args, reply); return reply; } return st.inputCall(tool, args, options); };",
];

/**
 * Terminal guard (KDE_AGENT_ALLOW_TERMINAL unset): refuses terminal windows on every path. A terminal handle's
 * methods throw, but its text (String(handle), a regex test) is its title: a scan of the window list reads it, and runs on.
 */
const TERMINAL_LINES = [
	"const refuse = (w) => { if (isTerm(w)) throw new Error(OFF + ' (' + (w.app_id || w.wm_class || 'unknown app') + ')'); return w; };",
	"const shield = (w) => !isTerm(w) ? w : new Proxy(w, { get: (t, p) => (p === Symbol.toPrimitive || p === 'toString' || p === 'valueOf') ? () => String(t.title || '') : (typeof t[p] === 'function' && p !== 'toJSON') ? () => { throw new Error(OFF); } : t[p] });",
	"const origWindow = d.window.bind(d), origWindows = d.windows.bind(d), origFocused = d.focused.bind(d);",
	"d.window = async (q) => refuse(await origWindow(q));",
	"if (typeof d.app === 'function') d.app = async (q) => refuse(await origWindow(q));",
	"if (typeof d.getWindow === 'function') d.getWindow = async (q) => refuse(await origWindow(q));",
	"d.windows = async () => (await origWindows()).map(shield);",
	"d.focused = async () => shield(await origFocused());",
];

function guardLines(guardTerminals: boolean, windows: string[], limitMs: number, pillShown: boolean, focus: FocusPlan): string[] {
	return [
		"const d = g.desktop;",
		"if (!d || typeof d.window !== 'function' || typeof d.windows !== 'function' || typeof d.focused !== 'function' || typeof d.call !== 'function') throw new Error('desktop API missing: guard not installed');",
		"if (!d.__gcState) Object.defineProperty(d, '__gcState', { value: { allow: null, origCall: d.call.bind(d) } });",
		"const st = d.__gcState;",
		`st.allow = ${JSON.stringify(windows)};`,
		"st.lastTarget = null; st.noted = false; st.baseline = null; st.dlgOk = {};",
		`st.plan = ${JSON.stringify({ baseline: focus.baseline ? { window_id: focus.baseline.window_id, title: focus.baseline.title } : null, keep: focus.keep })};`,
		"st.sent = []; st.sendFile = (file) => { const f = String(file); st.sent.push(f); console.log(" + JSON.stringify(SEND_MARK) + " + f); };",
		`st.deadline = Date.now() + ${Math.max(0, Math.round(limitMs) - PAUSE_BUDGET_RESERVE_MS)};`,
		// The takeover countdown goes to the island only for an agent run (or a terminal session with KDE_AGENT_PILL=on).
		`st.pillShown = ${pillShown ? "true" : "false"};`,
		"if (!st.channel && typeof __gcChannel !== 'undefined') st.channel = __gcChannel;",
		"try { delete globalThis.__gcChannel; } catch (e) { }",
		`const GUARD_TERM = ${guardTerminals ? "true" : "false"};`,
		"const OFF = 'terminal windows are off limits';",
		"const TERM = /konsole|kitty|alacritty|foot|wezterm|gnome-terminal|xterm/i;",
		"const isTerm = (w) => !!w && (TERM.test((w.app_id || '') + ' ' + (w.wm_class || '')) || /konsole/i.test(String(w.title || '')));",
		...IDENTITY_LINES,
		"if (!d.__gcChoke) {",
		"Object.defineProperty(d, '__gcChoke', { value: true });",
		...GATE_LINES,
		"}",
		"if (GUARD_TERM && !d.__gcGuard) {",
		"Object.defineProperty(d, '__gcGuard', { value: true });",
		...TERMINAL_LINES,
		"}",
	];
}

/** A window as the focus give-back sees it. */
export interface WindowRef {
	window_id: number;
	title?: string;
}

/**
 * The focus give-back of a run: the window the focus goes back to (null: the window that has the focus when
 * the run starts), and keep_focus (true: no give-back).
 */
export interface FocusPlan {
	baseline: WindowRef | null;
	keep: boolean;
}

export const NO_FOCUS_PLAN: FocusPlan = { baseline: null, keep: false };

/**
 * The prelude as one line of JavaScript, ready to put in front of a script.
 * `windows` is the allow-list for this call: titles or app ids, already validated.
 * `limitMs` is the REPL timeout of this call: the takeover pause must leave room for the script.
 * `shotDir` is where shot and changed write their files (the extension makes it per run).
 * `focus` is the focus give-back plan of this run (see FocusPlan).
 * The helper library (desktop-helpers.ts) comes after the guard lines, so its input goes
 * through the same allow-list and takeover gate.
 */
export function buildPrelude(
	guardTerminals: boolean,
	windows: string[],
	limitMs: number = REPL_MAX_MS,
	shotDir: string = shotDirFor(),
	pillShown: boolean = islandWanted(),
	focus: FocusPlan = NO_FOCUS_PLAN,
): string {
	const shots = [`const SHOT_DIR = ${JSON.stringify(shotDir)};`];
	return ";" + [...PRELUDE_CORE, ...guardLines(guardTerminals, windows, limitMs, pillShown, focus), ...shots, ...helperLines()].join(" ") + " })();";
}

/**
 * The user's code as the run sends it: the focus begins and ends the run around it. The finally runs on
 * success and on error. The code stays on the prelude's first line, so the line numbers do not move. Top-level
 * const and let of the code are block-scoped here: they do not persist to the next run.
 */
export function runBody(code: string): string {
	return `try { await desktop.__gcState.begin(); ${code}\n} finally { await desktop.__gcState.end(); }`;
}

// ---------------------------------------------------------------------------
// REPL client: one computer-use-linux process, JSON-RPC over stdio.
// ---------------------------------------------------------------------------

export interface ReplImage {
	data: string;
	mimeType: string;
}

export interface ReplOutcome {
	ok: boolean;
	value?: unknown;
	logs: string[];
	error?: string;
	elapsedMs?: number;
	timedOut: boolean;
	images: ReplImage[];
	/** Files the run sent (shot, show, a raw screenshot), in order. The marker lines are not in `logs`. */
	sent: string[];
	/** The window activations of the run, each "<tool>|<reason>". Undefined when the run did not report (a timeout, a transport error). */
	focus?: string[];
	/** The title of the window the app moved the focus to, with no note of the run. Undefined when there was no such move. */
	focusMoved?: string;
	/** Result notes of the run: the focus give-back ("focus given back to ...", "could not give the focus back ..."). */
	notes?: string[];
}

interface Reply {
	id?: number;
	result?: { content?: unknown; isError?: boolean };
	error?: { message?: string };
}

export interface ReplOptions {
	/** Program to run as `<command> mcp`. Read at each spawn. */
	command: () => string;
	/** Spawn function; tests replace it. */
	spawnFn?: (command: string, args: string[], options: SpawnOptions) => ChildProcess;
	/** Time the host waits past the REPL timeout before it stops the process. */
	graceMs?: number;
}

export class DesktopRepl {
	private readonly options: ReplOptions;
	private child: ChildProcess | null = null;
	private ready: Promise<void> | null = null;
	private chain: Promise<unknown> = Promise.resolve();
	private nextId = 1;
	private waiters = new Map<number, (reply: Reply) => void>();
	private buffer = "";
	private stderrTail = "";
	private lastExit = "desktop process is not running";
	private disposed = false;
	private readonly onProcessExit = (): void => this.kill("pi is exiting");

	constructor(options: ReplOptions) {
		this.options = options;
	}

	/** Run one script. Calls queue up: at most one is in flight. Never rejects. */
	run(code: string, timeoutMs: number, signal?: AbortSignal): Promise<ReplOutcome> {
		if (this.disposed) return Promise.resolve(failure("the pi session ended; no desktop process is running"));
		const next = this.chain.then(() => this.exec(code, timeoutMs, signal));
		this.chain = next.catch(() => undefined);
		return next;
	}

	/** Stop the process. A call in flight fails with `reason`. */
	dispose(reason: string): void {
		this.disposed = true;
		this.kill(reason);
		process.removeListener("exit", this.onProcessExit);
	}

	private async exec(code: string, timeoutMs: number, signal?: AbortSignal): Promise<ReplOutcome> {
		if (signal?.aborted) return failure("cancelled before it started");
		if (this.disposed) return failure("the pi session ended; no desktop process is running");
		const replMs = Math.min(REPL_MAX_MS, Math.max(REPL_MIN_MS, Math.round(timeoutMs)));
		let child: ChildProcess;
		try {
			child = await this.ensureReady();
		} catch (err) {
			return failure(`desktop process did not start: ${errorText(err)}`);
		}
		const id = this.nextId++;
		let timer: ReturnType<typeof setTimeout> | undefined;
		let onAbort: (() => void) | undefined;
		const reply = await new Promise<Reply | "timeout">((resolve) => {
			this.waiters.set(id, (r) => resolve(r));
			timer = setTimeout(() => {
				if (this.waiters.delete(id)) resolve("timeout");
			}, replMs + (this.options.graceMs ?? HOST_GRACE_MS));
			if (signal) {
				onAbort = () => this.kill("cancelled by the user");
				signal.addEventListener("abort", onAbort, { once: true });
			}
			this.write(child, {
				jsonrpc: "2.0",
				id,
				method: "tools/call",
				params: { name: "js", arguments: { code, timeout_ms: replMs } },
			});
		});
		clearTimeout(timer);
		if (signal && onAbort) signal.removeEventListener("abort", onAbort);
		if (reply === "timeout") {
			this.kill("no answer from the desktop process");
			return {
				...failure(`timeout: the desktop process did not answer within ${Math.round(replMs / 1000)} s; it was stopped and restarts on the next call`),
				timedOut: true,
			};
		}
		return parseReply(reply);
	}

	private async ensureReady(): Promise<ChildProcess> {
		if (!this.child) {
			const child = this.start();
			this.ready = this.handshake(child);
			this.ready.catch(() => undefined);
		}
		const child = this.child;
		const ready = this.ready;
		if (!child || !ready) throw new Error(this.lastExit);
		await ready;
		if (this.child !== child) throw new Error(this.lastExit);
		return child;
	}

	private start(): ChildProcess {
		const command = this.options.command();
		const spawnFn = this.options.spawnFn ?? spawn;
		const env = { ...process.env, COMPUTER_USE_LINUX_REPL_ONLY: "1" };
		const child = spawnFn(command, ["mcp"], { env, stdio: ["pipe", "pipe", "pipe"] });
		this.buffer = "";
		this.stderrTail = "";
		this.child = child;
		child.stdout?.setEncoding("utf8");
		child.stdout?.on("data", (chunk: string) => this.onData(child, chunk));
		child.stderr?.setEncoding("utf8");
		child.stderr?.on("data", (chunk: string) => {
			this.stderrTail = (this.stderrTail + chunk).slice(-STDERR_CHARS);
		});
		// EPIPE after the process exits: the exit handler reports it.
		child.stdin?.on("error", () => undefined);
		child.on("error", (err) => this.gone(child, `could not run ${command}: ${err.message}`));
		child.on("exit", (code, signal) => this.gone(child, `desktop process exited (${signal ?? `code ${code}`})`));
		process.removeListener("exit", this.onProcessExit);
		process.on("exit", this.onProcessExit);
		return child;
	}

	private async handshake(child: ChildProcess): Promise<void> {
		const reply = await new Promise<Reply | "timeout">((resolve) => {
			const id = this.nextId++;
			const timer = setTimeout(() => {
				if (this.waiters.delete(id)) resolve("timeout");
			}, INIT_TIMEOUT_MS);
			this.waiters.set(id, (r) => {
				clearTimeout(timer);
				resolve(r);
			});
			this.write(child, {
				jsonrpc: "2.0",
				id,
				method: "initialize",
				params: { protocolVersion: PROTOCOL_VERSION, capabilities: {}, clientInfo: { name: "pi-kde-agent", version: "1" } },
			});
		});
		if (reply === "timeout") {
			this.kill("initialize timed out");
			throw new Error("initialize timed out");
		}
		if (reply.error) {
			const message = reply.error.message ?? "initialize failed";
			this.kill(message);
			throw new Error(message);
		}
		this.write(child, { jsonrpc: "2.0", method: "notifications/initialized" });
	}

	private write(child: ChildProcess, message: unknown): void {
		child.stdin?.write(`${JSON.stringify(message)}\n`);
	}

	private onData(child: ChildProcess, chunk: string): void {
		if (this.child !== child) return;
		this.buffer += chunk;
		let newline = this.buffer.indexOf("\n");
		while (newline >= 0) {
			const line = this.buffer.slice(0, newline).trim();
			this.buffer = this.buffer.slice(newline + 1);
			newline = this.buffer.indexOf("\n");
			if (!line) continue;
			let reply: Reply;
			try {
				reply = JSON.parse(line) as Reply;
			} catch {
				continue; // not JSON-RPC: ignore
			}
			if (typeof reply.id !== "number") continue; // notification
			const waiter = this.waiters.get(reply.id);
			if (waiter) {
				this.waiters.delete(reply.id);
				waiter(reply);
			}
		}
	}

	/** The process is gone: fail every waiter, so the next call starts a new one. */
	private gone(child: ChildProcess, reason: string): void {
		if (this.child !== child) return;
		this.child = null;
		this.ready = null;
		const tail = this.stderrTail.trim();
		this.lastExit = tail ? `${reason}: ${tail}` : reason;
		const waiters = [...this.waiters.values()];
		this.waiters.clear();
		for (const waiter of waiters) waiter({ error: { message: this.lastExit } });
	}

	private kill(reason: string): void {
		const child = this.child;
		if (!child) return;
		this.gone(child, reason);
		try {
			child.kill();
		} catch {
			// already gone
		}
		const force = setTimeout(() => {
			try {
				child.kill("SIGKILL");
			} catch {
				// already gone
			}
		}, 3_000);
		force.unref?.();
		child.once("exit", () => clearTimeout(force));
	}
}

function failure(error: string): ReplOutcome {
	return { ok: false, error, logs: [], timedOut: TIMEOUT_RE.test(error), images: [], sent: [] };
}

const FOCUS_SHOWN = 6;

/**
 * The focus line of a run: "focus: not taken", or "focus taken N times: <tool> (<reason>), ..." (at most six items).
 * `moved` is the title of a window the app moved the focus to, with no note of the run: it is added as
 * `focus moved to "<title>" by the app` (after the activations, if any). An undefined `entries` means the run
 * did not report its focus data.
 */
export function focusLine(entries: string[] | undefined, moved?: string): string {
	if (entries === undefined) return "focus: not reported (the run stopped before it finished)";
	const items = entries.map((entry) => {
		const cut = entry.indexOf("|");
		return cut < 0 ? entry : `${entry.slice(0, cut)} (${entry.slice(cut + 1)})`;
	});
	const shown = items.slice(0, FOCUS_SHOWN);
	const more = items.length > shown.length ? `, +${items.length - shown.length} more` : "";
	const taken = entries.length === 0 ? null : `focus taken ${entries.length} ${entries.length === 1 ? "time" : "times"}: ${shown.join(", ")}${more}`;
	const movedText = moved === undefined ? null : `focus moved to "${moved}" by the app`;
	if (taken && movedText) return `${taken}; ${movedText}`;
	return taken ?? movedText ?? "focus: not taken";
}

export type KeepFocusParse = { ok: true; keep: boolean } | { ok: false; error: string };

/** Check the `keep_focus` parameter: absent is false. Anything but true or false is refused. */
export function parseKeepFocus(value: unknown): KeepFocusParse {
	if (value === undefined) return { ok: true, keep: false };
	if (typeof value !== "boolean") return { ok: false, error: "keep_focus must be true or false." };
	return { ok: true, keep: value };
}

function errorText(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

function stringLogs(logs: unknown): string[] {
	return Array.isArray(logs) ? logs.map((line) => String(line)) : [];
}

/** Takes the send, focus and note markers out of the log lines: each send marker names a file the run sent, each focus marker one activation. */
function splitMarks(logs: unknown): { logs: string[]; sent: string[]; focus: string[]; focusMoved?: string; notes: string[] } {
	const kept: string[] = [];
	const sent: string[] = [];
	const focus: string[] = [];
	const notes: string[] = [];
	let focusMoved: string | undefined;
	for (const line of stringLogs(logs)) {
		const text = line.trim();
		if (text.startsWith(SEND_MARK)) sent.push(text.slice(SEND_MARK.length));
		else if (text.startsWith(FOCUS_MARK)) focus.push(text.slice(FOCUS_MARK.length));
		else if (text.startsWith(FOCUS_MOVED_MARK)) focusMoved = text.slice(FOCUS_MOVED_MARK.length);
		else if (text.startsWith(NOTE_MARK)) notes.push(text.slice(NOTE_MARK.length));
		else kept.push(line);
	}
	return { logs: kept, sent, focus, focusMoved, notes };
}

/** Turn one JSON-RPC reply of the `js` tool into an outcome. Exported for tests. */
export function parseReply(reply: Reply): ReplOutcome {
	if (reply.error) return failure(reply.error.message ?? "desktop process error");
	const result = reply.result ?? {};
	const blocks: unknown[] = Array.isArray(result.content) ? result.content : [];
	const texts = blocks.filter(isBlock("text")).map((b) => String(b.text ?? ""));
	const images: ReplImage[] = blocks
		.filter(isBlock("image"))
		.filter((b) => typeof b.data === "string")
		.slice(0, MAX_IMAGES)
		.map((b) => ({ data: String(b.data), mimeType: typeof b.mimeType === "string" ? b.mimeType : "image/png" }));
	const text = texts.join("\n");

	let payload: Record<string, unknown> | undefined;
	try {
		const parsed: unknown = JSON.parse(text);
		if (parsed && typeof parsed === "object") payload = parsed as Record<string, unknown>;
	} catch {
		payload = undefined;
	}
	if (payload && typeof payload.ok === "boolean") {
		const ok = payload.ok === true && result.isError !== true;
		const error = ok ? undefined : String(payload.error || "script failed");
		const { logs, sent, focus, focusMoved, notes } = splitMarks(payload.logs);
		return {
			ok,
			value: payload.value,
			logs,
			sent,
			focus,
			focusMoved,
			notes,
			error,
			elapsedMs: typeof payload.elapsed_ms === "number" ? payload.elapsed_ms : undefined,
			timedOut: !ok && TIMEOUT_RE.test(error ?? ""),
			images,
		};
	}
	// Plain text: the REPL's own timeout message, or a transport problem.
	const raw = text.trim() || "the desktop process sent an empty reply";
	return { ok: false, error: raw, logs: [], timedOut: TIMEOUT_RE.test(raw), images, sent: [] };
}

function isBlock(type: string): (block: unknown) => block is Record<string, unknown> {
	return (block): block is Record<string, unknown> =>
		!!block && typeof block === "object" && (block as Record<string, unknown>).type === type;
}

// ---------------------------------------------------------------------------
// Result for the model
// ---------------------------------------------------------------------------

function clip(text: string, max: number): string {
	return text.length <= max ? text : `${text.slice(0, max)}... [truncated, ${text.length} chars in total]`;
}

/**
 * The REPL reports a syntax error with a stack and the source line. That line
 * holds the prelude in front of the user's code, so cut the prelude out and
 * drop the stack frames before the model sees the text.
 */
export function tidyError(text: string, prelude = ""): string {
	const shown = prelude ? text.split(prelude).join("[kde-agent prelude] ") : text;
	const lines = shown
		.split("\n")
		.filter((line) => !/^\s+at /.test(line)) // stack frames
		.filter((line) => !/^\S+:\d+$/.test(line)) // the REPL's file header, e.g. repl.mjs:2
		.filter((line) => !/^\s*\^*\s*$/.test(line)); // caret rows and blank lines
	return clip(lines.join("\n").trim(), ERROR_CHARS);
}

const AWAIT_HINT = "hint: most likely a missing await (find, findAll, waitFor, window, windows, focused and click return promises), or win.title called as a method (it is a property). Run `return desktop.help()` to see the API.";
const UNAWAITED_HINT = "hint: a desktop call was not awaited. Await every desktop call. Run `return desktop.help()` to see the API.";
const TYPE_ERROR_RE = /TypeError|is not a function|is not iterable|Cannot read propert(?:y|ies) of (?:undefined|null)/;
const UNAWAITED_RE = /ended before pending desktop RPC completed/;
const NO_WINDOW_RE = /No matching window found/;
const NO_WINDOW_HINT = "hint: use waitWindow('part of the title or app id'); desktop.window() needs an exact match";

/** One line that names the likely cause of a script error, or undefined. */
export function hintFor(error: string, logs: string[]): string | undefined {
	if (NO_WINDOW_RE.test(error)) return NO_WINDOW_HINT;
	if (TYPE_ERROR_RE.test(error)) return AWAIT_HINT;
	if (UNAWAITED_RE.test(error) || logs.some((line) => UNAWAITED_RE.test(line))) return UNAWAITED_HINT;
	return undefined;
}

// ---------------------------------------------------------------------------
// Recipe tips: one line when a run writes by hand a step that a helper does (desktop-helpers.ts).
// ---------------------------------------------------------------------------

export const SAVE_TIP = "tip: saveAs(win, '/path/file') does the whole save dialog (8 s); use it instead of own steps.";
export const RENAME_TIP = "tip: dolphinRename(win, 'old.txt', 'new.txt') renames one file and checks the new name; use it instead of F2 steps.";
export const NEW_FOLDER_TIP = "tip: dolphinNewFolder(win, 'name') makes a folder and checks it; use it instead of Ctrl+Shift+N steps.";
export const CLOSE_TIP = "tip: Ctrl+W closes a tab or document, not always the window; check that the window_id is gone from desktop.windows(), and use Ctrl+Q to quit an app you started.";

const SAVE_KEYS = /(?:ctrl|control)\s*\+\s*s(?![a-z])|['"](?:ctrl|control)['"]\s*,\s*['"]s['"]/i;
const SAVE_DIALOG = /['"][^'"]*save file[^'"]*['"]|(?:waitWindow|dialog)\(\s*(?:['"]save|\/save)/i;
const F2_KEY = /['"]F2['"]/;
const RENAME_TARGET = /dolphin|cul-test/i;
const NEW_FOLDER_KEYS = /(?:ctrl|control)\s*\+\s*shift\s*\+\s*n(?![a-z])|['"](?:ctrl|control)['"]\s*,\s*['"]shift['"]\s*,\s*['"]n['"]/i;
const CLOSE_KEYS = /(?:ctrl|control)\s*\+\s*w(?![a-z])|['"](?:ctrl|control)['"]\s*,\s*['"]w['"]/i;

/**
 * The one tip for a run, or undefined. It reads the user's code and the windows list, never the prelude.
 * A helper named in the code means no tip for it: saveAs, dolphinRename, dolphinNewFolder. The order is
 * save, rename, new folder, close, and a run gets at most one line.
 */
export function recipeTip(code: string, windows: string[] = []): string | undefined {
	if (!/\bsaveAs\s*\(/.test(code) && (SAVE_KEYS.test(code) || SAVE_DIALOG.test(code))) return SAVE_TIP;
	if (!/\bdolphinRename\s*\(/.test(code) && F2_KEY.test(code) && RENAME_TARGET.test(`${code} ${windows.join(" ")}`)) return RENAME_TIP;
	if (!/\bdolphinNewFolder\s*\(/.test(code) && NEW_FOLDER_KEYS.test(code)) return NEW_FOLDER_TIP;
	if (CLOSE_KEYS.test(code)) return CLOSE_TIP;
	return undefined;
}

/**
 * The text the model reads: the error first, then value, logs and a count of screenshots the
 * REPL attached (those are not sent; see readShown). `notes` are the lines readShown adds.
 */
export function formatOutcome(outcome: ReplOutcome, timeoutS: number, prelude = "", notes: string[] = []): string {
	const lines: string[] = [];
	let error = "";
	if (outcome.ok) {
		lines.push(outcome.elapsedMs === undefined ? "ok" : `ok (${outcome.elapsedMs} ms)`);
		if (outcome.value !== undefined) lines.push(`value: ${clip(JSON.stringify(outcome.value, showReplacer) ?? "null", VALUE_CHARS)}`);
	} else {
		error = tidyError(outcome.error ?? "script failed", prelude);
		const shown = outcome.timedOut && !error.startsWith("timeout") ? `timeout (${timeoutS} s): ${error}` : error;
		lines.push(`ERROR: ${shown}`);
		if (outcome.elapsedMs !== undefined) lines.push(`elapsed: ${outcome.elapsedMs} ms`);
	}
	const hint = hintFor(error, outcome.logs);
	if (hint) lines.push(hint);
	if (outcome.logs.length > 0) lines.push(`logs:\n${clip(outcome.logs.join("\n"), LOG_CHARS)}`);
	if (outcome.images.length > 0) lines.push(`${outcome.images.length} screenshot(s) from the REPL not sent: use shot() or show(file)`);
	lines.push(...notes);
	return lines.join("\n");
}

// ---------------------------------------------------------------------------
// Screenshot files (shot, changed) and the images a run sends back (show).
// ---------------------------------------------------------------------------

/** The marker show(file) returns; the key is never a page value. */
const SHOW_KEY = "__gcShow";
/** The log line a script writes for each file it sends (shot, show, a raw screenshot). Taken out of the logs. */
export const SEND_MARK = "__gcSend:";
/** Images one run may send. The rest are named in a note. */
/** Images one run may send: the last ones it sent (see lastShown). */
const MAX_SHOWN = 3;
/** Largest image show() sends. A shot at scale 1 of a big window can pass this: use scale. */
export const MAX_SHOWN_BYTES = 3 * 1024 * 1024;
/** Screenshot files older than this are removed when a run starts. */
export const SHOT_KEEP_MS = 30 * 60 * 1000;
const SHOW_MIME: Record<string, string> = { ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png" };

/** The folder for screenshot files: <state dir>/shots, the same folder the pixel watcher may read. */
export function shotDirFor(stateDir: string = PAUSE_FLAG_DIR): string {
	return join(stateDir, "shots");
}

/**
 * The pictures of `kde-agent shot` (agent/screen.py: shot-<ms>.jpg; older builds also wrote press-<ms>.jpg). They share
 * this folder when the state dir is the pill dir (the default, /tmp/kde-agent). A key press's picture is held in memory.
 */
export const SCREEN_PICTURE = /^(press|shot)-\d+\.(jpg|png)$/;

/** Make the folder (mode 0700) and remove old screenshot files from it. Best effort. */
export function prepareShotDir(dir: string, now: number = Date.now(), maxAgeMs: number = SHOT_KEEP_MS): void {
	mkdirSync(dir, { recursive: true, mode: 0o700 });
	for (const name of readdirSync(dir)) {
		// agent/screen.py keeps its own six of each kind: this cleanup leaves them.
		if (SCREEN_PICTURE.test(name)) continue;
		const path = join(dir, name);
		try {
			const info = lstatSync(path);
			if (info.isFile() && now - info.mtimeMs > maxAgeMs) rmSync(path, { force: true });
		} catch {
			// gone already, or not ours to touch: leave it
		}
	}
}

/** The files show() asked for in a script's value, in order, found up to depth 4. */
export function shownFiles(value: unknown, depth = 0): string[] {
	if (depth > 4 || value === null || typeof value !== "object") return [];
	if (!Array.isArray(value)) {
		const file = (value as Record<string, unknown>)[SHOW_KEY];
		if (typeof file === "string") return [file];
	}
	const items = Array.isArray(value) ? value : Object.values(value as Record<string, unknown>);
	return items.flatMap((item) => shownFiles(item, depth + 1));
}

/** JSON replacer: a show() marker reads as "[image: file]" in the value text. */
function showReplacer(_key: string, value: unknown): unknown {
	if (value && typeof value === "object" && !Array.isArray(value) && typeof (value as Record<string, unknown>)[SHOW_KEY] === "string") {
		return `[image: ${(value as Record<string, string>)[SHOW_KEY]}]`;
	}
	return value;
}

function isUnder(path: string, root: string): boolean {
	return path === root || path.startsWith(root + sep);
}

/**
 * The files to send: each file once (its last place in the run), and only the last `max` of them.
 * `dropped` counts the earlier ones that are not sent.
 */
export function lastShown(files: string[], max: number = MAX_SHOWN): { files: string[]; dropped: number } {
	const seen = new Set<string>();
	const unique: string[] = [];
	for (let k = files.length - 1; k >= 0; k -= 1) {
		if (seen.has(files[k])) continue;
		seen.add(files[k]);
		unique.unshift(files[k]);
	}
	const kept = unique.slice(Math.max(0, unique.length - max));
	return { files: kept, dropped: unique.length - kept.length };
}

/**
 * The images to send back: the files show() named, read from the shots folder only. Any other
 * path, a missing file, a file over MAX_SHOWN_BYTES, or more than MAX_SHOWN files becomes a note.
 */
export function readShown(files: string[], dir: string): { images: ReplImage[]; notes: string[] } {
	const images: ReplImage[] = [];
	const notes: string[] = [];
	let root: string;
	try {
		root = realpathSync(dir);
	} catch {
		return { images, notes: files.length > 0 ? [`not sent: the shots folder ${dir} does not exist`] : [] };
	}
	for (const file of files) {
		const mime = SHOW_MIME[extname(file).toLowerCase()];
		if (!mime) {
			notes.push(`not sent: ${file} is not a .jpg or .png file`);
			continue;
		}
		let real: string;
		try {
			real = realpathSync(resolve(file));
		} catch {
			notes.push(`not sent: ${file} does not exist`);
			continue;
		}
		if (!isUnder(real, root)) {
			notes.push(`not sent: ${file} is outside the shots folder`);
			continue;
		}
		const info = statSync(real);
		if (!info.isFile() || info.size > MAX_SHOWN_BYTES) {
			notes.push(`not sent: ${file} is not a file under ${MAX_SHOWN_BYTES} bytes`);
			continue;
		}
		if (images.length >= MAX_SHOWN) {
			notes.push(`not sent: ${file} (at most ${MAX_SHOWN} images per run)`);
			continue;
		}
		images.push({ data: readFileSync(real).toString("base64"), mimeType: mime });
	}
	return { images, notes };
}

export function clampTimeoutS(value: unknown): number {
	const n = typeof value === "number" && Number.isFinite(value) ? value : DEFAULT_TIMEOUT_S;
	return Math.min(MAX_TIMEOUT_S, Math.max(1, n));
}

function resolveCommand(): string {
	return process.env.COMPUTER_USE_LINUX_BIN?.trim() || "computer-use-linux";
}

// ---------------------------------------------------------------------------
// Window allow-list: the `windows` parameter.
// ---------------------------------------------------------------------------

export const MAX_WINDOWS = 8;
const WINDOW_MIN_CHARS = 2;
const WINDOW_MAX_CHARS = 200;

export type WindowsParse = { ok: true; windows: string[] } | { ok: false; error: string };

/** Check the `windows` parameter. Entries are trimmed. Each must name one window. */
export function parseWindows(value: unknown): WindowsParse {
	if (value === undefined || value === null) {
		return { ok: false, error: `windows is required: give the titles or app ids of the windows the task names (1 to ${MAX_WINDOWS}).` };
	}
	if (!Array.isArray(value)) return { ok: false, error: `windows must be an array of 1 to ${MAX_WINDOWS} titles or app ids.` };
	if (value.length < 1 || value.length > MAX_WINDOWS) {
		return { ok: false, error: `windows needs 1 to ${MAX_WINDOWS} entries, got ${value.length}.` };
	}
	const windows: string[] = [];
	for (const entry of value) {
		const text = typeof entry === "string" ? entry.trim() : "";
		if (text.length === 0) return { ok: false, error: "windows: an empty string is refused. Give the title or app id of each window the task names." };
		if (text.length < WINDOW_MIN_CHARS) return { ok: false, error: `windows: "${text}" is too short to name one window (2+ characters).` };
		if (text.length > WINDOW_MAX_CHARS) return { ok: false, error: `windows: an entry is longer than ${WINDOW_MAX_CHARS} characters.` };
		if (!windows.includes(text)) windows.push(text);
	}
	return { ok: true, windows };
}

// ---------------------------------------------------------------------------
// Auto-await: a missing await on a desktop call is added before the run.
// The scan works on tokens, so strings, template literals, comments and regex
// literals are never changed. Each insertion is kept only when the code still
// compiles. Only text is inserted, never a line break, so line numbers stay right.
// ---------------------------------------------------------------------------

/** Desktop methods that return a promise: the desktop, window and element handles. */
const AWAIT_METHODS = new Set([
	"windows", "focused", "window", "getWindow", "find", "findAll", "waitFor", "click", "doubleClick", "rightClick",
	"focus", "activate", "type", "press", "hotkey", "key", "setValue", "performAction", "screenshot", "state",
	"summary", "tree", "scroll", "drag", "help",
	// the window-handle helpers (desktop-helpers.ts)
	"fill", "menu", "saveAs", "clickByName", "expectText", "shot", "look", "clickTree", "dolphinRename", "dolphinNewFolder", "typeInto", "focusAndCheck",
]);

/** The global helpers (desktop-helpers.ts) and prelude functions that return a promise. */
const AWAIT_HELPERS = new Set([
	"waitWindow", "clickByName", "fill", "menu", "saveAs", "shot", "changed", "expectText", "dialog", "focusAndCheck",
	"windowIds", "dolphinRename", "dolphinNewFolder", "typeInto", "look", "clickTree", "sleep", "waitUntil",
]);

/** Words after which a "(" or an operator starts a new expression (they do not end one). */
const NON_ENDING_WORDS = new Set([
	"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do", "else", "yield", "await",
	"if", "while", "for", "with", "switch", "catch", "function", "class", "const", "let", "var", "export", "import", "extends", "async",
]);

const PUNCTUATORS = [">>>=", "...", "===", "!==", "**=", "<<=", ">>=", ">>>", "&&=", "||=", "??=", "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**", "<<", ">>"];
const ID_START = /[A-Za-z_$\u0080-\uffff]/;
const ID_PART = /[\w$\u0080-\uffff]/;
const LINE_BREAK = /[\n\r\u2028\u2029]/;
/** Passes over the code: a fix can make another one possible (a chained call after a wrapped one). */
const AUTO_AWAIT_PASSES = 3;

interface Tok {
	t: "id" | "num" | "str" | "tpl" | "re" | "p";
	v: string;
	s: number;
	e: number;
	/** A line break sits between this token and the one before it. */
	nl: boolean;
}

interface Insert {
	pos: number;
	text: string;
}

interface Fix {
	line: number;
	label: string;
	inserts: Insert[];
}

const AsyncFunctionCtor = Object.getPrototypeOf(async function () {}).constructor as new (...args: string[]) => unknown;

/** True when the source parses as an async function body. Nothing runs. */
function compiles(src: string): boolean {
	try {
		new AsyncFunctionCtor(src);
		return true;
	} catch {
		return false;
	}
}

/** Index just past the closing quote of the string at i, or -1. */
function skipString(src: string, i: number): number {
	const quote = src[i];
	for (let j = i + 1; j < src.length; j += 1) {
		const c = src[j];
		if (c === "\\") j += 1;
		else if (c === quote) return j + 1;
		else if (c === "\n") return -1;
	}
	return -1;
}

/** Index just past the `}` that closes a template substitution whose code starts at i, or -1. */
function skipBraces(src: string, i: number): number {
	let depth = 1;
	for (let j = i; j < src.length; j += 1) {
		const c = src[j];
		if (c === "'" || c === '"') {
			const end = skipString(src, j);
			if (end < 0) return -1;
			j = end - 1;
		} else if (c === "`") {
			const end = skipTemplate(src, j);
			if (end < 0) return -1;
			j = end - 1;
		} else if (c === "/" && src[j + 1] === "/") {
			const nl = src.indexOf("\n", j);
			if (nl < 0) return -1;
			j = nl;
		} else if (c === "/" && src[j + 1] === "*") {
			const end = src.indexOf("*/", j + 2);
			if (end < 0) return -1;
			j = end + 1;
		} else if (c === "{") {
			depth += 1;
		} else if (c === "}") {
			depth -= 1;
			if (depth === 0) return j + 1;
		}
	}
	return -1;
}

/** Index just past the closing backtick of the template literal at i, or -1. Substitutions are skipped whole. */
function skipTemplate(src: string, i: number): number {
	for (let j = i + 1; j < src.length; j += 1) {
		const c = src[j];
		if (c === "\\") j += 1;
		else if (c === "`") return j + 1;
		else if (c === "$" && src[j + 1] === "{") {
			const end = skipBraces(src, j + 2);
			if (end < 0) return -1;
			j = end - 1;
		}
	}
	return -1;
}

/** Index just past the regex literal at i (flags included), or -1. */
function skipRegex(src: string, i: number): number {
	let inClass = false;
	for (let j = i + 1; j < src.length; j += 1) {
		const c = src[j];
		if (c === "\n") return -1;
		if (c === "\\") j += 1;
		else if (c === "[") inClass = true;
		else if (c === "]") inClass = false;
		else if (c === "/" && !inClass) {
			let k = j + 1;
			while (k < src.length && /[A-Za-z]/.test(src[k])) k += 1;
			return k;
		}
	}
	return -1;
}

/** A "/" after this token starts a regex literal (not a division). A ")" that closes an if head does too. */
function regexAllowed(toks: Tok[]): boolean {
	const prev = toks[toks.length - 1];
	if (!prev) return true;
	if (prev.t === "id") return NON_ENDING_WORDS.has(prev.v);
	if (prev.t === "p" && prev.v === ")") return controlHead(toks, toks.length - 1);
	if (prev.t === "p") return !(prev.v === "]" || prev.v === "}" || prev.v === "++" || prev.v === "--");
	return false;
}

function scanToken(src: string, i: number, toks: Tok[], nl: boolean): Tok | null {
	const c = src[i];
	const at = (t: Tok["t"], e: number): Tok => ({ t, v: src.slice(i, e), s: i, e, nl });
	if (c === "'" || c === '"') {
		const e = skipString(src, i);
		return e < 0 ? null : at("str", e);
	}
	if (c === "`") {
		const e = skipTemplate(src, i);
		return e < 0 ? null : at("tpl", e);
	}
	if (c === "/" && regexAllowed(toks)) {
		const e = skipRegex(src, i);
		return e < 0 ? null : at("re", e);
	}
	if (ID_START.test(c)) {
		let e = i + 1;
		while (e < src.length && ID_PART.test(src[e])) e += 1;
		return at("id", e);
	}
	if (/[0-9]/.test(c) || (c === "." && /[0-9]/.test(src[i + 1] ?? ""))) {
		let e = i + 1;
		while (e < src.length && /[0-9A-Za-z_.]/.test(src[e])) e += 1;
		return at("num", e);
	}
	const punct = PUNCTUATORS.find((p) => src.startsWith(p, i) && !(p === "?." && /[0-9]/.test(src[i + 2] ?? "")));
	return at("p", i + (punct ? punct.length : 1));
}

/** The tokens of the code, or null when the scan cannot finish (an unclosed string or comment). */
function tokenize(src: string): Tok[] | null {
	const toks: Tok[] = [];
	let nl = false;
	let i = 0;
	while (i < src.length) {
		const c = src[i];
		if (LINE_BREAK.test(c)) {
			nl = true;
			i += 1;
		} else if (/\s/.test(c)) {
			i += 1;
		} else if (c === "/" && src[i + 1] === "/") {
			const end = src.indexOf("\n", i);
			i = end < 0 ? src.length : end;
		} else if (c === "/" && src[i + 1] === "*") {
			const end = src.indexOf("*/", i + 2);
			if (end < 0) return null;
			if (/[\n\r]/.test(src.slice(i, end))) nl = true;
			i = end + 2;
		} else {
			const tok = scanToken(src, i, toks, nl);
			if (!tok) return null;
			toks.push(tok);
			nl = false;
			i = tok.e;
		}
	}
	return toks;
}

const isP = (t: Tok | undefined, v: string): boolean => !!t && t.t === "p" && t.v === v;
const isWord = (t: Tok | undefined, v: string): boolean => !!t && t.t === "id" && t.v === v;
const isDot = (t: Tok | undefined): boolean => isP(t, ".") || isP(t, "?.");

/** True when the token can end an expression, so a "(" right after it would be a call. */
function endsExpr(t: Tok | undefined): boolean {
	if (!t) return false;
	if (t.t === "id") return !NON_ENDING_WORDS.has(t.v);
	if (t.t === "p") return [")", "]", "}", "++", "--"].includes(t.v);
	return true;
}

/** True when a statement can start at the token after `t` (no token: the start of the code). */
function statementStart(t: Tok | undefined): boolean {
	return !t || isP(t, ";") || isP(t, "{") || isP(t, "}") || isP(t, ")") || isWord(t, "else") || isWord(t, "do") || isWord(t, "await");
}

/** True when a statement can end at token `t` (a ";", a "}", the end, or a new line that starts a word). */
function statementEnd(t: Tok | undefined): boolean {
	return !t || isP(t, ";") || isP(t, "}") || (t.nl && t.t === "id");
}

/** Index of the first token of the plain dotted name that ends just before the dot at `dot`, or -1. */
function chainStart(toks: Tok[], dot: number): number {
	let s = dot - 1;
	if (s < 0 || toks[s].t !== "id" || NON_ENDING_WORDS.has(toks[s].v)) return -1;
	while (s >= 2 && isDot(toks[s - 1]) && toks[s - 2].t === "id" && !NON_ENDING_WORDS.has(toks[s - 2].v)) s -= 2;
	return s;
}

/** Index of the ")" that closes the "(" at `open`, or -1. */
function closeOf(toks: Tok[], open: number): number {
	let depth = 0;
	for (let k = open; k < toks.length; k += 1) {
		if (isP(toks[k], "(")) depth += 1;
		else if (isP(toks[k], ")")) {
			depth -= 1;
			if (depth === 0) return k;
		}
	}
	return -1;
}

/** Index of the "(" that opens the ")" at `close`, or -1. */
function openOf(toks: Tok[], close: number): number {
	let depth = 0;
	for (let k = close; k >= 0; k -= 1) {
		if (isP(toks[k], ")")) depth += 1;
		else if (isP(toks[k], "(")) {
			depth -= 1;
			if (depth === 0) return k;
		}
	}
	return -1;
}

/** True when the ")" at idx closes the head of an if, while, for or with (a statement follows it). */
function controlHead(toks: Tok[], idx: number): boolean {
	if (!isP(toks[idx], ")")) return false;
	const open = openOf(toks, idx);
	return open > 0 && ["if", "while", "for", "with"].some((w) => isWord(toks[open - 1], w));
}

/** What follows the call's ")": nothing, a member or index (a value is read), or a promise chain (left alone). */
function chainsOn(toks: Tok[], close: number): "none" | "member" | "promise" {
	const after = toks[close + 1];
	if (!isDot(after) && !isP(after, "[")) return "none";
	if (isDot(after) && ["then", "catch", "finally"].some((w) => isWord(toks[close + 2], w))) return "promise";
	return "member";
}

/**
 * The inserts that wrap the expression from token `start` to token `close` in an await. A value that
 * is read from afterwards gets parentheses: (await X).prop. A "(" that a line break would join to the
 * line before gets a ";" first, unless that line ends an if, while, for or with head.
 */
function awaitInserts(toks: Tok[], start: number, close: number, chained: boolean): Insert[] | null {
	const first = toks[start];
	if (!chained) return [{ pos: first.s, text: "await " }];
	let open = "(await ";
	if (endsExpr(toks[start - 1]) && first.nl) {
		if (controlHead(toks, start - 1)) return null;
		open = ";(await ";
	}
	return [
		{ pos: first.s, text: open },
		{ pos: toks[close].e, text: ")" },
	];
}

/** `X.focus;` or `X.activate;` as a statement: it becomes `await X.focus();`. */
function focusStatementFix(src: string, toks: Tok[], i: number): Omit<Fix, "line"> | null {
	const t = toks[i];
	const s = chainStart(toks, i - 1);
	if (s < 0) return null;
	const before = toks[s - 1];
	if (!statementStart(s > 0 ? before : undefined) || !statementEnd(toks[i + 1])) return null;
	const inserts: Insert[] = [{ pos: t.e, text: "()" }];
	if (!isWord(before, "await")) inserts.push({ pos: toks[s].s, text: "await " });
	return { label: src.slice(toks[s].s, t.e), inserts };
}

/** `R.m(...)` with a method from AWAIT_METHODS. The receiver is a plain dotted name, or a parenthesized await. */
function methodCallFix(src: string, toks: Tok[], i: number): Omit<Fix, "line"> | null {
	const t = toks[i];
	const close = closeOf(toks, i + 1);
	if (close < 0) return null;
	const s = chainStart(toks, i - 1);
	if (s < 0) return groupFix(src, toks, i, close);
	const before = s > 0 ? toks[s - 1] : undefined;
	if (isWord(before, "new") || isDot(before)) return null;
	const chained = chainsOn(toks, close);
	if (chained === "promise") return null;
	// "await X.m()" is right as it is. "await X.m().p" awaits the wrong value: X.m() needs its own await.
	if (isWord(before, "await") && chained !== "member") return null;
	const inserts = awaitInserts(toks, s, close, chained === "member");
	return inserts ? { label: src.slice(toks[s].s, t.e), inserts } : null;
}

/** `(await X).m(...)`, the case left after the first pass wrapped X: the call gets its own await. */
function groupFix(src: string, toks: Tok[], i: number, close: number): Omit<Fix, "line"> | null {
	const recv = i - 2;
	if (recv < 0 || !isP(toks[recv], ")")) return null;
	const open = openOf(toks, recv);
	if (open < 0 || !isWord(toks[open + 1], "await")) return null;
	const before = toks[open - 1];
	if (endsExpr(before) || isWord(before, "await")) return null;
	const chained = chainsOn(toks, close);
	if (chained === "promise") return null;
	const inserts = awaitInserts(toks, open, close, chained === "member");
	return inserts ? { label: `(...).${toks[i].v}`, inserts } : null;
}

/** A global helper called as a function, not after a dot, not a declaration, not `return f()` with nothing chained. */
function helperFix(src: string, toks: Tok[], i: number): Omit<Fix, "line"> | null {
	const t = toks[i];
	const before = toks[i - 1];
	if (isWord(before, "function") || isWord(before, "async") || isWord(before, "new") || isWord(before, "await")) return null;
	const close = closeOf(toks, i + 1);
	if (close < 0) return null;
	const chained = chainsOn(toks, close);
	if (chained === "promise") return null;
	if (chained === "none" && isWord(before, "return")) return null;
	const inserts = awaitInserts(toks, i, close, chained === "member");
	return inserts ? { label: t.v, inserts } : null;
}

function findFixes(src: string, toks: Tok[]): Fix[] {
	const fixes: Fix[] = [];
	for (let i = 0; i < toks.length; i += 1) {
		const t = toks[i];
		if (t.t !== "id") continue;
		const member = isDot(toks[i - 1]);
		const callNext = isP(toks[i + 1], "(");
		let found: Omit<Fix, "line"> | null = null;
		if (member && (t.v === "focus" || t.v === "activate") && !callNext) found = focusStatementFix(src, toks, i);
		else if (member && AWAIT_METHODS.has(t.v) && callNext) found = methodCallFix(src, toks, i);
		else if (!member && AWAIT_HELPERS.has(t.v) && callNext) found = helperFix(src, toks, i);
		if (found) fixes.push({ ...found, line: lineOf(src, t.s) });
	}
	return fixes;
}

/** The 1-based line of a position in the code. */
function lineOf(src: string, pos: number): number {
	let line = 1;
	for (let k = 0; k < pos; k += 1) if (src.charCodeAt(k) === 10) line += 1;
	return line;
}

/** The code with the inserts made. Inserts at one position keep their order. */
function applyInserts(src: string, inserts: Insert[]): string {
	const sorted = inserts.map((ins, k) => ({ ...ins, k })).sort((a, b) => a.pos - b.pos || a.k - b.k);
	let out = "";
	let last = 0;
	for (const ins of sorted) {
		out += src.slice(last, ins.pos) + ins.text;
		last = ins.pos;
	}
	return out + src.slice(last);
}

/**
 * Adds the await a model forgot. Returns the code and one entry per fix ("line 3: desktop.windows").
 * Code that does not compile is returned unchanged, and so is a fix that stops the code compiling.
 */
export function autoAwait(code: string): { code: string; fixes: string[] } {
	if (!compiles(code)) return { code, fixes: [] };
	let current = code;
	const fixes: string[] = [];
	for (let pass = 0; pass < AUTO_AWAIT_PASSES; pass += 1) {
		const toks = tokenize(current);
		if (!toks) break;
		let accepted: Insert[] = [];
		let added = 0;
		for (const fix of findFixes(current, toks)) {
			const trial = [...accepted, ...fix.inserts];
			if (!compiles(applyInserts(current, trial))) continue;
			accepted = trial;
			fixes.push(`line ${fix.line}: ${fix.label}`);
			added += 1;
		}
		if (added === 0) break;
		current = applyInserts(current, accepted);
	}
	return { code: current, fixes };
}

const AUTO_FIX_SHOWN = 6;

/** The one line the model reads about the fixes: at most six items, then the count left over. */
export function autoFixNote(fixes: string[]): string {
	const shown = fixes.slice(0, AUTO_FIX_SHOWN);
	const more = fixes.length > shown.length ? `, +${fixes.length - shown.length} more` : "";
	return `auto-fixed: added await (${shown.join(", ")}${more})`;
}

// ---------------------------------------------------------------------------
// Tool registration
// ---------------------------------------------------------------------------

/** The takeover watch as the host sees it: ok, or why not (input/takeover.py ensure). */
export interface WatchStatus {
	ok: boolean;
	error?: string;
}

export interface DesktopScriptOptions {
	/** Starts the takeover watcher before a run. Never throws; a failure is reported in the result. */
	ensureWatch?: () => Promise<WatchStatus>;
}

/** The REPL timeout for a run of timeoutS seconds: the REPL clamps to this range. */
export function replTimeoutMs(timeoutS: number): number {
	return Math.min(REPL_MAX_MS, Math.max(REPL_MIN_MS, Math.round(timeoutS * 1000)));
}

export interface DesktopScriptDetails {
	ok: boolean;
	timedOut: boolean;
	elapsedMs?: number;
	timeoutS?: number;
}

/** Optional callbacks for the status pill (pill.ts). Each gets one short line of text. */
export interface DesktopScriptHooks {
	onStep?: (text: string) => void;
	/** Pi's session is ending (the pill closes its bridge here). */
	onShutdown?: () => void;
}

/** What the caller can do with the tool: stop the REPL (the pill's Stop button). */
export interface DesktopScriptControl {
	reset: (reason: string) => void;
}

// Operator pause (the pill's Pause button). Set by setOperatorPause(); checked before each run.
// The flag file also makes a running script wait before its next input (takeover pause).
let operatorPaused = false;

// The takeover flag file (input/repl-channel.mjs): a running script waits while it exists.
export const PAUSE_FLAG_DIR = process.env.KDE_AGENT_STATE_DIR || "/tmp/kde-agent";

export function setOperatorPause(paused: boolean, dir: string = PAUSE_FLAG_DIR): void {
	operatorPaused = paused;
	const flag = `${dir}/pause`;
	try {
		if (paused) {
			mkdirSync(dir, { recursive: true, mode: 0o700 });
			writeFileSync(flag, "pill\n");
		} else rmSync(flag, { force: true });
	} catch {
		// the in-process flag still refuses new runs
	}
}

export function isOperatorPaused(): boolean {
	return operatorPaused;
}

export const PAUSED_MESSAGE = "ERROR: the operator paused the desktop from the status pill. Do not retry; the run is refused until the operator resumes.";

/** The focus read of agent mode: one call through the REPL, with no prelude (nothing is guarded, reads are free). */
export const FOCUS_READ_CODE = "const r = await desktop.call('focused_window', {}); const f = r && r.focused_window; return f ? { window_id: f.window_id, title: f.title } : null;";
/** The longest a prompt waits for the focus read. Past it the runs of the prompt use their own start window. */
const PROMPT_FOCUS_WAIT_MS = 8_000;
const PROMPT_FOCUS_TIMEOUT_MS = 5_000;

/** The window of a focus read, or null when the value is not one. */
export function windowRefOf(value: unknown): WindowRef | null {
	if (!value || typeof value !== "object") return null;
	const ref = value as Record<string, unknown>;
	if (typeof ref.window_id !== "number") return null;
	return { window_id: ref.window_id, title: typeof ref.title === "string" ? ref.title : undefined };
}

/** The focus at the start of a prompt (agent mode), or null when the read fails. */
async function readFocusThroughRepl(client: DesktopRepl): Promise<WindowRef | null> {
	const outcome = await client.run(FOCUS_READ_CODE, PROMPT_FOCUS_TIMEOUT_MS);
	return outcome.ok ? windowRefOf(outcome.value) : null;
}

/** `work`, or `fallback` when `work` has not settled after `ms`. */
function withinMs<T>(work: Promise<T>, ms: number, fallback: T): Promise<T> {
	let timer: ReturnType<typeof setTimeout> | undefined;
	const limit = new Promise<T>((resolve) => {
		timer = setTimeout(() => resolve(fallback), ms);
	});
	return Promise.race([work, limit]).finally(() => clearTimeout(timer));
}

export function registerDesktopScript(pi: ExtensionAPI, Type: TypeBox, options: DesktopScriptOptions & DesktopScriptHooks = {}): DesktopScriptControl {
	const hooks = options;
	// Read at load time: KDE_AGENT_ALLOW_TERMINAL=1 turns the terminal guard off.
	const guardTerminals = process.env.KDE_AGENT_ALLOW_TERMINAL !== "1";
	// Read at load time: in the KDE agent the focus goes back to the window the operator's prompt started with.
	const inAgent = agentMode();
	let repl: DesktopRepl | null = null;
	let promptFocus: WindowRef | null = null;
	const replClient = (): DesktopRepl => repl ?? (repl = new DesktopRepl({ command: resolveCommand }));

	const reset = (reason: string): void => {
		const client = repl;
		repl = null;
		client?.dispose(reason);
	};

	pi.on("session_shutdown", async () => {
		reset("pi session ended");
		hooks.onShutdown?.();
	});

	if (inAgent) {
		pi.on("before_agent_start", async () => {
			promptFocus = await withinMs(readFocusThroughRepl(replClient()), PROMPT_FOCUS_WAIT_MS, null);
		});
	}

	// The images are already in the desktop_script result: a read or present of a shot file is refused.
	pi.on("tool_call", async (event) => {
		const reason = shotReadBlock(event.toolName, event.input, shotDirFor());
		return reason ? { block: true, reason } : undefined;
	});

	pi.registerTool({
		name: "desktop_script",
		label: "Desktop script",
		description: DESCRIPTION,
		promptSnippet: "desktop_script: one JavaScript plan for the desktop; windows lists the windows it may touch",
		parameters: Type.Object({
			code: Type.String({ description: "One JavaScript script. Top-level await and return work." }),
			windows: Type.Array(
				Type.String({ minLength: 1, maxLength: WINDOW_MAX_CHARS, description: "Part of a window title or an app id" }),
				{
					minItems: 1,
					maxItems: MAX_WINDOWS,
					description: "Windows this script may send input to: only the ones the task names. Each entry is a case-insensitive substring of a title or app id. Reading is not limited.",
				},
			),
			keep_focus: Type.Optional(
				Type.Boolean({
					description: "true: keep the focus this run takes. Default false: the focus goes back to the window that had it before the run.",
				}),
			),
			timeout_s: Type.Optional(
				Type.Number({
					minimum: 1,
					maximum: MAX_TIMEOUT_S,
					description: `Seconds before the run is stopped. Default ${DEFAULT_TIMEOUT_S}, max ${MAX_TIMEOUT_S}.`,
				}),
			),
			label: Type.Optional(
				Type.String({
					maxLength: LABEL_MAX_CHARS,
					description: "2 to 6 words: what this script does, action first, e.g. 'Save note as note4.txt'. Shown to the operator.",
				}),
			),
		}),
		async execute(_toolCallId, params, signal): Promise<AgentToolResult<DesktopScriptDetails>> {
			const code = typeof params.code === "string" ? params.code : "";
			if (!code.trim()) {
				return {
					content: [{ type: "text" as const, text: "ERROR: code is empty. Send one JavaScript script." }],
					details: { ok: false, timedOut: false },
					isError: true,
				};
			}
			const allowed = parseWindows(params.windows);
			if (!allowed.ok) {
				return {
					content: [{ type: "text" as const, text: `ERROR: ${allowed.error}` }],
					details: { ok: false, timedOut: false },
					isError: true,
				};
			}
			const keepArg = parseKeepFocus(params.keep_focus);
			if (!keepArg.ok) {
				return {
					content: [{ type: "text" as const, text: `ERROR: ${keepArg.error}` }],
					details: { ok: false, timedOut: false },
					isError: true,
				};
			}
			if (operatorPaused) {
				return {
					content: [{ type: "text" as const, text: PAUSED_MESSAGE }],
					details: { ok: false, timedOut: false },
					isError: true,
				};
			}
			const timeoutS = clampTimeoutS(params.timeout_s);
			const replMs = replTimeoutMs(timeoutS);
			const shotDir = shotDirFor();
			try {
				prepareShotDir(shotDir);
			} catch {
				// shot and changed then fail with the REPL's own error; the script still runs
			}
			// A missing await is added here, before the prelude goes in front of the code.
			const fixed = autoAwait(code);
			const focus: FocusPlan = { baseline: inAgent ? promptFocus : null, keep: keepArg.keep };
			const prelude = buildPrelude(guardTerminals, allowed.windows, replMs, shotDir, islandWanted(), focus);
			const watch: WatchStatus = options.ensureWatch ? await options.ensureWatch() : { ok: true };
			const client = replClient();
			// The log line names the windows. The label is the pill's step for this run (pill.ts toolLabel), so it is not repeated here.
			hooks.onStep?.(`desktop_script: ${allowed.windows.join(", ")}`);
			const outcome = await client.run(prelude + runBody(fixed.code), replMs, signal);
			hooks.onStep?.(stepText(outcome));
			// The images go back to the model: the files the run sent (shot, show, its own screenshots),
			// at most three. The REPL's own attachments do not go back.
			const picked = lastShown([...outcome.sent, ...shownFiles(outcome.value)]);
			const dropNote = picked.dropped > 0 ? [`not sent: ${picked.dropped} earlier image(s) (at most ${MAX_SHOWN} per run)`] : [];
			const shown = readShown(picked.files, shotDir);
			// The REPL stops every run at 120 s, so that is the limit the model must hear about.
			const effectiveS = Math.min(timeoutS, REPL_MAX_MS / 1000);
			const watchNote = watch.ok ? "" : `takeover watch: ${watch.error ?? "not running"}\n`;
			const fixNote = fixed.fixes.length > 0 ? `${autoFixNote(fixed.fixes)}\n` : "";
			const tip = recipeTip(code, allowed.windows);
			const tipNote = tip ? `\n${tip}` : "";
			return {
				content: [
					{ type: "text" as const, text: watchNote + fixNote + formatOutcome(outcome, effectiveS, prelude, [focusLine(outcome.focus, outcome.focusMoved), ...(outcome.notes ?? []), ...dropNote, ...shown.notes]) + tipNote },
					...shown.images.map((img) => ({ type: "image" as const, data: img.data, mimeType: img.mimeType })),
				],
				details: { ok: outcome.ok, timedOut: outcome.timedOut, elapsedMs: outcome.elapsedMs, timeoutS, shown: shown.images.length, autoFixed: fixed.fixes.length },
				isError: !outcome.ok,
			};
		},
	});

	return { reset };
}

/** The reason a read or present of a file in the shots folder is refused (the image is in the result already). */
export const SHOT_READ_REASON = "the image is already in the desktop_script result; use shot() or win.screenshot() inside the script";

/**
 * The block for a tool call that reads a file in the shots folder (read: path, present: uri), else undefined.
 * The key press's picture is not in any result: the model gets it from the screenshot tool (screenshot.ts).
 */
export function shotReadBlock(toolName: string, input: unknown, shotDir: string): string | undefined {
	if (toolName !== "read" && toolName !== "present") return undefined;
	const raw = input && typeof input === "object" ? (input as Record<string, unknown>)[toolName === "read" ? "path" : "uri"] : undefined;
	if (typeof raw !== "string" || raw.trim() === "") return undefined;
	let path = raw.trim().replace(/^file:\/\//, "");
	if (path === "~" || path.startsWith("~/")) path = join(homedir(), path.slice(1));
	const real = resolve(path);
	if (!isUnder(real, resolve(shotDir))) return undefined;
	return SCREEN_PICTURE.test(basename(real)) ? undefined : SHOT_READ_REASON;
}

/** The last log line of a run, or its error, for the status pill. */
export function stepText(outcome: ReplOutcome): string {
	const last = outcome.logs.length > 0 ? outcome.logs[outcome.logs.length - 1] : "";
	if (!outcome.ok) return `desktop_script failed: ${clip(outcome.error ?? "error", 160)}`;
	return last ? clip(last, 160) : "desktop_script done";
}
