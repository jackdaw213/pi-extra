// desktop_script helper tests (node:test): the helper library (desktop-helpers.ts) and the
// screenshot path (shot, changed, show), run in the real prelude against the fake desktop
// (test/fake-desktop.mjs). Nothing reaches a desktop: no input, no screenshot of a real window.
// Run from the kde-agent folder: npm test.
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
import { fakeDesktop, inputsSince, KCALC, ZEN, KONSOLE } from "./fake-desktop.mjs";
import { fileURLToPath } from "node:url";

register("./hooks.mjs", import.meta.url);
process.env.KDE_AGENT_TAKEOVER = "off";
process.env.KDE_AGENT_OVERLAY = "off";
const STATE = mkdtempSync(join(tmpdir(), "gc-helpers-state-"));
process.env.KDE_AGENT_STATE_DIR = STATE;
process.env.KDE_AGENT_PILL_DIR = mkdtempSync(join(tmpdir(), "gc-helpers-pill-"));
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

	test("the helper source has no backslash, backtick or dollar-brace (it is a String.raw template)", () => {
		const body = HELPERS_SOURCE;
		assert.equal(body.includes("\\"), false, "backslash");
		assert.equal(body.includes("`"), false, "backtick");
		assert.equal(body.includes("${"), false, "dollar-brace");
	});

	test("the helpers come after the guard, so their input goes through it", () => {
		const prelude = buildPrelude(true, ["KCalc"], undefined, SHOTS);
		assert.ok(prelude.indexOf("d.call = async") > 0, "the guard wraps d.call");
		assert.ok(prelude.indexOf("d.call = async") < prelude.indexOf("g.waitWindow = async"), "guard first, helpers second");
		assert.ok(prelude.indexOf("const SHOT_DIR") < prelude.indexOf("g.shot = async"), "the shots folder is set before shot is defined");
	});

	test("every helper is defined in the script's global scope", async () => {
		const { run } = runtime(fakeDesktop([KCALC, ZEN]).desktop, { windows: ["KCalc"] });
		const names = ["waitWindow", "focusAndCheck", "dialog", "clickByName", "fill", "expectText", "menu", "saveAs", "dolphinRename", "dolphinNewFolder", "typeInto", "shot", "changed", "show", "windowIds", "look", "clickTree"];
		const found = await run(`return [${names.map((n) => `typeof ${n}`).join(", ")}]`);
		assert.deepEqual(found, names.map(() => "function"));
	});

	test("the description names every helper, once, in one line each", () => {
		for (const name of ["waitWindow", "focusAndCheck", "dialog", "clickByName", "fill", "menu", "expectText", "saveAs", "dolphinRename", "dolphinNewFolder", "typeInto", "shot", "changed", "show", "windowIds", "look", "clickTree"]) {
			assert.match(DESCRIPTION, new RegExp(`${name}\\(`), name);
		}
		assert.match(DESCRIPTION, /Verify with text first/);
		assert.match(DESCRIPTION, /show\(file or shot result\) sends an image/);
		assert.match(DESCRIPTION, /the last 3/);
		assert.ok(DESCRIPTION.length < 3200, `description is ${DESCRIPTION.length} chars`);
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
		assert.equal(out, true, "a boolean: the item is on after the action");
		assert.equal(model.m.lineNumbers, true);
	});

	test("a check item already in the wanted state is left alone (no click on it)", async () => {
		const model = menuApp();
		model.m.lineNumbers = true;
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers'], { set: true });`);
		assert.equal(out, true);
		assert.equal(model.m.clicks.includes("Show Line Numbers"), false);
		assert.equal(model.m.lineNumbers, true);
	});

	test("without set, the check item is chosen and the result is its state after the click (a boolean)", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run(`const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers']);`);
		assert.equal(out, true);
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
				{ role: "dialog", name: DOLPHIN_DLG.title, states: ["active", "showing", "visible"] },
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
				else if (tool === "press_key" && args.key === "Escape") {
					// Cancel: the dialog closes, the main window takes the focus back.
					windows.splice(windows.indexOf(DOLPHIN_DLG), 1);
					state.focused = windows.indexOf(DOLPHIN);
					d.dlgField = "";
				}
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

describe("dolphinNewFolder: its own dialog, and a dialog an earlier run left open", () => {
	const modalOver = (windows) => (id) => windows.includes(DOLPHIN_DLG) && id === DOLPHIN.window_id;

	test("with only the main window listed, the dialog it opens is allowed (same app) and the folder is made", async () => {
		const windows = [DOLPHIN];
		const model = dolphinApp(windows);
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["cul-test"], logs });
		assert.deepEqual(await run("const w = await waitWindow('cul-test'); return dolphinNewFolder(w, 'folder4');"), { created: "folder4", seen: true });
		assert.equal(model.d.folderAdded, "folder4");
		assert.equal(logs.filter((l) => l === "allowed dialog: Create New Folder — Dolphin (same app as cul-test — Dolphin)").length, 1, "noted once");
	});

	test("a dialog left open by an earlier run, listed now: it is cancelled, and the new folder is made", async () => {
		const windows = [DOLPHIN, DOLPHIN_DLG];
		const model = dolphinApp(windows);
		const fake = fakeDesktop(windows, { focused: 1, app: model, refuseFocus: modalOver(windows) });
		const { run, logs } = runtime(fake.desktop, { windows: ["cul-test", "Create New Folder"] });
		assert.deepEqual(await run("const w = await waitWindow('cul-test'); return dolphinNewFolder(w, 'folder4');"), { created: "folder4", seen: true });
		assert.equal(model.d.folderAdded, "folder4");
		assert.equal(windows.filter((w) => w.window_id === DOLPHIN_DLG.window_id).length, 0, "the dialog closed");
		assert.ok(logs.some((l) => l === 'closed "Create New Folder — Dolphin" left open by an earlier run'), "the close is logged");
	});

	test("the same leftover, not listed: nothing is sent, and the error says to list it", async () => {
		const windows = [DOLPHIN, DOLPHIN_DLG];
		const model = dolphinApp(windows);
		const fake = fakeDesktop(windows, { focused: 1, app: model, refuseFocus: modalOver(windows) });
		const { run } = runtime(fake.desktop, { windows: ["cul-test"] });
		const from = fake.rpcs.length;
		await assert.rejects(
			run("const w = await waitWindow('cul-test'); return dolphinNewFolder(w, 'folder4');"),
			/"Create New Folder — Dolphin" is still open from an earlier run and holds the focus: add its title to windows, so this run can close it\./,
		);
		assert.equal(model.d.folderAdded, null);
		assert.deepEqual(inputsSince(fake.rpcs, from), [], "no input was sent");
	});
});

describe("focusAndCheck: a dialog of the same app that holds the focus", () => {
	test("the error names the window that has the focus and says a dialog is open over the window", async () => {
		const windows = [DOLPHIN, DOLPHIN_DLG];
		const fake = fakeDesktop(windows, { focused: 1, app: dolphinApp(windows), refuseFocus: (id) => id === DOLPHIN.window_id });
		const { run } = runtime(fake.desktop, { windows: ["cul-test", "Create New Folder"] });
		await assert.rejects(
			run("const w = await waitWindow('cul-test'); return focusAndCheck(w, { tries: 1 });"),
			/^Error: focus not on "cul-test — Dolphin": "Create New Folder — Dolphin", a window of the same app, has it \(a dialog is open over it; close that dialog first\)$/,
		);
	});

	test("another app holding the focus keeps the plain message", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1, focusable: false });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const w = await waitWindow('KCalc'); return focusAndCheck(w, { tries: 1 });"), /^Error: focus not on "KCalc" \(/);
	});
});

describe("menu: the result is a boolean, and an unreadable state is an error", () => {
	test("a plain item (no check state) is chosen, and the result is true", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Edit']);"), true);
		assert.deepEqual(model.m.clicks, ["Edit"]);
	});

	test("set true on an item the click left off is an error that says so (a boolean is never guessed)", async () => {
		const model = menuApp();
		const stuck = model.onInput;
		model.onInput = (ctx) => {
			if (ctx.tool === "click" && ctx.args.element_index !== undefined && ctx.element(ctx.args).name === "Show Line Numbers") {
				model.m.clicks.push("Show Line Numbers");
				model.m.open = false;
				return ok(ctx.tool);
			}
			return stuck(ctx);
		};
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers'], { set: true });"), /"Show Line Numbers" is off after the click; wanted on/);
	});

	test("a check item whose state cannot be read after the click throws, and does not return a guess", async () => {
		const model = menuApp();
		const base = model.nodes;
		model.nodes = (w, st) => base(w, st).map((n) => (n.name === "Show Line Numbers" && model.m.clicks.includes("Show Line Numbers") ? { ...n, states: ["enabled", "sensitive", "showing", "visible"] } : n));
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Show Line Numbers'], { set: true });"), /the checked state of "Show Line Numbers" cannot be read after the click/);
	});
});

// A Kate-like document: one editable text area. Its text reads as a character count only (no text), and that count
// stays 0 (as Kate's did in the live runs; countTracks: true makes it follow the text). The title marks the change
// with a star, as Kate does. `clicks` records the bounds of each element click.
const DOC_WIN = { window_id: 620, title: "Untitled — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
function kateDocApp(win, areas = [{}], { readableText = false, titleTracks = true, countTracks = false, ignoreTyping = false } = {}) {
	const doc = { text: "", focused: null, clicks: [] };
	return {
		doc,
		nodes(w) {
			if (w.window_id !== win.window_id) return [];
			const rows = [{ role: "frame", name: w.title, states: ["active", "showing", "visible"] }];
			areas.forEach((area, i) => {
				const states = ["editable", "enabled", "focusable", "multi-line", "sensitive", ...(doc.focused === i ? ["focused"] : []), ...(area.showing ? ["showing", "visible"] : [])];
				rows.push({ role: "text", name: "", states, ...(area.bounds ? { bounds: area.bounds } : {}), text: readableText ? { content: doc.text } : { caret_offset: 0, character_count: countTracks ? doc.text.length : 0 } });
			});
			return numbered(rows);
		},
		onInput({ tool, args, element, windows }) {
			if (tool === "click" && args.element_index !== undefined) {
				const el = element(args);
				doc.clicks.push(el.bounds ? el.bounds : null);
				doc.focused = areas.findIndex((a) => a.bounds && el.bounds && a.bounds.x === el.bounds.x && a.bounds.y === el.bounds.y);
				if (doc.focused < 0) doc.focused = 0;
			} else if (tool === "type_text" && args.window_id === win.window_id && !ignoreTyping) {
				doc.text += args.text;
				if (titleTracks) win.title = `Untitled (${doc.text}) * — Kate`;
			}
			return ok(tool);
		},
	};
}

describe("typeInto: type into the editor and check that the text landed", () => {
	test("an editor with no bounds: the text is typed, and the title's star shows the change", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win);
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await waitWindow('Untitled'); return typeInto(w, 'hello');"), { typed: "hello", verified: "title" });
		assert.equal(model.doc.text, "hello");
		assert.equal(model.doc.clicks.length, 0, "no bounds, so no click");
	});

	test("an editor whose character count grows verifies the typing (no text, no title change)", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win, [{}], { countTracks: true, titleTracks: false });
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await waitWindow('Untitled'); return typeInto(w, 'four');"), { typed: "four", verified: "count" });
	});

	test("an editor with bounds gets the text by its text route, unclicked; the text read back from the editor verifies it", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win, [{ bounds: { x: 10, y: 40, width: 800, height: 500 }, showing: true }], { readableText: true, titleTracks: false });
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await waitWindow('Untitled'); return typeInto(w, 'hi there');"), { typed: "hi there", verified: "text" });
		assert.deepEqual(model.doc.clicks, [], "the editor was not clicked: a click would take the focus");
	});

	test("of several editors, the largest shown one gets the text", async () => {
		const win = { ...DOC_WIN };
		const small = { bounds: { x: 0, y: 0, width: 100, height: 20 }, showing: true };
		const big = { bounds: { x: 10, y: 40, width: 800, height: 500 }, showing: true };
		const model = kateDocApp(win, [small, big], { readableText: true, titleTracks: false });
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await run("const w = await waitWindow('Untitled'); return typeInto(w, 'x');");
		const typed = fake.rpcs.filter((r) => r.tool === "type_text" && r.args.element_index !== undefined);
		assert.deepEqual(typed.map((r) => r.args.element_index), [2], "the text went to the large shown editor (row 2)");
		assert.deepEqual(model.doc.clicks, [], "and that editor was not clicked");
	});

	test("when nothing changes (no text, no count, no title change) it throws, and says so", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win, [{}], { ignoreTyping: true, titleTracks: false });
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const w = await waitWindow('Untitled'); return typeInto(w, 'lost', { verifyMs: 400 });"), /typeInto: the text did not show in "Untitled — Kate" \(the editor text, its count and the title did not change; the title is "Untitled — Kate"\)/);
	});

	test("a window with no editable text area throws, and names what it saw", async () => {
		const win = { ...DOC_WIN };
		const fake = fakeDesktop([win], { focused: 0, app: { nodes: (w) => (w.window_id === win.window_id ? numbered([{ role: "frame", name: w.title }, { role: "label", name: "Read only" }]) : []), onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const w = await waitWindow('Untitled'); return typeInto(w, 'x', { timeout: 300 });"), /no editable text area in "Untitled — Kate"\. Names here: "Untitled — Kate", "Read only"/);
	});

	test("the helper is a method of a window handle and of desktop, and the description names it", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win);
		const fake = fakeDesktop([win], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await desktop.window('Untitled'); return w.typeInto('ok');"), { typed: "ok", verified: "title" });
		assert.equal(await run("return typeof desktop.typeInto"), "function");
		assert.match(DESCRIPTION, /await typeInto\(win, 'text'\)/);
	});

	test("the text goes through the editor's text route: no focus moves, and no activate_window is sent", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win);
		const fake = fakeDesktop([win, KCALC], { focused: 1, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await waitWindow('Untitled'); return typeInto(w, 'hello');"), { typed: "hello", verified: "title" });
		assert.equal(model.doc.text, "hello");
		assert.equal(fake.state.focused, 1, "KCalc keeps the focus");
		assert.equal(fake.rpcs.some((r) => r.tool === "activate_window"), false);
		const typed = fake.rpcs.filter((r) => r.tool === "type_text");
		assert.equal(typed.length, 1);
		assert.equal(typed[0].args.delivery, "background");
		assert.equal(typed[0].args.element_index !== undefined, true, "the typing is aimed at the editor element");
	});

	test("when the editor's text route refuses and nothing landed, the text is typed with the focus, once", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win);
		const base = model.onInput;
		model.onInput = (call) => {
			if (call.tool === "type_text" && call.args.element_index !== undefined) throw new Error("the field refused EditableText");
			return base(call);
		};
		const fake = fakeDesktop([win, KCALC], { focused: 1, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const w = await waitWindow('Untitled'); return typeInto(w, 'hello', { verifyMs: 400 });"), { typed: "hello", verified: "title" });
		assert.equal(model.doc.text, "hello", "typed once");
		assert.ok(fake.rpcs.some((r) => r.tool === "activate_window" && r.args.window_id === win.window_id), "the editor's window was focused for the fallback");
	});

	test("when the route refuses and the fallback changes nothing, the error names the route failure", async () => {
		const win = { ...DOC_WIN };
		const model = kateDocApp(win, [{}], { ignoreTyping: true, titleTracks: false });
		const base = model.onInput;
		model.onInput = (call) => {
			if (call.tool === "type_text" && call.args.element_index !== undefined) throw new Error("the field refused EditableText");
			return base(call);
		};
		const fake = fakeDesktop([win, KCALC], { focused: 1, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const w = await waitWindow('Untitled'); return typeInto(w, 'lost', { verifyMs: 300 });"), /did not show .*; the editor text route failed: the field refused EditableText/);
	});
});

// --- 5. Screenshot helpers --------------------------------------------------

describe("shot", () => {
	test("without a window it says how to get one", async () => {
		const fake = fakeDesktop([KCALC]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel() });
		await assert.rejects(
			run(`return shot({ scale: 0.5 });`),
			/shot needs \{win: <window>\}: get one with await waitWindow\('part of the title'\) or await desktop\.focused\(\)/,
		);
		assert.equal(fake.state.captures.length, 0, "nothing is captured without a window");
	});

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

	test("at most three images per run; the rest are named in notes", () => {
		const files = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"].map((name) => join(SHOTS, name));
		for (const file of files) writeFileSync(file, "x");
		const out = readShown(files, SHOTS);
		assert.equal(out.images.length, 3);
		assert.match(out.notes[0], /at most 3 images per run/);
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
		assert.match(text, /1 screenshot\(s\) from the REPL not sent: use shot\(\) or show\(file\)/);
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

	test("prepareShotDir keeps the key press's and kde-agent shot's pictures (agent/screen.py keeps six of each)", () => {
		const dir = join(STATE, "prep-screen", "shots");
		prepareShotDir(dir);
		const hour = Date.now() / 1000 - 3600;
		for (const name of ["press-1797151230109.jpg", "shot-1797151230110.png", "old.jpg"]) {
			writeFileSync(join(dir, name), "x");
			utimesSync(join(dir, name), hour, hour);
		}
		prepareShotDir(dir, Date.now(), 30 * 60 * 1000);
		assert.deepEqual(readdirSync(dir).sort(), ["press-1797151230109.jpg", "shot-1797151230110.png"]);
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
			assert.match(text, /1 screenshot\(s\) from the REPL not sent/, "the REPL's attachment is named as not sent");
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

describe("the send list, raw screenshots and show inputs", () => {
	const SENT = "__gcSend:";
	const markers = (logs) => logs.filter((l) => l.startsWith(SENT)).map((l) => l.slice(SENT.length));

	test("shot adds its file to the send list; send:false does not", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, scale: 0.5 });`);
		assert.deepEqual(markers(logs), [out.file]);
		await run(`const w = await waitWindow('KCalc'); return shot({ win: w, send: false });`);
		assert.deepEqual(markers(logs), [out.file], "no second marker");
	});

	test("a region shot sends the cropped file, and the full capture is not sent", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel(), logs });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, region: [10, 20, 100, 50] });`);
		assert.deepEqual(markers(logs), [out.file]);
		assert.notEqual(out.file, fake.state.captures[0].args.screenshot_file_path, "the capture is not the file sent");
	});

	test("a raw win.screenshot() gets a jpeg file in the shots folder, no image, and is sent", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		const meta = await run(`const w = await waitWindow('KCalc'); return await w.screenshot({ format: 'jpeg' });`);
		const args = fake.state.captures[0].args;
		assert.ok(args.screenshot_file_path.startsWith(SHOTS + "/") && args.screenshot_file_path.endsWith(".jpg"), args.screenshot_file_path);
		assert.equal(args.attach, false, "the REPL attaches nothing");
		assert.equal(meta.file_path, args.screenshot_file_path, "the result names the file");
		assert.deepEqual(markers(logs), [args.screenshot_file_path]);
		assert.equal(existsSync(args.screenshot_file_path), true);
	});

	test("a raw screenshot without a format is a png, and desktop.screenshot() counts too", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		await run("return await desktop.screenshot({ scale: 0.5 })");
		const args = fake.state.captures[0].args;
		assert.ok(args.screenshot_file_path.endsWith(".png"), args.screenshot_file_path);
		assert.deepEqual(markers(logs), [args.screenshot_file_path]);
	});

	test("a file the model names for a screenshot is left as it is, and is not sent", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		const mine = join(SHOTS, "mine.jpg");
		await run(`return await desktop.screenshot({ format: 'jpeg', screenshot_file_path: ${JSON.stringify(mine)} })`);
		assert.equal(fake.state.captures[0].args.screenshot_file_path, mine);
		assert.equal(fake.state.captures[0].args.attach, undefined);
		assert.deepEqual(markers(logs), []);
	});

	test("the pixel captures of changed() are internal: none is sent", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], channel: fakeChannel({ ratios: [0] }), logs });
		await run(`const w = await waitWindow('KCalc'); return changed(w, [0, 0, 5, 5], null, { afterMs: 1 });`);
		assert.equal(fake.state.captures.length, 2, "two captures were taken");
		assert.deepEqual(markers(logs), []);
	});

	test("the send list is reset by each run", async () => {
		const fake = fakeDesktop([KCALC]);
		const session = runtime(fake.desktop, { windows: ["KCalc"] });
		await session.run(`const w = await waitWindow('KCalc'); return shot({ win: w });`);
		assert.equal(await session.run("return desktop.__gcState.sent.length"), 1);
		runInContext(buildPrelude(true, ["KCalc"], undefined, SHOTS), session.sandbox);
		assert.equal(await session.run("return desktop.__gcState.sent.length"), 0);
	});

	test("show takes a path, a shot result, or a screenshot result, and sends each", async () => {
		const fake = fakeDesktop([KCALC]);
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		const out = await run(`const w = await waitWindow('KCalc'); const s = await shot({ win: w, scale: 0.5 }); const raw = await w.screenshot({ format: 'jpeg' }); return { file: s.file, byShot: show(s).__gcShow, byPath: show(s.file).__gcShow, byMeta: show(raw).__gcShow, rawFile: raw.file_path };`);
		assert.equal(out.byShot, out.file);
		assert.equal(out.byPath, out.file);
		assert.equal(out.byMeta, out.rawFile);
		assert.ok(markers(logs).includes(out.file) && markers(logs).includes(out.rawFile), "show sent both");
	});

	test("show names what it got when it is not a file, a shot or a screenshot", async () => {
		const { run } = runtime(fakeDesktop([KCALC]).desktop, { windows: ["KCalc"] });
		await assert.rejects(run("return show(5)"), /show needs a file path, a shot\(\) result, or a screenshot result with file_path \(got number 5\)/);
		await assert.rejects(run("return show(null)"), /\(got null\)/);
		await assert.rejects(run("return show({ width: 3, height: 2 })"), /\(got an object with keys width, height\)/);
		await assert.rejects(run("return show(Promise.resolve(1))"), /show got a promise: write await first/);
	});

	test("a capture refused as not focused exactly is retried once after a focus", async () => {
		const fake = fakeDesktop([KCALC], { focused: null });
		let refused = 0;
		const call = fake.desktop.call;
		fake.desktop.call = async (tool, args) => {
			if (tool === "screenshot" && refused === 0) {
				refused += 1;
				throw new Error("window could not be focused exactly; no capture");
			}
			return call(tool, args);
		};
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const out = await run(`const w = await waitWindow('KCalc'); return shot({ win: w, scale: 0.5 });`);
		assert.equal(refused, 1);
		assert.equal(out.cropped, false);
		assert.ok(fake.rpcs.some((r) => r.tool === "activate_window"), "the window was focused before the retry");
		assert.equal(fake.state.captures.length, 1, "the retry captured");
	});

	test("any other capture error is not retried", async () => {
		const fake = fakeDesktop([KCALC]);
		const call = fake.desktop.call;
		fake.desktop.call = async (tool, args) => {
			if (tool === "screenshot") throw new Error("the capture backend is gone");
			return call(tool, args);
		};
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run(`const w = await waitWindow('KCalc'); return shot({ win: w });`), /the capture backend is gone/);
		assert.equal(fake.rpcs.some((r) => r.tool === "activate_window"), false);
	});

	test("the focus a refused capture needs is logged as the capture's, not as a plain script focus", async () => {
		const fake = fakeDesktop([KCALC], { focused: null });
		const logs = [];
		let refused = 0;
		const call = fake.desktop.call;
		fake.desktop.call = async (tool, args) => {
			if (tool === "screenshot" && refused === 0) {
				refused += 1;
				throw new Error("window could not be focused exactly; no capture");
			}
			return call(tool, args);
		};
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		await run(`const w = await waitWindow('KCalc'); return shot({ win: w, scale: 0.5 });`);
		assert.deepEqual(logs.filter((l) => l.startsWith("__gcFocus:")), ["__gcFocus:screenshot|screenshot raises the window", "__gcFocus:activate_window|a capture needs the window focused"], "the capture's own raise, then the focus the refused capture needed");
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

const OFF_LIST = /window not in allow-list: Zen Browser \(allowed: KCalc\)/;

describe("helpers as methods: desktop.X and win.X", () => {
	const HANDLE_HELPERS = ["fill", "menu", "saveAs", "clickByName", "expectText", "dolphinRename", "dolphinNewFolder", "typeInto", "focusAndCheck", "shot", "look", "clickTree"];
	const DESKTOP_HELPERS = ["waitWindow", "focusAndCheck", "dialog", "clickByName", "fill", "menu", "expectText", "saveAs", "dolphinRename", "dolphinNewFolder", "typeInto", "shot", "changed", "show", "windowIds", "look", "clickTree"];

	test("every helper is also a method of desktop, and it is the same function", async () => {
		const { run } = runtime(fakeDesktop([KCALC]).desktop, { windows: ["KCalc"] });
		assert.deepEqual(await run(`return [${DESKTOP_HELPERS.map((n) => `desktop.${n} === ${n}`).join(", ")}]`), DESKTOP_HELPERS.map(() => true));
	});

	test("window handles from window, windows, focused and waitWindow have the helper methods", async () => {
		const { run } = runtime(fakeDesktop([KCALC, ZEN], { focused: 0 }).desktop, { windows: ["KCalc"] });
		const check = (code) => run(`const w = ${code}; return [${HANDLE_HELPERS.map((n) => `typeof w.${n} === 'function'`).join(", ")}];`);
		for (const code of ["await desktop.window('KCalc')", "(await desktop.windows())[0]", "await desktop.focused()", "await waitWindow('KCalc')"]) {
			assert.deepEqual(await check(code), HANDLE_HELPERS.map(() => true), code);
		}
	});

	test("the helper methods are not enumerable, so the handle's JSON does not change", async () => {
		const { run } = runtime(fakeDesktop([KCALC]).desktop, { windows: ["KCalc"] });
		assert.deepEqual(await run("const w = await desktop.window('KCalc'); return [Object.keys(w).includes('fill'), JSON.parse(JSON.stringify(w)).title]"), [false, KCALC.title]);
	});

	test("win.fill and win.clickByName work like the helpers", async () => {
		const model = formApp();
		const fake = fakeDesktop([FORM], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		assert.deepEqual(await run("const w = await desktop.window('CUL Test Form'); return w.fill({ Name: 'Ada', 'I agree': true });"), { Name: "ok", "I agree": "ok" });
		assert.equal(await run("const w = await desktop.window('CUL Test Form'); return w.clickByName('Send');"), "Send");
		assert.equal(model.f.submitted, true);
	});

	test("win.menu works on a Kate-like window", async () => {
		const model = menuApp();
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("const w = await desktop.window('note4.txt'); return w.menu(['View', 'Show Line Numbers'], { set: true });"), true);
	});

	test("the helper methods go through the allow-list: a window not listed is refused, nothing is sent", async () => {
		const fake = fakeDesktop([KCALC, ZEN]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const z = await desktop.window('Zen'); return z.clickByName('Close tab')"), OFF_LIST);
		await assert.rejects(run("const z = await desktop.window('Zen'); return z.fill({ Search: 'x' })"), /window not in allow-list: Zen Browser/);
		assert.equal(fake.rpcs.filter((r) => ["click", "activate_window", "press_key", "type_text", "set_value"].includes(r.tool)).length, 0);
	});

	test("a terminal handle keeps its helper methods refused", async () => {
		const fake = fakeDesktop([ZEN, KONSOLE]);
		const { run } = runtime(fake.desktop, { windows: ["Zen", "Konsole"] });
		await assert.rejects(run("const k = (await desktop.windows())[1]; return k.clickByName('x')"), /off limits/);
		await assert.rejects(run("const k = (await desktop.windows())[1]; return k.fill({ a: 'b' })"), /off limits/);
		assert.equal(await run("return (await desktop.windows())[1].title"), KONSOLE.title);
	});
});

// --- 6a. Errors that name what the helper saw ---------------------------------

describe("helper errors name the candidates", () => {
	test("clickByName lists the names of the nodes with its role, distinct, in tree order", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(
			run("const w = await waitWindow('KCalc'); return clickByName(w, 'Seven', { role: 'push button', timeout: 300 });"),
			/^Error: no element named "Seven" \(role push button\) in "KCalc"\. Names here: "Two", "Equals"$/,
		);
	});

	test("clickByName without a role lists the named nodes with actions, else all named nodes", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(run("const w = await waitWindow('KCalc'); return clickByName(w, 'Seven', { timeout: 300 });"), /Names here: "Two", "Equals", "6"$/);
	});

	test("the list holds at most 25 distinct names, then ', ...'", async () => {
		const nodes = () => numbered(Array.from({ length: 30 }, (_, i) => ({ role: "push button", name: `B${i}`, states: ["showing", "visible"] })));
		const fake = fakeDesktop([KCALC], { app: { nodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const message = await run("const w = await waitWindow('KCalc'); try { await clickByName(w, 'Nope', { timeout: 200 }); } catch (e) { return e.message; }").catch((e) => e.message);
		const names = message.split("Names here: ")[1];
		assert.equal(names.split(", ").length, 26, "25 names and the dots");
		assert.match(names, /"B24", \.\.\.$/);
	});

	test("fill lists the field labels it saw", async () => {
		const fake = fakeDesktop([FORM], { focused: 0, app: formApp() });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		await assert.rejects(
			run("const w = await waitWindow('CUL Test Form'); return fill(w, { Phone: '1' }, { timeout: 300 });"),
			/no field named "Phone" in "CUL Test Form[^"]*"\. Names here: "Name", "Email", "Notes", "Favorite color", "I agree"$/,
		);
	});

	test("menu lists the menu item names it saw, after it opened the menus on the path", async () => {
		const fake = fakeDesktop([MENU_WIN], { focused: 0, app: menuApp() });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(
			run("const w = await waitWindow('note4.txt'); return menu(w, ['View', 'Nope'], { timeout: 300 });"),
			/menu item "Nope" not found \(View > Nope\)\. Names here: "View", "Edit", "Join Lines", "Show Line Numbers"$/,
		);
	});

	test("dolphinRename lists the item names of the view", async () => {
		const windows = [DOLPHIN];
		const fake = fakeDesktop(windows, { focused: 0, app: dolphinApp(windows) });
		const { run } = runtime(fake.desktop, { windows: ["cul-test"] });
		await assert.rejects(
			run("const w = await waitWindow('cul-test'); return dolphinRename(w, 'missing.txt', 'x.txt', { timeout: 300 });"),
			/no item named "missing\.txt" in the view \(it may be off screen, or not in the accessibility tree\)\. Names here: "note4\.txt", "other\.txt"$/,
		);
	});

	test("expectText says what is on the screen (names and texts, shown ones first)", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(
			run("const w = await waitWindow('KCalc'); return expectText(w, 'Pi 3.14', { timeout: 300 });"),
			/expected text not found: "Pi 3\.14" \(window title: "KCalc"\)\. On screen: Two \| Equals \| 6$/,
		);
	});

	test("the allow-list refusal carries the tip about a stable part of the title or the app id", async () => {
		const fake = fakeDesktop([KCALC, ZEN]);
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(
			run("const z = await desktop.window('Zen'); return z.focus();"),
			/window not in allow-list: Zen Browser \(allowed: KCalc\)\. tip: use a short stable part of the title or the app id \(e\.g\. "org\.kde\.kate"\)/,
		);
	});
});

// --- 6b. look, clickTree and the element click fallback ----------------------

describe("look", () => {
	test("one line per named node, in tree order, with index, role, name, text, flags and bounds", async () => {
		const app = {
			nodes: () => numbered([
				{ role: "frame", name: "KCalc", states: ["active"], bounds: { x: 0, y: 0, width: 640, height: 480 } },
				{ role: "check box", name: "I agree", states: ["checkable", "checked"], text: { content: "42" }, bounds: { x: 10, y: 20, width: 30, height: 40 } },
				{ role: "push button", name: "", actions: ["click"], states: ["enabled"] },
				{ role: "separator", states: [] },
			]),
			onInput: ({ tool }) => ok(tool),
		};
		const { run } = runtime(fakeDesktop([KCALC], { app }).desktop, { windows: ["KCalc"] });
		assert.equal(
			await run("const w = await desktop.window('KCalc'); return look(w);"),
			'# KCalc (org.kde.kcalc) scoped to frame "KCalc"\n[0] frame "KCalc" (0,0,640,480)\n[1] check box "I agree" = "42" {checked} (10,20,30,40)\n[2] push button',
		);
	});

	test("role keeps the nodes whose role contains it; max limits the lines and says how many are left", async () => {
		const { run } = runtime(fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } }).desktop, { windows: ["KCalc"] });
		assert.equal(await run("const w = await desktop.window('KCalc'); return look(w, { role: 'label' });"), '# KCalc (org.kde.kcalc) not scoped\n[3] label "6"');
		assert.equal(
			await run("const w = await desktop.window('KCalc'); return look(w, { max: 2 });"),
			'# KCalc (org.kde.kcalc) not scoped\n[0] push button "Two"\n[1] push button "Two"\n... 2 more node(s) (use max or role)',
		);
	});

	test("look(element) keeps the nodes inside the element's box; an element without bounds gets a clear error", async () => {
		const app = {
			nodes: () => numbered([
				{ role: "frame", name: "KCalc", states: ["active"], bounds: { x: 0, y: 0, width: 640, height: 480 } },
				{ role: "panel", name: "Keys", states: [], bounds: { x: 0, y: 100, width: 300, height: 300 } },
				{ role: "push button", name: "Two", actions: ["click"], states: ["enabled"], bounds: { x: 10, y: 110, width: 40, height: 40 } },
				{ role: "push button", name: "Help", actions: ["click"], states: ["enabled"], bounds: { x: 400, y: 10, width: 40, height: 40 } },
				{ role: "label", name: "nobox", states: [] },
			]),
			onInput: ({ tool }) => ok(tool),
		};
		const { run } = runtime(fakeDesktop([KCALC], { app }).desktop, { windows: ["KCalc"] });
		const text = await run("const w = await desktop.window('KCalc'); const p = await w.find({ role: 'panel', name: 'Keys' }); return look(p);");
		const [head, ...rows] = text.split("\n");
		assert.match(head, /inside panel "Keys"$/);
		assert.deepEqual(rows.map((r) => r.replace(/^\[\d+\] /, "")), ['panel "Keys" (0,100,300,300)', 'push button "Two" (10,110,40,40)']);
		await assert.rejects(run("const w = await desktop.window('KCalc'); const l = await w.find({ role: 'label', name: 'nobox' }, { interactive_only: false }); return look(l);"), /has no bounds/);
	});

	test("win.look and desktop.look are the same helper; look is read-only (no input)", async () => {
		const fake = fakeDesktop([KCALC], { app: { nodes: calcNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const from = fake.rpcs.length;
		assert.equal(await run("const w = await desktop.window('KCalc'); const a = await w.look({ role: 'label' }); const b = await look(w, { role: 'label' }); return a === b;"), true);
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
	});
});

describe("clickTree", () => {
	/** The Save File dialog of Kate: the window is 1728 x 764, its dialog node 1720 x 720 at (0,0). */
	const SAVE_DLG_FRAMED = { window_id: 611, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate", bounds: { x: 856, y: 338, width: 1728, height: 764 } };
	/** A framed window: the window is 648 x 524 on the desktop, its root frame 640 x 480 at (0,0). */
	const FRAMED = { ...KCALC, bounds: { x: 100, y: 50, width: 648, height: 524 } };
	const framedNodes = () => numbered([
		{ role: "frame", name: "KCalc", states: ["active"], bounds: { x: 0, y: 0, width: 640, height: 480 } },
		{ role: "push button", name: "Two", states: ["enabled", "showing"], bounds: { x: 100, y: 200, width: 40, height: 30 } },
	]);

	test("a tree point is moved by the frame's margin: left (window - frame) / 2, top the rest", async () => {
		const fake = fakeDesktop([FRAMED], { app: { nodes: framedNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		const from = fake.rpcs.length;
		assert.deepEqual(await run("const w = await desktop.window('KCalc'); return clickTree(w, 120, 215);"), { x: 124, y: 255 });
		const click = inputsSince(fake.rpcs, from).find((r) => r.tool === "click");
		assert.equal(click.args.x, 124);
		assert.equal(click.args.y, 255);
		assert.equal(click.args.window_id, FRAMED.window_id);
	});

	test("with no root frame node the point is clicked as it is, and the log says so", async () => {
		const fake = fakeDesktop([FRAMED], { app: { nodes: () => numbered([{ role: "push button", name: "Two", bounds: { x: 1, y: 2, width: 4, height: 4 } }]), onInput: ({ tool }) => ok(tool) } });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		assert.deepEqual(await run("const w = await desktop.window('KCalc'); return clickTree(w, 10, 20);"), { x: 10, y: 20 });
		assert.match(logs.join("\n"), /clickTree: no root frame node/);
	});

	test("a handle's clickTree uses the handle's window", async () => {
		const fake = fakeDesktop([FRAMED], { app: { nodes: framedNodes, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		assert.deepEqual(await run("const w = await desktop.window('KCalc'); return w.clickTree(120, 215);"), { x: 124, y: 255 });
	});

	test("the measured offsets: KCalc (+4,+40), the Kate dialog 1728 x 764 around 1720 x 720 (+4,+40)", async () => {
		const kcalc = fakeDesktop([FRAMED], { app: { nodes: framedNodes, onInput: ({ tool }) => ok(tool) } });
		assert.deepEqual(await runtime(kcalc.desktop, { windows: ["KCalc"] }).run("const w = await desktop.window('KCalc'); return clickTree(w, 0, 0);"), { x: 4, y: 40 });
		const dlg = { ...SAVE_DLG_FRAMED };
		const kate = fakeDesktop([dlg], { app: { nodes: () => appTree({ role: "application", name: "kate", children: [{ role: "dialog", name: "Save File — Kate", bounds: { x: 0, y: 0, width: 1720, height: 720 } }] }), onInput: ({ tool }) => ok(tool) } });
		assert.deepEqual(await runtime(kate.desktop, { windows: ["Kate"] }).run("const w = await desktop.window((x) => x.window_id === 611); return clickTree(w, 100, 100);"), { x: 104, y: 140 });
	});

	test("Zen (client-side decorations): the frame at (56,50) is subtracted, so tree (1236,50) is window (1180,0)", async () => {
		const zen = { ...ZEN, bounds: { x: 1120, y: 360, width: 1200, height: 720 } };
		const app = { nodes: () => appTree({ role: "application", name: "zen", children: [{ role: "frame", name: "Zen Browser", bounds: { x: 56, y: 50, width: 1200, height: 720 } }] }), onInput: ({ tool }) => ok(tool) };
		const fake = fakeDesktop([zen], { app });
		const { run } = runtime(fake.desktop, { windows: ["Zen"] });
		const from = fake.rpcs.length;
		assert.deepEqual(await run("const w = await desktop.window('Zen'); return clickTree(w, 1236, 50);"), { x: 1180, y: 0 });
		const click = inputsSince(fake.rpcs, from).find((r) => r.tool === "click");
		assert.equal(click.args.x, 1180);
		assert.equal(click.args.y, 0);
	});

	test("a point that lands outside the window is refused with the numbers, and nothing is clicked", async () => {
		const zen = { ...ZEN, bounds: { x: 1120, y: 360, width: 1200, height: 720 } };
		const app = { nodes: () => appTree({ role: "application", name: "zen", children: [{ role: "frame", name: "Zen Browser", bounds: { x: 56, y: 50, width: 1200, height: 720 } }] }), onInput: ({ tool }) => ok(tool) };
		const fake = fakeDesktop([zen], { app });
		const { run } = runtime(fake.desktop, { windows: ["Zen"] });
		const from = fake.rpcs.length;
		await assert.rejects(run("const w = await desktop.window('Zen'); return clickTree(w, 1000, 0);"), /clickTree: the point \(944,-50\) is outside the window \(1200x720\)/);
		assert.equal(inputsSince(fake.rpcs, from).filter((r) => r.tool === "click").length, 0);
	});

	test("a window without bounds: the point is clicked as it is, and the log says so", async () => {
		const logs = [];
		const app = { nodes: () => appTree({ role: "application", name: "kate", children: [{ role: "dialog", name: "Save File — Kate", bounds: { x: 0, y: 0, width: 1720, height: 720 } }] }), onInput: ({ tool }) => ok(tool) };
		const fake = fakeDesktop([{ window_id: 611, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" }], { app });
		const { run } = runtime(fake.desktop, { windows: ["Kate"], logs });
		assert.deepEqual(await run("const w = await desktop.window((x) => x.window_id === 611); return clickTree(w, 100, 100);"), { x: 100, y: 100 });
		assert.match(logs.join("\n"), /clickTree: no root frame node or window bounds/);
	});
});

describe("element click fallback", () => {
	const REFUSED = { ...KCALC, bounds: { x: 100, y: 50, width: 648, height: 524 } };
	/** A Two button the REPL cannot click by its element index, with bounds in tree coordinates. */
	function refusingApp({ bounds = { x: 10, y: 10, width: 20, height: 20 } } = {}) {
		return {
			nodes: () => numbered([{ role: "push button", name: "Two", states: ["enabled", "showing", "visible"], ...(bounds ? { bounds } : {}) }]),
			onInput({ tool, args }) {
				if (tool === "click" && args.element_index !== undefined) throw new Error("KWin element coordinate mapping failed for element 0");
				return ok(tool);
			},
		};
	}

	test("clickByName falls back to the element's centre, clicked with clickTree, and logs the point", async () => {
		const fake = fakeDesktop([REFUSED], { app: refusingApp() });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		assert.equal(await run("const w = await desktop.window('KCalc'); return clickByName(w, 'Two');"), "Two");
		assert.match(logs.join("\n"), /click fallback: tree point \(20,20\)/);
		const clicks = fake.rpcs.filter((r) => r.tool === "click" && r.args.element_index === undefined);
		assert.equal(clicks.length, 1, "one coordinate click");
		assert.equal(clicks[0].args.x, 20);
		assert.equal(clicks[0].args.y, 20);
	});

	test("an element's find result has the fallback too", async () => {
		const fake = fakeDesktop([REFUSED], { app: refusingApp() });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		await run("const w = await desktop.window('KCalc'); const e = await w.find({ role: 'push button', exactName: 'Two' }); await e.click();");
		assert.match(logs.join("\n"), /click fallback: tree point \(20,20\)/);
	});

	test("an element without bounds has no fallback: the REPL's error is the result", async () => {
		const fake = fakeDesktop([REFUSED], { app: refusingApp({ bounds: null }) });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["KCalc"], logs });
		await assert.rejects(run("const w = await desktop.window('KCalc'); return clickByName(w, 'Two');"), /coordinate mapping failed/);
		assert.equal(logs.some((l) => l.startsWith("click fallback")), false);
	});

	test("any other click error is not caught by the fallback", async () => {
		const app = { nodes: calcNodes, onInput({ tool }) { if (tool === "click") throw new Error("the desktop is locked"); return ok(tool); } };
		const { run } = runtime(fakeDesktop([KCALC], { app }).desktop, { windows: ["KCalc"], logs: [] });
		await assert.rejects(run("const w = await desktop.window('KCalc'); return clickByName(w, 'Two');"), /the desktop is locked/);
	});
});

// --- 6c. Window scope: a handle's tree is the whole application's tree -----------

/** One application's tree from a nested spec, as get_app_state gives it (index, parent_index, depth). */
function appTree(spec) {
	const out = [];
	const walk = (node, parent, depth) => {
		const index = out.length;
		out.push({
			index,
			parent_index: parent,
			depth,
			role: node.role,
			name: node.name ?? "",
			states: node.states ?? ["enabled", "showing", "visible"],
			...(node.bounds ? { bounds: node.bounds } : {}),
			...(node.text ? { text: node.text } : {}),
		});
		for (const child of node.children ?? []) walk(child, index, depth + 1);
	};
	walk(spec, -1, 0);
	return out;
}

/** The two Kate windows of the measured case (Kate's Save File dialog, its main window). Fresh objects per test. */
function saveWindows() {
	return {
		main: { window_id: 610, title: "Untitled (hello save9) * — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate", bounds: { x: 0, y: 40, width: 1405, height: 897 } },
		dlg: { window_id: 611, title: "Save File — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate", bounds: { x: 856, y: 338, width: 1728, height: 764 } },
	};
}

/**
 * The measured tree: the main frame with a toolbar Save, the Save File dialog (1720 x 720) with its own Save,
 * a stray 100 x 30 copy of the same title, and an Overwrite dialog of another window.
 */
const kateSaveTree = () =>
	appTree({
		role: "application",
		name: "kate",
		children: [
			{
				role: "frame",
				name: "Untitled (hello save9) * — Kate",
				bounds: { x: 0, y: 0, width: 1405, height: 897 },
				children: [
					{ role: "tool bar", name: "", children: [{ role: "push button", name: "Save", bounds: { x: 207, y: 6, width: 60, height: 24 } }] },
					{ role: "text", name: "", text: { content: "hello" } },
				],
			},
			{
				role: "dialog",
				name: "Save File — Kate",
				bounds: { x: 0, y: 0, width: 1720, height: 720 },
				children: [
					{ role: "combo box", name: "Name", states: ["editable", "enabled", "focusable", "showing", "visible"], text: { content: "" } },
					{ role: "push button", name: "Save", bounds: { x: 1600, y: 660, width: 100, height: 30 } },
					{ role: "push button", name: "Cancel", bounds: { x: 1500, y: 660, width: 100, height: 30 } },
				],
			},
			{ role: "dialog", name: "Save File — Kate", bounds: { x: 642, y: 393, width: 100, height: 30 }, children: [{ role: "label", name: "stray" }] },
			{ role: "dialog", name: "Overwrite File? — Kate", bounds: { x: 300, y: 200, width: 600, height: 300 }, children: [{ role: "push button", name: "Overwrite" }] },
		],
	});

describe("window scope: a handle sees its own window, not the application", () => {
	test("a dialog's find returns the dialog's Save button, not the main window's toolbar Save (the measured root cause)", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(
			await run("const dlg = await waitWindow('Save File'); const el = await dlg.find({ role: 'push button', exactName: 'Save' }); return el.bounds;"),
			{ x: 1600, y: 660, width: 100, height: 30 },
		);
	});

	test("findAll, waitFor and look see only the dialog and its children, never the stray copy or the other dialog", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const dlg = await waitWindow('Save File'); return (await dlg.findAll({ role: 'push button' })).map((el) => el.name);"), ["Save", "Cancel"]);
		assert.deepEqual(await run("const dlg = await waitWindow('Save File'); return (await dlg.findAll({ exactName: 'Overwrite' })).length;"), 0);
		assert.deepEqual(await run("const dlg = await waitWindow('Save File'); const el = await dlg.waitFor({ role: 'push button', exactName: 'Cancel' }, { timeoutMs: 500 }); return el.name;"), "Cancel");
		const outline = await run("const dlg = await waitWindow('Save File'); return look(dlg);");
		assert.equal(outline.split("\n")[0], '# Save File — Kate (org.kde.kate) scoped to dialog "Save File — Kate"');
		assert.equal(/tool bar|hello|stray|Overwrite/.test(outline), false, outline);
		assert.match(outline, /\[7\] push button "Save" \(1600,660,100,30\)/);
	});

	test("waitFor throws with its timeout when the element is not in the window", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		await assert.rejects(run("const dlg = await waitWindow('Save File'); return dlg.waitFor({ exactName: 'Print' }, { timeoutMs: 300 });"), /waitFor element timed out after 300ms/);
	});

	test("scope false: a call sees every node of the application, the toolbar Save included", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(
			await run("const dlg = await waitWindow('Save File'); return (await dlg.findAll({ role: 'push button', exactName: 'Save' }, { scope: false })).map((el) => el.bounds.x);"),
			[207, 1600],
		);
	});

	test("clickByName and expectText use the window's nodes: the page text of the main window is not on the dialog", async () => {
		const w = saveWindows();
		const clicked = [];
		const app = {
			nodes: kateSaveTree,
			onInput({ tool, args, element }) {
				if (tool === "click" && args.element_index !== undefined) clicked.push(element(args).bounds.x);
				return ok(tool);
			},
		};
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const from = fake.rpcs.length;
		assert.equal(await run("const dlg = await waitWindow('Save File'); return clickByName(dlg, 'Save', { role: 'push button' });"), "Save");
		assert.deepEqual(clicked, [], "no element click: a dialog button is clicked at its centre");
		assert.equal(inputsSince(fake.rpcs, from).filter((r) => r.tool === "click" && r.args.x === 1654 && r.args.y === 715).length, 1, "the dialog's Save centre");
		await assert.rejects(run("const dlg = await waitWindow('Save File'); return expectText(dlg, 'hello', { timeout: 300 });"), /expected text not found: "hello"/);
	});

	test("the window's own top node is picked by its title: a title with extra spaces still matches", async () => {
		const w = saveWindows();
		const spaced = { ...w.dlg, title: "Save  File — Kate " };
		const fake = fakeDesktop([w.main, spaced], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("const dlg = await desktop.window((x) => x.window_id === 611); return (await dlg.find({ exactName: 'Cancel' })).name;"), "Cancel");
		assert.match((await run("const dlg = await desktop.window((x) => x.window_id === 611); return look(dlg);")).split("\n")[0], /scoped to dialog "Save File — Kate"$/);
	});

	test("without a top node named as the window, the frames of other open windows are left out", async () => {
		const w = saveWindows();
		const onlyMain = () => appTree({ role: "application", name: "kate", children: [{ role: "frame", name: "Untitled (hello save9) * — Kate", children: [{ role: "push button", name: "Save", bounds: { x: 207, y: 6, width: 60, height: 24 } }] }] });
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: onlyMain, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("const dlg = await waitWindow('Save File'); return dlg.find({ exactName: 'Save' });"), null, "the main window's toolbar Save is not the dialog's");
		assert.match((await run("const dlg = await waitWindow('Save File'); return look(dlg);")).split("\n")[0], /not scoped$/);
	});

	test("a stale handle title: the top node is found by the window's live title", async () => {
		const w = saveWindows();
		const tree = () => appTree({ role: "application", name: "kate", children: [{ role: "frame", name: "note4.txt — Kate", children: [{ role: "push button", name: "Save", bounds: { x: 9, y: 9, width: 20, height: 20 } }] }] });
		const app = {
			nodes: tree,
			onInput({ tool }) {
				if (tool === "press_key") w.main.title = "note4.txt — Kate";
				return ok(tool);
			},
		};
		const fake = fakeDesktop([w.main], { focused: 0, app });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const header = await run("const win = await waitWindow('Untitled'); await win.press('F9'); return (await look(win)).split('\\n')[0];");
		assert.match(header, /scoped to frame "note4\.txt — Kate"$/);
	});

	test("handles without an index are matched by role, name and bounds, and found in the scope too", async () => {
		const w = saveWindows();
		const bare = () => [
			{ role: "frame", name: "Untitled (hello save9) * — Kate", bounds: { x: 0, y: 0, width: 1405, height: 897 } },
			{ role: "push button", name: "Save", bounds: { x: 207, y: 6, width: 60, height: 24 } },
		];
		const fake = fakeDesktop([w.main], { focused: 0, app: { nodes: bare, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.deepEqual(await run("const win = await waitWindow('Untitled'); const el = await win.find({ exactName: 'Save' }); return el.bounds;"), { x: 207, y: 6, width: 60, height: 24 });
	});

	test("a top-level popup menu (no name) stays in scope, so a menu item on it is found", async () => {
		const w = saveWindows();
		const tree = () => appTree({
			role: "application",
			name: "kate",
			children: [
				{ role: "frame", name: "note4.txt — Kate", children: [{ role: "menu item", name: "View" }] },
				{ role: "popup menu", name: "", children: [{ role: "menu item", name: "Show Line Numbers", states: ["enabled", "showing", "visible", "checkable"] }] },
			],
		});
		const fake = fakeDesktop([w.main], { focused: 0, app: { nodes: tree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("const win = await waitWindow('Untitled'); return menu(win, ['Show Line Numbers']);"), false, "a check item the action did not change reads false");
	});
});

describe("dialog buttons: a pointer click at the centre", () => {
	test("a push button of a dialog is clicked at its centre with clickTree, and logged as a pointer click", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 1, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["Kate"], logs });
		const from = fake.rpcs.length;
		assert.equal(await run("const dlg = await waitWindow('Save File'); return clickByName(dlg, 'Save', { role: 'push button' });"), "Save");
		const clicks = inputsSince(fake.rpcs, from).filter((r) => r.tool === "click");
		assert.equal(clicks.length, 1, "one click");
		assert.equal(clicks[0].args.element_index, undefined, "a pointer click, not the element's action");
		// The Save centre in the dialog is (1650,675); the dialog node is 1720 x 720 in a 1728 x 764 window: +4,+40.
		assert.equal(clicks[0].args.x, 1654);
		assert.equal(clicks[0].args.y, 715);
		assert.equal(clicks[0].args.window_id, w.dlg.window_id);
		assert.match(logs.join("\n"), /pointer click: Save/);
	});

	test("the dialog button's pointer click asks for the pen route first: no activate_window, and the dialog's own window is the target", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 0, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const from = fake.rpcs.length;
		await run("const dlg = await waitWindow('Save File'); return clickByName(dlg, 'Save', { role: 'push button' });");
		const clicks = inputsSince(fake.rpcs, from).filter((r) => r.tool === "click");
		assert.equal(clicks.length, 1, "one tap");
		assert.equal(clicks[0].args.delivery, "background");
		assert.equal(clicks[0].args.window_id, w.dlg.window_id);
		assert.equal(fake.rpcs.slice(from).some((r) => r.tool === "activate_window"), false);
		assert.equal(fake.state.focused, 1, "the tap gave the dialog the focus (the server does this for a tap)");
	});

	test("the main window's toolbar button keeps the element click (its scope is a frame, not a dialog)", async () => {
		const w = saveWindows();
		const fake = fakeDesktop([w.main, w.dlg], { focused: 0, app: { nodes: kateSaveTree, onInput: ({ tool }) => ok(tool) } });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["Kate"], logs });
		const from = fake.rpcs.length;
		assert.equal(await run("const main = await desktop.window((x) => x.window_id === 610); return clickByName(main, 'Save', { role: 'push button' });"), "Save");
		const clicks = inputsSince(fake.rpcs, from).filter((r) => r.tool === "click");
		assert.equal(clicks.length, 1);
		assert.equal(clicks[0].args.element_index, 3, "the toolbar Save, by its element index");
		assert.equal(logs.some((l) => l.startsWith("pointer click")), false);
	});

	test("a dialog button without bounds keeps the element click: there is no point to use", async () => {
		const w = saveWindows();
		const app = {
			nodes: () => appTree({ role: "application", name: "kate", children: [{ role: "dialog", name: "Save File — Kate", bounds: { x: 0, y: 0, width: 1720, height: 720 }, children: [{ role: "push button", name: "OK" }] }] }),
			onInput: ({ tool }) => ok(tool),
		};
		const fake = fakeDesktop([w.dlg], { focused: 0, app });
		const logs = [];
		const { run } = runtime(fake.desktop, { windows: ["Kate"], logs });
		const from = fake.rpcs.length;
		assert.equal(await run("const dlg = await waitWindow('Save File'); return clickByName(dlg, 'OK', { role: 'push button' });"), "OK");
		const clicks = inputsSince(fake.rpcs, from).filter((r) => r.tool === "click");
		assert.equal(clicks[0].args.element_index, 2);
		assert.equal(logs.some((l) => l.startsWith("pointer click")), false);
	});
});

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

// --- 8. Fixes: files out of view, stale handles, terminal scans, title spaces ---

/** Dolphin's view: 60 files in a grid of five columns under the toolbar. The tree keeps the files out of view. */
const VIEW_WIN = { window_id: 410, title: "files — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin", bounds: { x: 0, y: 0, width: 1316, height: 903 } };
const VIEW_BOX = { x: 216, y: 88, width: 909, height: 771 };
const ROW_H = 119;
const FILES = Array.from({ length: 60 }, (_, i) => `item-${String(i + 1).padStart(2, "0")}.txt`);

/** A Dolphin-like view model. Each item's box moves with the scroll; typing a name selects the file while the view has the focus. */
function dolphinViewApp({ ignoreTypeAhead = false, places = [] } = {}) {
	const v = { names: [...FILES], scroll: 0, selected: null, viewFocused: false, renaming: null, buffer: "", selectAll: false, clicks: [], points: [], typed: [], ignoreTypeAhead };
	const boxAt = (i) => ({ x: 249 + (i % 5) * 175, y: 101 + Math.floor(i / 5) * ROW_H - v.scroll, width: 142, height: 106 });
	const visible = (b) => b.x >= VIEW_BOX.x && b.y >= VIEW_BOX.y && b.x + b.width <= VIEW_BOX.x + VIEW_BOX.width && b.y + b.height <= VIEW_BOX.y + VIEW_BOX.height;
	return {
		v,
		nodes(w) {
			if (w.window_id !== VIEW_WIN.window_id) return [];
			const rows = [
				{ role: "frame", name: VIEW_WIN.title, bounds: { x: 0, y: 0, width: 1308, height: 859 }, states: ["active", "showing", "visible"] },
				{ role: "layered pane", name: "Location View", bounds: VIEW_BOX, states: ["enabled", "showing", "visible"] },
			];
			// The Places panel (left of the view) lists folders; one of them may have the name of a file in the view.
			places.forEach((name, k) => rows.push({ role: "list item", name, bounds: { x: 0, y: 300 + k * 40, width: 205, height: 32 }, states: ["enabled", "selectable", "showing", "visible"] }));
			v.names.forEach((name, i) => {
				const states = ["enabled", "focusable", "selectable", "showing", "visible"];
				if (v.selected === name) states.push("selected");
				if (v.selected === name && v.viewFocused) states.push("focused");
				rows.push({ role: "list item", name, bounds: boxAt(i), states });
			});
			return numbered(rows);
		},
		onInput({ tool, args, element }) {
			if (tool === "click" && args.element_index !== undefined) {
				const el = element(args);
				v.clicks.push(el.name);
				// The REPL refuses an element whose box is outside the visible area (the coordinate mapping fails).
				if (!visible(el.bounds)) throw new Error("No clickable bounds for element: it is outside the visible area");
				v.selected = el.name;
				v.viewFocused = true;
				return ok(tool);
			}
			if (tool === "click") {
				v.points.push({ x: args.x, y: args.y });
				return ok(tool);
			}
			if (tool === "type_text" && args.window_id === VIEW_WIN.window_id && args.element_index === undefined) {
				if (v.renaming) {
					v.buffer = v.selectAll ? args.text : v.buffer + args.text;
					v.selectAll = false;
					return ok(tool);
				}
				v.typed.push(args.text);
				const i = v.names.findIndex((n) => n.startsWith(args.text));
				if (v.viewFocused && !v.ignoreTypeAhead && i >= 0) {
					v.selected = v.names[i];
					v.scroll = Math.max(0, Math.floor(i / 5) * ROW_H - 200);
				}
				return ok(tool);
			}
			if (tool === "press_key" && args.key === "F2" && v.selected) {
				v.renaming = v.selected;
				v.buffer = v.selected;
			} else if (tool === "press_key" && args.key === "Control+a" && v.renaming) {
				v.selectAll = true;
			} else if (tool === "press_key" && args.key === "Return" && v.renaming) {
				v.names = v.names.map((n) => (n === v.renaming ? v.buffer : n));
				v.selected = v.buffer;
				v.renaming = null;
			}
			return ok(tool);
		},
	};
}

/** True for a point the window does not cover (the window is 1316 x 903). */
const outsideWindow = (points) => points.filter((p) => p.x < 0 || p.y < 0 || p.x >= 1316 || p.y >= 903);

describe("dolphinRename of a file out of view: type-ahead, and no click outside the window", () => {
	const session = (model) => {
		const fake = fakeDesktop([VIEW_WIN], { focused: 0, app: model });
		return { fake, ...runtime(fake.desktop, { windows: ["files"] }) };
	};

	test("a file scrolled out of view is selected by typing its name, renamed, and the new name is seen", async () => {
		const model = dolphinViewApp();
		const { run } = session(model);
		const out = await run("const w = await waitWindow('files — Dolphin'); return dolphinRename(w, 'item-55.txt', 'renamed-55.txt', { timeout: 3000 });");
		assert.deepEqual(out, { renamed: "renamed-55.txt", verified: true });
		assert.equal(model.v.names.includes("renamed-55.txt"), true);
		assert.equal(model.v.names.includes("item-55.txt"), false);
		assert.deepEqual(model.v.typed, ["item-55.txt"], "the name was typed to select the file");
		assert.deepEqual(model.v.clicks.filter((n) => n === "item-55.txt"), [], "the file out of view was not clicked");
		assert.deepEqual(outsideWindow(model.v.points), [], "no click outside the window");
	});

	test("a file in view is clicked as before, with no type-ahead", async () => {
		const model = dolphinViewApp();
		const { run } = session(model);
		assert.deepEqual(await run("const w = await waitWindow('files — Dolphin'); return dolphinRename(w, 'item-03.txt', 'x-03.txt', { timeout: 3000 });"), { renamed: "x-03.txt", verified: true });
		assert.deepEqual(model.v.typed, []);
		assert.deepEqual(model.v.clicks, ["item-03.txt"]);
	});

	test("when typing does not select the file, the rename stops and says what is selected; nothing is renamed or clicked outside", async () => {
		const model = dolphinViewApp({ ignoreTypeAhead: true });
		const { run } = session(model);
		await assert.rejects(
			run("const w = await waitWindow('files — Dolphin'); return dolphinRename(w, 'item-55.txt', 'x.txt', { timeout: 300 });"),
			/"item-55\.txt" is out of view, and typing its name did not select it\. Selected: "item-01\.txt"/,
		);
		assert.equal(model.v.renaming, null, "F2 was not pressed");
		assert.equal(model.v.names.includes("item-55.txt"), true);
		assert.deepEqual(outsideWindow(model.v.points), []);
	});

	test("a Places entry with the name of a file in view does not stand for the file: the file in view is clicked", async () => {
		const model = dolphinViewApp({ places: ["item-03.txt"] });
		const { run } = session(model);
		assert.deepEqual(await run("const w = await waitWindow('files — Dolphin'); return dolphinRename(w, 'item-03.txt', 'x-03.txt', { timeout: 3000 });"), { renamed: "x-03.txt", verified: true });
		assert.deepEqual(model.v.clicks, ["item-03.txt"], "one click, on the file in the view (the Places entry is outside it)");
	});

	test("an element click the REPL refuses for a file out of view is not turned into a click outside the window", async () => {
		const model = dolphinViewApp();
		const { run } = session(model);
		await assert.rejects(
			run("const w = await waitWindow('files — Dolphin'); const el = await w.find({ exactName: 'item-58.txt' }); return el.click();"),
			/"item-58\.txt" is not on screen \(scrolled out of view\), so it was not clicked: clickTree: the point \(-?\d+,-?\d+\) is outside the window/,
		);
		assert.deepEqual(model.v.points, [], "no point was clicked");
	});
});

describe("element handles across reads (the REPL keeps one snapshot)", () => {
	/**
	 * KCalc-like buttons. From the third read on, one tick label sits above them, so the buttons' indexes move by one
	 * (the tree is stable between two reads of one lookup, as in the REPL). Two buttons are the ones a test clicks.
	 */
	function movingCalc({ removeAt } = {}) {
		const m = { reads: 0, clicked: [], removeAt };
		return {
			m,
			nodes(w) {
				if (w.window_id !== KCALC.window_id) return [];
				m.reads += 1;
				const ticks = m.reads > 2 ? [{ role: "label", name: "tick", states: ["showing", "visible"] }] : [];
				const gone = m.removeAt !== undefined && m.reads > m.removeAt;
				const buttons = [
					{ role: "push button", name: "Two", states: ["enabled", "showing", "visible"] },
					{ role: "push button", name: "Equals", states: ["enabled", "showing", "visible"] },
				].filter((b) => !(gone && b.name === "Two"));
				return numbered([...ticks, ...buttons]);
			},
			onInput({ tool, args, element }) {
				if (tool === "click" && args.element_index !== undefined) m.clicked.push(element(args).name);
				return ok(tool);
			},
		};
	}

	test("a find result is current: a click straight after the find is not refused", async () => {
		const m = movingCalc();
		const fake = fakeDesktop([KCALC], { snapshotCache: true, app: m });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await run("const w = await waitWindow('KCalc'); const el = await w.find({ exactName: 'Equals' }); await el.click();");
		assert.deepEqual(m.m.clicked, ["Equals"]);
		assert.deepEqual(fake.state.refusals, []);
	});

	test("findAll and waitFor results are current too", async () => {
		const m = movingCalc();
		const fake = fakeDesktop([KCALC], { snapshotCache: true, app: m });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await run("const w = await waitWindow('KCalc'); const all = await w.findAll({ role: 'push button' }); await all[1].click(); const wf = await w.waitFor({ exactName: 'Two' }, { timeoutMs: 500 }); await wf.click();");
		assert.deepEqual(m.m.clicked, ["Equals", "Two"]);
		assert.deepEqual(fake.state.refusals, []);
	});

	test("a handle held across another read is found again: the same element is clicked, and the refusal is retried once", async () => {
		const m = movingCalc();
		const fake = fakeDesktop([KCALC], { snapshotCache: true, app: m });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await run("const w = await waitWindow('KCalc'); const el = await w.find({ exactName: 'Equals' }); await look(w, { max: 5 }); await el.click();");
		assert.deepEqual(m.m.clicked, ["Equals"], "Equals, not the button that now has its old index");
		assert.equal(fake.state.refusals.length, 1, "the stale click was refused once, then sent again");
	});

	test("a handle held across waitUntil(find) is found again", async () => {
		const m = movingCalc();
		const fake = fakeDesktop([KCALC], { snapshotCache: true, app: m });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await run("const w = await waitWindow('KCalc'); const two = await w.find({ exactName: 'Two' }); await waitUntil(() => w.find({ exactName: 'Equals' }), { timeout: 2000 }); await two.click();");
		assert.deepEqual(m.m.clicked, ["Two"]);
	});

	test("setValue on a held entry is found again after another read, and the value is written", async () => {
		const model = formApp();
		const fake = fakeDesktop([FORM], { snapshotCache: true, focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["CUL Test Form"] });
		await run("const w = await waitWindow('CUL Test Form'); const name = await w.find({ role: 'entry', exactName: 'Name' }); await look(w, { max: 3 }); await name.setValue('Ada');");
		assert.equal(model.f.values.Name, "Ada");
		assert.equal(fake.state.refusals.length, 1);
	});

	test("a held handle whose element went away says so, and nothing is clicked", async () => {
		const m = movingCalc({ removeAt: 2 });
		const fake = fakeDesktop([KCALC], { snapshotCache: true, app: m });
		const { run } = runtime(fake.desktop, { windows: ["KCalc"] });
		await assert.rejects(
			run("const w = await waitWindow('KCalc'); const two = await w.find({ exactName: 'Two' }); await look(w, { max: 2 }); return two.click();"),
			/the element "Two" is no longer in the window/,
		);
		assert.deepEqual(m.m.clicked, []);
	});
});

describe("a scan of the windows, and saveAs with the focus on a terminal", () => {
	test("a scan that tests the titles over desktop.windows() works with a terminal in the list", async () => {
		KATE.title = "note8.txt — Kate";
		const fake = fakeDesktop([KATE, KONSOLE], { focused: 0 });
		const { run } = runtime(fake.desktop, { windows: ["Kate", "Konsole"] });
		assert.equal(await run("return (await desktop.windows()).filter((t) => /kate|save/i.test(t)).map((w) => w.title).join('|')"), "note8.txt — Kate");
	});

	test("a window handle reads as its title in a string, and its JSON keeps its keys", async () => {
		const fake = fakeDesktop([KCALC, KONSOLE], { focused: 0 });
		const { run } = runtime(fake.desktop, { windows: ["KCalc", "Konsole"] });
		assert.equal(await run("return String(await desktop.window('KCalc'))"), KCALC.title);
		assert.equal(await run("return String((await desktop.windows())[1])"), KONSOLE.title);
		assert.equal(await run("return Object.keys(await desktop.window('KCalc')).includes('toString')"), false);
	});

	test("saveAs returns cleanly when the focus lands on a terminal after the save, and nothing is sent to the terminal", async () => {
		KATE.title = "Untitled — Kate";
		const windows = [KATE, KONSOLE];
		const model = kateApp(windows);
		const onInput = model.onInput;
		model.onInput = (ctx) => {
			const reply = onInput(ctx);
			// The save closes the dialog and the focus goes to the terminal that runs pi.
			if (model.k.saved.length > 0 && ctx.state.focused === windows.indexOf(KATE)) ctx.state.focused = windows.indexOf(KONSOLE);
			return reply;
		};
		const fake = fakeDesktop(windows, { focused: 0, app: model });
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		const out = await run("const w = await waitWindow('Untitled'); return saveAs(w, '/tmp/work/konsole-focus.txt', { timeout: 3000 });");
		assert.deepEqual(out, { saved: "/tmp/work/konsole-focus.txt", title: "konsole-focus.txt — Kate" });
		assert.equal(await run("return (await desktop.focused()).title"), KONSOLE.title, "the focus is on the terminal now");
		assert.equal(inputsSince(fake.rpcs).filter((r) => r.args.window_id === KONSOLE.window_id).length, 0, "no input to the terminal");
	});
});

describe("window titles with runs of spaces", () => {
	const SPACED = { window_id: 520, title: "Untitled  — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
	const OTHER = { window_id: 521, title: "Untitled (hello from strata) * — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };

	test("waitWindow matches a title with two spaces for a query with one, and the other way round", async () => {
		const fake = fakeDesktop([SPACED, ZEN]);
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("return (await waitWindow('Untitled — Kate')).window_id"), SPACED.window_id);
		assert.equal(await run("return (await waitWindow('Untitled  — Kate')).window_id"), SPACED.window_id);
		assert.equal(await run("return (await waitWindow('Untitled   —   Kate')).window_id"), SPACED.window_id);
	});

	test("desktop.window(title) matches the same way when the REPL's own match finds nothing", async () => {
		const fake = fakeDesktop([SPACED, ZEN]);
		const { run } = runtime(fake.desktop, { windows: ["Kate"] });
		assert.equal(await run("return (await desktop.window('Untitled — Kate')).title"), SPACED.title);
		assert.equal(await run("return (await desktop.app('Untitled — Kate')).window_id"), SPACED.window_id);
	});

	test("nothing else is loosened: another title does not match, and a RegExp is matched as it is", async () => {
		const other = runtime(fakeDesktop([OTHER, ZEN]).desktop, { windows: ["Kate"] }).run;
		assert.equal(await other("return (await waitWindow('Untitled (hello from strata) * — Kate')).window_id"), OTHER.window_id);
		await assert.rejects(other("return waitWindow('Untitled — Kate', { timeout: 300 })"), /no window matches "Untitled — Kate" after 300 ms/);
		const spaced = runtime(fakeDesktop([SPACED, ZEN]).desktop, { windows: ["Kate"] }).run;
		await assert.rejects(spaced("return waitWindow(/Untitled — Kate/, { timeout: 300 })"), /no window matches \/Untitled — Kate\/ after 300 ms/);
		await assert.rejects(spaced("return desktop.window('Zen Nothing')"), /No matching window found/);
	});

	test("a terminal whose title differs only in spaces is still refused by desktop.window", async () => {
		const konsole = { ...KONSOLE, title: "pi-extra :  systemd-run — Konsole" };
		const fake = fakeDesktop([konsole]);
		const { run } = runtime(fake.desktop, { windows: ["Konsole"] });
		await assert.rejects(run("return desktop.window('pi-extra : systemd-run — Konsole')"), /terminal windows are off limits/);
	});
});

after(() => {
	rmSync(STATE, { recursive: true, force: true });
});
