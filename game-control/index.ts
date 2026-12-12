/**
 * game-control — desktop and game control helpers for pi.
 *
 * Part 1 (screenshots): computer-use-linux captures through the
 * xdg-desktop-portal on KDE Plasma. The KDE portal writes every capture to
 * ~/Pictures/Screenshot_*.png, and the sandbox cannot delete it. This
 * extension routes captures through Spectacle (KDE's screenshot tool, trusted
 * by KWin) into the temp path that computer-use-linux asks for.
 *
 * computer-use-linux has no Spectacle backend. Its only pluggable external
 * program is `gnome-screenshot -f <path>`, so the shim carries that name and
 * runs Spectacle. Spectacle gets its own config dir, so it never copies the
 * capture to the user's clipboard.
 *
 * Set GAME_CONTROL_SCREENSHOT=portal to keep the stock portal route.
 */

import { chmodSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const CACHE_DIR = join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "game-control");
const BIN_DIR = join(CACHE_DIR, "bin");
const SPECTACLE_CONFIG_DIR = join(CACHE_DIR, "spectacle-config");

const SPECTACLE_RC = "[General]\nclipboardGroup=PostScreenshotDoNothing\n";

// Called by computer-use-linux as: gnome-screenshot [-w] [-p] -f <path>
const SHIM = `#!/bin/sh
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

function writeIfChanged(path: string, content: string, mode?: number): void {
	let current: string | null = null;
	try {
		current = readFileSync(path, "utf8");
	} catch {}
	if (current !== content) writeFileSync(path, content);
	if (mode !== undefined) chmodSync(path, mode);
}

function setupScreenshotShim(): void {
	if (process.env.GAME_CONTROL_SCREENSHOT === "portal") return;
	if (process.env.XDG_CURRENT_DESKTOP?.split(":").includes("KDE") !== true) return;
	if (process.env.COMPUTER_USE_LINUX_SCREENSHOT_BACKEND) return; // user choice wins
	try {
		mkdirSync(BIN_DIR, { recursive: true });
		mkdirSync(SPECTACLE_CONFIG_DIR, { recursive: true });
		writeIfChanged(join(SPECTACLE_CONFIG_DIR, "spectaclerc"), SPECTACLE_RC);
		writeIfChanged(join(BIN_DIR, "gnome-screenshot"), SHIM, 0o755);
	} catch {
		return; // leave the stock portal route in place
	}
	const path = (process.env.PATH ?? "").split(delimiter).filter((d) => d && d !== BIN_DIR);
	process.env.PATH = [BIN_DIR, ...path].join(delimiter);
	process.env.COMPUTER_USE_LINUX_SCREENSHOT_BACKEND = "gnome-screenshot";
}

export default function (_pi: ExtensionAPI) {
	// computer-use-linux reads process.env when its first tool call starts the
	// desktop process, so setting it at load time is early enough.
	setupScreenshotShim();
}
