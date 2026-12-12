# game-control

Pi tools for desktop and game control. Plan: `REPORT-game-control.md`.
Research: `REPORT-2026-12-12-research.md`.

Desktop control for apps comes from the package `npm:@avifen/computer-use-linux`
(installed in Pi settings). This extension adds what that package lacks.

## Sandbox launcher for computer-use-linux

At load time the extension writes `~/.cache/game-control/bin/computer-use-linux`
and sets `COMPUTER_USE_LINUX_BIN` to it. Only the computer-use-linux process
gets the changed environment; the pi process keeps its own. The launcher fixes:

- **Runtime dir.** The package keeps its capture lock, indicator socket and
  virtual-pen lock in `$XDG_RUNTIME_DIR`. `/run/user/1000` is read-only in the
  sandbox, so every screenshot failed (`could not open indicator capture
  lock`). When that dir is not writable, the launcher uses
  `~/.cache/game-control/runtime` (0700) and makes `WAYLAND_DISPLAY` absolute.
- **Screenshots (KDE).** The package captures through the desktop portal, which
  writes every capture to `~/Pictures/Screenshot_*.png` (the sandbox cannot
  delete them). The package has no Spectacle backend; its only pluggable
  program is `gnome-screenshot -f <path>`. The shim
  `~/.cache/game-control/shim/gnome-screenshot` has that name and runs
  Spectacle (`spectacle -i -b -n -f -o <path>`) straight into the temp path,
  with its own config (`~/.cache/game-control/spectacle-config/`), so a capture
  never goes to the clipboard.

Opt-outs: `GAME_CONTROL_LAUNCHER=off`, `GAME_CONTROL_SCREENSHOT=portal`. A
`COMPUTER_USE_LINUX_BIN` or `COMPUTER_USE_LINUX_SCREENSHOT_BACKEND` that is
already set wins.

## desktop_script: one plan per call

`desktop_script` runs one JavaScript plan on the desktop. The model writes
the whole task as one script. The script runs in the computer-use-linux REPL.
Each step runs at native speed. One model turn does many steps.

Parameters:

- `code` (string): the script. Top-level `await` and `return` work.
- `timeout_s` (number): stops the run after this many seconds. Default 90,
  maximum 600. The REPL stops every run at 120 s.

The result shows `ok` or `ERROR:` first. Then it shows `value`, `logs` and
the number of screenshots. Up to two screenshots come back as images.

How the process works:

- One REPL process runs per pi session. It starts on the first call.
- Calls run one at a time. Desktop input is stateful.
- If the process exits or stops answering, the next call starts a new one.
- The pi session shutdown stops the process.

Prelude helpers. Each script gets these before its own code:

- `check(cond, msg)`: throws `msg` when `cond` is false.
- `waitUntil(fn, {timeout = 10000, interval = 250})`: calls `fn` until it
  returns a truthy value. It throws on timeout. An error from `fn` stops the wait.

Terminal guard. Terminal windows are off limits. The guard covers Konsole,
kitty, alacritty, foot, WezTerm, gnome-terminal and xterm. It matches the app
id, the window class, or a title that contains "Konsole". The match is case-insensitive.

- `desktop.window()`, `desktop.app()` and `desktop.getWindow()` throw for a terminal window.
- Handles from `desktop.windows()` and `desktop.focused()` throw on any action
  for a terminal window. Their properties stay readable.
- `desktop.click()`, `doubleClick()`, `rightClick()`, `drag()` and `hotkey()`
  throw while a terminal has focus.
- The guard checks names, not content. A browser tab titled "Konsole" is refused too.
- Known gap: `desktop.click(x, y)` checks the focused window only. It does not
  check the window under the pointer.

Environment:

- `COMPUTER_USE_LINUX_BIN`: the program run as `<program> mcp`. Default: the launcher above.
- `GAME_CONTROL_ALLOW_TERMINAL=1` (read at extension load): turns the terminal guard off.
- The extension sets `COMPUTER_USE_LINUX_REPL_ONLY=1` for the REPL process only.

Tests (from this folder): `npm test`. It runs `node --test test/desktop-script.test.mjs`.
Node 22 does not accept a folder as the `--test` argument. The real-REPL tests
run only when the launcher exists. The other tests use a fake MCP server.

## host-run: start apps in the normal session

    bin/host-run <program> [args...]

Starts the program as `app-<name>@<id>.service` in the user's Plasma session
(`systemd-run --user`), outside the sandbox. It gets the real config, theme and
KIO. Use it for every GUI app the agent opens. Note: that `systemd-run --user`
works from the sandbox at all is a sandbox gap (open decision).

## kde-run: start KDE apps in the sandbox

`~/.config` and `~/.local` are read-only in the sandbox. KDE programs
(`kcalc`, `kreadconfig6`, `spectacle --help`, ...) then open a modal
"Configuration file ... not writable" dialog and block until someone clicks OK.
That looked like a hung command.

    bin/kde-run <program> [args...]

It sends config, data and state writes to `/tmp/game-control/kde-xdg/`
(`GAME_CONTROL_KDE_DIR`) and keeps the real dirs readable as lower-priority
`XDG_CONFIG_DIRS` / `XDG_DATA_DIRS`, so theme and settings still apply. Theme engines that read only the primary
config dir (Kvantum, GTK, qt5ct/qt6ct, fontconfig) get symlinks to the real
dirs in the temp config. Only
dirs that are not writable get redirected. Start GUI apps with
`setsid -f bin/kde-run <app>`. Prefer `host-run` for GUI apps: KIO
workers (Dolphin) still fail under kde-run, because they need a socket in
`/run/user`.

## Install

    ln -sfn ~/GitHub/pi-extra/game-control ~/.pi/agent/extensions/game-control

Then `/reload`. Compiled Pi-Bolt: recompile after a change.

## Notes

- After `pi-bolt install` the package postinstall is blocked by npm
  `allowScripts`. Run `node npm/install.js` in
  `~/.pi/agent/npm/node_modules/@avifen/computer-use-linux` once.
- AT-SPI must be on: `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`.
- Inside the sandbox, start KDE programs with `bin/kde-run` (see above), and
  give CLI calls a `timeout`.
