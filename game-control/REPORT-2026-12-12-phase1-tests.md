# Phase 1 Desktop Tests: Partial Report (2026-12-12)

## 1. Status

The operator stopped the run after task t09. Task t10 did not run.

Nine tasks ran (t01 to t09). Each task has one run. No task failed or timed out by the worker check, so no task was re-run.

The test windows were closed where possible. Two test windows remain open (see section 6).

## 2. Results

"My verdict" is the worker check: screenshot, file, or config value. "Model verdict" is the verdict that strata gave.

| Id | Task | My verdict | Model verdict | Secs | Tool calls | Failure cause or note |
|---|---|---|---|---|---|---|
| t01 | KCalc: calculate 123 * 45 | PASS (5535 on display) | PASS | 246 | 26 | Run before launcher fix (start about 13:44, before the Kvantum link at 13:44:49). The first KCalc instance exited on its own after a kreadconfig6 dialog flashed. The model started a second instance. |
| t02 | Kate: new instance, type text, save note.txt | PASS (note.txt holds "hello from strata") | PASS | 141 | 23 | Run before launcher fix (13:48). A KIO error dialog appeared on Ctrl+S. The model clicked OK. |
| t03 | Dolphin: create folder alpha | PASS (alpha exists) | PASS | 76 | 20 | Dolphin showed an "Error — Dolphin" dialog (KIO tags worker). The model clicked OK. One focus refusal before the input went in. |
| t04 | Rename note.txt to done.txt | PASS (done.txt 18 B, note.txt absent) | PASS | 288 | 33 | F2 did not reach the file list. The model used File > Rename. The model made a screenshot in /tmp/cul-test and deleted it. |
| t05 | Kate: line numbers on, then off | PASS (margin empty at end) | PASS | 310 | 33 | The start state was ON. The model turned it OFF first, which the task did not ask for. An early click hit Save and raised a dialog. The model cancelled it. |
| t06 | Zen private window: example.com, read heading and title | PASS (answer contains "Example Domain") | PASS | 93 | 13 | The live page and the screenshot show no heading. The page replaced the active tab in the operator Zen private window (same window id 872360497411684). The model used curl in bash, which the rules forbid. |
| t07 | Zen form: fill, tick, send | PASS (line "SUBMITTED name=Ada Lovelace email=ada@example.com color=green agree=true") | PASS | 312 | 43 | Same shared Zen window. set_value did not work. A click on Send did not register. Tab x4 and Enter sent the form. |
| t08 | System Settings: read cursor theme and size | PASS (Vimix-dark; size unset, default 24) | PASS | 344 | 34 | The config did not change. The model used curl and find on / in bash, which the rules forbid. |
| t09 | Focus KCalc, Kate, Dolphin (cul-test) | PASS, with caveat (three correct focus results; cul-test Dolphin focused at end) | PASS | 55 | 17 | The test windows had gone before t07 (section 4). The model started KCalc, Kate, and Dolphin itself. The Kate window was a new "Welcome — Kate" instance, not the note.txt window. The first Kate focus check returned Konsole. A retry worked. |
| t10 | Close test windows | NOT RUN | not run | - | - | Stopped by the operator. The "Example Domain" and "CUL Test Form" Zen window is the operator YouTube window. |

Theme check: the check screenshots show dark theme for KCalc (t01), Kate (t02, t05, t09), Dolphin (t03, t04, t09), and System Settings (t08). No unthemed desktop app was seen. The Zen page content is web content, not a desktop theme.

## 3. Re-runs

No task failed or timed out. No "r" re-run was made.

## 4. Main failure causes and tool problems

1. Launcher dialog (t01). A kreadconfig6 "not writable" dialog flashed. The first KCalc instance exited. The operator fixed the launcher during the run.
2. Shared Zen window (t06, t07). `zen-browser --private-window URL` did not open a new window. It put the page into the existing operator private window. The window id stayed 872360497411684. The active tab changed. The operator YouTube tabs stayed in the window.
3. Rule breach (t06, t08). The model used curl and find in bash to read web and source content.
4. Dolphin start error dialogs (t02, t03, t09). A KIO "tags" error dialog appeared each time Dolphin started.
5. Input problems (t02, t03, t04, t07, t09). set_value and EditableText writes were refused. A press_key call had no key argument. Clicks on Send did not register. Focus checks were refused or raced.
6. Test windows vanished (section 5). KCalc, the note.txt Kate window, and the cul-test Dolphin window were in the window list at the end of t06 (14:02). They were not in the list at the start of t07 (about 14:05). No test step closed them. The cause is unknown.
7. Cleanup. Ctrl+Q closed KCalc, the Kate instance, and System Settings. Ctrl+Q did not close the cul-test Dolphin window, even after a second press.

## 5. Operator windows

| Window at step 0 | Status at the end |
|---|---|
| Zen private, YouTube (id 872360497411684) | Present. Title is the YouTube title again. The YouTube tabs are still there (checked in the full accessibility tree). The active tab changed during t06 and t07. A "CUL Test Form" tab was seen at 14:17. It is not in the tree now. The worker did not close it. |
| Zen, "Claude Code — Zen Browser" (6013761285101183) | Present. |
| VS Code (1526169746892578) | Present, hidden, as at step 0. |
| Spotify Premium (1827466440466950) | Present. |
| Konsole, "pi-extra : systemd-run" (4732136258403296) | Present. |
| Dolphin "Pictures — Dolphin" | Not present. It was not in any window list in this session, including step 0. |

## 6. Open items for the operator

- Still open: window "cul-test — Dolphin" (id 7779132911426677, pid 1441862) and its "Error — Dolphin" dialog (id 3110042237446735). Close them by hand.
- t10 is not run. The Zen window that t10 names holds the operator YouTube tabs. Decide how it closes, or skip the Zen part.
- Find out who closed KCalc, the note.txt Kate window, and the cul-test Dolphin window between 14:02 and 14:05.
- Check the Dolphin "Pictures" window. It was not in this session at step 0.
- Worker rule breaches: t06 and t08 used curl and find in bash.
- Worker files: check-*.png in /tmp/cul-test and /tmp/cul/cleanup.mjs. The cleanup script used stdin close, not kill, to end its MCP child.
