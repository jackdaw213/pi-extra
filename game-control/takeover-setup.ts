/**
 * Host side of the takeover pause (README "Takeover pause"): build input/idlewatch,
 * write the node wrapper for the REPL worker, and start the watcher (input/takeover.py).
 *
 * Everything here fails soft. A missing tool gives a reason string, never a throw:
 * desktop_script then runs without the takeover pause and says why.
 */

import { spawnSync, execFile } from "node:child_process";
import type { SpawnSyncReturns } from "node:child_process";
import { accessSync, constants, existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync, chmodSync, rmSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import type { WatchStatus } from "./desktop-script.ts";

/** The idle-notify protocol file, relative to the wayland-protocols data directory. */
export const IDLE_NOTIFY_XML = join("staging", "ext-idle-notify", "ext-idle-notify-v1.xml");
const BUILD_TIMEOUT_MS = 120_000;
const ENSURE_TIMEOUT_MS = 10_000;
const CFLAGS = ["-O2", "-Wall", "-Wextra", "-std=gnu11"];

export interface RunResult {
	status: number | null;
	stdout: string;
	stderr: string;
	/** Set when the program could not run (for example not on PATH). */
	error?: string;
}

/** Runs a program and collects its output. Tests replace it. */
export type Runner = (command: string, args: string[]) => RunResult;

export const spawnRunner: Runner = (command, args) => {
	const result: SpawnSyncReturns<string> = spawnSync(command, args, {
		encoding: "utf8",
		timeout: BUILD_TIMEOUT_MS,
		stdio: ["ignore", "pipe", "pipe"],
	});
	return {
		status: result.status,
		stdout: result.stdout ?? "",
		stderr: result.stderr ?? "",
		error: result.error ? `${command}: ${result.error.message}` : undefined,
	};
};

export type BuildResult = { ok: true; path: string; built: boolean } | { ok: false; error: string };

export interface BuildOptions {
	/** input/idlewatch.c */
	source: string;
	/** ~/.cache/game-control/bin/idlewatch */
	binary: string;
	/** Where the generated protocol files go (~/.cache/game-control/build/idlewatch). Never committed. */
	buildDir: string;
	run?: Runner;
}

function tail(text: string, max = 400): string {
	const trimmed = text.trim();
	return trimmed.length <= max ? trimmed : `...${trimmed.slice(-max)}`;
}

function mtime(path: string): number | null {
	try {
		return statSync(path).mtimeMs;
	} catch {
		return null;
	}
}

/**
 * Build the idlewatch binary when it is missing or older than its source. Runs
 * wayland-scanner on ext-idle-notify-v1.xml and compiles against wayland-client.
 * Returns the binary path, or the reason it could not be built.
 */
export function buildIdlewatch(options: BuildOptions): BuildResult {
	const run = options.run ?? spawnRunner;
	const sourceTime = mtime(options.source);
	if (sourceTime === null) return { ok: false, error: `source not found: ${options.source}` };
	const binaryTime = mtime(options.binary);
	if (binaryTime !== null && binaryTime >= sourceTime) return { ok: true, path: options.binary, built: false };

	const step = (command: string, args: string[]): RunResult | string => {
		const result = run(command, args);
		if (result.error) return `${command} is not available (${result.error})`;
		if (result.status !== 0) return `${command} failed (status ${result.status ?? "?"}): ${tail(result.stderr) || "no output"}`;
		return result;
	};

	const pkgdata = step("pkg-config", ["--variable=pkgdatadir", "wayland-protocols"]);
	if (typeof pkgdata === "string") return { ok: false, error: `${pkgdata}; install wayland-protocols and pkg-config` };
	const xml = join(pkgdata.stdout.trim(), IDLE_NOTIFY_XML);
	if (!existsSync(xml)) return { ok: false, error: `ext-idle-notify-v1.xml not found at ${xml}` };

	try {
		mkdirSync(options.buildDir, { recursive: true, mode: 0o700 });
		mkdirSync(dirname(options.binary), { recursive: true, mode: 0o700 });
	} catch (err) {
		return { ok: false, error: `cannot create the build folders: ${(err as Error).message}` };
	}
	const header = join(options.buildDir, "ext-idle-notify-v1-client-protocol.h");
	const protocolC = join(options.buildDir, "ext-idle-notify-v1-protocol.c");
	const scanHeader = step("wayland-scanner", ["client-header", xml, header]);
	if (typeof scanHeader === "string") return { ok: false, error: scanHeader };
	const scanCode = step("wayland-scanner", ["private-code", xml, protocolC]);
	if (typeof scanCode === "string") return { ok: false, error: scanCode };
	const flags = step("pkg-config", ["--cflags", "--libs", "wayland-client"]);
	if (typeof flags === "string") return { ok: false, error: `${flags}; install libwayland-dev` };

	const partial = `${options.binary}.tmp-${process.pid}`;
	const compiled = step("gcc", [
		...CFLAGS,
		`-I${options.buildDir}`,
		"-o",
		partial,
		options.source,
		protocolC,
		...flags.stdout.trim().split(/\s+/).filter(Boolean),
	]);
	if (typeof compiled === "string") {
		rmSync(partial, { force: true });
		return { ok: false, error: compiled };
	}
	try {
		chmodSync(partial, 0o755);
		renameSync(partial, options.binary);
	} catch (err) {
		rmSync(partial, { force: true });
		return { ok: false, error: `cannot install the binary: ${(err as Error).message}` };
	}
	return { ok: true, path: options.binary, built: true };
}

/** Single-quote a path for sh. */
export function shellQuote(value: string): string {
	return `'${value.replace(/'/g, `'\\''`)}'`;
}

export interface NodeReplOptions {
	/** The node binary that runs the REPL worker. */
	node: string;
	/** input/repl-channel-preload.mjs */
	preload: string;
	/** The state folder the channel reads and writes (/tmp/game-control). */
	stateDir: string;
}

/**
 * The node wrapper for the REPL worker (COMPUTER_USE_LINUX_NODE_BIN). It starts node
 * with the channel preloaded and the two fs grants the channel needs, and nothing else.
 * Without the preload file it runs node unchanged.
 */
export function nodeReplScript(options: NodeReplOptions): string {
	const inputDir = join(options.preload, "..");
	const node = shellQuote(options.node);
	return `#!/bin/sh
# game-control: node for the computer-use-linux REPL worker. The takeover channel
# (input/repl-channel-preload.mjs) is preloaded, with read access to its folder and
# read/write access to the game-control state folder. Written by
# pi-extra/game-control/index.ts; edits here are overwritten.
if [ -f ${shellQuote(options.preload)} ]; then
  exec ${node} --import ${shellQuote(options.preload)} --allow-fs-read=${shellQuote(`${inputDir}/*`)} --allow-fs-read=${shellQuote(`${options.stateDir}/*`)} --allow-fs-write=${shellQuote(`${options.stateDir}/*`)} "$@"
fi
exec ${node} "$@"
`;
}

/**
 * The node the REPL worker should run under the channel: this process's node when it is
 * node (pi may be a compiled runtime), else the first node on PATH, as the computer-use-linux
 * default does. Null when there is none.
 */
export function findNode(execPath: string, pathEnv: string | undefined): string | null {
	if (/^node(\d+)?$/.test(basename(execPath)) && isExecutable(execPath)) return execPath;
	for (const dir of (pathEnv ?? "").split(":")) {
		if (dir === "") continue;
		const candidate = join(dir, "node");
		if (isExecutable(candidate)) return candidate;
	}
	return null;
}

export function writeNodeRepl(path: string, text: string): boolean {
	try {
		const current = existsSync(path) ? readFileSync(path, "utf8") : null;
		if (current !== text) writeFileSync(path, text);
		chmodSync(path, 0o755);
		return true;
	} catch {
		return false;
	}
}

export interface EnsureOptions {
	/** python3, or the program to run the watcher with. */
	python: string;
	/** input/takeover.py */
	script: string;
	/** The idlewatch binary the watcher should run. */
	binary: string;
	/** Runs the command and returns its stdout (or the error). Tests replace it. */
	exec?: (command: string, args: string[]) => Promise<{ stdout: string; error?: string }>;
}

/** Runs the command. A watcher that is not ok exits 1 but still prints its JSON reply, so only a silent failure is an error. */
const execWithOutput = (command: string, args: string[]): Promise<{ stdout: string; error?: string }> =>
	new Promise((resolve) => {
		execFile(command, args, { timeout: ENSURE_TIMEOUT_MS, encoding: "utf8" }, (error, stdout) => {
			const text = String(stdout ?? "");
			resolve({ stdout: text, error: text.trim() ? undefined : error?.message });
		});
	});

/** Start the takeover watcher unless it answers. Never throws. */
export async function ensureTakeoverWatch(options: EnsureOptions): Promise<WatchStatus> {
	const exec = options.exec ?? execWithOutput;
	try {
		const { stdout, error } = await exec(options.python, [options.script, "ensure", "--idlewatch", options.binary]);
		const text = stdout.trim();
		if (!text) return { ok: false, error: error ?? "the watcher printed nothing" };
		const reply = JSON.parse(text.split("\n").pop() ?? "{}") as { ok?: boolean; error?: string };
		if (reply.ok === true) return { ok: true };
		return { ok: false, error: reply.error ?? error ?? "the watcher did not start" };
	} catch (err) {
		return { ok: false, error: `could not run the watcher: ${(err as Error).message}` };
	}
}

/** True when the file exists and can be run. */
export function isExecutable(path: string): boolean {
	try {
		accessSync(path, constants.X_OK);
		return statSync(path).isFile();
	} catch {
		return false;
	}
}
