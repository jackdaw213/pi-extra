// desktop_script helper tests (node:test): the helper library (desktop-helpers.ts) and the
// screenshot path (shot, changed, show), run in the real prelude against the fake desktop
// (test/fake-desktop.mjs). Nothing reaches a desktop: no input, no screenshot of a real window.
// Run from the game-control folder: npm test.
//   1. The prelude: one line, helpers after the guard, names defined.
//   2. Window helpers: waitWindow, dialog, focusAndCheck.
//   3. Element helpers: clickByName, fill, expectText, menu.
//   4. Multi-step helpers on stateful app models: saveAs (Kate), dolphinRename, dolphinNewFolder.
//   5. Screenshot helpers: shot (file, region, HiDPI, no pixel watcher) and changed.
//   6. Sending images: shown files, the REPL's own attachments dropped, prepareShotDir.
//   7. The allow-list and the takeover gate apply to helper input too.
import { test, describe, after } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { createContext, runInContext } from "node:vm";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, symlinkSync, statSync, readdirSync, utimesSync, chmodSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fakeDesktop, KCALC, ZEN } from "./fake-desktop.mjs";
import { fileURLToPath } from "node:url";

register("./hooks.mjs", import.meta.url);
process.env.GAME_CONTROL_TAKEOVER = "off";
process.env.GAME_CONTROL_OVERLAY = "off";
const STATE = mkdtempSync(join(tmpdir(), "gc-helpers-state-"));
process.env.GAME_CONTROL_STATE_DIR = STATE;
process.env.GAME_CONTROL_PILL_DIR = mkdtempSync(join(tmpdir(), "gc-helpers-pill-"));
const SHOTS = join(STATE, "shots");
mkdirSync(SHOTS, { recursive: true, mode: 0o700 });

const ds = await import("../desktop-script.ts");
const { helperLines, HELPERS_SOURCE } = await import("../desktop-helpers.ts");
const { buildPrelude, formatOutcome, readShown, shownFiles, prepareShotDir, registerDesktopScript, DESCRIPTION } = ds;
const { Type: StubType } = await import("./typebox-stub.mjs");
const FAKE_SERVER = fileURLToPath(new URL("./fake-mcp.mjs", import.meta.url));

const ok = (tool) => ({ ok: true, tool });
const numbered = (rows) => rows.map((row, i) => ({ index: i, ...row }));

/**
 * A fake pixel channel (the takeover watcher's answers). `ratios` are the diff answers in
 * order (the last repeats). `checkRemaining` is what the gate's check answers (0 = go).
 */
function fakeChannel({ ratios = [0], checkRemaining = 0, failDiff = null } = {}) {
	const calls = { queries: [], spans: [] };
	const left = [...ratios];
	return {
		calls,
		span(begin, end) {
			calls.spans.push([begin, end]);
			return true;
		},
		paused() {
			return false;
		},
		async query(request) {
			calls.queries.push(JSON.parse(JSON.stringify(request)));
			if (request.op === "check") return { ok: true, state: "idle", last_user: null, remaining: checkRemaining };
			if (request.op === "crop") {
				const scale = request.scale ?? 1;
				return { ok: true, dst: request.dst, width: Math.round(request.box[2] * scale), height: Math.round(request.box[3] * scale), bytes: 42 };
			}
			if (request.op === "diff") {
				if (failDiff) return { ok: false, error: failDiff };
				const ratio = left.length > 1 ? left.shift() : left[0];
				return { ok: true, ratio, width: request.box[2], height: request.box[3], box: request.box };
			}
			return { ok: false, error: `unknown op ${request.op}` };
		},
	};
}

/** Runs scripts in the real prelude (guard, then helpers) over a fake desktop. */
function runtime(api, { windows = ["KCalc"], channel, logs = [], shotDir = SHOTS, limitMs } = {}) {
	const sandbox = createContext({
		desktop: api,
		cua: api,
		sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
		setTimeout,
		console: { log: (...args) => logs.push(args.map(String).join(" ")) },
		...(channel ? { __gcChannel: channel } : {}),
	});
	runInContext(buildPrelude(true, windows, limitMs, shotDir), sandbox);
	// Values made inside the VM belong to its realm; a JSON round trip gives plain values to compare.
	const run = async (code) => {
		const value = await runInContext(`(async () => { ${code} })()`, sandbox);
		return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
	};
	return { logs, sandbox, run };
}

// --- 1. The prelude --------------------------------------------------------

describe("the prelude carries the helpers", () => {
	test("the helper library is one line of code with no comments", () => {
		const lines = helperLines();
		assert.ok(lines.length > 100, "the library is there");
		assert.ok(lines.every((line) => !line.startsWith("//")), "full-line comments are dropped");
		const prelude = buildPrelude(true, ["KCalc"], undefined, SHOTS);
		assert.equal(prelude.includes("\n"), false, "the prelude stays one line");
		assert.equal(/[^\n]*\/\/ /.test(HELPERS_SOURCE.split("\n").filter((l) => !l.trim().startsWith("//")).join("\n")), false, "no trailing // comments");
	});

	test("the helpers come after the guard, so their input goes through it", () => {
		const prelude = buildPrelude(true, ["KCalc"], undefined, SHOTS);
		assert.ok(prelude.indexOf("d.call = async") > 0, "the guard wraps d.call");
		assert.ok(prelude.indexOf("d.call = async") < prelude.indexOf("g.waitWindow = async"), "guard first, helpers second");
		assert.ok(prelude.indexOf("const SHOT_DIR") < prelude.indexOf("g.shot = async"), "the shots folder is set before shot is defined");
	});

	test("every helper is defined in the script's global scope", async () => {
		const { run } = runtime(fakeDesktop([KCALC, ZEN]).desktop, { windows: ["KCalc"] });
		const names = ["waitWindow", "focusAndCheck", "dialog", "clickByName", "fill", "expectText", "menu", "saveAs", "dolphinRename", "dolphinNewFolder", "shot", "changed", "show", "windowIds"];
		const found = await run(`return [${names.map((n) => `typeof ${n}`).join(", ")}]`);
		assert.deepEqual(found, names.map(() => "function"));
	});

	test("the description names every helper, once, in one line each", () => {
		for (const name of ["waitWindow", "focusAndCheck", "dialog", "clickByName", "fill", "menu", "expectText", "saveAs", "dolphinRename", "dolphinNewFolder", "shot", "changed", "show", "windowIds"]) {
			assert.match(DESCRIPTION, new RegExp(`${name}\\(`), name);
		}
		assert.match(DESCRIPTION, /Verify with text first/);
		assert.match(DESCRIPTION, /return show\(f\)/);
		assert.ok(DESCRIPTION.length < 2300, `description is ${DESCRIPTION.length} chars`);
	});
});

// --- 2. Window helpers ----------------------------------------------------

describe("waitWindow, windowIds, dialog, focusAndCheck", () => {
	test("waitWindow finds a window by title, and a RegExp finds the right one (not the first)", async () => {
		const fake = fakeDesktop([ZEN, KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const out = await run(`const a = await waitWindow('KCalc'); const b = await waitWindow(/kcalc/i); const c = await waitWindow((w) => w.app_id === 'zen'); return [a.title, b.title, c.title];`);
		assert.deepEqual(out, ["KCalc", "KCalc", "Zen Browser"]);
	});

	test("waitWindow waits for a window that opens later", async () => {
		const windows = [ZEN];
		const fake = fakeDesktop(windows);
		const { run } = runtime(fake.desktop, { windows: ["Late"] });
		setTimeout(() => windows.push({ window_id: 555, title: "Late Window", app_id: "late", wm_class: "late" }), 300);
		assert.equal(await run("const w = await waitWindow('Late Window', { timeout: 3000 }); return w.title"), "Late Window");
	});

	test("waitWindow times out with the open titles", async () => {
		const { run } = runtime(fakeDesktop([ZEN]).desktop, { windows: ["x"] });
		await assert.rejects(run("return waitWindow('Nope', { timeout: 400 })"), /no window matches "Nope" after 400 ms; open: Zen Browser/);
	});

	test("windowIds lists every window's id", async () => {
		const { run } = runtime(fakeDesktop([KCALC, ZEN]).desktop, { windows: ["KCalc"] });
		assert.deepEqual(await run("return windowIds()"), [KCALC.window_id, ZEN.window_id]);
	});

	test("dialog returns only a window that is new since the given ids", async () => {
		const windows = [KCALC];
		const fake = fakeDesktop(windows);
		const { run } = runtime(fake.desktop, { windows: ["KCalc", "Create"] });
		const since = await run("return windowIds()");
		setTimeout(() => windows.push({ window_id: 777, title: "Create New Folder", app_id: "create", wm_class: "create" }), 200);
		assert.equal(await run(`const d = await dialog(/create new folder/i, { since: ${JSON.stringify(since)}, timeout: 3000 }); return d.window_id`), 777);
	});

	test("dialog prefers the duplicate that takes focus (a stale copy of the same title does not)", async () => {
		const stale = { window_id: 901, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
		const fresh = { window_id: 902, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
		const windows = [KCALC];
		const fake = fakeDesktop(windows, { refuseFocus: [stale.window_id] });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		setTimeout(() => windows.push(stale, fresh), 150);
		assert.equal(await run("const d = await dialog(/save file/i, { timeout: 3000 }); return d.window_id"), fresh.window_id);
	});

	test("focusAndCheck focuses and verifies, or throws with the reason", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		assert.equal(await run("const w = await waitWindow('KCalc'); await focusAndCheck(w); return (await desktop.focused()).title"), "KCalc");

		const stuck = fakeDesktop([KCALC, ZEN], { focused: 1, focusable: false });
		const stuckRun = runtime(stuck.desktop, { windows: ["KCalc"] }).run;
		await assert.rejects(stuckRun("const w = await waitWindow('KCalc'); await focusAndCheck(w, { tries: 2 })"), /focus not on "KCalc" \(could not focus the window the script targets/);
	});
});

// --- 3. Element helpers ---------------------------------------------------

/** KCalc-like buttons; one hidden duplicate of "Two" that clickByName must skip. */
function calcNodes(w) {
	if (w.title !== "KCalc") return [];
	return numbered([
		{ role: "push button", name: "Two", states: ["enabled", "showing", "visible"] },
		{ role: "push button", name: "Two", states: ["enabled"] },
		{ role: "push button", name: "Equals", states: ["enabled", "showing", "visible"] },
		{ role: "label", name: "6", states: ["showing", "visible"] },
	]);
}

describe("clickByName, expectText", () => {
	test("clickByName clicks the visible element with that name and role, and returns the name", async () => {
		const clicked = [];
		const fake = fakeDesktop([KCALC], {
			app: {
				nodes: calcNodes,
				onInput({ tool, args, element }) {
					if (tool === "click") clicked.push(element(args).states.join(","));
					return ok(tool);
				},
			},
		});
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		assert.equal(await run("const w = await waitWindow('KCalc'); return clickByName(w, 'Two', { role: 'push button' })"), "Two");
		assert.deepEqual(clicked, ["enabled,showing,visible"], "the visible duplicate was clicked");
	});

	test("clickByName throws when no element has the name", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const w = await waitWindow('KCalc'); return clickByName(w, 'Seven', { timeout: 300 })"), /no element named "Seven" in "KCalc"/);
	});

	test("a short name does not match a longer name that contains it (OK is not Book)", async () => {
		const fake = fakeDesktop([KCALC], {
			app: { nodes: () => numbered([{ role: "push button", name: "Book", states: ["showing", "visible"] }]), onInput: ({ tool }) => ok(tool) },
		});
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const w = await waitWindow('KCalc'); return clickByName(w, 'OK', { timeout: 300 })"), /no element named "OK"/);
	});

	test("clickByName retries once when the snapshot went stale between the read and the click", async () => {
		let clicks = 0;
		const fake = fakeDesktop([KCALC], {
			app: {
				nodes: calcNodes,
				onInput({ tool }) {
					if (tool !== "click") return ok(tool);
					clicks += 1;
					if (clicks === 1) throw new Error('click was not sent: snapshot_id "snap-1" is not the cached snapshot');
					return ok(tool);
				},
			},
		});
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		assert.equal(await run("const w = await waitWindow('KCalc'); return clickByName(w, 'Equals')"), "Equals");
		assert.equal(clicks, 2);
	});

	test("expectText passes on a window title or an element name, and throws with both when neither has it", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		assert.deepEqual(await run("const w = await waitWindow('KCalc'); return expectText(w, 'kcalc')"), { where: "title", title: "KCalc" });
		assert.deepEqual(await run("const w = await waitWindow('KCalc'); return expectText(w, '6')"), { where: "node", role: "label", name: "6" });
		await assert.rejects(run("const w = await waitWindow('KCalc'); return expectText(w, 'Pi 3.14', { timeout: 300 })"), /expected text not found: "Pi 3.14" \(window title: "KCalc"\)/);
	});
});

// A form (Zen) with two entries, a combo box, a check box and a Send button.
const FORM = { window_id: 300, title: "CUL Test Form — Zen Browser Private Browsing", app_id: "zen", wm_class: "zen" };
const COLORS = ["red", "green", "blue"];

function formApp({ flawy = [], unreadable = [] } = {}) {
	const f = { values: { Name: "", Email: "", Notes: "" }, color: "", agree: false, comboOpen: false, focused: null, selectAll: false, submitted: false };
	return {
		f,
		nodes(w) {
			if (w.window_id !== FORM.window_id) return [];
			const text = (name, value) => (unreadable.includes(name) ? {} : { text: { content: value } });
			const rows = [
				{ role: "entry", name: "Name", states: ["editable", "enabled", "focusable", "showing", "visible"], ...text("Name", f.values.Name) },
				{ role: "entry", name: "Email", states: ["editable", "enabled", "focusable", "showing", "visible"], ...text("Email", f.values.Email) },
				{ role: "entry", name: "Notes", states: ["editable", "enabled", "focusable", "showing", "visible"], ...text("Notes", f.values.Notes) },
				{ role: "combo box", name: "Favorite color", states: ["enabled", "focusable", "showing", "visible"], text: { content: f.color } },
			];
			if (f.comboOpen) for (const c of COLORS) rows.push({ role: "menu item", name: c, states: ["enabled", "selectable", "showing", "visible", ...(f.color === c ? ["selected"] : [])] });
			rows.push({ role: "check box", name: "I agree", states: ["checkable", "enabled", "showing", "visible", ...(f.agree ? ["checked"] : [])] });
			rows.push({ role: "push button", name: "Send", states: ["enabled", "showing", "visible"] });
			if (f.submitted) rows.push({ role: "label", name: `SUBMITTED name=${f.values.Name} email=${f.values.Email} color=${f.color} agree=${f.agree}` });
			return numbered(rows);
		},
		onInput({ tool, args, element }) {
			const el = args.element_index !== undefined ? element(args) : null;
			if (tool === "set_value" && el) {
				if (!flawy.includes(el.name)) f.values[el.name] = args.value;
				return ok(tool);
			}
			if (tool === "press_key" && args.key === "Control+a") {
				f.selectAll = true;
				return ok(tool);
			}
			if (tool === "type_text" && f.focused && args.element_index === undefined) {
				f.values[f.focused] = (f.selectAll ? "" : f.values[f.focused]) + args.text;
				f.selectAll = false;
				return ok(tool);
			}
			if ((tool === "click" || tool === "perform_action") && el) {
				if (el.role === "entry") f.focused = el.name;
				else if (el.role === "combo box") f.comboOpen = true;
				else if (el.role === "menu item") {
					f.color = el.name;
					f.comboOpen = false;
				} else if (el.role === "check box") f.agree = !f.agree;
				else if (el.role === "push button" && el.name === "Send") f.submitted = true;
				return ok(tool);
			}
			return ok(tool);
		},
	};
}

describe("fill", () => {
	test("fills entries, a combo box and a check box, and reads each back", async () => {
		const model = formApp();
		const fake = fakeDesktop([FORM], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		const out = await run(`const w = await waitWindow('CUL Test Form'); return fill(w, { Name: 'Ada Lovelace', Email: 'ada@example.com', 'Favorite color': 'green', 'I agree': true });`);
		assert.deepEqual(out, { Name: "ok", Email: "ok", "Favorite color": "ok", "I agree": "ok" });
		assert.equal(model.f.values.Name, "Ada Lovelace");
		assert.equal(model.f.color, "green");
		assert.equal(model.f.agree, true);
	});

	test("when setValue does not stick, it clicks, selects all and types, and reads back", async () => {
		const model = formApp({ flawy: ["Email"] });
		const fake = fakeDesktop([FORM], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		const out = await run(`const w = await waitWindow('CUL Test Form'); return fill(w, { Email: 'ada@example.com' });`);
		assert.deepEqual(out, { Email: "ok" });
		assert.equal(model.f.values.Email, "ada@example.com");
	});

	test("a field whose text cannot be read is reported unverified, not failed", async () => {
		const model = formApp({ unreadable: ["Notes"] });
		const fake = fakeDesktop([FORM], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		assert.deepEqual(await run(`const w = await waitWindow('CUL Test Form'); return fill(w, { Notes: 'hello' });`), { Notes: "unverified" });
		assert.equal(model.f.values.Notes, "hello");
	});

	test("a field that is not on the page throws", async () => {
		const fake = fakeDesktop([FORM], { focused: 0, app: formApp() });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		await assert.rejects(run("const w = await waitWindow('CUL Test Form'); return fill(w, { Phone: '1' }, { timeout: 300 })"), /no field named "Phone"/);
	});
});

// A Kate-like menu: View opens a menu with a check item "Show Line Numbers".
const MENU_WIN = { window_id: 200, title: "note4.txt — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };

function menuApp() {
	const m = { open: false, lineNumbers: false, clicks: [] };
	return {
		m,
		nodes(w) {
			if (w.window_id !== MENU_WIN.window_id) return [];
			const rows = [
				{ role: "frame", name: w.title, states: ["active", "enabled", "showing", "visible"] },
				{ role: "menu item", name: "View", states: ["enabled", "showing", "visible"] },
				{ role: "menu item", name: "Edit", states: ["enabled", "showing", "visible"] },
			];
			if (m.open) {
				rows.push({ role: "menu item", name: "Join Lines", states: ["enabled", "sensitive", "showing", "visible"] });
				rows.push({ role: "menu item", name: "Show Line Numbers", states: ["enabled", "sensitive", "checkable", "showing", "visible", ...(m.lineNumbers ? ["checked"] : [])] });
			}
			return numbered(rows);
		},
		onInput({ tool, args, element }) {
			if (tool === "press_key" && args.key === "Escape") {
				m.open = false;
				return ok(tool);
			}
			if ((tool === "click" || tool === "perform_action") && args.element_index !== undefined) {
				const el = element(args);
				m.clicks.push(el.name);
				if (el.name === "View") m.open = !m.open;
				else if (el.name === "Show Line Numbers") {
					m.lineNumbers = !m.lineNumbers;
					m.open = false;
				}
			}
			return ok(tool);
		},
	};
}

describe("menu", () => {
	test("sets a check item on and reads it back", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers'], { set: true });`);
		assert.deepEqual(out, { item: "Show Line Numbers", checked: true, changed: true });
		assert.equal(model.m.lineNumbers, true);
	});

	test("a check item already in the wanted state is left alone (no click on it)", async () => {
		const model = menuApp();
		model.m.lineNumbers = true;
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers'], { set: true });`);
		assert.deepEqual(out, { item: "Show Line Numbers", checked: true, changed: false });
		assert.equal(model.m.clicks.includes("Show Line Numbers"), false);
		assert.equal(model.m.lineNumbers, true);
	});

	test("without set, the menu item is simply chosen and its earlier state is returned", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers']);`);
		assert.deepEqual(out, { item: "Show Line Numbers", checked: false, changed: true });
		assert.equal(model.m.lineNumbers, true);
	});

	test("set on an item that is not a check item is refused, and the menu closes", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Edit'], { set: true });`), /"Edit" is not a check item/);
		assert.equal(model.m.open, false);
	});

	test("a missing menu item throws with the path", async () => {
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: menuApp() });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Nope'], { timeout: 300 });`), /menu item "Nope" not found \(View > Nope\)/);
	});
});

// --- 4. Multi-step helpers on stateful app models ---------------------------

const KATE = { window_id: 100, title: "Untitled — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
const KATE_DLG = { window_id: 101, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
const KATE_OVER = { window_id: 102, title: "Overwrite File? — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };

/** Kate's Ctrl+S on an untitled document: a Save File dialog, a name field, Return saves. */
function kateApp(windows, { existing = [], ignoreTyping = false } = {}) {
	const k = { field: "", selectAll: false, saved: [] };
	const save = (state) => {
		k.saved.push(k.field);
		const at = windows.indexOf(KATE_DLG);
		if (at >= 0) windows.splice(at, 1);
		KATE.title = `${k.field.split("/").pop()} — Kate`;
		state.focused = windows.indexOf(KATE);
	};
	return {
		k,
		nodes(w, state) {
			if (w.window_id === KATE.window_id) return numbered([{ role: "frame", name: w.title, states: ["active", "showing", "visible"] }]);
			if (w.window_id === KATE_DLG.window_id) return numbered([
				{ role: "combo box", name: k.field, states: ["editable", "enabled", "focusable", "showing", "visible"] },
				{ role: "push button", name: "Save", states: ["enabled", "showing", "visible"] },
				{ role: "push button", name: "Cancel", states: ["enabled", "showing", "visible"] },
			]);
			if (w.window_id === KATE_OVER.window_id) return numbered([
				{ role: "push button", name: "Overwrite", states: ["enabled", "showing", "visible"] },
				{ role: "push button", name: "Cancel", states: ["enabled", "showing", "visible"] },
			]);
			return [];
		},
		onInput({ tool, args, state, element }) {
			const id = args.window_id;
			if (tool === "press_key" && args.key === "Ctrl+S" && id === KATE.window_id) {
				windows.push(KATE_DLG);
				state.focused = windows.indexOf(KATE_DLG);
				k.field = "Untitled";
				k.selectAll = false;
			} else if (tool === "press_key" && args.key === "Control+a" && id === KATE_DLG.window_id) {
				k.selectAll = true;
			} else if (tool === "type_text" && id === KATE_DLG.window_id && !ignoreTyping) {
				k.field = k.selectAll ? args.text : k.field + args.text;
				k.selectAll = false;
			} else if (tool === "press_key" && args.key === "Return" && id === KATE_DLG.window_id) {
				if (existing.includes(k.field)) {
					windows.push(KATE_OVER);
					state.focused = windows.indexOf(KATE_OVER);
				} else save(state);
			} else if (tool === "click" && id === KATE_OVER.window_id && element(args).name === "Overwrite") {
				const at = windows.indexOf(KATE_OVER);
				windows.splice(at, 1);
				save(state);
			}
			return ok(tool);
		},
	};
}

describe("saveAs", () => {
	test("Ctrl+S opens the dialog, the name is typed and read back, Return saves, and the title shows the file", async () => {
		const windows = [KATE];
		const model = kateApp(windows);
		KATE.title = "Untitled — Kate";
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('Untitled'); return saveAs(w, '/tmp/work/note4.txt', { timeout: 3000 });`);
		assert.deepEqual(out, { saved: "/tmp/work/note4.txt", title: "note4.txt — Kate" });
		assert.deepEqual(model.k.saved, ["/tmp/work/note4.txt"]);
		assert.equal(windows.some((w) => w.window_id === KATE_DLG.window_id), false, "the dialog closed");
	});

	test("an existing file asks to overwrite, and the helper confirms", async () => {
		const windows = [KATE];
		const model = kateApp(windows, { existing: ["/tmp/work/old.txt"] });
		KATE.title = "Untitled — Kate";
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('Untitled'); return saveAs(w, '/tmp/work/old.txt', { timeout: 3000 });`);
		assert.equal(out.title, "old.txt — Kate");
		assert.deepEqual(model.k.saved, ["/tmp/work/old.txt"]);
	});

	test("a Save-titled window of another app is not taken for the dialog", async () => {
		const windows = [KATE];
		const other = { window_id: 150, title: "Save changes? — Other", app_id: "org.other.app", wm_class: "org.other.app" };
		const model = kateApp(windows);
		const onInput = model.onInput;
		model.onInput = (ctx) => {
			if (ctx.tool === "press_key" && ctx.args.key === "Ctrl+S" && ctx.args.window_id === KATE.window_id) {
				// A named document saves at once, and another app asks a question with "Save" in its title.
				KATE.title = "note4.txt — Kate";
				windows.push(other);
				return ok(ctx.tool);
			}
			return onInput(ctx);
		};
		KATE.title = "note4.txt* — Kate";
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate", "Other"] });
		const out = await run(`const w = await waitWindow('note4'); return saveAs(w, '/tmp/work/note4.txt', { timeout: 3000 });`);
		assert.equal(out.title, "note4.txt — Kate");
		assert.equal(fake.rpcs.some((r) => r.tool === "type_text" && r.args.window_id === other.window_id), false, "nothing typed into the other app");
	});

	test("a name that is not in the dialog after typing is an error, and nothing is saved", async () => {
		const windows = [KATE];
		const model = kateApp(windows, { ignoreTyping: true });
		KATE.title = "Untitled — Kate";
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run(`const w = await waitWindow('Untitled'); return saveAs(w, '/tmp/work/lost.txt', { timeout: 1000 });`), /the file name is not in the save dialog after typing/);
		assert.deepEqual(model.k.saved, []);
	});
});

// Dolphin: a list of files (names in the tree), F2 renames inline, and Ctrl+Shift+N opens
// "Create New Folder" with a name field.
const DOLPHIN = { window_id: 400, title: "cul-test — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin" };
const DOLPHIN_DLG = { window_id: 401, title: "Create New Folder — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin" };

function dolphinApp(windows, { items = ["note4.txt", "other.txt"], ignoreReturn = false } = {}) {
	const d = { items: [...items], selected: null, renaming: null, buffer: "", selectAll: false, dlgField: "", folderAdded: null };
	return {
		d,
		nodes(w) {
			if (w.window_id === DOLPHIN.window_id) {
				const rows = d.items.map((name) => ({ role: "list item", name, states: ["enabled", "selectable", "showing", "visible"] }));
				if (d.renaming) rows.push({ role: "text", name: "", states: ["editable", "showing", "visible"], text: { content: d.buffer } });
				return numbered(rows);
			}
			if (w.window_id === DOLPHIN_DLG.window_id) return numbered([
				{ role: "text", name: "", states: ["editable", "enabled", "focusable", "showing", "visible"], text: { content: d.dlgField } },
				{ role: "push button", name: "OK", states: ["enabled", "showing", "visible"] },
				{ role: "push button", name: "Cancel", states: ["enabled", "showing", "visible"] },
			]);
			return [];
		},
		onInput({ tool, args, state, element }) {
			const id = args.window_id;
			if (id === DOLPHIN.window_id) {
				if (tool === "click" && args.element_index !== undefined) d.selected = element(args).name;
				else if (tool === "press_key" && args.key === "F2" && d.selected) {
					d.renaming = { target: d.selected };
					d.buffer = d.selected;
				} else if (tool === "press_key" && args.key === "Control+a" && d.renaming) d.selectAll = true;
				else if (tool === "type_text" && d.renaming) {
					d.buffer = d.selectAll ? args.text : d.buffer + args.text;
					d.selectAll = false;
				} else if (tool === "press_key" && args.key === "Return" && d.renaming && !ignoreReturn) {
					d.items = d.items.map((n) => (n === d.renaming.target ? d.buffer : n));
					d.renaming = null;
				} else if (tool === "press_key" && args.key === "Control+Shift+N") {
					windows.push(DOLPHIN_DLG);
					state.focused = windows.indexOf(DOLPHIN_DLG);
				}
			}
			if (id === DOLPHIN_DLG.window_id) {
				if (tool === "set_value") d.dlgField = args.value;
				else if (tool === "type_text") d.dlgField += args.text;
				else if ((tool === "click" && element(args).name === "OK") || (tool === "press_key" && args.key === "Return")) {
					d.folderAdded = d.dlgField;
					d.items.push(d.dlgField);
					windows.splice(windows.indexOf(DOLPHIN_DLG), 1);
				}
			}
			return ok(tool);
		},
	};
}

describe("dolphinRename, dolphinNewFolder", () => {
	test("dolphinRename selects, renames inline, and verifies the new name in the tree", async () => {
		const windows = [DOLPHIN];
		const model = dolphinApp(windows);
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["cul-test"] });
		const out = await run(`const w = await waitWindow('cul-test'); return dolphinRename(w, 'note4.txt', 'done4.txt');`);
		assert.deepEqual(out, { renamed: "done4.txt", verified: true });
		assert.deepEqual(model.d.items, ["done4.txt", "other.txt"]);
	});

	test("dolphinRename throws when the old name is still in the view after the rename keys", async () => {
		const windows = [DOLPHIN];
		const fake = fakeDesktop(windows, { focused: 0, app: dolphinApp(windows, { ignoreReturn: true }) });
		const { run } = runtime(fake.desktop, { windows: ["cul-test"] });
		await assert.rejects(run(`const w = await waitWindow('cul-test'); return dolphinRename(w, 'note4.txt', 'done4.txt');`), /rename not applied: "note4.txt" is still in the view/);
	});

	test("dolphinRename names an item that is not in the tree", async () => {
		const windows = [DOLPHIN];
		const fake = fakeDesktop(windows, { focused: 0, app: dolphinApp(windows) });
		const { run } = runtime(fake.desktop, { windows: ["cul-test"] });
		await assert.rejects(run(`const w = await waitWindow('cul-test'); return dolphinRename(w, 'missing.txt', 'x.txt', { timeout: 300 });`), /no item named "missing.txt"/);
	});

	test("dolphinNewFolder fills the name, presses OK, waits for the dialog to close, and sees the folder", async () => {
		const windows = [DOLPHIN];
		const model = dolphinApp(windows);
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		// The dialog is a window of its own: the task names it too.
		const { run } = runtime(fake.desktop, { windows: ["cul-test", "Create New Folder"] });
		const out = await run(`const w = await waitWindow('cul-test'); return dolphinNewFolder(w, 'folder4');`);
		assert.deepEqual(out, { created: "folder4", seen: true });
		assert.equal(model.d.folderAdded, "folder4");
		assert.equal(windows.some((w) => w.window_id === DOLPHIN_DLG.window_id), false);
	});
});

// --- 5. Screenshot helpers --------------------------------------------------

describe("shot", () => {
	test("without a region: one JPEG file in the shots folder, scaled, and no pixel check", async () => {
		const fake = fakeDesktop([KCALC]);
		const channel = fakeChannel();
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, scale: 0.5 });`);
		assert.ok(out.file.startsWith(SHOTS + "/") && out.file.endsWith(".jpg"), out.file);
		assert.equal(out.cropped, false);
		assert.equal(out.scale, 0.5);
		assert.equal(out.width, 600);
		const [capture] = fake.state.captures;
		assert.equal(capture.args.screenshot_file_path, out.file);
		assert.equal(capture.args.format, "jpeg");
		assert.equal(capture.args.scale, 0.5);
		assert.equal(channel.calls.queries.length, 0, "a read: no gate check and no crop");
		assert.equal(existsSync(out.file), true, "the server wrote the file");
	});

	test("with a region: a full-size capture is cropped by the watcher to the region, at scale", async () => {
		const fake = fakeDesktop([KCALC]);
		const channel = fakeChannel();
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: [10, 20, 100, 50], scale: 0.5 });`);
		assert.equal(out.cropped, true);
		assert.deepEqual(out.region, [10, 20, 100, 50]);
		const crop = channel.calls.queries.find((q) => q.op === "crop");
		assert.ok(crop, "a crop was asked for");
		assert.deepEqual(crop.box, [10, 20, 100, 50]);
		assert.equal(crop.scale, 0.5);
		assert.equal(crop.src, fake.state.captures[0].args.screenshot_file_path, "the crop reads the full capture");
		assert.equal(crop.dst, out.file);
		assert.equal(out.width, 50);
		assert.equal(fake.state.captures[0].args.scale, 1, "the capture itself is full size");
	});

	test("an element's bounds are the region, and HiDPI scales the box to image pixels", async () => {
		const fake = fakeDesktop([KCALC], { deviceScale: 2 });
		const channel = fakeChannel();
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: { bounds: { x: 10, y: 20, width: 100, height: 50 } } });`);
		assert.deepEqual(channel.calls.queries.find((q) => q.op === "crop").box, [20, 40, 200, 100]);
	});

	test("element bounds in desktop coordinates are made window-relative; bounds that fit neither frame are refused", async () => {
		const framed = { ...KCALC, bounds: { x: 1000, y: 500, width: 1200, height: 800 } };
		const fake = fakeDesktop([framed]);
		const channel = fakeChannel();
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: { bounds: { x: 1210, y: 620, width: 100, height: 50 } } });`);
		assert.deepEqual(channel.calls.queries.find((q) => q.op === "crop").box, [210, 120, 100, 50]);
		// Window coordinates that fit are taken as they are; a box that fits neither frame is refused.
		assert.deepEqual(await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: { bounds: { x: 50, y: 40, width: 100, height: 50 } }, file: 'elem-bounds.jpg' }).then((r) => r.region);`), [50, 40, 100, 50]);
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: { bounds: { x: -20, y: 40, width: 100, height: 50 } } });`), /element bounds do not match the window/);
	});

	test("without the pixel watcher a region shot keeps the whole window and says why", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: [0, 0, 10, 10] });`);
		assert.equal(out.cropped, false);
		assert.match(out.why, /no pixel watcher/);
		assert.equal(out.file, fake.state.captures[0].args.screenshot_file_path);
	});

	test("when the watcher cannot crop, the whole window is kept and the reason is given", async () => {
		const fake = fakeDesktop([KCALC]);
		const channel = fakeChannel();
		const query = channel.query.bind(channel);
		channel.query = async (request) => (request.op === "crop" ? { ok: false, error: "pixel checks need Pillow" } : query(request));
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: [0, 0, 10, 10] });`);
		assert.equal(out.cropped, false);
		assert.match(out.why, /crop failed: pixel checks need Pillow/);
		assert.equal(out.file, fake.state.captures[0].args.screenshot_file_path);
	});

	test("a file outside the shots folder is refused before any capture", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel() });
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return shot({ win: w, file: '/etc/x.jpg' });`), /a file must be inside/);
		assert.equal(fake.state.captures.length, 0);
	});

	test("afterMs waits before the capture", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const started = Date.now();
		await run(`const w = await waitWindow('KCalc'); return shot({ win: w, afterMs: 400 });`);
		assert.ok(Date.now() - started >= 380, "the wait happened");
	});

	test("a bad region is an error before anything is captured", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel() });
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: [1, 2, 3] });`), /region is \[x, y, w, h\]/);
		assert.equal(fake.state.captures.length, 0);
	});
});

describe("changed", () => {
	test("true when the watcher's ratio reaches minRatio, false below it; the burst runs between two captures", async () => {
		const fake = fakeDesktop([KCALC]);
		const channel = fakeChannel({ ratios: [0.2, 0] });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel, logs });
		const yes = await run(`const w = await waitWindow('KCalc'); return changed(w, [0, 0, 200, 100], () => w.press('F2'), { afterMs: 5 });`);
		assert.equal(yes, true);
		const no = await run(`const w = await waitWindow('KCalc'); return changed(w, [0, 0, 200, 100], null, { afterMs: 5 });`);
		assert.equal(no, false);
		const methods = fake.rpcs.map((r) => r.tool);
		const first = methods.indexOf("screenshot");
		assert.ok(methods.indexOf("press_key") > first && methods.indexOf("press_key") < methods.indexOf("screenshot", first + 1), "the key press is between the captures");
		assert.match(logs.join("\n"), /changed 0,0,200,100: yes \(20\.00% of the pixels\)/);
	});

	test("the diff is asked for the two captures and the region in image pixels, with the threshold", async () => {
		const fake = fakeDesktop([KCALC], { deviceScale: 2 });
		const channel = fakeChannel({ ratios: [0] });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		await run(`const w = await waitWindow('KCalc'); return changed(w, [10, 10, 40, 20], null, { afterMs: 1, threshold: 30, minRatio: 0.5 });`);
		const diff = channel.calls.queries.find((q) => q.op === "diff");
		assert.equal(diff.a, fake.state.captures[0].args.screenshot_file_path);
		assert.equal(diff.b, fake.state.captures[1].args.screenshot_file_path);
		assert.deepEqual(diff.box, [20, 20, 80, 40]);
		assert.equal(diff.threshold, 30);
	});

	test("without the pixel watcher it throws before any capture or input", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run, sandbox } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return changed(w, [0, 0, 5, 5], () => { globalThis.ran = true; });`), /changed needs the pixel check/);
		assert.equal(fake.state.captures.length, 0, "no capture");
		assert.equal(sandbox.ran, undefined, "the burst did not run");
	});

	test("a watcher error reaches the script as the error", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel({ failDiff: "pixel checks need Pillow" }) });
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return changed(w, [0, 0, 5, 5], null, { afterMs: 1 });`), /diff failed: pixel checks need Pillow/);
	});
});

// --- 6. Sending images ------------------------------------------------------

describe("show and the images a run sends", () => {
	const jpg = join(SHOTS, "send-me.jpg");
	writeFileSync(jpg, Buffer.from("JPEGDATA"), { mode: 0o600 });

	test("shownFiles finds the markers in a value, nested up to depth 4, and nothing else", () => {
		assert.deepEqual(shownFiles({ __gcShow: "/a.jpg" }), ["/a.jpg"]);
		assert.deepEqual(shownFiles([{ x: { __gcShow: "/b.jpg" } }, { __gcShow: "/c.png" }]), ["/b.jpg", "/c.png"]);
		assert.deepEqual(shownFiles({ deep: { a: { b: { c: { d: { __gcShow: "/too-deep.jpg" } } } } } }), []);
		assert.deepEqual(shownFiles({ file: "/not-a-marker.jpg" }), []);
	});

	test("readShown sends a file from the shots folder as base64, and refuses the rest with a note", () => {
		const sent = readShown([jpg], SHOTS);
		assert.deepEqual(sent.images, [{ data: Buffer.from("JPEGDATA").toString("base64"), mimeType: "image/jpeg" }]);
		assert.deepEqual(sent.notes, []);

		const outside = join(STATE, "outside.jpg");
		writeFileSync(outside, "x");
		const link = join(SHOTS, "escape.jpg");
		try {
			symlinkSync(outside, link);
		} catch {
			// symlinks not allowed here: the other checks still run
		}
		const refused = readShown([outside, join(SHOTS, "nope.jpg"), join(SHOTS, "x.gif"), link], SHOTS);
		assert.equal(refused.images.length, 0);
		assert.match(refused.notes[0], /outside the shots folder/);
		assert.match(refused.notes[1], /does not exist/);
		assert.match(refused.notes[2], /not a \.jpg or \.png/);
		assert.match(refused.notes[3], /outside the shots folder/, "a symlink out is refused");
	});

	test("at most two images per run; the rest are named in notes", () => {
		const files = ["a.jpg", "b.jpg", "c.jpg"].map((name) => join(SHOTS, name));
		for (const file of files) writeFileSync(file, "x");
		const out = readShown(files, SHOTS);
		assert.equal(out.images.length, 2);
		assert.match(out.notes[0], /at most 2 images per run/);
	});

	test("a file over the size limit is not sent", () => {
		const big = join(SHOTS, "big.png");
		writeFileSync(big, Buffer.alloc(ds.MAX_SHOWN_BYTES + 1));
		const out = readShown([big], SHOTS);
		assert.equal(out.images.length, 0);
		assert.match(out.notes[0], /not a file under/);
	});

	test("formatOutcome shows a marker as text and counts the REPL's own attachments as not sent", () => {
		const text = formatOutcome({ ok: true, value: { note: "shot", img: { __gcShow: jpg } }, logs: [], timedOut: false, images: [{ data: "A", mimeType: "image/png" }], elapsedMs: 3 }, 90, "", ["not sent: x"]);
		assert.match(text, /value: \{"note":"shot","img":"\[image: .*send-me\.jpg\]"\}/);
		assert.match(text, /1 screenshot\(s\) not sent: return show\(file\)/);
		assert.match(text, /not sent: x$/);
	});

	test("prepareShotDir makes the folder private and removes old files only", () => {
		const dir = join(STATE, "prep", "shots");
		prepareShotDir(dir);
		assert.equal(statSync(dir).mode & 0o777, 0o700);
		const old = join(dir, "old.jpg");
		const fresh = join(dir, "fresh.jpg");
		writeFileSync(old, "o");
		writeFileSync(fresh, "f");
		const hour = Date.now() / 1000 - 3600;
		utimesSync(old, hour, hour);
		prepareShotDir(dir, Date.now(), 30 * 60 * 1000);
		assert.deepEqual(readdirSync(dir).sort(), ["fresh.jpg"]);
	});

	test("a run that returns show(file) sends that image, and drops the REPL's own attachment", async () => {
		const wrapper = join(STATE, "fake-computer-use-linux");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		try {
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			const result = await tool.execute("show-1", { code: `SHOWFILE:${jpg}`, windows: ["KCalc"] }, undefined, undefined, {});
			const text = result.content.find((b) => b.type === "text").text;
			assert.match(text, /\[image: .*send-me\.jpg\]/);
			assert.match(text, /1 screenshot\(s\) not sent/, "the REPL's attachment is named as not sent");
			const images = result.content.filter((b) => b.type === "image");
			assert.equal(images.length, 1, "only the shown image is sent");
			assert.equal(images[0].data, Buffer.from("JPEGDATA").toString("base64"));
			assert.equal(images[0].mimeType, "image/jpeg");
			assert.equal(result.details.shown, 1);
		} finally {
			control.reset("test finished");
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	});
});

function fakePi() {
	const tools = [];
	return {
		tools,
		registerTool(tool) {
			tools.push(tool);
		},
		on() {},
	};
}

// --- 7. Allow-list and takeover gate -----------------------------------------

describe("helper input goes through the guard", () => {
	test("clickByName on a window not in the allow-list is refused before any input", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const z = await waitWindow('Zen'); return clickByName(z, 'Close tab')"), /window not in allow-list: Zen Browser \(allowed: KCalc\)/);
		assert.equal(fake.rpcs.filter((r) => ["click", "activate_window", "press_key", "type_text"].includes(r.tool)).length, 0);
	});

	test("a helper's input is recorded as a takeover span, and waits for the gate like any input", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const channel = fakeChannel({ checkRemaining: 0 });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		await run("const w = await waitWindow('KCalc'); await clickByName(w, 'Equals');");
		assert.ok(channel.calls.spans.length >= 1, "the click left a span");
		assert.ok(channel.calls.queries.some((q) => q.op === "check"), "the gate asked the watcher before the click");
	});

	test("with the operator using the input, a helper waits for the gate before its input", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		let checks = 0;
		const channel = fakeChannel();
		const base = channel.query.bind(channel);
		channel.query = async (request) => {
			if (request.op === "check") {
				checks += 1;
				return { ok: true, state: "active", last_user: 1, remaining: checks < 3 ? 0.3 : 0 };
			}
			return base(request);
		};
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel });
		const started = Date.now();
		assert.equal(await run("const w = await waitWindow('KCalc'); return clickByName(w, 'Equals')"), "Equals");
		assert.ok(checks >= 3, "the gate was asked until the operator was idle");
		assert.ok(Date.now() - started >= 400, "the helper waited");
	});
});

after(() => {
	rmSync(STATE, { recursive: true, force: true });
});
