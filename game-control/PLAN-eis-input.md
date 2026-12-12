# Plan: input through KWin EIS (no portal dialogs)

Status: plan. Build after the desktop_script benchmark.

## Problem

computer-use-linux sends keyboard input on KDE through the XDG RemoteDesktop
portal. Every new process asks "Allow remote control?" unless a restore token
exists. The token is single-use and shared, so parallel processes (pi tools,
desktop_script runner, one pi process per test task) still get dialogs.

## Fact (checked 2026-12-12)

KWin's private D-Bus interface `org.kde.KWin.EIS.RemoteDesktop.connectToEIS(i
capabilities)` returns a libei file descriptor and a cookie, with no dialog,
also from inside the pi sandbox (tested: keyboard|pointer, then `disconnect`).
kwin-mcp (isac322, MIT) uses the same route in its live mode
(`src/kwin_mcp/input.py`: ctypes over `libei.so.1`). libei 1.6.0 is installed
(a kwin dependency).

## Design

A small input daemon in game-control (`input/eis.py`, Python, ctypes, no new
packages), one process per pi session, started on demand:
- connect with `connectToEIS(keyboard|pointer)`, negotiate devices, keep them
  emulating;
- commands over a Unix socket in `/tmp/game-control/` (JSON lines): key
  (evdev code, press/release), chord, type text (US layout; other text through
  the clipboard), pointer absolute move/click, pointer RELATIVE motion (games),
  scroll, hold with duration, `release_all`;
- `release_all` on stop, error, socket close and exit; `game-control stop`
  (plan section 4.6) calls it.

Use from:
1. desktop_script: prelude helpers `key()`, `type()`, `click(x,y)` that talk to
   the daemon, so scripts never use the portal keyboard;
2. game input helper (plan section 4.2): the same daemon, relative motion and
   held keys;
3. computer-use-linux keeps reading only (AT-SPI tree, windows, screenshots)
   plus its KWin pen/touch background clicks.

## Tests

- unit: keycode tables, command parsing, release_all bookkeeping (fake fd);
- live, on a test window only (KCalc started with host-run): type `123*45=`,
  read the result through AT-SPI; relative motion check with a test page in the
  zen-test browser; release_all after a held key;
- no "Remote Control Requested" dialog during the whole run.

## Open

- Credit kwin-mcp (MIT) if code is adapted.
- Security: any process in the sandbox can get input this way (same as
  /dev/uinput today). Part of the postponed sandbox decision.
