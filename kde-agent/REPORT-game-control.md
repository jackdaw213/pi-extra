# game-control: Pi tools for desktop and game control (implementation report)

Target folder: `~/GitHub/pi-extra/game-control/`
Source research: `REPORT-2026-12-12-research.md` (same folder as this file when copied).
Partner project: `~/GitHub/kde6-extra/agent/` (the popup assistant). Read `REPORT-agent.md` for the interface between the two parts.
Date: 2026-12-12. Status: plan only. Nothing is built yet.

## 1. Goal

Give every Pi session (terminal, popup, phone) the ability to:
1. See the screen and operate normal desktop apps with the mouse and keyboard.
2. Control **any** game with the mouse and keyboard through the screen only: no game mods, no game APIs.
3. Run long repeated tasks (AFK, farming, crafting loops) robustly without the model in the fast loop.
4. Find a guide video, make a step list, and show it in picture-in-picture (PiP) on top of the game.

Robustness is more important than speed. The model is the local strata model.

## 2. Out of scope

- Decision models (Jev, d1, OpenJev): not used.
- Learned game policies (NitroGen, Gamer, Lumine): not used.
- Game-specific mods or APIs (mcpfabric, Baritone, Mineflayer): not used.
- Online games with anti-cheat: never. Single-player and offline games only.

## 3. Known facts about this PC (checked 2026-12-12 from the sandbox)

| Item | Value |
|---|---|
| Desktop | Arch Linux, KDE Plasma 6.8.3, KWin 6.8.3, Wayland |
| CPU / GPU / RAM | Ryzen 7 7700 (8 cores), RTX 3080 10 GB (9.4 GB used by strata), 61 GB RAM (full while the model runs) |
| `/dev/uinput` | Writable for `jackdaw` (ACL), also inside the sandbox |
| `/dev/input/event*` | Readable inside the sandbox (ACL) |
| `/run/user/1000` | **Read-only** inside the sandbox. Put sockets and state in `/tmp/game-control/` or `~/.cache/game-control/`. |
| Session D-Bus | Reachable. `org.freedesktop.portal.Desktop` (KDE backend), `org.kde.KWin`, AT-SPI (`org.a11y.Bus`) all answer. |
| Installed tools | yt-dlp, ffmpeg, mpv, kscreen-doctor, kreadconfig6, qdbus6, wl-copy, node, python3, gst-launch-1.0 |
| Not installed | ydotool, wtype, kdotool, grim, cargo |
| Model | strata `127.0.0.1:8081`, `qwen4-35b-a3b` UD-Q5_K_XL, text + image input, `PARALLEL=1` (one conversation at a time; a second one evicts the KV cache) |

## 4. Parts

### 4.1 Desktop control for apps: install, do not build

- Package: **computer-use-linux** (agent-sh, MIT, v0.7.68). Pi install: `pi install npm:@avifen/computer-use-linux` (lazy-loaded native tools). Check the Pi-Bolt equivalent and the patch pipeline rules in `~/.pi/agent/PI-NOTES.md` first.
- What it gives: AT-SPI accessibility trees (text list of buttons and fields), screenshots, KWin window list and focus, click / drag / scroll / type / key, a check screenshot after each action, `doctor` readiness report, and an on-screen activity indicator.
- KDE notes from its README:
  - On KWin 6.3+ it clicks through a virtual pen and touchscreen (`kwin-pen`, `kwin-touch`), so the user's pointer does not move. It refuses when the KWin `[Tablet] SyncWithMouse` option is on.
  - Literal text on Plasma goes through the KDE clipboard (Klipper).
  - Env overrides: `COMPUTER_USE_LINUX_FORCE_PORTAL_POINTER=1`, `..._KEYBOARD=1`.
- The folder `game-control/` holds only the notes and a skill with usage rules for it (section 6). The package itself goes in Pi settings.

### 4.2 Game input helper: build

computer-use-linux does not do what games need. Build a small uinput device (python-evdev or a raw uinput writer):
- **Relative mouse motion** (camera and aim). Games lock the pointer and read raw motion, so absolute "move to x,y" does not work.
- **Held keys and buttons** with durations: "hold W 3 s", "hold left mouse 1.5 s".
- **Chords and sequences** with exact timing: "Shift+click", "press E, wait 200 ms, press 1".
- **Release all**: one call releases every key and button the device holds. Call it on stop, on error, and on exit.
- Calibration: measure pixels-per-degree for camera turns per game, and save it per game.

### 4.3 Frame source: build

- A screenshot per call is too slow for a loop. Use the **ScreenCast portal** (PipeWire): one consent dialog, then a persistent permission (portal `persist_mode`). Read frames at 10-60 fps with GStreamer (`pipewiresrc`) or Python.
- Crop to the game window (window geometry from KWin scripting, which computer-use-linux already uses).
- Fallback: computer-use-linux `screenshot`.

### 4.4 Routine runner (System 1): build

The model (System 2) is slow. The runner is fast and has no model inside.
- Qwen4 looks at the screen, then writes a **routine**: a small JSON or DSL (domain-specific language) program with input steps, waits, checks, loops, and limits.
- The runner executes the routine in real time with cheap checks only:
  - pixel or region color,
  - template match (find this icon; OpenCV),
  - image difference (did the region change?),
  - OCR (read text, for example a counter; tesseract or a small OCR model on the CPU).
- **Escalation:** when a check fails, a timeout passes, or the screen does not match, the runner stops, releases all input, saves a screenshot, and returns to the model with the reason. The model fixes the routine or asks the user.
- **Limits in every routine:** max run time, max loops, and max time without progress.
- Example (AFK fishing): cast → wait until the bobber region changes → click → OCR the catch message → repeat. If "inventory full" or 60 s without a catch → stop and escalate.

### 4.5 Guide helper: build (skill + small script)

1. Find a guide: web search plus YouTube.
2. `yt-dlp` gets subtitles (automatic captions). If none: local ASR on the audio.
3. `ffmpeg` samples frames at scene changes and at subtitle times. Qwen4 reads frames and text and writes a step list with timestamps.
4. `mpv` plays it in a small window. KDE keeps it on top with a KWin "keep above" rule. The rule itself is installed by the KDE `agent` project (it writes `~/.config`). Control mpv through its IPC socket (`--input-ipc-server=/tmp/game-control/mpv.sock`): go to step N, pause, replay 10 s, speed, size, position.
5. The step list can feed a routine (4.4) or a turn-based screen session.

### 4.6 Stop control: build

- A stop command that always works: stop the routine, release all input, close the uinput device.
- Interface for the KDE `agent` project: a CLI `game-control stop` and a Unix socket in `/tmp/game-control/` (not `/run/user`, which is read-only in the sandbox).
- `/dev/input` is readable in the sandbox, so the runner can also watch for a stop key itself (for example the Escape key held for 1 s). Read only that key, log nothing else.

## 5. Interface with the KDE agent project

| Direction | What |
|---|---|
| agent → Pi | `pi --mode rpc` session started inside the same sandbox (see pi-remote `shared/spawn.mjs` for the sandbox-parity `systemd-run` wrapper). The agent sends prompts and an `abort` command. |
| agent → game-control | `game-control stop` (CLI or socket) from the global stop shortcut. |
| game-control → agent | Nothing required. Optional: status lines (routine running, step N) over the socket for the popup to show. |
| Shared file paths | `/tmp/game-control/` (runtime), `~/.cache/game-control/` (calibration, screenshots, guide downloads). |

## 6. Pi integration

- One Pi extension (manifest dir, not a loose `*.ts` file, see PI-NOTES "Extension loading") with tools: `game_input`, `game_frames` (crop and grab), `routine_run` / `routine_status` / `routine_stop`, `guide_open` / `guide_control`.
- A skill `game-control/SKILL.md` with the rules:
  - Accessibility tree first, screenshots second. Crop to the target window. Scale screenshots down.
  - For coordinates, draw a numbered grid on the screenshot and pick a cell number (set of marks).
  - Take a check screenshot after each action.
  - Never type into a terminal window unless the user asks for that task.
  - Ask before sending messages, buying, deleting, or entering passwords.
  - Use a window allow-list per task.
- Keep tool declarations small (lazy-tools pattern in PI-NOTES) so the popup session stays cheap.
- Install path: symlink into `~/.pi/agent/extensions/` and `~/.pi/agent/skills/`, the same as the other pi-extra parts.

## 7. Safety

- Desktop control goes around the read-only sandbox: an agent that types can type into an unsandboxed terminal. The skill rules in section 6 are required.
- The computer-use-linux indicator stays on while the agent acts.
- Every routine has limits (4.4) and the stop control (4.6).

## 8. Phases

Each phase: own git worktree and branch, main-agent tests, squash merge (`Merge branch '<branch>'`).

| Phase | Work | Test |
|---|---|---|
| 1 | Install computer-use-linux. Run `doctor`. Measure strata on 10 desktop tasks (open an app, change a setting, fill a form, use Dolphin, use a browser). | Table: pass/fail, time per step, failure causes |
| 2 | Game input helper (relative mouse, held keys, chords, release all) + stop control. | Camera turn and walk in one offline game; stop releases everything |
| 3 | Frame source (ScreenCast portal, crop to window). | 30 fps frames of the game window, no dialog after the first consent |
| 4 | Routine runner + checks + escalation + limits. | One AFK task runs 30 min unattended and stops correctly on a planted failure |
| 5 | Guide helper skill + mpv IPC. | One real guide: step list correct, "step N" jumps to the right time |

## 9. Open decisions

1. First test game for phases 2-4 (offline, single-player).
2. Routine format: JSON (simple to check) or a small Python-like DSL (more flexible).
3. OCR engine: tesseract (installed size small) or a small OCR model.

## 10. Sources

- computer-use-linux: https://github.com/agent-sh/computer-use-linux
- Landscape report (Aug 2026): https://gist.github.com/YoraiLevi/387c7b27fea0dc5bf871180f87cdf480
- cua KDE issue (why not cua-driver): https://github.com/trycua/cua/issues/1982
- Computer-use agent latency limits: https://ashishsrivastav.com/blog/computer-use-agents-architecture-limits
