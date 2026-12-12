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
 * - A prelude runs before every script: check(), waitUntil() and a terminal
 *   guard. The guard refuses terminal windows (Konsole, kitty, ...), where pi
 *   itself may run. GAME_CONTROL_ALLOW_TERMINAL=1 turns the guard off.
 * - A process that exits or stops answering is replaced on the next call.
 */

import { spawn } from "node:child_process";
import type { ChildProcess, SpawnOptions } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { AgentToolResult } from "@earendil-works/pi-agent-core";

/** The typebox builder, passed in by index.ts so this module imports no runtime deps. */
type TypeBox = typeof import("typebox").Type;

export const DEFAULT_TIMEOUT_S = 90;
export const MAX_TIMEOUT_S = 600;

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
	"Run ONE JavaScript plan on the real KDE desktop: write the whole task as one script (one call, many steps).",
	"",
	"Rules:",
	"- After each step, check the expected state: await win.waitFor({role:'button', name:'Save'}) or await desktop.focused().",
	"- check(cond, msg) throws msg when cond is false. Use it to fail fast.",
	"- End with return {...}: a short summary object.",
	"- On failure the error comes back. Fix the script and call again.",
	"- Prefer element matchers over coordinates. Screenshot (await win.screenshot({format:'jpeg', quality:70})) only when the tree is not enough.",
	"",
	"API: desktop.windows() (all windows: {id, title, app_id, focused}), desktop.focused(); const win = await desktop.window('title or app'); win.focus(); win.find(m) (null if none), win.findAll(m), win.waitFor(m, {timeoutMs}) (throws on timeout); el.click(), el.setValue(v), el.type(t), el.press(k); win.type(t); win.hotkey(['Ctrl','L']); sleep(ms) (max 30000).",
	"Matcher: {role, name, text, state} (substring, case-insensitive) or a function node => boolean.",
	"Helpers: check(cond, msg); waitUntil(fn, {timeout: 10000, interval: 250}) (fn returns a truthy value to stop).",
	"Terminal windows (Konsole, kitty, alacritty, foot, WezTerm, gnome-terminal, xterm) are off limits: touching one throws.",
	"One run stops after 120 s.",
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

const PRELUDE_GUARD = [
	"const d = g.desktop;",
	"if (!d || typeof d.window !== 'function' || typeof d.windows !== 'function' || typeof d.focused !== 'function') throw new Error('desktop API missing: terminal guard not installed');",
	"if (d.__gcGuard) return;",
	"Object.defineProperty(d, '__gcGuard', { value: true });",
	"const OFF = 'terminal windows are off limits';",
	"const TERM = /konsole|kitty|alacritty|foot|wezterm|gnome-terminal|xterm/i;",
	"const isTerm = (w) => !!w && (TERM.test((w.app_id || '') + ' ' + (w.wm_class || '')) || /konsole/i.test(String(w.title || '')));",
	"const refuse = (w) => { if (isTerm(w)) throw new Error(OFF + ' (' + (w.app_id || w.wm_class || 'unknown app') + ')'); return w; };",
	"const shield = (w) => !isTerm(w) ? w : new Proxy(w, { get: (t, p) => (typeof t[p] === 'function' && p !== 'toJSON') ? () => { throw new Error(OFF); } : t[p] });",
	"const origWindow = d.window.bind(d), origWindows = d.windows.bind(d), origFocused = d.focused.bind(d);",
	"d.window = async (q) => refuse(await origWindow(q));",
	"if (typeof d.app === 'function') d.app = async (q) => refuse(await origWindow(q));",
	"if (typeof d.getWindow === 'function') d.getWindow = async (q) => refuse(await origWindow(q));",
	"d.windows = async () => (await origWindows()).map(shield);",
	"d.focused = async () => shield(await origFocused());",
	"for (const k of ['click', 'doubleClick', 'rightClick', 'drag', 'hotkey']) { const orig = d[k]; if (typeof orig !== 'function') continue; d[k] = async (...args) => { refuse(await origFocused()); return orig.apply(d, args); }; }",
];

/** The prelude as one line of JavaScript, ready to put in front of a script. */
export function buildPrelude(guardTerminals: boolean): string {
	const lines = guardTerminals ? [...PRELUDE_CORE, ...PRELUDE_GUARD] : PRELUDE_CORE;
	return ";" + lines.join(" ") + " })();";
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
				params: { protocolVersion: PROTOCOL_VERSION, capabilities: {}, clientInfo: { name: "pi-game-control", version: "1" } },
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
	return { ok: false, error, logs: [], timedOut: TIMEOUT_RE.test(error), images: [] };
}

function errorText(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

function stringLogs(logs: unknown): string[] {
	return Array.isArray(logs) ? logs.map((line) => String(line)) : [];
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
		return {
			ok,
			value: payload.value,
			logs: stringLogs(payload.logs),
			error,
			elapsedMs: typeof payload.elapsed_ms === "number" ? payload.elapsed_ms : undefined,
			timedOut: !ok && TIMEOUT_RE.test(error ?? ""),
			images,
		};
	}
	// Plain text: the REPL's own timeout message, or a transport problem.
	const raw = text.trim() || "the desktop process sent an empty reply";
	return { ok: false, error: raw, logs: [], timedOut: TIMEOUT_RE.test(raw), images };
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
	const shown = prelude ? text.split(prelude).join("[game-control prelude] ") : text;
	const lines = shown
		.split("\n")
		.filter((line) => !/^\s+at /.test(line)) // stack frames
		.filter((line) => !/^\S+:\d+$/.test(line)) // the REPL's file header, e.g. repl.mjs:2
		.filter((line) => !/^\s*\^*\s*$/.test(line)); // caret rows and blank lines
	return clip(lines.join("\n").trim(), ERROR_CHARS);
}

/** The text the model reads: the error first, then value, logs and a screenshot count. */
export function formatOutcome(outcome: ReplOutcome, timeoutS: number, prelude = ""): string {
	const lines: string[] = [];
	if (outcome.ok) {
		lines.push(outcome.elapsedMs === undefined ? "ok" : `ok (${outcome.elapsedMs} ms)`);
		if (outcome.value !== undefined) lines.push(`value: ${clip(JSON.stringify(outcome.value) ?? "null", VALUE_CHARS)}`);
	} else {
		const error = tidyError(outcome.error ?? "script failed", prelude);
		const shown = outcome.timedOut && !error.startsWith("timeout") ? `timeout (${timeoutS} s): ${error}` : error;
		lines.push(`ERROR: ${shown}`);
		if (outcome.elapsedMs !== undefined) lines.push(`elapsed: ${outcome.elapsedMs} ms`);
	}
	if (outcome.logs.length > 0) lines.push(`logs:\n${clip(outcome.logs.join("\n"), LOG_CHARS)}`);
	if (outcome.images.length > 0) lines.push(`${outcome.images.length} screenshot(s) attached`);
	return lines.join("\n");
}

export function clampTimeoutS(value: unknown): number {
	const n = typeof value === "number" && Number.isFinite(value) ? value : DEFAULT_TIMEOUT_S;
	return Math.min(MAX_TIMEOUT_S, Math.max(1, n));
}

function resolveCommand(): string {
	return process.env.COMPUTER_USE_LINUX_BIN?.trim() || "computer-use-linux";
}

// ---------------------------------------------------------------------------
// Tool registration
// ---------------------------------------------------------------------------

export interface DesktopScriptDetails {
	ok: boolean;
	timedOut: boolean;
	elapsedMs?: number;
	timeoutS?: number;
}

export function registerDesktopScript(pi: ExtensionAPI, Type: TypeBox): void {
	// Read at load time: GAME_CONTROL_ALLOW_TERMINAL=1 turns the terminal guard off.
	const prelude = buildPrelude(process.env.GAME_CONTROL_ALLOW_TERMINAL !== "1");
	let repl: DesktopRepl | null = null;

	pi.on("session_shutdown", async () => {
		const client = repl;
		repl = null;
		client?.dispose("pi session ended");
	});

	pi.registerTool({
		name: "desktop_script",
		label: "Desktop script",
		description: DESCRIPTION,
		promptSnippet: "desktop_script: run one JavaScript plan on the desktop (waitFor, check, return a summary)",
		parameters: Type.Object({
			code: Type.String({ description: "One JavaScript script. Top-level await and return work." }),
			timeout_s: Type.Optional(
				Type.Number({
					minimum: 1,
					maximum: MAX_TIMEOUT_S,
					description: `Seconds before the run is stopped. Default ${DEFAULT_TIMEOUT_S}, max ${MAX_TIMEOUT_S}.`,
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
			const timeoutS = clampTimeoutS(params.timeout_s);
			const client = repl ?? (repl = new DesktopRepl({ command: resolveCommand }));
			const outcome = await client.run(prelude + code, timeoutS * 1000, signal);
			// The REPL stops every run at 120 s, so that is the limit the model must hear about.
			const effectiveS = Math.min(timeoutS, REPL_MAX_MS / 1000);
			return {
				content: [
					{ type: "text" as const, text: formatOutcome(outcome, effectiveS, prelude) },
					...outcome.images.map((img) => ({ type: "image" as const, data: img.data, mimeType: img.mimeType })),
				],
				details: { ok: outcome.ok, timedOut: outcome.timedOut, elapsedMs: outcome.elapsedMs, timeoutS },
				isError: !outcome.ok,
			};
		},
	});
}
