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

/** Labels are at most this many characters: the head of the text is what reads. */
export const LABEL_CHARS = 60;
const RESULT_LINE_CHARS = 160;
const BLADEBRO = "mcp__bladebro__";
// Friendly names of the programs `host-run` starts (DESIGN-dynamic-island.md, section 2). The same table as agent/mapping.py.
const OPEN_NAMES: Record<string, string> = {
	dolphin: "Dolphin",
	kate: "Kate",
	kcalc: "KCalc",
	systemsettings: "System Settings",
	"zen-browser": "Zen Browser",
};

function label(text: string): string {
	return text.replace(/\r/g, "").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").trim().slice(0, LABEL_CHARS);
}

function baseName(path: string): string {
	const trimmed = path.replace(/\/+$/, "");
	const at = trimmed.lastIndexOf("/");
	return (at >= 0 ? trimmed.slice(at + 1) : trimmed) || path;
}

/** Words of one shell segment: quoted words stay whole, the quotes go. */
function shellWords(segment: string): string[] {
	return (segment.match(/"[^"]*"|'[^']*'|\S+/g) ?? []).map((w) => w.replace(/^["']|["']$/g, ""));
}

/** The label of a bash command: the first segment (of &&, ||, ;, | and lines) that a known command starts. */
export function bashLabel(command: string): string {
	for (const segment of command.split(/&&|\|\||;|\||\n/)) {
		const words = shellWords(segment);
		if (words.length === 0) continue;
		const head = baseName(words[0]);
		if (head === "host-run" && words.length > 1) {
			const program = baseName(words[1]);
			return label(`Open ${OPEN_NAMES[program] ?? program}`);
		}
		if (head === "yt-dlp" && words.slice(1).some((w) => w.startsWith("ytsearch"))) return "Searching videos";
		if (head === "mv") return "Rename file";
		if (head === "mkdir") return "Create folder";
		if (head === "find" || head === "ls" || head === "grep") return "Looking at files";
	}
	return "Running a command";
}

function siteHost(url: unknown): string {
	if (typeof url !== "string" || url === "") return "";
	try {
		const host = new URL(url).hostname;
		return label(host.startsWith("www.") ? host.slice(4) : host);
	} catch {
		return "";
	}
}

/** Bladebro's tools: "Opening <site>", "Reading the page", "Clicking <name>". */
function browserLabel(sub: string, a: Record<string, unknown>): string {
	const host = siteHost(a.url);
	if (host) return `Opening ${host}`;
	if (sub === "see") return "Reading the page";
	const action = typeof a.action === "string" && a.action ? a.action.toLowerCase() : "click";
	if (sub === "act" && ["click", "press", "tap"].includes(action)) {
		const key = ["label", "text", "name", "role", "selector", "ref"].find((k) => a[k]);
		if (key !== undefined) return label(`Clicking ${String(a[key]).trim()}`);
	}
	return "Using the browser";
}

/**
 * The short action label of one tool call (DESIGN-dynamic-island.md, section 2): what the status
 * pill's step line says while the tool runs. The same rules as agent/mapping.py (tool_label), without
 * its kde-agent labels (the terminal Pi has no kde-agent).
 */
export function toolLabel(toolName: string, args: unknown): string {
	const a = args && typeof args === "object" ? (args as Record<string, unknown>) : {};
	if (toolName === "bash" && typeof a.command === "string") return bashLabel(a.command);
	if (toolName === "read" || toolName === "edit" || toolName === "write") {
		const verb = { read: "Reading", edit: "Editing", write: "Writing" }[toolName];
		if (typeof a.path === "string" && a.path) return label(`${verb} ${baseName(a.path)}`);
		return `${verb} a file`;
	}
	if (toolName === "grep" || toolName === "find") return "Searching files";
	if (toolName === "desktop_script") {
		if (typeof a.label === "string" && a.label.trim()) return label(a.label);
		return "Using the desktop";
	}
	if (toolName.startsWith(BLADEBRO)) return browserLabel(toolName.slice(BLADEBRO.length), a);
	return clipText(toolName, PILL_STEP_CHARS);
}

/** The text blocks of a tool result, joined: "" when there are none (as agent/mapping.py result_text). */
function resultText(result: unknown): string {
	const blocks = result && typeof result === "object" ? (result as { content?: unknown }).content : undefined;
	if (!Array.isArray(blocks)) return "";
	return blocks
		.filter((b): b is { type: string; text?: unknown } => !!b && typeof b === "object" && (b as { type?: unknown }).type === "text")
		.map((b) => String(b.text ?? ""))
		.join("\n");
}

/**
 * The step line of a failed tool call. A success adds none: the label stays. A failed desktop_script
 * says its first error line; any other tool says "<label> failed".
 */
export function failureStep(toolName: string, label_: string, result: unknown): string {
	if (toolName === "desktop_script") {
		const first = resultText(result).split("\n").find((line) => line.trim() !== "") ?? "";
		return clipText(`Failed: ${first || "failed"}`, RESULT_LINE_CHARS);
	}
	return clipText(`${label_} failed`, PILL_STEP_CHARS);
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
	toolStarted(toolName: string, args: unknown, callId?: string): void;
	toolEnded(toolName: string, ok: boolean, callId?: string, result?: unknown): void;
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
	// The label of each running tool call, by call id: a failed end says which step failed.
	const labels = new Map<string, string>();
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
		toolStarted(toolName, args, callId) {
			const text = toolLabel(toolName, args);
			if (callId !== undefined) labels.set(callId, text);
			if (!paused) status("acting");
			send({ kind: "step", text });
		},
		toolEnded(toolName, ok, callId, result) {
			const text = (callId !== undefined ? labels.get(callId) : undefined) ?? toolLabel(toolName, undefined);
			if (callId !== undefined) labels.delete(callId);
			if (!ok) send({ kind: "step", text: failureStep(toolName, text, result) });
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
		const e = event as { toolName: string; args?: unknown; toolCallId?: string };
		controller.toolStarted(e.toolName, e.args, e.toolCallId);
	});
	pi.on("tool_execution_end", async (event) => {
		const e = event as { toolName: string; isError?: boolean; toolCallId?: string; result?: unknown };
		controller.toolEnded(e.toolName, e.isError !== true, e.toolCallId, e.result);
	});
	pi.on("agent_settled", async (event, ctx) => {
		lastCtx = ctx as AbortableContext;
		controller.turnSettled(Boolean((event as { aborted?: boolean }).aborted));
	});

	return controller;
}
