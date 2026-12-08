// Shared contracts for pi-mods. Erasable TypeScript only (node --experimental-strip-types): no enums,
// no namespaces, no parameter properties. Relative imports use the ".ts" extension.

/** A game the tool knows. Paths in `protected`, `modDirs` and `looseRules[].to` are relative to `root`, "/"-separated. */
export interface GameInfo {
  domain: string; // Nexus game domain, e.g. "cyberpunk2077"
  appid: string; // Steam appid, e.g. "1091500"
  name: string;
  root: string; // absolute game root (resolved at runtime)
  protected: string[]; // never written, overwritten or removed (case-insensitive compare)
  modDirs: string[]; // folders that hold mod files (used by `scan`)
  looseRules: { ext: string[]; to: string }[]; // loose top-level archive files by extension -> target dir
  fomodBase: string; // FOMOD destinations are relative to this dir inside root ("" = root)
  exeDir: string; // folder of the game executable, relative to root (rendering EXE folder)
  exeName: string; // game executable file name, e.g. "Cyberpunk2077.exe"
  dlssg?: { proxy: string; dir: string; overrides: string; extraArgs: string }; // DLSS-G install via dlssg-run (see dlssgHome)
}

export interface FileEntry {
  path: string; // relative to game root, "/"-separated, real on-disk case
  sha256: string;
  size: number;
}

export interface BackupEntry {
  path: string; // relative to game root (the original location)
  backup: string; // absolute path of the saved copy under <home>/backups/<game>/
  sha256: string;
  owner?: string; // manifest id that owned the file before (ownership returns on undo)
}

export interface NexusRef {
  modId: number;
  fileId?: number;
  version?: string;
  fileName?: string; // Nexus file name (display)
}

export interface Manifest {
  game: string; // game domain
  id: string; // slug, unique per game; file name manifests/<game>/<id>.json
  name: string; // display name
  nexus?: NexusRef;
  archive?: string; // archive file name under archives/<game>/
  installedAt: string; // ISO time
  adopted?: boolean; // recorded from files already on disk (no archive, no backups)
  files: FileEntry[]; // every file this mod installed (current owner)
  backups: BackupEntry[]; // every file this install overwrote or removed
  fomod?: { options: string[] };
  previous?: Manifest; // the manifest this install replaced (update); undo restores it
}

export type PlanAction = "add" | "overwrite" | "conflict" | "same";

export interface PlanItem {
  from: string; // relative to staging dir, "/"-separated
  to: string; // relative to game root, "/"-separated, case-resolved against existing dirs
  action: PlanAction; // add = new file; overwrite = unowned existing file (backed up); conflict = owned by another manifest; same = identical content already there
  owner?: string; // manifest id for "conflict" (and for "same" when owned by another mod)
  size: number;
}

export interface Plan {
  id: string; // plan id, e.g. "p-<base36 time>-<rand>"
  game: string;
  modId: string; // manifest id (slug) this plan installs
  name: string;
  nexus?: NexusRef;
  archive?: string;
  staging: string; // absolute extracted-archive dir
  items: PlanItem[];
  removals: { path: string; owner: string }[]; // update only: files of `replaces` that the new version does not have
  skipped: { path: string; reason: string }[]; // archive entries not installed (unmapped, protected, ...)
  fomod?: { options: string[] };
  replaces?: string; // manifest id being updated
  keep?: string[]; // update: old-version files left in place and no longer owned
  warnings: string[];
  createdAt: string;
}

/** Directory layout under the state home (default ~/.Game/mods). */
export interface StatePaths {
  home: string;
  archives: (game: string) => string;
  staging: (game: string) => string;
  manifests: (game: string) => string;
  backups: (game: string) => string;
  plans: string;
  queue: string; // nxm-queue file
  config: string; // config.json
}
