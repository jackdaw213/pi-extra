/**
 * kde-agent — desktop and game control helpers for pi.
 *
 * Part 1: make computer-use-linux (npm:@avifen/computer-use-linux) work in the
 * read-only sandbox on KDE Plasma. The extension writes a launcher script and
 * points COMPUTER_USE_LINUX_BIN at it. Only the computer-use-linux process
 * gets the changed environment; the pi process keeps its own.
 *
 * The launcher fixes two problems:
 *
 * 1. Runtime dir. computer-use-linux keeps its capture lock, indicator socket
 *    and virtual-pen lock in $XDG_RUNTIME_DIR. /run/user/<uid> is read-only in
 *    the sandbox, so every screenshot failed ("could not open indicator
 *    capture lock"). When $XDG_RUNTIME_DIR is not writable, the launcher uses
 *    ~/.cache/kde-agent/runtime (0700) and makes WAYLAND_DISPLAY absolute,
 *    so the Wayland connection still finds the real socket.
 *
 * 2. Screenshots. On KDE the package captures through the desktop portal,
 *    which writes every capture to ~/Pictures/Screenshot_*.png; the sandbox
 *    cannot delete those. The package has no Spectacle backend. Its only
 *    pluggable external program is `gnome-screenshot -f <path>`, so a shim
 *    with that name runs Spectacle (KDE's screenshot tool, trusted by KWin)
 *    straight into the temp path. Spectacle gets its own config dir, so a
 *    capture never goes to the user's clipboard.
 *
 * 3. KDE dialogs. computer-use-linux runs kreadconfig6 (KWin tablet check).
 *    With a read-only ~/.config that opens a blocking "not writable" dialog.
 *    The launcher execs the binary through bin/kde-run, so every KDE program
 *    it starts writes config to /tmp/kde-agent/kde-xdg instead.
 *
 * 4. Portal dialogs. Every new computer-use-linux process asked "Allow remote
 *    control?" again. The launcher sets COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP=1
 *    and keeps the restore token in ~/.cache/kde-agent/state.
 *
 * 5. Keyboard without the portal. When python3, input/eis.py and bin/ydotool
 *    exist, the launcher starts the KWin EIS input daemon (input/eis.py ensure),
 *    puts bin/ydotool first on PATH, points YDOTOOL_SOCKET at the daemon's
 *    socket and forces the ydotool keyboard route. The daemon sends the input
 *    through KWin's EIS interface, which shows no "Allow remote control?" dialog.
 *    When the daemon does not start, the launcher keeps the portal route.
 *
 * 6. On-screen overlay. The launcher points COMPUTER_USE_LINUX_INDICATOR_BIN at
 * overlay/overlay-indicator (a PySide6 + QML program: the same indicator protocol,
 * plus the Pi status pill). Not on GNOME, which has no layer-shell, and only when
 * PySide6 imports. The upstream indicator stays otherwise.
 *
 * Opt-outs: KDE_AGENT_LAUNCHER=off (no launcher at all),
 * KDE_AGENT_SCREENSHOT=portal (keep the portal route), KDE_AGENT_EIS=off
 * (keep the portal keyboard), KDE_AGENT_OVERLAY=off (keep the upstream
 * indicator, no pill). A COMPUTER_USE_LINUX_BIN, COMPUTER_USE_LINUX_INDICATOR_BIN
 * or COMPUTER_USE_LINUX_SCREENSHOT_BACKEND that is already set wins.
 *
 * Part 2: the desktop_script tool. The model writes one JavaScript plan; it
 * runs in the computer-use-linux REPL (desktop-script.ts). See README.
 *
 * Part 3: the takeover pause. When the operator uses the input during a run, the
 * run waits. The idle watch (input/idlewatch.c, built here at load), the watcher
 * (input/takeover.py, started here and before each run) and the REPL channel
 * (input/repl-channel-preload.mjs, through the node wrapper set in the launcher).
 * See takeover-setup.ts and the README section "Takeover pause".
 * Part 4: the status pill (pill.ts). Pi's thinking, tool steps and the desktop
 * script log feed the overlay's pill; its Stop and Pause buttons come back here.
 * Off by default in a terminal session: a terminal Pi does not drive the island or
 * take pill-events.sock over. Set KDE_AGENT_PILL=on to turn it on for one session.
 * The overlay still runs as the computer-use-linux indicator (cursor and halo).
 *
 * Part 5: the KDE agent (KDE_AGENT_MODE=1, set by kde-agent/agent/agentd.py). The daemon
 * owns the pill then: it feeds pill.sock from the RPC events and takes the clicks and the ask
 * field on pill-events.sock. So this extension starts no pill bridge (a second bridge would take
 * pill-events.sock over). Everything else is the same. See README "KDE agent".
 * The screenshot tool (screenshot.ts) asks the daemon for the picture of the last key press, or a new one
 * (over KDE_AGENT_SOCKET, which the daemon sets). It is in the agent's tool list (agent/pi_command.py).
 * It is registered only in the KDE agent (KDE_AGENT_MODE=1): a terminal session has no daemon.
 */

import { accessSync, chmodSync, constants, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { registerDesktopScript, setOperatorPause } from "./desktop-script.ts";
import type { WatchStatus } from "./desktop-script.ts";
import { buildIdlewatch, ensureTakeoverWatch, findNode, isExecutable, nodeReplScript, writeNodeRepl } from "./takeover-setup.ts";
import { agentMode, registerPill } from "./pill.ts";
import { registerScreenshot } from "./screenshot.ts";

const CACHE_DIR = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "kde-agent");
const BIN_DIR = join(CACHE_DIR, "bin");
const SHIM_DIR = join(CACHE_DIR, "shim");
const RUNTIME_DIR = join(CACHE_DIR, "runtime");
const STATE_DIR = join(CACHE_DIR, "state");
const SPECTACLE_CONFIG_DIR = join(CACHE_DIR, "spectacle-config");
// The takeover pause (see README): the idle watch binary, its build folder, and the node
// wrapper that gives the REPL worker the takeover channel.
const IDLEWATCH_BIN = join(BIN_DIR, "idlewatch");
const IDLEWATCH_BUILD_DIR = join(CACHE_DIR, "build", "idlewatch");
const NODE_REPL = join(BIN_DIR, "node-repl");
// The input daemon (input/eis.py) keeps its state here, and serves this socket.
// Same value as STATE_DIR and DEFAULT_YDOTOOLD_SOCKET in eis.py.
const EIS_STATE_DIR = "/tmp/kde-agent";
const YDOTOOL_SOCKET = join(EIS_STATE_DIR, ".ydotool_socket");

const AGENT_DIR = process.env.PI_CODING_AGENT_DIR?.trim() || join(homedir(), ".pi", "agent");
const PACKAGE_BIN_DIR = join(AGENT_DIR, "npm", "node_modules", "@avifen", "computer-use-linux", "npm", "bin");
const REAL_BINARY = join(PACKAGE_BIN_DIR, `computer-use-linux-${process.platform}-${process.arch}`);

// A file of this folder, such as bin/kde-run. The agent-dir symlink covers compiled
// Pi-Bolt, where import.meta.url does not point at the source tree.
function findKdeAgentFile(relPath: string, usable: (path: string) => boolean): string | null {
	const candidates: string[] = [join(AGENT_DIR, "extensions", "kde-agent", relPath)];
	try {
		candidates.unshift(fileURLToPath(new URL(`./${relPath}`, import.meta.url)));
	} catch {}
	return candidates.find(usable) ?? null;
}

function findKdeRun(): string | null {
	return findKdeAgentFile("bin/kde-run", isExecutableFile);
}

/** The EIS route's files: the daemon (input/eis.py) and the bin/ydotool client. */
export interface EisRoute {
	py: string;
	binDir: string;
}

function eisRoute(): EisRoute | null {
	if (process.env.KDE_AGENT_EIS === "off") return null;
	const py = findKdeAgentFile("input/eis.py", isFile);
	const shim = findKdeAgentFile("bin/ydotool", isExecutableFile);
	if (!py || !shim || !onPath("python3")) return null;
	return { py, binDir: dirname(shim) };
}

function onPath(name: string): boolean {
	return (process.env.PATH ?? "").split(":").some((dir) => dir !== "" && isExecutableFile(join(dir, name)));
}

const SPECTACLE_RC = "[General]\nclipboardGroup=PostScreenshotDoNothing\n";

// Called by computer-use-linux as: gnome-screenshot [-w] -f <path>
const SCREENSHOT_SHIM = `#!/bin/sh
# kde-agent: gnome-screenshot interface, Spectacle capture. Written by
# pi-extra/kde-agent/index.ts; edits here are overwritten.
out=""
mode="-f"
while [ $# -gt 0 ]; do
  case "$1" in
    -f|--file) out="$2"; shift 2 ;;
    --file=*) out="\${1#--file=}"; shift ;;
    -w|--window) mode="-a"; shift ;;
    *) shift ;;
  esac
done
[ -n "$out" ] || { echo "gnome-screenshot shim: missing -f <path>" >&2; exit 2; }
XDG_CONFIG_HOME="${SPECTACLE_CONFIG_DIR}" timeout 15 spectacle -i -b -n "$mode" -o "$out" >/dev/null 2>&1
code=$?
[ -s "$out" ] || { echo "gnome-screenshot shim: spectacle wrote no file (exit $code)" >&2; exit 1; }
exit 0
`;

// The EIS block: start the input daemon (or find it running) and, only when its
// ydotool socket answers, route keyboard input through it. A failed start keeps
// the portal route, so input still works and the message says why.
function eisBlock(eis: EisRoute): string {
	return `# KWin EIS route: keyboard input goes through the kde-agent input daemon
# (input/eis.py), not the RemoteDesktop portal, so no "Allow remote control?"
# dialog. The daemon serves a ydotool-compatible socket; bin/ydotool is the client.
# KDE_AGENT_EIS=off keeps the portal route.
if [ "\${KDE_AGENT_EIS:-on}" != off ] && [ -f "${eis.py}" ] && command -v python3 >/dev/null 2>&1; then
  if eisreply=$(timeout 25 python3 "${eis.py}" ensure --ydotoold-socket "${YDOTOOL_SOCKET}" 2>/dev/null); then
    export PATH="${eis.binDir}:$PATH"
    export YDOTOOL_SOCKET="${YDOTOOL_SOCKET}"
    export KDE_AGENT_EIS_PY="${eis.py}"
    export COMPUTER_USE_LINUX_FORCE_YDOTOOL_KEYBOARD=1
  else
    echo "kde-agent: input daemon not ready, keyboard input uses the portal: $eisreply" >&2
  fi
fi
`;
}

// The indicator line. With the overlay: it wins, except on GNOME (no layer-shell) and
// when PySide6 does not import; then the upstream indicator is used, as before.
function indicatorBlock(overlay: string | null): string {
	const upstream = `[ ! -x "$pkg/computer-use-linux-indicator" ] || export COMPUTER_USE_LINUX_INDICATOR_BIN="$pkg/computer-use-linux-indicator"`;
	if (!overlay) return `[ -n "$COMPUTER_USE_LINUX_INDICATOR_BIN" ] || ${upstream}\n`;
	return `if [ -z "$COMPUTER_USE_LINUX_INDICATOR_BIN" ]; then
  case ":$XDG_CURRENT_DESKTOP:" in
    *:GNOME:*) ${upstream} ;;
    *) if [ -x "${overlay}" ] && python3 -c 'import PySide6.QtQml' >/dev/null 2>&1; then
         export COMPUTER_USE_LINUX_INDICATOR_BIN="${overlay}"
       else
         ${upstream}
       fi ;;
  esac
fi
`;
}

export function launcherScript(spectacleShim: boolean, kdeRun: string | null, eis: EisRoute | null = null, overlay: string | null = null, nodeRepl: string | null = null): string {
	return `#!/bin/sh
# kde-agent: computer-use-linux launcher. Written by
# pi-extra/kde-agent/index.ts; edits here are overwritten.
pkg="${PACKAGE_BIN_DIR}"
${indicatorBlock(overlay)}[ -n "$COMPUTER_USE_LINUX_COSMIC_HELPER" ] || [ ! -x "$pkg/computer-use-linux-cosmic" ] || export COMPUTER_USE_LINUX_COSMIC_HELPER="$pkg/computer-use-linux-cosmic"
${nodeRepl ? `# The takeover pause: the REPL worker runs under this node wrapper (channel to the watcher).\n[ -n "$COMPUTER_USE_LINUX_NODE_BIN" ] || [ ! -x "${nodeRepl}" ] || export COMPUTER_USE_LINUX_NODE_BIN="${nodeRepl}"\n` : ""}# Remember the RemoteDesktop portal grant across processes (one dialog, not
# one per pi session). The restore token lives in $XDG_STATE_HOME, mode 0600.
export COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP="\${COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP:-1}"
if [ ! -w "\${XDG_STATE_HOME:-$HOME/.local/state}" ]; then
  mkdir -p -m 700 "${STATE_DIR}"
  export XDG_STATE_HOME="${STATE_DIR}"
fi
if [ -z "$XDG_RUNTIME_DIR" ] || [ ! -w "$XDG_RUNTIME_DIR" ]; then
  case "$WAYLAND_DISPLAY" in
    /*|"") ;;
    *) [ -z "$XDG_RUNTIME_DIR" ] || export WAYLAND_DISPLAY="$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ;;
  esac
  mkdir -p -m 700 "${RUNTIME_DIR}"
  export XDG_RUNTIME_DIR="${RUNTIME_DIR}"
fi
${
	spectacleShim
		? `if [ -z "$COMPUTER_USE_LINUX_SCREENSHOT_BACKEND" ] && command -v spectacle >/dev/null 2>&1; then
  export PATH="${SHIM_DIR}:$PATH"
  export COMPUTER_USE_LINUX_SCREENSHOT_BACKEND=gnome-screenshot
fi
`
		: ""
}${eis ? eisBlock(eis) : ""}exec ${kdeRun ? `"${kdeRun}" ` : ""}"${REAL_BINARY}" "$@"
`;
}

function writeIfChanged(path: string, content: string, mode?: number): void {
	let current: string | null = null;
	try {
		current = readFileSync(path, "utf8");
	} catch {}
	if (current !== content) writeFileSync(path, content);
	if (mode !== undefined) chmodSync(path, mode);
}

function isFile(path: string): boolean {
	try {
		return statSync(path).isFile();
	} catch {
		return false;
	}
}

function isExecutableFile(path: string): boolean {
	try {
		if (!statSync(path).isFile()) return false;
		accessSync(path, constants.X_OK);
		return true;
	} catch {
		return false;
	}
}

/** The overlay wrapper (overlay/overlay-indicator), unless KDE_AGENT_OVERLAY=off. */
export function overlayIndicator(): string | null {
	if (process.env.KDE_AGENT_OVERLAY === "off") return null;
	return findKdeAgentFile("overlay/overlay-indicator", isExecutableFile);
}

function setupLauncher(nodeRepl: string | null): void {
	if (process.env.KDE_AGENT_LAUNCHER === "off") return;
	if (process.env.COMPUTER_USE_LINUX_BIN?.trim()) return; // user choice wins
	if (!isExecutableFile(REAL_BINARY)) return; // package or its binary missing
	const kde = process.env.XDG_CURRENT_DESKTOP?.split(":").includes("KDE") === true;
	const spectacleShim = kde && process.env.KDE_AGENT_SCREENSHOT !== "portal";
	const launcher = join(BIN_DIR, "computer-use-linux");
	try {
		mkdirSync(BIN_DIR, { recursive: true });
		if (spectacleShim) {
			mkdirSync(SHIM_DIR, { recursive: true });
			mkdirSync(SPECTACLE_CONFIG_DIR, { recursive: true });
			writeIfChanged(join(SPECTACLE_CONFIG_DIR, "spectaclerc"), SPECTACLE_RC);
			writeIfChanged(join(SHIM_DIR, "gnome-screenshot"), SCREENSHOT_SHIM, 0o755);
		}
		writeIfChanged(launcher, launcherScript(spectacleShim, findKdeRun(), eisRoute(), overlayIndicator(), nodeRepl), 0o755);
	} catch {
		return; // leave the package defaults in place
	}
	process.env.COMPUTER_USE_LINUX_BIN = launcher;
}

export interface TakeoverSetup {
	/** The node wrapper for the REPL worker, or null when the channel is off. */
	nodeRepl: string | null;
	/** Starts the watcher before a desktop_script run; undefined when the pause is off. */
	ensureWatch?: () => Promise<WatchStatus>;
}

/**
 * The takeover pause at load: build input/idlewatch when it is missing or older than
 * its source, write the node wrapper, and start the watcher. Each step fails soft, and
 * says why on stderr. KDE_AGENT_TAKEOVER=off turns the whole pause off.
 */
/**
 * Whether the takeover pause is wanted in this process. The REPL channel comes from the
 * launcher, so without it (launcher off, or the user's own COMPUTER_USE_LINUX_BIN) there is
 * nothing to build or start. Our own launcher in COMPUTER_USE_LINUX_BIN, left by an earlier
 * load in this process (/reload), is not the user's choice.
 */
export function takeoverWanted(env: NodeJS.ProcessEnv, ownLauncher: string = join(BIN_DIR, "computer-use-linux")): boolean {
	if (env.KDE_AGENT_TAKEOVER === "off" || env.KDE_AGENT_LAUNCHER === "off") return false;
	const bin = env.COMPUTER_USE_LINUX_BIN?.trim() ?? "";
	return bin === "" || bin === ownLauncher;
}

export function setupTakeover(): TakeoverSetup {
	if (!takeoverWanted(process.env)) return { nodeRepl: null };
	const source = findKdeAgentFile("input/idlewatch.c", isFile);
	const preload = findKdeAgentFile("input/repl-channel-preload.mjs", isFile);
	const watcher = findKdeAgentFile("input/takeover.py", isFile);
	const python = onPath("python3") ? "python3" : null;

	let built: { ok: true } | { ok: false; error: string } = { ok: false, error: "input/idlewatch.c not found" };
	if (source) {
		const result = buildIdlewatch({ source, binary: IDLEWATCH_BIN, buildDir: IDLEWATCH_BUILD_DIR });
		built = result.ok ? { ok: true } : { ok: false, error: result.error };
	}
	if (!built.ok) process.stderr.write(`kde-agent: idlewatch not built: ${built.error}. The takeover pause is off.\n`);

	let nodeRepl: string | null = null;
	const node = findNode(process.execPath, process.env.PATH);
	if (preload && node && writeNodeRepl(NODE_REPL, nodeReplScript({ node, preload, stateDir: EIS_STATE_DIR }))) {
		nodeRepl = NODE_REPL;
	} else if (!node) {
		process.stderr.write("kde-agent: no node binary found for the REPL channel. The takeover pause is off.\n");
	}
	if (!python || !watcher) {
		process.stderr.write(`kde-agent: takeover watcher not available (${!python ? "python3 not on PATH" : "input/takeover.py not found"}). The takeover pause is off.\n`);
		return { nodeRepl };
	}
	const ensureWatch = (): Promise<WatchStatus> => {
		if (!built.ok) return Promise.resolve({ ok: false, error: `idlewatch is not built (${built.error})` });
		return ensureTakeoverWatch({ python, script: watcher, binary: IDLEWATCH_BIN });
	};
	if (built.ok) void ensureWatch(); // start it now, so the first desktop_script run finds it up
	return { nodeRepl, ensureWatch };
}

export { agentMode };

/**
 * Whether this extension starts the pill bridge. Off by default: a terminal session needs
 * KDE_AGENT_PILL=on. Never in the KDE agent, where the daemon feeds the pill (Part 5 above),
 * and never with the overlay off.
 */
export function pillEnabled(env: NodeJS.ProcessEnv, overlay: string | null): boolean {
	return overlay !== null && env.KDE_AGENT_PILL === "on" && !agentMode(env);
}

export default function (pi: ExtensionAPI) {
	// computer-use-linux reads COMPUTER_USE_LINUX_BIN when its first tool call
	// starts the desktop process, so setting it at load time is early enough.
	const takeover = setupTakeover();
	setupLauncher(takeover.nodeRepl);
	const pill = registerPill(pi, {
		bridge: findKdeAgentFile("overlay/pill_bridge.py", isFile),
		enabled: pillEnabled(process.env, overlayIndicator()),
		host: {
			// Stop: end the turn, restart the desktop REPL.
			resetDesktop: (reason) => control.reset(reason),
			// Pause: refuse new runs and set the takeover flag file, so a running script waits too.
			setPause: (paused) => setOperatorPause(paused),
		},
	});
	const control = registerDesktopScript(pi, Type, {
		ensureWatch: takeover.ensureWatch,
		onStep: (text) => pill.step(text),
		onShutdown: () => pill.dispose(),
	});
	// Only the KDE agent has the daemon that holds the key-press picture; a terminal Pi has no use for it.
	if (agentMode()) registerScreenshot(pi, Type);
}
