// desktop_script tests (node:test). Run from the game-control folder: npm test
// (or node --test test/desktop-script.test.mjs; Node 22 does not take a folder).
// Layers:
//   1. Extension: index.ts loads with a fake pi API; the schema and description.
//   2. Real REPL: read-only scripts through the computer-use-linux binary
//      (skipped when the binary is not installed). No input is sent.
//   3. Prelude in a vm context with a fake desktop (test/fake-desktop.mjs):
//      the window allow-list on every input path, the terminal guard, check and
//      waitUntil. No input reaches a real desktop.
//   4. Client: serialization, restart, host backstop, abort, spawn failure,
//      against test/fake-mcp.mjs.
//   5. Reply parsing, formatting and the error hints.
import { test, describe, after } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { existsSync } from "node:fs";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createContext, runInContext } from "node:vm";
import { KCALC, ZEN, KONSOLE, fakeDesktop, inputsSince } from "./fake-desktop.mjs";

// index.ts imports "typebox", which pi provides at runtime. Map it to a stub here.
register("./hooks.mjs", import.meta.url);
const { default: extension } = await import("../index.ts");
const { DesktopRepl, DESCRIPTION, MAX_WINDOWS, buildPrelude, clampTimeoutS, formatOutcome, hintFor, parseReply, parseWindows, tidyError } = await import("../desktop-script.ts");

const FAKE_SERVER = fileURLToPath(new URL("./fake-mcp.mjs", import.meta.url));

function fakePi() {
	const tools = [];
	const handlers = new Map();
	return {
		tools,
		handlers,
		registerTool(tool) {
			tools.push(tool);
		},
		on(name, fn) {
			handlers.set(name, [...(handlers.get(name) ?? []), fn]);
		},
		async shutdown() {
			for (const fn of handlers.get("session_shutdown") ?? []) await fn({ reason: "quit" }, {});
		},
	};
}

function textOf(result) {
	return result.content
		.filter((block) => block.type === "text")
		.map((block) => block.text)
		.join("\n");
}

/** The subset of JSON Schema that the windows parameter uses (typebox writes it). */
function schemaAccepts(schema, value) {
	if (schema.type === "array") {
		if (!Array.isArray(value)) return false;
		if (schema.minItems !== undefined && value.length < schema.minItems) return false;
		if (schema.maxItems !== undefined && value.length > schema.maxItems) return false;
		return value.every((item) => schemaAccepts(schema.items, item));
	}
	if (schema.type === "string") {
		if (typeof value !== "string") return false;
		if (schema.minLength !== undefined && value.length < schema.minLength) return false;
		if (schema.maxLength !== undefined && value.length > schema.maxLength) return false;
		return true;
	}
	return true;
}

// --- 1. Extension ----------------------------------------------------------

describe("extension wiring", () => {
	const pi = fakePi();
	extension(pi);
	const tool = pi.tools.find((t) => t.name === "desktop_script");

	test("registers desktop_script with code, windows and timeout_s parameters", () => {
		assert.ok(tool, "desktop_script is registered");
		assert.deepEqual(tool.parameters.required, ["code", "windows"]);
		assert.equal(tool.parameters.properties.timeout_s.maximum, 600);
		assert.equal(tool.parameters.properties.timeout_s.minimum, 1);
	});

	test("windows is an array of 1 to 8 non-empty strings", () => {
		const schema = tool.parameters.properties.windows;
		assert.equal(schema.type, "array");
		assert.equal(schema.minItems, 1);
		assert.equal(schema.maxItems, MAX_WINDOWS);
		assert.equal(MAX_WINDOWS, 8);
		assert.equal(schema.items.type, "string");
		assert.equal(schema.items.minLength, 1);
	});

	test("the schema rejects a missing, empty or blank windows list and bad entries", () => {
		const schema = tool.parameters.properties.windows;
		assert.equal(schemaAccepts(schema, ["KCalc"]), true);
		assert.equal(schemaAccepts(schema, ["KCalc", "Dolphin", "Kate", "Spotify", "Zen", "VS Code", "Notes", "Calendar"]), true);
		assert.equal(schemaAccepts(schema, undefined), false, "missing");
		assert.equal(schemaAccepts(schema, []), false, "empty list");
		assert.equal(schemaAccepts(schema, [""]), false, "empty string");
		assert.equal(schemaAccepts(schema, ["KCalc", ""]), false, "one empty string");
		assert.equal(schemaAccepts(schema, Array(9).fill("KCalc")), false, "nine entries");
		assert.equal(schemaAccepts(schema, "KCalc"), false, "a bare string");
	});

	test("description is short and teaches the one-plan, await, title and matcher rules", () => {
		assert.ok(DESCRIPTION.length < 1200, `description is ${DESCRIPTION.length} chars`);
		assert.match(DESCRIPTION, /check\(cond, msg\)/);
		assert.match(DESCRIPTION, /return \{/);
		assert.match(DESCRIPTION, /off limits/);
		assert.match(DESCRIPTION, /await every desktop call/);
		assert.match(DESCRIPTION, /win\.title is a property/);
		assert.match(DESCRIPTION, /No wildcards/);
		assert.match(DESCRIPTION, /exactName/);
		assert.match(DESCRIPTION, /only the windows the task names/);
		assert.match(DESCRIPTION, /one call/);
	});

	test("the description ends with an example of 10 lines or fewer", () => {
		const lines = DESCRIPTION.split("\n");
		const start = lines.findIndex((line) => line.startsWith("Example"));
		assert.ok(start >= 0, "has an Example");
		const example = lines.slice(start + 1).filter((line) => line.trim() !== "");
		assert.ok(example.length >= 4 && example.length <= 10, `example is ${example.length} lines`);
		assert.match(example.join("\n"), /waitUntil\(/);
		assert.match(example.join("\n"), /waitFor\(/);
		assert.match(example.join("\n"), /return \{/);
	});

	test("session_shutdown handler is registered", () => {
		assert.equal(pi.handlers.get("session_shutdown")?.length, 1);
	});

	test("the launcher still points COMPUTER_USE_LINUX_BIN at the game-control launcher", () => {
		const bin = process.env.COMPUTER_USE_LINUX_BIN ?? "";
		assert.ok(bin === "" || bin.endsWith("computer-use-linux"), `COMPUTER_USE_LINUX_BIN=${bin}`);
	});
});

describe("windows parameter (parseWindows)", () => {
	test("keeps trimmed entries and drops repeats", () => {
		assert.deepEqual(parseWindows(["KCalc", " Dolphin ", "KCalc"]), { ok: true, windows: ["KCalc", "Dolphin"] });
	});

	test("refuses a missing or non-array value", () => {
		assert.match(parseWindows(undefined).error, /windows is required/);
		assert.match(parseWindows("KCalc").error, /must be an array/);
	});

	test("refuses zero or more than eight entries", () => {
		assert.match(parseWindows([]).error, /needs 1 to 8 entries, got 0/);
		assert.match(parseWindows(Array(9).fill("KCalc")).error, /got 9/);
	});

	test("refuses an empty or blank string, and a string too short to name one window", () => {
		assert.match(parseWindows([""]).error, /empty string is refused/);
		assert.match(parseWindows(["   "]).error, /empty string is refused/);
		assert.match(parseWindows(["K"]).error, /too short/);
		assert.match(parseWindows(["KCalc", 5]).error, /empty string is refused/);
	});

	test("refuses an entry over 200 characters", () => {
		assert.match(parseWindows(["x".repeat(201)]).error, /longer than 200/);
	});
});

describe("execute() refuses a bad windows list before any REPL call", () => {
	const pi = fakePi();
	extension(pi);
	const tool = pi.tools.find((t) => t.name === "desktop_script");
	const run = (params) => tool.execute("bad-windows", { code: "return 1", ...params }, undefined, undefined, {});

	test("a missing windows list is an error", async () => {
		const result = await run({});
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^ERROR: windows is required/);
	});

	test("an empty list and an empty string are errors", async () => {
		assert.match(textOf(await run({ windows: [] })), /needs 1 to 8 entries/);
		assert.match(textOf(await run({ windows: [""] })), /empty string is refused/);
	});
});

// --- 2. Real REPL (read-only) ----------------------------------------------

const realBin = process.env.COMPUTER_USE_LINUX_BIN ?? "";
const realReady = realBin !== "" && existsSync(realBin);
const NO_MATCH = ["zzz-no-such-window"];

describe("desktop_script on the real REPL", { skip: realReady ? false : "computer-use-linux launcher not installed" }, () => {
	const pi = fakePi();
	extension(pi);
	const tool = pi.tools.find((t) => t.name === "desktop_script");
	const run = (params) => tool.execute("test-call", { windows: NO_MATCH, ...params }, undefined, undefined, {});
	after(async () => {
		await pi.shutdown();
	});

	test("(a) a plain return gives ok and a positive number", async () => {
		const result = await run({ code: "return (await desktop.windows()).length" });
		assert.equal(result.isError, false, textOf(result));
		assert.equal(result.details.ok, true);
		const match = textOf(result).match(/^value: (\d+)$/m);
		assert.ok(match, textOf(result));
		assert.ok(Number(match[1]) > 0);
	});

	test("(b) check(false, msg) fails with the message", async () => {
		const result = await run({ code: 'check(false, "boom")' });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^ERROR: .*boom/m);
	});

	test("(c) the terminal guard refuses desktop.window('Konsole') even when Konsole is listed", async (t) => {
		const probe = await run({ code: 'return (await desktop.windows()).some((w) => /konsole/i.test(w.app_id || ""))' });
		if (!/value: true/.test(textOf(probe))) {
			t.skip("no Konsole window is open; the guard is covered by the fake-desktop tests");
			return;
		}
		const result = await run({ windows: ["Konsole"], code: "await desktop.window('Konsole')" });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /off limits/);
	});

	test("(d) a run past timeout_s fails, and the next call still works", async () => {
		const slow = await run({ code: "await sleep(5000); return 'late'", timeout_s: 1 });
		assert.equal(slow.isError, true);
		assert.equal(slow.details.timedOut, true);
		assert.match(textOf(slow), /timeout/);
		const next = await run({ code: "return 'still works'" });
		assert.equal(next.isError, false, textOf(next));
		assert.match(textOf(next), /value: "still works"/);
	});

	test("the prelude helpers and the guard exist in the REPL, and cua is desktop", async () => {
		const result = await run({ code: "return [typeof check, typeof waitUntil, typeof desktop.__gcGuard, desktop.__gcChoke === true, cua === desktop, typeof desktop.call]" });
		assert.match(textOf(result), /"function","function","boolean",true,true,"function"/);
	});

	test("a call to a window outside the list is refused before anything is sent", async () => {
		// Window id 1 is not on the desktop, so even a wrong guard could send nothing.
		const result = await run({ code: "return await desktop.call('activate_window', { window_id: 1 })" });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /window not in allow-list: window 1 is not on the desktop \(allowed: zzz-no-such-window\)/);
	});

	test("a tool that is not on the read or input lists is refused", async () => {
		const result = await run({ code: "return await desktop.call('run_shell', { command: 'true' })" });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /tool not allowed in desktop_script: run_shell/);
	});

	test("reads still work for a window outside the list, and for a listed window", async () => {
		const titles = await run({ code: "return (await desktop.windows()).map((w) => ({ t: w.title, a: w.app_id }))" });
		assert.equal(titles.isError, false, textOf(titles));
		const found = JSON.parse(textOf(titles).match(/^value: (.*)$/m)[1]);
		const pick = found.find((w) => w.t && w.t.length >= 2 && w.t.length <= 200 && !/konsole|kitty|alacritty|foot|wezterm|gnome-terminal|xterm/i.test(`${w.a} ${w.t}`));
		if (!pick) return; // only terminals are open; the fake-desktop tests cover reads
		const listed = pick.t;
		const read = await run({
			windows: [listed],
			code: `const w = await desktop.window(${JSON.stringify(listed)}); const st = await w.state(); return { id: w.window_id, hasState: typeof st.snapshot_id !== "undefined" }`,
		});
		assert.equal(read.isError, false, textOf(read));
		assert.match(textOf(read), /hasState/);
		const other = await run({ code: "return (await desktop.focused()) !== undefined" });
		assert.equal(other.isError, false, textOf(other));
	});

	test("GAME_CONTROL_ALLOW_TERMINAL=1 at load turns the terminal guard off", async () => {
		const before = process.env.GAME_CONTROL_ALLOW_TERMINAL;
		process.env.GAME_CONTROL_ALLOW_TERMINAL = "1";
		const open = fakePi();
		try {
			extension(open);
		} finally {
			if (before === undefined) delete process.env.GAME_CONTROL_ALLOW_TERMINAL;
			else process.env.GAME_CONTROL_ALLOW_TERMINAL = before;
		}
		const openTool = open.tools.find((t) => t.name === "desktop_script");
		const result = await openTool.execute("open-call", { windows: NO_MATCH, code: "return desktop.__gcGuard === true" }, undefined, undefined, {});
		await open.shutdown();
		assert.match(textOf(result), /value: false/);
	});

	test("the example's lookup and waitFor lines run on the real REPL, with no click", async (t) => {
		const probe = await run({ code: "return (await desktop.windows()).some((w) => /KCalc/.test(w.title))" });
		if (!/value: true/.test(textOf(probe))) {
			t.skip("KCalc is not open; the example needs host-run kcalc first");
			return;
		}
		const result = await run({
			windows: ["KCalc"],
			code: `const win = await waitUntil(async () => (await desktop.windows()).find((w) => /KCalc/.test(w.title)));
				const two = await win.waitFor({ role: 'push button', exactName: 'Two' });
				const zero = await win.waitFor({ role: 'label', exactName: '0' }, { interactive_only: false });
				return { button: typeof two.click, label: zero.name };`,
		});
		assert.equal(result.isError, false, textOf(result));
		assert.match(textOf(result), /value: \{"button":"function","label":"0"\}/);
	});

	test("a TypeError from the REPL gets the hint line", async () => {
		const result = await run({ code: "return (await desktop.windows())[0].title()" });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^hint: most likely a missing await/m);
		assert.match(textOf(result), /return desktop\.help\(\)/);
	});
});

// --- 3. Prelude (vm, fake desktop) ----------------------------------------

/**
 * Run the prelude in a vm context around a fake desktop. `run(code)` runs a
 * script; `prelude(windows)` runs the prelude again, as a later call does, with
 * a new allow-list.
 */
function runtime(api, { guard = true, windows = ["KCalc"] } = {}) {
	const sandbox = createContext({
		desktop: api,
		cua: api,
		sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
		setTimeout,
	});
	runInContext(buildPrelude(guard, windows), sandbox);
	return {
		run: (code) => runInContext(`(async () => { ${code} })()`, sandbox),
		prelude: (next, withGuard = guard) => runInContext(buildPrelude(withGuard, next), sandbox),
	};
}

const LIST = ["KCalc"];
const OFF_LIST = /window not in allow-list: Zen Browser \(allowed: KCalc\)/;

describe("prelude: check and waitUntil", () => {
	test("check passes on true and throws msg on false", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop, { windows: ["Zen"] }).run;
		assert.equal(await run("return check(true, 'x')"), true);
		await assert.rejects(run("check(false, 'nope')"), /nope/);
		await assert.rejects(run("check(0)"), /check failed/);
	});

	test("waitUntil returns the first truthy value", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop, { windows: ["Zen"] }).run;
		assert.equal(await run("let n = 0; return waitUntil(async () => (++n >= 3 ? 'done' : false), { interval: 5 })"), "done");
	});

	test("waitUntil throws on timeout", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop, { windows: ["Zen"] }).run;
		await assert.rejects(run("return waitUntil(() => false, { timeout: 30, interval: 5 })"), /waitUntil timed out after 30 ms/);
	});

	test("the prelude is one line, so user line numbers stay right", () => {
		assert.equal(buildPrelude(true, ["KCalc", "Zen"]).includes("\n"), false);
		assert.equal(buildPrelude(false, ["KCalc"]).includes("\n"), false);
	});
});

describe("prelude: window allow-list on input paths", () => {
	test("reads work everywhere, listed or not", async () => {
		const fake = fakeDesktop([KCALC, ZEN]);
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		const out = await run(`
			const ws = await desktop.windows();
			const z = await desktop.window('Zen');
			const f = await desktop.focused();
			const all = await z.findAll(() => true);
			const one = await z.find({ role: 'push button' });
			const w = await z.waitFor({ role: 'push button' });
			const sum = await z.summary();
			const st = await z.state();
			const shot = await z.screenshot({ format: 'png' });
			return { n: ws.length, focused: f.title, all: all.length, one: !!one, w: !!w, sum: sum.length, st: !!st, shot: !!shot };
		`);
		assert.equal(out.n, 2);
		assert.equal(out.focused, KCALC.title);
		assert.equal(out.all, 2);
		assert.equal(out.one, true);
		assert.equal(out.w, true);
		assert.equal(out.sum, 2);
		assert.equal(out.st, true);
		assert.equal(out.shot, true);
		assert.deepEqual(inputsSince(fake.rpcs, from), [], "no input was sent");
	});

	const WINDOW_INPUTS = [
		["focus", "await z.focus()"],
		["activate", "await z.activate()"],
		["click", "await z.click(10, 10)"],
		["click by name", "await z.click('Close tab')"],
		["doubleClick", "await z.doubleClick(10, 10)"],
		["rightClick", "await z.rightClick(10, 10)"],
		["clickAll", "await z.clickAll([{ x: 1, y: 1 }])"],
		["fillForm", "await z.fillForm([{ name: 'Search', value: 'x' }])"],
		["type", "await z.type('x')"],
		["press", "await z.press('Enter')"],
		["key", "await z.key('Enter')"],
		["hotkey", "await z.hotkey(['Ctrl', 'Shift', 'N'])"],
		["scroll", "await z.scroll('down', 1)"],
		["drag", "await z.drag(1, 1, 2, 2)"],
		["move", "await z.move(0, 0)"],
		["resize", "await z.resize(800, 600)"],
	];

	for (const [name, call] of WINDOW_INPUTS) {
		test(`window handle ${name} is refused for a window not in the list`, async () => {
			const fake = fakeDesktop([KCALC, ZEN]);
			const run = runtime(fake.desktop, { windows: LIST }).run;
			const from = fake.rpcs.length;
			await assert.rejects(run(`const z = await desktop.window('Zen'); ${call}`), OFF_LIST);
			assert.deepEqual(inputsSince(fake.rpcs, from), [], "nothing was sent");
		});
	}

	const ELEMENT_INPUTS = [
		["click", "await e.click()"],
		["doubleClick", "await e.doubleClick()"],
		["rightClick", "await e.rightClick()"],
		["setValue", "await e.setValue('x')"],
		["type", "await e.type('x')"],
		["press", "await e.press('Enter')"],
		["performAction", "await e.performAction('click')"],
	];

	for (const [name, call] of ELEMENT_INPUTS) {
		test(`element handle ${name} is refused when the element is in a window not in the list`, async () => {
			const fake = fakeDesktop([KCALC, ZEN]);
			const run = runtime(fake.desktop, { windows: LIST }).run;
			const from = fake.rpcs.length;
			await assert.rejects(run(`const z = await desktop.window('Zen'); const e = await z.find({ role: 'push button' }); ${call}`), OFF_LIST);
			assert.deepEqual(inputsSince(fake.rpcs, from), [], "nothing was sent");
		});

		test(`element from findAll ${name} is refused too`, async () => {
			const fake = fakeDesktop([KCALC, ZEN]);
			const run = runtime(fake.desktop, { windows: LIST }).run;
			await assert.rejects(run(`const z = await desktop.window('Zen'); const [e] = await z.findAll({ role: 'push button' }); ${call}`), OFF_LIST);
		});
	}

	const TOP_INPUTS = [
		"await desktop.click(10, 10)",
		"await desktop.doubleClick(10, 10)",
		"await desktop.rightClick(10, 10)",
		"await desktop.middleClick(10, 10)",
		"await desktop.drag(1, 1, 2, 2)",
		"await desktop.hotkey(['Ctrl', 'Shift', 'N'])",
		"await desktop.type('x')",
		"await desktop.press('Enter')",
		"await desktop.key('Enter')",
		"await desktop.pressKey('Enter')",
		"await desktop.typeText('x')",
		"await desktop.scroll({ direction: 'down', pages: 1 })",
		"await desktop.clickAll([{ x: 1, y: 1 }])",
		"await desktop.fillForm([{ name: 'Search', value: 'x' }])",
		"await desktop.performAction({ action: 'click', element_index: 0 })",
		"await desktop.setValue({ element_index: 0, value: 'x' })",
	];

	for (const call of TOP_INPUTS) {
		test(`top-level ${call.slice(6, 40)} is refused, with or without a window outside the list focused`, async () => {
			const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
			const run = runtime(fake.desktop, { windows: LIST }).run;
			const from = fake.rpcs.length;
			await assert.rejects(run(call), /window not in allow-list: /);
			assert.deepEqual(inputsSince(fake.rpcs, from), [], "nothing was sent");
		});
	}

	test("top-level inputs that name an element or a window by selector need a window handle", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run("await desktop.performAction({ action: 'click', element_index: 0 })"), /perform_action needs a window_id \(allowed: KCalc\)/);
		await assert.rejects(run("await desktop.setValue({ element_index: 0, value: 'x' })"), /set_value needs a window_id/);
		await assert.rejects(run("await desktop.fillForm([{ name: 'Search', value: 'x' }])"), /set_value needs a window_id/);
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
	});

	test("the same top-level input goes through when the focused window is listed", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		await run("await desktop.hotkey(['Shift']); await desktop.click(3, 4);");
		const sent = inputsSince(fake.rpcs, from).map((r) => r.tool);
		assert.deepEqual(sent, ["press_key", "click"]);
	});

	test("cua is the same object as desktop, so cua is guarded too", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await assert.rejects(run("await cua.hotkey(['Ctrl', 'Shift', 'N'])"), OFF_LIST);
		assert.equal(await run("return cua === desktop"), true);
	});

	test("the desktop.call escape hatch is guarded: every input tool, with or without a window", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		for (const code of [
			"await desktop.call('click', { window_id: 3518511013205108, x: 1, y: 1 })",
			"await desktop.call('press_key', { key: 'Enter' })",
			"await cua.call('activate_window', { window_id: 3518511013205108 })",
			"await desktop.call('type_text', { text: 'x' })",
			"await desktop.call('scroll', { direction: 'down', pages: 1 })",
			"await desktop.call('drag', { start_x: 1, start_y: 1, end_x: 2, end_y: 2 })",
			"await desktop.call('move_window', { window_id: 3518511013205108, x: 0, y: 0 })",
			"await desktop.call('resize_window', { window_id: 3518511013205108, width: 9, height: 9 })",
			"await desktop.call('set_value', { window_id: 3518511013205108, element_index: 0, value: 'x' })",
			"await desktop.call('perform_action', { window_id: 3518511013205108, element_index: 0 })",
		]) {
			await assert.rejects(run(code), OFF_LIST, code);
		}
		assert.deepEqual(inputsSince(fake.rpcs, from), [], "no input reached the server");
	});

	test("a raw call without a window id that names a target is refused, not sent at the focus", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run("await desktop.call('click', { name: 'Two' })"), /click needs a window_id/);
		await assert.rejects(run("await desktop.call('click', { element_index: 0 })"), /click needs a window_id/);
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
	});

	test("a window id that is not on the desktop is refused", async () => {
		const fake = fakeDesktop([KCALC, ZEN]);
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await assert.rejects(run("await desktop.call('click', { window_id: 999, x: 1, y: 1 })"), /window 999 is not on the desktop/);
	});

	test("run_batch and run_shell are not on either list, so they are refused", async () => {
		const fake = fakeDesktop([KCALC]);
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await assert.rejects(run("await desktop.call('run_batch', { steps: [] })"), /tool not allowed in desktop_script: run_batch/);
		await assert.rejects(run("await desktop.call('run_shell', { command: 'true' })"), /tool not allowed in desktop_script: run_shell/);
	});

	test("a listed window's inputs go through, by title or app id, in any case", async () => {
		for (const entry of ["KCalc", "kcalc", "org.kde.kcalc"]) {
			const fake = fakeDesktop([KCALC, ZEN]);
			const run = runtime(fake.desktop, { windows: [entry] }).run;
			const from = fake.rpcs.length;
			await run(`
				const k = await desktop.window('KCalc');
				await k.focus();
				await k.click(5, 5);
				const two = await k.find({ role: 'push button', exactName: 'Two' });
				await two.click();
			`);
			assert.deepEqual(
				inputsSince(fake.rpcs, from).map((r) => r.tool),
				["activate_window", "click", "click"],
				entry,
			);
		}
	});

	test("the allow-list is set on every call, so a later list replaces the earlier one", async () => {
		const fake = fakeDesktop([KCALC, ZEN]);
		const session = runtime(fake.desktop, { windows: ["Zen"] });
		await session.run("await (await desktop.window('Zen')).focus()");
		session.prelude(["KCalc"]);
		await assert.rejects(session.run("await (await desktop.window('Zen')).focus()"), OFF_LIST);
		await session.run("await (await desktop.window('KCalc')).focus()");
	});

	test("the gate is installed once: one focus lookup per input, even after many preludes", async () => {
		const fake = fakeDesktop([KCALC]);
		const session = runtime(fake.desktop, { windows: LIST, guard: false });
		session.prelude(LIST);
		session.prelude(LIST);
		session.prelude(LIST);
		const from = fake.rpcs.length;
		await session.run("await desktop.hotkey(['Shift'])");
		const tools = fake.rpcs.slice(from).map((r) => r.tool);
		assert.deepEqual(tools, ["focused_window", "press_key"], "one lookup, one send");
	});

	test("an input with the focused window missing is refused", async () => {
		const fake = fakeDesktop([KCALC], { focused: null });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await assert.rejects(run("await desktop.hotkey(['Shift'])"), /no window has focus/);
	});
});

describe("prelude: terminal guard (with the allow-list)", () => {
	const TERM_WINDOW = (title, appId, wmClass = appId, id = title.length) => ({ window_id: id, title, app_id: appId, wm_class: wmClass });

	test("desktop.window refuses a terminal and passes other windows", async () => {
		const fake = fakeDesktop([ZEN, KONSOLE]);
		const run = runtime(fake.desktop, { windows: ["Zen", "Konsole"] }).run;
		await assert.rejects(run("return desktop.window('Konsole')"), /terminal windows are off limits/);
		assert.equal(await run("return (await desktop.window('zen')).title"), ZEN.title);
	});

	test("desktop.app refuses a terminal too", async () => {
		const fake = fakeDesktop([KONSOLE]);
		const run = runtime(fake.desktop, { windows: ["konsole"] }).run;
		await assert.rejects(run("return desktop.app('konsole')"), /off limits/);
	});

	test("every common terminal class or app id is refused, even when listed", async () => {
		for (const [appId, wmClass] of [
			["kitty", "kitty"],
			["Alacritty", "Alacritty"],
			["org.codeberg.dnkl.foot", "foot"],
			["org.wezfurlong.wezterm", "org.wezfurlong.wezterm"],
			["gnome-terminal-server", "gnome-terminal-server"],
			["xterm", "XTerm"],
		]) {
			const fake = fakeDesktop([TERM_WINDOW(`term ${appId}`, appId, wmClass)]);
			const run = runtime(fake.desktop, { windows: ["term"] }).run;
			await assert.rejects(run("return desktop.window('term')"), /off limits/, appId);
			await assert.rejects(run("await (await desktop.window('term')).focus()"), /off limits/, appId);
		}
	});

	test("windows() returns terminal handles whose actions throw, but metadata and JSON still work", async () => {
		const fake = fakeDesktop([ZEN, KONSOLE]);
		const run = runtime(fake.desktop, { windows: ["Zen", "Konsole"] }).run;
		await assert.rejects(run("const k = (await desktop.windows())[1]; return k.focus()"), /off limits/);
		assert.equal(await run("return (await desktop.windows())[1].title"), KONSOLE.title);
		assert.equal(await run("return JSON.parse(JSON.stringify((await desktop.windows())[1])).app_id"), "org.kde.konsole");
	});

	test("a listed terminal is still refused for input", async () => {
		const fake = fakeDesktop([KONSOLE], { focused: 0 });
		const run = runtime(fake.desktop, { windows: ["Konsole"] }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run("await desktop.call('press_key', { window_id: 4732136258403296, key: 'Enter' })"), /off limits/);
		await assert.rejects(run("await desktop.hotkey(['Ctrl', 'L'])"), /off limits/);
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
	});

	test("GAME_CONTROL_ALLOW_TERMINAL=1 builds a prelude without the terminal guard, and a listed terminal works", async () => {
		const fake = fakeDesktop([KONSOLE]);
		const run = runtime(fake.desktop, { guard: false, windows: ["Konsole"] }).run;
		assert.equal(await run("return (await desktop.window('Konsole')).title"), KONSOLE.title);
		assert.equal(await run("return typeof desktop.__gcGuard"), "undefined");
	});

	test("fails closed when the desktop API is missing", () => {
		const sandbox = createContext({ desktop: { window() {} } });
		assert.throws(() => runInContext(buildPrelude(true, ["KCalc"]), sandbox), /desktop API missing: guard not installed/);
	});
});

// --- 4. Client (fake MCP server) -------------------------------------------

const clients = [];

/** A client that runs the fake server. Each spawn is a new process. */
function fakeRepl(options = {}) {
	const client = new DesktopRepl({
		command: () => "fake-computer-use-linux",
		spawnFn: (_command, args, spawnOptions) => spawn(process.execPath, [FAKE_SERVER, ...args], spawnOptions),
		graceMs: 300,
		...options,
	});
	clients.push(client);
	return client;
}

after(() => {
	for (const client of clients) client.dispose("test finished");
});

describe("client against a fake MCP server", () => {
	test("calls run one at a time", async () => {
		const repl = fakeRepl();
		const [a, b] = await Promise.all([repl.run("SLOW a", 5000), repl.run("b", 5000)]);
		assert.equal(a.ok, true, a.error);
		assert.equal(b.ok, true, b.error);
		assert.equal(a.value.code, "SLOW a");
		assert.equal(b.value.concurrent, false, "the second call waited for the first");
	});

	test("one process serves every call of a session", async () => {
		const repl = fakeRepl();
		const first = await repl.run("PID", 5000);
		const second = await repl.run("PID", 5000);
		assert.equal(first.value, second.value);
		repl.dispose("test");
	});

	test("a process that exits is replaced on the next call", async () => {
		const repl = fakeRepl();
		const before = await repl.run("PID", 5000);
		const died = await repl.run("EXIT", 5000);
		assert.equal(died.ok, false);
		assert.match(died.error, /exited/);
		const after = await repl.run("PID", 5000);
		assert.equal(after.ok, true, after.error);
		assert.notEqual(after.value, before.value);
		repl.dispose("test");
	});

	test("a call that never answers is stopped at the host backstop, then the next call restarts", async () => {
		const repl = fakeRepl({ graceMs: 200 });
		const before = await repl.run("PID", 5000);
		const started = Date.now();
		const hung = await repl.run("HANG", 1000);
		assert.equal(hung.ok, false);
		assert.equal(hung.timedOut, true);
		assert.match(hung.error, /did not answer/);
		assert.ok(Date.now() - started < 5000, "backstop fired well before a minute");
		const after = await repl.run("PID", 5000);
		assert.equal(after.ok, true, after.error);
		assert.notEqual(after.value, before.value, "the stuck process was replaced");
		repl.dispose("test");
	});

	test("the REPL's own timeout text is reported as a timeout", async () => {
		const repl = fakeRepl();
		const outcome = await repl.run("TIMEOUT", 5000);
		assert.equal(outcome.ok, false);
		assert.equal(outcome.timedOut, true);
		assert.match(outcome.error, /REPL execution timed out/);
		repl.dispose("test");
	});

	test("an abort stops the call and the next call restarts the process", async () => {
		const repl = fakeRepl();
		const controller = new AbortController();
		const pending = repl.run("HANG", 30_000, controller.signal);
		setTimeout(() => controller.abort(), 100);
		const outcome = await pending;
		assert.equal(outcome.ok, false);
		assert.match(outcome.error, /cancelled by the user/);
		const after = await repl.run("PID", 5000);
		assert.equal(after.ok, true, after.error);
		repl.dispose("test");
	});

	test("a missing binary is reported as a start failure", async () => {
		const repl = new DesktopRepl({ command: () => "/nonexistent/computer-use-linux-zz" });
		const outcome = await repl.run("PID", 5000);
		assert.equal(outcome.ok, false);
		assert.match(outcome.error, /did not start/);
		assert.match(outcome.error, /ENOENT|could not run/);
		repl.dispose("test");
	});

	test("dispose stops the process", async () => {
		const repl = fakeRepl();
		const outcome = await repl.run("PID", 5000);
		const pid = outcome.value;
		repl.dispose("test");
		let alive = true;
		for (let i = 0; i < 40 && alive; i++) {
			try {
				process.kill(pid, 0);
				await new Promise((resolve) => setTimeout(resolve, 50));
			} catch {
				alive = false;
			}
		}
		assert.equal(alive, false, "the fake server exited");
	});

	test("runs after dispose are refused and start no process", async () => {
		const repl = fakeRepl();
		await repl.run("PID", 5000);
		repl.dispose("test");
		const outcome = await repl.run("PID", 5000);
		assert.equal(outcome.ok, false);
		assert.match(outcome.error, /session ended/);
	});
});

// --- 5. Reply parsing, formatting and hints --------------------------------

describe("reply parsing", () => {
	test("keeps at most two image blocks", () => {
		const img = { type: "image", data: "AAAA", mimeType: "image/jpeg" };
		const outcome = parseReply({
			result: { content: [img, img, img, { type: "text", text: JSON.stringify({ ok: true, value: 1, logs: [], error: null }) }] },
		});
		assert.equal(outcome.ok, true);
		assert.equal(outcome.images.length, 2);
		assert.equal(outcome.images[0].mimeType, "image/jpeg");
	});

	test("a script error comes back with its text", () => {
		const outcome = parseReply({
			result: { content: [{ type: "text", text: JSON.stringify({ ok: false, error: "Error: boom", value: null, logs: ["before"] }) }], isError: true },
		});
		assert.equal(outcome.ok, false);
		assert.equal(outcome.error, "Error: boom");
		assert.deepEqual(outcome.logs, ["before"]);
	});

	test("a JSON-RPC error becomes the error text", () => {
		assert.equal(parseReply({ error: { message: "tool missing" } }).error, "tool missing");
	});

	test("an empty reply is an error", () => {
		assert.match(parseReply({ result: { content: [] } }).error, /empty reply/);
	});

	test("tidyError drops stack frames and cuts the prelude out of the source line", () => {
		const prelude = buildPrelude(true, ["KCalc"]);
		const text = `repl.mjs:2\n${prelude}const q = ;\n    at new Script (node:vm:117:7)\nSyntaxError: Unexpected token ';'`;
		const tidy = tidyError(text, prelude);
		assert.equal(tidy.includes("    at "), false);
		assert.equal(tidy.includes("globalThis"), false);
		assert.match(tidy, /\[game-control prelude\] const q = ;/);
		assert.match(tidy, /SyntaxError: Unexpected token/);
		assert.equal(tidy.includes("repl.mjs"), false, "the REPL's file header is dropped");
	});

	test("a long check() message is not cut", () => {
		const message = "m".repeat(600);
		assert.equal(tidyError(`Error: ${message}`).length, `Error: ${message}`.length);
	});

	test("clampTimeoutS keeps the value between 1 and 600, default 90", () => {
		assert.equal(clampTimeoutS(undefined), 90);
		assert.equal(clampTimeoutS(0), 1);
		assert.equal(clampTimeoutS(9999), 600);
		assert.equal(clampTimeoutS(NaN), 90);
		assert.equal(clampTimeoutS(12), 12);
	});
});

describe("formatting for the model", () => {
	test("an error line comes first", () => {
		const text = formatOutcome({ ok: false, error: "Error: boom", logs: [], timedOut: false, images: [], elapsedMs: 3 }, 90);
		assert.match(text, /^ERROR: Error: boom\nelapsed: 3 ms$/);
	});

	test("a timeout names the timeout", () => {
		const text = formatOutcome({ ok: false, error: "JavaScript REPL execution timed out after 1000ms", logs: [], timedOut: true, images: [] }, 1);
		assert.match(text, /^ERROR: timeout \(1 s\): JavaScript REPL/);
	});

	test("a value over 4000 chars is cut", () => {
		const text = formatOutcome({ ok: true, value: "x".repeat(6000), logs: [], timedOut: false, images: [], elapsedMs: 1 }, 90);
		const valueLine = text.split("\n").find((line) => line.startsWith("value: "));
		assert.ok(valueLine.length < 4200);
		assert.match(valueLine, /truncated, \d+ chars/);
	});

	test("logs and screenshots are listed", () => {
		const text = formatOutcome(
			{ ok: true, value: 1, logs: ["one", "two"], timedOut: false, images: [{ data: "A", mimeType: "image/png" }], elapsedMs: 2 },
			90,
		);
		assert.match(text, /logs:\none\ntwo/);
		assert.match(text, /1 screenshot\(s\) attached/);
	});
});

describe("error hints", () => {
	test("a TypeError gets the missing-await hint, one line, before the logs", () => {
		const text = formatOutcome(
			{ ok: false, error: "TypeError: b.click is not a function\n    at eval (x:1:1)", logs: ["one"], timedOut: false, images: [], elapsedMs: 585 },
			90,
		);
		const lines = text.split("\n");
		assert.equal(lines[0], "ERROR: TypeError: b.click is not a function");
		assert.equal(lines[1], "elapsed: 585 ms");
		assert.match(lines[2], /^hint: most likely a missing await/);
		assert.match(lines[2], /win\.title called as a method/);
		assert.match(lines[2], /`return desktop\.help\(\)` to see the API/);
		assert.ok(text.endsWith("logs:\none"), text);
	});

	test("'is not iterable' and an unreadable property also get the hint", () => {
		assert.match(hintFor("TypeError: win.findAll(...).map is not a function", []), /missing await/);
		assert.match(hintFor("TypeError: x is not iterable", []), /missing await/);
		assert.match(hintFor("TypeError: Cannot read properties of undefined (reading 'click')", []), /missing await/);
	});

	test("an error that is not a TypeError gets no hint", () => {
		assert.equal(hintFor("Error: boom", []), undefined);
		const text = formatOutcome({ ok: false, error: "Error: no button 7", logs: [], timedOut: false, images: [] }, 90);
		assert.equal(text.includes("hint:"), false);
	});

	test("a check() failure gets no hint", () => {
		const text = formatOutcome({ ok: false, error: "Error: folder4 not in list", logs: [], timedOut: false, images: [] }, 90);
		assert.equal(text.includes("hint:"), false);
	});

	test("an un-awaited desktop call in the logs gets the await hint, on ok results too", () => {
		const logs = ["[unhandledRejection] Error: js evaluation ended before pending desktop RPC completed"];
		assert.match(hintFor("", logs), /a desktop call was not awaited/);
		const text = formatOutcome({ ok: true, value: 1, logs, timedOut: false, images: [], elapsedMs: 3 }, 90);
		assert.match(text, /^hint: a desktop call was not awaited/m);
	});

	test("a clean ok result gets no hint", () => {
		const text = formatOutcome({ ok: true, value: 1, logs: [], timedOut: false, images: [], elapsedMs: 3 }, 90);
		assert.equal(text.includes("hint:"), false);
	});
});
