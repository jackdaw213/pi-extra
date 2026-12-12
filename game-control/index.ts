/**
 * game-control — desktop and game control helpers for pi.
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
 *    ~/.cache/game-control/runtime (0700) and makes WAYLAND_DISPLAY absolute,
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
 *    it starts writes config to /tmp/game-control/kde-xdg instead.
 *
 * 4. Portal dialogs. Every new computer-use-linux process asked "Allow remote
 *    control?" again. The launcher sets COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP=1
 *    and keeps the restore token in ~/.cache/game-control/state.
 *
 * 5. Keyboard without the portal. When python3, input/eis.py and bin/ydotool
 *    exist, the launcher starts the KWin EIS input daemon (input/eis.py ensure),
 *    puts bin/ydotool first on PATH, points YDOTOOL_SOCKET at the daemon's
 *    socket and forces the ydotool keyboard route. The daemon sends the input
 *    through KWin's EIS interface, which shows no "Allow remote control?" dialog.
 *    When the daemon does not start, the launcher keeps the portal route.
 *
 * Opt-outs: GAME_CONTROL_LAUNCHER=off (no launcher at all),
 * GAME_CONTROL_SCREENSHOT=portal (keep the portal route), GAME_CONTROL_EIS=off
 * (keep the portal keyboard). A COMPUTER_USE_LINUX_BIN or
 * COMPUTER_USE_LINUX_SCREENSHOT_BACKEND that is already set wins.
 *
 * Part 2: the desktop_script tool. The model writes one JavaScript plan; it
 * runs in the computer-use-linux REPL (desktop-script.ts). See README.
 */

import { accessSync, chmodSync, constants, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { registerDesktopScript } from "./desktop-script.ts";

const CACHE_DIR = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "game-control");
const BIN_DIR = join(CACHE_DIR, "bin");
const SHIM_DIR = join(CACHE_DIR, "shim");
const RUNTIME_DIR = join(CACHE_DIR, "runtime");
const STATE_DIR = join(CACHE_DIR, "state");
const SPECTACLE_CONFIG_DIR = join(CACHE_DIR, "spectacle-config");
// The input daemon (input/eis.py) keeps its state here, and serves this socket.
// Same value as STATE_DIR and DEFAULT_YDOTOOLD_SOCKET in eis.py.
const EIS_STATE_DIR = "/tmp/game-control";
const YDOTOOL_SOCKET = join(EIS_STATE_DIR, ".ydotool_socket");

const AGENT_DIR = process.env.PI_CODING_AGENT_DIR?.trim() || join(homedir(), ".pi", "agent");
const PACKAGE_BIN_DIR = join(AGENT_DIR, "npm", "node_modules", "@avifen", "computer-use-linux", "npm", "bin");
const REAL_BINARY = join(PACKAGE_BIN_DIR, `computer-use-linux-${process.platform}-${process.arch}`);

// A file of this folder, such as bin/kde-run. The agent-dir symlink covers compiled
// Pi-Bolt, where import.meta.url does not point at the source tree.
function findGameControlFile(relPath: string, usable: (path: string) => boolean): string | null {
	const candidates: string[] = [join(AGENT_DIR, "extensions", "game-control", relPath)];
	try {
		candidates.unshift(fileURLToPath(new URL(`./${relPath}`, import.meta.url)));
	} catch {}
	return candidates.find(usable) ?? null;
}

function findKdeRun(): string | null {
	return findGameControlFile("bin/kde-run", isExecutableFile);
}

/** The EIS route's files: the daemon (input/eis.py) and the bin/ydotool client. */
export interface EisRoute {
	py: string;
	binDir: string;
}

function eisRoute(): EisRoute | null {
	if (process.env.GAME_CONTROL_EIS === "off") return null;
	const py = findGameControlFile("input/eis.py", isFile);
	const shim = findGameControlFile("bin/ydotool", isExecutableFile);
	if (!py || !shim || !onPath("python3")) return null;
	return { py, binDir: dirname(shim) };
}

function onPath(name: string): boolean {
	return (process.env.PATH ?? "").split(":").some((dir) => dir !== "" && isExecutableFile(join(dir, name)));
}

const SPECTACLE_RC = "[General]\nclipboardGroup=PostScreenshotDoNothing\n";

// Called by computer-use-linux as: gnome-screenshot [-w] -f <path>
const SCREENSHOT_SHIM = `#!/bin/sh
# game-control: gnome-screenshot interface, Spectacle capture. Written by
# pi-extra/game-control/index.ts; edits here are overwritten.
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
	return `# KWin EIS route: keyboard input goes through the game-control input daemon
# (input/eis.py), not the RemoteDesktop portal, so no "Allow remote control?"
# dialog. The daemon serves a ydotool-compatible socket; bin/ydotool is the client.
# GAME_CONTROL_EIS=off keeps the portal route.
if [ "\${GAME_CONTROL_EIS:-on}" != off ] && [ -f "${eis.py}" ] && command -v python3 >/dev/null 2>&1; then
  if eisreply=$(timeout 25 python3 "${eis.py}" ensure --ydotoold-socket "${YDOTOOL_SOCKET}" 2>/dev/null); then
    export PATH="${eis.binDir}:$PATH"
    export YDOTOOL_SOCKET="${YDOTOOL_SOCKET}"
    export GAME_CONTROL_EIS_PY="${eis.py}"
    export COMPUTER_USE_LINUX_FORCE_YDOTOOL_KEYBOARD=1
  else
    echo "game-control: input daemon not ready, keyboard input uses the portal: $eisreply" >&2
  fi
fi
`;
}

export function launcherScript(spectacleShim: boolean, kdeRun: string | null, eis: EisRoute | null = null): string {
	return `#!/bin/sh
# game-control: computer-use-linux launcher. Written by
# pi-extra/game-control/index.ts; edits here are overwritten.
pkg="${PACKAGE_BIN_DIR}"
[ -n "$COMPUTER_USE_LINUX_INDICATOR_BIN" ] || [ ! -x "$pkg/computer-use-linux-indicator" ] || export COMPUTER_USE_LINUX_INDICATOR_BIN="$pkg/computer-use-linux-indicator"
[ -n "$COMPUTER_USE_LINUX_COSMIC_HELPER" ] || [ ! -x "$pkg/computer-use-linux-cosmic" ] || export COMPUTER_USE_LINUX_COSMIC_HELPER="$pkg/computer-use-linux-cosmic"
# Remember the RemoteDesktop portal grant across processes (one dialog, not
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

function setupLauncher(): void {
	if (process.env.GAME_CONTROL_LAUNCHER === "off") return;
	if (process.env.COMPUTER_USE_LINUX_BIN?.trim()) return; // user choice wins
	if (!isExecutableFile(REAL_BINARY)) return; // package or its binary missing
	const kde = process.env.XDG_CURRENT_DESKTOP?.split(":").includes("KDE") === true;
	const spectacleShim = kde && process.env.GAME_CONTROL_SCREENSHOT !== "portal";
	const launcher = join(BIN_DIR, "computer-use-linux");
	try {
		mkdirSync(BIN_DIR, { recursive: true });
		if (spectacleShim) {
			mkdirSync(SHIM_DIR, { recursive: true });
			mkdirSync(SPECTACLE_CONFIG_DIR, { recursive: true });
			writeIfChanged(join(SPECTACLE_CONFIG_DIR, "spectaclerc"), SPECTACLE_RC);
			writeIfChanged(join(SHIM_DIR, "gnome-screenshot"), SCREENSHOT_SHIM, 0o755);
		}
		writeIfChanged(launcher, launcherScript(spectacleShim, findKdeRun(), eisRoute()), 0o755);
	} catch {
		return; // leave the package defaults in place
	}
	process.env.COMPUTER_USE_LINUX_BIN = launcher;
}

export default function (pi: ExtensionAPI) {
	// computer-use-linux reads COMPUTER_USE_LINUX_BIN when its first tool call
	// starts the desktop process, so setting it at load time is early enough.
	setupLauncher();
	registerDesktopScript(pi, Type);
}
