// Steam library lookup: KeyValues (VDF/ACF) parser, install folder of an appid, resolved game table entry.
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { GAMES, readUserConfig, steamRoot } from "./config.ts";
import type { GameInfo } from "./types.ts";

const ESCAPES: Record<string, string> = { "\\": "\\", '"': '"', n: "\n", t: "\t" };

/** Minimal Valve KeyValues parser: quoted keys and values, nested { } blocks. Values are strings. */
export function parseVdf(text: string): any {
  let pos = 0;

  function fail(msg: string): never {
    throw new Error(`VDF: ${msg} at offset ${pos}`);
  }

  function skipSpace(): void {
    while (pos < text.length && /\s/.test(text[pos])) pos++;
  }

  function readString(): string {
    pos++; // opening quote
    let out = "";
    while (pos < text.length && text[pos] !== '"') {
      const next = text[pos + 1];
      if (text[pos] === "\\" && next !== undefined && next in ESCAPES) {
        out += ESCAPES[next];
        pos += 2;
      } else {
        out += text[pos++];
      }
    }
    if (pos >= text.length) fail("unterminated string");
    pos++; // closing quote
    return out;
  }

  function parseObject(nested: boolean): any {
    const obj: any = {};
    for (;;) {
      skipSpace();
      if (pos >= text.length) {
        if (nested) fail("missing }");
        return obj;
      }
      if (text[pos] === "}") {
        if (!nested) fail("unexpected }");
        pos++;
        return obj;
      }
      if (text[pos] !== '"') fail("expected a quoted key");
      const key = readString();
      skipSpace();
      if (text[pos] === "{") {
        pos++;
        obj[key] = parseObject(true);
      } else if (text[pos] === '"') {
        obj[key] = readString();
      } else {
        fail(`expected a value for "${key}"`);
      }
    }
  }

  return parseObject(false);
}

function readVdf(file: string): any {
  return parseVdf(readFileSync(file, "utf8"));
}

/** Install folder of an appid: the Steam root and every library in libraryfolders.vdf are searched. */
export function findGameRoot(appid: string, steam: string = steamRoot()): string | undefined {
  const libs = [steam];
  const folders = join(steam, "steamapps", "libraryfolders.vdf");
  if (existsSync(folders)) {
    for (const entry of Object.values<any>(readVdf(folders).libraryfolders ?? {})) {
      if (typeof entry?.path === "string") libs.push(entry.path);
    }
  }
  for (const lib of libs) {
    const manifest = join(lib, "steamapps", `appmanifest_${appid}.acf`);
    if (!existsSync(manifest)) continue;
    const installdir = readVdf(manifest).AppState?.installdir;
    if (typeof installdir !== "string") continue;
    const root = join(lib, "steamapps", "common", installdir);
    if (existsSync(root)) return root;
  }
  return undefined;
}

/** Known game (GAMES) with its install root: config.json gameRoots wins, else the Steam libraries. */
export function resolveGame(domain: string): GameInfo {
  if (!Object.hasOwn(GAMES, domain)) {
    throw new Error(`unknown game "${domain}" (known: ${Object.keys(GAMES).join(", ")})`);
  }
  const game = GAMES[domain];
  const root = readUserConfig().gameRoots?.[domain] ?? findGameRoot(game.appid);
  if (!root || !existsSync(root)) {
    throw new Error(
      `${game.name} is not installed (Steam appid ${game.appid}); set gameRoots.${domain} in config.json`,
    );
  }
  return { ...game, root };
}
