# pi-mods design

Pi extension: install, update and undo Nexus mods from a pi session. One tool (`mods`), inactive by default.
Shared types: `lib/types.ts`. Paths, env overrides, games table: `lib/config.ts`. Both are fixed contracts.
`GameInfo` carries the EXE folder (`exeDir`, `exeName`) and the optional DLSS-G install (`dlssg`: proxy, dir,
loader overrides, launch args). `dlssgHome()` (`PI_MODS_DLSSG_HOME`, default `~/.Game/dlssg-sm86`) is the dlssg-run home.

## Runtime rules
- Erasable TypeScript only (runs under `node --experimental-strip-types` for tests and under pi for real).
  No enums, namespaces, parameter properties, decorators. Relative imports end in `.ts`.
- No npm dependencies in `lib/`. Node built-ins only. External programs: `7z` (extract), `xdg-open`.
- Deploy by copy (`fs.copyFile`). Never hard-link, never symlink: every writable path is its own mount (EXDEV).
- All paths stored in manifests and plans are relative to the game root, `/`-separated.
- Tests: `node --experimental-strip-types --test mods/test/` (Node 22). Tests build fake games, fake archives
  and a fake state home in a fresh `/tmp/pi-mods-test-*` dir and set `PI_MODS_HOME`, `PI_MODS_STEAM_ROOT`,
  `PI_MODS_KEY_FILE`. Tests never touch `~/.Game`, `~/.local/share/Steam` or the network.

## Modules and their exports

### lib/steam.ts
- `parseVdf(text: string): any` — minimal Valve KeyValues parser (quoted keys/values, nested `{}`), enough for
  `libraryfolders.vdf` and `appmanifest_*.acf`.
- `findGameRoot(appid: string, steam = steamRoot()): string | undefined` — library folders from
  `<steam>/steamapps/libraryfolders.vdf` (each entry `path`; always include `<steam>` itself), then
  `<lib>/steamapps/appmanifest_<appid>.acf` → `AppState.installdir` → `<lib>/steamapps/common/<installdir>` if it exists.
- `resolveGame(domain: string): GameInfo` — `GAMES[domain]` + root from `readUserConfig().gameRoots[domain]`
  or `findGameRoot`. Throws a clear Error for an unknown domain or a missing install.

### lib/archive.ts
- `extractArchive(archive: string, dest: string): Promise<void>` — remove `dest` if present, mkdir, run
  `7z x -y -o<dest> <archive>` (spawn, no shell). Throw with 7z stderr on non-zero exit. After extraction,
  refuse (throw) if any extracted entry is a symlink or resolves outside `dest`.

### lib/fsutil.ts
- `listFiles(dir: string): { path: string; size: number }[]` — recursive regular files, relative `/` paths, sorted.
- `unwrapRoot(dir: string, knownTop: string[]): string` — if `dir` holds exactly one directory and no files,
  and that directory's name is not (case-insensitive) one of `knownTop`, return it (repeat while true); else `dir`.
- `findFomod(dir: string): string | undefined` — path of `fomod/ModuleConfig.xml` (case-insensitive) in `dir`
  or in its single wrapper dir.
- `sha256File(path: string): Promise<string>`.

### lib/fomod.ts
- `parseFomod(xml: string): FomodConfig` and `defaultSelection(cfg: FomodConfig): { options: string[]; files: { source: string; destination: string; isFolder: boolean; priority: number }[] }`.
- No XML library: write a small tolerant XML tokenizer (elements, attributes, self-closing, comments,
  `<?xml?>`, CDATA). Handle UTF-16 files (BOM `FF FE`) — export `decodeXml(buf: Buffer): string`.
- Default selection: `requiredInstallFiles`; for each `installSteps/installStep/optionalFileGroups/group`, pick
  plugins whose `typeDescriptor` type (or `dependencyType` default type) is `Required` or `Recommended`; if the
  group type is `SelectExactlyOne` or `SelectAtLeastOne` and none were picked, pick the first non-`NotUsable`
  plugin; `SelectExactlyOne` keeps only one. Selected plugins set their `conditionFlags`. Then
  `conditionalFileInstalls/patterns/pattern`: include its files when its `dependencies` (flagDependency,
  operator And/Or, nested) match the flags; fileDependency → treat as not met; gameDependency → met.
  Steps whose `visible` dependencies fail are skipped. `options` = `"<group name>: <plugin name>"` list.
- FOMOD paths use `\`; return them with `/`. `destination` missing → same as `source` for files, "" for folders.

### lib/safety.ts
- `normalizeRel(p: string): string` — converts `\` to `/`, strips leading `./`, rejects (throws) absolute paths,
  drive letters, empty paths, and any `..` segment.
- `resolveTarget(root: string, rel: string): string` — returns the rel path with each existing component replaced
  by its on-disk case-insensitive match (first exact match wins, else case-insensitive). Throws if any existing
  component (dir or file) on the way is a symlink, or if `realpath` of the deepest existing ancestor is not inside
  `realpath(root)`.
- `isProtected(game: GameInfo, rel: string): boolean` — case-insensitive; true for the path itself or anything under a
  protected dir.

### lib/pe.ts
- `peVersionInfo(buf: Buffer): { company?, description?, product?, version?, original? }` — version strings from the
  raw bytes of a PE file: each key (`CompanyName`, `FileDescription`, `ProductName`, `FileVersion`, `OriginalFilename`)
  is searched as UTF-16LE + 0x0000 after the `VS_VERSION_INFO` block; padding 0x00 skipped; `{}` when no block.

### lib/dll.ts (dll_scan)
- `dllScan(game: GameInfo, paths: StatePaths): DllEntry[]` — every `.dll`/`.asi`/`.ini` and every symlink in
  `game.exeDir` and `exeDir/plugins` (top level). Per entry: size, mtime, link target, owner, protected, PE strings
  (`.dll`/`.asi` ≤ 64 MB), and one `tag` from the KNOWN table: `conflict` (DLSS Enabler, OptiScaler, dlssg-to-fsr3,
  nvngx-wrapper, nvngx/optiscaler ini, RTX Encore), `check` (ReShade, Special K), `loader` (ASI loader, RED4ext),
  `current` (link into `dlssgHome()`), `obsolete` (real dlssg_sm86 file, not an .ini).
- `formatDllScan(game, entries): string` — one line per tagged or non-vendor file; untagged vendor files in one
  summary line; ends with the fixed instruction to check for conflicts and remove with `mods remove`.

### lib/dlssg.ts (dlssg)
- `dlssgReport(game: GameInfo, paths: StatePaths): string` — read-only: source files of `dlssgHome()`, targets in
  `game.dlssg.dir` (link / absent / REAL FILE), ASI loader check for proxy `asi`, conflicts from `dllScan`, the
  Steam launch option (expected vs `localconfig.vdf` per account; never written), last 5 lines of the dlssg-run log
  and the mod log that mention the game. Throws when the game has no `dlssg`.

### lib/manifest.ts
- `slug(name: string): string` — lowercase, `[a-z0-9]+` joined by `-`, max 60 chars.
- `loadManifests(game: string, paths?): Manifest[]`, `loadManifest(game, id, paths?): Manifest | undefined`,
  `saveManifest(m: Manifest, paths?)` (atomic: write tmp + rename), `deleteManifest(game, id, paths?)`.
- `ownerIndex(game, paths?): Map<string, string>` — lowercased rel path → manifest id.

### lib/ops.ts  (all take `paths: StatePaths = statePaths()` as the last argument)
- `makePlan(input: { game: GameInfo; staging: string; name: string; modId?: string; nexus?: NexusRef;
  archive?: string; mappings?: { from: string; to: string }[]; replaces?: string; remove?: string[] }): Plan` and save it to
  `<plans>/<id>.json`.
  - `remove` (remove plan, no items): game-relative files or dirs (dirs expand). Each: `resolveTarget` (refuses
    symlinks), must exist, not protected, not owned by a manifest (error names the owner: `mods undo id=<owner>`).
    They become `removals` with owner `""`. `modId` defaults to `removed-<slug(name)>`. formatPlan titles it `Remove: <name>`.
    `install` backs them up and creates a manifest with no files; `undo` restores them and deletes the manifest.
  - `from` may be a file or a dir (dir = every file under it, keeping the sub-path). `from` must exist inside
    staging (normalizeRel + no symlink).
  - No `mappings`: if a FOMOD exists → use `defaultSelection` (files relative to `fomodBase`), set `plan.fomod`.
    Else: unwrap; every top-level dir whose name matches (case-insensitive) an existing top-level dir of the game
    root maps to itself; loose top-level files map by `looseRules`; everything else → `skipped` ("not mapped").
    If nothing maps, throw "no default mapping; pass mappings".
  - Per item: `resolveTarget`; protected → `skipped` ("protected"); existing target with equal sha256 → `same`;
    owned by another manifest (not `replaces`) → `conflict` with `owner`; existing unowned → `overwrite`; else `add`.
    Two items with the same target → throw.
  - `replaces`: files of that manifest not targeted by any item and not in `keep` → `removals`. Adopted old
    version with removals → warning (runtime settings/logs). `mappings[].to`: `""`/`.` = game root; a file mapped
    onto `dir/` or an existing dir keeps its name. Manifest ids and game domains must match `[a-z0-9-]`.
  - `modId` default `slug(name)`.
- `loadPlan(id, paths?): Plan`.
- `formatPlan(plan: Plan): string` — Markdown: header (mod, version, game, archive, FOMOD options), counts, then a
  table `| action | target | source |` (conflict rows show the owner), removals, skipped, warnings. Over 60 rows:
  show conflicts/overwrites/removals in full and summarize `add` rows by target dir with counts.
- `install(planId: string, opts: { allowConflicts?: boolean }, paths?): Promise<Manifest>`
  - Re-validate every item (targets may have changed since the plan). Conflicts without `allowConflicts` → throw.
  - Backups dir per install: `<backups>/<plan id>/<rel>`. Before overwriting or removing any existing file (also a
    `same` file, so undo leaves it in place), copy it
    there and add a `BackupEntry` (with `owner` when another manifest owned it; remove that path from the owner
    manifest's `files` and save it).
  - Copy each source to its target (mkdir -p), sha256 the result, add a `FileEntry`.
  - `removals`: back up, then delete; remove now-empty parent dirs up to (not including) the mod dir / root.
  - `replaces`: the new manifest's `previous` = the old manifest (the old file is overwritten by the new one;
    id stays the same).
  - On any error: roll back what was done (restore backups, delete new files), then rethrow.
- `undo(game: GameInfo, id: string, opts: { force?: boolean }, paths?): Promise<{ removed: string[]; restored: string[]; reverted: boolean }>`
  - Any installed file whose current sha256 differs from the manifest → throw listing them, unless `force`.
  - Delete files (but first copy every deleted file to `<backups>/undo-<id>-<time>/`), restore backups (copy back; give ownership back to `owner` manifests that still
    exist), remove empty parent dirs. If `previous` exists → save `previous` as the manifest (reverted: true);
    else delete the manifest.
- `adopt(input: { game: GameInfo; name: string; nexus?: NexusRef; paths: string[]; id?: string }, paths?): Promise<Manifest>`
  - Each path: file or dir under root (dirs expand). Protected, symlink, missing, or already owned → throw.
  - Manifest with `adopted: true`, sha256 + size per file, no backups.
- `scan(game: GameInfo, paths?): { group: string; files: string[] }[]` — files under `game.modDirs` not owned by a
  manifest and not protected. Group key: for `archive/pc/mod` and other flat dirs the file name without extension
  (`.archive.xl` and `.xl` join their `.archive`); for nested dirs the first dir below the mod dir
  (`r6/scripts/<Mod>`, `bin/x64/plugins/cyber_engine_tweaks/mods/<Mod>`, `red4ext/plugins/<Mod>`, `mods/<Mod>`).
- `listInstalled(game: string, paths?): { id: string; name: string; version?: string; modId?: number; files: number; adopted: boolean }[]`.

### lib/actions.ts (`runAction(p, d)`: the actions of the tool; testable with a fake Nexus)
- `download` takes one mod (`url` or `mod_id`, optional `file_id`) or `items: [{url?, mod_id?, file_id?}]`.
  `items` with `url`, `mod_id` or `archive_path` is an error. `game` applies to items whose URL has no game.
- Each item runs three steps. A batch runs each step for all items (`runDownloads`):
  1. Resolve: mod, files, file id (`file_id`, else `pickMain`), archive name. The network is skipped when
     `archives/<game>/<name>` exists. An error is recorded for that item only.
  2. Links: free accounts only, for items with no nxm link and no archive. `validate` runs once. `openUrl` runs for
     every page first. Then all waits run together (`Promise.allSettled`), each with `timeout_s` (default 300 s, plus
     60 s per extra item). Premium accounts open no page.
  3. Fetch (`downloadLinks` with the nxm key, then `downloadFile`), extract, write the sidecar. One item after another.
- Output: one section per item (Archive, Staging, FOMOD, Files, Next), or `Failed <mod or url>: <error>`.
  When every item fails, the text is still returned. Without an API key, the call throws.
- Waits in one process share the queue safely. `takeMatch` has no `await`, so the pollers never interleave.
  A line for another item goes back into the queue.
- `update_check` ends with one `Next: mods download game=<g> items=[...]` line per game that has outdated mods.

### lib/nexus.ts
- Base URLs: v1 `https://api.nexusmods.com/v1`, GraphQL `https://api.nexusmods.com/v2/graphql`. Header `apikey`,
  plus `Application-Name: pi-mods`, `Application-Version: 0.1.0`, `accept: application/json`.
- `class Nexus { constructor(key: string | undefined, fetchImpl = fetch) }` with:
  - `validate(): Promise<{ name: string; isPremium: boolean }>` — `GET /users/validate.json`.
  - `mod(game, modId)` — `GET /games/{game}/mods/{id}.json` → `{ modId, name, version, summary, author, updatedAt, available }`.
  - `files(game, modId)` — `GET /games/{game}/mods/{id}/files.json` → `{ files: [{ fileId, name, version, category, fileName, sizeKb, uploadedAt, description }], updates: [{ oldFileId, newFileId }] }` (category from `category_name`).
  - `downloadLinks(game, modId, fileId, nxm?: { key: string; expires: number })` —
    `GET /games/{game}/mods/{id}/files/{fid}/download_link.json[?key=&expires=]` → `{ name, url }[]`.
  - `search(game, query, count = 10)` — GraphQL `mods(filter: { gameDomainName: [{value, op: EQUALS}], nameStemmed: [{value, op: MATCHES}] }, count, sort: downloads DESC)` (stemmed words: "equipment ex" finds "Equipment-EX") → `{ modId, name, version, author, updatedAt, downloads }[]`. GraphQL needs no key.
  - Rate limits: read `x-rl-hourly-remaining`, `x-rl-daily-remaining`, `x-rl-hourly-reset`, `x-rl-daily-reset`; keep the
    last values in `.rate`. On HTTP 429: throw an Error that names the reset time. If hourly remaining < 5, throw
    before the call.
  - Errors: 401 → "Nexus API key missing or invalid (put it in ~/.pi/secrets/nexus-api-key)"; 403 on download_link →
    "free account: needs an nxm link (key + expires)"; 410 → "nxm link expired"; never include the key in messages.
- `parseNxm(link: string): { game: string; modId: number; fileId: number; key: string; expires: number; userId?: number }`
  — `nxm://<game>/mods/<modId>/files/<fileId>?key=..&expires=..&user_id=..`. Game domain lowercased.
- `parseNexusUrl(url: string): { game: string; modId: number; fileId?: number }` — `https://www.nexusmods.com/<game>/mods/<id>[?tab=files&file_id=<fid>]`.
- `waitForNxm(queueFile: string, match: { game: string; modId: number; fileId?: number }, opts: { timeoutMs: number; signal?: AbortSignal; pollMs?: number }): Promise<string>`
  — poll the queue file; return the first line that parses and matches. The queue is renamed away, read, and the
  other lines appended back, so a link that lands meanwhile is kept. Drop lines whose `expires` is in the past. Timeout → throw.
- `downloadFile(url: string, dest: string, opts: { signal?: AbortSignal; onProgress?: (bytes: number, total?: number) => void; fetchImpl? }): Promise<{ bytes: number }>`
  — stream to `dest + ".part"`, rename on success, delete `.part` on failure.
- `fileName(url, fallback)` — last URL path segment, decoded, sanitized (no `/`, no leading dot).

### nxm/ (free-account link handler, not a service)
- `nxm/pi-mods-nxm` — bash: append `$1` (must start with `nxm://`) plus newline to `${PI_MODS_HOME:-$HOME/.Game/mods}/nxm-queue`
  (mkdir -p; `umask 077`), then `notify-send "pi-mods" "Download link queued"` if available. Exit 0.
- `nxm/pi-mods-nxm.desktop` — `Type=Application`, `NoDisplay=true`, `MimeType=x-scheme-handler/nxm;`,
  `Exec=<abs path to pi-mods-nxm> %u`. The install script writes the absolute path.
- `nxm/install-nxm-handler.sh` — run by the operator outside the sandbox: write the .desktop file to
  `~/.local/share/applications/pi-mods-nxm.desktop` with the real path, `xdg-mime default pi-mods-nxm.desktop x-scheme-handler/nxm`,
  `update-desktop-database ~/.local/share/applications` if present, print `xdg-mime query default x-scheme-handler/nxm`.

### index.ts (extension wiring)
- Registers ONE tool `mods` with `defaultActive: false`, `executionMode: "sequential"`, a short `promptSnippet`
  and `promptGuidelines` (these reach the prompt only while the tool is active).
- Actions: `info`, `search`, `download`, `plan`, `install`, `list`, `undo`, `update_check`, `scan`, `adopt`,
  `dll_scan`, `remove` (name, paths → remove plan; install asks "Remove N files"), `dlssg` (read-only check).
- Activation: only the `/mods` command. `/mods` alone activates and shows the status; `/mods <text>` activates
  (adds `mods` to the active tools and records `pi.appendEntry("pi-mods", { active: true })`) and then
  `pi.sendUserMessage(text)` (`deliverAs: "followUp"` when `ctx.isIdle()` is false). `/mods key` saves the key.
  No `input` or `before_agent_start` handler. `session_start` re-activates when the entry exists. Never in a child
  session (`ctx.sessionManager.getHeader()?.parentSession`).
- `install` and `undo` require a yes from `ctx.ui.confirm` (plan table / file list). No UI (`!ctx.hasUI`) → refuse.
