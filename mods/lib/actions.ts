// Actions of the `mods` tool. Each action takes the tool params and returns the text shown to the model.
// Nothing here imports pi: runAction is testable with a fake Nexus and a fake game.
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, join, parse, resolve } from "node:path";
import { extractArchive } from "./archive.ts";
import { GAMES } from "./config.ts";
import { dllScan, formatDllScan } from "./dll.ts";
import { dlssgReport } from "./dlssg.ts";
import { findFomod, listFiles } from "./fsutil.ts";
import { loadManifest, loadManifests, slug } from "./manifest.ts";
import type { Nexus, NexusFile, RateInfo } from "./nexus.ts";
import { downloadFile, filePageUrl, parseNexusUrl, parseNxm, waitForNxm } from "./nexus.ts";
import * as ops from "./ops.ts";
import type { GameInfo, NexusRef, Plan, StatePaths } from "./types.ts";

export interface Params {
  action: string;
  game?: string;
  url?: string;
  mod_id?: number;
  file_id?: number;
  query?: string;
  archive_path?: string;
  archive?: string;
  name?: string;
  mappings?: { from: string; to: string }[];
  replaces?: string;
  keep?: string[];
  plan_id?: string;
  id?: string;
  paths?: string[];
  version?: string;
  allow_conflicts?: boolean;
  force?: boolean;
  timeout_s?: number;
}

export type NexusLike = Pick<Nexus, "validate" | "mod" | "files" | "downloadLinks" | "search"> & { rate: RateInfo };

export interface Deps {
  nexus: NexusLike;
  hasKey: boolean; // false: no Nexus API key configured
  paths: StatePaths;
  resolveGame(domain: string): GameInfo;
  confirm(title: string, msg: string): Promise<boolean> | undefined; // undefined = no UI
  openUrl(url: string): Promise<void>;
  signal?: AbortSignal;
  progress(text: string): void;
  now(): number;
}

/** What download wrote next to the staged archive: <staging>/<game>/<slug>.json. */
interface Sidecar {
  game: string;
  archive: string;
  name: string;
  nexus?: NexusRef;
  stagedAt: string;
}

const MB = 1024 * 1024;
const TREE_LINES = 150;
const SUMMARY_LINES = 40;
const SCAN_LINES = 200;

export async function runAction(p: Params, d: Deps): Promise<string> {
  switch (p.action) {
    case "info":
      return doInfo(p, d);
    case "search":
      return doSearch(p, d);
    case "download":
      return doDownload(p, d);
    case "plan":
      return doPlan(p, d);
    case "install":
      return doInstall(p, d);
    case "list":
      return doList(p, d);
    case "undo":
      return doUndo(p, d);
    case "update_check":
      return doUpdateCheck(p, d);
    case "scan":
      return doScan(p, d);
    case "adopt":
      return doAdopt(p, d);
    case "dll_scan":
      return doDllScan(p, d);
    case "remove":
      return doRemove(p, d);
    case "dlssg":
      return doDlssg(p, d);
    default:
      throw new Error(`unknown action: ${p.action}`);
  }
}

// ---------- helpers ----------

function cell(v: unknown): string {
  return String(v ?? "")
    .replace(/\|/g, "\\|")
    .replace(/\s+/g, " ")
    .trim();
}

function table(head: string[], rows: unknown[][]): string {
  const line = (r: unknown[]) => `| ${r.map(cell).join(" | ")} |`;
  return [line(head), `| ${head.map(() => "---").join(" | ")} |`, ...rows.map(line)].join("\n");
}

function capLines(lines: string[], max: number): string[] {
  if (lines.length <= max) return lines;
  return [...lines.slice(0, max - 1), `... ${lines.length - (max - 1)} more lines`];
}

/** Game from the params, else from the url, else the only known game. */
function gameOf(p: Params, from?: string): string {
  const known = Object.keys(GAMES);
  const g = p.game ?? from ?? (known.length === 1 ? known[0] : undefined);
  if (!g) throw new Error(`game missing: pass game=<Nexus domain> (known: ${known.join(", ")})`);
  return g;
}

function gameDirs(paths: StatePaths): string[] {
  const dir = join(paths.home, "manifests");
  return existsSync(dir) ? readdirSync(dir).sort() : [];
}

function sizeText(kb: number): string {
  return kb ? `${(kb / 1024).toFixed(1)} MB` : "";
}

/** MAIN files, newest upload first. */
function mainFiles(files: NexusFile[]): NexusFile[] {
  return files
    .filter((f) => f.category?.toUpperCase() === "MAIN")
    .sort((a, b) => (b.uploadedAt ?? "").localeCompare(a.uploadedAt ?? ""));
}

/** The newest MAIN file. Several MAIN files of one day with different names are ambiguous: the model must ask. */
function pickMain(files: NexusFile[]): NexusFile {
  const mains = mainFiles(files);
  if (mains.length === 0) throw new Error("no MAIN file on Nexus; pass file_id");
  const day = mains[0].uploadedAt?.slice(0, 10);
  const same = mains.filter((f) => f.uploadedAt?.slice(0, 10) === day);
  if (new Set(same.map((f) => f.name)).size > 1) {
    const list = same.map((f) => `- file_id ${f.fileId}: ${f.name} ${f.version ?? ""}`.trimEnd());
    throw new Error(
      [`several MAIN files were uploaded on ${day ?? "the same day"}; ask the operator which one, then pass file_id=`, ...list].join("\n"),
    );
  }
  return mains[0];
}

/** Follows Nexus `updates` (old file id -> new file id) to the last file of the chain. */
function latestFileId(fileId: number, updates: { oldFileId: number; newFileId: number }[]): number {
  let cur = fileId;
  for (let i = 0; i < updates.length; i++) {
    const u = updates.find((x) => x.oldFileId === cur);
    if (!u) break;
    cur = u.newFileId;
  }
  return cur;
}

interface Target {
  game: string;
  modId?: number;
  fileId?: number;
  nxm?: { key: string; expires: number };
}

/** game, mod and file from the params; a nexusmods.com URL or an nxm:// link fills in what the params lack. */
function targetOf(p: Params): Target {
  let fromUrl: { game: string; modId: number; fileId?: number; nxm?: { key: string; expires: number } } | undefined;
  if (p.url?.startsWith("nxm://")) {
    const x = parseNxm(p.url);
    fromUrl = { game: x.game, modId: x.modId, fileId: x.fileId, nxm: { key: x.key, expires: x.expires } };
  } else if (p.url) {
    fromUrl = parseNexusUrl(p.url);
  }
  return {
    game: gameOf(p, fromUrl?.game),
    modId: p.mod_id ?? fromUrl?.modId,
    fileId: p.file_id ?? fromUrl?.fileId,
    nxm: fromUrl?.nxm,
  };
}

function safeName(name: string): string {
  const base = basename(name).replace(/^\.+/, "").trim();
  if (!base) throw new Error("Nexus gave a file without a usable name");
  return base;
}

function treeLines(dir: string): string[] {
  const files = listFiles(dir).map((f) => f.path);
  const shown = files.slice(0, TREE_LINES).map((f) => `  ${f}`);
  if (files.length > TREE_LINES) shown.push(`  ... ${files.length - TREE_LINES} more`);
  return shown;
}

function sidecarFile(paths: StatePaths, game: string, archive: string): string {
  return join(paths.staging(game), `${slug(parse(archive).name)}.json`);
}

function rateLine(r: RateInfo): string {
  return `Nexus rate limit: hourly ${r.hourlyRemaining ?? "?"} left (resets ${r.hourlyReset ?? "?"}), daily ${r.dailyRemaining ?? "?"} left`;
}

// ---------- info, search ----------

async function doInfo(p: Params, d: Deps): Promise<string> {
  const t = targetOf(p);
  if (t.modId === undefined) throw new Error("info needs url or mod_id");
  const mod = await d.nexus.mod(t.game, t.modId);
  const { files } = await d.nexus.files(t.game, t.modId);
  const newest = mainFiles(files)[0];
  const rows = files.map((f) => [
    f.fileId,
    f.name,
    f.version,
    f.category,
    sizeText(f.sizeKb),
    f.uploadedAt?.slice(0, 10),
    f.fileId === newest?.fileId ? "newest MAIN" : "",
  ]);
  return [
    `## ${mod.name} (${t.game} mod ${t.modId})`,
    `- Author: ${mod.author ?? "?"}`,
    `- Version: ${mod.version ?? "?"}`,
    `- Updated: ${mod.updatedAt?.slice(0, 10) ?? "?"}`,
    "",
    table(["file_id", "name", "version", "category", "size", "uploaded", ""], rows),
  ].join("\n");
}

async function doSearch(p: Params, d: Deps): Promise<string> {
  if (!p.query) throw new Error("search needs query");
  const game = gameOf(p);
  const hits = await d.nexus.search(game, p.query);
  if (hits.length === 0) return `No ${game} mods match "${p.query}".`;
  return table(
    ["mod_id", "name", "version", "author", "downloads", "updated"],
    hits.map((h) => [h.modId, h.name, h.version, h.author, h.downloads, h.updatedAt?.slice(0, 10)]),
  );
}

// ---------- download ----------

/** Free accounts: the operator clicks "Mod Manager Download" in the browser; the nxm handler queues the link. */
async function downloadUrl(p: Params, t: Target, fileId: number, d: Deps): Promise<string> {
  const modId = t.modId as number;
  let nxm = t.nxm;
  if (!nxm && !(await d.nexus.validate()).isPremium) {
    await d.openUrl(filePageUrl(t.game, modId, fileId));
    d.progress("Waiting for the nxm link: click 'Mod Manager Download' in the browser");
    const line = await waitForNxm(
      d.paths.queue,
      { game: t.game, modId, fileId },
      { timeoutMs: (p.timeout_s ?? 300) * 1000, signal: d.signal },
    );
    const x = parseNxm(line);
    nxm = { key: x.key, expires: x.expires };
  }
  const links = await d.nexus.downloadLinks(t.game, modId, fileId, nxm);
  if (links.length === 0) throw new Error("Nexus returned no download link");
  return links[0].url;
}

async function fetchTo(url: string, dest: string, d: Deps): Promise<void> {
  let lastMb = -1;
  await downloadFile(url, dest, {
    signal: d.signal,
    onProgress: (bytes, total) => {
      const mb = Math.floor(bytes / MB);
      if (mb === lastMb) return;
      lastMb = mb;
      const of = total ? ` of ${(total / MB).toFixed(1)} MB` : "";
      d.progress(`downloading ${basename(dest)}: ${(bytes / MB).toFixed(1)} MB${of}`);
    },
  });
}

async function doDownload(p: Params, d: Deps): Promise<string> {
  const t = targetOf(p);
  const paths = d.paths;
  let archiveName: string;
  let name: string;
  let nexus: NexusRef | undefined;

  if (p.archive_path) {
    archiveName = basename(p.archive_path);
    const dest = join(paths.archives(t.game), archiveName);
    mkdirSync(paths.archives(t.game), { recursive: true });
    if (resolve(p.archive_path) !== resolve(dest)) copyFileSync(p.archive_path, dest);
    name = p.name ?? parse(archiveName).name;
    nexus = t.modId !== undefined ? { modId: t.modId, fileId: t.fileId, version: p.version } : undefined;
  } else {
    if (!d.hasKey) throw new Error("no Nexus API key: the operator runs /mods key first (or pass archive_path)");
    if (t.modId === undefined) throw new Error("download needs url or mod_id");
    const mod = await d.nexus.mod(t.game, t.modId);
    const { files } = await d.nexus.files(t.game, t.modId);
    const fileId = t.fileId ?? pickMain(files).fileId;
    const file = files.find((f) => f.fileId === fileId);
    if (!file) throw new Error(`file_id ${fileId} is not a file of mod ${t.modId}`);

    archiveName = safeName(file.fileName || file.name);
    const dest = join(paths.archives(t.game), archiveName);
    mkdirSync(paths.archives(t.game), { recursive: true });
    if (existsSync(dest)) {
      d.progress(`reusing ${archiveName}`);
    } else {
      const url = await downloadUrl(p, t, fileId, d);
      await fetchTo(url, dest, d);
    }
    name = mod.name;
    nexus = { modId: t.modId, fileId, version: file.version, fileName: file.fileName };
  }

  const archivePath = join(paths.archives(t.game), archiveName);
  const staged = join(paths.staging(t.game), slug(parse(archiveName).name));
  d.progress(`extracting ${archiveName}`);
  await extractArchive(archivePath, staged);
  const side: Sidecar = { game: t.game, archive: archiveName, name, nexus, stagedAt: new Date(d.now()).toISOString() };
  mkdirSync(paths.staging(t.game), { recursive: true });
  writeFileSync(sidecarFile(paths, t.game, archiveName), JSON.stringify(side, null, 2) + "\n");

  return [
    `Archive: ${archiveName}`,
    `Staging: ${staged}`,
    `FOMOD: ${findFomod(staged) ? "yes" : "no"}`,
    "Files:",
    ...treeLines(staged),
    "",
    `Next: mods plan archive=${archiveName}`,
  ].join("\n");
}

// ---------- plan, install ----------

function sidecarOf(paths: StatePaths, game: string, archive: string): Sidecar {
  if (basename(archive) !== archive) throw new Error("archive must be a file name, not a path");
  const file = sidecarFile(paths, game, archive);
  if (!existsSync(file)) throw new Error(`${archive} is not downloaded for ${game}; run mods download first`);
  const side = JSON.parse(readFileSync(file, "utf8")) as Sidecar;
  if (side.archive !== archive) throw new Error(`${archive} clashes with staged ${side.archive}; download it again`);
  return side;
}

async function doPlan(p: Params, d: Deps): Promise<string> {
  const game = gameOf(p);
  if (!p.archive) throw new Error("plan needs archive=<name> from download");
  const side = sidecarOf(d.paths, game, p.archive);
  const notes: string[] = [];
  let replaces = p.replaces;
  const modId = side.nexus?.modId;
  if (!replaces && modId !== undefined) {
    const same = loadManifests(game, d.paths).find((m) => m.nexus?.modId === modId);
    if (same) {
      replaces = same.id;
      notes.push(`Detected replaces=${same.id}: Nexus mod ${modId} is installed.`);
    }
  }
  const plan = ops.makePlan(
    {
      game: d.resolveGame(game),
      staging: join(d.paths.staging(game), slug(parse(p.archive).name)),
      name: p.name ?? side.name,
      nexus: side.nexus,
      archive: p.archive,
      mappings: p.mappings,
      replaces,
      keep: p.keep,
    },
    d.paths,
  );
  return [
    ...notes,
    ops.formatPlan(plan),
    "",
    `plan_id: ${plan.id}`,
    "",
    `Ask the operator, then call mods install plan_id=${plan.id}.`,
  ].join("\n");
}

function isRemovePlan(pl: Plan): boolean {
  return pl.items.length === 0 && pl.removals.length > 0;
}

function installSummary(pl: Plan): string {
  const count = (a: string) => pl.items.filter((i) => i.action === a).length;
  const lines = [
    `Game: ${pl.game}`,
    `Mod: ${pl.name} (${pl.modId})${pl.nexus?.version ? ` ${pl.nexus.version}` : ""}`,
    isRemovePlan(pl)
      ? `Remove ${pl.removals.length} files (backed up; mods undo ${pl.modId} restores them)`
      : `Files: add ${count("add")}, overwrite ${count("overwrite")}, same ${count("same")}, conflict ${count("conflict")}`,
  ];
  if (pl.replaces) lines.push(`Replaces: ${pl.replaces} (${pl.removals.length} files removed)`);
  const owners = [...new Set(pl.items.filter((i) => i.action === "conflict").map((i) => i.owner))];
  if (owners.length) lines.push(`Conflicts with: ${owners.join(", ")}`);
  if (pl.skipped.length) lines.push(`Skipped: ${pl.skipped.length} files`);
  if (pl.fomod) lines.push("FOMOD options:", ...pl.fomod.options.map((o) => `  ${o}`));
  lines.push(...pl.warnings);
  return capLines(lines, SUMMARY_LINES).join("\n");
}

async function doInstall(p: Params, d: Deps): Promise<string> {
  if (!p.plan_id) throw new Error("install needs plan_id");
  const pl = ops.loadPlan(p.plan_id, d.paths);
  const conflicts = pl.items.filter((i) => i.action === "conflict").length;
  if (conflicts > 0 && !p.allow_conflicts) {
    throw new Error(`plan ${pl.id} has ${conflicts} conflicts; ask the operator, then pass allow_conflicts=true`);
  }
  const ok = d.confirm(`${isRemovePlan(pl) ? "Remove" : "Install"} ${pl.name}?`, installSummary(pl));
  if (ok === undefined) throw new Error("install needs the interactive UI");
  if (!(await ok)) return "Cancelled by the operator.";
  const m = await ops.install(pl.id, { allowConflicts: p.allow_conflicts }, d.paths);
  const prev = m.previous ? `; replaced ${m.previous.nexus?.version ?? m.previous.id}` : "";
  return `Installed ${m.name} (${m.id}${m.nexus?.version ? `, ${m.nexus.version}` : ""}): ${m.files.length} files, ${m.backups.length} backups${prev}.`;
}

// ---------- remove, dll_scan, dlssg ----------

/** Removal plan: no archive; the files are backed up on install and restored by undo. */
function doRemove(p: Params, d: Deps): string {
  if (!p.name || !p.paths?.length) throw new Error("remove needs name and paths");
  const game = gameOf(p);
  const plan = ops.makePlan(
    { game: d.resolveGame(game), staging: "", name: p.name, remove: p.paths },
    d.paths,
  );
  return [
    ops.formatPlan(plan),
    `plan_id: ${plan.id}`,
    "",
    `Ask the operator, then call mods install plan_id=${plan.id}.`,
  ].join("\n");
}

function doDllScan(p: Params, d: Deps): string {
  const game = d.resolveGame(gameOf(p));
  return formatDllScan(game, dllScan(game, d.paths));
}

function doDlssg(p: Params, d: Deps): string {
  return dlssgReport(d.resolveGame(gameOf(p)), d.paths);
}

// ---------- undo, list, scan, adopt ----------

async function doUndo(p: Params, d: Deps): Promise<string> {
  if (!p.id) throw new Error("undo needs id");
  const game = gameOf(p);
  const m = loadManifest(game, p.id, d.paths);
  if (!m) throw new Error(`"${p.id}" is not installed for ${game}`);
  const prev = m.previous ? `; reverts to ${m.previous.nexus?.version ?? m.previous.name}` : "";
  const ok = d.confirm(`Undo ${m.name}?`, `Remove ${m.files.length} files, restore ${m.backups.length} backups${prev}`);
  if (ok === undefined) throw new Error("undo needs the interactive UI");
  if (!(await ok)) return "Cancelled by the operator.";
  const r = await ops.undo(d.resolveGame(game), p.id, { force: p.force }, d.paths);
  const reverted = r.reverted ? "; reverted to the previous version" : "";
  return `Undone ${m.name}: removed ${r.removed.length} files, restored ${r.restored.length}${reverted}.`;
}

function doList(p: Params, d: Deps): string {
  const games = p.game ? [p.game] : gameDirs(d.paths);
  const rows: unknown[][] = [];
  for (const g of games) {
    for (const m of ops.listInstalled(g, d.paths)) {
      rows.push([g, m.id, m.name, m.version, m.modId, m.files, m.adopted ? "adopted" : ""]);
    }
  }
  if (rows.length === 0) return "No mods installed.";
  return table(["game", "id", "name", "version", "nexus mod", "files", "adopted"], rows);
}

function doScan(p: Params, d: Deps): string {
  const game = gameOf(p);
  const groups = ops.scan(d.resolveGame(game), d.paths);
  if (groups.length === 0) return "No unowned mod files found.";
  const lines = [`Unowned files in ${groups.length} groups:`];
  for (const g of groups) {
    lines.push(`- ${g.group} (${g.files.length} files)`);
    lines.push(...g.files.map((f) => `    ${f}`));
  }
  return capLines(lines, SCAN_LINES).join("\n");
}

async function doAdopt(p: Params, d: Deps): Promise<string> {
  if (!p.name || !p.paths?.length) throw new Error("adopt needs name and paths");
  const game = gameOf(p);
  const nexus: NexusRef | undefined =
    p.mod_id !== undefined ? { modId: p.mod_id, fileId: p.file_id, version: p.version } : undefined;
  const m = await ops.adopt(
    { game: d.resolveGame(game), name: p.name, nexus, paths: p.paths, id: p.id },
    d.paths,
  );
  return `Adopted ${m.name} (${m.id}): ${m.files.length} files recorded from disk; no backups.`;
}

// ---------- update_check ----------

async function statusOf(game: string, ref: NexusRef, d: Deps): Promise<string> {
  try {
    const { files, updates } = await d.nexus.files(game, ref.modId);
    let latest: NexusFile | undefined;
    if (ref.fileId !== undefined) {
      const cur = latestFileId(ref.fileId, updates);
      latest = files.find((f) => f.fileId === cur);
      // Authors do not always link a new upload to the old file: a newer MAIN file counts too.
      const main = mainFiles(files)[0];
      if (main && main.fileId !== cur && (main.uploadedAt ?? "") > (latest?.uploadedAt ?? "")) latest = main;
      if (latest?.fileId === ref.fileId) return "up to date";
    } else {
      latest = mainFiles(files)[0];
      if (latest && ref.version !== undefined && latest.version === ref.version) return "up to date";
    }
    if (!latest) return "no MAIN file on Nexus";
    const to = `${latest.version ?? "?"} (file_id ${latest.fileId})`;
    return ref.version ? `update: ${ref.version} → ${to}` : `unknown installed version → ${to}`;
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

async function doUpdateCheck(p: Params, d: Deps): Promise<string> {
  const games = p.game ? [p.game] : gameDirs(d.paths);
  const rows: unknown[][] = [];
  for (const g of games) {
    for (const m of loadManifests(g, d.paths)) {
      const ref = m.nexus;
      if (!ref) continue;
      rows.push([g, m.name, ref.version ?? "?", await statusOf(g, ref, d)]);
    }
  }
  if (rows.length === 0) return "No installed mod has a Nexus mod id.";
  return [table(["game", "mod", "installed", "status"], rows), "", rateLine(d.nexus.rate)].join("\n");
}
