// Paths, environment overrides and the known-games table. Tests set the PI_MODS_* variables to /tmp dirs.
import { homedir } from "node:os";
import { join } from "node:path";
import { existsSync, readFileSync } from "node:fs";
import type { GameInfo, StatePaths } from "./types.ts";

/** State home: archives, staging, manifests, backups, plans, nxm-queue, config.json. */
export function stateHome(): string {
  return process.env.PI_MODS_HOME || join(homedir(), ".Game", "mods");
}

export function statePaths(home: string = stateHome()): StatePaths {
  return {
    home,
    archives: (g) => join(home, "archives", g),
    staging: (g) => join(home, "staging", g),
    manifests: (g) => join(home, "manifests", g),
    backups: (g) => join(home, "backups", g),
    plans: join(home, "plans"),
    queue: join(home, "nxm-queue"),
    config: join(home, "config.json"),
  };
}

/** Nexus API key file (one line, mode 600). Never printed, never sent to the model. */
export function apiKeyFile(): string {
  return process.env.PI_MODS_KEY_FILE || join(homedir(), ".pi", "secrets", "nexus-api-key");
}

export function readApiKey(): string | undefined {
  try {
    const k = readFileSync(apiKeyFile(), "utf8").trim();
    return k || undefined;
  } catch {
    return undefined;
  }
}

/** Steam root that holds steamapps/. */
export function steamRoot(): string {
  return process.env.PI_MODS_STEAM_ROOT || join(homedir(), ".local", "share", "Steam");
}

/** Optional user config (config.json in the state home): { "gameRoots": { "<domain>": "/abs/path" } }. */
export interface UserConfig {
  gameRoots?: Record<string, string>;
}

export function readUserConfig(paths: StatePaths = statePaths()): UserConfig {
  if (!existsSync(paths.config)) return {};
  try {
    return JSON.parse(readFileSync(paths.config, "utf8"));
  } catch {
    return {};
  }
}

/** DLSS-G install home: dlssg-run, dlssg_sm86/, dlssg_sm86.ini, VERSION (default ~/.Game/dlssg-sm86). */
export function dlssgHome(): string {
  return process.env.PI_MODS_DLSSG_HOME || join(homedir(), ".Game", "dlssg-sm86");
}

/** Known games. `root` is filled at runtime by steam.ts (resolveGame). */
export const GAMES: Record<string, Omit<GameInfo, "root">> = {
  cyberpunk2077: {
    domain: "cyberpunk2077",
    appid: "1091500",
    name: "Cyberpunk 2077",
    // ASI loader, RED4ext loader, DLSS-G links and settings made by dlssg-run (dlssgHome): not Nexus mods.
    protected: [
      "bin/x64/version.dll", // Ultimate ASI Loader
      "bin/x64/winmm.dll", // RED4ext loader
      "bin/x64/global.ini", // ASI loader config
      "bin/x64/dlssg_sm86.ini",
      "bin/x64/dlssg_sm86",
      "bin/x64/plugins/dlssg_sm86.asi",
    ],
    modDirs: [
      "archive/pc/mod",
      "r6/scripts",
      "r6/tweaks",
      "r6/input",
      "red4ext/plugins",
      "bin/x64/plugins",
      "engine/config/platform/pc",
      "mods",
    ],
    looseRules: [
      { ext: [".archive", ".xl"], to: "archive/pc/mod" },
      { ext: [".reds"], to: "r6/scripts" },
      { ext: [".yaml", ".yml", ".tweak"], to: "r6/tweaks" },
    ],
    fomodBase: "",
    exeDir: "bin/x64",
    exeName: "Cyberpunk2077.exe",
    dlssg: { proxy: "asi", dir: "bin/x64", overrides: "winmm,version=n,b", extraArgs: "--launcher-skip" },
  },
};
