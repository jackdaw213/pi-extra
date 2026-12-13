// Tests of the status pill (pill.ts): message shaping, click parsing, the controller's mapping
// from Pi's events to pill messages, and the clicks' effects. No overlay is started: the bridge
// child is a fake, except in the last test, which runs the real bridge on its own sockets.
import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, existsSync, chmodSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

register("./hooks.mjs", import.meta.url);
// The Pause button writes the takeover flag file: keep it out of the live /tmp/kde-agent.
const PAUSE_DIR = mkdtempSync(join(tmpdir(), "gc-pill-pause-"));
process.env.KDE_AGENT_STATE_DIR = PAUSE_DIR;
const pill = await import("../pill.ts");
const { PillClient, clipText, parsePillEvent, registerPill, shapeMessage, toolLabel, bashLabel, failureStep, isChildSession, PILL_OWNER_KEY, PILL_STEP_CHARS, PILL_TEXT_CHARS, LABEL_CHARS, REMARK_CHARS, remarkText, remarkFromMessage } = pill;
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

/** No session owns the pill in this process: a test starts from a free slot. */
function freePillSlot() {
	delete globalThis[PILL_OWNER_KEY];
}

/** A session context: its header names the session and, for a subagent, its parent. */
function sessionCtx(id, parentSession) {
	return { abort: () => undefined, sessionManager: { getHeader: () => ({ session: id, parentSession }) } };
}

function controllerFixture({ enabled = true, bridge = "/opt/gc/overlay/pill_bridge.py" } = {}) {
	freePillSlot();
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

	test("a bash step says what the command does and on what (the same rules as agent/mapping.py)", () => {
		assert.equal(toolLabel("bash", { command: "host-run dolphin /tmp" }), "Open Dolphin");
		assert.equal(toolLabel("bash", { command: "host-run kcalc" }), "Open KCalc");
		assert.equal(toolLabel("bash", { command: "host-run systemsettings" }), "Open System Settings");
		assert.equal(toolLabel("bash", { command: "/home/x/bin/host-run zen-browser" }), "Open Zen Browser");
		assert.equal(toolLabel("bash", { command: "host-run gimp" }), "Open gimp");
		assert.equal(toolLabel("bash", { command: 'yt-dlp "ytsearch5:nether portal" --dump-json' }), "Searching videos");
		assert.equal(toolLabel("bash", { command: "mv a.txt b.txt" }), "Renaming a.txt to b.txt");
		assert.equal(toolLabel("bash", { command: "mkdir -p folder4" }), "Creating folder folder4");
		assert.equal(toolLabel("bash", { command: "ls -la\nrm -rf x" }), "Listing files in this folder");
		assert.equal(toolLabel("bash", { command: "find ~ -name x" }), "Finding files in ~");
		assert.equal(toolLabel("bash", { command: "grep -r foo ." }), 'Searching for "foo" in files');
		assert.equal(toolLabel("bash", { command: "make build" }), "Running make build");
		assert.equal(toolLabel("bash", { command: "cd /tmp && mkdir folder4" }), "Creating folder folder4", "the first meaningful segment of a chain");
		assert.equal(toolLabel("bash", { command: "cd /x" }), "Running a command", "nothing meaningful is left");
		assert.equal(toolLabel("bash", {}), "Running a command", "no command: the generic bash step");
		assert.equal(bashLabel("host-run dolphin"), "Open Dolphin");
		assert.ok(toolLabel("bash", { command: "host-run " + "x".repeat(900) }).length <= LABEL_CHARS);
	});

	test("bash skips cd, echo, environment assignments, sudo, timeout and redirections", () => {
		assert.equal(bashLabel("echo start; cat notes.txt"), "Reading notes.txt");
		assert.equal(bashLabel("FOO=1 BAR=2 make test"), "Running make test");
		assert.equal(bashLabel("sudo -u root systemctl restart x"), "Checking services");
		assert.equal(bashLabel("timeout -s KILL 10s make build"), "Running make build");
		assert.equal(bashLabel("timeout 5 sleep 5"), "Waiting");
		assert.equal(bashLabel("ls 2>&1 | grep x"), "Listing files in this folder");
		assert.equal(bashLabel("ls > out.txt"), "Listing files in this folder");
		assert.equal(bashLabel("git -C /x/y log --oneline"), "Reading git history");
	});

	test("bash labels read the table: files, folders, search, git, tests, packages, network, processes", () => {
		assert.equal(bashLabel("cat -n /x/y/z.md | head -20"), "Reading z.md (y/)");
		assert.equal(bashLabel("head -n 5 notes/a.md"), "Reading a.md (notes/)");
		assert.equal(bashLabel("grep -rn 'needle here' src/"), 'Searching for "needle here" in src/');
		assert.equal(bashLabel("rg needle"), 'Searching for "needle" in files');
		assert.equal(bashLabel("fd -e py . src/"), "Finding files in src/");
		assert.equal(bashLabel("mv /x/a.txt /y/b.txt"), "Renaming a.txt (x/) to b.txt (y/)");
		assert.equal(bashLabel("mv a b c dir/"), "Moving files to dir/");
		assert.equal(bashLabel("cp -r src/ backup/"), "Copying src/ to backup/");
		assert.equal(bashLabel("rm x"), "Deleting x");
		assert.equal(bashLabel("rm -rf a b c"), "Deleting 3 items");
		assert.equal(bashLabel("touch notes/new.md"), "Creating file new.md (notes/)");
		assert.equal(bashLabel("git status"), "Checking git status");
		assert.equal(bashLabel("git diff HEAD~1"), "Comparing changes");
		assert.equal(bashLabel("git add -A"), "Staging changes");
		assert.equal(bashLabel("git commit -m msg"), "Committing changes");
		assert.equal(bashLabel("git worktree add ../x"), "Managing git worktrees");
		assert.equal(bashLabel("git merge gc-island2"), "Merging branches");
		assert.equal(bashLabel("git checkout main"), "Running git checkout");
		assert.equal(bashLabel("npm test"), "Running the tests");
		assert.equal(bashLabel("pytest -q"), "Running the tests");
		assert.equal(bashLabel("node --test test/pill.test.mjs"), "Running the tests");
		assert.equal(bashLabel("python3 -m unittest discover -s overlay"), "Running the tests");
		assert.equal(bashLabel("npm install"), "Installing packages");
		assert.equal(bashLabel("python3 agent/fake_pi.py --x"), "Running fake_pi.py");
		assert.equal(bashLabel("node -e 'console.log(1)'"), "Running a script");
		assert.equal(bashLabel("curl -s https://www.example.com/a?b=c"), "Fetching example.com");
		assert.equal(bashLabel("wget http://files.example.org:8080/x.zip"), "Fetching files.example.org");
		assert.equal(bashLabel("ssh -p 2222 pi@box.local"), "Connecting to box.local");
		assert.equal(bashLabel("journalctl -b -p err"), "Reading system logs");
		assert.equal(bashLabel("pgrep -af overlay"), "Checking processes");
		assert.equal(bashLabel("du -sh ~/Pictures"), "Checking disk space");
		assert.equal(bashLabel("sleep 5"), "Waiting");
	});

	test("file tools name the file, its folder in brackets, and images as images", () => {
		assert.equal(toolLabel("read", { path: "/home/a/notes.txt" }), "Reading notes.txt (a/)");
		assert.equal(toolLabel("read", { path: "shots/photo.png" }), "Looking at image photo.png (shots/)");
		assert.equal(toolLabel("edit", { path: "shots/photo.JPEG" }), "Looking at image photo.JPEG (shots/)");
		assert.equal(toolLabel("write", { path: "/tmp/out.md" }), "Writing out.md (tmp/)");
		assert.equal(toolLabel("edit", { path: "pill.ts" }), "Editing pill.ts", "no parent for a bare name");
		assert.equal(toolLabel("read", { path: "/" }), "Reading /");
		assert.equal(toolLabel("read", {}), "Reading a file");
		assert.equal(toolLabel("edit", { path: "." }), "Editing a file", "a path that names nothing");
		assert.equal(toolLabel("write", {}), "Writing a file");
	});

	test("the search and list tools: pattern clipped, path base, files as the default", () => {
		assert.equal(toolLabel("grep", { pattern: "a very long pattern that goes past the limit", path: "src/" }), 'Searching for "a very long pattern that" in src/');
		assert.equal(toolLabel("grep", { pattern: "x" }), 'Searching for "x" in files');
		assert.equal(toolLabel("grep", { pattern: "x", path: "/home/a/kde-agent/overlay/scene.py" }), 'Searching for "x" in scene.py (overlay/)');
		assert.equal(toolLabel("grep", { path: "src/" }), "Searching files", "no pattern");
		assert.equal(toolLabel("find", { pattern: "*.ts", path: "dir/" }), 'Finding files "*.ts" in dir/');
		assert.equal(toolLabel("find", { pattern: "*.ts" }), 'Finding files "*.ts" in this folder');
		assert.equal(toolLabel("find", { path: "/tmp/x" }), "Finding files in x (tmp/)");
		assert.equal(toolLabel("ls", { path: "dir/" }), "Listing dir/");
		assert.equal(toolLabel("ls", {}), "Listing files");
	});

	test("the other tools: helpers, workflows, the browser, web reads, desktop_script", () => {
		assert.equal(toolLabel("desktop_script", { label: "Create folder folder4", code: "..." }), "Create folder folder4");
		assert.equal(toolLabel("desktop_script", { windows: ["KCalc"], code: "..." }), "Working in KCalc");
		assert.equal(toolLabel("desktop_script", { label: "   ", windows: ["Zen"] }), "Working in Zen", "a blank label is no label");
		assert.equal(toolLabel("desktop_script", {}), "Using the desktop");
		assert.equal(toolLabel("Agent", { description: "Check the logs", prompt: "x" }), "Starting helper: Check the logs");
		assert.equal(toolLabel("get_subagent_result", { agent_id: "explore-2" }), "Waiting for helper explore-2");
		assert.equal(toolLabel("steer_subagent", { agent_id: "x", message: "y" }), "Steering a helper");
		assert.equal(toolLabel("list_subagents", {}), "Checking helpers");
		assert.equal(toolLabel("SubagentWorkflow", {}), "Running a workflow");
		assert.equal(toolLabel("mcp__pi__codemode", {}), "Running a tool script", "the MCP server prefix goes");
		assert.equal(toolLabel("mcp__pi__todo", {}), "Updating the task list");
		assert.equal(toolLabel("ask_user_question", {}), "Asking you a question");
		assert.equal(toolLabel("web_search", { query: "nether portal guide" }), "Searching the web: nether portal guide");
		assert.equal(toolLabel("web_search", { queries: ["one", "two"] }), "Searching the web: one");
		assert.equal(toolLabel("fetch_content", { url: "https://www.reddit.com/r/minecraft" }), "Reading reddit.com");
		assert.equal(toolLabel("fetch_content", { urls: ["https://example.com/a"] }), "Reading example.com");
		assert.equal(toolLabel("web_extract", {}), "Reading a page");
		assert.equal(toolLabel("mcp__bladebro__act", { url: "https://www.youtube.com/results?q=x" }), "Opening youtube.com");
		assert.equal(toolLabel("mcp__bladebro__see", { url: "https://wiki.example.org/a" }), "Opening wiki.example.org");
		assert.equal(toolLabel("mcp__bladebro__see", {}), "Reading the page");
		assert.equal(toolLabel("mcp__bladebro__act", { action: "click", label: "Accept all" }), "Clicking Accept all");
		assert.equal(toolLabel("mcp__bladebro__act", { action: "type", label: "Search" }), "Using the browser");
	});

	test("an unknown tool name reads as words: the first letter up, the rest as they are", () => {
		assert.equal(toolLabel("get_subagent_result", undefined), "Waiting for a helper");
		assert.equal(toolLabel("web_fetch", undefined), "Web fetch");
		assert.equal(toolLabel("mcp__other__do_thing", {}), "Do thing");
		assert.equal(toolLabel("SomeCamelTool", {}), "Some camel tool");
		assert.equal(toolLabel("", {}), "Using a tool");
	});

	test("a label is at most LABEL_CHARS characters, whatever the input", () => {
		const long = "x".repeat(500);
		for (const [name, args] of [
			["bash", { command: `make ${long}` }],
			["bash", { command: `mv ${long}.txt ${long}.txt` }],
			["bash", { command: `grep "${long}" ${long}/${long}.txt` }],
			["read", { path: `${long}/${long}.png` }],
			["web_search", { query: long }],
			["desktop_script", { label: long }],
			["Agent", { description: long }],
		]) {
			assert.ok(toolLabel(name, args).length <= LABEL_CHARS, `${name}: ${toolLabel(name, args).length}`);
		}
	});

	test("the kde-agent calls in bash read as the terminal pill's steps", () => {
		assert.equal(bashLabel('kde-agent search "building a nether portal" -n 5 --show'), "Searching videos: building a nether portal");
		assert.equal(bashLabel("kde-agent pip corner tl"), "Moving picture-in-picture");
		assert.equal(bashLabel("kde-agent cards --clear"), "Showing cards");
		assert.equal(bashLabel("ls -la; kde-agent cards --clear"), "Showing cards", "a kde-agent line decides, as in agent/mapping.py");
		assert.equal(bashLabel("kde-agent constructor"), "Running kde-agent constructor", "an unknown kde-agent word is no step: the generic rule");
	});

	test("the shared cases (test/tool-labels.json) give the same labels as agent/mapping.py", () => {
		const rows = JSON.parse(readFileSync(join(HERE, "tool-labels.json"), "utf8"));
		assert.ok(rows.length > 100);
		for (const row of rows) {
			assert.equal(toolLabel(row.tool, row.args), row.label, `${row.tool} ${JSON.stringify(row.args)}`);
		}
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
		assert.equal(lines[5].text, "Working in KCalc", "the step is the action label; a successful end adds no line");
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
		assert.ok(lines.some((l) => l.kind === "step" && l.text === "Running a command failed"), "the failed tool is a step");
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
		assert.deepEqual(steps, ["Reading notes.txt (a/)", "Creating folder x", "Reading notes.txt (a/) failed"]);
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
		const env = { ...process.env, KDE_AGENT_PILL_DIR: dir, XDG_RUNTIME_DIR: dir };
		delete env.WAYLAND_DISPLAY;
		delete env.KDE_AGENT_PILL_AUTOSTART;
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

describe("one pill per process: a subagent's session never owns it", () => {
	const opts = (spawnFn, host) => ({
		bridge: "/opt/gc/overlay/pill_bridge.py",
		enabled: true,
		python: "python3",
		spawnFn,
		host,
	});
	const host = () => ({ resetDesktop: () => undefined, setPause: () => undefined });

	test("isChildSession reads the header's parent session and never throws", () => {
		assert.equal(isChildSession(sessionCtx("a")), false);
		assert.equal(isChildSession(sessionCtx("b", "a")), true);
		assert.equal(isChildSession({}), false);
		assert.equal(isChildSession(undefined), false);
		assert.equal(isChildSession({ sessionManager: { getHeader: () => { throw new Error("x"); } } }), false);
	});

	test("the first session owns the pill; a child session in the same process sends nothing and starts no bridge", async () => {
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const owner = fakePi();
		const child = fakePi();
		const ownerPill = registerPill(owner, opts(spawnFn, host()));
		const childPill = registerPill(child, opts(spawnFn, host()));
		// The child starts first in this test, to show the header decides, not the order.
		await child.emit("session_start", {}, sessionCtx("child", "owner"));
		await child.emit("agent_start", {}, sessionCtx("child", "owner"));
		await child.emit("tool_execution_start", { toolName: "read", args: { path: "/a/x.txt" } }, sessionCtx("child", "owner"));
		childPill.step("desktop_script: KCalc");
		assert.equal(children.length, 0, "a child session starts no bridge");
		await owner.emit("session_start", {}, sessionCtx("owner"));
		await owner.emit("agent_start", {}, sessionCtx("owner"));
		await owner.emit("tool_execution_start", { toolName: "bash", args: { command: "ls" } }, sessionCtx("owner"));
		assert.equal(children.length, 1, "only the owner starts the bridge");
		const texts = sentLines(children).filter((l) => l.kind === "step").map((l) => l.text);
		assert.deepEqual(texts, ["Listing files in this folder"], "the child's steps never reach the pill");
		ownerPill.dispose();
		childPill.dispose();
	});

	test("a child session that comes alone (no owner yet) does not take the slot", async () => {
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const child = fakePi();
		const childPill = registerPill(child, opts(spawnFn, host()));
		await child.emit("agent_start", {}, sessionCtx("child", "parent"));
		childPill.turnStarted();
		assert.equal(children.length, 0);
		assert.equal(globalThis[PILL_OWNER_KEY], undefined, "the slot stays free for the parent");
		childPill.dispose();
	});

	test("a child's shutdown does not release the owner's slot", async () => {
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const owner = fakePi();
		const child = fakePi();
		const ownerPill = registerPill(owner, opts(spawnFn, host()));
		const childPill = registerPill(child, opts(spawnFn, host()));
		await owner.emit("agent_start", {}, sessionCtx("owner"));
		childPill.dispose();
		ownerPill.thinking("still mine");
		assert.equal(sentLines(children).at(-1).text, "still mine");
		ownerPill.dispose();
	});

	test("when the owner shuts down, the next session in the process can claim the pill", async () => {
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const first = fakePi();
		const firstPill = registerPill(first, opts(spawnFn, host()));
		await first.emit("agent_start", {}, sessionCtx("first"));
		assert.equal(children.length, 1);
		firstPill.dispose();
		assert.equal(globalThis[PILL_OWNER_KEY], undefined, "the owner's shutdown frees the slot");
		firstPill.thinking("after shutdown");
		assert.equal(children.length, 1, "a released owner sends nothing");

		const next = fakePi();
		const nextPill = registerPill(next, opts(spawnFn, host()));
		await next.emit("session_start", {}, sessionCtx("next"));
		assert.equal(children.length, 1, "claiming starts no bridge: the first message does");
		await next.emit("agent_start", {}, sessionCtx("next"));
		assert.equal(children.length, 2, "the next session starts its own bridge");
		assert.equal(sentLines([children[1]]).at(0).kind, "clear");
		nextPill.dispose();
	});

	test("a second top-level session waits for the owner; clicks reach only the owner", async () => {
		freePillSlot();
		const calls = { abort: 0 };
		const { children, spawnFn } = recordingSpawn();
		const a = fakePi();
		const b = fakePi();
		const pillA = registerPill(a, opts(spawnFn, host()));
		const pillB = registerPill(b, opts(spawnFn, host()));
		await a.emit("agent_start", {}, { abort: () => (calls.abort += 1) });
		await b.emit("agent_start", {}, { abort: () => (calls.abort += 100) });
		assert.equal(children.length, 1, "b does not start a bridge while a owns the pill");
		children[0].stdout.write('{"event":"stop"}\n');
		await tick();
		assert.equal(calls.abort, 1, "the Stop aborts the owner's turn, not b's");
		pillA.dispose();
		pillB.dispose();
	});
});

describe("the pill is off by default in a terminal session (KDE_AGENT_PILL)", () => {
	test("with KDE_AGENT_PILL unset, a terminal session starts no bridge and does not take the pill over", async () => {
		const { pillEnabled } = await import("../index.ts");
		const enabled = pillEnabled({}, "/opt/gc/overlay/overlay-indicator");
		assert.equal(enabled, false);
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const pi = fakePi();
		const controller = registerPill(pi, {
			bridge: BRIDGE,
			enabled,
			python: "python3",
			spawnFn,
			host: { resetDesktop: () => undefined, setPause: () => undefined },
		});
		await pi.emit("session_start", {}, sessionCtx("terminal"));
		await pi.emit("agent_start", {}, sessionCtx("terminal"));
		await pi.emit("tool_execution_start", { toolName: "bash", args: { command: "ls" } }, sessionCtx("terminal"));
		await pi.emit("message_update", { assistantMessageEvent: { type: "text_delta", delta: "hi" } });
		controller.step("desktop_script: KCalc: 6");
		controller.takeover(3);
		assert.equal(children.length, 0, "no bridge: pill-events.sock is not taken over and nothing reaches the island");
		assert.equal(globalThis[PILL_OWNER_KEY], undefined, "the slot stays free for the KDE agent's daemon");
		controller.dispose();
	});

	test("with KDE_AGENT_PILL=on the terminal session drives the pill", async () => {
		const { pillEnabled } = await import("../index.ts");
		const enabled = pillEnabled({ KDE_AGENT_PILL: "on" }, "/opt/gc/overlay/overlay-indicator");
		assert.equal(enabled, true);
		freePillSlot();
		const { children, spawnFn } = recordingSpawn();
		const pi = fakePi();
		const controller = registerPill(pi, {
			bridge: BRIDGE,
			enabled,
			python: "python3",
			spawnFn,
			host: { resetDesktop: () => undefined, setPause: () => undefined },
		});
		await pi.emit("agent_start", {}, sessionCtx("terminal"));
		assert.equal(children.length, 1);
		assert.equal(sentLines(children).at(0).kind, "clear");
		controller.dispose();
	});
});

describe("the remark and the tool flag (the same rules as agent/mapping.py)", () => {
	test("the shared cases (test/remark-cases.json) give the same remarks as agent/mapping.py", () => {
		const rows = JSON.parse(readFileSync(join(HERE, "remark-cases.json"), "utf8"));
		assert.ok(rows.length > 8);
		for (const row of rows) {
			assert.equal(remarkText(row.text), row.remark, JSON.stringify(row.text).slice(0, 60));
		}
	});

	test("a remark is at most REMARK_CHARS characters, counted in code points", () => {
		assert.equal(REMARK_CHARS, 140);
		assert.equal(Array.from(remarkText("\u{1F642}".repeat(150))).length, 140);
		assert.equal(Array.from(remarkText("x".repeat(300))).length, 140);
		assert.ok(remarkText("word ".repeat(60)).endsWith("\u2026"));
	});

	test("a message gives a remark only when it has text and a tool call", () => {
		const tool = { type: "toolCall", id: "t", name: "bash", arguments: {} };
		assert.equal(remarkFromMessage({ role: "assistant", content: [{ type: "text", text: "The stream failed." }, tool] }), "The stream failed.");
		assert.equal(remarkFromMessage({ role: "assistant", content: [{ type: "text", text: "Four." }] }), "", "the final answer has no tool call");
		assert.equal(remarkFromMessage({ role: "assistant", content: [tool] }), "", "a tool call with no text");
		assert.equal(remarkFromMessage({ role: "user", content: [{ type: "text", text: "hi" }, tool] }), "");
		assert.equal(remarkFromMessage({ role: "assistant", content: [{ type: "thinking", thinking: "hmm" }, { type: "text", text: "Again." }, tool] }), "Again.", "thinking is not in it");
		assert.equal(remarkFromMessage(null), "");
		assert.equal(remarkFromMessage({ role: "assistant", content: "plain" }), "");
	});

	test("only a tool step is flagged; the flag survives the shaping, a plain step has none", () => {
		assert.deepEqual(shapeMessage({ kind: "step", text: "Open Dolphin", tool: true }), { kind: "step", text: "Open Dolphin", tool: true, source: "extension" });
		assert.deepEqual(shapeMessage({ kind: "step", text: "Open Dolphin" }), { kind: "step", text: "Open Dolphin", source: "extension" });
		assert.deepEqual(shapeMessage({ kind: "remark", text: "Again." }), { kind: "remark", text: "Again.", source: "extension" });
	});

	test("a turn sends the remark before the tool step, and the final answer sends none", async () => {
		const { pi, children, ctx, controller } = controllerFixture();
		await pi.emit("agent_start", {}, ctx);
		await pi.emit("message_end", { message: { role: "assistant", content: [{ type: "text", text: "The stream failed, I try again." }, { type: "toolCall", id: "c1", name: "bash", arguments: { command: "ls x" } }] } }, ctx);
		await pi.emit("tool_execution_start", { toolName: "bash", args: { command: "ls x" }, toolCallId: "c1" });
		await pi.emit("tool_execution_end", { toolName: "bash", isError: false, toolCallId: "c1" });
		await pi.emit("message_end", { message: { role: "assistant", content: [{ type: "text", text: "Second try worked." }] } }, ctx);
		await pi.emit("agent_settled", { aborted: false }, ctx);
		const lines = sentLines(children);
		const remarks = lines.filter((l) => l.kind === "remark");
		assert.deepEqual(remarks.map((l) => l.text), ["The stream failed, I try again."]);
		const step = lines.find((l) => l.kind === "step");
		assert.equal(step.text, "Listing files in x");
		assert.equal(step.tool, true, "the tool step is flagged");
		assert.ok(lines.indexOf(remarks[0]) < lines.indexOf(step), "the remark comes first");
		controller.dispose();
	});

	test("with the overlay off, a message end sends nothing", async () => {
		const { pi, children, ctx, controller } = controllerFixture({ enabled: false });
		await pi.emit("message_end", { message: { role: "assistant", content: [{ type: "text", text: "x" }, { type: "toolCall", id: "c" }] } }, ctx);
		assert.equal(children.length, 0);
		controller.dispose();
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
