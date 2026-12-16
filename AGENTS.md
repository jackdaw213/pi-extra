# pi-extra

Pi add-ons: one folder per extension, each self-contained.
`~/.pi/agent/extensions/` and `~/.pi/agent/skills/` point at these folders.

## Layout

- `clipboard-image/` — clipboard smart-paste (queued images, text) + Konsole keytab.
- `kde-agent/` — desktop and game control: `desktop_script`, screenshots, takeover gate, Dynamic Island, KDE agent daemon.
- `mods/` — Nexus mod install, update and undo.
- `session-name/` — names new sessions from the first message.
- `team-solve/` — a saved SubagentWorkflow (one coding task, small agent team).
- `web-fetch-fallback/` — skill: fetch ladder for pages that block normal fetching.

Each folder has its own `README.md` with install steps. `README.md` at the root
is the index.

## Gate

    make check

It runs each folder's own test and type-check command:

- `clipboard-image`: `npm run typecheck` (tsc strict) then `npm test` (headless harness). Needs `npm ci` once.
- `mods`, `kde-agent`: `npm test` (node:test plus the Python unittest suites).
- `web-fetch-fallback`: `python3 -m unittest discover -s web-fetch-fallback/scripts`.

`session-name/` and `team-solve/` hold no tests, so `check` skips them.

## Invariants

- One folder per extension. No cross-folder imports; a folder stands alone.
- Every user-facing change updates that folder's `README.md` in the same commit.
- Docs state the current state as facts: no dates, no change history, no plan labels.
- `~/.pi/agent/extensions/<name>` is a symlink to the folder; install steps use `ln -sfn`.
  The workflow registry does not follow symlinks, so `team-solve` installs with `cp`.
- Never commit secrets, tokens, or home-lab addresses.
