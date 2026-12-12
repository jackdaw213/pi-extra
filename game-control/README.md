# game-control

Pi tools for desktop and game control. Plan: `REPORT-game-control.md`.
Research: `REPORT-2026-12-12-research.md`.

Desktop control for apps comes from the package `npm:@avifen/computer-use-linux`
(installed in Pi settings). This extension adds what that package lacks.

## Screenshots without files in ~/Pictures (KDE)

On KDE Plasma, computer-use-linux captures through the desktop portal. The
portal writes every capture to `~/Pictures/Screenshot_*.png`, and the sandbox
cannot delete it. At load time this extension:

- writes a shim `~/.cache/game-control/bin/gnome-screenshot`. It takes the
  `gnome-screenshot -f <path>` interface (the only external screenshot program
  computer-use-linux can call) and captures with Spectacle
  (`spectacle -i -b -n -f -o <path>`), straight to the temp path;
- gives Spectacle its own config (`~/.cache/game-control/spectacle-config/`),
  so a capture never goes to the clipboard;
- puts the shim dir first on `PATH` and sets
  `COMPUTER_USE_LINUX_SCREENSHOT_BACKEND=gnome-screenshot`.

It does nothing outside KDE, when `COMPUTER_USE_LINUX_SCREENSHOT_BACKEND` is
already set, or when `GAME_CONTROL_SCREENSHOT=portal`.

## Install

    ln -sfn ~/GitHub/pi-extra/game-control ~/.pi/agent/extensions/game-control

Then `/reload`. Compiled Pi-Bolt: recompile after a change.

## Notes

- After `pi-bolt install` the package postinstall is blocked by npm
  `allowScripts`. Run `node npm/install.js` in
  `~/.pi/agent/npm/node_modules/@avifen/computer-use-linux` once.
- AT-SPI must be on: `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`.
- Inside the sandbox, KDE CLI programs (`kreadconfig6`, `spectacle --help`)
  can hang. Always call them with `timeout`.
