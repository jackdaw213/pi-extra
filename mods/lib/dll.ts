// DLL inventory of the game's rendering EXE folder (dll_scan): every .dll/.asi/.ini and every symlink there,
// with PE version strings, owner, protection and a tag from the KNOWN table (DLSS / frame-gen conflicts).
import { lstatSync, readdirSync, readFileSync, readlinkSync, statSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { dlssgHome } from "./config.ts";
import { ownerIndex } from "./manifest.ts";
import { peVersionInfo } from "./pe.ts";
import type { PeVersionInfo } from "./pe.ts";
import { isProtected } from "./safety.ts";
import type { GameInfo, StatePaths } from "./types.ts";

export type TagKind = "conflict" | "obsolete" | "check" | "loader" | "current";

export interface DllEntry {
  path: string; // game-relative, "/"-separated
  size: number;
  mtime?: string; // YYYY-MM-DD
  link?: string; // symlink target as written
  owner?: string; // manifest id that owns the file
  protected: boolean;
  pe: PeVersionInfo;
  company?: string;
  tag?: { kind: TagKind; note: string };
}

const MAX_PE_BYTES = 64 * 1024 * 1024;
const VENDOR = /NVIDIA|Microsoft|Advanced Micro Devices|AMD|Intel|CD PROJEKT|Valve|Qt|RAD Game Tools|Epic/i;

const END_INSTRUCTION =
  "Check for conflicting or obsolete DLL mods: frame-generation or upscaler swappers (tags conflict/obsolete/check) " +
  "next to dlssg_sm86, and two mods that use the same proxy DLL name. Propose to the operator which files to remove " +
  "and why. Remove only after the operator agrees, with mods remove (backed up; mods undo restores).";

/** Tag of one file from its name, its PE strings and whether it is a link into the dlssg-run home. */
function tagOf(name: string, pe: PeVersionInfo, link: string | undefined, linkInHome: boolean): DllEntry["tag"] {
  const lname = name.toLowerCase();
  const pn = `${pe.product ?? ""} ${pe.description ?? ""}`;
  if (/DLSS Enabler/i.test(pn)) {
    return { kind: "conflict", note: "DLSS Enabler: redirects DLSS / DLSS-G to FSR3 or XeSS frame generation; conflicts with dlssg_sm86" };
  }
  if (/OptiScaler/i.test(pn)) return { kind: "conflict", note: "OptiScaler: upscaler / frame-gen swapper; conflicts with dlssg_sm86" };
  if (lname.startsWith("dlssg_to_fsr3")) {
    return { kind: "conflict", note: "dlssg-to-fsr3: replaces DLSS-G with FSR3 frame generation; conflicts with dlssg_sm86" };
  }
  if (lname === "nvngx-wrapper.dll") return { kind: "conflict", note: "part of DLSS Enabler" };
  if (lname === "nvngx.ini" || lname === "optiscaler.ini") return { kind: "conflict", note: "DLSS Enabler / OptiScaler config" };
  if (/rtx.?encore/i.test(pn)) return { kind: "conflict", note: "RTX Encore: DLSS swapper; conflicts with dlssg_sm86" };
  if (/ReShade/i.test(pn)) {
    return { kind: "check", note: "ReShade: frame-gen add-ons conflict with dlssg_sm86; ReShade alone is usually fine" };
  }
  if (/Special K/i.test(pn)) return { kind: "check", note: "Special K: may hook DLSS / frame generation; check for conflicts with dlssg_sm86" };
  if (/Ultimate ASI Loader/i.test(pn)) return { kind: "loader", note: "keep (loads CET and .asi plugins)" };
  if (/loader for RED4ext/i.test(pn)) return { kind: "loader", note: "keep (RED4ext)" };
  if (link !== undefined && linkInHome) return { kind: "current", note: "dlssg_sm86 via dlssg-run (current)" };
  if (link === undefined && !lname.endsWith(".ini") && /dlssg_sm86|DLSSG for SM86/i.test(`${name} ${pn}`)) {
    return { kind: "obsolete", note: "old dlssg_sm86 copy; dlssg-run uses links" };
  }
  return undefined;
}

/** Top-level files of the EXE folder and its plugins dir that the scan lists (dll/asi/ini and every symlink). */
function candidates(game: GameInfo): string[] {
  const out: string[] = [];
  for (const dir of [game.exeDir, `${game.exeDir}/plugins`]) {
    const abs = join(game.root, dir);
    let entries;
    try {
      entries = readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const low = e.name.toLowerCase();
      if (e.isSymbolicLink() || low.endsWith(".dll") || low.endsWith(".asi") || low.endsWith(".ini")) out.push(`${dir}/${e.name}`);
    }
  }
  return out.sort();
}

/** Inventory of the EXE folder and its plugins dir, sorted by path. Reads PE strings of .dll/.asi files only. */
export function dllScan(game: GameInfo, paths: StatePaths): DllEntry[] {
  const owners = ownerIndex(game.domain, paths);
  const home = resolve(dlssgHome());
  return candidates(game).map((rel) => {
    const abs = join(game.root, rel);
    const name = rel.slice(rel.lastIndexOf("/") + 1);
    const lst = lstatSync(abs);
    const link = lst.isSymbolicLink() ? readlinkSync(abs) : undefined;
    const st = statSync(abs, { throwIfNoEntry: false });
    const isBin = /\.(dll|asi)$/i.test(name);
    let pe: PeVersionInfo = {};
    if (isBin && st?.isFile() && st.size <= MAX_PE_BYTES) {
      try {
        pe = peVersionInfo(readFileSync(abs));
      } catch {
        pe = {};
      }
    }
    const target = link === undefined ? undefined : resolve(dirname(abs), link);
    const linkInHome = target !== undefined && (target === home || target.startsWith(home + sep));
    const entry: DllEntry = {
      path: rel,
      size: st?.size ?? 0,
      protected: isProtected(game, rel),
      pe,
    };
    if (st) entry.mtime = st.mtime.toISOString().slice(0, 10);
    if (link !== undefined) entry.link = link;
    const owner = owners.get(rel.toLowerCase());
    if (owner) entry.owner = owner;
    if (pe.company) entry.company = pe.company;
    const tag = tagOf(name, pe, link, linkInHome);
    if (tag) entry.tag = tag;
    return entry;
  });
}

function sizeText(n: number): string {
  return n >= 1024 * 1024 ? `${(n / (1024 * 1024)).toFixed(1)} MB` : `${Math.round(n / 1024)} KB`;
}

/** One line per tagged or non-vendor file; untagged vendor/game files are one summary line. */
export function formatDllScan(game: GameInfo, entries: DllEntry[]): string {
  if (entries.length === 0) return `No .dll, .asi, .ini or link files in ${game.exeDir}.`;
  const lines: string[] = [`DLL and config files in ${game.exeDir} (${entries.length}):`];
  const vendor: string[] = [];
  for (const e of entries) {
    if (!e.tag && e.company && VENDOR.test(e.company)) {
      vendor.push(e.path.slice(e.path.lastIndexOf("/") + 1));
      continue;
    }
    const where = e.link !== undefined ? `${e.path} -> ${e.link}` : e.path;
    const info = [e.pe.product, e.pe.description, e.pe.version].filter(Boolean).join(" ");
    const tag = e.tag ? `${e.tag.kind}: ${e.tag.note}` : "";
    const prot = e.protected ? " [protected]" : "";
    lines.push(
      `${where} | ${sizeText(e.size)} | ${e.mtime ?? "?"} | ${info} | ${e.company ?? ""} | ${tag}${prot} | ${e.owner ?? ""}`,
    );
  }
  if (vendor.length > 0) lines.push(`vendor / game files (${vendor.length}): ${vendor.join(", ")}`);
  lines.push("", END_INSTRUCTION);
  return lines.join("\n");
}
