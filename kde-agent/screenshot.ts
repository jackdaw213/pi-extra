/**
 * The screenshot tool of the KDE agent (agent/SYSTEM.md "Screen questions").
 *
 * The model asks for a picture of the screen: the focused window (the default) or the whole monitor. The daemon
 * (agent/agentd.py) grabs the monitor when the operator presses a key, and keeps that picture in memory for 60 s.
 * The model's first request takes it; any other request takes a new picture of the mode asked. The picture comes
 * back over the daemon's socket (one JSON line each way) as a base64 JPEG. Nothing is written to disk.
 *
 * The socket is KDE_AGENT_SOCKET, which the daemon sets for the pi child. Without it: agent.sock in
 * KDE_AGENT_PILL_DIR (default /tmp/kde-agent), the same folder the daemon uses.
 */

import { createConnection } from "node:net";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { AgentToolResult } from "@earendil-works/pi-agent-core";
import { StringEnum } from "@earendil-works/pi-ai";

type TypeBox = typeof import("typebox").Type;

export const SCREENSHOT_TOOL = "screenshot";
export const SHOT_MODES = ["window", "monitor"] as const;
export type ShotMode = (typeof SHOT_MODES)[number];
export const DEFAULT_SHOT_MODE: ShotMode = "window";
/** The daemon answers within a few seconds (a grab of about 30 ms, or a wait for one in progress). */
export const SHOT_TIMEOUT_MS = 30_000;
const AGENT_SOCKET_FILE = "agent.sock";
const DEFAULT_PILL_DIR = "/tmp/kde-agent";

export const SCREENSHOT_DESCRIPTION =
	"Take a picture of the screen, to answer a question about what is on it. mode \"window\" (the default) is the focused window; " +
	"\"monitor\" is the whole screen. If the question has a line that starts with \"Screen:\", the picture of the key press is held: " +
	"this returns that picture at once, and only once. Otherwise, or for a newer view, this takes a new picture. The picture comes back as an image.";

export interface ScreenshotDetails {
	ok: boolean;
	source: string | null;
	mode: string | null;
	ageS: number;
}

/** The daemon's socket: KDE_AGENT_SOCKET, else agent.sock in the pill directory (agentd.py pill_directory). */
export function agentSocketPath(env: NodeJS.ProcessEnv = process.env): string {
	const explicit = env.KDE_AGENT_SOCKET?.trim();
	if (explicit) return explicit;
	return join(env.KDE_AGENT_PILL_DIR?.trim() || DEFAULT_PILL_DIR, AGENT_SOCKET_FILE);
}

/** The mode the model asked for; anything but "monitor" is the window (the default). */
export function shotMode(value: unknown): ShotMode {
	return value === "monitor" ? "monitor" : DEFAULT_SHOT_MODE;
}

function connectionError(socketPath: string, err: NodeJS.ErrnoException): string {
	if (err.code === "ENOENT" || err.code === "ECONNREFUSED") return `the KDE agent is not running (no answer on ${socketPath})`;
	return `the KDE agent connection failed: ${err.message}`;
}

/**
 * One request, one reply (agentd.py Conn): a JSON object on one line each way. Rejects when the daemon is not
 * there, closes without a reply, does not answer within timeoutMs, or the signal stops the wait.
 */
export function askAgent(
	socketPath: string,
	request: Record<string, unknown>,
	timeoutMs: number,
	signal?: AbortSignal,
): Promise<Record<string, unknown>> {
	return new Promise((resolve, reject) => {
		const socket = createConnection(socketPath);
		let received = "";
		let done = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const finish = (action: () => void): void => {
			if (done) return;
			done = true;
			if (timer !== undefined) clearTimeout(timer);
			signal?.removeEventListener("abort", onAbort);
			socket.destroy();
			action();
		};
		const onAbort = (): void => finish(() => reject(new Error("the screenshot was stopped")));
		timer = setTimeout(
			() => finish(() => reject(new Error("the KDE agent did not answer in time"))),
			timeoutMs,
		);
		signal?.addEventListener("abort", onAbort, { once: true });
		if (signal?.aborted) onAbort();
		socket.setEncoding("utf8");
		socket.on("connect", () => {
			socket.write(`${JSON.stringify(request)}\n`);
		});
		socket.on("data", (chunk: string) => {
			received += chunk;
			const end = received.indexOf("\n");
			if (end < 0) return;
			const line = received.slice(0, end);
			finish(() => {
				try {
					const value: unknown = JSON.parse(line);
					if (value !== null && typeof value === "object" && !Array.isArray(value)) resolve(value as Record<string, unknown>);
					else reject(new Error("the KDE agent sent no object"));
				} catch {
					reject(new Error("the KDE agent sent a reply that is not JSON"));
				}
			});
		});
		socket.on("error", (err: NodeJS.ErrnoException) => finish(() => reject(new Error(connectionError(socketPath, err)))));
		socket.on("close", () => finish(() => reject(new Error("the KDE agent closed the connection without a reply"))));
	});
}

/** The line the model and the island read about the picture: a key press's (with its age) or a new one. */
export function screenshotText(reply: Record<string, unknown>, mode: ShotMode): string {
	const shown = typeof reply.mode === "string" ? reply.mode : mode;
	if (reply.source === "press") {
		const age = typeof reply.age_s === "number" ? Math.round(reply.age_s) : 0;
		return `Screenshot from the key press, ${age} s old (${shown}).`;
	}
	return `New screenshot (${shown}).`;
}

function failure(text: string): AgentToolResult<ScreenshotDetails> {
	return {
		content: [{ type: "text" as const, text: `ERROR: ${text}` }],
		details: { ok: false, source: null, mode: null, ageS: 0 },
		isError: true,
	};
}

/** The tool's work: ask the daemon for the picture and return it (text and image). Errors are text, never a throw. */
export async function takeScreenshot(modeArg: unknown, env: NodeJS.ProcessEnv = process.env, signal?: AbortSignal): Promise<AgentToolResult<ScreenshotDetails>> {
	const mode = shotMode(modeArg);
	let reply: Record<string, unknown>;
	try {
		reply = await askAgent(agentSocketPath(env), { cmd: "screenshot", mode }, SHOT_TIMEOUT_MS, signal);
	} catch (err) {
		return failure(err instanceof Error ? err.message : String(err));
	}
	if (reply.ok !== true || typeof reply.data !== "string") {
		return failure(typeof reply.error === "string" && reply.error !== "" ? reply.error : "the KDE agent sent no picture");
	}
	return {
		content: [
			{ type: "text" as const, text: screenshotText(reply, mode) },
			{ type: "image" as const, data: reply.data, mimeType: typeof reply.mime === "string" ? reply.mime : "image/jpeg" },
		],
		details: {
			ok: true,
			source: typeof reply.source === "string" ? reply.source : null,
			mode: typeof reply.mode === "string" ? reply.mode : mode,
			ageS: typeof reply.age_s === "number" ? reply.age_s : 0,
		},
	};
}

export function registerScreenshot(pi: ExtensionAPI, Type: TypeBox): void {
	pi.registerTool({
		name: SCREENSHOT_TOOL,
		label: "Screenshot",
		description: SCREENSHOT_DESCRIPTION,
		promptSnippet: "screenshot: a picture of the focused window, or of the whole monitor, for a question about the screen",
		parameters: Type.Object({
			mode: Type.Optional(
				StringEnum(SHOT_MODES, {
					description: "window: the focused window (the default). monitor: the whole screen.",
				}),
			),
		}),
		async execute(_toolCallId, params, signal) {
			return takeScreenshot(params.mode, process.env, signal);
		},
	});
}
