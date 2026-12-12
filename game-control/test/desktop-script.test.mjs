// desktop_script tests (node:test). Run from the game-control folder: npm test
// (or node --test test/desktop-script.test.mjs; Node 22 does not take a folder).
// Layers:
//   1. Extension: index.ts loads with a fake pi API and registers the tool.
//   2. Real REPL: read-only scripts through the computer-use-linux binary
//      (skipped when the binary is not installed).
//   3. Prelude: check, waitUntil and the terminal guard, run in a vm context
//      with a fake desktop (no desktop needed).
//   4. Client: serialization, restart, host backstop, abort, spawn failure,
//      against test/fake-mcp.mjs.
//   5. Formatting and reply parsing.
import { test, describe, after } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { existsSync } from "node:fs";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createContext, runInContext } from "node:vm";

// index.ts imports "typebox", which pi provides at runtime. Map it to a stub here.
register("./hooks.mjs", import.meta.url);
const { default: extension } = await import("../index.ts");
const { DesktopRepl, buildPrelude, clampTimeoutS, formatOutcome, parseReply, tidyError, DESCRIPTION } = await import("../desktop-script.ts");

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

// --- 1. Extension ----------------------------------------------------------

describe("extension wiring", () => {
	const pi = fakePi();
	extension(pi);
	const tool = pi.tools.find((t) => t.name === "desktop_script");

	test("registers desktop_script with code and timeout_s parameters", () => {
		assert.ok(tool, "desktop_script is registered");
		assert.deepEqual(tool.parameters.required, ["code"]);
		assert.equal(tool.parameters.properties.timeout_s.maximum, 600);
		assert.equal(tool.parameters.properties.timeout_s.minimum, 1);
	});

	test("description is short and teaches the check and return rules", () => {
		assert.ok(DESCRIPTION.length < 1200, `description is ${DESCRIPTION.length} chars`);
		assert.match(DESCRIPTION, /check\(cond, msg\)/);
		assert.match(DESCRIPTION, /return \{/);
		assert.match(DESCRIPTION, /off limits/);
	});

	test("session_shutdown handler is registered", () => {
		assert.equal(pi.handlers.get("session_shutdown")?.length, 1);
	});

	test("the launcher still points COMPUTER_USE_LINUX_BIN at the game-control launcher", () => {
		const bin = process.env.COMPUTER_USE_LINUX_BIN ?? "";
		assert.ok(bin === "" || bin.endsWith("computer-use-linux"), `COMPUTER_USE_LINUX_BIN=${bin}`);
	});
});

// --- 2. Real REPL ----------------------------------------------------------

const realBin = process.env.COMPUTER_USE_LINUX_BIN ?? "";
const realReady = realBin !== "" && existsSync(realBin);

describe("desktop_script on the real REPL", { skip: realReady ? false : "computer-use-linux launcher not installed" }, () => {
	const pi = fakePi();
	extension(pi);
	const tool = pi.tools.find((t) => t.name === "desktop_script");
	const run = (params) => tool.execute("test-call", params, undefined, undefined, {});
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

	test("(c) the terminal guard refuses desktop.window('Konsole')", async (t) => {
		const probe = await run({ code: 'return (await desktop.windows()).some((w) => /konsole/i.test(w.app_id || ""))' });
		if (!/value: true/.test(textOf(probe))) {
			t.skip("no Konsole window is open; the guard is covered by the prelude tests");
			return;
		}
		const result = await run({ code: "await desktop.window('Konsole')" });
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

	test("the prelude helpers exist in the REPL", async () => {
		const result = await run({ code: "return [typeof check, typeof waitUntil, typeof desktop.__gcGuard]" });
		assert.match(textOf(result), /"function","function","boolean"/);
	});

	test("GAME_CONTROL_ALLOW_TERMINAL=1 at load turns the guard off", async () => {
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
		const result = await openTool.execute("open-call", { code: "return desktop.__gcGuard === true" }, undefined, undefined, {});
		await open.shutdown();
		assert.match(textOf(result), /value: false/);
	});
});

// --- 3. Prelude (vm, fake desktop) ----------------------------------------

function fakeWindow(title, appId, wmClass = appId) {
	return {
		title,
		app_id: appId,
		wm_class: wmClass,
		window_id: title.length,
		focus: async () => `focused ${title}`,
		toJSON: () => ({ title, app_id: appId, wm_class: wmClass, window_id: title.length }),
	};
}

/** A stand-in for the REPL's `desktop` object: the methods the prelude wraps. */
function fakeDesktop(windows, state = { focusedIndex: 0 }) {
	const calls = { window: 0, app: 0, click: 0 };
	const find = (q) => windows.find((w) => w.title.toLowerCase().includes(String(q).toLowerCase()));
	const internalWindow = async (q) => {
		const w = find(q);
		if (!w) throw new Error(`No matching window found for ${JSON.stringify(q)}`);
		return w;
	};
	const desktop = {
		async window(q) {
			calls.window++;
			return internalWindow(q);
		},
		async app(q) {
			calls.app++;
			return internalWindow(q);
		},
		async windows() {
			return windows;
		},
		async focused() {
			return windows[state.focusedIndex] ?? null;
		},
		async click() {
			calls.click++;
			return "clicked";
		},
		async hotkey() {
			return "hotkey";
		},
	};
	return { desktop, calls, state };
}

function runtime(desktop, { guard = true, prelude = true } = {}) {
	const sandbox = createContext({
		desktop,
		sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
		setTimeout,
	});
	if (prelude) runInContext(buildPrelude(guard), sandbox);
	return (code) => runInContext(`(async () => { ${code} })()`, sandbox);
}

const KONSOLE = fakeWindow("pi : Konsole", "org.kde.konsole");
const ZEN = fakeWindow("Some article - Zen Browser", "zen");

describe("prelude: check and waitUntil", () => {
	test("check passes on true and throws msg on false", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop);
		assert.equal(await run("return check(true, 'x')"), true);
		await assert.rejects(run("check(false, 'nope')"), /nope/);
		await assert.rejects(run("check(0)"), /check failed/);
	});

	test("waitUntil returns the first truthy value", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop);
		assert.equal(await run("let n = 0; return waitUntil(async () => (++n >= 3 ? 'done' : false), { interval: 5 })"), "done");
	});

	test("waitUntil throws on timeout", async () => {
		const run = runtime(fakeDesktop([ZEN]).desktop);
		await assert.rejects(run("return waitUntil(() => false, { timeout: 30, interval: 5 })"), /waitUntil timed out after 30 ms/);
	});

	test("the prelude is one line, so user line numbers stay right", () => {
		assert.equal(buildPrelude(true).includes("\n"), false);
		assert.equal(buildPrelude(false).includes("\n"), false);
	});
});

describe("prelude: terminal guard", () => {
	test("desktop.window refuses a terminal and passes other windows", async () => {
		const run = runtime(fakeDesktop([ZEN, KONSOLE]).desktop);
		await assert.rejects(run("return desktop.window('Konsole')"), /terminal windows are off limits/);
		assert.equal(await run("return (await desktop.window('zen')).title"), ZEN.title);
	});

	test("desktop.app refuses a terminal too", async () => {
		const run = runtime(fakeDesktop([KONSOLE]).desktop);
		await assert.rejects(run("return desktop.app('konsole')"), /off limits/);
	});

	test("every common terminal class or app id is refused", async () => {
		for (const [appId, wmClass] of [
			["kitty", "kitty"],
			["Alacritty", "Alacritty"],
			["org.codeberg.dnkl.foot", "foot"],
			["org.wezfurlong.wezterm", "org.wezfurlong.wezterm"],
			["gnome-terminal-server", "gnome-terminal-server"],
			["xterm", "XTerm"],
		]) {
			const run = runtime(fakeDesktop([fakeWindow(`term ${appId}`, appId, wmClass)]).desktop);
			await assert.rejects(run(`return desktop.window('term')`), /off limits/, appId);
		}
	});

	test("windows() returns terminal handles whose actions throw, but metadata and JSON still work", async () => {
		const run = runtime(fakeDesktop([ZEN, KONSOLE]).desktop);
		await assert.rejects(run("const k = (await desktop.windows())[1]; return k.focus()"), /off limits/);
		assert.equal(await run("return (await desktop.windows())[1].title"), KONSOLE.title);
		assert.equal(await run("return JSON.parse(JSON.stringify((await desktop.windows())[1])).app_id"), "org.kde.konsole");
		assert.equal(await run("return (await desktop.windows())[0].focus()"), `focused ${ZEN.title}`);
	});

	test("top-level input is refused while a terminal has focus, allowed otherwise", async () => {
		const state = { focusedIndex: 1 };
		const fake = fakeDesktop([ZEN, KONSOLE], state);
		const run = runtime(fake.desktop);
		await assert.rejects(run("return desktop.click(10, 10)"), /off limits/);
		await assert.rejects(run("return desktop.hotkey(['Ctrl', 'L'])"), /off limits/);
		assert.equal(fake.calls.click, 0);
		state.focusedIndex = 0;
		assert.equal(await run("return desktop.click(10, 10)"), "clicked");
		assert.equal(fake.calls.click, 1);
	});

	test("the guard is installed once even when the prelude runs again", async () => {
		const fake = fakeDesktop([ZEN]);
		const run = runtime(fake.desktop);
		runInContext(buildPrelude(true), createContext({ desktop: fake.desktop, sleep: () => Promise.resolve() }));
		await run("return desktop.window('zen')");
		assert.equal(fake.calls.window, 1, "one underlying call, so the wrapper did not stack");
	});

	test("GAME_CONTROL_ALLOW_TERMINAL=1 builds a prelude without the guard", async () => {
		const run = runtime(fakeDesktop([KONSOLE]).desktop, { guard: false });
		assert.equal(await run("return (await desktop.window('Konsole')).title"), KONSOLE.title);
	});

	test("fails closed when the desktop API is missing", () => {
		const sandbox = createContext({ desktop: { window() {} } });
		assert.throws(() => runInContext(buildPrelude(true), sandbox), /terminal guard not installed/);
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

// --- 5. Reply parsing and formatting ---------------------------------------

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
		const prelude = buildPrelude(true);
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
