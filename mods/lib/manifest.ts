// Installed-mod manifests: one JSON file per mod under <home>/manifests/<game>/<id>.json.
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { statePaths } from "./config.ts";
import type { Manifest, StatePaths } from "./types.ts";

/** Lowercase, [a-z0-9]+ joined by "-", max 60 chars. */
export function slug(name: string): string {
  const s = (name.toLowerCase().match(/[a-z0-9]+/g) ?? []).join("-").slice(0, 60).replace(/-+$/, "");
  return s || "mod";
}

/** Game domains and manifest ids become file names: only [a-z0-9-], so no path can escape the state dir. */
function manifestFile(game: string, id: string, paths: StatePaths): string {
  if (!/^[a-z0-9]+$/.test(game)) throw new Error(`bad game domain: ${game}`);
  if (!/^[a-z0-9][a-z0-9-]*$/.test(id)) throw new Error(`bad mod id: ${id}`);
  return join(paths.manifests(game), `${id}.json`);
}

export function loadManifests(game: string, paths: StatePaths = statePaths()): Manifest[] {
  if (!/^[a-z0-9]+$/.test(game)) throw new Error(`bad game domain: ${game}`);
  const dir = paths.manifests(game);
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => JSON.parse(readFileSync(join(dir, f), "utf8")) as Manifest);
}

export function loadManifest(game: string, id: string, paths: StatePaths = statePaths()): Manifest | undefined {
  const file = manifestFile(game, id, paths);
  if (!existsSync(file)) return undefined;
  return JSON.parse(readFileSync(file, "utf8")) as Manifest;
}

/** Atomic write: tmp file in the same dir, then rename. */
export function saveManifest(m: Manifest, paths: StatePaths = statePaths()): void {
  const dir = paths.manifests(m.game);
  mkdirSync(dir, { recursive: true });
  const file = manifestFile(m.game, m.id, paths);
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, JSON.stringify(m, null, 2) + "\n");
  renameSync(tmp, file);
}

export function deleteManifest(game: string, id: string, paths: StatePaths = statePaths()): void {
  rmSync(manifestFile(game, id, paths), { force: true });
}

/** Lowercased rel path -> id of the manifest that owns it. */
export function ownerIndex(game: string, paths: StatePaths = statePaths()): Map<string, string> {
  const idx = new Map<string, string>();
  for (const m of loadManifests(game, paths)) {
    for (const f of m.files) idx.set(f.path.toLowerCase(), m.id);
  }
  return idx;
}
