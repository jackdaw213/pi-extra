/**
 * The status pill: what Pi reports to the overlay's pill, and the clicks that come back.
 *
 * Pi side (registerPill): the turn starts and ends, thinking and text deltas, tool steps (counted on the
 * island), the remark (the text an assistant message writes before its tool calls), the desktop_script log
 * lines (via desktop-script.ts hooks). The island shows them (overlay/qml/Island.qml).
 *
 * Overlay side: overlay/pill_bridge.py runs as a child process. Node has no unix datagram
 * sockets, so the bridge owns the two sockets: JSON lines in (messages), JSON lines out (clicks).
 *
 * Clicks: Stop aborts the current turn (ctx.abort, as Esc does) and restarts the desktop REPL.
 * Pause and Resume set the operator pause that desktop_script checks before each run.
 *
 * Off by default in a terminal session. Set KDE_AGENT_PILL=on to turn it on there (index.ts
 * pillEnabled). The KDE agent's daemon owns the pill, so the agent never starts a bridge either.
 * KDE_AGENT_OVERLAY=off means no overlay, so no pill. Without the bridge file or python3 the
 * controller does nothing.
 *
 * One pill per process: subagents run in this process as child sessions, and each one loads this
 * extension again. The first session that starts owns the pill (a process-wide slot, PILL_OWNER_KEY).
 * A child session (its header names a parent session) never owns it. The owner releases the slot
 * when its session shuts down (dispose), and then the next session can claim it.
 */

import { spawn, type ChildProcess, type SpawnOptions } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** The KDE agent (KDE_AGENT_MODE=1, set by kde-agent/agent/agentd.py for its Pi process). Its daemon owns the pill. */
export function agentMode(env: NodeJS.ProcessEnv = process.env): boolean {
	return env.KDE_AGENT_MODE === "1";
}

/**
 * Whether this process's messages reach the island: the KDE agent, or a terminal session that set
 * KDE_AGENT_PILL=on. A terminal session shows nothing on the island by default.
 */
export function islandWanted(env: NodeJS.ProcessEnv = process.env): boolean {
	return agentMode(env) || env.KDE_AGENT_PILL === "on";
}

export const PILL_TEXT_CHARS = 500;
export const PILL_STEP_CHARS = 200;
export const PILL_TAKEOVER_MAX = 3600;
const PILL_EVENTS = ["stop", "pause", "resume"] as const;

export type PillEvent = (typeof PILL_EVENTS)[number];
export type PillState = "idle" | "thinking" | "acting" | "paused" | "done" | "error" | "stopped";
export type PillKind = "status" | "thinking" | "text" | "step" | "remark" | "takeover" | "clear";

/** One message for the pill (the contract is in overlay/protocol.py). */
export interface PillMessage {
	kind: PillKind;
	state?: PillState;
	text?: string;
	seconds?: number;
	source?: string;
	/** A step that is a tool call: the island counts it ("Step N"). */
	tool?: boolean;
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
	if (message.tool === true) shaped.tool = true;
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
/** A remark is at most this many characters, with "…" when it is cut (agent/mapping.py REMARK_CHARS). */
export const REMARK_CHARS = 140;
const RESULT_LINE_CHARS = 160;
const PATTERN_CHARS = 24;
const BLADEBRO = "mcp__bladebro__";
const IMAGE_FILE = /\.(png|jpe?g|webp|gif)$/i;
// A file in the shots folder (<pill dir>/shots): a screenshot of the screen, read as "Looking at the screen".
const SHOT_FILE = /(?:^|\/)shots\/[^/]+$/;
// Friendly names of the programs `host-run` starts The same table as agent/mapping.py.
const OPEN_NAMES: Record<string, string> = {
	dolphin: "Dolphin",
	kate: "Kate",
	kcalc: "KCalc",
	systemsettings: "System Settings",
	"zen-browser": "Zen Browser",
};
// The kde-agent steps: the same table as agent/mapping.py (kde_agent_step), except the search line.
const PIP_STEPS: Record<string, string> = {
	choose: "Opening picture-in-picture",
	play: "Opening picture-in-picture",
	pause: "Pausing picture-in-picture",
	resume: "Resuming picture-in-picture",
	close: "Closing picture-in-picture",
	corner: "Moving picture-in-picture",
};
const KDE_AGENT_STEPS: Record<string, string> = {
	search: "Searching videos",
	cards: "Showing cards",
	remember: "Remembering a fact",
	forget: "Forgetting a fact",
	memory: "Reading memory",
	talk: "Listening",
	ask: "Asking the agent",
	shot: "Taking a screenshot",
};
// Shell words that take a value in the next word. Options are skipped; these also skip their value.
const GREP_VALUE = ["-e", "-f", "-m", "-A", "-B", "-C", "-g", "-t", "--glob", "--type", "--include", "--exclude", "--max-count", "--context", "--regexp", "--file"];
const HEAD_VALUE = ["-n", "-c", "--lines", "--bytes"];
const FD_VALUE = ["-e", "--extension", "-t", "--type", "-x", "--exec", "-E", "--exclude", "-d", "--max-depth"];
const CURL_VALUE = ["-m", "--max-time", "--connect-timeout", "-o", "--output", "-H", "--header", "-d", "--data", "--data-raw", "-X", "--request", "-A", "--user-agent", "-u", "--user", "-w", "--write-out", "-b", "-c", "-e", "-F", "-T", "-x", "-O", "--retry"];
const SSH_VALUE = ["-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-E", "-e", "-m", "-O", "-Q", "-S", "-W", "-w"];
const SUDO_VALUE = ["-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U"];
const TIMEOUT_VALUE = ["-s", "--signal", "-k", "--kill-after"];
const ENV_ASSIGN = /^[A-Za-z_][A-Za-z0-9_]*=/;
const DURATION = /^[0-9.]+[smhd]?$/;
const REDIRECT_ALONE = /^(\d*|&)(>>?|<<?|>&|<&)$/;
const REDIRECT_ATTACHED = /^(\d*|&)[<>]/;

/** A table's entry for a key the table owns (not a property inherited from Object). */
function own(table: Record<string, string>, key: string): string | undefined {
	return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined;
}

/** Control characters and runs of spaces become one space; the text is trimmed. */
function cleanText(text: string): string {
	return text.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/ +/g, " ").trim();
}

/** The first `max` characters (code points) of a text, cleaned, with no trailing space. */
function cut(text: string, max: number): string {
	return Array.from(cleanText(text)).slice(0, max).join("").trimEnd();
}

function label(text: string): string {
	return cut(text, LABEL_CHARS);
}

/** Words of one shell segment: quoted words stay whole, the quotes go. */
function shellWords(segment: string): string[] {
	return (segment.match(/"[^"]*"|'[^']*'|\S+/g) ?? []).map((w) => w.replace(/^["']|["']$/g, ""));
}

function baseName(path: string): string {
	const trimmed = path.replace(/\/+$/, "");
	const at = trimmed.lastIndexOf("/");
	return (at >= 0 ? trimmed.slice(at + 1) : trimmed) || path;
}

/**
 * A path for a label: its base name (a folder written with "/" keeps it) and its parent folder
 * ("shots/"). Null when the path names nothing ("", "." or "./").
 */
function pathName(path: string): { name: string; parent: string } | null {
	const raw = path.trim();
	if (raw === "" || raw === "." || raw === "./") return null;
	if (/^\/+$/.test(raw)) return { name: "/", parent: "" };
	const folder = raw.endsWith("/");
	const parts = raw.replace(/\/+$/, "").replace(/^\.\//, "").split("/");
	const last = parts[parts.length - 1];
	if (last === "" || last === ".") return null;
	const up = parts.length >= 2 ? parts[parts.length - 2] : "";
	return { name: folder ? `${last}/` : last, parent: up !== "" && up !== "." ? `${up}/` : "" };
}

/** A path's text in a label: "photo.png (shots/)" with the parent, "photo.png" without; "this folder" for none. */
function place(path: string, withParent: boolean): string {
	const parts = pathName(path);
	if (!parts) return "this folder";
	return withParent && parts.parent ? `${parts.name} (${parts.parent})` : parts.name;
}

/** The label with the parent folder when it fits in LABEL_CHARS, else without it. */
function fit(make: (withParent: boolean) => string): string {
	const full = cleanText(make(true));
	return Array.from(full).length <= LABEL_CHARS ? full : label(make(false));
}

/** A label about one path: `make` gets the path's text. `nowhere` stands for a missing or empty path. */
function about(path: string | undefined, make: (where: string) => string, nowhere: string): string {
	if (path === undefined || pathName(path) === null) return label(make(nowhere));
	return fit((withParent) => make(place(path, withParent)));
}

/** The words that are not options. An option's value (from `valueOpts`) is skipped too. */
function positionals(args: string[], valueOpts: string[] = []): string[] {
	const out: string[] = [];
	for (let i = 0; i < args.length; i += 1) {
		const word = args[i];
		if (word.length > 1 && word.startsWith("-")) {
			if (valueOpts.includes(word)) i += 1;
			continue;
		}
		out.push(word);
	}
	return out;
}

/** The word after the first of `names` (an option's value), or undefined. */
function optionValue(args: string[], names: string[]): string | undefined {
	const at = args.findIndex((word) => names.includes(word));
	return at >= 0 ? args[at + 1] : undefined;
}

/** Drops the redirections (`> out.txt`, `2>&1`): an operator alone takes its target word too. */
function withoutRedirects(words: string[]): string[] {
	const out: string[] = [];
	for (let i = 0; i < words.length; i += 1) {
		if (REDIRECT_ALONE.test(words[i])) i += 1;
		else if (!REDIRECT_ATTACHED.test(words[i])) out.push(words[i]);
	}
	return out;
}

/**
 * The command words of a segment, without what the label skips: `cd`, `echo`, environment
 * assignments (VAR=1), `sudo`, `timeout N`. Null when nothing is left to describe.
 */
function commandWords(segment: string): string[] | null {
	let words = withoutRedirects(shellWords(segment));
	for (;;) {
		if (words.length === 0) return null;
		if (ENV_ASSIGN.test(words[0])) {
			words = words.slice(1);
			continue;
		}
		const head = baseName(words[0]);
		if (head === "sudo") {
			let i = 1;
			while (i < words.length && words[i].length > 1 && words[i].startsWith("-")) i += SUDO_VALUE.includes(words[i]) ? 2 : 1;
			words = words.slice(i);
			continue;
		}
		if (head === "timeout") {
			let i = 1;
			while (i < words.length && words[i].length > 1 && words[i].startsWith("-")) i += TIMEOUT_VALUE.includes(words[i]) ? 2 : 1;
			if (i < words.length && DURATION.test(words[i])) i += 1;
			words = words.slice(i);
			continue;
		}
		break;
	}
	return ["cd", "echo"].includes(baseName(words[0])) ? null : words;
}

function hostRunLabel(program: string): string {
	const name = baseName(program);
	return label(`Open ${own(OPEN_NAMES, name) ?? name}`);
}

function gitLabel(args: string[]): string {
	let sub: string | undefined;
	for (let i = 0; i < args.length; i += 1) {
		if (args[i] === "-C" || args[i] === "-c") {
			i += 1;
			continue;
		}
		if (!args[i].startsWith("-")) {
			sub = args[i];
			break;
		}
	}
	switch (sub) {
		case undefined:
			return "Running git";
		case "status":
			return "Checking git status";
		case "log":
			return "Reading git history";
		case "diff":
		case "show":
			return "Comparing changes";
		case "add":
			return "Staging changes";
		case "commit":
			return "Committing changes";
		case "worktree":
			return "Managing git worktrees";
		case "merge":
			return "Merging branches";
		case "pull":
			return "Pulling changes";
		case "push":
			return "Pushing changes";
		default:
			return label(`Running git ${sub}`);
	}
}

/** A search: `grep PATTERN PATH` (or `-e PATTERN`). The pattern is clipped; no path says "files". */
function searchLabel(args: string[]): string {
	const flagged = optionValue(args, ["-e", "--regexp"]);
	const pos = positionals(args, GREP_VALUE);
	const pattern = flagged ?? pos[0];
	const path = flagged !== undefined ? pos[0] : pos[1];
	if (pattern === undefined || pattern === "") return "Searching files";
	const shown = `"${cut(pattern, PATTERN_CHARS)}"`;
	return about(path, (where) => `Searching for ${shown} in ${where}`, "files");
}

/** Interpreters: `node --test` and `python3 -m unittest` run the tests; a script names itself. */
function interpreterLabel(args: string[]): string | undefined {
	if (args.includes("--test")) return "Running the tests";
	const module = optionValue(args, ["-m"]);
	if (module !== undefined) return module === "unittest" || module === "pytest" ? "Running the tests" : label(`Running ${baseName(module)}`);
	if (args.includes("-c") || args.includes("-e")) return "Running a script";
	const script = positionals(args)[0];
	if (script === "-") return "Running an inline script";
	return script === undefined ? undefined : label(`Running ${baseName(script)}`);
}

/** The head of a text in at most `max` characters. Cut, it ends with "…" and at a word when it can. */
function cutAtWord(text: string, max: number): string {
	const chars = Array.from(text);
	if (chars.length <= max) return text;
	let head = chars.slice(0, max - 1);
	const space = head.lastIndexOf(" ");
	if (space > 0) head = head.slice(0, space);
	return `${head.join("").trimEnd()}\u2026`;
}

/**
 * The remark of a text the model wrote before its tool calls: the last non-empty line, and the lines
 * before it while the whole still fits in REMARK_CHARS. Whitespace is collapsed; a last line that is too
 * long is cut at a word, with "…". The same rules as agent/mapping.py (remark_text).
 */
export function remarkText(text: string): string {
	const lines = text
		.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "")
		.replace(/\r/g, "\n")
		.split("\n")
		.map((line) => line.split(/\s+/).filter((word) => word !== "").join(" "))
		.filter((line) => line !== "");
	let picked = "";
	for (let i = lines.length - 1; i >= 0; i -= 1) {
		const candidate = picked === "" ? lines[i] : `${lines[i]} ${picked}`;
		if (Array.from(candidate).length > REMARK_CHARS) break;
		picked = candidate;
	}
	if (picked !== "" || lines.length === 0) return picked;
	return cutAtWord(lines[lines.length - 1], REMARK_CHARS);
}

/**
 * The remark of a finished assistant message that has text AND a tool call; "" for any other message
 * (a message with no tool call is the final answer). Only its text blocks count, not its thinking.
 */
export function remarkFromMessage(message: unknown): string {
	if (!message || typeof message !== "object") return "";
	const m = message as { role?: unknown; content?: unknown };
	if (m.role !== "assistant" || !Array.isArray(m.content)) return "";
	const blocks = m.content as Array<{ type?: unknown; text?: unknown } | null>;
	if (!blocks.some((b) => !!b && typeof b === "object" && b.type === "toolCall")) return "";
	const texts = blocks
		.filter((b): b is { type: string; text: string } => !!b && typeof b === "object" && b.type === "text" && typeof b.text === "string")
		.map((b) => b.text);
	return remarkText(texts.join("\n"));
}

/** The label of one command (its first word is the program), or undefined when no rule names it. */
function namedCommand(words: string[]): string | undefined {
	const prog = baseName(words[0]);
	const args = words.slice(1);
	const pos = positionals(args);
	if (prog === "host-run" && words.length > 1) return hostRunLabel(words[1]);
	if (prog === "yt-dlp" && args.some((w) => w.startsWith("ytsearch"))) return "Searching videos";
	switch (prog) {
		case "ls":
			return about(pos[0], (where) => `Listing files in ${where}`, "this folder");
		case "cat":
		case "less":
		case "more":
			return about(pos[0], (where) => `Reading ${where}`, "a file");
		case "head":
		case "tail":
			if (args.some((w) => w.startsWith("--pid")) || args.includes("/dev/null")) return "Waiting for a process";
			return about(positionals(args, HEAD_VALUE)[0], (where) => `Reading ${where}`, "a file");
		case "grep":
		case "rg":
			return searchLabel(args);
		case "find":
			return about(args[0] !== undefined && !args[0].startsWith("-") ? args[0] : undefined, (where) => `Finding files in ${where}`, "this folder");
		case "fd": {
			const fdPos = positionals(args, FD_VALUE);
			return about(fdPos.length >= 2 ? fdPos[fdPos.length - 1] : undefined, (where) => `Finding files in ${where}`, "this folder");
		}
		case "mv":
		case "cp": {
			if (pos.length < 2) return undefined;
			const dest = pos[pos.length - 1];
			if (pos.length > 2) return fit((wp) => `${prog === "mv" ? "Moving" : "Copying"} files to ${place(dest, wp)}`);
			const verb = prog === "mv" ? "Renaming" : "Copying";
			return fit((wp) => `${verb} ${place(pos[0], wp)} to ${place(dest, wp)}`);
		}
		case "rm":
			if (pos.length === 0) return undefined;
			return pos.length === 1 ? fit((wp) => `Deleting ${place(pos[0], wp)}`) : label(`Deleting ${pos.length} items`);
		case "mkdir":
			return pos.length > 0 ? fit((wp) => `Creating folder ${place(pos[0], wp)}`) : undefined;
		case "touch":
			return pos.length > 0 ? fit((wp) => `Creating file ${place(pos[0], wp)}`) : undefined;
		case "git":
			return gitLabel(args);
		case "npm": {
			if (pos[0] === "test" || pos[0] === "t" || (pos[0] === "run" && (pos[1] ?? "").startsWith("test"))) return "Running the tests";
			if (pos[0] === "install" || pos[0] === "i" || pos[0] === "ci") return "Installing packages";
			return undefined;
		}
		case "pytest":
			return "Running the tests";
		case "node":
		case "python3":
		case "python":
		case "bash":
		case "sh":
		case "zsh":
			return interpreterLabel(args);
		case "curl":
		case "wget": {
			const url = args.find((w) => /^https?:\/\//i.test(w)) ?? positionals(args, CURL_VALUE).find((w) => /[.:/]/.test(w));
			const target = url && !url.includes("://") ? `https://${url}` : url;
			const host = siteHost(target);
			return host ? label(`Fetching ${host}`) : "Fetching a page";
		}
		case "ssh": {
			const target = positionals(args, SSH_VALUE)[0];
			return target ? label(`Connecting to ${target.split("@").pop()}`) : "Connecting to a server";
		}
		case "sleep":
			return "Waiting";
		case "systemctl":
			return "Checking services";
		case "journalctl":
			return "Reading system logs";
		case "pgrep":
		case "ps":
			return "Checking processes";
		case "df":
		case "du":
			return "Checking disk space";
		default:
			return undefined;
	}
}

/** The kde-agent step of a command, as agent/mapping.py's kde_agent_step; null when it is not one. */
export function kdeAgentLabel(command: string): string | null {
	for (const line of command.split("\n")) {
		if (!line.includes("kde-agent")) continue;
		const words = shellWords(line);
		const at = words.findIndex((word) => baseName(word) === "kde-agent");
		if (at < 0) continue;
		const rest = words.slice(at + 1);
		if (rest.length === 0) return null;
		const [sub, ...args] = rest;
		if (sub === "search") {
			const query = args.filter((w) => !w.startsWith("-") && !/^\d+$/.test(w)).join(" ");
			return query ? label(`Searching videos: ${query}`) : "Searching videos";
		}
		if (sub === "pip" && args.length > 0) return own(PIP_STEPS, args[0]) ?? "Picture-in-picture";
		return own(KDE_AGENT_STEPS, sub) ?? null;
	}
	return null;
}

/**
 * The label of a bash command: the first segment (of &&, ||, ;, | and lines) that is not skipped.
 * It describes what the command does and on what. A command no rule names runs "<program> <arg>".
 */
export function bashLabel(command: string): string {
	const kde = kdeAgentLabel(command);
	if (kde !== null) return kde;
	for (const segment of command.split(/&&|\|\||;|\||\n/)) {
		const words = commandWords(segment);
		if (!words) continue;
		const named = namedCommand(words);
		if (named !== undefined) return named;
		const first = positionals(words.slice(1)).find((w) => !/^[0-9.]+$/.test(w) && w !== "-");
		const prog = baseName(words[0]);
		return label(first === undefined ? `Running ${prog}` : `Running ${prog} ${baseName(first)}`);
	}
	return "Running a command";
}

/** The host of a web address without "www.", or "" when it has none. */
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

/** A string argument, trimmed; "" for anything else. */
function text(value: unknown): string {
	return typeof value === "string" ? value.trim() : "";
}

/** The first non-empty string of a list argument, or "". */
function firstText(value: unknown): string {
	if (!Array.isArray(value)) return "";
	return value.map(text).find((t) => t !== "") ?? "";
}

/** A tool name nobody wrote a rule for, as words: "get_subagent_result" is "Get subagent result". */
function humanize(name: string): string {
	const words = name.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_\-\s]+/g, " ").trim().toLowerCase();
	if (words === "") return "Using a tool";
	return label(words.charAt(0).toUpperCase() + words.slice(1));
}

/**
 * The short action label of one tool call: what the status
 * pill's step line says while the tool runs. The same rules as agent/mapping.py (tool_label).
 */
export function toolLabel(toolName: string, args: unknown): string {
	const a = args && typeof args === "object" ? (args as Record<string, unknown>) : {};
	if (toolName === "bash") return typeof a.command === "string" ? bashLabel(a.command) : "Running a command";
	if (toolName.startsWith(BLADEBRO)) return browserLabel(toolName.slice(BLADEBRO.length), a);
	// The server prefix of an MCP tool (mcp__pi__todo) is not part of its name.
	const name = toolName.replace(/^mcp__[A-Za-z0-9-]+__/, "");
	if (name === "read" || name === "edit" || name === "write") {
		const path = text(a.path);
		if (path === "") return { read: "Reading a file", edit: "Editing a file", write: "Writing a file" }[name];
		if (name === "read" && SHOT_FILE.test(path)) return "Looking at the screen";
		if (IMAGE_FILE.test(path)) return about(path, (where) => `Looking at image ${where}`, "an image");
		const verb = { read: "Reading", edit: "Editing", write: "Writing" }[name];
		return about(path, (where) => `${verb} ${where}`, "a file");
	}
	if (name === "grep") {
		const pattern = text(a.pattern);
		if (pattern === "") return "Searching files";
		return about(text(a.path), (where) => `Searching for "${cut(pattern, PATTERN_CHARS)}" in ${where}`, "files");
	}
	if (name === "find") {
		const pattern = text(a.pattern);
		const path = text(a.path);
		if (pattern === "") return about(path, (where) => `Finding files in ${where}`, "this folder");
		return about(path, (where) => `Finding files "${cut(pattern, PATTERN_CHARS)}" in ${where}`, "this folder");
	}
	if (name === "ls") return about(text(a.path), (where) => `Listing ${where}`, "files");
	if (name === "desktop_script") {
		const what = text(a.label);
		if (what !== "") return label(what);
		const window = firstText(a.windows);
		return window !== "" ? label(`Working in ${window}`) : "Using the desktop";
	}
	if (name === "Agent") {
		const description = text(a.description);
		return description !== "" ? label(`Starting helper: ${description}`) : "Starting a helper";
	}
	if (name === "get_subagent_result") {
		const agent = text(a.agent_id);
		return agent !== "" ? label(`Waiting for helper ${cut(agent, PATTERN_CHARS)}`) : "Waiting for a helper";
	}
	if (name === "screenshot") return "Looking at the screen";
	if (name === "steer_subagent") return "Steering a helper";
	if (name === "list_subagents") return "Checking helpers";
	if (name === "SubagentWorkflow") return "Running a workflow";
	if (name === "codemode") return "Running a tool script";
	if (name === "todo") return "Updating the task list";
	if (name === "ask_user_question") return "Asking you a question";
	if (name === "web_search") {
		const query = text(a.query) || firstText(a.queries);
		return query !== "" ? label(`Searching the web: ${query}`) : "Searching the web";
	}
	if (name === "fetch_content" || name === "web_extract") {
		const host = siteHost(text(a.url) || firstText(a.urls));
		return host !== "" ? label(`Reading ${host}`) : "Reading a page";
	}
	return humanize(name);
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
	/** False when KDE_AGENT_OVERLAY=off. */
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
	/** A finished assistant message: its text before a tool call is a remark (no tool call, no remark). */
	messageEnded(message: unknown): void;
	/** A takeover countdown (seconds > 0), or its end (0). */
	takeover(seconds: number): void;
	turnSettled(aborted: boolean): void;
	dispose(): void;
}

interface AbortableContext {
	abort?: () => void;
}

/** The process-wide slot of the pill's owner: the token of the one registerPill call that owns it. */
export const PILL_OWNER_KEY = Symbol.for("kde-agent.pill-owner");

/** True for a child session: a subagent's header names the session that started it. Never throws. */
export function isChildSession(ctx: unknown): boolean {
	try {
		const manager = (ctx as { sessionManager?: { getHeader?: () => { parentSession?: unknown } | undefined } } | null | undefined)?.sessionManager;
		return Boolean(manager?.getHeader?.()?.parentSession);
	} catch {
		return false;
	}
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
	// This registration's identity in the process-wide slot. Only the owner starts a bridge client.
	const token = {};
	let client: PillClient | null = null;
	let childSession = false;
	let released = false;
	const slot = globalThis as unknown as Record<symbol, unknown>;

	/** Whether this registration owns the pill now. The first non-child session claims a free slot. */
	const owns = (): boolean => {
		if (!active || released || childSession) return false;
		if (slot[PILL_OWNER_KEY] === undefined) slot[PILL_OWNER_KEY] = token;
		return slot[PILL_OWNER_KEY] === token;
	};
	const send = (message: PillMessage): void => {
		if (!owns()) return;
		client ??= new PillClient({
			python: options.python ?? "python3",
			bridge: options.bridge as string,
			env: options.env,
			onEvent: (event) => handleClick(event),
			spawnFn: options.spawnFn,
		});
		client.send(message);
	};
	const status = (state: PillState, text?: string): void => {
		send(text === undefined ? { kind: "status", state } : { kind: "status", state, text });
	};
	/** Remember a child session from its context (the handlers pass theirs in). */
	const noteSession = (ctx: unknown): void => {
		if (isChildSession(ctx)) childSession = true;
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
			send({ kind: "step", text, tool: true });
		},
		messageEnded(message) {
			const remark = remarkFromMessage(message);
			if (remark !== "") send({ kind: "remark", text: remark });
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
			released = true;
			if (slot[PILL_OWNER_KEY] === token) delete slot[PILL_OWNER_KEY];
			client?.dispose();
			client = null;
		},
	};

	pi.on("session_start", async (_event, ctx) => {
		noteSession(ctx);
		owns();
	});
	pi.on("agent_start", async (_event, ctx) => {
		noteSession(ctx);
		lastCtx = ctx as AbortableContext;
		controller.turnStarted();
	});
	pi.on("message_update", async (event, ctx) => {
		noteSession(ctx);
		const update = (event as { assistantMessageEvent?: { type?: string; delta?: string } }).assistantMessageEvent;
		if (update?.type === "thinking_delta") controller.thinking(update.delta ?? "");
		else if (update?.type === "text_delta") controller.text(update.delta ?? "");
	});
	pi.on("message_end", async (event, ctx) => {
		noteSession(ctx);
		controller.messageEnded((event as { message?: unknown }).message);
	});
	pi.on("tool_execution_start", async (event, ctx) => {
		noteSession(ctx);
		const e = event as { toolName: string; args?: unknown; toolCallId?: string };
		controller.toolStarted(e.toolName, e.args, e.toolCallId);
	});
	pi.on("tool_execution_end", async (event, ctx) => {
		noteSession(ctx);
		const e = event as { toolName: string; isError?: boolean; toolCallId?: string; result?: unknown };
		controller.toolEnded(e.toolName, e.isError !== true, e.toolCallId, e.result);
	});
	pi.on("agent_settled", async (event, ctx) => {
		noteSession(ctx);
		lastCtx = ctx as AbortableContext;
		controller.turnSettled(Boolean((event as { aborted?: boolean }).aborted));
	});

	return controller;
}
