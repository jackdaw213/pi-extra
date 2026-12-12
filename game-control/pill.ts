/**
 * The status pill: what Pi reports to the overlay's pill, and the clicks that come back.
 *
 * Pi side (registerPill): the turn starts and ends, thinking and text deltas, tool steps, the
 * desktop_script log lines (via desktop-script.ts hooks). The pill shows them (overlay/pill.qml).
 *
 * Overlay side: overlay/pill_bridge.py runs as a child process. Node has no unix datagram
 * sockets, so the bridge owns the two sockets: JSON lines in (messages), JSON lines out (clicks).
 *
 * Clicks: Stop aborts the current turn (ctx.abort, as Esc does) and restarts the desktop REPL.
 * Pause and Resume set the operator pause that desktop_script checks before each run.
 *
 * Opt-out: GAME_CONTROL_OVERLAY=off (no bridge, no overlay, no pill). Without the bridge file or
 * python3 the controller does nothing.
 */

import { spawn, type ChildProcess, type SpawnOptions } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export const PILL_TEXT_CHARS = 500;
export const PILL_STEP_CHARS = 200;
export const PILL_TAKEOVER_MAX = 3600;
const PILL_EVENTS = ["stop", "pause", "resume"] as const;

export type PillEvent = (typeof PILL_EVENTS)[number];
export type PillState = "idle" | "thinking" | "acting" | "paused" | "done" | "error" | "stopped";
export type PillKind = "status" | "thinking" | "text" | "step" | "takeover" | "clear";

/** One message for the pill (the shared contract in PLAN-desktop-agent.md). */
export interface PillMessage {
	kind: PillKind;
	state?: PillState;
	text?: string;
	seconds?: number;
	source?: string;
}

/** The last `max` characters (code points) of a text, without carriage returns or control characters. */
export function clipText(text: string, max: number): string {
	const clean = text.replace(/\r/g, "").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "");
	const chars = Array.from(clean);
	return chars.length <= max ? clean : chars.slice(chars.length - max).join("");
}

/** A message in the shape the bridge expects: text clipped, seconds in range, source "extension". */
export function shapeMessage(message: PillMessage): PillMessage {
	const shaped: PillMessage = { kind: message.kind, source: "extension" };
	if (message.state !== undefined) shaped.state = message.state;
	if (message.text !== undefined) {
		const short = message.kind === "step" || message.kind === "status";
		shaped.text = clipText(message.text, short ? PILL_STEP_CHARS : PILL_TEXT_CHARS);
	}
	if (message.seconds !== undefined) {
		const seconds = Number.isFinite(message.seconds) ? Math.round(message.seconds) : 0;
		shaped.seconds = Math.min(PILL_TAKEOVER_MAX, Math.max(0, seconds));
	}
	return shaped;
}

/** The click event in one line from the bridge, or null for anything else. */
export function parsePillEvent(line: string): PillEvent | null {
	try {
		const raw: unknown = JSON.parse(line);
		if (raw && typeof raw === "object") {
			const name = (raw as { event?: unknown }).event;
			if (typeof name === "string" && (PILL_EVENTS as readonly string[]).includes(name)) return name as PillEvent;
		}
	} catch {
		// not JSON: ignored
	}
	return null;
}

/** A short description of a tool call for the pill's step line. */
export function toolSummary(toolName: string, args: unknown): string {
	const a = args && typeof args === "object" ? (args as Record<string, unknown>) : {};
	let text = toolName;
	if (toolName === "desktop_script" && Array.isArray(a.windows)) {
		text = `desktop_script: ${a.windows.map((w) => String(w)).join(", ")}`;
	} else if (toolName === "bash" && typeof a.command === "string") {
		text = `bash: ${a.command.split("\n")[0]}`;
	} else if (typeof a.path === "string") {
		text = `${toolName}: ${a.path}`;
	}
	return clipText(text, PILL_STEP_CHARS);
}

type SpawnFn = (command: string, args: string[], options: SpawnOptions) => ChildProcess;

export interface PillClientOptions {
	python: string;
	bridge: string;
	env?: NodeJS.ProcessEnv;
	onEvent: (event: PillEvent) => void;
	onError?: (text: string) => void;
	spawnFn?: SpawnFn;
}

/** One bridge child, started on the first message. Messages go out as JSON lines; clicks come back. */
export class PillClient {
	private readonly options: PillClientOptions;
	private child: ChildProcess | null = null;
	private buffer = "";
	private disposed = false;
	private broken = false;

	constructor(options: PillClientOptions) {
		this.options = options;
	}

	send(message: PillMessage): void {
		if (this.disposed || this.broken) return;
		const child = this.ensureChild();
		if (!child?.stdin || child.stdin.destroyed || !child.stdin.writable) return;
		child.stdin.write(`${JSON.stringify(shapeMessage(message))}\n`);
	}

	/** Close the bridge: it exits when its stdin closes. Nothing is sent after this. */
	dispose(): void {
		this.disposed = true;
		const child = this.child;
		this.child = null;
		try {
			child?.stdin?.end();
		} catch {
			// already closed
		}
	}

	private ensureChild(): ChildProcess | null {
		if (this.child) return this.child;
		const spawnFn = this.options.spawnFn ?? spawn;
		try {
			const child = spawnFn(this.options.python, [this.options.bridge], {
				env: this.options.env ?? process.env,
				stdio: ["pipe", "pipe", "ignore"],
			});
			child.on("error", (err) => {
				this.broken = true;
				this.child = null;
				this.options.onError?.(`pill bridge did not start: ${err.message}`);
			});
			child.on("exit", () => {
				if (this.child === child) this.child = null;
			});
			child.stdout?.setEncoding("utf8");
			child.stdout?.on("data", (chunk: string) => this.onData(chunk));
			child.stdin?.on("error", () => undefined);
			this.child = child;
			return child;
		} catch (err) {
			this.broken = true;
			this.options.onError?.(`pill bridge did not start: ${err instanceof Error ? err.message : String(err)}`);
			return null;
		}
	}

	private onData(chunk: string): void {
		this.buffer += chunk;
		let newline = this.buffer.indexOf("\n");
		while (newline >= 0) {
			const line = this.buffer.slice(0, newline).trim();
			this.buffer = this.buffer.slice(newline + 1);
			newline = this.buffer.indexOf("\n");
			const event = line ? parsePillEvent(line) : null;
			if (!event) continue;
			try {
				this.options.onEvent(event);
			} catch {
				// a failing click handler must not stop the bridge's output
			}
		}
	}
}

/** What the pill's clicks do in Pi. Supplied by index.ts. */
export interface PillHost {
	/** Restart the desktop_script REPL (a run in flight fails with `reason`). */
	resetDesktop: (reason: string) => void;
	/** Set or clear the operator pause that desktop_script checks before each run. */
	setPause: (paused: boolean) => void;
}

export interface PillOptions {
	/** overlay/pill_bridge.py, or null when the file is missing. */
	bridge: string | null;
	/** False when GAME_CONTROL_OVERLAY=off. */
	enabled: boolean;
	host: PillHost;
	python?: string;
	spawnFn?: SpawnFn;
	env?: NodeJS.ProcessEnv;
}

/** The calls the rest of the extension makes. All are no-ops when the pill is off. */
export interface PillController {
	turnStarted(): void;
	thinking(delta: string): void;
	text(delta: string): void;
	step(text: string): void;
	toolStarted(toolName: string, args: unknown): void;
	toolEnded(toolName: string, ok: boolean): void;
	/** A takeover countdown (seconds > 0), or its end (0). */
	takeover(seconds: number): void;
	turnSettled(aborted: boolean): void;
	dispose(): void;
}

interface AbortableContext {
	abort?: () => void;
}

/**
 * Wire the pill to Pi's turn events and return the controller. Call dispose() when the session
 * ends (index.ts does, through the desktop_script hooks, so the extension has one shutdown handler).
 */
export function registerPill(pi: ExtensionAPI, options: PillOptions): PillController {
	let lastCtx: AbortableContext | null = null;
	let paused = false;
	const active = options.enabled && options.bridge !== null;
	const client = active
		? new PillClient({
				python: options.python ?? "python3",
				bridge: options.bridge as string,
				env: options.env,
				onEvent: (event) => handleClick(event),
				spawnFn: options.spawnFn,
			})
		: null;

	const send = (message: PillMessage): void => {
		client?.send(message);
	};
	const status = (state: PillState, text?: string): void => {
		send(text === undefined ? { kind: "status", state } : { kind: "status", state, text });
	};

	const handleClick = (event: PillEvent): void => {
		if (event === "stop") {
			paused = false;
			options.host.setPause(false);
			lastCtx?.abort?.();
			options.host.resetDesktop("stopped from the status pill");
			status("stopped");
		} else if (event === "pause") {
			paused = true;
			options.host.setPause(true);
			status("paused");
		} else {
			paused = false;
			options.host.setPause(false);
			status("thinking");
		}
	};

	const controller: PillController = {
		turnStarted() {
			send({ kind: "clear" });
			status("thinking");
		},
		thinking(delta) {
			if (delta) send({ kind: "thinking", text: delta });
		},
		text(delta) {
			if (delta) send({ kind: "text", text: delta });
		},
		step(text) {
			send({ kind: "step", text });
		},
		toolStarted(toolName, args) {
			if (!paused) status("acting");
			send({ kind: "step", text: toolSummary(toolName, args) });
		},
		toolEnded(toolName, ok) {
			send({ kind: "step", text: `${toolName} ${ok ? "done" : "failed"}` });
			if (!paused) status("thinking");
		},
		takeover(seconds) {
			send({ kind: "takeover", seconds });
		},
		turnSettled(aborted) {
			paused = false;
			status(aborted ? "stopped" : "done");
		},
		dispose() {
			client?.dispose();
		},
	};

	pi.on("agent_start", async (_event, ctx) => {
		lastCtx = ctx as AbortableContext;
		controller.turnStarted();
	});
	pi.on("message_update", async (event) => {
		const update = (event as { assistantMessageEvent?: { type?: string; delta?: string } }).assistantMessageEvent;
		if (update?.type === "thinking_delta") controller.thinking(update.delta ?? "");
		else if (update?.type === "text_delta") controller.text(update.delta ?? "");
	});
	pi.on("tool_execution_start", async (event) => {
		const e = event as { toolName: string; args?: unknown };
		controller.toolStarted(e.toolName, e.args);
	});
	pi.on("tool_execution_end", async (event) => {
		const e = event as { toolName: string; isError?: boolean };
		controller.toolEnded(e.toolName, e.isError !== true);
	});
	pi.on("agent_settled", async (event, ctx) => {
		lastCtx = ctx as AbortableContext;
		controller.turnSettled(Boolean((event as { aborted?: boolean }).aborted));
	});

	return controller;
}
