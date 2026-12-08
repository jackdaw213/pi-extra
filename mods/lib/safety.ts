// Path safety: normalize mod-relative paths, resolve them inside the game root, protected-path checks.
import { lstatSync, readdirSync, realpathSync } from "node:fs";
import { join, sep } from "node:path";
import type { GameInfo } from "./types.ts";

/** "/"-separated path relative to a root. Throws on absolute paths, drive letters, empty paths and ".." segments. */
export function normalizeRel(p: string): string {
  const s = p.replace(/\\/g, "/");
  if (s.startsWith("/") || /^[a-zA-Z]:/.test(s)) throw new Error(`absolute path not allowed: ${p}`);
  const parts = s.split("/").filter((x) => x !== "" && x !== ".");
  if (parts.includes("..")) throw new Error(`".." not allowed: ${p}`);
  if (parts.length === 0) throw new Error(`empty path: ${p}`);
  return parts.join("/");
}

/**
 * Rel path with each existing component replaced by its on-disk name (exact match first, else case-insensitive).
 * Throws on a symlink on the way, a file used as a directory, or a real location outside the root.
 */
export function resolveTarget(root: string, rel: string): string {
  const parts = normalizeRel(rel).split("/");
  const out: string[] = [];
  let cur = root; // deepest existing directory (or the final existing entry)
  let exists = true;
  for (let i = 0; i < parts.length; i++) {
    const name = parts[i];
    if (!exists) {
      out.push(name);
      continue;
    }
    const entries = readdirSync(cur);
    const found = entries.includes(name)
      ? name
      : entries.find((e) => e.toLowerCase() === name.toLowerCase());
    if (found === undefined) {
      exists = false;
      out.push(name);
      continue;
    }
    const full = join(cur, found);
    const st = lstatSync(full);
    out.push(found);
    if (st.isSymbolicLink()) throw new Error(`symlink in path: ${out.join("/")}`);
    if (i < parts.length - 1 && !st.isDirectory()) throw new Error(`not a directory: ${out.join("/")}`);
    cur = full;
  }
  const rootReal = realpathSync(root);
  const real = realpathSync(cur);
  if (real !== rootReal && !real.startsWith(rootReal + sep)) {
    throw new Error(`path resolves outside the game root: ${rel}`);
  }
  return out.join("/");
}

/** True for the protected path itself or anything under a protected dir. Case-insensitive. */
export function isProtected(game: GameInfo, rel: string): boolean {
  const r = normalizeRel(rel).toLowerCase();
  return game.protected.some((p) => {
    const q = p.toLowerCase();
    return r === q || r.startsWith(q + "/");
  });
}
