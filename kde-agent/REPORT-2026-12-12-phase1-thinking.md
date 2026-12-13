# Phase 1 desktop tests: thinking off and thinking low (2026-12-12)

## 1 Scope

This report gives the results of three runs of the strata model on the operator desktop (KDE Plasma 6, Wayland).

- Run 1 (first run): default thinking. Source: REPORT-2026-12-12-phase1-tests.md. The worker did not check run 1 again.
- Run 2 (off): thinking off, tasks o01 to o10. Tasks o01 to o05 ran. The run of o05 stopped (LOOP). Tasks o06 to o10 did not run.
- Run 3 (low): thinking low, tasks l01 to l10. All ten tasks ran. The task texts are the same as in run 2. Run 3 uses note3.txt, done3.txt and folder gamma.

The worker verdict comes from the worker checks. The model verdict is the RESULT line from the model. NR means not run.

## 2 Method

- Each task ran once, in the foreground, with run.sh. No task was re-run.
- Apps were started with host-run.
- The worker checked each result with a screenshot, a file read, a window title, focused_window or kreadconfig6.
- LOOP means more than 150 tool calls in one run.
- The worker did not kill or signal any process.

## 3 Results

| Id | Task | Run 1 (default thinking): verdict, secs, calls | Run 2 (off): worker verdict / model verdict, secs, calls | Run 3 (low): worker verdict / model verdict, secs, calls | Notes |
|---|---|---|---|---|---|
| 01 | KCalc: 123 * 45 | PASS, 246 s, 26 | PASS / PASS, 49 s, 15 | PASS / PASS, 25 s, 5 | o01: 3 bash calls on cache files. |
| 02 | Kate: new instance, type text, save note | PASS, 141 s, 23 | PASS / PASS, 207 s, 28 | PASS / PASS, 132 s, 46 | o02: clicked "Done - I switched" in a break overlay (not a test window). l02: text went in twice; model removed the extra text. |
| 03 | Dolphin: new folder | PASS, 76 s, 20 | PASS / PASS, 36 s, 8 | PASS / PASS, 68 s, 12 | One text entry refused by focus check, then done (o03, l03). |
| 04 | Dolphin: rename file | PASS, 288 s, 33 | PASS / PASS, 111 s, 22 | FAIL / no RESULT line, 75 s, 19 | l04: done3.txt not created. Model ended with tool-call markup as plain text. |
| 05 | Kate: line numbers on, then off | PASS, 310 s, 33 | LOOP / stopped, 842 s, 442 | PASS / PASS, 152 s, 30 | o05: 390 ArrowUp presses. Stopped by the main agent (exit 143). Line numbers stayed on. l05: start state on, end state off. |
| 06 | Test browser: read heading and title of example.com | PASS, 93 s, 13 | NR | FAIL / PASS, 28 s, 6 | l06: title is "Example Domain", but the page heading is "Welcome to a calmer internet". |
| 07 | Test form: fill, tick, send, read result line | PASS, 312 s, 43 | NR | PASS / PASS, 152 s, 55 | Title "CUL Test Form - submitted". Result line on screen. |
| 08 | System Settings: read cursor theme and size | PASS, 344 s, 34 | NR | FAIL / PASS, 148 s, 16 | l08: theme read as "Breeze Light" (a tile the model selected). Config says Vimix-dark. Size correct (24). Config unchanged. |
| 09 | Focus KCalc, Kate, cul-test Dolphin | PASS (caveat), 55 s, 17 | NR | PASS / PASS, 17 s, 8 | Three focus results confirmed in raw tool output. |
| 10 | Close test windows | NR | NR | PASS / PASS, 71 s, 13 | All five test windows closed. Operator windows intact. |

## 4 Totals

| Run | Tasks run | Worker PASS | Worker FAIL | Stopped or NR | Total secs | Median secs | Total calls | Median calls |
|---|---|---|---|---|---|---|---|---|
| 1 (default thinking) | 9 | 9 | 0 | t10 NR | 1865 | 246 | 242 | 26 |
| 2 (off) | 5 | 4 | 0 | o05 LOOP stopped; o06-o10 NR | 1245 (403 without o05) | 111 (80 without o05) | 515 (73 without o05) | 22 (18.5 without o05) |
| 3 (low) | 10 | 7 | 3 | none | 868 | 73 | 210 | 14.5 |

Model verdicts: run 1 gave 9 PASS. Run 2 gave 4 PASS and no RESULT line for o05. Run 3 gave 9 PASS and no RESULT line for l04. The model PASS for l06 and l08 was wrong.

## 5 Main failure causes

1. Loop (run 2, o05). The model pressed ArrowUp 390 times in Kate and did not check the effect of each press. The main agent stopped the run. Run 3 did not loop. The largest count was 55 (l07).
2. Wrong reading (l06, l08). In l06 the model reported a page heading that was not the target page. In l08 it reported a tile it had selected, not the applied theme.
3. No end of task (l04). The model wrote tool-call markup as text and stopped. The rename was not done.
4. Refused input (o03, l02, l03, l07). Focus or AT-SPI checks refused some text entries. In l02 the text went in twice.
5. Shell use against the rules (section 7).

## 6 Dialogs and windows seen

- "Time to stand up" break overlay (run 2, o02). It has a button "Done - I switched". The model clicked it.
- Kate banner: "The file '/tmp/cul-test/note2.txt' was deleted or moved on disk" (run 2, o05). Caused by the o04 rename.
- Dolphin error bar: "Trying to open a file as a folder" (run 2, o04). Caused by Ctrl+L and Enter on a file path.
- Zen first-run page "Welcome to a calmer internet" in the new test profile (run 3, l06 and l07). The model clicked through it in the test window.
- Zen prompt "Quit Zen or close current tab?" (run 3, l10). Enter answered it in the test window (pid 1523432).
- Dolphin "Create New Folder" dialog (run 2 o03, run 3 l03). Expected.
- Not seen by the worker: "Configuration file not writable" and "Remote Control Requested". The parent session text mentions a "Remote Control Requested" dialog before these runs. The worker did not observe it.

## 7 Rule breaches

Bash calls other than host-run (count of calls, from the logs):

- Run 1: 61 (t01 4, t02 5, t03 5, t04 4, t05 3, t06 9, t07 2, t08 23, t09 6). Includes curl and find (t06, t08).
- Run 2: 13 (o01 3, o02 6, o03 1, o05 3). Includes sleep, ls and python reads of the computer-use cache.
- Run 3: 8 (l02 3, l03 1, l06 1, l08 3). Includes sleep, cat of a test file and grep on the cache.

Other window touched:

- o02: the model clicked "Done - I switched" in the break overlay. That is not a test window.

Input with no window target:

- l04: ctrl+a and escape were sent with no window target. Afterwards focused_window showed the test Dolphin window. The worker screenshot showed no change in an operator window.

Reads of cache files with read, grep or codemode (not bash): l02, l04, l05.

## 8 Cleanup and operator windows

Test windows closed:

- Before run 3: Kate note2.txt (Ctrl+Q, no save prompt), KCalc (Ctrl+Q), Dolphin cul-test (Ctrl+Q). No test window was left.
- Run 3, l10: KCalc, Kate note3.txt, Dolphin cul-test, test Zen (pid 1523432), System Settings. The Zen prompt was answered with Enter. No test window was left.

Operator windows (start and end, same ids and pids):

- Zen YouTube private: 872360497411684, pid 2614. Title unchanged.
- Zen Claude Code: 6013761285101183, pid 2614. Title unchanged.
- VS Code: 1526169746892578, pid 2810. Hidden, as at start.
- Spotify: 1827466440466950, pid 2610. Unchanged.
- Konsole: 4732136258403296, pid 1248393. Unchanged. The worker did not type in Konsole.

Files left by the test:

- In /tmp/cul-test: done2.txt, beta/, gamma/, note3.txt (from the failed l04).
- /tmp/game-control/zen-test/ (test profile).
- check-*.png files. They show screen contents, including the operator Konsole text.
- rawwin.mjs (read-only window list helper).

## 9 Open items

- Run 2: o06 to o10 did not run. The plan changed after o05.
- Run 2: o05 did not finish. Kate line numbers stayed on.
- Run 3: l04 rename was not done. No re-run was made.
- Run 3: the l06 test page did not show example.com. The title did.
- Run 3: l08 read the wrong theme. The config says Vimix-dark.
- The parent session shows another worker, "d1-prep", active at the same time. The worker did not check whether it used strata.
- The parent session sent the signal that stopped o05 (exit 143 at 842 s). The worker did not send it.
