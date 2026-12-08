// Filesystem helpers: file listing, wrapper-dir unwrapping, FOMOD lookup, sha256.
import { createHash } from "node:crypto";
import { createReadStream, lstatSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

/** Recursive regular files (symlinks and directories skipped), relative "/" paths, sorted. */
export function listFiles(dir: string): { path: string; size: number }[] {
  const out: { path: string; size: number }[] = [];
  const walk = (abs: string, rel: string): void => {
    for (const name of readdirSync(abs)) {
      const full = join(abs, name);
      const st = lstatSync(full);
      const r = rel ? `${rel}/${name}` : name;
      if (st.isDirectory()) walk(full, r);
      else if (st.isFile()) out.push({ path: r, size: st.size });
    }
  };
  walk(dir, "");
  return out.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
}

/** Descend while `dir` holds exactly one directory and no files, unless that directory is a known top-level name. */
export function unwrapRoot(dir: string, knownTop: string[]): string {
  const known = new Set(knownTop.map((k) => k.toLowerCase()));
  let cur = dir;
  for (;;) {
    const entries = readdirSync(cur, { withFileTypes: true });
    if (entries.length !== 1 || !entries[0].isDirectory()) return cur;
    if (known.has(entries[0].name.toLowerCase())) return cur;
    cur = join(cur, entries[0].name);
  }
}

function fomodConfigIn(dir: string): string | undefined {
  const fomod = readdirSync(dir, { withFileTypes: true }).find(
    (e) => e.isDirectory() && e.name.toLowerCase() === "fomod",
  );
  if (!fomod) return undefined;
  const file = readdirSync(join(dir, fomod.name)).find((n) => n.toLowerCase() === "moduleconfig.xml");
  return file ? join(dir, fomod.name, file) : undefined;
}

/** Absolute path of fomod/ModuleConfig.xml in `dir`, or in its single wrapper dir. */
export function findFomod(dir: string): string | undefined {
  const direct = fomodConfigIn(dir);
  if (direct) return direct;
  const entries = readdirSync(dir, { withFileTypes: true });
  if (entries.length === 1 && entries[0].isDirectory()) return fomodConfigIn(join(dir, entries[0].name));
  return undefined;
}

/** sha256 of a file's bytes, hex. */
export function sha256FileSync(path: string): string {
  return createHash("sha256").update(readFileSync(path)).digest("hex");
}

export function sha256File(path: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const h = createHash("sha256");
    const s = createReadStream(path);
    s.on("error", reject);
    s.on("data", (c) => h.update(c));
    s.on("end", () => resolve(h.digest("hex")));
  });
}
