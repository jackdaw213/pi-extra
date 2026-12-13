# Pi desktop assistant: final research report (2026-12-12)

Status: research only. Nothing is installed or changed.

**Superseded decisions (2026-12-12):** decision models (section 6, d1 in section 7.2) are NOT used. Folders: `pi-extra/game-control` and `kde6-extra/agent`. The implementation plans are `REPORT-game-control.md` and `REPORT-agent.md`. The KDE agent is a general fast assistant, not only for games.

## 1. Goal

1. Pi sees the screen and uses the mouse and keyboard to operate any app.
2. A popup assistant: press a shortcut, a panel slides up from the bottom of the screen, you speak (text is optional), and Pi answers by voice and text. It has all Pi tools: skills, browser, web search.
3. Game help, for **any** game (Minecraft was only an example):
   - Find a guide video, play it in picture-in-picture (PiP) next to the game, and jump to the step you need.
   - Watch the guide and tell you the steps.
   - Control the game with the mouse and keyboard: repeated actions, AFK (away from keyboard) tasks, and the boring parts of a guide.
4. Constraints from the operator:
   - Use the local model (strata).
   - Use screen-based control only. No game-specific mods or APIs.
   - Robustness is more important than speed.
   - Use System One decision models (for example Jev) if they are not too heavy.

## 2. Short answers

| Question | Answer |
|---|---|
| Is it only "install a Pi package"? | **No.** One package (computer-use-linux) gives normal desktop control. Games, AFK routines, the guide helper, and the popup are new code (section 9). |
| Has anyone done all of it? | No. Good parts exist for each layer. Nobody combines them into a popup assistant that also plays games. |
| Can Jev run here? | **No.** Jev is a closed, hosted API (TypeSafe AI). It reads text only, no images. Open "Jev-like" models exist. One of them, Liquid AI **d1**, reads images and is small (section 6). |
| Which folder? | Split into two parts: the Pi tools go in `pi-extra`, and the popup goes in `kde6-extra`. Details in section 10. |

## 3. This PC (checked from the sandbox)

| Item | Value |
|---|---|
| Desktop | Arch Linux, KDE Plasma 6.8.3, KWin 6.8.3, Wayland |
| CPU / GPU / RAM | Ryzen 7 7700 (8 cores, 16 threads), RTX 3080 10 GB (**9.4 GB used** by strata now), 61 GB RAM (full while the model runs) |
| Input injection | `/dev/uinput` is writable for user `jackdaw` (ACL). No ydotool, wtype, or kdotool installed. |
| Session services | Session D-Bus, `xdg-desktop-portal` (KDE backend), `org.kde.KWin`, and AT-SPI (the accessibility service) all respond from the sandbox. |
| Tools present | yt-dlp, ffmpeg, mpv, kscreen-doctor, qdbus6, wl-copy, node, python3, gst-launch-1.0 |
| Local model | strata on `127.0.0.1:8081`: `qwen4-35b-a3b` (UD-Q5_K_XL), input `text` + `image`, 524K context, `PARALLEL=1` |
| Voice input | pi-voice, Qwen3-ASR-0.6B on the CPU |

The local model accepts images, so it can read screenshots. The GPU has almost no free memory, so every extra model runs on the CPU unless strata is stopped.

## 4. Desktop control: what exists

| Project | Linux Wayland / KDE | Verdict |
|---|---|---|
| **computer-use-linux** (agent-sh, MIT, v0.7.68, commit 2026-12-09) | Yes. KWin window list and focus, portal or uinput input, KDE clipboard text, AT-SPI trees, screenshots. On KWin 6.3+ it clicks through a virtual pen and touchscreen (`kwin-pen`, `kwin-touch`), so the user's pointer does not move. | **Best fit.** Native Pi package: `npm:@avifen/computer-use-linux` (lazy-loaded tools). It has a `doctor` readiness report. |
| Open Computer Use (~2.2K stars) | Experimental. Linux window tools "not supported yet". Wayland screenshots fail or are black. | No. |
| cua-driver (trycua) | KDE only partly. Issue #1982: on Plasma 6.7 the input does not dispatch. | No. |
| Hermes Agent computer use | Uses cua-driver. Pure Wayland without XWayland gives empty captures. | No. |
| UI-TARS Desktop (ByteDance) | No Linux desktop app (SDK only). | No. |
| kwin-mcp (isac322) | Isolated KWin sessions only, not your real desktop. | No. |
| Agent S v3, TuriX-CUA, computer-use-mcp | X11 only. | No. |

How the agent "sees":
- **Accessibility tree (AT-SPI)**: a text list of buttons, fields, and labels that Qt/GTK/Chromium apps expose. Cheap and exact.
- **Screenshot**: needed for canvas apps and **all games**. Games expose no accessibility tree, so the agent works from pixels only.

## 5. The local model: limits that matter

1. **One conversation at a time.** strata runs `PARALLEL=1`. When the popup session and a terminal Pi session take turns, each one evicts the other's KV cache (stored prompt state). A cold 150K-token turn took 405 s (`GPU-server-monitor/REPORT-2026-11-07-conversation-cache.md`). Rule: one active agent conversation at a time, and a short context for the popup session.
2. **Speed per step.** Each screenshot adds image tokens. Expect several seconds to tens of seconds per action. Ways to cut this: accessibility tree first, crop to the target window, smaller screenshots, JPEG.
3. **Click accuracy.** Generic models are weaker than special GUI models at "click at x,y". Make it robust with: clicks by element name (AT-SPI), a numbered grid or marks on the screenshot ("set of marks", so the model picks a number), and a check screenshot after each action.
4. **Memory.** RAM and VRAM are full while Qwen4 runs. Small helper models (ASR, TTS, a small decision model) must run on the CPU.

## 6. System One / decision models (Jev and the open alternatives)

### 6.1 What a System One model is

Name from Kahneman's "fast and slow thinking". A System One (decision) model does not write text. You give it a **state** and **typed questions** in code (choice, yes/no, score). It returns a probability for every allowed answer in **one forward pass** (one run of the model). It is much faster than an LLM that must generate an answer, and its output is always valid for your code.

### 6.2 Jev (TypeSafe AI, launched 2026-09-15)

| Item | Fact |
|---|---|
| Access | **Hosted API only.** No weights. Needs a `jv_live_` key. |
| Input | Text or structured state. **No images** ("for now"). |
| Speed | 70-500 ms claimed. Independent tests: about 5-10x faster than a small LLM. |
| Price | $0.042 per million input tokens, output free. |
| Weak points | It reads the state correctly but picks the wrong action in 73% of its errors ("Reading Right, Acting Wrong", Oct 2026). The order of the options changes the answer. It missed all 129 indirect attack inputs in one security test. |
| Fit here | **No.** Not local, and it cannot see the screen. |

### 6.3 Open alternatives that matter here

| Model | Weights / license | Size | Images | Fit |
|---|---|---|---|---|
| **Liquid AI d1-omni-600M** (Oct 2026) | Open, LFM Open v1.0 (free below $10M revenue) | 587M | **Yes** (text + image, or text + audio) | **Best fit for CPU.** Answers questions about a screenshot ("is the inventory full?", "which of these 5 screens is this?"). Early research release, no published speed. |
| **Liquid AI d1-3B** | Same license, llama.cpp support | 3.12B | **Yes** | More accurate. 8 ms per question on an RTX 4090, but our GPU is full, so it runs on the CPU here: estimate about 1-3 s per screenshot (not measured). |
| OpenJev 1.7B / 4B / 8B | Open (Apache-2.0, research-only training data) | 3.5-15 GB | No | Text only. Made for browser-agent steps. Could pick elements from the accessibility tree, but not for games. |
| trycua CUA-S1 | Open (MIT, Apache-2.0 adapters) | 0.7M to 4B | Partly | Forms only. Game control scored **0.000** in review tests. No. |
| NanoJev, jevlike | Open (MIT) | 0.6B / train your own | jevlike demos use images | Doom/Snake demos only. Not general. |
| djev-dev, Jev-Omni, Cloudflare Clef | Open (Apache-2.0) | 12B-30B | Yes | Too large for this PC next to Qwen4. |

### 6.4 How to use a decision model safely

The research shows that these models read state well but choose actions badly. So use them **as fast eyes, not as the decision maker**:
- Good: "Is the fishing bobber under water? yes/no", "Which screen is open: inventory / map / dialog / game?", "Did the last click work?".
- The routine code (section 7) decides what to do with the answer.
- Low confidence → wake System 2 (Qwen4).

## 7. Game control (any game, screen-based)

### 7.1 Input problems specific to games

- **Camera and aiming use relative mouse motion.** Games lock the pointer and read raw motion. Absolute "move to x,y" does not turn the camera. A small uinput helper (virtual mouse plus keyboard, for example python-evdev) must send relative motion, held keys ("hold W for 3 s"), and key chords. computer-use-linux does not cover this. **New work.**
- **Capture.** A continuous loop needs a fast frame source. The ScreenCast portal (PipeWire) asks for consent once and can remember it. Then a helper reads frames at 10-60 fps without a dialog for each frame.
- **Anti-cheat.** Synthetic input breaks the terms of online games and can get the account banned. Single-player or offline games only (same rule as the DLSS mod in PERSONAL-NOTES).

### 7.2 Proposed three-layer design (System 2 + System 1)

| Layer | What | Speed | Runs on |
|---|---|---|---|
| **System 2: planner** | Qwen4 (strata). It looks at screenshots, understands the task, writes and fixes a **routine**, and talks to you. | Seconds to tens of seconds | GPU (strata) |
| **System 1a: fast checks** | Pixel or region color, template match (find this icon), image difference, OCR (read text such as a counter). | Under 50 ms | CPU, no model |
| **System 1b: decision model** | d1-omni-600M or d1-3B answers typed questions about the frame when simple checks are not enough. | ~0.3-3 s (estimate) | CPU |
| **Executor** | Runs the routine: input steps, waits, checks, loops, time limits. Stops and wakes System 2 when a check fails or the screen is unexpected. | Real time | CPU |

Example routine (AFK fishing): "cast → wait until the bobber region changes → click → check the catch message with OCR → repeat. If the inventory-full check says yes, or nothing happens for 60 s, stop and wake System 2."

This is robust because no slow model sits in the fast loop, and every step has a check.

### 7.3 Learned action models (not recommended now)

| Model | Status |
|---|---|
| NVIDIA NitroGen (493M, open, non-commercial) | Gamepad output only, 256x256 frames, Windows scripts. Best on gamepad games. Optional later experiment (needs a Linux port and a virtual gamepad). |
| miHoYo Gamer (Nov 2026) | Code only, no weights. 35B MoE on an H200. Not usable. |
| ByteDance Lumine (7B) | Paper and a community reimplementation. No official weights. |
| HiSTEVE 1.0 | Paper. Same System 1/2 idea. Research only. |
| Meta V-JEPA 2 | World model for robot arms. Not a game agent. |

### 7.4 Expected results

| Task | Expected result |
|---|---|
| Menus, inventories, crafting screens, settings, launchers | Good (turn-based screenshot loop) |
| AFK and repeated actions with clear visual signs | Good (routine + System 1 checks) |
| Follow a guide step by step in a slow game | Medium. Slow, with a check after each step. |
| Real-time movement, combat, aiming | Poor. Not a target. |

## 8. Guide helper (any game)

1. Find a guide: web search plus YouTube.
2. Get the content: `yt-dlp` subtitles (automatic captions). If none exist, use local ASR on the audio.
3. Make the steps: sample frames with `ffmpeg` at scene changes and subtitle times. Qwen4 reads the frames and text and writes a step list with timestamps.
4. Show it: `mpv` in a small window with a KWin rule "keep above" (stays on top of the game; your `keep-above-outline` effect marks it). Control mpv through its IPC (inter-process communication) socket: "step 3", "pause", "replay 10 s", "slower", "bigger", "side by side".
5. Act on it: give the step list to the game-control agent (section 7).

All tools are installed. Only the skill and the mpv control code are new.

## 9. What is new code (the Pi side is not only a package)

| Part | Install or build | Where it lives |
|---|---|---|
| Desktop control (apps) | **Install** `npm:@avifen/computer-use-linux` | Pi package (settings) |
| Game input helper (relative mouse, held keys, chords) | Build | Pi extension tool |
| Frame source (ScreenCast portal / PipeWire) | Build | Same extension |
| System 1 executor + checks + d1 decision model client | Build | Same extension (or a small local service) |
| Guide helper | Build | Pi skill + small mpv control script |
| Popup panel, shortcut, voice in/out, KWin rules | Build | KDE app (section 11) |

## 10. Folder choice

Your repo READMEs say: `pi-extra` = "my pi add-ons", `kde6-extra` = "everything I change on my KDE desktop".

**Recommendation: split by what each part depends on.**
- `~/GitHub/pi-extra/computer/` (name open): the game input tool, frame source, System 1 executor, decision model client, and guide skill. They work in any Pi session: terminal, popup, or phone (pi-remote).
- `~/GitHub/kde6-extra/pi-assistant/` (name open): the popup panel (LayerShellQt), shortcut, ASR and TTS, and KWin rules. It talks to Pi only over RPC, so it has no Pi code inside.

Other options: one new repo `~/GitHub/pi-desktop-assistant` with both parts (simpler to start, but against the "one home" rule of both repos), or everything in `pi-extra` (the popup is KDE-only, so it fits `kde6-extra` better).

Note: both repos are read-only from the sandbox. Start Pi with the repo as the launch directory to make it writable, or the agent writes scripts that you run.

## 11. Popup assistant design

| Part | Proposal |
|---|---|
| Window | PySide6 + QML with LayerShellQt (KDE's library for panels that dock to a screen edge). It slides up from the bottom center. Reference: `teodorgross/Dynamic-Island-Plasma-Wayland` (PySide6 + LayerShellQt on Plasma). |
| Shortcut | The app registers its own KGlobalAccel shortcut. KGlobalAccel sends press **and** release, so hold-to-talk is possible. **Known bug** (KDE bug 484525): releasing another key also "releases" the held shortcut. Workaround: use a dedicated non-modifier key (for example F13 on your Sofle keyboard via ZMK). Fallback: press to start, stop on silence (VAD, voice activity detection). |
| Text input | Default is voice. To type: start typing while the panel is open, or a second shortcut opens it in text mode, or click a keyboard icon. |
| Brain | A daemon keeps one `pi --mode rpc` session (Pi's JSON control mode) with all extensions, skills, and tools, inside the same sandbox as today. Model: strata `local`. |
| Speech in | Qwen3-ASR-0.6B (the pi-voice model), CPU. |
| Speech out | Kokoro-82M: about 400 MB RAM, about 3-4x faster than real time on a 6-core CPU (sources, not measured here). Piper is the lighter fallback. Speak one sentence at a time while the reply streams. Test the voice and CPU load first. |
| Stop | A global stop shortcut: stop the agent, release all held keys and buttons, end the routine. |

CPU load while all parts run: Qwen4 offload + ASR + TTS + d1 share 8 cores. They do not run at the same time in most cases (you speak → model thinks → TTS speaks), but measure this in phase 2.

## 12. Safety and sandbox

- **Desktop control goes around the sandbox.** Pi runs in a read-only systemd sandbox, but an agent that types can type into a normal Konsole outside it and run any command. Proposed rules:
  - No typing into terminals unless you ask for that task.
  - A window allow-list for each task.
  - Ask before sending messages, buying, deleting, or entering passwords.
- An on-screen indicator while the agent acts (computer-use-linux has one; KWin supports the layer-shell protocol it needs).
- The stop shortcut always works, also during a routine.
- Install steps that write `~/.config` (autostart, shortcut, KWin rules) run outside the sandbox: one install script that you run, the same as pi-remote `--units`.

## 13. Proposed phases

Each phase: its own git worktree and branch, main-agent tests, squash merge.

| Phase | Work | Test |
|---|---|---|
| 1 | Install computer-use-linux. Run `doctor`. Measure strata speed and accuracy on 10 desktop tasks. | Pass/fail list and time per step |
| 2 | Popup: panel, shortcut, ASR, RPC daemon, text mode, Kokoro vs Piper (CPU and RAM measured). | Voice → action → spoken reply, end to end |
| 3 | Guide helper skill with mpv PiP and IPC control. | One real guide, "step N" works |
| 4 | Game input helper + ScreenCast frame source. | Camera turn and movement in one offline game |
| 5 | System 1 executor, fast checks, d1-omni-600M checks, escalation to Qwen4, stop key. | One AFK task runs 30 min unattended |
| 6 (optional) | d1-3B vs d1-omni-600M accuracy and speed; NitroGen for gamepad games. | Measured table |

## 14. Decisions for the operator

1. Folder layout: split `pi-extra` + `kde6-extra` (recommended), one new repo, or all in `pi-extra`?
2. Start with phase 1 only, or plan phases 1-3 together?
3. Push-to-talk key: a dedicated key (for example F13 on the Sofle), or press-to-start with silence stop?
4. Popup Pi session inside the same sandbox as now (recommended)?
5. Which offline game is the first test for phases 4-5?
6. Accept the safety rules in section 12 as defaults?

## Sources

- computer-use-linux: https://github.com/agent-sh/computer-use-linux
- Landscape report (Aug 2026): https://gist.github.com/YoraiLevi/387c7b27fea0dc5bf871180f87cdf480
- cua KDE issue: https://github.com/trycua/cua/issues/1982
- Open Computer Use review: https://www.reviewramble.com/mcp-tools/open-computer-use
- Jev overview: https://vandatateam.com/blog/jev-system-one-model-agents
- System One weak points: https://www.aiacceleratorinstitute.com/system-one-models-why-fast-ai-agents-act-wrong
- CUA-S1 review: https://baeseokjae.github.io/posts/cua-s1-system-one-computer-use-review-2026 and https://news.ycombinator.com/item?id=49767564
- Open System One list: https://github.com/yanng981/awesome-system-one
- OpenJev: https://github.com/alanhuangyoo/OpenJev
- Liquid AI d1: https://huggingface.co/LiquidAI/d1-3B, https://huggingface.co/LiquidAI/d1-omni-600M, https://www.marktechpost.com/2026/10/07/liquid-ai-releases-open-weight-d1-3b-and-d1-omni-600m-multimodal-decision-models-with-zero-output-tokens
- NitroGen: https://huggingface.co/nvidia/NitroGen
- Gamer (miHoYo): https://github.com/RainBowLuoCS/Gamer
- Lumine: https://arxiv.org/abs/2511.08892
- KGlobalAccel release bug: https://bugs.kde.org/show_bug.cgi?id=484525
- LayerShellQt PySide6 example: https://github.com/teodorgross/Dynamic-Island-Plasma-Wayland
- KDE PiP keep-above rule: https://discuss.kde.org/t/how-to-keep-picture-in-picture-windows-automatically-on-top-in-plasma/25374
- Kokoro TTS on CPU: https://tts.center/en/projects/kokoro-82m
