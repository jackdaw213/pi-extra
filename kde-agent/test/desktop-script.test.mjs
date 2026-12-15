// desktop_script tests (node:test). Run from the kde-agent folder: npm test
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
import { existsSync, readFileSync, writeFileSync, chmodSync } from "node:fs";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createContext, runInContext } from "node:vm";
import { mkdtempSync, mkdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { KCALC, ZEN, KONSOLE, fakeDesktop, inputsSince } from "./fake-desktop.mjs";

// index.ts imports "typebox", which pi provides at runtime. Map it to a stub here.
register("./hooks.mjs", import.meta.url);
// Loading the extension builds idlewatch and starts the takeover watcher. These tests start
// no watcher: takeover.test.mjs covers the build and the watcher with fakes, and the ensure
// step of desktop_script is covered below with a fake.
process.env.KDE_AGENT_TAKEOVER = "off";
// These tests run desktop_script without a desktop. The status pill would start a bridge with the
// live session's environment, so the overlay is switched off and the pill directory is a temp dir.
process.env.KDE_AGENT_OVERLAY = "off";
process.env.KDE_AGENT_PILL_DIR = mkdtempSync(join(tmpdir(), "gc-ds-pill-"));
// The state dir is a temp folder, so screenshot files never reach the live shots folder.
const STATE_DIR = mkdtempSync(join(tmpdir(), "gc-ds-state-"));
process.env.KDE_AGENT_STATE_DIR = STATE_DIR;
const SHOTS = join(STATE_DIR, "shots");
mkdirSync(SHOTS, { recursive: true, mode: 0o700 });
const { default: extension } = await import("../index.ts");
const { DesktopRepl, DESCRIPTION, FOCUS_MARK, FOCUS_MOVED_MARK, NOTE_MARK, MAX_WINDOWS, SHOT_READ_REASON, SCREEN_PICTURE, CLOSE_TIP, NEW_FOLDER_TIP, RENAME_TIP, SAVE_TIP, autoAwait, autoFixNote, buildPrelude, clampTimeoutS, focusLine, formatOutcome, hintFor, lastShown, parseKeepFocus, parseReply, parseWindows, recipeTip, runBody, shotReadBlock, tidyError, registerDesktopScript } = await import("../desktop-script.ts");
const { Type: StubType } = await import("./typebox-stub.mjs");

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

	test("label is an optional string of up to 80 characters, and the description says 2 to 6 words", () => {
		assert.deepEqual(tool.parameters.required, ["code", "windows"], "label is not required");
		const label = tool.parameters.properties.label;
		assert.ok(label, "the schema has a label");
		assert.equal(label.type, "string");
		assert.equal(label.maxLength, 80);
		assert.match(label.description, /2 to 6 words/);
		assert.match(label.description, /action first/);
		assert.equal(schemaAccepts(label, "Create folder folder4"), true);
		assert.equal(schemaAccepts(label, "x".repeat(81)), false, "longer than 80");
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
		// The cap grew from 1200 to 1300 with the top-level input rule (takeover pause, WP2), to 2300
		// with the helper list and the text-first rule (WP4), to 3000 with the recipes block, and to 3200
		// with the keep_focus line.
		assert.ok(DESCRIPTION.length < 3200, `description is ${DESCRIPTION.length} chars`);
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

	test("the recipes heading says to use the helpers first, and the description stays under 3200 characters", () => {
		assert.ok(DESCRIPTION.includes("Recipes: use these helpers FIRST; write low-level steps only when no helper fits or the helper failed (its error lists what it saw)."));
		assert.ok(DESCRIPTION.length < 3200, `description is ${DESCRIPTION.length} chars`);
	});

	test("agent/SYSTEM.md names each helper recipe inline and says to compare window ids, not titles", () => {
		const system = readFileSync(new URL("../agent/SYSTEM.md", import.meta.url), "utf8");
		for (const call of ["saveAs(win,", "menu(win,", "fill(win,", "clickByName(win,", "dolphinRename(win,", "dolphinNewFolder(win,", "look(win)", "shot({win})"]) {
			assert.ok(system.includes(call), `SYSTEM.md names ${call}`);
		}
		assert.ok(system.includes("compare window_id values or file contents, not a title change"));
	});

	test("the description ends with an example of 10 lines or fewer", () => {
		const lines = DESCRIPTION.split("\n");
		const start = lines.findIndex((line) => line.startsWith("Example"));
		assert.ok(start >= 0, "has an Example");
		const example = lines.slice(start + 1).filter((line) => line.trim() !== "");
		assert.ok(example.length >= 4 && example.length <= 10, `example is ${example.length} lines`);
		assert.match(example.join("\n"), /waitWindow\(/);
		assert.match(example.join("\n"), /clickByName\(/);
		assert.match(example.join("\n"), /waitFor\(/);
		assert.match(example.join("\n"), /return \{/);
	});

	test("session_shutdown handler is registered", () => {
		assert.equal(pi.handlers.get("session_shutdown")?.length, 1);
	});

	test("the launcher still points COMPUTER_USE_LINUX_BIN at the kde-agent launcher", () => {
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

describe("the log line (onStep) names the windows, with or without a label", () => {
	/** Runs one script with no desktop process (the REPL cannot start) and returns the steps the hook got. */
	async function stepsFor(args) {
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = "/nonexistent/computer-use-linux";
		try {
			const pi = fakePi();
			const steps = [];
			registerDesktopScript(pi, StubType, { onStep: (text) => steps.push(text) });
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			await tool.execute("label", { code: "return 1", ...args }, undefined, undefined, {});
			return steps;
		} finally {
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	}

	test("without a label, the log line names the windows", async () => {
		const steps = await stepsFor({ windows: ["KCalc", "Kate"] });
		assert.equal(steps[0], "desktop_script: KCalc, Kate");
	});

	test("with a label, the log line still names the windows, and does not repeat the label (the pill shows it)", async () => {
		const steps = await stepsFor({ windows: ["KCalc"], label: "Create folder folder4" });
		assert.equal(steps[0], "desktop_script: KCalc");
		assert.ok(!steps.some((text) => text.includes("Create folder folder4")));
	});
});

describe("execute() asks the takeover watch before a run", () => {
	/** A run that cannot start its REPL: no desktop process is touched. */
	async function runWith(ensureWatch) {
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = "/nonexistent/computer-use-linux";
		try {
			const pi = fakePi();
			registerDesktopScript(pi, StubType, { ensureWatch });
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			return await tool.execute("watch", { code: "return 1", windows: ["KCalc"] }, undefined, undefined, {});
		} finally {
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	}

	test("a failing watch is noted in the result, and the run still goes ahead", async () => {
		let calls = 0;
		const result = await runWith(async () => {
			calls += 1;
			return { ok: false, error: "idlewatch is not built" };
		});
		assert.equal(calls, 1, "one ensure per run");
		assert.match(textOf(result), /^takeover watch: idlewatch is not built\n/);
		assert.match(textOf(result), /ERROR: desktop process did not start/, "the run was attempted");
	});

	test("a working watch adds no note", async () => {
		const result = await runWith(async () => ({ ok: true }));
		assert.doesNotMatch(textOf(result), /takeover watch/);
	});

	test("without an ensure step (takeover off) the result has no note", async () => {
		const result = await runWith(undefined);
		assert.doesNotMatch(textOf(result), /takeover watch/);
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

	test("KDE_AGENT_ALLOW_TERMINAL=1 at load turns the terminal guard off", async () => {
		const before = process.env.KDE_AGENT_ALLOW_TERMINAL;
		process.env.KDE_AGENT_ALLOW_TERMINAL = "1";
		const open = fakePi();
		try {
			extension(open);
		} finally {
			if (before === undefined) delete process.env.KDE_AGENT_ALLOW_TERMINAL;
			else process.env.KDE_AGENT_ALLOW_TERMINAL = before;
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
function runtime(api, { guard = true, windows = ["KCalc"], limitMs, channel, logs = [], pillShown, focusPlan, wrapped = false } = {}) {
	const sandbox = createContext({
		desktop: api,
		cua: api,
		sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
		setTimeout,
		console: { log: (...args) => logs.push(args.map(String).join(" ")) },
		...(channel ? { __gcChannel: channel } : {}),
	});
	const limit = limitMs ?? undefined;
	runInContext(buildPrelude(guard, windows, limit, SHOTS, pillShown, focusPlan), sandbox);
	const body = (code) => (wrapped ? runBody(code) : code);
	return {
		logs,
		run: (code) => runInContext(`(async () => { ${body(code)} })()`, sandbox),
		prelude: (next, withGuard = guard) => runInContext(buildPrelude(withGuard, next, limit, SHOTS, pillShown, focusPlan), sandbox),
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

const TOP_HINT_RE = /top-level input needs a window the script has targeted first/;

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
		test(`top-level ${call.slice(6, 40)} is refused when the script has not targeted a window`, async () => {
			const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
			const run = runtime(fake.desktop, { windows: LIST }).run;
			const from = fake.rpcs.length;
			// Element selectors are refused first, as "needs a window_id"; the rest need a target.
			await assert.rejects(run(call), /top-level input needs a window the script has targeted first|needs a window_id/);
			assert.deepEqual(inputsSince(fake.rpcs, from), [], "nothing was sent");
		});

		test(`top-level ${call.slice(6, 40)} is refused when the targeted window is outside the list`, async () => {
			const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
			const run = runtime(fake.desktop, { windows: LIST }).run;
			const from = fake.rpcs.length;
			await assert.rejects(run(`await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); ${call}`), /window not in allow-list|needs a window_id/);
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

	test("a top-level input goes to the window the script last targeted, focused first", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		await run("await desktop.call('get_app_state', { window_id: " + KCALC.window_id + " }); await desktop.hotkey(['Shift']); await desktop.click(3, 4);");
		const inputs = inputsSince(fake.rpcs, from);
		assert.deepEqual(inputs.map((r) => r.tool), ["activate_window", "press_key", "click"]);
		assert.equal(inputs[0].args.window_id, KCALC.window_id, "the focus goes to the target first");
	});

	test("cua is the same object as desktop, so cua is guarded too", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await assert.rejects(run("await cua.hotkey(['Ctrl', 'Shift', 'N'])"), TOP_HINT_RE);
		await assert.rejects(run(`await cua.call('get_app_state', { window_id: ${ZEN.window_id} }); await cua.hotkey(['Ctrl'])`), OFF_LIST);
		assert.equal(await run("return cua === desktop"), true);
	});

	test("the desktop.call escape hatch is guarded: every input tool, with or without a window", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		const from = fake.rpcs.length;
		for (const code of [
			"await desktop.call('click', { window_id: 3518511013205108, x: 1, y: 1 })",
			"await cua.call('activate_window', { window_id: 3518511013205108 })",
			"await desktop.call('set_value', { window_id: 3518511013205108, element_index: 0, value: 'x' })",
			"await desktop.call('perform_action', { window_id: 3518511013205108, element_index: 0 })",
			"await desktop.call('move_window', { window_id: 3518511013205108, x: 0, y: 0 })",
			"await desktop.call('resize_window', { window_id: 3518511013205108, width: 9, height: 9 })",
		]) {
			await assert.rejects(run(code), OFF_LIST, code);
		}
		for (const code of [
			"await desktop.call('press_key', { key: 'Enter' })",
			"await desktop.call('type_text', { text: 'x' })",
			"await desktop.call('scroll', { direction: 'down', pages: 1 })",
			"await desktop.call('drag', { start_x: 1, start_y: 1, end_x: 2, end_y: 2 })",
		]) {
			await assert.rejects(run(code), TOP_HINT_RE, code);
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

	test("the gate is installed once: one lookup per step after many preludes", async () => {
		const fake = fakeDesktop([KCALC]);
		const session = runtime(fake.desktop, { windows: LIST, guard: false });
		session.prelude(LIST);
		session.prelude(LIST);
		session.prelude(LIST);
		await session.run("await desktop.call('get_app_state', { window_id: " + KCALC.window_id + " })");
		const from = fake.rpcs.length;
		await session.run("await desktop.hotkey(['Shift'])");
		const tools = fake.rpcs.slice(from).map((r) => r.tool);
		assert.deepEqual(tools, ["list_windows", "focused_window", "press_key"], "allow-list check, focus check, one send");
	});

	test("an input whose target cannot be focused (focus not verified) is refused, and nothing is typed", async () => {
		const fake = fakeDesktop([KCALC], { focused: null, focusable: false });
		const run = runtime(fake.desktop, { windows: LIST }).run;
		await run("await desktop.call('get_app_state', { window_id: " + KCALC.window_id + " })");
		const from = fake.rpcs.length;
		await assert.rejects(run("await desktop.hotkey(['Shift'])"), /could not focus the window the script targets \(focus not verified\); no input sent/);
		assert.equal(inputsSince(fake.rpcs, from).some((r) => r.tool === "press_key"), false);
	});
});

describe("prelude: a dialog of a listed app that opens during the run is allowed", () => {
	const PARENT = { window_id: 501, title: "cul-test — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin" };
	const DIALOG = { window_id: 502, title: "Create New Folder — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin" };
	/** The parent's Ctrl+Shift+N opens `opened` (a window object) and makes it the focus. */
	function appOpening(windows, opened, nodesOf = (w) => (w.window_id === DIALOG.window_id ? [{ index: 0, role: "dialog", name: DIALOG.title }] : [{ index: 0, role: "frame", name: w.title }])) {
		return {
			nodes: nodesOf,
			onInput({ tool, args, state }) {
				if (tool === "press_key" && args.key === "Control+Shift+N") {
					windows.push(opened);
					state.focused = windows.length - 1;
				}
				return { ok: true, tool };
			},
		};
	}
	const NOTE = "allowed dialog: Create New Folder — Dolphin (same app as cul-test — Dolphin)";

	test("the model's own code can send input to the dialog, and the result notes it once", async () => {
		const windows = [PARENT];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, DIALOG) });
		const session = runtime(fake.desktop, { windows: ["cul-test"] });
		const from = fake.rpcs.length;
		await session.run("const p = await desktop.window('cul-test'); await p.hotkey(['Control', 'Shift', 'N']); const d = await desktop.window('Create New Folder'); await d.press('Escape'); await d.press('Escape');");
		assert.ok(inputsSince(fake.rpcs, from).some((r) => r.tool === "press_key" && r.args.window_id === DIALOG.window_id), "the dialog got the key");
		assert.equal(session.logs.filter((l) => l === NOTE).length, 1, "noted once");
	});

	test("a dialog that existed before the run is not allowed: it was not opened by this run", async () => {
		const windows = [PARENT, DIALOG];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, DIALOG) });
		const run = runtime(fake.desktop, { windows: ["cul-test"] }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run("const d = await desktop.window('Create New Folder'); await d.press('Escape')"), /window not in allow-list: Create New Folder — Dolphin \(allowed: cul-test\)/);
		assert.deepEqual(inputsSince(fake.rpcs, from), [], "nothing was sent");
	});

	test("a dialog opened in an earlier run is not allowed in the next run", async () => {
		const windows = [PARENT];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, DIALOG) });
		const session = runtime(fake.desktop, { windows: ["cul-test"] });
		await session.run("const p = await desktop.window('cul-test'); await p.hotkey(['Control', 'Shift', 'N']); await (await desktop.window('Create New Folder')).press('Escape')");
		session.prelude(["cul-test"]);
		await assert.rejects(session.run("await (await desktop.window('Create New Folder')).press('Escape')"), /window not in allow-list: Create New Folder/);
	});

	test("a new window of the same app that is not a dialog is refused", async () => {
		const second = { window_id: 503, title: "Second window — Dolphin", app_id: "org.kde.dolphin", wm_class: "org.kde.dolphin" };
		const windows = [PARENT];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, second) });
		const run = runtime(fake.desktop, { windows: ["cul-test"] }).run;
		await run("await desktop.window('cul-test').then((p) => p.hotkey(['Control', 'Shift', 'N']))");
		await assert.rejects(run("await (await desktop.window('Second window')).press('Escape')"), /window not in allow-list: Second window — Dolphin/);
	});

	test("a dialog of another app is refused, even when it opened during the run", async () => {
		const other = { window_id: 504, title: "Save changes? — Other", app_id: "org.other.app", wm_class: "org.other.app" };
		const windows = [PARENT];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, other, () => [{ index: 0, role: "dialog", name: other.title }]) });
		const run = runtime(fake.desktop, { windows: ["cul-test"] }).run;
		await run("await desktop.window('cul-test').then((p) => p.hotkey(['Control', 'Shift', 'N']))");
		await assert.rejects(run("await (await desktop.window('Save changes')).press('Escape')"), /window not in allow-list: Save changes\? — Other/);
	});

	test("a dialog of the same app name but another process (pid) is refused", async () => {
		const elsewhere = { ...DIALOG, pid: 99999 };
		const windows = [PARENT];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, elsewhere) });
		const run = runtime(fake.desktop, { windows: ["cul-test"] }).run;
		await run("await desktop.window('cul-test').then((p) => p.hotkey(['Control', 'Shift', 'N']))");
		await assert.rejects(run("await (await desktop.window('Create New Folder')).press('Escape')"), /window not in allow-list: Create New Folder — Dolphin/);
	});

	test("a terminal is never allowed this way, even as a dialog of a listed terminal", async () => {
		const rename = { window_id: 505, title: "Rename Tab", app_id: "org.kde.konsole", wm_class: "org.kde.konsole" };
		const windows = [KONSOLE];
		const fake = fakeDesktop(windows, { focused: 0, app: appOpening(windows, rename, () => [{ index: 0, role: "dialog", name: rename.title }]) });
		const run = runtime(fake.desktop, { guard: false, windows: ["systemd-run"] }).run;
		await run("await desktop.window('systemd-run').then((p) => p.hotkey(['Control', 'Shift', 'N']))");
		await assert.rejects(run("await (await desktop.window('Rename Tab')).press('Escape')"), /window not in allow-list: Rename Tab/);
	});

	test("the title of a listed window is matched with runs of spaces as one space", async () => {
		const spaced = { window_id: 601, title: "Welcome  — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };
		const fake = fakeDesktop([spaced]);
		const run = runtime(fake.desktop, { windows: ["Welcome — Kate"] }).run;
		const from = fake.rpcs.length;
		await run(`await desktop.call('activate_window', { window_id: ${spaced.window_id} })`);
		assert.deepEqual(inputsSince(fake.rpcs, from).map((r) => r.tool), ["activate_window"]);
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

	test("a terminal handle reads as its title in a string, so a title scan over windows() runs to the end", async () => {
		const fake = fakeDesktop([ZEN, KONSOLE]);
		const run = runtime(fake.desktop, { windows: ["Zen", "Konsole"] }).run;
		assert.equal(await run("return String((await desktop.windows())[1])"), KONSOLE.title);
		assert.equal(await run("return (await desktop.windows()).filter((t) => /zen|konsole/i.test(t)).map((w) => w.app_id).join(',')"), "zen,org.kde.konsole");
		await assert.rejects(run("const k = (await desktop.windows())[1]; return k.focus()"), /off limits/);
	});

	test("a listed terminal is still refused for input", async () => {
		const fake = fakeDesktop([KONSOLE], { focused: 0 });
		const run = runtime(fake.desktop, { windows: ["Konsole"] }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run("await desktop.call('press_key', { window_id: 4732136258403296, key: 'Enter' })"), /off limits/);
		await assert.rejects(run(`await desktop.call('get_app_state', { window_id: ${KONSOLE.window_id} }); await desktop.hotkey(['Ctrl', 'L'])`), /off limits/);
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
	});

	test("KDE_AGENT_ALLOW_TERMINAL=1 builds a prelude without the terminal guard, and a listed terminal works", async () => {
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

describe("prelude: takeover pause, focus and spans", () => {
	/**
	 * A fake of the takeover channel (input/repl-channel.mjs). `replies` are the
	 * watcher's answers, one per query (the last one repeats). `paused` gives the
	 * manual flag per check. `queryError` makes every query fail.
	 */
	function fakeChannel({ replies = [{ ok: true, state: "idle", last_user: null, remaining: 0 }], paused = [], queryError = null } = {}) {
		const calls = { queries: [], spans: [], paused: 0 };
		const left = [...replies];
		return {
			calls,
			span(begin, end) {
				calls.spans.push([begin, end]);
				return true;
			},
			paused() {
				calls.paused += 1;
				return paused.length > 0 ? paused.shift() : false;
			},
			async query(request) {
				calls.queries.push(request);
				if (queryError) throw queryError;
				return left.length > 1 ? left.shift() : { ...left[0] };
			},
		};
	}

	const KC_TARGET = `await desktop.call('get_app_state', { window_id: ${KCALC.window_id} });`;

	test("the countdown reaches the island only for an agent run or KDE_AGENT_PILL=on (terminal runs: never)", async () => {
		const terminal = fakeChannel();
		const fakeT = fakeDesktop([KCALC, ZEN], { focused: 0 });
		await runtime(fakeT.desktop, { windows: LIST, channel: terminal, pillShown: false }).run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.equal(terminal.calls.queries[0].pill, false, "a terminal run sends no countdown to the pill");
		const agent = fakeChannel();
		const fakeA = fakeDesktop([KCALC, ZEN], { focused: 0 });
		await runtime(fakeA.desktop, { windows: LIST, channel: agent, pillShown: true }).run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.equal(agent.calls.queries[0].pill, true, "the agent's run shows its countdown on the pill");
	});

	test("with nothing to wait for: one check (no heartbeat), the input, then one span", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.equal(channel.calls.queries.length, 1);
		assert.equal(channel.calls.queries[0].wait, false, "not waiting: no countdown heartbeat");
		assert.equal(channel.calls.spans.length, 1, "one injection, one span");
		const [begin, end] = channel.calls.spans[0];
		assert.ok(begin <= end && end - begin < 60, "the span is the input call");
	});

	test("a pause waits until the watcher says go, then the input goes through", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({
			replies: [
				{ ok: true, remaining: 0.45 },
				{ ok: true, remaining: 0.2 },
				{ ok: true, remaining: 0 },
			],
		});
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		const from = fake.rpcs.length;
		const started = Date.now();
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.ok(Date.now() - started >= 350, "the script waited for the operator");
		assert.deepEqual(channel.calls.queries.map((q) => q.wait), [false, true, true], "the first check is not a heartbeat; the rest are");
		assert.deepEqual(inputsSince(fake.rpcs, from).map((r) => r.tool), ["press_key"]);
	});

	test("the pause counts against the REPL limit: with under 10 s left it ends the script with a clear error", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		// A 10.5 s limit leaves 0.5 s of pause budget: the wait runs out of it at once.
		const channel = fakeChannel({ replies: [{ ok: true, remaining: 3 }] });
		const run = runtime(fake.desktop, { windows: LIST, channel, limitMs: 10_500 }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run(`${KC_TARGET} await desktop.hotkey(['Shift']);`), /paused by the user; run the script again/);
		assert.equal(inputsSince(fake.rpcs, from).length, 0, "no input was sent during or after the pause");
		assert.equal(channel.calls.spans.length, 0, "no span: nothing was injected");
	});

	test("with the limit far away, the same pause is allowed to run", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ replies: [{ ok: true, remaining: 0 }] });
		const run = runtime(fake.desktop, { windows: LIST, channel, limitMs: 120_000 }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.equal(channel.calls.spans.length, 1);
	});

	test("the budget is the REPL limit minus 10 s, in the prelude", () => {
		assert.match(buildPrelude(true, ["KCalc"], 90_000), /st\.deadline = Date\.now\(\) \+ 80000;/);
		assert.match(buildPrelude(true, ["KCalc"]), /st\.deadline = Date\.now\(\) \+ 110000;/);
	});

	test("a manual pause flag holds the script while it is set, even when the watcher says go", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ paused: [true, true, false], replies: [{ ok: true, remaining: 0 }] });
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		const from = fake.rpcs.length;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.equal(channel.calls.queries.length, 3);
		assert.deepEqual(channel.calls.queries.map((q) => q.manual), [true, true, false]);
		assert.deepEqual(inputsSince(fake.rpcs, from).map((r) => r.tool), ["press_key"]);
	});

	test("a manual pause still holds when the watcher is down", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ paused: [true, false], queryError: new Error("the takeover watcher is not reachable (ENOENT)") });
		const logs = [];
		const run = runtime(fake.desktop, { windows: LIST, channel, logs }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']); await desktop.hotkey(['Shift']);`);
		assert.equal(channel.calls.paused, 3, "the flag was read before each check: two for the first input, one for the second");
		assert.equal(logs.filter((l) => /takeover pause unavailable: the takeover watcher is not reachable/.test(l)).length, 1, "reported once per script");
	});

	test("a watcher that is down: the script runs without a pause, and says why once", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ queryError: new Error("the takeover watcher is not reachable (ENOENT)") });
		const logs = [];
		const run = runtime(fake.desktop, { windows: LIST, channel, logs }).run;
		const from = fake.rpcs.length;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']); await desktop.hotkey(['Shift']);`);
		assert.equal(inputsSince(fake.rpcs, from).filter((r) => r.tool === "press_key").length, 2, "both inputs went through");
		assert.equal(logs.filter((l) => l.startsWith("takeover pause unavailable")).length, 1);
		assert.equal(channel.calls.spans.length, 2);
	});

	test("a watcher that reports an error (idlewatch missing) runs the script and says the reason", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ replies: [{ ok: false, error: "idlewatch is not built (/x/idlewatch)" }] });
		const logs = [];
		const run = runtime(fake.desktop, { windows: LIST, channel, logs }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.ok(logs.some((l) => l.includes("takeover pause unavailable: idlewatch is not built")));
	});

	test("no channel in this REPL: the script runs, and the log says so", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: LIST, logs }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']);`);
		assert.ok(logs.some((l) => l.startsWith("takeover pause unavailable: no takeover channel")));
	});

	test("the channel global is taken and removed: user code cannot see it", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		assert.equal(await run("return typeof __gcChannel"), "undefined");
	});

	test("reads never pause and never leave a span", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel({ replies: [{ ok: true, remaining: 5 }] });
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		await run("await desktop.windows(); await (await desktop.window('KCalc')).state(); await desktop.focused();");
		assert.equal(channel.calls.queries.length, 0);
		assert.equal(channel.calls.spans.length, 0);
	});

	test("every input leaves exactly one span, even when it fails", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: null, focusable: false });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		await assert.rejects(run(`${KC_TARGET} await desktop.hotkey(['Shift']);`), /could not focus/);
		assert.equal(channel.calls.spans.length, 1);
	});

	test("a pointer click on a window takes the pen route: one tap, no activate_window, and the tap focuses the window", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], channel }).run;
		const from = fake.rpcs.length;
		await run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`);
		const seq = fake.rpcs.slice(from).map((r) => r.tool);
		assert.deepEqual(seq, ["list_windows", "focused_window", "click", "focused_window"], "allow-list, focus read, the tap, the focus read after the tap");
		assert.equal(inputsSince(fake.rpcs, from)[0].args.delivery, "background");
		assert.equal(fake.state.focused, 0, "the tap gave KCalc (index 0) the focus");
	});

	test("without a pen route, the input follows only after the focus is verified: notice, focus, verify, then the click", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1, penRoute: false });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], channel }).run;
		const from = fake.rpcs.length;
		await run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`);
		const seq = fake.rpcs.slice(from).map((r) => r.tool);
		assert.deepEqual(seq, ["list_windows", "focused_window", "click", "focused_window", "activate_window", "focused_window", "click"], "allow-list, focus read, the notice, focus check, focus, verify, then the input");
		const clicks = fake.rpcs.slice(from).filter((r) => r.tool === "click");
		assert.equal(clicks[0].args.delivery, "background", "the first click asks for the pen route");
		assert.equal(clicks[1].args.delivery, undefined, "the click that lands is focused input, sent after the verify");
		assert.equal(fake.state.blindSends.length, 0);
	});

	test("an input whose window cannot take focus is refused, and the click is not sent", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1, focusable: false, penRoute: false });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], channel }).run;
		const from = fake.rpcs.length;
		await assert.rejects(run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`), /could not focus the window the script targets/);
		assert.equal(inputsSince(fake.rpcs, from).filter((r) => r.tool === "click" && r.args.delivery === undefined).length, 0, "no focused click was sent");
	});

	test("a window handle's input uses that handle's window, not the last one targeted", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, penRoute: false });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], channel }).run;
		const from = fake.rpcs.length;
		await run(`${KC_TARGET} await desktop.call('click', { window_id: ${ZEN.window_id}, x: 1, y: 1 });`);
		const activate = inputsSince(fake.rpcs, from).find((r) => r.tool === "activate_window");
		assert.equal(activate.args.window_id, ZEN.window_id);
		assert.equal(inputsSince(fake.rpcs, from).find((r) => r.tool === "click" && r.args.delivery === undefined).args.window_id, ZEN.window_id);
	});

	test("the pause is per input: each input checks again", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: LIST, channel }).run;
		await run(`${KC_TARGET} await desktop.hotkey(['Shift']); await desktop.click(1, 1); await desktop.hotkey(['Shift']);`);
		assert.equal(channel.calls.queries.length, 3);
		assert.equal(channel.calls.spans.length, 3);
	});

	/** The input and focus calls since index `from`, in order (reads that the gate makes for the allow-list are left out). */
	const motionOf = (fake, from) => fake.rpcs.slice(from).map((r) => r.tool).filter((t) => MOTION.has(t));
	const MOTION = new Set(["activate_window", "focused_window", "press_key", "type_text", "set_value", "perform_action", "click", "scroll", "drag"]);
	const ENTRY = "const z = await desktop.window('Zen'); const e = await z.find({ role: 'entry' });";

	test("an AT-SPI set_value on an unfocused allowed window sends no activate_window, and the focus stays where it was", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["Zen"], channel }).run;
		const from = fake.rpcs.length;
		await run(`${ENTRY} await e.setValue('hello');`);
		assert.deepEqual(inputsSince(fake.rpcs, from).map((r) => r.tool), ["set_value"]);
		assert.equal(fake.state.focused, 0, "KCalc keeps the focus");
		assert.equal(channel.calls.queries.length, 0, "not focused: no operator wait");
		assert.equal(channel.calls.spans.length, 1, "the input still leaves its span");
	});

	test("an AT-SPI set_value on the focused window keeps the operator wait", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["Zen"], channel }).run;
		await run(`${ENTRY} await e.setValue('hello');`);
		assert.equal(channel.calls.queries.length, 1, "one check before the input, as for any input");
		assert.equal(channel.calls.queries[0].wait, false);
	});

	test("an element action (perform_action) sends no activate_window and no delivery, and the focus does not move", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run = runtime(fake.desktop, { windows: ["Zen"] }).run;
		const from = fake.rpcs.length;
		await run(`${ENTRY} await e.performAction('click');`);
		const sent = inputsSince(fake.rpcs, from);
		assert.deepEqual(sent.map((r) => r.tool), ["perform_action"]);
		assert.ok(sent.every((r) => r.args.delivery === undefined), "no delivery on an action");
		assert.equal(fake.state.focused, 0, "the focus did not move");
	});

	test("an element type_text and a press of Enter carry delivery background, take no focus, and get no notice", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run = runtime(fake.desktop, { windows: ["Zen"] }).run;
		const from = fake.rpcs.length;
		await run(`${ENTRY} await e.type('hi'); await e.press('Enter');`);
		const sent = inputsSince(fake.rpcs, from);
		assert.deepEqual(sent.map((r) => r.tool), ["type_text", "press_key"]);
		assert.ok(sent.every((r) => r.args.delivery === "background"));
		assert.equal(fake.state.focused, 0, "the focus did not move");
		assert.equal(fake.state.noticed, false, "the AT-SPI route answered: no notice");
		assert.equal(fake.state.blindSends.length, 0);
	});

	test("a chord on an element has no background route: the window is focused and checked first, and no route is tried", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		const from = fake.rpcs.length;
		await run(`${ENTRY} await e.press('Control+a');`);
		assert.deepEqual(motionOf(fake, from), ["focused_window", "activate_window", "focused_window", "press_key"], "focus read, activate, verify, then the key");
		assert.equal(inputsSince(fake.rpcs, from).find((r) => r.tool === "press_key").args.delivery, undefined);
		assert.equal(fake.state.noticed, false, "no background try");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), [`${FOCUS_MARK}press_key|no background route`]);
	});

	test("a notice on an element key: the window is focused, verified, and the key is sent with no delivery", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, atSpiRoute: false });
		const run = runtime(fake.desktop, { windows: ["Zen"] }).run;
		const from = fake.rpcs.length;
		await run(`${ENTRY} await e.type('hi');`);
		assert.deepEqual(motionOf(fake, from), ["focused_window", "type_text", "focused_window", "activate_window", "focused_window", "type_text"], "read, the notice, read, activate, verify, the typing");
		const typed = inputsSince(fake.rpcs, from).filter((r) => r.tool === "type_text");
		assert.equal(typed[0].args.delivery, "background");
		assert.equal(typed[1].args.delivery, undefined, "the typing that lands is focused input, sent after the verify");
		assert.equal(fake.state.blindSends.length, 0);
	});

	test("after one notice, a later element key still tries its route first and waits for the operator; the server's focused send is reported", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, atSpiRoute: false });
		const channel = fakeChannel();
		const logs = [];
		const session = runtime(fake.desktop, { windows: ["Zen"], channel, logs });
		await session.run(`${ENTRY} await e.type('a');`);
		const from = fake.rpcs.length;
		const queries = channel.calls.queries.length;
		await session.run(`${ENTRY} await e.type('b');`);
		const typed = inputsSince(fake.rpcs, from).filter((r) => r.tool === "type_text");
		assert.equal(typed.length, 1, "one send");
		assert.equal(typed[0].args.delivery, "background", "the route is tried again");
		assert.equal(fake.state.blindSends.length, 1, "the server sent it with focus");
		assert.ok(channel.calls.queries.length > queries, "the operator wait ran before the send");
		assert.ok(logs.includes(`${FOCUS_MARK}type_text|sent with focus, no background route`));
	});

	test("a pen notice does not turn off the element route: a later element key goes in the background", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, penRoute: false });
		const session = runtime(fake.desktop, { windows: ["KCalc", "Zen"] });
		await session.run(`await desktop.call('click', { window_id: ${ZEN.window_id}, x: 5, y: 5 });`);
		const from = fake.rpcs.length;
		await session.run(`${ENTRY} await e.type('b');`);
		const typed = inputsSince(fake.rpcs, from).filter((r) => r.tool === "type_text");
		assert.equal(typed.length, 1);
		assert.equal(typed[0].args.delivery, "background");
		assert.equal(fake.state.blindSends.length, 0);
	});

	test("a window-only hotkey focuses the window, verifies it, and sends the key with no delivery: KWin has no route for it", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		const from = fake.rpcs.length;
		await run("const z = await desktop.window('Zen'); await z.hotkey(['Control', 's']);");
		assert.deepEqual(motionOf(fake, from), ["focused_window", "activate_window", "focused_window", "press_key"]);
		assert.equal(inputsSince(fake.rpcs, from)[0].args.delivery, undefined);
		assert.equal(fake.state.noticed, false, "no background try for window keys");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), [`${FOCUS_MARK}press_key|keys need the focus`]);
	});

	test("a pen tap that gives the window the focus is logged as a focus event; a tap on the focused window is not", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], logs }).run;
		await run(`await desktop.call('click', { window_id: ${ZEN.window_id}, x: 5, y: 5 });`);
		assert.equal(fake.state.focused, 1, "the tap focused Zen");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), [`${FOCUS_MARK}click|pen tap gives the window focus`]);
		const again = [];
		const fake2 = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const run2 = runtime(fake2.desktop, { windows: ["KCalc", "Zen"], logs: again }).run;
		await run2(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`);
		assert.deepEqual(again.filter((l) => l.startsWith(FOCUS_MARK)), []);
	});

	test("a pointer click keeps the operator wait: one check runs before the tap", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const channel = fakeChannel();
		const run = runtime(fake.desktop, { windows: ["KCalc", "Zen"], channel }).run;
		await run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`);
		assert.equal(channel.calls.queries.length, 1);
		assert.equal(channel.calls.queries[0].wait, false);
		assert.equal(channel.calls.spans.length, 1);
	});

	test("after a pen notice, a later pointer click tries the pen again; the server's focused send is reported", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1, penRoute: false });
		const logs = [];
		const session = runtime(fake.desktop, { windows: ["KCalc"], logs });
		await session.run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 5, y: 5 });`);
		const from = fake.rpcs.length;
		await session.run(`await desktop.call('click', { window_id: ${KCALC.window_id}, x: 6, y: 6 });`);
		const clicks = inputsSince(fake.rpcs, from).filter((r) => r.tool === "click");
		assert.equal(clicks.length, 1);
		assert.equal(clicks[0].args.delivery, "background");
		assert.equal(fake.state.blindSends.length, 1);
		assert.ok(logs.includes(`${FOCUS_MARK}click|sent with focus, no background route`));
	});

});

describe("prelude: an element click takes the AT-SPI route only with a click action on its cached node", () => {
	const ZEN_TREE = [
		{ index: 0, role: "push button", name: "Close tab", actions: ["click"] },
		{ index: 1, role: "push button", name: "Reload", actions: [{ name: "Press" }] },
		{ index: 2, role: "check box", name: "Wrap", actions: ["toggle"] },
		{ index: 3, role: "text", name: "", states: ["editable"] },
	];

	/** One run on Zen, which does not have the focus (KCalc has it). The run is raw: no focus give-back. */
	async function clickRun(code) {
		const app = { nodes: (w) => (w.window_id === ZEN.window_id ? ZEN_TREE : []), onInput: ({ tool }) => ({ ok: true, tool }) };
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, app });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		const from = fake.rpcs.length;
		await run(code);
		const rpcs = fake.rpcs.slice(from);
		return {
			fake,
			logs,
			sent: inputsSince(fake.rpcs, from),
			activated: rpcs.filter((r) => r.tool === "activate_window"),
			notes: logs.filter((l) => l.startsWith(FOCUS_MARK)),
		};
	}

	test("a plain click on an element whose first action is click keeps the AT-SPI route: no focus moves", async () => {
		const out = await clickRun("const z = await desktop.window('Zen'); const e = await z.find({ role: 'push button', name: 'Close tab' }); await e.click();");
		assert.deepEqual(out.sent.map((r) => r.tool), ["click"]);
		assert.equal(out.sent[0].args.delivery, undefined);
		assert.equal(out.activated.length, 0, "no activate_window");
		assert.equal(out.fake.state.focused, 0, "KCalc keeps the focus");
		assert.deepEqual(out.notes, []);
	});

	test("press and toggle count as click actions, and an action given as an object counts too", async () => {
		const press = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'push button', name: 'Reload' })).click();");
		assert.equal(press.activated.length, 0, "Press (object form) keeps the route");
		const toggle = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'check box' })).click();");
		assert.equal(toggle.activated.length, 0, "toggle keeps the route");
		assert.equal(toggle.fake.state.focused, 0);
	});

	test("an element with no action takes the focus route, and the log says the click uses the pointer", async () => {
		const out = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'text' })).click();");
		assert.deepEqual(out.notes, [`${FOCUS_MARK}click|element click uses the pointer`]);
		assert.deepEqual(out.sent.map((r) => r.tool), ["activate_window", "click"], "the window is focused and checked, then the click");
		assert.equal(out.sent[0].args.window_id, ZEN.window_id);
		assert.equal(out.fake.state.focused, 1);
	});

	test("a right click or a double click takes the focus route, even on an element with a click action", async () => {
		const right = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'push button', name: 'Close tab' })).rightClick();");
		assert.equal(right.sent.find((r) => r.tool === "click").args.button, "right");
		assert.equal(right.activated.length, 1, "focused first");
		const double = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'push button', name: 'Close tab' })).doubleClick();");
		assert.equal(double.sent.find((r) => r.tool === "click").args.click_count, 2);
		assert.equal(double.activated.length, 1, "focused first");
	});

	test("a click by name or with an object_ref takes the focus route: no cached index names the element", async () => {
		const byName = await clickRun("const z = await desktop.window('Zen'); await z.click('Close tab');");
		assert.equal(byName.notes.length, 1);
		assert.equal(byName.activated.length, 1);
		const ref = await clickRun(`await desktop.call('click', { window_id: ${ZEN.window_id}, object_ref: 'obj-1' });`);
		assert.equal(ref.activated.length, 1);
	});

	test("a click with no snapshot_id uses the latest cached snapshot, so the route follows the node it names", async () => {
		const atSpi = await clickRun(`await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); await desktop.call('click', { window_id: ${ZEN.window_id}, element_index: 0 });`);
		assert.equal(atSpi.activated.length, 0, "the latest snapshot names a click action");
		const pointer = await clickRun(`await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); await desktop.call('click', { window_id: ${ZEN.window_id}, element_index: 3 });`);
		assert.equal(pointer.activated.length, 1, "the latest snapshot names a node with no action");
	});

	test("a snapshot the cache has dropped gives the focus route", async () => {
		const out = await clickRun(`const first = await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); for (let i = 0; i < 4; i += 1) await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); await desktop.call('click', { window_id: ${ZEN.window_id}, element_index: 0, snapshot_id: first.snapshot_id });`);
		assert.deepEqual(out.notes, [`${FOCUS_MARK}click|element click uses the pointer`]);
	});

	test("the cache keeps the latest four snapshots: a click on the fourth-latest one keeps its route", async () => {
		const out = await clickRun(`const first = await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); for (let i = 0; i < 3; i += 1) await desktop.call('get_app_state', { window_id: ${ZEN.window_id} }); await desktop.call('click', { window_id: ${ZEN.window_id}, element_index: 0, snapshot_id: first.snapshot_id });`);
		assert.deepEqual(out.notes, [], "still cached: no focus");
		assert.equal(out.activated.length, 0);
	});

	test("the nodes of a get_tree_page page are cached under the snapshot they came from", async () => {
		const out = await clickRun(`const st = await desktop.call('get_app_state', { window_id: ${ZEN.window_id}, max_tree_bytes: 0 }); await desktop.call('get_tree_page', { snapshot_id: st.snapshot_id }); await desktop.call('click', { window_id: ${ZEN.window_id}, element_index: 0, snapshot_id: st.snapshot_id });`);
		assert.equal(out.activated.length, 0, "the page's node names a click action");
		assert.deepEqual(out.sent.map((r) => r.tool), ["click"]);
	});

	test("perform_action and set_value keep the AT-SPI route with no focus", async () => {
		const out = await clickRun("const z = await desktop.window('Zen'); await (await z.find({ role: 'push button', name: 'Close tab' })).performAction('click');");
		assert.deepEqual(out.sent.map((r) => r.tool), ["perform_action"]);
		assert.equal(out.activated.length, 0);
	});
});

describe("prelude: typeInto sends the text by the editor's text route first", () => {
	const KATE = { window_id: 620, title: "Untitled — Kate", app_id: "org.kde.kate", wm_class: "org.kde.kate" };

	/** A Kate-like editor: one text area with bounds and no action. Its title changes with each typing (a star). */
	function kateApp(win, refuseElementText) {
		const model = { typed: [], clicks: [] };
		model.nodes = (w) =>
			w.window_id !== win.window_id
				? []
				: [
						{ index: 0, role: "frame", name: w.title, states: ["active", "showing", "visible"] },
						{ index: 1, role: "text", name: "", states: ["editable", "enabled", "focusable", "multi-line", "sensitive", "focused", "showing", "visible"], bounds: { x: 10, y: 40, width: 800, height: 500 } },
					];
		model.onInput = ({ tool, args, element }) => {
			if (tool === "click" && args.element_index !== undefined) model.clicks.push(element(args).bounds ?? null);
			if (tool === "type_text") {
				if (args.element_index !== undefined && refuseElementText) throw new Error("the field refused EditableText");
				model.typed.push(args.text);
				win.title = `Untitled (${model.typed.join("")}) * — Kate`;
			}
			return { ok: true, tool };
		};
		return model;
	}

	const TYPE = "const w = await waitWindow('Untitled'); return typeInto(w, 'hello', { verifyMs: 300 });";
	/** The tools in order, with each run of the same tool counted once. */
	const collapse = (tools) => tools.filter((tool, i) => i === 0 || tool !== tools[i - 1]);

	test("a working text route: the text lands, no click is sent and no focus moves", async () => {
		const win = { ...KATE };
		const model = kateApp(win, false);
		const fake = fakeDesktop([win, KCALC], { focused: 1, app: model });
		const run = runtime(fake.desktop, { windows: ["Kate"] }).run;
		const from = fake.rpcs.length;
		const out = JSON.parse(JSON.stringify(await run(TYPE)));
		assert.deepEqual(out, { typed: "hello", verified: "title" });
		assert.deepEqual(model.typed, ["hello"]);
		assert.deepEqual(model.clicks, [], "the editor was not clicked");
		assert.deepEqual(inputsSince(fake.rpcs, from).map((r) => r.tool), ["type_text"]);
		assert.equal(fake.state.focused, 1, "KCalc keeps the focus");
	});

	test("a refused text route with nothing landed: the window is focused, the editor clicked, then the text typed with the focus", async () => {
		const win = { ...KATE };
		const model = kateApp(win, true);
		const fake = fakeDesktop([win, KCALC], { focused: 1, app: model });
		const run = runtime(fake.desktop, { windows: ["Kate"] }).run;
		const from = fake.rpcs.length;
		const out = JSON.parse(JSON.stringify(await run(TYPE)));
		assert.deepEqual(out, { typed: "hello", verified: "title" });
		assert.deepEqual(model.typed, ["hello"], "typed once");
		assert.deepEqual(collapse(inputsSince(fake.rpcs, from).map((r) => r.tool)), ["type_text", "activate_window", "click", "type_text"], "focusAndCheck may send the activation twice; the order is what matters");
		assert.deepEqual(model.clicks, [{ x: 10, y: 40, width: 800, height: 500 }], "the editor was clicked after the focus");
		assert.equal(fake.state.focused, 0, "Kate has the focus for the typing");
	});
});

describe("prelude: a screenshot of a window that is not focused raises it, and the run notes it", () => {
	const RAISE = `${FOCUS_MARK}screenshot|screenshot raises the window`;

	test("win.screenshot of an unfocused window is noted once, and the capture raises the window", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		await run("const z = await desktop.window('Zen'); await z.screenshot({ format: 'png' });");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), [RAISE]);
		assert.equal(fake.state.focused, 1, "Zen was raised, as the server raises it");
	});

	test("a capture of the focused window adds no note", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		await run("const z = await desktop.window('Zen'); await z.screenshot({ format: 'png' });");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), []);
	});

	test("shot() of an unfocused window with a file gives one note and writes the file", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		const file = await run("const z = await desktop.window('Zen'); return (await shot({ win: z, send: false })).file;");
		assert.equal(existsSync(file), true, "the shot file exists");
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), [RAISE]);
	});

	test("raise_window false on an unfocused window is refused as the server refuses it, and no focus moves", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const logs = [];
		const run = runtime(fake.desktop, { windows: ["Zen"], logs }).run;
		await assert.rejects(run("const z = await desktop.window('Zen'); await z.screenshot({ raise_window: false });"), /raise_window=false requires the requested window to already be focused/);
		assert.equal(fake.state.focused, 0);
		assert.deepEqual(logs.filter((l) => l.startsWith(FOCUS_MARK)), []);
	});
});

describe("prelude: the focus goes back to the window that had it before the run", () => {
	const notesOf = (logs) => logs.filter((l) => l.startsWith(NOTE_MARK)).map((l) => l.slice(NOTE_MARK.length));
	const movedOf = (logs) => logs.filter((l) => l.startsWith(FOCUS_MOVED_MARK)).map((l) => l.slice(FOCUS_MOVED_MARK.length));

	test("a run that moved the focus gets it back at the end, and the result notes it", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		const from = fake.rpcs.length;
		assert.equal(await session.run("const z = await desktop.window('Zen'); await z.focus(); return 'done';"), "done");
		assert.equal(fake.state.focused, 0, "KCalc has the focus again");
		assert.deepEqual(notesOf(session.logs), ['focus given back to "KCalc"']);
		const activations = inputsSince(fake.rpcs, from).filter((r) => r.tool === "activate_window").map((r) => r.args.window_id);
		assert.equal(activations.at(-1), KCALC.window_id, "the give-back is the last activation");
		assert.ok(activations.includes(ZEN.window_id), "the run's own focus call came first");
		assert.deepEqual(movedOf(session.logs), [], "the run's own activation is in the focus line, not a move");
	});

	test("the give-back also runs when the script fails, and the error still reaches the caller", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		await assert.rejects(session.run("const z = await desktop.window('Zen'); await z.focus(); throw new Error('boom');"), /boom/);
		assert.equal(fake.state.focused, 0);
		assert.deepEqual(notesOf(session.logs), ['focus given back to "KCalc"']);
	});

	test("a run that leaves the focus where it was sends no activate_window and adds no note", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["KCalc"], wrapped: true });
		const from = fake.rpcs.length;
		await session.run("return (await desktop.focused()).title;");
		assert.deepEqual(inputsSince(fake.rpcs, from), []);
		assert.deepEqual(notesOf(session.logs), []);
	});

	test("keep_focus: true skips the give-back: the window the run took keeps the focus", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true, focusPlan: { baseline: null, keep: true } });
		await session.run("const z = await desktop.window('Zen'); await z.focus();");
		assert.equal(fake.state.focused, 1, "Zen keeps the focus");
		assert.deepEqual(notesOf(session.logs), []);
	});

	test("a focus change that no note explains is reported as moved by the app, and given back", async () => {
		const SAVE = { window_id: 503, title: "Save changes — Other", app_id: "org.other.app", wm_class: "org.other.app" };
		const windows = [KCALC, ZEN];
		const app = {
			nodes: () => [],
			onInput({ tool, args, state }) {
				if (tool === "press_key" && args.key === "Control+n") {
					windows.push(SAVE);
					state.focused = windows.length - 1;
				}
				return { ok: true, tool };
			},
		};
		const fake = fakeDesktop(windows, { focused: 0, app });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		await session.run(`await desktop.call('press_key', { window_id: ${ZEN.window_id}, key: 'Control+n' }); return 1;`);
		assert.deepEqual(movedOf(session.logs), [SAVE.title]);
		assert.equal(fake.state.focused, 0, "KCalc has the focus again");
		assert.deepEqual(notesOf(session.logs), ['focus given back to "KCalc"']);
	});

	test("a window that had the focus moved to it by someone else (the operator's click) keeps it: no give-back", async () => {
		const OTHER = { window_id: 504, title: "Steam", app_id: "steam", wm_class: "steam" };
		const windows = [KCALC, ZEN, OTHER];
		const app = {
			nodes: () => [],
			onInput({ tool, args, state }) {
				if (tool === "press_key" && args.key === "Control+n") state.focused = 2;
				return { ok: true, tool };
			},
		};
		const fake = fakeDesktop(windows, { focused: 0, app });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		const from = fake.rpcs.length;
		await session.run(`await desktop.call('press_key', { window_id: ${ZEN.window_id}, key: 'Control+n' }); return 1;`);
		assert.equal(fake.state.focused, 2, "Steam keeps the focus");
		const activations = inputsSince(fake.rpcs, from).filter((r) => r.tool === "activate_window").map((r) => r.args.window_id);
		assert.ok(!activations.includes(KCALC.window_id), "no give-back activation");
		assert.deepEqual(notesOf(session.logs), ['focus not given back: "Steam" has it, and the run did not put it there']);
	});

	test("keep_focus: true still reports the move, and leaves the app's window focused", async () => {
		const SAVE = { window_id: 503, title: "Save changes — Other", app_id: "org.other.app", wm_class: "org.other.app" };
		const windows = [KCALC, ZEN, SAVE];
		const app = {
			nodes: () => [],
			onInput({ tool, args, state }) {
				if (tool === "press_key" && args.key === "Control+n") state.focused = 2;
				return { ok: true, tool };
			},
		};
		const fake = fakeDesktop(windows, { focused: 0, app });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true, focusPlan: { baseline: null, keep: true } });
		await session.run(`await desktop.call('press_key', { window_id: ${ZEN.window_id}, key: 'Control+n' });`);
		assert.deepEqual(movedOf(session.logs), [SAVE.title]);
		assert.equal(fake.state.focused, 2);
		assert.deepEqual(notesOf(session.logs), []);
	});

	test("a recorded window that is gone gives a note, and the focus stays where the run left it", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true, focusPlan: { baseline: { window_id: 4242, title: "Gone window" }, keep: false } });
		await session.run("const z = await desktop.window('Zen'); await z.focus();");
		assert.equal(fake.state.focused, 1);
		assert.deepEqual(notesOf(session.logs), ['focus not given back: "Gone window" is gone']);
	});

	test("a give-back that the desktop does not confirm is reported, and nothing is claimed", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0, refuseFocus: [KCALC.window_id] });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		await session.run("const z = await desktop.window('Zen'); await z.focus();");
		assert.equal(fake.state.focused, 1);
		assert.deepEqual(notesOf(session.logs), ['could not give the focus back to "KCalc" (focus not verified)']);
	});

	test("runBody keeps the user's lines where they were: line 2 of the code is line 2 of the run", () => {
		const body = runBody("const a = 1;\nreturn a;");
		assert.equal(body.split("\n")[1], "return a;");
		assert.match(body.split("\n")[0], /^try \{ await desktop\.__gcState\.begin\(\); const a = 1;$/);
	});

	test("a comment on the last line does not swallow the finally", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["Zen"], wrapped: true });
		assert.equal(await session.run("return 1; // done"), 1);
	});

	test("the agent-mode baseline is the window the prompt started with, not the window the run started with", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 0 });
		const session = runtime(fake.desktop, { windows: ["KCalc"], wrapped: true, focusPlan: { baseline: { window_id: ZEN.window_id, title: ZEN.title }, keep: false } });
		await session.run("const k = await desktop.window('KCalc'); await k.focus();");
		assert.equal(fake.state.focused, 1, "the operator's window (Zen) has the focus again");
		assert.deepEqual(notesOf(session.logs), [`focus given back to "${ZEN.title}"`]);
	});

	test("the give-back uses the internal call, so the baseline window need not be on the list", async () => {
		const fake = fakeDesktop([KCALC, ZEN], { focused: 1 });
		const session = runtime(fake.desktop, { windows: ["KCalc"], wrapped: true, focusPlan: { baseline: { window_id: ZEN.window_id, title: ZEN.title }, keep: false } });
		await session.run("const k = await desktop.window('KCalc'); await k.focus();");
		assert.equal(fake.state.focused, 1, "Zen, which is not listed, gets the focus back");
	});
});

describe("keep_focus: the parameter and its check", () => {
	test("parseKeepFocus: undefined is false, true and false are kept, anything else is refused", () => {
		assert.deepEqual(parseKeepFocus(undefined), { ok: true, keep: false });
		assert.deepEqual(parseKeepFocus(true), { ok: true, keep: true });
		assert.deepEqual(parseKeepFocus(false), { ok: true, keep: false });
		assert.match(parseKeepFocus("yes").error, /keep_focus must be true or false/);
		assert.match(parseKeepFocus(null).error, /keep_focus must be true or false/);
	});

	test("the schema has an optional boolean keep_focus, and the description names it in one line", () => {
		const pi = fakePi();
		extension(pi);
		const tool = pi.tools.find((t) => t.name === "desktop_script");
		assert.equal(tool.parameters.properties.keep_focus.type, "boolean");
		assert.equal(tool.parameters.required.includes("keep_focus"), false);
		assert.equal(DESCRIPTION.split("\n").filter((line) => line.includes("keep_focus")).length, 1);
		assert.ok(DESCRIPTION.length < 3200, `description is ${DESCRIPTION.length} chars`);
	});

	test("execute refuses a non-boolean keep_focus before any REPL call", async () => {
		const pi = fakePi();
		registerDesktopScript(pi, StubType, {});
		const tool = pi.tools.find((t) => t.name === "desktop_script");
		const result = await tool.execute("keep", { code: "return 1", windows: ["KCalc"], keep_focus: "yes" }, undefined, undefined, {});
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^ERROR: keep_focus must be true or false/);
	});
});

describe("agent mode: the focus at the start of the prompt is the one a run gives back", () => {
	/**
	 * A registered tool in agent mode (KDE_AGENT_MODE=1) with a fake REPL. The fake answers the focus read
	 * from `focusFile` (a JSON window, or ERROR), and echoes the focus plan of a run (SHOWPLAN).
	 */
	function agentSession(initial) {
		const dir = mkdtempSync(join(tmpdir(), "gc-ds-agent-"));
		const wrapper = join(dir, "fake-computer-use-linux");
		const focusFile = join(dir, "focus.json");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		writeFileSync(focusFile, initial);
		const saved = { bin: process.env.COMPUTER_USE_LINUX_BIN, mode: process.env.KDE_AGENT_MODE, file: process.env.GC_FAKE_FOCUS_FILE };
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		process.env.KDE_AGENT_MODE = "1";
		process.env.GC_FAKE_FOCUS_FILE = focusFile;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		const tool = pi.tools.find((t) => t.name === "desktop_script");
		return {
			pi,
			setFocus: (text) => writeFileSync(focusFile, text),
			prompt: async () => {
				for (const fn of pi.handlers.get("before_agent_start") ?? []) await fn({ messageType: "user", prompt: "x" }, {});
			},
			plan: async () => {
				const result = await tool.execute("plan", { code: "SHOWPLAN", windows: ["KCalc"] }, undefined, undefined, {});
				assert.equal(result.isError, false, textOf(result));
				return JSON.parse(textOf(result).match(/^value: (.*)$/m)[1]);
			},
			done() {
				control.reset("test finished");
				for (const [name, key] of [["bin", "COMPUTER_USE_LINUX_BIN"], ["mode", "KDE_AGENT_MODE"], ["file", "GC_FAKE_FOCUS_FILE"]]) {
					if (saved[name] === undefined) delete process.env[key];
					else process.env[key] = saved[name];
				}
				rmSync(dir, { recursive: true, force: true });
			},
		};
	}

	const OPERATOR = { window_id: 77, title: "Konsole — operator" };

	test("before_agent_start reads the focused window through the REPL, and the run's plan carries it", async () => {
		const session = agentSession(JSON.stringify(OPERATOR));
		try {
			await session.prompt();
			assert.deepEqual(await session.plan(), { baseline: OPERATOR, keep: false });
		} finally {
			session.done();
		}
	});

	test("every run of the prompt uses that baseline; the next prompt reads again", async () => {
		const session = agentSession(JSON.stringify(OPERATOR));
		try {
			await session.prompt();
			assert.deepEqual((await session.plan()).baseline, OPERATOR);
			assert.deepEqual((await session.plan()).baseline, OPERATOR, "the second run of the prompt");
			const next = { window_id: 88, title: "Dolphin" };
			session.setFocus(JSON.stringify(next));
			await session.prompt();
			assert.deepEqual((await session.plan()).baseline, next, "the new prompt's window");
		} finally {
			session.done();
		}
	});

	test("a failed focus read falls back to the run's own start window (no baseline)", async () => {
		const session = agentSession("ERROR");
		try {
			await session.prompt();
			assert.equal((await session.plan()).baseline, null);
		} finally {
			session.done();
		}
	});

	test("outside agent mode no read is made at the prompt, and the plan has no baseline", async () => {
		const saved = process.env.KDE_AGENT_MODE;
		delete process.env.KDE_AGENT_MODE;
		const pi = fakePi();
		try {
			registerDesktopScript(pi, StubType, {});
			assert.equal(pi.handlers.get("before_agent_start"), undefined, "no prompt handler");
		} finally {
			if (saved !== undefined) process.env.KDE_AGENT_MODE = saved;
		}
	});
});

// --- 4. Client (fake MCP server) -------------------------------------------

const clients = [];
after(() => rmSync(STATE_DIR, { recursive: true, force: true }));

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
		assert.match(tidy, /\[kde-agent prelude\] const q = ;/);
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
		assert.match(text, /1 screenshot\(s\) from the REPL not sent: use shot\(\) or show\(file\)/);
	});
});

describe("the focus line: the window activations of a run", () => {
	test("no activation: 'focus: not taken'", () => {
		assert.equal(focusLine([]), "focus: not taken");
	});

	test("one activation: 'focus taken 1 time: <tool> (<reason>)'", () => {
		assert.equal(focusLine(["click|no background route"]), "focus taken 1 time: click (no background route)");
	});

	test("several: 'focus taken N times' with each tool and reason, in order", () => {
		assert.equal(
			focusLine(["press_key|keys need the focus", "activate_window|script asked for focus"]),
			"focus taken 2 times: press_key (keys need the focus), activate_window (script asked for focus)",
		);
	});

	test("more than six are counted, and the rest say how many", () => {
		const entries = Array.from({ length: 8 }, (_, i) => `click|reason ${i}`);
		assert.match(focusLine(entries), /^focus taken 8 times: click \(reason 0\), .* \(reason 5\), \+2 more$/);
	});

	test("no report (a timeout, a transport error): the line says so, and does not claim 'not taken'", () => {
		assert.equal(focusLine(undefined), "focus: not reported (the run stopped before it finished)");
	});

	test("parseReply takes the focus markers out of the logs and keeps the other lines", () => {
		const text = JSON.stringify({ ok: true, value: 1, logs: [`${FOCUS_MARK}click|pen tap gives the window focus`, "a line"], error: null, elapsed_ms: 1 });
		const outcome = parseReply({ result: { content: [{ type: "text", text }] } });
		assert.deepEqual(outcome.focus, ["click|pen tap gives the window focus"]);
		assert.deepEqual(outcome.logs, ["a line"]);
	});

	test("a plain-text reply (no payload) has no focus data", () => {
		const outcome = parseReply({ result: { content: [{ type: "text", text: "JavaScript REPL execution timed out after 1000ms" }], isError: true } });
		assert.equal(outcome.focus, undefined);
	});

	/** One desktop_script call through the fake REPL. `logs` go in the reply (see fake-mcp.mjs LOGS); `fail` makes the run fail. */
	async function focusRun(logs, { fail = false, code = null } = {}) {
		const dir = mkdtempSync(join(tmpdir(), "gc-ds-focus-"));
		const wrapper = join(dir, "fake-computer-use-linux");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		try {
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			return await tool.execute("focus", { code: code ?? `LOGS:${JSON.stringify(logs)}${fail ? " FAIL" : ""}`, windows: ["KCalc"] }, undefined, undefined, {});
		} finally {
			control.reset("test finished");
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	}

	test("the result has the focus line, the marker lines are not shown in the logs", async () => {
		const result = await focusRun([`${FOCUS_MARK}press_key|keys need the focus`, "step done"]);
		assert.equal(result.isError, false, textOf(result));
		assert.match(textOf(result), /^focus taken 1 time: press_key \(keys need the focus\)$/m);
		assert.match(textOf(result), /logs:\nstep done/);
		assert.doesNotMatch(textOf(result), /__gcFocus/);
	});

	test("a run that took no focus says 'focus: not taken'", async () => {
		const result = await focusRun(["step done"]);
		assert.match(textOf(result), /^focus: not taken$/m);
	});

	test("a failed run still reports its focus", async () => {
		const result = await focusRun([`${FOCUS_MARK}activate_window|script asked for focus`], { fail: true });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^ERROR: boom$/m);
		assert.match(textOf(result), /^focus taken 1 time: activate_window \(script asked for focus\)$/m);
	});

	test("a run the REPL answers with plain text (its timeout) reports the focus as not reported", async () => {
		const result = await focusRun([], { code: "TIMEOUT" });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^focus: not reported \(the run stopped before it finished\)$/m);
	});

	test("a moved focus with no activation: 'focus moved to <title> by the app' (no 'not taken')", () => {
		assert.equal(focusLine([], "Save changes"), 'focus moved to "Save changes" by the app');
	});

	test("an activation and a move: both, with the move last", () => {
		assert.equal(focusLine(["click|x"], "Save"), 'focus taken 1 time: click (x); focus moved to "Save" by the app');
	});

	test("parseReply takes the move and the result notes out of the logs", () => {
		const text = JSON.stringify({ ok: true, value: 1, logs: [`${FOCUS_MOVED_MARK}Save changes`, `${NOTE_MARK}focus given back to "KCalc"`, "a line"], error: null, elapsed_ms: 1 });
		const outcome = parseReply({ result: { content: [{ type: "text", text }] } });
		assert.equal(outcome.focusMoved, "Save changes");
		assert.deepEqual(outcome.notes, ['focus given back to "KCalc"']);
		assert.deepEqual(outcome.logs, ["a line"]);
	});

	test("the result shows the move in the focus line and the give-back as a note after it", async () => {
		const result = await focusRun([`${FOCUS_MOVED_MARK}Save changes — Other`, `${NOTE_MARK}focus given back to "KCalc"`]);
		assert.equal(result.isError, false, textOf(result));
		assert.match(textOf(result), /^focus moved to "Save changes — Other" by the app$/m);
		assert.match(textOf(result), /^focus given back to "KCalc"$/m);
		assert.doesNotMatch(textOf(result), /__gc/);
	});
});

describe("error hints", () => {
	test("'No matching window found' gets the waitWindow hint, one line", () => {
		const text = formatOutcome({ ok: false, error: 'No matching window found for "Kate"', logs: [], timedOut: false, images: [], sent: [] }, 90);
		assert.match(text, /^hint: use waitWindow\('part of the title or app id'\); desktop\.window\(\) needs an exact match$/m);
		assert.equal(hintFor("No matching window found for \"x\"", []).split("\n").length, 1);
	});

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

// --- 6. Auto-await ---------------------------------------------------------

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const parses = (code) => {
	try {
		new AsyncFunction(code);
		return true;
	} catch {
		return false;
	}
};

describe("auto-await: autoAwait adds the await a model forgot", () => {
	const cases = [
		["a call with a member read gets the await and parentheses", "return desktop.windows().some((w) => w.title)", "return (await desktop.windows()).some((w) => w.title)", ["line 1: desktop.windows"]],
		["a statement that only reads focus becomes a call with an await", "dlg.focus;", "await dlg.focus();", ["line 1: dlg.focus"]],
		["an awaited focus read gets only the call", "await dlg.focus;", "await dlg.focus();", ["line 1: dlg.focus"]],
		["a bare hotkey statement gets the await", "win.hotkey('Ctrl+S');", "await win.hotkey('Ctrl+S');", ["line 1: win.hotkey"]],
		["a promise chain is left alone", "win.hotkey('Ctrl+S').catch(() => {});", "win.hotkey('Ctrl+S').catch(() => {});", []],
		["a global helper gets the await", "const w = waitWindow('KCalc');", "const w = await waitWindow('KCalc');", ["line 1: waitWindow"]],
		["return of a helper with nothing chained is left alone", "return waitWindow('KCalc');", "return waitWindow('KCalc');", []],
		["an awaited call is left alone", "const q = await desktop.windows();", "const q = await desktop.windows();", []],
		["a variable that holds a promise gets its method awaited too", "const wins = desktop.windows();\nwins.find((w) => w.title)", "const wins = await desktop.windows();\nawait wins.find((w) => w.title)", ["line 1: desktop.windows", "line 2: wins.find"]],
		["a loop over a desktop call", "for (const w of desktop.windows()) { }", "for (const w of await desktop.windows()) { }", ["line 1: desktop.windows"]],
		["a slash after a number is a division, not a regex", "const y = 10 / desktop.windows().length;", "const y = 10 / (await desktop.windows()).length;", ["line 1: desktop.windows"]],
		["an await over a chain gets the inner call awaited too", "await desktop.window('KCalc').focus();", "await (await desktop.window('KCalc')).focus();", ["line 1: desktop.window"]],
		["an await over a plain call is left alone", "await desktop.windows();", "await desktop.windows();", []],
		["a chained call after a wrapped call gets its own await", "desktop.window('KCalc').focus();", "await (await desktop.window('KCalc')).focus();", ["line 1: desktop.window", "line 1: (...).focus"]],
		["a line break after a value gets a semicolon before the wrapped call", "const a = 1\ndesktop.windows().length", "const a = 1\n;(await desktop.windows()).length", ["line 2: desktop.windows"]],
		["an if head is not joined to the call on the next line", "if (x)\ndesktop.windows().length", "if (x)\ndesktop.windows().length", []],
		["a function declaration of a helper is not a call", "function shot(o) { return o; }\nasync function fill(v) { return v; }", "function shot(o) { return o; }\nasync function fill(v) { return v; }", []],
		["a focus that is only read, not a statement, is not changed", "const f = win.focus;", "const f = win.focus;", []],
		["a regex literal after an if head is not changed", "if (ok) /desktop.windows()/.test('x');", "if (ok) /desktop.windows()/.test('x');", []],
		["a sync arrow is refused, and the other fix stays", "const n = [1].map((x) => desktop.windows());\nconst w = desktop.windows();", "const n = [1].map((x) => desktop.windows());\nconst w = await desktop.windows();", ["line 2: desktop.windows"]],
		["a sync function body gets no await", "[1].forEach(() => sleep(100));", "[1].forEach(() => sleep(100));", []],
	];
	for (const [name, code, want, fixes] of cases) {
		test(name, () => {
			const out = autoAwait(code);
			assert.equal(out.code, want);
			assert.deepEqual(out.fixes, fixes);
			assert.equal(parses(out.code), true, "the result compiles");
		});
	}

	test("strings, comments, regex literals and template text are not changed", () => {
		const code = [
			"const s = \"desktop.windows()\"; const t = 'win.focus;'; // win.hotkey(1);",
			"/* desktop.windows() */ const r = /desktop.windows()/.test(s); const u = `win.hotkey(${1})`;",
		].join("\n");
		assert.deepEqual(autoAwait(code), { code, fixes: [] });
	});

	test("a call inside a template substitution is not changed", () => {
		const code = "const u = `${desktop.windows().length}`;";
		assert.deepEqual(autoAwait(code), { code, fixes: [] });
	});

	test("code that does not compile is returned unchanged", () => {
		const code = "const x = ;\ndesktop.windows()";
		assert.deepEqual(autoAwait(code), { code, fixes: [] });
	});

	test("the line count does not change", () => {
		const code = "const a = 1;\nconst wins = desktop.windows();\nwins.find((w) => w.title);\nif (a)\n  dlg.focus;\nawait sleep(5);";
		const out = autoAwait(code);
		assert.equal(out.code.split("\n").length, code.split("\n").length);
		assert.equal(out.fixes.length, 3);
	});

	test("a second pass over the result finds nothing", () => {
		const once = autoAwait("desktop.window('KCalc').focus(); dlg.focus;");
		assert.deepEqual(autoAwait(once.code), { code: once.code, fixes: [] });
	});

	test("the note lists at most six fixes, then the count", () => {
		const fixes = ["line 1: a", "line 2: b", "line 3: c", "line 4: d", "line 5: e", "line 6: f", "line 7: g", "line 8: h"];
		assert.equal(autoFixNote(fixes), "auto-fixed: added await (line 1: a, line 2: b, line 3: c, line 4: d, line 5: e, line 6: f, +2 more)");
		assert.equal(autoFixNote(["line 3: desktop.windows"]), "auto-fixed: added await (line 3: desktop.windows)");
	});
});

describe("execute() runs the fixed code and says what it added", () => {
	/** One desktop_script call through the fake REPL. The fake echoes the tail of the code it got. */
	async function fakeRun(code, windows = ["KCalc"]) {
		const dir = mkdtempSync(join(tmpdir(), "gc-ds-fix-"));
		const wrapper = join(dir, "fake-computer-use-linux");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		try {
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			return await tool.execute("fix", { code, windows }, undefined, undefined, {});
		} finally {
			control.reset("test finished");
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	}

	test("the run gets the fixed code, and the result has one auto-fixed line", async () => {
		const result = await fakeRun("const wins = desktop.windows(); return (await wins).length; // TAIL");
		assert.equal(result.isError, false, textOf(result));
		assert.equal(result.details.autoFixed, 1);
		assert.match(textOf(result), /^auto-fixed: added await \(line 1: desktop\.windows\)$/m);
		const tail = JSON.parse(textOf(result).match(/^value: (.*)$/m)[1]);
		assert.ok(tail.tail.endsWith("const wins = await desktop.windows(); return (await wins).length; // TAIL\n} finally { await desktop.__gcState.end(); }"), tail.tail);
	});

	test("code with nothing to fix gets no auto-fixed line", async () => {
		const result = await fakeRun("const wins = await desktop.windows(); return wins.length; // TAIL");
		assert.doesNotMatch(textOf(result), /auto-fixed/);
		assert.equal(result.details.autoFixed, 0);
	});
});

describe("recipe tips: one line when a run writes by hand a step that a helper does", () => {
	test("Ctrl+S, Control+s and hotkey(['Control','s']) get the saveAs tip, word for word", () => {
		assert.equal(SAVE_TIP, "tip: saveAs(win, '/path/file') does the whole save dialog (8 s); use it instead of own steps.");
		for (const code of ["await win.hotkey('Ctrl+S');", "await win.press('Control+s');", "await win.hotkey(['Control', 's']);"]) {
			assert.equal(recipeTip(code), SAVE_TIP, code);
		}
	});

	test("a Save File or Save dialog title, found by waitWindow or dialog, gets the saveAs tip", () => {
		assert.equal(recipeTip("const d = await waitWindow('Save File');"), SAVE_TIP);
		assert.equal(recipeTip("const d = await dialog(/save/i, { since: [] });"), SAVE_TIP);
		assert.equal(recipeTip("const d = await waitWindow('Kate');"), undefined, "a plain window name is no save");
	});

	test("saveAs in the code means no save tip, even with Ctrl+S elsewhere in it", () => {
		assert.equal(recipeTip("await saveAs(win, '/tmp/a.txt'); await win.hotkey('Ctrl+S');"), undefined);
		assert.equal(recipeTip("return await win.saveAs('/tmp/a.txt');"), undefined);
	});

	test("F2 in a script that names Dolphin or cul-test gets the rename tip; F2 alone does not", () => {
		assert.equal(RENAME_TIP, "tip: dolphinRename(win, 'old.txt', 'new.txt') renames one file and checks the new name; use it instead of F2 steps.");
		assert.equal(recipeTip("await win.press('F2');", ["cul-test"]), RENAME_TIP, "named by the windows list");
		assert.equal(recipeTip("const d = await waitWindow('Dolphin'); await d.press('F2');"), RENAME_TIP, "named in the code");
		assert.equal(recipeTip("await win.press('F2');", ["KCalc"]), undefined, "no Dolphin, no cul-test");
		assert.equal(recipeTip("await dolphinRename(win, 'a', 'b'); await win.press('F2');", ["cul-test"]), undefined);
	});

	test("Ctrl+Shift+N gets the new folder tip unless dolphinNewFolder is used", () => {
		assert.equal(recipeTip("await win.hotkey('Ctrl+Shift+N');"), NEW_FOLDER_TIP);
		assert.equal(recipeTip("await win.hotkey(['Control', 'Shift', 'N']);"), NEW_FOLDER_TIP);
		assert.equal(recipeTip("await dolphinNewFolder(win, 'x'); await win.hotkey('Ctrl+Shift+N');"), undefined);
	});

	test("Ctrl+W gets the close tip: it closes a tab, not always the window", () => {
		assert.equal(CLOSE_TIP, "tip: Ctrl+W closes a tab or document, not always the window; check that the window_id is gone from desktop.windows(), and use Ctrl+Q to quit an app you started.");
		assert.equal(recipeTip("await win.hotkey('Ctrl+W');"), CLOSE_TIP);
		assert.equal(recipeTip("await win.press('Control+w');"), CLOSE_TIP);
	});

	test("one line per run: the first pattern in the order save, rename, new folder, close wins", () => {
		assert.equal(recipeTip("await win.hotkey('Ctrl+W'); await win.hotkey('Ctrl+S');"), SAVE_TIP);
		assert.equal(recipeTip("await win.hotkey('Ctrl+Shift+N'); await win.hotkey('Ctrl+W'); await d.press('F2');", ["cul-test"]), RENAME_TIP);
	});

	test("code with no pattern gets no tip; Ctrl+Shift+S and Ctrl+Sx are not Ctrl+S", () => {
		assert.equal(recipeTip("const wins = await desktop.windows(); return wins.length;"), undefined);
		assert.equal(recipeTip("await win.hotkey('Ctrl+Shift+S');"), undefined, "save as is not Ctrl+S");
		assert.equal(recipeTip("await win.hotkey('Ctrl+Sx');"), undefined);
	});

	test("the result text ends with the tip line; the prelude (which contains Ctrl+S) is not scanned", async () => {
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		const dir = mkdtempSync(join(tmpdir(), "gc-ds-tip-"));
		const wrapper = join(dir, "fake-computer-use-linux");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		try {
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			const withSave = await tool.execute("tip", { code: "await win.hotkey('Ctrl+S'); return 1; // TAIL", windows: ["Kate"] }, undefined, undefined, {});
			assert.equal(textOf(withSave).split("\n").at(-1), SAVE_TIP);
			const plain = await tool.execute("tip2", { code: "return 1; // TAIL", windows: ["Kate"] }, undefined, undefined, {});
			assert.doesNotMatch(textOf(plain), /tip:/, "the prelude's own Ctrl+S is not a tip");
		} finally {
			control.reset("test finished");
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	});
});

describe("the images a run sends: the send list, at most three", () => {
	/** One desktop_script call through the fake REPL, with the given log lines (see fake-mcp.mjs LOGS). */
	async function loggedRun(logs, { fail = false } = {}) {
		const dir = mkdtempSync(join(tmpdir(), "gc-ds-sent-"));
		const wrapper = join(dir, "fake-computer-use-linux");
		writeFileSync(wrapper, `#!/bin/sh\nexec "${process.execPath}" "${FAKE_SERVER}" "$@"\n`);
		chmodSync(wrapper, 0o755);
		const saved = process.env.COMPUTER_USE_LINUX_BIN;
		process.env.COMPUTER_USE_LINUX_BIN = wrapper;
		const pi = fakePi();
		const control = registerDesktopScript(pi, StubType, {});
		try {
			const tool = pi.tools.find((t) => t.name === "desktop_script");
			const code = `LOGS:${JSON.stringify(logs)}${fail ? " FAIL" : ""}`;
			return await tool.execute("sent", { code, windows: ["KCalc"] }, undefined, undefined, {});
		} finally {
			control.reset("test finished");
			if (saved === undefined) delete process.env.COMPUTER_USE_LINUX_BIN;
			else process.env.COMPUTER_USE_LINUX_BIN = saved;
		}
	}
	const jpgs = ["a", "b", "c", "d"].map((name) => {
		const file = join(SHOTS, `${name}.jpg`);
		writeFileSync(file, `JPG-${name}`);
		return file;
	});
	const imageData = (result) => result.content.filter((b) => b.type === "image").map((b) => Buffer.from(b.data, "base64").toString());

	test("the send markers leave the logs, and the last three files go back", async () => {
		const result = await loggedRun([`__gcSend:${jpgs[0]}`, "plain line", `__gcSend:${jpgs[1]}`, `__gcSend:${jpgs[2]}`, `__gcSend:${jpgs[3]}`]);
		assert.equal(result.isError, false, textOf(result));
		assert.match(textOf(result), /logs:\nplain line$/m);
		assert.doesNotMatch(textOf(result), /__gcSend/);
		assert.deepEqual(imageData(result), ["JPG-b", "JPG-c", "JPG-d"]);
		assert.match(textOf(result), /^not sent: 1 earlier image\(s\) \(at most 3 per run\)$/m);
		assert.equal(result.details.shown, 3);
	});

	test("a file sent twice is sent once, at its last place", async () => {
		const result = await loggedRun([`__gcSend:${jpgs[0]}`, `__gcSend:${jpgs[1]}`, `__gcSend:${jpgs[0]}`]);
		assert.deepEqual(imageData(result), ["JPG-b", "JPG-a"]);
	});

	test("a failed run still sends its images", async () => {
		const result = await loggedRun([`__gcSend:${jpgs[3]}`], { fail: true });
		assert.equal(result.isError, true);
		assert.match(textOf(result), /^ERROR: boom/m);
		assert.deepEqual(imageData(result), ["JPG-d"]);
	});

	test("lastShown keeps the last occurrence of each file, and counts the ones it drops", () => {
		assert.deepEqual(lastShown(["a", "b", "a", "c", "d"]), { files: ["a", "c", "d"], dropped: 1 });
		assert.deepEqual(lastShown(["x"]), { files: ["x"], dropped: 0 });
		assert.deepEqual(lastShown([]), { files: [], dropped: 0 });
	});
});

describe("tool_call: a read or present of a shot file is blocked", () => {
	const shot = join(SHOTS, "kc.jpg");

	test("read and present of a file in the shots folder get the reason", () => {
		assert.equal(shotReadBlock("read", { path: shot }, SHOTS), SHOT_READ_REASON);
		assert.equal(shotReadBlock("present", { uri: shot }, SHOTS), SHOT_READ_REASON);
		assert.equal(shotReadBlock("present", { uri: `file://${shot}` }, SHOTS), SHOT_READ_REASON, "a file: URI");
		assert.match(SHOT_READ_REASON, /^the image is already in the desktop_script result; use shot\(\) or win\.screenshot\(\) inside the script$/);
	});

	test("the key press's picture and kde-agent shot's are read by the model: they are in no result", () => {
		assert.equal(shotReadBlock("read", { path: join(SHOTS, "press-1797151230109.jpg") }, SHOTS), undefined);
		assert.equal(shotReadBlock("read", { path: join(SHOTS, "shot-1797151230110.jpg") }, SHOTS), undefined);
		assert.equal(shotReadBlock("read", { path: join(SHOTS, "shot-7.png") }, SHOTS), undefined);
		assert.equal(shotReadBlock("read", { path: join(SHOTS, "press-x.jpg") }, SHOTS), SHOT_READ_REASON, "only the names screen.py writes");
		assert.equal(shotReadBlock("read", { path: join(SHOTS, "kc.jpg") }, SHOTS), SHOT_READ_REASON, "a run's own file is still blocked");
		assert.match("press-12.jpg", SCREEN_PICTURE);
		assert.doesNotMatch("press-12.jpg.bak", SCREEN_PICTURE);
	});

	test("other files, other tools, a sibling folder with the same prefix, and a path out are not blocked", () => {
		assert.equal(shotReadBlock("read", { path: join(STATE_DIR, "notes.txt") }, SHOTS), undefined);
		assert.equal(shotReadBlock("read", { path: `${SHOTS}-other/x.jpg` }, SHOTS), undefined, "a sibling folder is not inside");
		assert.equal(shotReadBlock("read", { path: `${SHOTS}/../x.jpg` }, SHOTS), undefined, "a path that climbs out is not inside");
		assert.equal(shotReadBlock("bash", { command: `cat ${shot}` }, SHOTS), undefined, "other tools are not this hook's business");
		assert.equal(shotReadBlock("read", {}, SHOTS), undefined);
		assert.equal(shotReadBlock("read", undefined, SHOTS), undefined);
	});

	test("the extension registers the hook, and it returns the block for a shot file", async () => {
		const pi = fakePi();
		registerDesktopScript(pi, StubType, {});
		const handler = pi.handlers.get("tool_call")[0];
		assert.deepEqual(await handler({ toolName: "read", input: { path: shot } }, {}), { block: true, reason: SHOT_READ_REASON });
		assert.equal(await handler({ toolName: "read", input: { path: join(STATE_DIR, "other.txt") } }, {}), undefined);
	});
});
