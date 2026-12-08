# pi-mods

Install, update and undo Nexus Mods from a pi session. One tool, `mods`, that stays inactive until you turn it on with `/mods`.

Supported game: Cyberpunk 2077 (`cyberpunk2077`). The game table is `lib/config.ts`.

## Requirements

- `7z` on PATH (extracts zip, 7z and rar archives).
- A Nexus Mods API key for search, info, update checks and downloads by API. Premium accounts download
  directly. Free accounts click "Mod Manager Download" in the browser; see the nxm handler below.
- Linux desktop: `busctl` (desktop portal) or `xdg-open` to open Nexus pages.

## Setup

1. Save the API key (the key is never printed or sent to the model):

   ```
   /mods key
   ```

   The key goes to `~/.pi/secrets/nexus-api-key` (mode 600). Override with `PI_MODS_KEY_FILE`.

2. Free accounts only: register the nxm handler once, outside the sandbox:

   ```
   mods/nxm/install-nxm-handler.sh
   ```

   It writes `~/.local/share/applications/pi-mods-nxm.desktop` and makes it the handler for `nxm://`.
   Clicking "Mod Manager Download" on Nexus then queues the link for the session.

3. Check the setup any time with `/mods`. It shows the key state (yes/no), the nxm handler, the game
   install roots and the manifest counts.

If Steam does not find the game, set the install root in `<state home>/config.json`:

```json
{ "gameRoots": { "cyberpunk2077": "/path/to/Cyberpunk 2077" } }
```

## Using it

The tool is off by default. Nothing turns it on from the text you type:

- `/mods` turns it on for the session and shows the status (key, nxm handler, games, manifests).
- `/mods <text>` turns it on and sends `<text>` as your request, e.g. `/mods update all Cyberpunk mods`.
  While the agent is busy the text is queued as a follow-up.

A resumed session keeps it on. Subagents never get it.

The model drives the flow; you confirm the mutating steps in a dialog:

1. `download` fetches the archive (or takes `archive_path=`) into `archives/<game>/`, extracts it to
   `staging/<game>/`, and shows the file tree.
2. `plan` shows what would be written: adds, overwrites, conflicts with other mods, removals on update.
   Nothing is written to the game yet.
3. `install plan_id=...` asks you to confirm. It refuses to run over another mod's files unless the
   plan was approved with `allow_conflicts`.
4. `undo id=...` removes a mod, restores what it overwrote, and reverts to the previous version after
   an update. It asks first, and refuses when files were edited since the install (unless `force`).

Several mods at once: `download items=[{"mod_id":42,"file_id":11},{"mod_id":43}]`. Free accounts: every Nexus
page opens together, so click "Mod Manager Download" on each. Each mod is then fetched, extracted and staged in
turn. A mod that fails shows as `Failed <mod>: <error>`; the other mods still download. Do not pass `items`
together with `url`, `mod_id` or `archive_path`.

Updates: `update_check` lists the outdated mods and ends with a `Next:` line. Run that `download` once for all of
them, then `plan` and `install` each mod.

Other actions: `info`, `search`, `list`, `update_check` (newest file per installed mod, rate limit left),
`scan` (unowned files in the mod folders) and `adopt` (record unowned files as a mod, no backups).

DLL mods and DLSS frame generation:

- `dll_scan` lists the `.dll`, `.asi` and `.ini` files (and links) in the game's EXE folder and its `plugins`
  folder, with PE version strings, owner, protected flag and a tag. Tags `conflict` and `obsolete` mark DLSS
  Enabler, OptiScaler, dlssg-to-fsr3 and old dlssg_sm86 copies; `check` marks ReShade and Special K.
- `dlssg` checks the dlssg-run install (`PI_MODS_DLSSG_HOME`, default `~/.Game/dlssg-sm86`): the source files,
  the links in the game folder, the ASI loader, the conflicts, the Steam launch option and the last launch
  logs. It writes nothing; Steam's launch option is set by hand.
- `remove name=... paths=[...]` plans the removal of unowned, unprotected files (dirs expand). Install asks
  "Remove N files" and backs them up; `undo id=removed-<slug>` restores them. Remove a conflicting file only
  after the operator agrees.


## State home

Default `~/.Game/mods`, override with `PI_MODS_HOME`:

- `archives/<game>/` downloaded archives
- `staging/<game>/` extracted archives, with a `<slug>.json` note each
- `manifests/<game>/<id>.json` installed mods (files, sha256, backups)
- `backups/<game>/` files overwritten or removed by an install
- `plans/` saved plans
- `nxm-queue` links waiting for the session
- `config.json` user config

Protected game files (ASI and RED4ext loaders, the DLSS-G proxy links and its settings) are never written,
overwritten or removed.

## Development

```
cd mods && npm test
```

Tests build fake games, archives and state homes in `/tmp/pi-mods-test-*` and never touch the real
game, Steam or the network (the nxm download test uses a local server on 127.0.0.1).

Layout: `index.ts` (pi entry, imports only), `lib/extension.ts` (registration, activation, `/mods`),
`lib/actions.ts` (one function per action, no pi imports), `lib/ops.ts` (plan, install, undo, adopt, scan),
`lib/nexus.ts` (API client, nxm parsing and queue), `lib/dll.ts` (dll_scan), `lib/dlssg.ts` (dlssg check),
`lib/pe.ts` (version strings of DLLs), `lib/steam.ts`, `lib/fomod.ts`, `lib/safety.ts`,
`lib/archive.ts`, `lib/fsutil.ts`, `lib/manifest.ts`, `lib/config.ts`, `lib/types.ts`. See `DESIGN.md`.
