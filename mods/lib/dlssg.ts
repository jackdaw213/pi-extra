// dlssg action: read-only check of the dlssg-run install (DLSS-G via the launch wrapper). Writes nothing;
// Steam owns localconfig.vdf, so the launch option is only reported.
import { accessSync, constants, existsSync, lstatSync, readdirSync, readFileSync, readlinkSync, statSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { dlssgHome, steamRoot } from "./config.ts";
import { dllScan } from "./dll.ts";
import type { DllEntry } from "./dll.ts";
import { peVersionInfo } from "./pe.ts";
import { parseVdf } from "./steam.ts";
import type { GameInfo, StatePaths } from "./types.ts";

const LOADERS = ["version.dll", "winmm.dll", "dinput8.dll", "dsound.dll"];
const MAX_PE_BYTES = 64 * 1024 * 1024;

/** Last `n` lines of a text file that contain `needle`; undefined when the file is missing. */
function logLines(file: string, needle: string, n = 5): string[] | undefined {
  if (!existsSync(file)) return undefined;
  return readFileSync(file, "utf8")
    .split("\n")
    .filter((l) => l.includes(needle))
    .slice(-n);
}

/** Case-insensitive key walk through a parsed VDF tree. */
function pick(obj: any, keys: string[]): any {
  let cur = obj;
  for (const k of keys) {
    if (cur === null || typeof cur !== "object") return undefined;
    const found = Object.keys(cur).find((x) => x.toLowerCase() === k.toLowerCase());
    cur = found === undefined ? undefined : cur[found];
  }
  return cur;
}

/** LaunchOptions of the game in every Steam account's localconfig.vdf (one entry per account). */
function steamLaunchOptions(appid: string): { account: string; value?: string }[] {
  const users = join(steamRoot(), "userdata");
  if (!existsSync(users)) return [];
  const out: { account: string; value?: string }[] = [];
  for (const account of readdirSync(users).sort()) {
    const file = join(users, account, "config", "localconfig.vdf");
    if (!existsSync(file)) continue;
    const tree = parseVdf(readFileSync(file, "utf8"));
    const value = pick(tree, ["UserLocalConfigStore", "Software", "Valve", "Steam", "apps", appid, "LaunchOptions"]);
    out.push({ account, value: typeof value === "string" ? value.trim() : undefined });
  }
  return out;
}

function sourceSection(base: string): string[] {
  const out = [`- BASE ${base}: ${existsSync(base) ? "found" : "MISSING"}`];
  const version = join(base, "VERSION");
  out.push(`- VERSION: ${existsSync(version) ? readFileSync(version, "utf8").trim() : "missing"}`);
  const dlssgRun = join(base, "dlssg-run");
  let runnable = false;
  try {
    accessSync(dlssgRun, constants.X_OK);
    runnable = statSync(dlssgRun).isFile();
  } catch {
    runnable = false;
  }
  const check = (label: string, ok: boolean) => `- ${label}: ${ok ? "present" : "missing"}`;
  out.push(check("version.dll", existsSync(join(base, "version.dll"))));
  out.push(check("dlssg_sm86.ini", existsSync(join(base, "dlssg_sm86.ini"))));
  out.push(check("dlssg_sm86/", existsSync(join(base, "dlssg_sm86"))));
  out.push(check("dlssg-run (executable)", runnable));
  return out;
}

function targetsSection(game: GameInfo, dir: string, proxy: string, base: string): string[] {
  const proxyRel = proxy === "asi" ? "plugins/dlssg_sm86.asi" : `${proxy}.dll`;
  return [proxyRel, "dlssg_sm86.ini", "dlssg_sm86"].map((rel) => {
    const abs = join(game.root, dir, rel);
    const shown = `${dir}/${rel}`;
    const lst = lstatSync(abs, { throwIfNoEntry: false });
    if (!lst) return `- ${shown}: absent (dlssg-run links it at launch)`;
    if (lst.isSymbolicLink()) {
      const target = resolve(dirname(abs), readlinkSync(abs));
      const inside = target.startsWith(resolve(base) + sep);
      return `- ${shown}: ${inside ? "link to dlssg-run files (ok)" : `link to ${target} (not dlssg-run files)`}`;
    }
    if (rel === "dlssg_sm86.ini") return `- ${shown}: per-game settings file (ok)`;
    return `- ${shown}: REAL FILE: dlssg-run will refuse (CONFLICT)`;
  });
}

function loaderSection(game: GameInfo, dir: string): string[] {
  const out: string[] = [];
  if (!existsSync(join(game.root, dir, "plugins"))) {
    out.push(`- ${dir}/plugins is missing: the .asi will not load`);
  }
  for (const name of LOADERS) {
    const abs = join(game.root, dir, name);
    if (!existsSync(abs) || statSync(abs).size > MAX_PE_BYTES) continue;
    const pe = peVersionInfo(readFileSync(abs));
    if (/ASI Loader/i.test(`${pe.product ?? ""} ${pe.description ?? ""}`)) {
      return [...out, `- ASI loader: ${dir}/${name} (ok)`];
    }
  }
  return [...out, `- no ASI loader (${LOADERS.join(", ")}) in ${dir}: the .asi will not load`];
}

function conflictSection(entries: DllEntry[]): string[] {
  const hits = entries.filter((e) => e.tag?.kind === "conflict" || e.tag?.kind === "obsolete");
  if (hits.length === 0) return ["No conflicting or obsolete DLL files."];
  const out = hits.map((e) => {
    const prot = e.protected ? " [protected: mods remove refuses; the operator removes it by hand]" : "";
    return `- ${e.path} (${e.tag?.kind}): ${e.tag?.note}${prot}`;
  });
  return [...out, "Remove these first (mods remove, after the operator agrees)."];
}

function launchSection(game: GameInfo, base: string): string[] {
  const d = game.dlssg!;
  const expected = `WINEDLLOVERRIDES="${d.overrides}" DLSSG_PROXY=${d.proxy} DLSSG_DIR=${d.dir} ${base}/dlssg-run %command% ${d.extraArgs}`.trim();
  const set = `set Steam → ${game.name} → Properties → Launch options to: ${expected}`;
  const accounts = steamLaunchOptions(game.appid);
  const out = [`Expected: ${expected}`];
  if (accounts.length === 0) out.push(`- no Steam localconfig.vdf under ${join(steamRoot(), "userdata")}: ${set}`);
  for (const a of accounts) {
    out.push(`- account ${a.account}: ${a.value === expected ? "matches" : set}`);
  }
  return out;
}

function afterSection(game: GameInfo, base: string): string[] {
  const run = logLines(join(base, "dlssg-run.log"), game.root);
  const mod = logLines(join(base, "dlssg_sm86", "logs", "dlssg_sm86.log"), game.exeName);
  return [
    "dlssg-run.log:",
    ...(run && run.length > 0 ? run.map((l) => `  ${l}`) : ["  no launches logged"]),
    "dlssg_sm86.log:",
    ...(mod && mod.length > 0
      ? mod.map((l) => `  ${l}`)
      : ["  no mod log yet; set [Logging] Level=2 in dlssg_sm86.ini for detail"]),
  ];
}

/** The dlssg report for a game with a dlssg install. Read-only. */
export function dlssgReport(game: GameInfo, paths: StatePaths): string {
  if (!game.dlssg) throw new Error(`${game.name} has no dlssg install (no dlssg in its games entry)`);
  const d = game.dlssg;
  const base = dlssgHome();
  return [
    "## 1. Source",
    ...sourceSection(base),
    "",
    `## 2. Targets in ${d.dir}`,
    ...targetsSection(game, d.dir, d.proxy, base),
    ...(d.proxy === "asi" ? loaderSection(game, d.dir) : []),
    "",
    "## 3. Conflicts",
    ...conflictSection(dllScan(game, paths)),
    "",
    "## 4. Launch option",
    ...launchSection(game, base),
    "",
    "## 5. After a launch",
    ...afterSection(game, base),
  ].join("\n");
}
