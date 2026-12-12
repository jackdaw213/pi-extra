// Tests of the status pill (pill.ts): message shaping, click parsing, the controller's mapping
// from Pi's events to pill messages, and the clicks' effects. No overlay is started: the bridge
// child is a fake, except in the last test, which runs the real bridge on its own sockets.
import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, existsSync, chmodSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

register("./hooks.mjs", import.meta.url);
// The Pause button writes the takeover flag file: keep it out of the live /tmp/game-control.
const PAUSE_DIR = mkdtempSync(join(tmpdir(), "gc-pill-pause-"));
process.env.GAME_CONTROL_STATE_DIR = PAUSE_DIR;
const pill = await import("../pill.ts");
const { PillClient, clipText, parsePillEvent, registerPill, shapeMessage, toolLabel, bashLabel, failureStep, PILL_STEP_CHARS, PILL_TEXT_CHARS, LABEL_CHARS } = pill;
const desktop = await import("../desktop-script.ts");
const { Type } = await import("./typebox-stub.mjs");

const HERE = dirname(fileURLToPath(import.meta.url));
const BRIDGE = join(HERE, "..", "overlay", "pill_bridge.py");

function fakePi() {
	const handlers = new Map();
	return {
		handlers,
		on(name, fn) {
			handlers.set(name, [...(handlers.get(name) ?? []), fn]);
		},
		async emit(name, event, ctx = {}) {
			for (const fn of handlers.get(name) ?? []) await fn(event, ctx);
		},
	};
}

/** A stand-in for the bridge child: stdin records what the extension wrote, stdout is ours to fill. */
function fakeChild() {
	const child = new EventEmitter();
	child.stdin = new PassThrough();
	child.stdout = new PassThrough();
	child.written = [];
	child.ended = false;
	child.stdin.on("data", (chunk) => child.written.push(String(chunk)));
	child.stdin.on("finish", () => {
		child.ended = true;
	});
	child.kill = () => undefined;
	return child;
}

/** A PillClient-compatible spawn that records every child it starts. */
function recordingSpawn() {
	const children = [];
	const spawnFn = (command, args, options) => {
		const child = fakeChild();
		child.command = command;
		child.args = args;
		child.options = options;
		children.push(child);
		return child;
	};
	return { children, spawnFn };
}

function sentLines(children) {
	return children.flatMap((child) => child.written.join("").split("\n")).filter(Boolean).map((line) => JSON.parse(line));
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

function controllerFixture({ enabled = true, bridge = "/opt/gc/overlay/pill_bridge.py" } = {}) {
	const pi = fakePi();
	const { children, spawnFn } = recordingSpawn();
	const calls = { abort: 0, reset: [], pause: [] };
	const ctx = { abort: () => (calls.abort += 1) };
	const controller = registerPill(pi, {
		bridge,
		enabled,
		python: "python3",
		spawnFn,
		host: {
			resetDesktop: (reason) => calls.reset.push(reason),
			setPause: (paused) => calls.pause.push(paused),
		},
	});
	return { pi, children, calls, ctx, controller };
}

describe("message shaping", () => {
	test("clipText keeps the tail, counts code points, drops carriage returns and control characters", () => {
		assert.equal(clipText("abcdef", 3), "def");
		assert.equal(clipText("ab", 3), "ab");
		assert.equal(clipText("a\r\nb\u0007c", 10), "a\nbc");
		// Emoji are one character each, so the cut never splits one.
		assert.equal(clipText("x😀😀😀", 2), "😀😀");
	});

	test("a step is short, a delta is longer, seconds are in range, the source is the extension", () => {
		const long = "s".repeat(PILL_STEP_CHARS + 50);
		assert.equal(shapeMessage({ kind: "step", text: long }).text.length, PILL_STEP_CHARS);
		assert.equal(shapeMessage({ kind: "thinking", text: "t".repeat(PILL_TEXT_CHARS + 50) }).text.length, PILL_TEXT_CHARS);
		assert.equal(shapeMessage({ kind: "takeover", seconds: -4 }).seconds, 0);
		assert.equal(shapeMessage({ kind: "takeover", seconds: 4.4 }).seconds, 4);
		assert.equal(shapeMessage({ kind: "takeover", seconds: 1e9 }).seconds, 3600);
		assert.deepEqual(shapeMessage({ kind: "clear" }), { kind: "clear", source: "extension" });
	});

	test("clicks are parsed only when they name a known event", () => {
		assert.equal(parsePillEvent('{"event":"stop"}'), "stop");
		assert.equal(parsePillEvent('{"event":"pause"}'), "pause");
		assert.equal(parsePillEvent('{"event":"resume"}'), "resume");
		assert.equal(parsePillEvent('{"event":"ask","text":"hi"}'), null);
		assert.equal(parsePillEvent("not json"), null);
		assert.equal(parsePillEvent("[1]"), null);
		assert.equal(parsePillEvent('{"event":5}'), null);
	});

	test("a tool step is its action label (design section 2): the same table as agent/mapping.py", () => {
		assert.equal(toolLabel("bash", { command: "host-run dolphin /tmp" }), "Open Dolphin");
		assert.equal(toolLabel("bash", { command: "host-run kcalc" }), "Open KCalc");
		assert.equal(toolLabel("bash", { command: "host-run systemsettings" }), "Open System Settings");
		assert.equal(toolLabel("bash", { command: "/home/x/bin/host-run zen-browser" }), "Open Zen Browser");
		assert.equal(toolLabel("bash", { command: "host-run gimp" }), "Open gimp");
		assert.equal(toolLabel("bash", { command: 'yt-dlp "ytsearch5:nether portal" --dump-json' }), "Searching videos");
		assert.equal(toolLabel("bash", { command: "mv a.txt b.txt" }), "Rename file");
		assert.equal(toolLabel("bash", { command: "mkdir -p folder4" }), "Create folder");
		assert.equal(toolLabel("bash", { command: "ls -la\nrm -rf x" }), "Looking at files");
		assert.equal(toolLabel("bash", { command: "find ~ -name x" }), "Looking at files");
		assert.equal(toolLabel("bash", { command: "grep -r foo ." }), "Looking at files");
		assert.equal(toolLabel("bash", { command: "make build" }), "Running a command");
		assert.equal(toolLabel("bash", { command: "cd /tmp && mkdir folder4" }), "Create folder", "the first known segment of a chain");
		assert.equal(toolLabel("read", { path: "/home/a/notes.txt" }), "Reading notes.txt");
		assert.equal(toolLabel("edit", { path: "/home/a/config.json" }), "Editing config.json");
		assert.equal(toolLabel("write", { path: "/tmp/out.md" }), "Writing out.md");
		assert.equal(toolLabel("read", {}), "Reading a file");
		assert.equal(toolLabel("grep", { pattern: "x" }), "Searching files");
		assert.equal(toolLabel("find", { path: "/tmp" }), "Searching files");
		assert.equal(toolLabel("mcp__bladebro__act", { url: "https://www.youtube.com/results?q=x" }), "Opening youtube.com");
		assert.equal(toolLabel("mcp__bladebro__see", { url: "https://wiki.example.org/a" }), "Opening wiki.example.org");
		assert.equal(toolLabel("mcp__bladebro__see", {}), "Reading the page");
		assert.equal(toolLabel("mcp__bladebro__act", { action: "click", label: "Accept all" }), "Clicking Accept all");
		assert.equal(toolLabel("mcp__bladebro__act", { action: "type", label: "Search" }), "Using the browser");
		assert.equal(toolLabel("desktop_script", { label: "Create folder folder4", code: "..." }), "Create folder folder4");
		assert.equal(toolLabel("desktop_script", { windows: ["KCalc"], code: "..." }), "Using the desktop");
		assert.equal(toolLabel("web_fetch", undefined), "web_fetch");
		assert.ok(toolLabel("bash", { command: "host-run " + "x".repeat(900) }).length <= LABEL_CHARS);
		assert.equal(bashLabel("host-run dolphin"), "Open Dolphin");
	});

	test("a failed tool says which step failed; a successful one adds none", () => {
		assert.equal(failureStep("read", "Reading notes.txt", undefined), "Reading notes.txt failed");
		const err = { content: [{ type: "text", text: "ERROR: window not in allow-list: Zen\nhint: x" }] };
		assert.equal(failureStep("desktop_script", "Using the desktop", err), "Failed: ERROR: window not in allow-list: Zen");
	});
});

describe("the controller: Pi's events become pill messages", () => {
	test("a turn: clear, thinking, the deltas, a tool, and done", async () => {
		const { pi, children, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		await pi.emit("message_update", { assistantMessageEvent: { type: "thinking_delta", delta: "Looking" } });
		await pi.emit("message_update", { assistantMessageEvent: { type: "text_delta", delta: "Done." } });
		await pi.emit("message_update", { assistantMessageEvent: { type: "toolcall_delta", delta: "{}" } });
		await pi.emit("tool_execution_start", { toolName: "desktop_script", args: { windows: ["KCalc"] } });
		await pi.emit("tool_execution_end", { toolName: "desktop_script", isError: false });
		await pi.emit("agent_settled", { aborted: false }, ctx);
		const lines = sentLines(children);
		assert.deepEqual(lines.map((l) => l.kind + (l.state ? `:${l.state}` : "")), [
			"clear",
			"status:thinking",
			"thinking",
			"text",
			"status:acting",
			"step",
			"status:thinking",
			"status:done",
		]);
		assert.equal(lines[2].text, "Looking");
		assert.equal(lines[3].text, "Done.");
		assert.equal(lines[5].text, "Using the desktop", "the step is the action label; a successful end adds no line");
		assert.ok(lines.every((l) => l.source === "extension"));
		assert.equal(children.length, 1, "one bridge child for the whole turn");
		assert.equal(children[0].command, "python3");
		assert.deepEqual(children[0].args, ["/opt/gc/overlay/pill_bridge.py"]);
		controller.dispose();
	});

	test("an aborted turn ends stopped; a failed tool says so", async () => {
		const { pi, children, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		await pi.emit("tool_execution_end", { toolName: "bash", isError: true });
		await pi.emit("agent_settled", { aborted: true }, ctx);
		const lines = sentLines(children);
		assert.ok(lines.some((l) => l.kind === "step" && l.text === "bash failed"), "the failed tool is a step");
		assert.equal(lines.at(-1).state, "stopped");
		controller.dispose();
	});

	test("a failed tool names the step it started with (matched by its call id)", async () => {
		const { pi, children, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		await pi.emit("tool_execution_start", { toolName: "read", args: { path: "/a/notes.txt" }, toolCallId: "c1" });
		await pi.emit("tool_execution_start", { toolName: "bash", args: { command: "mkdir x" }, toolCallId: "c2" });
		await pi.emit("tool_execution_end", { toolName: "read", isError: true, toolCallId: "c1", result: { content: [] } });
		await pi.emit("tool_execution_end", { toolName: "bash", isError: false, toolCallId: "c2" });
		const steps = sentLines(children).filter((l) => l.kind === "step").map((l) => l.text);
		assert.deepEqual(steps, ["Reading notes.txt", "Create folder", "Reading notes.txt failed"]);
		controller.dispose();
	});

	test("the desktop_script log line reaches the pill through step()", async () => {
		const { children, controller } = controllerFixture();
		controller.step("desktop_script: KCalc: 6");
		assert.deepEqual(sentLines(children).at(-1), { kind: "step", text: "desktop_script: KCalc: 6", source: "extension" });
		controller.dispose();
	});

	test("a takeover countdown reaches the pill, and its end clears it", () => {
		const { children, controller } = controllerFixture();
		controller.takeover(5);
		controller.takeover(0);
		const lines = sentLines(children);
		assert.deepEqual(lines.map((l) => [l.kind, l.seconds]), [
			["takeover", 5],
			["takeover", 0],
		]);
		controller.dispose();
	});

	test("with the overlay off, or without the bridge file, nothing starts", async () => {
		for (const options of [{ enabled: false }, { bridge: null }]) {
			const { pi, children, ctx, controller } = controllerFixture(options);
			await pi.emit("agent_start", {}, ctx);
			await pi.emit("message_update", { assistantMessageEvent: { type: "text_delta", delta: "x" } });
			controller.step("x");
			assert.equal(children.length, 0, JSON.stringify(options));
			controller.dispose();
		}
	});
});

describe("the clicks", () => {
	test("Stop aborts the turn, restarts the desktop REPL and shows stopped", async () => {
		const { pi, children, calls, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		children[0].stdout.write('{"event":"stop"}\n');
		await tick();
		assert.equal(calls.abort, 1);
		assert.deepEqual(calls.reset, ["stopped from the status pill"]);
		assert.deepEqual(calls.pause, [false]);
		assert.equal(sentLines(children).at(-1).state, "stopped");
		controller.dispose();
	});

	test("Pause sets the operator pause and shows paused; a tool ending while paused keeps it paused", async () => {
		const { pi, children, calls, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		children[0].stdout.write('{"event":"pause"}\n');
		await tick();
		await pi.emit("tool_execution_end", { toolName: "desktop_script", isError: false });
		assert.deepEqual(calls.pause, [true]);
		assert.equal(calls.abort, 0);
		const states = sentLines(children).filter((l) => l.kind === "status").map((l) => l.state);
		assert.deepEqual(states, ["thinking", "paused"]);
		controller.dispose();
	});

	test("Resume clears the operator pause and shows thinking", async () => {
		const { pi, children, calls, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		children[0].stdout.write('{"event":"pause"}\n{"event":"resume"}\n');
		await tick();
		assert.deepEqual(calls.pause, [true, false]);
		assert.equal(sentLines(children).at(-1).state, "thinking");
		controller.dispose();
	});

	test("unknown events do nothing", async () => {
		const { children, calls, controller } = controllerFixture();
		children[0]?.stdout.write('{"event":"ask"}\n');
		controller.turnStarted();
		children[0].stdout.write('{"event":"ask"}\n');
		await tick();
		assert.deepEqual(calls, { abort: 0, reset: [], pause: [] });
		controller.dispose();
	});

	test("dispose closes the bridge's stdin, and nothing is sent afterwards", async () => {
		const { children, controller } = controllerFixture();
		controller.turnStarted();
		controller.dispose();
		await tick();
		assert.equal(children[0].ended, true);
		controller.thinking("late");
		assert.equal(children.length, 1);
	});
});

describe("PillClient", () => {
	test("a spawn that fails is reported once, and nothing else breaks", () => {
		const errors = [];
		const client = new PillClient({
			python: "python3",
			bridge: "/x/pill_bridge.py",
			onEvent: () => undefined,
			onError: (text) => errors.push(text),
			spawnFn: () => {
				throw new Error("no such file");
			},
		});
		client.send({ kind: "clear" });
		client.send({ kind: "clear" });
		assert.equal(errors.length, 1);
		assert.match(errors[0], /pill bridge did not start: no such file/);
	});

	test("the real bridge relays a click and exits when its stdin closes", async () => {
		const dir = mkdtempSync(join(tmpdir(), "gc-pill-js-"));
		chmodSync(dir, 0o700);
		const env = { ...process.env, GAME_CONTROL_PILL_DIR: dir, XDG_RUNTIME_DIR: dir };
		delete env.WAYLAND_DISPLAY;
		delete env.GAME_CONTROL_PILL_AUTOSTART;
		const child = spawn("python3", [BRIDGE], { env, stdio: ["pipe", "pipe", "ignore"] });
		const lines = [];
		let buffer = "";
		child.stdout.setEncoding("utf8");
		child.stdout.on("data", (chunk) => {
			buffer += chunk;
			let at = buffer.indexOf("\n");
			while (at >= 0) {
				lines.push(buffer.slice(0, at));
				buffer = buffer.slice(at + 1);
				at = buffer.indexOf("\n");
			}
		});
		const events = join(dir, "pill-events.sock");
		for (let i = 0; i < 100 && !existsSync(events); i += 1) await new Promise((resolve) => setTimeout(resolve, 20));
		assert.ok(existsSync(events), "the bridge binds pill-events.sock");
		// A click, sent the way the overlay sends it (a datagram to pill-events.sock).
		const send = spawnSync("python3", ["-c", "import socket,sys; s=socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.sendto(b'{\"event\": \"resume\"}', sys.argv[1])", events], { encoding: "utf8" });
		assert.equal(send.status, 0, send.stderr);
		for (let i = 0; i < 100 && lines.length === 0; i += 1) await new Promise((resolve) => setTimeout(resolve, 20));
		assert.deepEqual(lines.map(parsePillEvent), ["resume"]);
		const exited = new Promise((resolve) => child.on("exit", (code) => resolve(code)));
		child.stdin.end();
		assert.equal(await exited, 0);
	});
});

describe("operator pause (the Pause button) refuses desktop_script before any REPL starts", () => {
	test("paused: the run is refused; resumed: the pause is gone", async () => {
		const pi = fakePi();
		const tools = [];
		pi.registerTool = (tool) => tools.push(tool);
		const steps = [];
		const control = desktop.registerDesktopScript(pi, Type, { onStep: (text) => steps.push(text) });
		const tool = tools.find((t) => t.name === "desktop_script");
		desktop.setOperatorPause(true);
		try {
			assert.equal(desktop.isOperatorPaused(), true);
			const result = await tool.execute("paused", { code: "return 1", windows: ["KCalc"] }, undefined, undefined, {});
			assert.equal(result.isError, true);
			assert.equal(result.content[0].text, desktop.PAUSED_MESSAGE);
			assert.deepEqual(steps, [], "no step is reported for a refused run");
			assert.equal(existsSync(join(PAUSE_DIR, "pause")), true, "the flag file makes running scripts wait");
		} finally {
			desktop.setOperatorPause(false);
		}
		assert.equal(desktop.isOperatorPaused(), false);
		assert.equal(existsSync(join(PAUSE_DIR, "pause")), false);
		assert.doesNotThrow(() => control.reset("test"));
	});
});
