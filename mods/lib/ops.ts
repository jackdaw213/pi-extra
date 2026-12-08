// Mod operations for one game: plan, install, undo, adopt, scan, list. Every write goes through safety.ts checks.
import { randomBytes } from "node:crypto";
import {
  copyFileSync,
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  rmdirSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { statePaths } from "./config.ts";
import { decodeXml, defaultSelection, parseFomod } from "./fomod.ts";
import { findFomod, listFiles, sha256FileSync, unwrapRoot } from "./fsutil.ts";
import { deleteManifest, loadManifest, loadManifests, ownerIndex, saveManifest, slug } from "./manifest.ts";
import { isProtected, normalizeRel, resolveTarget } from "./safety.ts";
import { resolveGame } from "./steam.ts";
import type {
  BackupEntry,
  FileEntry,
  GameInfo,
  Manifest,
  NexusRef,
  Plan,
  PlanAction,
  PlanItem,
  StatePaths,
} from "./types.ts";

interface Candidate {
  from: string; // staging rel
  to: string; // game rel, not yet resolved
}

/** Join rel path parts, skipping empty ones. */
function joinRel(...parts: string[]): string {
  return parts.filter((p) => p !== "").join("/");
}

/** Staging rel path with each component matched case-insensitively against the extracted files. "" = staging root. */
function resolveSource(staging: string, rel: string): string {
  if (rel === "") return "";
  const out: string[] = [];
  let cur = staging;
  for (const name of normalizeRel(rel).split("/")) {
    const entries = readdirSync(cur);
    const found = entries.includes(name) ? name : entries.find((e) => e.toLowerCase() === name.toLowerCase());
    if (found === undefined) throw new Error(`not in archive: ${rel}`);
    if (lstatSync(join(cur, found)).isSymbolicLink()) throw new Error(`symlink in archive: ${rel}`);
    out.push(found);
    cur = join(cur, found);
  }
  return out.join("/");
}

/** A file or every file under a staging dir, mapped onto `to` (a dir keeps its sub-paths). */
function expand(staging: string, from: string, to: string): Candidate[] {
  const src = resolveSource(staging, from);
  const abs = join(staging, src);
  if (lstatSync(abs).isDirectory()) {
    return listFiles(abs).map((f) => ({ from: joinRel(src, f.path), to: joinRel(to, f.path) }));
  }
  return [{ from: src, to }];
}

/** Mapping target: "", "." or "/" = game root; a file mapped onto a dir ("x/" or an existing dir) keeps its name. */
function mapTarget(game: GameInfo, staging: string, m: { from: string; to: string }): string {
  const raw = m.to.trim().replace(/\\/g, "/");
  if (raw === "" || raw === "." || raw === "/" || raw === "./") return "";
  const to = normalizeRel(raw);
  const src = join(staging, resolveSource(staging, normalizeRel(m.from)));
  if (lstatSync(src).isDirectory()) return to;
  let intoDir = raw.endsWith("/");
  if (!intoDir && !isProtected(game, to)) {
    const t = join(game.root, resolveTarget(game.root, to));
    intoDir = existsSync(t) && statSync(t).isDirectory();
  }
  return intoDir ? joinRel(to, src.slice(src.lastIndexOf("/") + 1)) : to;
}

function topDirs(root: string): string[] {
  return readdirSync(root, { withFileTypes: true })
    .filter((e) => e.isDirectory())
    .map((e) => e.name);
}

/** Candidates for a FOMOD install: the default selection, sources relative to the dir that holds fomod/. */
function fomodCandidates(game: GameInfo, staging: string, cfgPath: string): { candidates: Candidate[]; options: string[] } {
  const base = relative(staging, dirname(dirname(cfgPath))).split(sep).join("/");
  const sel = defaultSelection(parseFomod(decodeXml(readFileSync(cfgPath))));
  const candidates: Candidate[] = [];
  for (const f of sel.files) {
    const source = joinRel(base, f.source);
    if (f.isFolder) {
      candidates.push(...expand(staging, source, joinRel(game.fomodBase, f.destination)));
    } else {
      candidates.push(...expand(staging, source, joinRel(game.fomodBase, f.destination || f.source)));
    }
  }
  return { candidates, options: sel.options };
}

/** Candidates without mappings: wrapper dir unwrapped, game-named dirs map to themselves, loose files by ext. */
function defaultCandidates(
  game: GameInfo,
  staging: string,
): { candidates: Candidate[]; skipped: { path: string; reason: string }[] } {
  const top = topDirs(game.root);
  const root = unwrapRoot(staging, [...top, "fomod"]);
  const relRoot = relative(staging, root).split(sep).join("/");
  const gameTop = new Set(top.map((t) => t.toLowerCase()));
  const candidates: Candidate[] = [];
  const skipped: { path: string; reason: string }[] = [];
  for (const e of readdirSync(root, { withFileTypes: true })) {
    const rel = joinRel(relRoot, e.name);
    if (e.isDirectory() && gameTop.has(e.name.toLowerCase())) {
      candidates.push(...expand(staging, rel, e.name));
    } else if (e.isDirectory()) {
      for (const f of listFiles(join(root, e.name))) {
        skipped.push({ path: joinRel(rel, f.path), reason: "not mapped" });
      }
    } else if (e.isFile()) {
      const low = e.name.toLowerCase();
      const rule = game.looseRules.find((r) => r.ext.some((x) => low.endsWith(x.toLowerCase())));
      if (rule) candidates.push({ from: rel, to: joinRel(rule.to, e.name) });
      else skipped.push({ path: rel, reason: "not mapped" });
    } else {
      skipped.push({ path: rel, reason: "not mapped" });
    }
  }
  return { candidates, skipped };
}

/**
 * Classify one file: protected -> skip; identical content -> same; owned by another mod -> conflict;
 * unowned existing file -> overwrite; else add. Throws on symlinks, escapes and directory targets.
 */
function classify(
  game: GameInfo,
  staging: string,
  c: Candidate,
  modId: string,
  owners: Map<string, string>,
): { item: PlanItem } | { skip: string } {
  const rel = normalizeRel(c.to);
  if (isProtected(game, rel)) return { skip: "protected" };
  const target = resolveTarget(game.root, rel);
  const abs = join(game.root, target);
  const src = join(staging, c.from);
  const ownerId = owners.get(target.toLowerCase());
  const owner = ownerId === modId ? undefined : ownerId;
  const exists = existsSync(abs);
  if (exists && statSync(abs).isDirectory()) throw new Error(`target is a directory: ${target}`);
  let action: PlanAction;
  if (exists && sha256FileSync(abs) === sha256FileSync(src)) action = "same";
  else if (owner) action = "conflict";
  else if (exists) action = "overwrite";
  else action = "add";
  const item: PlanItem = { from: c.from, to: target, action, size: statSync(src).size };
  if (owner) item.owner = owner;
  return { item };
}

function savePlan(plan: Plan, paths: StatePaths): void {
  mkdirSync(paths.plans, { recursive: true });
  writeFileSync(join(paths.plans, `${plan.id}.json`), JSON.stringify(plan, null, 2) + "\n");
}

/**
 * Plan an install (or an update when `replaces` is set) from an extracted archive.
 * Nothing is written to the game; the plan is saved under <plans>/<id>.json.
 */
export function makePlan(
  input: {
    game: GameInfo;
    staging: string;
    name: string;
    modId?: string;
    nexus?: NexusRef;
    archive?: string;
    mappings?: { from: string; to: string }[];
    replaces?: string;
    keep?: string[]; // update: files of the old version to leave in place (and drop from the manifest), e.g. settings
    remove?: string[]; // game-relative files or dirs to remove (no archive); modId defaults to removed-<slug>
  },
  paths: StatePaths = statePaths(),
): Plan {
  const game = input.game;
  const modId = input.replaces ?? input.modId ?? (input.remove ? "removed-" : "") + slug(input.name);
  const existing = loadManifest(game.domain, modId, paths);
  if (input.replaces && !existing) throw new Error(`cannot update "${modId}": not installed`);
  if (!input.replaces && existing) {
    throw new Error(`"${modId}" is already installed; plan it as an update (replaces)`);
  }

  let candidates: Candidate[];
  const skipped: { path: string; reason: string }[] = [];
  let fomod: { options: string[] } | undefined;
  if (input.remove) {
    candidates = [];
  } else if (input.mappings) {
    candidates = input.mappings.flatMap((m) => expand(input.staging, normalizeRel(m.from), mapTarget(game, input.staging, m)));
  } else {
    const cfg = findFomod(unwrapRoot(input.staging, [...topDirs(game.root), "fomod"]));
    if (cfg) {
      const r = fomodCandidates(game, input.staging, cfg);
      candidates = r.candidates;
      fomod = { options: r.options };
    } else {
      const r = defaultCandidates(game, input.staging);
      candidates = r.candidates;
      skipped.push(...r.skipped);
    }
  }
  if (candidates.length === 0 && !input.remove) throw new Error("no default mapping; pass mappings");

  const owners = ownerIndex(game.domain, paths);
  const items: PlanItem[] = [];
  const targets = new Set<string>();
  for (const c of candidates) {
    const r = classify(game, input.staging, c, modId, owners);
    if ("skip" in r) {
      skipped.push({ path: c.from, reason: r.skip });
      continue;
    }
    const key = r.item.to.toLowerCase();
    if (targets.has(key)) throw new Error(`two archive files map to ${r.item.to}`);
    targets.add(key);
    items.push(r.item);
  }

  const removals: { path: string; owner: string }[] = input.remove ? removalsOf(game, input.remove, owners) : [];
  const warnings: string[] = [];
  const keep = new Set((input.keep ?? []).map((k) => normalizeRel(k).toLowerCase()));
  if (existing) {
    for (const f of existing.files) {
      const key = f.path.toLowerCase();
      if (targets.has(key) || keep.has(key)) continue;
      removals.push({ path: f.path, owner: existing.id });
    }
    if (existing.adopted && removals.length > 0) {
      warnings.push(
        "the old version was adopted from disk: removals may include settings or logs the mod wrote at runtime; " +
          "pass keep=[paths] to leave them",
      );
    }
  }

  const plan: Plan = {
    id: `p-${Date.now().toString(36)}-${randomBytes(3).toString("hex")}`,
    game: game.domain,
    modId,
    name: input.name,
    nexus: input.nexus,
    archive: input.archive,
    staging: input.staging,
    items,
    removals,
    skipped,
    fomod,
    replaces: input.replaces,
    warnings,
    keep: input.keep?.map(normalizeRel),
    createdAt: new Date().toISOString(),
  };
  savePlan(plan, paths);
  return plan;
}

/**
 * Files to remove for `remove` (dirs expand to their files). Refuses missing, protected, symlinked and
 * manifest-owned paths.
 */
function removalsOf(game: GameInfo, rels: string[], owners: Map<string, string>): { path: string; owner: string }[] {
  if (rels.length === 0) throw new Error("remove needs paths");
  const out: { path: string; owner: string }[] = [];
  const seen = new Set<string>();
  for (const p of rels) {
    const rel = resolveTarget(game.root, p);
    const abs = join(game.root, rel);
    if (!existsSync(abs)) throw new Error(`not found: ${p}`);
    if (isProtected(game, rel)) throw new Error(`protected, refused: ${rel}`);
    let files = [rel];
    if (statSync(abs).isDirectory()) {
      const link = findSymlink(abs, rel);
      if (link) throw new Error(`symlink refused: ${link}`);
      files = listFiles(abs).map((f) => joinRel(rel, f.path));
    }
    for (const f of files) {
      if (isProtected(game, f)) throw new Error(`protected, refused: ${f}`);
      const owner = owners.get(f.toLowerCase());
      if (owner) throw new Error(`owned by ${owner}: use mods undo id=${owner}`);
      if (seen.has(f.toLowerCase())) continue;
      seen.add(f.toLowerCase());
      out.push({ path: f, owner: "" });
    }
  }
  return out;
}

export function loadPlan(id: string, paths: StatePaths = statePaths()): Plan {
  if (!/^p-[a-z0-9-]+$/.test(id)) throw new Error(`bad plan id: ${id}`);
  const file = join(paths.plans, `${id}.json`);
  if (!existsSync(file)) throw new Error(`no such plan: ${id}`);
  return JSON.parse(readFileSync(file, "utf8")) as Plan;
}

function row(i: PlanItem): string {
  const action = i.owner ? `${i.action} (owner: ${i.owner})` : i.action;
  return `| ${action} | ${i.to} | ${i.from} |`;
}

/** Markdown summary of a plan. Over 60 rows, add/same rows are summarized per target dir. */
export function formatPlan(plan: Plan): string {
  const count = (a: PlanAction) => plan.items.filter((i) => i.action === a).length;
  const lines: string[] = [];
  const removeOnly = plan.items.length === 0 && plan.removals.length > 0;
  lines.push(`## ${removeOnly ? `Remove: ${plan.name}` : plan.replaces ? `Update: ${plan.name}` : `Install: ${plan.name}`}`);
  lines.push(`- Game: ${plan.game}`);
  lines.push(`- Mod id: ${plan.modId}`);
  if (plan.nexus?.version) lines.push(`- Version: ${plan.nexus.version}`);
  if (plan.archive) lines.push(`- Archive: ${plan.archive}`);
  if (plan.replaces) lines.push(`- Replaces: ${plan.replaces}`);
  if (plan.fomod) {
    lines.push("- FOMOD options:");
    for (const o of plan.fomod.options) lines.push(`  - ${o}`);
  }
  lines.push("");
  lines.push(
    `Files: ${plan.items.length} (add ${count("add")}, overwrite ${count("overwrite")}, ` +
      `conflict ${count("conflict")}, same ${count("same")}); removals ${plan.removals.length}; ` +
      `skipped ${plan.skipped.length}`,
  );
  lines.push("");
  lines.push("| action | target | source |", "|---|---|---|");
  const removalRow = (r: { path: string; owner: string }) =>
    `| remove | ${r.path} | ${r.owner ? `owner: ${r.owner}` : ""} |`;
  if (plan.items.length + plan.removals.length <= 60) {
    for (const i of plan.items) lines.push(row(i));
    for (const r of plan.removals) lines.push(removalRow(r));
  } else {
    for (const i of plan.items) if (i.action === "conflict" || i.action === "overwrite") lines.push(row(i));
    for (const r of plan.removals) lines.push(removalRow(r));
    const groups = new Map<string, number>();
    for (const i of plan.items) {
      if (i.action !== "add" && i.action !== "same") continue;
      const dir = dirname(i.to);
      const key = `${i.action}\u0000${dir === "." ? "(root)" : dir + "/"}`;
      groups.set(key, (groups.get(key) ?? 0) + 1);
    }
    for (const [key, n] of groups) {
      const [action, dir] = key.split("\u0000");
      lines.push(`| ${action} | ${dir} | ${n} files |`);
    }
  }
  if (plan.skipped.length > 0) {
    lines.push("", "Skipped:");
    for (const s of plan.skipped.slice(0, 60)) lines.push(`- ${s.path}: ${s.reason}`);
    if (plan.skipped.length > 60) lines.push(`- ... and ${plan.skipped.length - 60} more`);
  }
  if (plan.warnings.length > 0) {
    lines.push("", "Warnings:");
    for (const w of plan.warnings) lines.push(`- ${w}`);
  }
  return lines.join("\n") + "\n";
}


function parentRel(p: string): string {
  return p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "";
}

/** Remove empty dirs above `rel`, stopping at a mod dir, a protected path or a top-level dir. */
function pruneEmpty(game: GameInfo, rel: string): void {
  let cur = parentRel(rel);
  while (cur.includes("/") && !game.modDirs.some((d) => d.toLowerCase() === cur.toLowerCase())) {
    if (isProtected(game, cur)) return;
    const abs = join(game.root, cur);
    if (!existsSync(abs) || readdirSync(abs).length > 0) return;
    rmdirSync(abs);
    cur = parentRel(cur);
  }
}

type Undo = () => void;

/** mkdir -p that records each created dir so a rollback can remove it. */
function ensureDir(dir: string, undoLog: Undo[]): void {
  const missing: string[] = [];
  for (let d = dir; !existsSync(d); d = dirname(d)) missing.unshift(d);
  for (const d of missing) {
    mkdirSync(d);
    undoLog.push(() => rmdirSync(d));
  }
}

/**
 * Install a saved plan. Re-validates every item against the disk, refuses conflicts unless allowConflicts,
 * backs up everything it overwrites or removes, and rolls back on any error.
 */
export async function install(
  planId: string,
  opts: { allowConflicts?: boolean },
  paths: StatePaths = statePaths(),
): Promise<Manifest> {
  const plan = loadPlan(planId, paths);
  const game = resolveGame(plan.game);
  const modId = plan.modId;
  const old = plan.replaces ? loadManifest(game.domain, plan.replaces, paths) : undefined;
  if (plan.replaces && !old) throw new Error(`cannot update "${plan.replaces}": not installed`);
  if (!plan.replaces && loadManifest(game.domain, modId, paths)) {
    throw new Error(`"${modId}" is already installed`);
  }

  // Re-validate against the disk as it is now.
  const owners = ownerIndex(game.domain, paths);
  const work: PlanItem[] = [];
  for (const item of plan.items) {
    const r = classify(game, plan.staging, { from: item.from, to: item.to }, modId, owners);
    if ("skip" in r) throw new Error(`${item.to} is now ${r.skip}; plan again`);
    work.push(r.item);
  }
  const conflicts = work.filter((w) => w.action === "conflict");
  if (conflicts.length > 0 && !opts.allowConflicts) {
    const list = conflicts.map((c) => `- ${c.to} (owner: ${c.owner})`).join("\n");
    throw new Error(`conflicts with installed mods; nothing changed:\n${list}`);
  }
  const removals = plan.removals
    .map((r) => resolveTarget(game.root, r.path))
    .filter((rel) => existsSync(join(game.root, rel)));

  const backupDir = join(paths.backups(game.domain), plan.id);
  const undoLog: Undo[] = [];
  const files: FileEntry[] = [];
  const backups: BackupEntry[] = [];
  const takeovers = new Map<string, Manifest>();
  const takeover = (id: string): Manifest => {
    let om = takeovers.get(id);
    if (!om) {
      om = loadManifest(game.domain, id, paths);
      if (!om) throw new Error(`owner manifest vanished: ${id}`);
      takeovers.set(id, om);
    }
    return om;
  };
  const backup = (rel: string, owner?: string): void => {
    const dest = join(backupDir, rel);
    mkdirSync(dirname(dest), { recursive: true });
    copyFileSync(join(game.root, rel), dest);
    const entry: BackupEntry = { path: rel, backup: dest, sha256: sha256FileSync(dest) };
    if (owner) entry.owner = owner;
    backups.push(entry);
  };

  let m: Manifest;
  try {
    for (const w of work) {
      const abs = join(game.root, w.to);
      const exists = existsSync(abs);
      if (exists) backup(w.to, w.owner); // also "same": undo must leave a pre-existing file in place
      if (w.owner) {
        const om = takeover(w.owner);
        om.files = om.files.filter((f) => f.path.toLowerCase() !== w.to.toLowerCase());
      }
      if (w.action !== "same") {
        ensureDir(dirname(abs), undoLog);
        copyFileSync(join(plan.staging, w.from), abs);
        const priorCopy = join(backupDir, w.to);
        undoLog.push(exists ? () => copyFileSync(priorCopy, abs) : () => rmSync(abs, { force: true }));
      }
      files.push({ path: w.to, sha256: sha256FileSync(abs), size: w.size });
    }
    for (const rel of removals) {
      const abs = join(game.root, rel);
      backup(rel);
      const copy = join(backupDir, rel);
      rmSync(abs);
      undoLog.push(() => copyFileSync(copy, abs));
    }
    m = { game: game.domain, id: modId, name: plan.name, installedAt: new Date().toISOString(), files, backups };
    if (plan.nexus) m.nexus = plan.nexus;
    if (plan.archive) m.archive = plan.archive;
    if (plan.fomod) m.fomod = plan.fomod;
    if (old) m.previous = old;
    for (const om of takeovers.values()) saveManifest(om, paths);
    saveManifest(m, paths);
  } catch (err) {
    const stuck: string[] = [];
    for (const undo of undoLog.reverse()) {
      try {
        undo();
      } catch (e) {
        stuck.push((e as Error).message);
      }
    }
    if (stuck.length > 0) {
      throw new Error(`install failed and rollback was incomplete (backups kept in ${backupDir}): ${stuck.join("; ")}`, {
        cause: err,
      });
    }
    rmSync(backupDir, { recursive: true, force: true });
    throw err;
  }
  for (const rel of removals) pruneEmpty(game, rel);
  return m;
}

/**
 * Undo an installed mod: refuses modified files unless forced; keeps a copy of every file it deletes
 * that has no backup entry; restores backups (ownership back to their owners); reverts to `previous` if any.
 */
export async function undo(
  game: GameInfo,
  id: string,
  opts: { force?: boolean },
  paths: StatePaths = statePaths(),
): Promise<{ removed: string[]; restored: string[]; reverted: boolean }> {
  const m = loadManifest(game.domain, id, paths);
  if (!m) throw new Error(`"${id}" is not installed`);
  const modified: string[] = [];
  for (const f of m.files) {
    const abs = join(game.root, resolveTarget(game.root, f.path));
    if (!existsSync(abs)) continue;
    if (!lstatSync(abs).isFile() || sha256FileSync(abs) !== f.sha256) modified.push(f.path);
  }
  if (modified.length > 0 && !opts.force) {
    throw new Error(`changed since install (use force to undo anyway): ${modified.join(", ")}`);
  }
  for (const b of m.backups) {
    if (!existsSync(b.backup)) throw new Error(`backup missing: ${b.backup}`);
    resolveTarget(game.root, b.path);
  }

  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const undoDir = join(paths.backups(game.domain), `undo-${id}-${stamp}`);
  const removed: string[] = [];
  const restored: string[] = [];
  for (const f of m.files) {
    const abs = join(game.root, resolveTarget(game.root, f.path));
    if (!existsSync(abs)) continue;
    mkdirSync(dirname(join(undoDir, f.path)), { recursive: true });
    copyFileSync(abs, join(undoDir, f.path)); // every deleted file keeps a copy (forced undo of edited files too)
    rmSync(abs);
    removed.push(f.path);
  }
  for (const rel of removed) pruneEmpty(game, rel);
  for (const b of m.backups) {
    const abs = join(game.root, resolveTarget(game.root, b.path));
    mkdirSync(dirname(abs), { recursive: true });
    copyFileSync(b.backup, abs);
    restored.push(b.path);
    if (b.owner) {
      const om = loadManifest(game.domain, b.owner, paths);
      if (om) {
        om.files = om.files.filter((f) => f.path.toLowerCase() !== b.path.toLowerCase());
        om.files.push({ path: b.path, sha256: b.sha256, size: statSync(abs).size });
        saveManifest(om, paths);
      }
    }
  }
  if (m.previous) saveManifest(m.previous, paths);
  else deleteManifest(game.domain, id, paths);
  return { removed, restored, reverted: m.previous !== undefined };
}

/** Symlink inside `dir` (recursive), as a rel path under `rel`; undefined when none. */
function findSymlink(dir: string, rel: string): string | undefined {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const r = joinRel(rel, e.name);
    if (e.isSymbolicLink()) return r;
    if (e.isDirectory()) {
      const inner = findSymlink(join(dir, e.name), r);
      if (inner) return inner;
    }
  }
  return undefined;
}

/**
 * Record files already on disk as a mod (adopted: true, no archive, no backups). Refuses protected,
 * symlinked, missing and already-owned paths.
 */
export async function adopt(
  input: { game: GameInfo; name: string; nexus?: NexusRef; paths: string[]; id?: string },
  paths: StatePaths = statePaths(),
): Promise<Manifest> {
  const game = input.game;
  const id = input.id ?? slug(input.name);
  if (loadManifest(game.domain, id, paths)) throw new Error(`"${id}" is already installed`);
  const owners = ownerIndex(game.domain, paths);

  const list: string[] = [];
  for (const p of input.paths) {
    const rel = resolveTarget(game.root, p);
    const abs = join(game.root, rel);
    if (!existsSync(abs)) throw new Error(`not found: ${p}`);
    if (statSync(abs).isDirectory()) {
      const link = findSymlink(abs, rel);
      if (link) throw new Error(`symlink refused: ${link}`);
      list.push(...listFiles(abs).map((f) => joinRel(rel, f.path)));
    } else {
      list.push(rel);
    }
  }

  const files: FileEntry[] = [];
  const seen = new Set<string>();
  for (const rel of list) {
    const key = rel.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    if (isProtected(game, rel)) throw new Error(`protected, refused: ${rel}`);
    if (owners.has(key)) throw new Error(`already owned by "${owners.get(key)}": ${rel}`);
    const abs = join(game.root, rel);
    files.push({ path: rel, sha256: sha256FileSync(abs), size: statSync(abs).size });
  }
  if (files.length === 0) throw new Error("nothing to adopt");

  const m: Manifest = {
    game: game.domain,
    id,
    name: input.name,
    installedAt: new Date().toISOString(),
    adopted: true,
    files,
    backups: [],
  };
  if (input.nexus) m.nexus = input.nexus;
  saveManifest(m, paths);
  return m;
}

/** Group key for an unowned file under a mod dir: nested files group by their folder, flat files by name. */
function groupKey(dir: string, sub: string): string {
  const segs = sub.split("/");
  if (segs.length === 1) return segs[0].replace(/\.xl$/i, "").replace(/\.[^.]+$/, "");
  // A "mods" folder below the mod dir groups by the folder under it (cyber_engine_tweaks/mods/<Mod>).
  const m = segs.indexOf("mods");
  const idx = m >= 0 && m + 1 < segs.length - 1 ? m + 1 : 0;
  return joinRel(dir, ...segs.slice(0, idx + 1));
}

/** Unowned, unprotected files under the game's mod dirs, grouped as one mod each. */
export function scan(game: GameInfo, paths: StatePaths = statePaths()): { group: string; files: string[] }[] {
  const owners = ownerIndex(game.domain, paths);
  const groups = new Map<string, string[]>();
  for (const dir of game.modDirs) {
    const abs = join(game.root, dir);
    if (!existsSync(abs) || lstatSync(abs).isSymbolicLink()) continue;
    for (const f of listFiles(abs)) {
      const rel = joinRel(dir, f.path);
      if (owners.has(rel.toLowerCase()) || isProtected(game, rel)) continue;
      const key = groupKey(dir, f.path);
      const list = groups.get(key) ?? [];
      list.push(rel);
      groups.set(key, list);
    }
  }
  return [...groups.keys()]
    .sort()
    .map((group) => ({ group, files: groups.get(group)!.sort() }));
}

export function listInstalled(
  game: string,
  paths: StatePaths = statePaths(),
): { id: string; name: string; version?: string; modId?: number; files: number; adopted: boolean }[] {
  return loadManifests(game, paths).map((m) => ({
    id: m.id,
    name: m.name,
    version: m.nexus?.version,
    modId: m.nexus?.modId,
    files: m.files.length,
    adopted: m.adopted === true,
  }));
}
