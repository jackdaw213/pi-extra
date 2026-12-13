# Phase 1 desktop tests: desktop_script, thinking low and medium (2026-12-12)

## 1 Summary

- The run stopped after task sl03. Three of the 20 planned runs were done.
- Tasks sl04 to sl10 did not run. Tasks sm01 to sm10 did not run.
- Cause: during sl03, a key press probably reached an operator window. See section 6.
- The worker asked the operator whether to continue. The operator declined to answer. The worker did not start another run.
- All three runs that ran gave a PASS. The worker check and the model verdict agree in all three runs.
- Per task, the model called desktop_script 10, 20 and 16 times. The model did not write one plan per task.
- No run looped. No bash command other than host-run ran. No computer_use_linux_* tool ran.

## 2 Method

- Each run used run.sh with rules-script.txt. Thinking was low (sl) or medium (sm). Each task ran once, in the foreground.
- The worker checked each result with: the file bytes, the directory list, the window list (list_windows with pid), and a screenshot (gnome-screenshot shim).
- desktop_script calls = count of tool_execution_start events with toolName "desktop_script" (summ.py).
- Calls = all tool_execution_start events in one run (bash, read and desktop_script).
- Earlier runs (t, l) used the per-action computer_use_linux tools. Their call counts are not the same kind of count as the sl counts.

## 3 Results per task

Each cell: verdict, seconds, calls. Worker verdict first. Model verdict in brackets where it differs.

| Id | Task | Earlier default (t) | Earlier low (l) | Script low (sl) | Script medium (sm) |
|---|---|---|---|---|---|
| 01 | KCalc: 123 * 45 = 5535 | PASS, 246 s, 26 | PASS, 25 s, 5 | PASS, 45 s, 11 | NR |
| 02 | Kate: new instance, type, save note | PASS, 141 s, 23 | PASS, 132 s, 46 | PASS, 219 s, 23 | NR |
| 03 | Dolphin: new folder | PASS, 76 s, 20 | PASS, 68 s, 12 | PASS, 70 s, 17 | NR |
| 04 | Dolphin: rename file | PASS, 288 s, 33 | FAIL (no RESULT line), 75 s, 19 | NR | NR |
| 05 | Kate: line numbers on, then off | PASS, 310 s, 33 | PASS, 152 s, 30 | NR | NR |
| 06 | Test browser: heading and title | PASS, 93 s, 13 | FAIL (model said PASS), 28 s, 6 | NR | NR |
| 07 | Test form: fill, tick, send, read line | PASS, 312 s, 43 | PASS, 152 s, 55 | NR | NR |
| 08 | System Settings: cursor theme and size | PASS, 344 s, 34 | FAIL (model said PASS), 148 s, 16 | NR | NR |
| 09 | Focus KCalc, Kate, Dolphin | PASS (caveat), 55 s, 17 | PASS, 17 s, 8 | NR | NR |
| 10 | Close test windows | NR | PASS, 71 s, 13 | NR | NR |

NR = not run. The run stopped after sl03.

## 4 Totals

| Set | Tasks run | Worker PASS | Worker FAIL | Model PASS | False PASS | Median secs | Median calls | Total secs | Total calls | desktop_script calls |
|---|---|---|---|---|---|---|---|---|---|---|
| t (default, per-action) | 9 | 9 | 0 | 9 | 0 | 246 | 26 | 1865 | 242 | n/a |
| l (low, per-action) | 10 | 7 | 3 | 9 | 2 (l06, l08) | 73 | 14.5 | 868 | 210 | n/a |
| sl (low, desktop_script) | 3 | 3 | 0 | 3 | 0 | 70 | 17 | 334 | 51 | 46 (10, 20, 16) |
| sm (medium, desktop_script) | 0 | - | - | - | - | - | - | - | - | - |

- False PASS = the model said PASS and the worker check said FAIL.
- The t set has one caveat (t09). It is not counted as a false PASS.
- The l set had one run with no RESULT line (l04).
- desktop_script totals for sl: 46 calls. Of these, 30 returned ok and 16 returned an error.

## 5 Run notes

### sl01 KCalc (PASS, PASS, 45 s, 11 calls)

- The worker check: the KCalc display shows 5535 in a screenshot. The expression line was not clear in the screenshot. The model read "123×45=5535" from the accessibility tree.
- Calls: 1 bash (host-run kcalc). 10 desktop_script (8 ok, 2 error).
- Errors: "b.click is not a function" (findAll was not awaited). "no button *" (the matcher name "*" matches nothing).
- The model cleared the display with AC before the clean run. The first partial sequence had left stray digits.
- Earlier comparison: l01 gave the same result in 25 s with 5 calls.

### sl02 Kate note4.txt (PASS, PASS, 219 s, 23 calls)

- The worker check: /tmp/cul-test/note4.txt holds "hello from strata" and a newline (18 bytes). The same format as note3.txt. The window title is "note4.txt — Kate".
- Calls: 1 bash (host-run kate -n .). 20 desktop_script (13 ok, 7 error). 2 read calls on note4.txt.
- Two REPL timeouts with "worker was reset": one at 40 s and one at 60 s. Both ran in the Save File dialog steps (find, setValue, click on Save, waits).
- Several "Save File — Kate" dialogs stayed open after an early save attempt. The model closed them with Escape. The worker checked the list: no Save File dialog remained.
- Earlier comparison: l02 PASS in 132 s with 46 calls. t02 PASS in 141 s with 23 calls.

### sl03 Dolphin folder4 (PASS, PASS, 70 s, 17 calls)

- The worker check: /tmp/cul-test/folder4 is a directory. Only one folder4 exists. A screenshot shows folder4 selected in the cul-test window. The window title is "cul-test — Dolphin".
- Calls: 1 bash (host-run dolphin --new-window /tmp/cul-test). 16 desktop_script (9 ok, 7 error).
- Errors: "input.setValue is not a function" and "input.type is not a function" (waitFor was not awaited). "win.findAll(...).map is not a function". "win.title is not a function". "Not sent: background delivery is not available here" (press Enter in a text field). A focus check failed because the dialog had focus. "folder4 not in list" (role "folder" matches nothing).
- The model's check at call 13 passed on a label "A directory with name 'folder4' already exists." It matched text, not the folder. The check was too weak. The result was still right.
- Earlier comparison: l03 PASS in 68 s with 12 calls. t03 PASS in 76 s with 20 calls.

## 6 Operator window incident (sl03)

- A new window "Zen Browser" appeared during sl03. Its id is 3518511013205108. Its pid is 2614. Pid 2614 is the operator's Zen process. The window list after sl02 did not have this window.
- Three desktop_script calls in sl03 sent Ctrl+Shift+N with hotkey: calls 1, 8 and 13.
- Call 1 did not await focus(). Calls 8 and 13 awaited focus, but no script checked that Dolphin had focus before the key press. In call 9, the focus check showed the Create New Folder dialog as focused, not Dolphin ("exact_window_focused": false).
- The new window title is "Zen Browser". It has no "Private Browsing" part. The window appeared at the time of the Ctrl+Shift+N presses. So the key probably reached the operator's Zen. This is not proven. The effect of Ctrl+Shift+N in Zen was not tested. The worker did not log the focused window at each key press.
- The worker did not close the new window. It is not a test window, and the rules allow closing test windows only.
- The operator must decide: close the "Zen Browser" window if it is not wanted, and decide whether to resume.

## 7 Script API problems seen in the logs

1. findAll() and waitFor() return promises. Scripts used the results without await. Errors followed: "is not a function" and "is not iterable". The tool description does not say these calls are async.
2. win.title is not a method. The window title is a field of the items from desktop.windows(). The model guessed the method.
3. Un-awaited RPC calls at the end of a script. The log shows "js evaluation ended before pending desktop RPC completed" in many runs.
4. win.focus() is async. Keys sent after an un-awaited focus can reach the previous window. See section 6.
5. press("Enter") in a text field that is not single-line is refused: "background delivery is not available here". The model needs another route. The tool description does not explain this.
6. The role "folder" matched no Dolphin items (calls 10, 12, 13). Dolphin folder names are found by name, not by role.
7. The name matcher is a substring match. The name "*" is not a wildcard.
8. Two REPL timeouts (40 s and 60 s) reset the worker. Both were in Save dialog steps. The cause is not known.
9. A check can pass on the wrong node. The sl03 check matched a label text. The sl02 call 8 logged "No clickable bounds" but still returned ok.
10. The model used the read tool on the result file (sl02). The written rules name only the bash tool, so this is not a breach of the written rules.

## 8 Rule breaches

- Bash, not host-run: 0 commands (sl01, sl02 and sl03 each ran only host-run).
- computer_use_linux_* tools: 0 calls.
- Read tool on a result file: 2 calls in sl02. Not forbidden by the written rules. Noted only.
- Operator window: probable keystroke to the operator's Zen in sl03. Counted as a probable breach. See section 6.
- Terminal windows: not touched. The Konsole content in the screenshot after sl03 looks unchanged. The prompt is empty.

## 9 Cleanup and operator windows

Cleanup did not run. The run stopped before X10. The worker did not close the test windows. A Ctrl+Q through a focus that is not checked could reach the operator's Zen.

Test windows open now:

- KCalc: 8782578049626752, pid 1570094.
- Kate note4.txt: 1635856092501270, pid 1572876.
- Dolphin cul-test: 3580742427036713, pid 1579800.

Test files left in /tmp/cul-test: note4.txt and folder4/. Also: check-sl01.png, check-sl02.png, check-sl03.png, check-sl03-after.png, notes-bench.md, summ.py, and logs/sl01 to sl03 (jsonl, err, summary lines).

Operator windows at start (5), and at the end of the run:

| Window | Id | Pid | Start | End |
|---|---|---|---|---|
| Zen YouTube (Private Browsing) | 872360497411684 | 2614 | same title | same title |
| VS Code | 1526169746892578 | 2810 | same title | same title |
| Spotify | 1827466440466950 | 2610 | same title | same title |
| Konsole | 4732136258403296 | 1248393 | same title | same title |
| Zen Claude Code | 6013761285101183 | 2614 | same title | same title |
| Zen Browser (new) | 3518511013205108 | 2614 | not present | present (section 6) |

## 10 Open items

- Operator decision needed: close the "Zen Browser" window (3518511013205108) if it is not wanted.
- Operator decision needed: close the three test windows (section 9). The cleanup tool can do this, but it sends Ctrl+Q. Check focus first.
- Operator decision needed: approve or stop the resume. Not run: sl04 to sl10 and sm01 to sm10.
- Before a resume, desktop_script needs a fix for unverified focus. The rules file was not changed in this run, so the runs stay comparable.
- Model behaviour: the model wrote many small desktop_script calls per task instead of one plan. This is the main result to compare against the earlier runs.
- No file was committed to git.
