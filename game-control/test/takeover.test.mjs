// Takeover pause, host and channel side (node:test). Run from game-control/ with npm test.
//   - the REPL channel (input/repl-channel.mjs): span, paused, query, the vm install
//   - the preload and the node wrapper, run with the worker's own --permission flags
//   - the idlewatch build (takeover-setup.ts): a fake runner, and a real build when the tools exist
//   - the watcher ensure: parsing, with a fake exec
//   - the launcher text (index.ts) for the node wrapper
// Nothing here touches the live state folder (/tmp/game-control): a temp folder stands in for it,
// and the one check on the real folder only reads it. No desktop input is sent.
import { test, describe, before, after } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, writeFileSync, readFileSync, rmSync, statSync, mkdirSync, chmodSync, utimesSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

register("./hooks.mjs", import.meta.url);
const { makeChannel, installChannel } = await import("../input/repl-channel.mjs");
const setup = await import("../takeover-setup.ts");
const { launcherScript, setupTakeover, takeoverWanted } = await import("../index.ts");

const HERE = dirname(fileURLToPath(import.meta.url));
const INPUT = join(HERE, "..", "input");
const PRELOAD = join(INPUT, "repl-channel-preload.mjs");
const IDLEWATCH_C = join(INPUT, "idlewatch.c");

let tmp;
before(() => {
	tmp = mkdtempSync(join(tmpdir(), "gc-takeover-test-"));
});
after(() => {
	rmSync(tmp, { recursive: true, force: true });
});

function has(command, args = ["--version"]) {
	const r = spawnSync(command, args, { encoding: "utf8" });
	return !r.error && r.status === 0;
}
const HAVE_BUILD_TOOLS = has("gcc") && has("pkg-config", ["--exists", "wayland-client"]) && has("wayland-scanner") && has("pkg-config", ["--exists", "wayland-protocols"]);

// --- 1. The channel ----------------------------------------------------------

describe("repl channel: span, paused, query", () => {
	test("span appends one journal line with the source 'repl'", () => {
		const dir = mkdtempSync(join(tmp, "chan-"));
		const ch = makeChannel({ stateDir: dir });
		assert.equal(ch.span(10.5, 11.25), true);
		assert.equal(ch.span(12, 12), true);
		const lines = readFileSync(join(dir, "takeover.journal"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
		assert.deepEqual(lines, [
			{ k: "span", b: 10.5, e: 11.25, by: "repl" },
			{ k: "span", b: 12, e: 12, by: "repl" },
		]);
		assert.equal(statSync(join(dir, "takeover.journal")).mode & 0o777, 0o600);
	});

	test("span fails soft when the folder is missing", () => {
		const ch = makeChannel({ stateDir: join(tmp, "no-such-folder") });
		assert.equal(ch.span(1, 2), false);
	});

	test("paused reads the manual flag file", () => {
		const dir = mkdtempSync(join(tmp, "pause-"));
		const ch = makeChannel({ stateDir: dir });
		assert.equal(ch.paused(), false);
		writeFileSync(join(dir, "pause"), "");
		assert.equal(ch.paused(), true);
	});

	test("query returns the watcher's reply", async () => {
		const dir = mkdtempSync(join(tmp, "query-"));
		const seen = [];
		const server = createServer((conn) => {
			let buf = "";
			conn.on("data", (d) => {
				buf += d;
				if (buf.includes("\n")) {
					seen.push(JSON.parse(buf));
					conn.end(JSON.stringify({ ok: true, state: "idle", last_user: 12.5, remaining: 2.5 }) + "\n");
				}
			});
		});
		await new Promise((resolve) => server.listen(join(dir, "takeover.sock"), resolve));
		try {
			const reply = await makeChannel({ stateDir: dir }).query({ op: "check", wait: true, manual: false });
			assert.deepEqual(reply, { ok: true, state: "idle", last_user: 12.5, remaining: 2.5 });
			assert.deepEqual(seen, [{ op: "check", wait: true, manual: false }]);
		} finally {
			server.close();
		}
	});

	test("query rejects with a plain reason when no watcher is listening", async () => {
		const dir = mkdtempSync(join(tmp, "absent-"));
		await assert.rejects(makeChannel({ stateDir: dir }).query({ op: "ping" }), /takeover watcher is not reachable \(ENOENT\)/);
	});

	test("query rejects a watcher that never answers", async () => {
		const dir = mkdtempSync(join(tmp, "silent-"));
		const server = createServer(() => {});
		await new Promise((resolve) => server.listen(join(dir, "takeover.sock"), resolve));
		try {
			await assert.rejects(makeChannel({ stateDir: dir }).query({ op: "ping" }), /did not answer in time/);
		} finally {
			server.close();
		}
	});

	test("query rejects a bad reply", async () => {
		const dir = mkdtempSync(join(tmp, "bad-"));
		const server = createServer((conn) => conn.end("not json\n"));
		await new Promise((resolve) => server.listen(join(dir, "takeover.sock"), resolve));
		try {
			await assert.rejects(makeChannel({ stateDir: dir }).query({ op: "ping" }), /bad reply/);
		} finally {
			server.close();
		}
	});

	test("installChannel adds __gcChannel to new vm contexts, once, non-enumerable and deletable", () => {
		const dir = mkdtempSync(join(tmp, "install-"));
		const fakeVm = { createContext: (sandbox) => sandbox };
		installChannel(fakeVm, { stateDir: dir });
		installChannel(fakeVm, { stateDir: dir }); // idempotent
		const ctx = fakeVm.createContext({ a: 1 });
		assert.equal(typeof ctx.__gcChannel.span, "function");
		assert.equal(Object.keys(ctx).includes("__gcChannel"), false, "not enumerable");
		assert.equal(delete ctx.__gcChannel, true);
		assert.equal(ctx.__gcChannel, undefined);
	});

	test("installChannel works on the real vm: user code sees the channel only before the prelude deletes it", async () => {
		const dir = mkdtempSync(join(tmp, "realvm-"));
		installChannel(vm, { stateDir: dir });
		const ctx = vm.createContext({});
		assert.equal(vm.runInContext("typeof __gcChannel", ctx), "object");
		assert.equal(vm.runInContext("delete globalThis.__gcChannel; typeof __gcChannel", ctx), "undefined");
	});
});

// --- 2. The preload and the node wrapper, with the worker's flags -------------

/** The argv the REPL worker's node is started with (Rust side), plus the wrapper's grants. */
function workerArgs(script) {
	return ["--permission", "--disallow-code-generation-from-strings", "--input-type=module", "-e", script];
}

describe("node wrapper and preload, under --permission", () => {
	const SCRIPT = `
		import vm from "node:vm";
		const ctx = vm.createContext({});
		const paused = vm.runInContext("typeof __gcChannel.paused", ctx);
		const probe = vm.runInContext("(() => { try { return typeof __gcChannel.query; } catch (e) { return 'err'; } })()", ctx);
		console.log(JSON.stringify({ channel: paused, query: probe }));
	`;

	test("the wrapper starts node with the channel and the worker's own flags", () => {
		const dir = mkdtempSync(join(tmp, "wrap-"));
		const wrapper = join(dir, "node-repl");
		writeFileSync(wrapper, setup.nodeReplScript({ node: process.execPath, preload: PRELOAD, stateDir: "/tmp/game-control" }));
		chmodSync(wrapper, 0o755);
		const r = spawnSync("/bin/sh", [wrapper, ...workerArgs(SCRIPT)], { encoding: "utf8", env: {} });
		assert.equal(r.status, 0, r.stderr);
		assert.deepEqual(JSON.parse(r.stdout.trim()), { channel: "function", query: "function" });
	});

	test("the wrapper's probe (node --permission -e '') works, as the launcher's Rust side runs it", () => {
		const dir = mkdtempSync(join(tmp, "probe-"));
		const wrapper = join(dir, "node-repl");
		writeFileSync(wrapper, setup.nodeReplScript({ node: process.execPath, preload: PRELOAD, stateDir: "/tmp/game-control" }));
		chmodSync(wrapper, 0o755);
		const r = spawnSync("/bin/sh", [wrapper, "--permission", "-e", ""], { encoding: "utf8", env: {} });
		assert.equal(r.status, 0, r.stderr);
	});

	test("without the preload file the wrapper runs node unchanged", () => {
		const dir = mkdtempSync(join(tmp, "plain-"));
		const wrapper = join(dir, "node-repl");
		writeFileSync(wrapper, setup.nodeReplScript({ node: process.execPath, preload: join(dir, "missing.mjs"), stateDir: dir }));
		chmodSync(wrapper, 0o755);
		const r = spawnSync("/bin/sh", [wrapper, "-e", "console.log('plain ' + (typeof globalThis.__gcChannel))"], { encoding: "utf8" });
		assert.equal(r.status, 0, r.stderr);
		assert.equal(r.stdout.trim(), "plain undefined");
	});

	test("a channel that cannot be loaded does not stop the worker (the preload is guarded)", () => {
		const dir = mkdtempSync(join(tmp, "broken-"));
		const broken = join(dir, "repl-channel.mjs");
		writeFileSync(broken, "export const nope = ;\n");
		const preload = join(dir, "repl-channel-preload.mjs");
		writeFileSync(preload, readFileSync(PRELOAD, "utf8"));
		const wrapper = join(dir, "node-repl");
		writeFileSync(wrapper, setup.nodeReplScript({ node: process.execPath, preload, stateDir: dir }));
		chmodSync(wrapper, 0o755);
		const r = spawnSync("/bin/sh", [wrapper, "--permission", "-e", "console.log('still running')"], { encoding: "utf8" });
		assert.equal(r.status, 0, r.stderr);
		assert.equal(r.stdout.trim(), "still running");
	});

	test("the wrapper quotes its paths for sh", () => {
		const text = setup.nodeReplScript({ node: "/opt/node's/bin/node", preload: "/x/it's/pre.mjs", stateDir: "/tmp/game-control" });
		assert.match(text, /'\/opt\/node'\\''s\/bin\/node'/);
		assert.match(text, /--allow-fs-write='\/tmp\/game-control\/\*'/);
	});
});

// --- 3. The idlewatch build ----------------------------------------------------

describe("idlewatch build (takeover-setup.ts)", () => {
	function fakeRunner(script) {
		const calls = [];
		const run = (command, args) => {
			calls.push([command, args]);
			return script(command, args, calls.length);
		};
		return { run, calls };
	}

	test("a missing source is reported", () => {
		const r = setup.buildIdlewatch({ source: join(tmp, "nope.c"), binary: join(tmp, "b1"), buildDir: join(tmp, "bd1") });
		assert.equal(r.ok, false);
		assert.match(r.error, /source not found/);
	});

	test("an up-to-date binary is kept, with no build run", () => {
		const dir = mkdtempSync(join(tmp, "fresh-"));
		const source = join(dir, "idlewatch.c");
		const binary = join(dir, "idlewatch");
		writeFileSync(source, "/* src */");
		writeFileSync(binary, "bin");
		utimesSync(source, 1000, 1000);
		utimesSync(binary, 2000, 2000);
		const { run, calls } = fakeRunner(() => {
			throw new Error("must not run");
		});
		const r = setup.buildIdlewatch({ source, binary, buildDir: join(dir, "bd"), run });
		assert.deepEqual(r, { ok: true, path: binary, built: false });
		assert.equal(calls.length, 0);
	});

	test("a stale binary is rebuilt: scanner twice, then gcc to a temp name, then renamed", () => {
		const dir = mkdtempSync(join(tmp, "stale-"));
		const source = join(dir, "idlewatch.c");
		const binary = join(dir, "bin", "idlewatch");
		mkdirSync(join(dir, "bin"));
		writeFileSync(source, "/* src */");
		writeFileSync(binary, "old");
		utimesSync(binary, 1000, 1000);
		const xmlRoot = join(dir, "proto");
		mkdirSync(join(xmlRoot, "staging", "ext-idle-notify"), { recursive: true });
		writeFileSync(join(xmlRoot, "staging", "ext-idle-notify", "ext-idle-notify-v1.xml"), "<protocol/>");
		const { run, calls } = fakeRunner((command, args) => {
			if (command === "pkg-config" && args[0].startsWith("--variable")) return { status: 0, stdout: `${xmlRoot}\n`, stderr: "" };
			if (command === "pkg-config" && args[0] === "--cflags") return { status: 0, stdout: "-I/usr/include/wayland\n-lwayland-client\n", stderr: "" };
			if (command === "wayland-scanner") {
				writeFileSync(args[2], "generated");
				return { status: 0, stdout: "", stderr: "" };
			}
			if (command === "gcc") {
				const out = args[args.indexOf("-o") + 1];
				writeFileSync(out, "new");
				return { status: 0, stdout: "", stderr: "" };
			}
			throw new Error(`unexpected ${command}`);
		});
		const r = setup.buildIdlewatch({ source, binary, buildDir: join(dir, "gen"), run });
		assert.equal(r.ok, true, r.error);
		assert.equal(r.built, true);
		assert.equal(readFileSync(binary, "utf8"), "new");
		const gcc = calls.find(([c]) => c === "gcc")[1];
		assert.ok(gcc.includes("-lwayland-client"), "libraries come after the sources");
		assert.ok(gcc.includes(`-I${join(dir, "gen")}`), "the generated headers are on the include path");
		assert.deepEqual(
			calls.filter(([c]) => c === "wayland-scanner").map(([, a]) => a[0]),
			["client-header", "private-code"],
		);
		assert.equal(existsSync(join(dir, "gen", "ext-idle-notify-v1-client-protocol.h")), true, "the header was generated where gcc looks");
	});

	test("a missing tool is reported by name, with the package to install", () => {
		const dir = mkdtempSync(join(tmp, "missing-"));
		const source = join(dir, "idlewatch.c");
		writeFileSync(source, "x");
		const { run } = fakeRunner(() => ({ status: null, stdout: "", stderr: "", error: "spawnSync gcc ENOENT" }));
		const r = setup.buildIdlewatch({ source, binary: join(dir, "b"), buildDir: join(dir, "g"), run });
		assert.equal(r.ok, false);
		assert.match(r.error, /pkg-config is not available/);
		assert.match(r.error, /wayland-protocols/);
	});

	test("a failing compile gives its last stderr lines", () => {
		const dir = mkdtempSync(join(tmp, "fail-"));
		const source = join(dir, "idlewatch.c");
		writeFileSync(source, "x");
		const xmlRoot = join(dir, "proto");
		mkdirSync(join(xmlRoot, "staging", "ext-idle-notify"), { recursive: true });
		writeFileSync(join(xmlRoot, "staging", "ext-idle-notify", "ext-idle-notify-v1.xml"), "<protocol/>");
		const { run } = fakeRunner((command, args) => {
			if (command === "pkg-config" && args[0].startsWith("--variable")) return { status: 0, stdout: xmlRoot, stderr: "" };
			if (command === "pkg-config") return { status: 0, stdout: "-lwayland-client", stderr: "" };
			if (command === "wayland-scanner") return { status: 0, stdout: "", stderr: "" };
			return { status: 1, stdout: "", stderr: "idlewatch.c:12: error: boom" };
		});
		const r = setup.buildIdlewatch({ source, binary: join(dir, "b"), buildDir: join(dir, "g"), run });
		assert.equal(r.ok, false);
		assert.match(r.error, /gcc failed \(status 1\): idlewatch\.c:12: error: boom/);
		assert.equal(existsSync(join(dir, "b")), false, "no half-built binary is left in place");
	});

	test("a real build with the real tools, then the binary fails the way it should without a display", { skip: HAVE_BUILD_TOOLS ? false : "wayland-scanner, gcc and pkg-config with wayland-client/-protocols needed" }, () => {
		const dir = mkdtempSync(join(tmp, "real-"));
		const binary = join(dir, "bin", "idlewatch");
		const r = setup.buildIdlewatch({ source: IDLEWATCH_C, binary, buildDir: join(dir, "build") });
		assert.equal(r.ok, true, r.error);
		assert.equal(r.built, true);
		assert.ok((statSync(binary).mode & 0o111) !== 0, "executable");
		const usage = spawnSync(binary, ["0"], { encoding: "utf8" });
		assert.equal(usage.status, 1);
		assert.match(usage.stderr, /TIMEOUT_MS must be 1\.\./);
		const nodisplay = spawnSync(binary, ["200"], { encoding: "utf8", env: { PATH: process.env.PATH } });
		assert.equal(nodisplay.status, 1);
		assert.match(nodisplay.stderr, /no Wayland display/);
		// Second call: up to date, nothing rebuilt.
		assert.equal(setup.buildIdlewatch({ source: IDLEWATCH_C, binary, buildDir: join(dir, "build") }).built, false);
	});
});

// --- 4. The watcher ensure -------------------------------------------------------

describe("ensureTakeoverWatch", () => {
	const opts = { python: "python3", script: "/x/takeover.py", binary: "/x/idlewatch" };

	test("a running watcher is ok", async () => {
		const r = await setup.ensureTakeoverWatch({ ...opts, exec: async () => ({ stdout: '{"ok": true, "started": false, "idlewatch": "running"}\n' }) });
		assert.deepEqual(r, { ok: true });
	});

	test("the watcher's own reason comes back when it cannot start", async () => {
		const r = await setup.ensureTakeoverWatch({ ...opts, exec: async () => ({ stdout: '{"ok": false, "error": "cannot write /tmp/x"}', error: "exit 1" }) });
		assert.deepEqual(r, { ok: false, error: "cannot write /tmp/x" });
	});

	test("a silent failure gives the process error", async () => {
		const r = await setup.ensureTakeoverWatch({ ...opts, exec: async () => ({ stdout: "", error: "spawn python3 ENOENT" }) });
		assert.deepEqual(r, { ok: false, error: "spawn python3 ENOENT" });
	});

	test("a throwing exec never escapes", async () => {
		const r = await setup.ensureTakeoverWatch({
			...opts,
			exec: async () => {
				throw new Error("boom");
			},
		});
		assert.equal(r.ok, false);
		assert.match(r.error, /could not run the watcher: boom/);
	});

	test("the watcher is started with the idlewatch path", async () => {
		let seen;
		await setup.ensureTakeoverWatch({
			...opts,
			exec: async (command, args) => {
				seen = [command, args];
				return { stdout: '{"ok": true}' };
			},
		});
		assert.deepEqual(seen, ["python3", ["/x/takeover.py", "ensure", "--idlewatch", "/x/idlewatch"]]);
	});
});

// --- 5. The launcher and the load-time setup (index.ts) ----------------------------

describe("launcher and load-time setup", () => {
	test("the launcher exports the node wrapper for the REPL worker only when the wrapper exists", () => {
		const with_ = launcherScript(false, null, null, null, "/home/u/.cache/game-control/bin/node-repl");
		assert.match(with_, /export COMPUTER_USE_LINUX_NODE_BIN="\/home\/u\/\.cache\/game-control\/bin\/node-repl"/);
		assert.match(with_, /\[ -n "\$COMPUTER_USE_LINUX_NODE_BIN" \]/, "a node the user set wins");
		const without = launcherScript(false, null, null, null, null);
		assert.doesNotMatch(without, /COMPUTER_USE_LINUX_NODE_BIN/);
	});

	test("takeoverWanted: off by env, by the launcher being off, or by the user's own binary; our own launcher is fine on reload", () => {
		const own = "/home/u/.cache/game-control/bin/computer-use-linux";
		assert.equal(takeoverWanted({}, own), true);
		assert.equal(takeoverWanted({ GAME_CONTROL_TAKEOVER: "off" }, own), false);
		assert.equal(takeoverWanted({ GAME_CONTROL_LAUNCHER: "off" }, own), false);
		assert.equal(takeoverWanted({ COMPUTER_USE_LINUX_BIN: "/usr/local/bin/my-own-cul" }, own), false, "the user's binary");
		assert.equal(takeoverWanted({ COMPUTER_USE_LINUX_BIN: own }, own), true, "set by our own load before /reload");
	});

	test("GAME_CONTROL_TAKEOVER=off turns the whole pause off, with nothing built or written", () => {
		const before = process.env.GAME_CONTROL_TAKEOVER;
		process.env.GAME_CONTROL_TAKEOVER = "off";
		try {
			const r = setupTakeover();
			assert.deepEqual(r, { nodeRepl: null });
		} finally {
			if (before === undefined) delete process.env.GAME_CONTROL_TAKEOVER;
			else process.env.GAME_CONTROL_TAKEOVER = before;
		}
	});

	test("without the launcher there is no REPL channel, so nothing is built or started", () => {
		const saved = { ...process.env };
		try {
			process.env.GAME_CONTROL_TAKEOVER = "";
			process.env.GAME_CONTROL_LAUNCHER = "off";
			assert.deepEqual(setupTakeover(), { nodeRepl: null });
			process.env.GAME_CONTROL_LAUNCHER = "";
			process.env.COMPUTER_USE_LINUX_BIN = "/usr/local/bin/my-own-cul";
			assert.deepEqual(setupTakeover(), { nodeRepl: null });
		} finally {
			for (const key of ["GAME_CONTROL_TAKEOVER", "GAME_CONTROL_LAUNCHER", "COMPUTER_USE_LINUX_BIN"]) {
				if (saved[key] === undefined) delete process.env[key];
				else process.env[key] = saved[key];
			}
		}
	});

	test("the REPL node is this node when it is node, else the first node on PATH, else none", () => {
		const dir = mkdtempSync(join(tmp, "node-"));
		const bin = join(dir, "bin");
		mkdirSync(bin);
		const fakeNode = join(bin, "node");
		writeFileSync(fakeNode, "#!/bin/sh\n");
		chmodSync(fakeNode, 0o755);
		assert.equal(setup.findNode(process.execPath, ""), process.execPath, "node itself");
		assert.equal(setup.findNode("/opt/pi/pi-bolt", `/nonexistent:${bin}`), fakeNode, "a compiled pi uses the PATH node");
		assert.equal(setup.findNode("/opt/pi/pi-bolt", "/nonexistent"), null, "no node at all");
	});

	test("the real folder is only read: the state dir default is /tmp/game-control", () => {
		const text = setup.nodeReplScript({ node: process.execPath, preload: PRELOAD, stateDir: "/tmp/game-control" });
		assert.match(text, /--allow-fs-read='\/tmp\/game-control\/\*'/);
	});
});

describe("shellQuote", () => {
	test("wraps in single quotes and escapes single quotes", () => {
		assert.equal(setup.shellQuote("a b"), "'a b'");
		assert.equal(setup.shellQuote("it's"), "'it'\\''s'");
	});
});
