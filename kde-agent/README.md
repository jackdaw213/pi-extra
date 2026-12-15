# kde-agent

Pi tools for desktop and game control, and the KDE agent with its Dynamic Island.

Desktop control for apps comes from the package `npm:@avifen/computer-use-linux`
(installed in Pi settings). This extension adds what that package lacks.

## Sandbox launcher for computer-use-linux

At load time the extension writes `~/.cache/kde-agent/bin/computer-use-linux`
and sets `COMPUTER_USE_LINUX_BIN` to it. Only the computer-use-linux process
gets the changed environment; the pi process keeps its own. The launcher fixes:

- **Runtime dir.** The package keeps its capture lock, indicator socket and
  virtual-pen lock in `$XDG_RUNTIME_DIR`. `/run/user/1000` is read-only in the
  sandbox, so every screenshot failed (`could not open indicator capture
  lock`). When that dir is not writable, the launcher uses
  `~/.cache/kde-agent/runtime` (0700) and makes `WAYLAND_DISPLAY` absolute.
- **Keyboard (KDE).** The launcher starts the input daemon and routes keyboard
  input through it, with no portal dialog. See the ydotool route below.
  `KDE_AGENT_EIS=off` keeps the portal.
- **Screenshots (KDE).** The package captures through the desktop portal, which
  writes every capture to `~/Pictures/Screenshot_*.png` (the sandbox cannot
  delete them). The package has no Spectacle backend; its only pluggable
  program is `gnome-screenshot -f <path>`. The shim
  `~/.cache/kde-agent/shim/gnome-screenshot` has that name and runs
  Spectacle (`spectacle -i -b -n -f -o <path>`) straight into the temp path,
  with its own config (`~/.cache/kde-agent/spectacle-config/`), so a capture
  never goes to the clipboard.

Opt-outs: `KDE_AGENT_LAUNCHER=off`, `KDE_AGENT_SCREENSHOT=portal`, `KDE_AGENT_EIS=off`,
`KDE_AGENT_OVERLAY=off` (the upstream indicator, see the overlay section). A
`COMPUTER_USE_LINUX_BIN`, `COMPUTER_USE_LINUX_INDICATOR_BIN` or `COMPUTER_USE_LINUX_SCREENSHOT_BACKEND`
that is already set wins.

## desktop_script: one plan per call

`desktop_script` runs one JavaScript plan on the desktop. The model writes
the whole task as one script. The script runs in the computer-use-linux REPL.
Each step runs at native speed. One model turn does many steps.

Parameters:

- `code` (string, required): the script. Top-level `await` and `return` work.
- `windows` (string array, required): the windows the script may send input to.
  Give 1 to 8 entries. Each entry is a title or an app id. Matching is a
  case-insensitive substring. An entry must be at least 2 characters. An
  empty entry is refused. List only the windows the task names.
- `timeout_s` (number, optional): stops the run after this many seconds.
  Default 90, maximum 600. The REPL stops every run at 120 s.
- `label` (string, optional, at most 80 characters): 2 to 6 words saying what the script does,
  action first, for example "Save note as note4.txt". The pill shows it as the step of the run.
  Without it, the pill says "Working in <first window>". The log line still names the windows.
- `keep_focus` (boolean, optional): `true` keeps the focus that the run takes. The default,
  `false`, gives the focus back to the window that had it before the run. See "Focus give-back".

The result shows `ok` or `ERROR:` first. If the host added an await, an
`auto-fixed:` line comes next. Then it shows `value` and `logs`. Images come back
only for the files the run sent: `shot()`, `show(file)`, and the screenshots the
script takes itself. At most three come back, the last ones. They also come back
when the run fails. The REPL's own image attachments are not sent. See "Missing
awaits" and "Helpers and region screenshots".

The `focus:` line comes after the logs. It says whether the run took the keyboard
focus, how often, and whether the app moved the focus. A result note after it says
when the focus went back to the window it had before the run. See "How the guard is
wired" and "Focus give-back".

### Missing awaits

The host reads the code before it runs. It adds an `await` where a desktop call has
none. The rules:

- A statement `X.focus;` or `X.activate;` becomes `await X.focus();`.
- A call of a desktop method or a handle method (`desktop.windows()`,
  `win.hotkey(...)`, `el.click()`, and so on) gets an `await`. When the value is read
  from, the call gets parentheses: `(await desktop.windows()).some(...)`.
- A global helper call (`waitWindow(...)`, `clickByName(...)`, and so on) gets an
  `await`. `return helper(...)` with nothing after it is left alone.
- A promise chain (`.then`, `.catch`, `.finally`) is left alone.

A change is kept only when the code still compiles. Strings, template text,
comments and regex literals are not changed. The host adds no line break, so the
line numbers do not move. The result shows one line, for example
`auto-fixed: added await (line 3: desktop.windows, line 7: dlg.focus)`. It names at
most six fixes.

### Window allow-list

Input is refused unless its window matches `windows`.

- Reading is always allowed: `windows()`, `window()`, `focused()`, `find`,
  `findAll`, `waitFor`, `state`, `summary`, `screenshot`.
- Window actions need the window to match: `focus`, `click`, `doubleClick`,
  `rightClick`, `clickAll`, `fillForm`, `type`, `press`, `hotkey`, `scroll`,
  `drag`, `move`, `resize`.
- Element actions need the element's window to match: `click`, `doubleClick`,
  `rightClick`, `setValue`, `type`, `press`, `performAction`.
- Top-level input (`desktop.click()`, `desktop.hotkey()` and so on) goes to the
  window the script targeted last. A call that carries a `window_id` (a window
  handle's `click`, `focus`, `state`, ...) sets the target. The target must match.
  Without a target, top-level input is refused. See "Takeover pause" for the focus.
- A match is checked by title or app id at each call. A title matches with each run
  of spaces counted as one space. A window that opens during the script is checked
  when it is used.
- A dialog that opens during the run is allowed too, as the result notes it once
  (`allowed dialog: <title> (same app as <listed title>)`). Its window must be of the
  same app as a listed window (the same app id, and the same pid when both report
  one), not a terminal, and its accessibility tree must have a dialog, alert or file
  chooser node named as its title. A window that was open before the run is not
  allowed this way. A dialog of another app is refused.

A refused call throws before anything is sent:

    ERROR: window not in allow-list: Zen Browser (allowed: KCalc)

Other refusals:

- A top-level input that names a window or an element by selector (for
  example `name`, `element_index` or `title`) is refused. Use a window handle.
- A window id that is not on the desktop is refused.
- A tool that is not a known read or input (for example `run_batch` or
  `run_shell`) is refused.

Each `desktop_script` call sets its own list. The list does not carry over.

### Window scope

The tree of a window handle is the tree of the whole application. A main window
and its dialogs are in one tree. A helper that read the whole tree could pick the
wrong button. The measured case (KDE Plasma 6, Kate): a `find` on the Save File
dialog for `{role: 'push button', exactName: 'Save'}` returned the main window's
toolbar Save button. Its action opened a second save dialog, and the REPL call
blocked until the timeout.

So the helpers, and `find`, `findAll`, `waitFor` and `look` on a window handle,
read only the nodes of their own window:

- The top node is the frame, dialog, window, alert or file chooser whose name is
  the window title. Repeated spaces count as one space. Of several, the helper
  takes the largest. It ignores a node under 10% of the window area.
- The top node and its children are in scope. Top-level menus and popups (role
  menu, or no name) are in scope too, so `menu()` finds their items.
- If no top node has the title, the helper tries the title the window has now.
  If it still finds none, it keeps every node except the subtrees of top-level
  frames that are named as another open window of the same app.
- `look` shows the scope on its first line: `scoped to dialog "Save File — Kate"`,
  or `not scoped`.
- `scope: false` turns the scope off for one call of `find`, `findAll`, `waitFor`,
  `look`, `clickByName` or `expectText`.

### Clicks at a point, and dialog buttons

`clickTree(win, x, y)` takes a point in tree coordinates. The window's top node
has a position in the tree, and it has margins inside the window rectangle. The
left margin is (window width - node width) / 2. The top margin is the rest: the
title bar. The offset is the margins minus the node's own position. Then
`win.click` gets window pixels. Two measured cases:

- KCalc: window 648 x 524, node 640 x 480 at (0,0). The offset is (+4,+40).
- Zen, with its own decorations: window 1200 x 720, node 1200 x 720 at (56,50).
  The tree point (1236,50) is window pixel (1180,0).

A point outside the window is refused with the numbers. Nothing is clicked.

A push button in a dialog scope is clicked at its centre with the pointer. The
log says `pointer click: <name>`. The AT-SPI action of such a button can block the
REPL while a modal dialog opens or closes. A button without bounds keeps the
element click.

### How the guard is wired

The prelude runs in front of every script. It wraps `desktop.call`, which is
the one function the REPL uses for every desktop RPC. Window handles, element
handles, the top-level input functions, `clickAll`, `fillForm` and a direct
`desktop.call(...)` all pass through it. `cua` is the same object as
`desktop`, so `cua` is guarded too. The wrap is installed once per REPL
process. Each call sets the new list. Each input costs one extra
`list_windows` or `focused_window` read.

Each input takes one route. The route depends on the call. A route that takes no
focus leaves the keyboard focus and the pointer where they are.

| Route | Calls | What the prelude sends | Keyboard focus |
|---|---|---|---|
| `atspi` | `set_value`, `perform_action`; a plain left click on an element with no x/y whose cached node has a first action `click`, `press` or `toggle` | the call | not taken |
| `element` | `type_text` on an element; `press_key` with Enter, Return or space on an element | the call with `delivery: "background"` | not taken |
| `pointer` | `click`, `scroll`, `drag` with x/y on a window handle (also `clickTree` and dialog button clicks) | the call with `delivery: "background"`: a pen tap | the tap gives the window the focus |
| `focus` | every other input: keys with no element (`hotkey`, `win.type`), an element chord, top-level input, an element click with no such action (or a right or double click, a click by name, or an `object_ref`) | the window is focused and checked, then the call | taken |

The prelude keeps the accessibility nodes that `get_app_state` and `get_tree_page`
return. It keys them by `snapshot_id` and keeps the latest four snapshots. A click
with no `snapshot_id` uses the latest snapshot. A click whose element is not in the
cache takes the `focus` route. The pointer, not AT-SPI, performs such a click, and
the pointer raises the window. So the window is focused first and checked.

An `element` or `pointer` call with no route gets a notice from the server, and
nothing is sent. The prelude then focuses the window, checks the focus, and sends
the call again without `delivery`. The prelude never sends input before the focus
is checked. The server sends a later call with no route at once, with focus. So
after one notice, an `element` call waits for the operator first, as a `focus`
call does. The result names each call that the server sent with focus.
An element chord (a key other than Enter, Return and space) has no route. It takes
the `focus` route at once.

The takeover wait runs before each input. A call on an element of a window that is
not focused does not wait. See "Takeover pause".

Each window activation is logged with its tool and reason. The result has one
`focus:` line. It reads `focus: not taken`, or, for example,
`focus taken 2 times: press_key (keys need the focus), click (no background route)`.
At most six items are listed. A run that stops before it reports (a timeout) reads
`focus: not reported`. The reasons are:

- `keys need the focus`: keys with no element, sent to a window
- `input needs the focus`: any other input on the `focus` route
- `no background route`: an element or pointer call that the server could not route
- `script asked for focus`: `win.focus()`, `focusAndCheck`, or a helper that focuses a window
- `a capture needs the window focused`: `shot` or `changed`, after a capture was refused
- `element click uses the pointer`: a click on an element that has no click action in the cache, or a right or double click, a click by name, or an `object_ref`
- `screenshot raises the window`: a capture of a window that is not focused (the server raises it)
- `pen tap gives the window the focus`: a pointer call that gave an unfocused window the focus
- `sent with focus, no background route`: the server sent a call with focus, and reported no route

A focus change that no note of the run explains is reported as
`focus moved to "<title>" by the app`. The app or a dialog it opened took the focus.

### Focus give-back

A run gives the focus back to the window that had it before the run. The prelude
records that window when the run starts. At the end of the run, on success and on
error, the prelude checks the focused window. If it is another window, the prelude
activates the recorded window again and checks the focus. The result has one note:

- `focus given back to "KCalc"`: the recorded window has the focus again.
- `focus not given back: "<title>" is gone`: the recorded window is closed. The focus stays where the run left it.
- `could not give the focus back to "<title>" (focus not verified)`: the desktop did not confirm the focus.
- `focus not given back: "<title>" has it, and the run did not put it there`: see below.

The give-back runs only when the run is the likely cause of the focus change. The
focused window must be a listed window, a dialog the run allowed, a window of the same
app as a listed window, or a window that opened during the run. Another window that
was open before the run (for example, a window the operator clicked) keeps the focus.

The activation is internal. The allow-list does not apply to it, so the recorded
window may be a terminal or a window that the run does not list.

In the KDE agent (`KDE_AGENT_MODE=1`), the recorded window is the one that had the
focus when the operator's prompt started. At the start of each prompt, the agent reads
the focus once through the desktop process. Every run of that prompt gives the focus
back to this window. A failed read, or a read that takes more than 8 s, makes the runs
of the prompt record their own start windows.

`keep_focus: true` skips the give-back. The focus line still reports a move.

Limits of the give-back:

- It does not check the operator's input. If the operator clicks a listed window during a
  run, the focus returns to the recorded window at the end of the run.
- A run that reaches the REPL timeout gets no give-back. The timeout stops the script
  before its end code runs.
- A run that starts with no window focused gets no give-back.
- Top-level `const` and `let` do not carry over to the next run. The run's code is inside
  `try ... finally`, so the REPL does not keep its top-level names.

### Terminal guard

Terminal windows are off limits. The guard covers Konsole, kitty, alacritty,
foot, WezTerm, gnome-terminal and xterm. It matches the app id, the window
class, or a title that contains "Konsole". A terminal stays refused when
`windows` names it.

- `desktop.window()`, `desktop.app()` and `desktop.getWindow()` throw for a terminal.
- Handles from `desktop.windows()` and `desktop.focused()` throw on any action
  for a terminal. Their properties stay readable.
- Input to a terminal throws, by window id or while a terminal has focus.
- The guard checks names, not content. A browser tab titled "Konsole" is refused too.

Environment:

- `COMPUTER_USE_LINUX_BIN`: the program run as `<program> mcp`. Default: the launcher above.
- `KDE_AGENT_ALLOW_TERMINAL=1` (read at extension load): turns the terminal guard off.
  The allow-list still applies. A terminal then works only when `windows` names it.
- The extension sets `COMPUTER_USE_LINUX_REPL_ONLY=1` for the REPL process only.

### Errors and hints

A TypeError gets one hint line. So does an "is not a function" error or an
"is not iterable" error. The likely causes are a missing `await` and
`win.title` used as a method. The hint points to `return desktop.help()`. An
un-awaited desktop call gets its own hint.

A run that writes a step by hand gets one `tip:` line, at the end of the
result. The tip names the helper to use:

- Ctrl+S, or a Save File dialog title, and no `saveAs(`: the tip names `saveAs`.
- F2 on Dolphin or on a window named `cul-test`, and no `dolphinRename(`.
- Ctrl+Shift+N, and no `dolphinNewFolder(`.
- Ctrl+W. It closes a tab or a document, not always the window. The tip says to
  check the window id in `desktop.windows()`.

The host reads the run's own code and its window list. It does not read the prelude.

### Known gaps

- A top-level click or scroll with x/y (no window handle) takes the `focus` route.
  The target window is focused, but the pointer position is not checked against it.
- A pointer click on a window takes the pen route. The tap gives the window the
  keyboard focus, and the prelude cannot prevent it. The `focus:` line counts the tap
  when the window was not focused before it. The give-back returns the focus at the end.
- An app without tablet support can ignore a pen tap. The call then returns `ok`,
  the route is reported as used, and nothing changes on screen. The prelude cannot
  detect this. Read the screen or the tree after a pointer click.
- The pen route needs KWin 6.3 or later. `computer-use-linux doctor` shows it in
  `capabilities.background_pointer`. Without it, the first pointer click gets the
  notice, and the window takes the focus.
- After one notice, each later element call waits for the operator before it is
  sent, as a `focus` call does. The prelude still sends every element and pointer
  call on the background route first.
- Some helpers still take the focus, because keys have no element route: `fill`
  (select-all, then typing, when `setValue` does not stick), `menu` (Escape),
  `saveAs` (Ctrl+S and the dialog's keys), `dolphinRename` (F2, select-all, typing,
  Return), `dolphinNewFolder` (Ctrl+Shift+N, Escape), `dialog` and `focusAndCheck`
  (a dialog takes its keys from the focus), and `shot` and `changed` (a capture that
  the window refuses as not focused).
- The routes are tested on the fake desktop only (`test/fake-desktop.mjs`). No test
  runs the pen route or the AT-SPI text route on a live desktop.
- The title match can hit a page title. A tab titled "Kate ..." in a browser
  matches `Kate`. Use distinct names: the app id, or a full window title.
- The focus check and the send are two steps. Focus can change between them.
  The server verifies focus for window-targeted input, and the prelude verifies it
  before each input.
- The guard runs in the REPL's own JavaScript heap. A script can read or change
  its state. It stops mistakes. It is not a sandbox. The REPL is not a sandbox
  either.
- `screenshot` with a window id raises that window, when the window is not focused. The
  run logs `screenshot raises the window` and gives the focus back at the end. A capture with
  `raise_window: false` is refused for an unfocused window, as the server refuses it.
- The focus give-back does not check the operator's input. See "Focus give-back".
- The run's own focus change is counted in the focus line. A focus change by the app with no
  note is reported as a move. An operator's click during a run is reported the same way.
- `setup_accessibility` and `setup_window_targeting` are allowed. They send no input.
- A fallback click (`clickTree`, used when the REPL refuses an element click) on a
  popup menu item uses the window's offset, not the popup's. The popup's offset is
  not measured.

How the process works:

- One REPL process runs per pi session. It starts on the first call. In the KDE agent it
  starts at the first prompt, because the focus read at the start of each prompt uses it.
- Calls run one at a time. Desktop input is stateful.
- If the process exits or stops answering, the next call starts a new one.
- The pi session shutdown stops the process.

Prelude helpers. Each script gets these before its own code:

- `check(cond, msg)`: throws `msg` when `cond` is false.
- `waitUntil(fn, {timeout = 10000, interval = 250})`: calls `fn` until it
  returns a truthy value. It throws on timeout. An error from `fn` stops the wait.
- The helper library (`waitWindow`, `clickByName`, `fill`, `menu`, `saveAs`,
  `dolphinRename`, `dolphinNewFolder`, `typeInto`, `expectText`, `shot`, `changed`,
  `show`, ...).
  See "Helpers and region screenshots".

Tests (from this folder): `npm test`: the Node and Python suites (see "Takeover pause" for the takeover ones).
Node 22 does not accept a folder as the `--test` argument. The real-REPL tests
run only when the launcher exists and read the desktop only. The example's
lookup test skips when KCalc is not open. The other tests use a fake MCP
server and a fake desktop (`test/fake-desktop.mjs`), so no input reaches the
desktop.

## Takeover pause

While a `desktop_script` run is going, the operator may use the keyboard or the
mouse. The run then waits. It resumes 5 s after the last operator input. The pill
shows the countdown: "No input detected — resuming in N s".

### How it works

- **Idle watch.** `input/idlewatch.c` is a Wayland client. It uses
  `ext-idle-notify-v1` (protocol version 2, input-idle) with a 200 ms timeout. It
  prints `<time> input` when input comes after an idle period, and `<time> idle`
  after 200 ms without input. It is built at extension load into
  `~/.cache/kde-agent/bin/idlewatch`, only when missing or older than the source.
  The build needs gcc, `wayland-scanner`, and pkg-config with `wayland-client` and
  `wayland-protocols`. The protocol headers are generated into
  `~/.cache/kde-agent/build/`, not committed. A failed build turns the pause off
  and prints the reason on stderr at load.
- **Our own input.** All input reaches KWin, so ours and the operator's both show
  as `input`. Every injection is recorded as a span in the journal
  `/tmp/kde-agent/takeover.journal`, one JSON line with a begin and an end time:
  - `input/eis.py` for each op that sends input, and for each batch of ydotool
    datagrams (`mark` in the `Controller`).
  - the REPL, around each input call of a `desktop_script` run (`span` in the
    channel, below).
  An input event inside a span, or up to `INJECT_GRACE_S` (0.3 s) after it, is ours.
- **The watcher.** `input/takeover.py` runs one process, started by `ensure` at
  extension load and before each `desktop_script` run. It runs idlewatch, reads the
  journal, and answers queries on `/tmp/kde-agent/takeover.sock`. A query first
  reads the journal, so a span written before a query always counts. It exits after
  an hour without a request. The pill datagrams come from the watcher: the
  countdown, sent each second while the REPL is waiting, and
  `{"kind":"status","state":"acting"}` when the wait ends.
- **The REPL.** The REPL worker has no file, socket or `require`. The launcher
  sets `COMPUTER_USE_LINUX_NODE_BIN` to `~/.cache/kde-agent/bin/node-repl`, which
  starts the worker's node with `input/repl-channel-preload.mjs`. The preload gives
  each REPL context one global, `__gcChannel`, with three functions: `span`,
  `paused` (the manual flag) and `query` (the watcher). The prelude takes the global
  and deletes it, so user code cannot see it. Node's `--permission` stays on: the
  wrapper grants read access to the `input` folder and read/write access to
  `/tmp/kde-agent/*`, and nothing else.
- **The gate.** Before each input call the prelude:
  1. waits while the watcher says the operator used the input less than 5 s ago,
     or while `/tmp/kde-agent/pause` exists (checked before each query). An `atspi`
     or `element` call on a window that is not focused does not wait;
  2. sends the input by its route (see "How the guard is wired"). The `focus` route
     focuses the target first, and checks the focus;
  3. records the span in the `finally`, so a failed input is recorded too.
  Reads never wait and never record a span.

### Manual pause

    touch /tmp/kde-agent/pause     # the next input waits
    rm /tmp/kde-agent/pause        # the run goes on

The overlay's Pause button sets this flag (`setOperatorPause` in `desktop-script.ts`), and
Resume removes it.

### The budget

The wait counts against the script's timeout (`timeout_s`, at most 120 s). A wait
that would leave less than 10 s of that limit ends the script with
`paused by the user; run the script again`. The model can then run it again.

### Fail-soft

- No channel (the launcher is off, or `COMPUTER_USE_LINUX_BIN` is set by you): the
  script runs with no pause. The log says `takeover pause unavailable: no takeover
  channel`.
- The watcher is not running or does not answer: the script runs with no pause, and
  the log says why (once per script). The result begins with `takeover watch: ...`
  when the watcher could not be started.
- idlewatch is missing or exits: the watcher reports `idlewatch is not built` (or
  the exit status), and the script runs with no pause. idlewatch restarts after 2 s.
- The compositor offers ext-idle-notify version 1 only, or sends no events: no pause.

### Constants

| Where | Name | Value | Meaning |
|---|---|---|---|
| `input/takeover.py` | `IDLE_TIMEOUT_S` | 0.2 | idle after this long without input (passed to idlewatch) |
| `input/takeover.py` | `INJECT_GRACE_S` | 0.3 | an input event this long after an injection is ours |
| `input/takeover.py` | `RESUME_S` | 5.0 | resume after this long without operator input |
| `input/takeover.py` | `WAIT_FRESH_S` | 1.0 | a wait heartbeat older than this is no longer a wait |
| `desktop-script.ts` | `PAUSE_BUDGET_RESERVE_MS` | 10000 ms | the wait must leave this much of the REPL limit |

### Environment

- `KDE_AGENT_TAKEOVER=off`: no build, no node wrapper, no watcher.
- `KDE_AGENT_IDLEWATCH`: the watcher's idlewatch binary (default: the cache path).

### Limits

- Input that comes within the span, or within 0.3 s after it, is taken as ours.
  Typing while the script injects is masked for as long as the injection lasts.
- Continuous input with no 200 ms gap produces no events. The watcher still knows
  the operator is active (no idle event has come), so the pause holds while the
  operator types, and the countdown starts when they stop.
- The watcher follows the first seat the compositor offers.
- Typing in pi's own terminal is operator input too: a run pauses while you type
  there. Use `KDE_AGENT_TAKEOVER=off` to run without the pause.
- A run stopped in the middle of an input call (timeout, Stop) leaves that call's
  span unwritten. The next run may then wait up to 5 s for it.
- Input sent by the package's own tools, outside `desktop_script`, is not marked.
  The watcher takes it for the operator's, so the next `desktop_script` run waits
  until 5 s after it. Pointer input in a run is marked by the prelude; keyboard input
  is marked by the EIS daemon and by the prelude.
- The pause checks the operator's input only. It does not check what is on screen.

### Checking it live

1. `/reload` pi. Watch stderr for `idlewatch not built`.
2. `python3 input/takeover.py status` (from `kde-agent/`): `state` is `idle` or
   `active`, and `remaining` is 0 with no input in the last 5 s.
3. Run a `desktop_script` with several inputs and no mouse or keyboard use: no pause.
4. Run one with the mouse moving: the run waits, and the pill counts down after it stops.
5. `touch /tmp/kde-agent/pause`, run a script, `rm` the file: the run waits.
6. `tail /tmp/kde-agent/takeover.journal`: one span per input call.

### Tests

`npm test` runs the Node tests (`test/takeover.test.mjs`, and the prelude's pause
tests in `test/desktop-script.test.mjs`) and the Python tests (`input/test_takeover.py`,
and the journal marks in `input/test_eis.py`). The tests use fakes: a fake
idlewatch, a fake channel, a fake desktop. Nothing sends input.

## Helpers and region screenshots

The prelude of every `desktop_script` run carries a helper library
(`desktop-helpers.ts`). The helpers replace the steps the model rewrote in
every benchmark task (the sl set, 2026-12-12): a Save dialog, a menu path, a
form, a rename. Each helper waits and retries inside itself, and each reads the
accessibility tree again before it acts. They run after the guard lines, so their
input goes through the window allow-list and the takeover gate like any other input.
Each is documented in one line in the tool description.

### The helpers

| Helper | What it does | Why (benchmark evidence, `/tmp/cul-test/logs/sl*.jsonl`) |
|---|---|---|
| `waitWindow(m, {timeout})` | the first window that matches (title, app id, RegExp or function), polled | `desktop.window(/re/)` returned the first window: sl01 #2–3 read Zen's tree for KCalc. Five waitFor or waitUntil timeouts in the set |
| `windowIds()` | the ids of all windows, to take a "since" snapshot | sl02/sl03: a second "Save File" or "Create New Folder" window was picked up |
| `dialog(m, {since, timeout})` | a new window that matches; the one that takes focus wins | sl02: two copies of "Save File — Kate", one of them stale |
| `focusAndCheck(win, {tries})` | focus and verify with `desktop.focused()`, retried. A modal dialog of the same app keeps its parent from the focus, and the error names that dialog | sl03 #3, sl05 #4: focus not on the exact window; p303: the focus error with a dialog open |
| `clickByName(win, name, {role})` | the visible node with that name, re-read before the click; retries once on a stale snapshot | sl05 #4: "snapshot_id is not the cached snapshot"; sl07 #8 and sl08 #10: "KWin element coordinate mapping failed" |
| `fill(win, {Label: 'text' or true/false})` | fields and check boxes; each value is written, read back, and retried by click, select-all and type; returns `ok` or `unverified` per field | sl07 #6: `setValue` returned success but the text did not match; sl07 needed 22 calls for one form, with 6 screenshots |
| `expectText(win, text)` | the text in the window title or in any tree node, else an error with the title | sl07 #21 read the result by a regex over the whole tree; sl06 checked the title and a heading |
| `menu(win, ['View', 'Show Line Numbers'], {set})` | the path of menu names; returns a boolean, the check item's state after the action (read back with the menu opened again, then Escape). With `set`, the item is clicked only when it must change, and a mismatch throws. A plain item is chosen and returns true. A state that cannot be read throws | sl05: 7 calls; #2 a waitFor timeout, #4 a stale snapshot; #5 ran 13 s and returned `{}` (the states were lost); p305: the result was an object, not `true` |
| `saveAs(win, path)` | Ctrl+S, the dialog of the same app, type the path, read it back, Return, overwrite if asked, check the title | sl02: 22 calls, 380 s, a 120 s timeout in the Save dialog |
| `dolphinRename(win, from, to)` | select, F2, replace the name, Return; checks that the old name is gone | sl04: 14 calls, 2 errors, a `waitFor` that timed out |
| `dolphinNewFolder(win, name)` | Ctrl+Shift+N, the New Folder dialog, the name, OK; checks that the dialog closed. A New Folder dialog an earlier run left open holds the focus, so it is cancelled first when it is listed | sl03 #3: `focus not verified`; sl03 #4 needed the dialog's title in `windows`; p303: the leftover dialog made the next run's focus fail |
| `typeInto(win, text)` | the editor (the editable text area that is shown and largest, else the only one). The text goes to it through its text route first (AT-SPI, no focus, no click). When that route fails and nothing landed, the window is focused, the editor is clicked when it has bounds, and the text is typed with the focus. Checked by the editor's text, its character count, or the title (Kate's star) | p302: `setValue` on Kate's editor failed; `findAll({role: 'text'})[0]` was not clickable |
| `shot`, `changed`, `show` | screenshot files and pixel checks (below) | sl04/sl07/sl08: 18 images went into the model |

`clickByName` matches a name exactly first, then ignoring case, and only then as a
substring for names of 4 or more characters. So `OK` does not match `Book`.
`saveAs` takes a dialog only from the same app as the document.

Two more helpers add to the table:

| Helper | What it does | Why |
|---|---|---|
| `look(win, {role, max})` | a text outline of the window: one line per named node, `[index] role "name" = "text" {flags} (x,y,w,h)`, at most 120 lines and 3500 characters | one call instead of several tree dumps |
| `clickTree(win, x, y)` | a click at a point in tree coordinates (element bounds). The frame's margin is added, because `win.click` takes window pixels with the title bar | the KCalc test: a raw centre click missed the button by 40 px |

An element click that the REPL refuses for its bounds (`No clickable bounds`,
`click-equivalent`, `coordinate mapping failed`) falls back to a click at the
element's centre with `clickTree`. The log says `click fallback: tree point (x,y)`.
`clickByName` and the elements from `find`, `findAll` and `waitFor` have this fallback.

### Helpers as methods

Each helper is also a method. `desktop.fill` is the same function as `fill`. A window
handle from `desktop.window()`, `desktop.windows()`, `desktop.focused()`,
`waitWindow()` or `dialog()` has `win.fill(values)`, `win.menu(path, opts)`,
`win.saveAs(path)`, `win.clickByName(name, opts)`, `win.expectText(text)`,
`win.shot(opts)`, `win.look(opts)`, `win.clickTree(x, y)`, `win.dolphinRename(a, b)`,
`win.dolphinNewFolder(name)`, `win.typeInto(text)` and `win.focusAndCheck()`. The window is the handle's own.
The methods use the same gated calls, so the allow-list and the terminal guard apply.
They do not appear in the handle's JSON.

`win.find`, `win.findAll`, `win.waitFor` and `win.look` see only the window's own nodes (see "Window scope").

A failed helper names what it saw, so the next call can fix the name. `clickByName`
lists up to 25 names of the nodes with its role. `fill` lists the field labels,
`menu` lists the menu items it found, `dolphinRename` lists the item names, and
`expectText` gives the first 300 characters on screen.

A helper that cannot finish throws an error that names what it did not find, and
lists the open window titles when a window is missing. A dialog opened by an
allowed window is not allowed by that window: name the dialog's title in `windows`
too (sl03 #4 added `Create New Folder`).

### Region screenshots: shot, changed, show

The computer-use-linux REPL cannot decode an image: its JavaScript has no file,
no zlib and no image library, and the `screenshot` tool attaches the image to the
result. So the work runs in two places:

- **The host** (the extension) passes a `screenshot_file_path` in a new folder
  `<state dir>/shots` (mode 0700). Old files (over 30 minutes) are removed at the
  start of each run. The image never goes through the REPL. A screenshot the script
  takes itself (`win.screenshot()`, `desktop.screenshot()`) gets a file in this folder
  too, so the model gets it with the other images. The REPL's own image attachments
  are not sent to the model. The result says how many were dropped.
- **The tool_call hook** refuses a `read` or a `present` of a file in the shots
  folder. The image is already in the `desktop_script` result. The reason says to use
  `shot()` or `win.screenshot()` in the script instead.
- **The takeover watcher** (`input/regions.py`, reached over the REPL channel)
  does the two pixel operations, with Pillow:
  - `crop`: a box of a capture, scaled (at most 1), to a new JPEG or PNG file.
  - `diff`: the share of the pixels in a box whose grey level differs by more than
    a threshold (0 to 255, default 24). It answers a number, not an image.

Both ops accept only files inside the shots folder (symlinks followed), never
replace a file, and create files with mode 0600. Without Pillow they answer
`ok: false` with a reason; nothing else in the watcher changes.

Why the watcher and not the REPL or the extension: the REPL has no image code and
no file access. The extension would need a native image library. The watcher is
already a Python process that the REPL reaches over a socket, and Pillow is
installed on this machine. The diff runs on the host, so the model never sees it.

- `shot({win, region, scale, afterMs, file})`: `region` is `[x, y, w, h]` in window
  pixels, or an element (its `bounds`). Desktop-coordinate bounds are made
  window-relative when the window's rectangle holds them. Bounds that fit neither
  frame are refused, so the script passes the box instead. Without a `region`, it
  saves the window at `scale` (default 0.6), JPEG. With a region, it captures the
  full window, then crops it. Returns `{file, width, height, cropped, ...}`. If the
  crop fails, the full-window file is returned with `cropped: false` and the reason.
- `changed(win, region, fn, {afterMs, threshold, minRatio})`: captures the region,
  runs `fn` (a key press, a click), waits `afterMs` (default 700 ms), captures it
  again, and asks for the diff. True when at least `minRatio` (default 1%) of the
  pixels changed. Logs one line with the percentage. Needs the watcher: it throws
  before any input when there is none.
- `show(x)`: sends an image. `x` is a path, a `shot()` result, or a screenshot
  result with `file_path`. Any other value is refused, and the error names its type.
  The file must be `.jpg` or `.png`, under 3 MB, and inside the shots folder.
  Example: `return show(await shot({win, region: [0, 0, 400, 200]}))`.
- The images that come back are the last three the run sent (`shot`, `show`, and the
  screenshots the script takes itself). An earlier one is named in a note.
- `shot({win, send: false})` keeps the file out of the result. When the window refuses
  a capture as "not focused exactly", `shot` focuses it and tries once more.

Text first: `expectText`, window titles, names and states answer most checks.
Use `changed` when no text shows the result (a canvas, a game, a visual toggle).
Use `shot` plus `show` when the model must look at something.

### Limits

- The pixel ops need the takeover watcher (`KDE_AGENT_TAKEOVER` not `off`, and
  the launcher on). Without it, `changed` throws and `shot` returns the full window.
- The watcher and the REPL channel use `/tmp/kde-agent`. The shots folder follows
  `KDE_AGENT_STATE_DIR`, the same variable as the pause flag. With that variable
  set to another folder, the watcher refuses the files (`must be inside the shots
  folder`). Keep the variable unset, as the live setup does.
- A diff of two 2880x1800 captures takes about 110 ms, and a crop with scale and JPEG
  about 100 ms (measured with Pillow 13 on this machine, not in the desktop run). The
  channel gives up after 1 s (`QUERY_TIMEOUT_MS`), so a much larger capture would
  time out. The watcher answers one query at a time, so the operator's takeover checks
  wait while it works.
- `changed` compares two captures taken through the window: a window that is hidden
  or covered gives a capture of what is on top. Keep the target focused.
- Element bounds from the AT-SPI tree are not always in one frame (the logs show
  "KWin element coordinate mapping failed" for some elements). The rule above refuses a
  box that fits neither frame, but a box that fits the window by chance is taken as
  window coordinates. Check the first result by looking at it once.

### Tests

`test/helpers.test.mjs` (151 tests) runs the real prelude, with the helper library,
in a VM context over the fake desktop (`test/fake-desktop.mjs`). The fake has app
models for a Kate-style save dialog, a View menu with a check item, a form with
entries, a combo box and a check box, and Dolphin's rename and new-folder dialogs.
It also has screenshot files (written with the same no-replace rule), a
`screenshot_file_path` check, and focus that some windows refuse. A fake pixel
channel answers `diff` and `crop`. `input/test_regions.py` (21 tests) runs the
pixel ops on real Pillow images in a temporary shots folder: a diff in a box, a
symlink out of the folder, a crop that refuses to replace a file, and the watcher's
dispatch. No test sends input or captures the real desktop.

`test/desktop-script.test.mjs` (282 tests, 1 skipped without the launcher) covers the `windows` parameter, the `label` parameter, the window allow-list
(including a dialog of a listed app that opens during the run), the takeover pause, the routes and the focus line (element clicks by their cached action, `typeInto`, the screenshot raise), the focus give-back (success, error, `keep_focus`, a gone or unconfirmed window, the agent-mode baseline), `autoAwait` (each rule, the compile check, the line count), the
send list (the last three files, a failed run, markers taken out of the logs), `show`
inputs, and the `tool_call` block for shot files. `test/helpers.test.mjs` (151 tests) runs the helpers
against the fake desktop: the Dolphin New Folder flow (a leftover dialog), focus, `menu`'s boolean, and `typeInto`.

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

It sends config, data and state writes to `/tmp/kde-agent/kde-xdg/`
(`KDE_AGENT_XDG_DIR`) and keeps the real dirs readable as lower-priority
`XDG_CONFIG_DIRS` / `XDG_DATA_DIRS`, so theme and settings still apply. Theme engines that read only the primary
config dir (Kvantum, GTK, qt5ct/qt6ct, fontconfig) get symlinks to the real
dirs in the temp config. Only
dirs that are not writable get redirected. Start GUI apps with
`setsid -f bin/kde-run <app>`. Prefer `host-run` for GUI apps: KIO
workers (Dolphin) still fail under kde-run, because they need a socket in
`/run/user`.

## input/eis.py: keys and pointer without portal dialogs

`input/eis.py` sends keyboard and pointer input to KWin. It uses KWin's
private EIS interface (`org.kde.KWin.EIS.RemoteDesktop.connectToEIS`). It does
not use the XDG RemoteDesktop portal. KWin does not show a "Remote Control
Requested" dialog for it.

The daemon keeps one libei connection. Every client uses that connection. No
process needs its own portal token.

Send one command:

    python3 input/eis.py client '{"op":"type","text":"123*45="}'

The first call starts the daemon. The daemon runs detached in its own session.
It exits after 10 minutes with no client.

### Socket and files

- Socket: `/tmp/kde-agent/input.sock`, mode 0600.
- ydotool socket: `/tmp/kde-agent/.ydotool_socket`, mode 0600. See the next section.
- Directory: `/tmp/kde-agent`, mode 0700. Only your user can connect.
- Lock: `input.lock`. Log: `input.log`, mode 0600.
- Override the socket path with `KDE_AGENT_INPUT_SOCKET` or `--socket`.

`eis.py ensure` starts the daemon unless the ydotool socket already answers.
The launcher runs it at start-up.

### Commands

Send one JSON object per line. The daemon sends one reply per command:
`{"ok": true, ...}` or `{"ok": false, "error": "..."}`.

- `{"op":"key","code":30,"action":"tap"}`: `code` is an evdev integer or a
  name (`KEY_A`, `a`, `enter`, `ctrl`). `action` is `press`, `release` or `tap`.
- `{"op":"chord","keys":["ctrl","shift","n"]}`: presses in order, releases in
  reverse order.
- `{"op":"hold","keys":["shift"],"ms":500}`: presses, waits, releases. Maximum
  `ms` is 30000.
- `{"op":"type","text":"123*45="}`: types US-layout text. It refuses the
  whole text when a character cannot be typed, and it names the characters.
- `{"op":"move_rel","dx":20,"dy":0}`: relative pointer motion, integers.
- `{"op":"move_abs","x":500,"y":300}`: moves to KWin global logical
  coordinates. It fails when KWin offers no absolute pointer.
- `{"op":"button","button":"left","action":"click"}`: `button` is `left`,
  `right` or `middle`. `action` is `press`, `release` or `click`.
- `{"op":"scroll","dx":0,"dy":-120}`: pixels. Positive `dy` scrolls down. Add
  `"discrete":true` to send wheel clicks instead.
- `{"op":"status"}`: lists devices and held keys and buttons.
- `{"op":"ping"}`: checks that the daemon answers.
- `{"op":"release_all"}`: releases every held key and button.
- `{"op":"shutdown"}`: releases everything and exits.

### Safety

The daemon releases every key and button it holds in these cases:

- A `release_all` command arrives.
- The client disconnects.
- The daemon receives SIGTERM or SIGINT.
- KWin closes the EIS connection.
- The daemon exits.

A `press` stays down only while its client stays connected. `client` closes
its connection after one reply, so a one-shot `press` releases at once. Use
`hold` or `chord` for a timed press.

The daemon refuses a command that would press a key that is already held. For
example, `type` fails while `shift` is held. It refuses a second daemon while
one runs (lock). It serves one client at a time, so commands never interleave.

### Tests

From `kde-agent/`:

    python3 -m unittest discover -s input -v

The unit tests use a fake backend. They do not load libei or D-Bus, and they
do not need KWin. Live checks need a test window and a focus check first.

### Limits

- US QWERTY only. Other layouts need another key map.
- Relative motion has no read-back. Check the cursor on screen.
- No touch input.
- A key code above 255 needs an integer. Names exist only for codes 1..255.

### Credit

The libei binding, device negotiation and device handling follow kwin-mcp
(https://github.com/isac322/kwin-mcp, MIT License, Copyright (c) 2026 Byeonghoon
Yoo). The full license notice is in the header of `input/eis.py`.

## ydotool route for computer-use-linux

computer-use-linux sends keyboard input through the desktop portal. The portal
shows an "Allow remote control?" dialog. The ydotool route sends keyboard input
through the input daemon instead. The daemon uses KWin's EIS interface. It shows
no dialog.

The route works in four steps:

1. The launcher runs `eis.py ensure`. The daemon starts if it is not running.
2. The daemon serves a ydotool socket, `/tmp/kde-agent/.ydotool_socket`.
3. The launcher puts `bin/ydotool` first on `PATH`. It sets `YDOTOOL_SOCKET`
   and `COMPUTER_USE_LINUX_FORCE_YDOTOOL_KEYBOARD=1`.
4. computer-use-linux runs `ydotool key` and `ydotool type --file -`. The shim
   sends each event to the daemon. The daemon sends it to KWin.

To check the route, run `computer-use-linux doctor`. The list `capabilities.input`
includes `ydotool`. The `input.ydotool` entry says "compatible raw-event CLI".

To use the portal instead, set `KDE_AGENT_EIS=off` before pi starts.

Limits:

- The shim types the US layout only. Other characters are skipped.
- The route covers the keyboard only. Pointer input does not change.
- If the daemon does not start, the launcher writes the reason to stderr. It
  keeps the portal route.
- A daemon that started before this change has no ydotool socket. The launcher
  keeps the portal route until that daemon exits. It exits after 10 minutes
  without a client.
- The daemon releases keys that a ydotool client pressed when that client is
  silent for 5 seconds.
- The shim has no `stdin` command. Use `type --file -`.

## Overlay: the indicator and the Dynamic Island

`overlay/` is a PySide6 + QML + LayerShellQt program for Wayland with wlr-layer-shell
(KDE Plasma, sway, wlroots). It replaces the upstream `computer-use-linux-indicator`. The
launcher sets `COMPUTER_USE_LINUX_INDICATOR_BIN` to `overlay/overlay-indicator` (a shell wrapper
for `overlay/overlay.py`) when PySide6 imports and the session is not GNOME. An indicator that is
already set wins.

### Indicator

- The upstream protocol: the same socket (`$XDG_RUNTIME_DIR/computer-use-linux-indicator.sock`),
  the same single-instance lock, the same capture lock (`.capture`), and the same `shown` / `empty`
  answer to `capture: begin`. It draws nothing while a server captures the screen.
- The look is upstream's, from agent-sh/computer-use-linux v0.7.68
  (`src/bin/computer-use-linux-indicator/main.rs` and `draw.rs`, `src/indicator.rs`): the edge
  glow (26 px strips, 0.55 / 0.18 / 0 alpha), the cursor sprite (112 px, white rim, body and fog
  tinted with the agent colour, soft shadow; `sprite.py` computes upstream's anti-aliased formula
  once per colour and QML draws it as a bitmap), the sway, the press scale (0.88), the glide along a
  bent arc with the same spring, the click ripple, keycaps (at the cursor + 18, 22), the typing
  line (last 40 characters, blinking caret), the fades (0.2 s in, 0.35 s out after 8 s idle) and
  the agent colours.
- Not copied: upstream's "... is using your computer" pill.
- Every window is click-through (an empty input region). Nothing takes focus.
- The overlay hides when idle and exits after ten idle minutes. One instance runs per session.
- Every window is anti-aliased: the sprite is a bitmap with analytic edges, rounded rectangles are
  anti-aliased and the surfaces use 4x multisampling. Nothing pulses except the press, the ring and the
  follow-up dot of the island.
- Fades happen once: in when content arrives, out when idle. A steady overlay does not redraw.

### Dynamic Island

The status pill is now the Dynamic Island: one surface at the top
centre, under the top panel (or at the top edge while a full-screen window is active), whose shape
follows what it shows. `scene.py` (`Island`) decides the state and the size; `qml/Island.qml` draws it.

- **Hidden**: nothing before the first question, after `kde-agent new` (a `clear`), and after 60 s with
  no activity (`KDE_AGENT_ISLAND_HIDE_S`). A message, a talk press or `kde-agent toggle` shows it again.
- **Line** (640 x 36 px): the current action in bold, with an accent dot. Before the first step it
  says "Thinking…", then "Working…" while a tool runs. Paused: an amber dot, "Paused" or the
  countdown "Paused — resuming in N s".
- **Counter** (on the right of the line, dim): "Step N · 12 s" while a run works (thinking, acting or
  paused). N is the number of tool steps in this run. The time counts from the start of the run. Before
  the first tool step the counter shows only the time: "12 s". From one minute on: "1 m 05 s". The counter
  updates each second. The label is cut before the counter, never the counter. A take shows no counter.
- **Remark** (a dim second line under the headline, elided at the right): the model's latest short text
  before a tool call (see "Remarks" below). The line grows by one line while a remark shows. The remark
  shows in the line and in the hover view only, not in the answer or the idle line. A new run or a clear
  removes the remark.
- **Hover on the line** (expands): the state word, the remark (if there is one), the last four steps (100,
  60, 35 and 15 % from the newest at the bottom; a new step slides the list up in 200 ms), and two icon
  buttons: play/pause (a single toggle: pause while the agent runs, play while paused) and stop (a square).
  The counter stays on the right of the header.
- **Answer** (after the agent is done): the question as the title, a close mark (✕), and the text.
  It is as wide as its text, up to 900 px, and as tall as its text, up to 35 % of the screen height
  (504 px on a 1440 px screen); longer text scrolls inside. It closes after 8 s plus 1 s per line (at
  most 30 s). Hover holds it open. A follow-up take holds it open too. Thinking is never shown, and
  the streaming text is collected silently: the answer appears when the run is done.
- **Idle line** (after the answer closes): the last result's title, dim. Hover shows the last answer
  again.
- **Error**: a red dot and the short error line for 15 s, then the idle line with "Failed: …".
- **Voice** (`kde-agent talk`): "Listening…" while the microphone records, "Hearing you…" once speech is
  heard, and "Munching…" while the take is transcribed. A take has no pause or stop button. Then the
  answer comes as usual ("Thinking…", the steps, the answer). After an answer to a microphone question,
  a follow-up take starts by itself. The answer stays, and a small line under it says "Listening for a
  follow-up…", with a pulsing dot.
- Shape changes animate about 200 ms (ease-out). Opacity changes only on show and hide, and on the
  step list's fade (the older steps fade). The follow-up dot pulses while a take listens.
- Pointer: only the island's rounded outline takes the pointer (the window's input region, set again
  on every shape change). Everything else is click-through.
- Keyboard: nothing takes it except the ask field (`overlay/ask.py`, `qml/AskPanel.qml`). A hover
  never does. The field takes it after a click on the island, or when `kde-agent toggle` opens it.

#### Typing: the ask field under the island

- A hover on the island never opens the field. It shows what the agent did and does: while the agent
  works, the last steps and the Stop and Pause buttons; after a run, the last answer, or the last steps
  when there is no answer.
- Click the island (not its buttons). A field opens under it and takes the keyboard until Enter, Esc,
  or 120 s without typing. The island stays open while the field is up, so the field does not move.
- Type a question and press Enter. The question goes to the agent, and the keyboard goes back. Esc
  hides the field.
- The click that opens the field also grabs the monitor's picture, before the field takes the
  keyboard. The question names that screenshot (see "Screenshots").
- A question typed while the microphone records waits. The island says "Still listening. Press talk
  again to end the take."
- The field needs the island. The island is hidden before the first question. It is also hidden after
  60 s with no activity (`KDE_AGENT_ISLAND_HIDE_S`; 0 = never). Activity is a message, a hover on the
  island or the field, a run or a take, a takeover, the cards, or the picture-in-picture. The timer does
  not run while any of these lasts, and it starts again when they end.
- A hidden island does not open the field. Send a question with the talk key to show the
  island again. `kde-agent toggle` shows it too, when there is a last answer.
- Blur: KWin's blur behind the island, through `KWindowEffects::enableBlurBehind` (`blur.py`, ctypes on
  `/usr/lib/libKF6WindowSystem.so.6`), with a 55 % black tint and a hairline border. The same call is
  made for the ask field. Outside a KDE session (or without the library) the island uses a darker,
  less transparent fill, and the reason is logged once to the overlay's log.
- The cards strip (`kde-agent search --show`) sits under the island's bottom edge. The picture-in-picture
  is its own window.

Steps come from the tools. `mapping.py` (the KDE agent) and `pill.ts` (the terminal Pi) use the same
rules. A step says what the tool does and on what. A label has at most 60 characters. No model call makes
a label.

- `bash`: the first command of the line that is not skipped. The skipped words are `cd`, `echo`,
  `VAR=1`, `sudo` and `timeout N`. `host-run dolphin` is "Open Dolphin". `ls` is "Listing files in
  this folder". `mv a.txt b.txt` is "Renaming a.txt to b.txt". `npm test` is "Running the tests". A
  command with no rule is "Running <program> <argument>", for example "Running make build".
- `read`, `edit` and `write` name the file and its folder: "Reading notes.txt (a/)". An image is
  "Looking at image photo.png (shots/)".
- `grep`, `find` and `ls` name the pattern and the folder: `Searching for "pattern" in src/`.
- `desktop_script` shows its `label` argument. Without one, it says "Working in <first window>".
- Bladebro's `act` opens a site ("Opening youtube.com") or clicks a name ("Clicking Accept all").
  `see` is "Reading the page".
- The subagent tools, the web tools and the todo tools have fixed labels, for example "Starting
  helper: <description>". A tool with no rule shows its name in words: "Get subagent result".
- A failed tool adds a step that says which step failed. A successful tool adds no step.
- `kde-agent` calls have their own labels. The KDE agent says "Searching videos for <query>", and
  the terminal pill says "Searching videos: <query>".

`test/tool-labels.json` holds the shared cases. `test/pill.test.mjs` and `agent/test_mapping.py`
both read it, so the two rule sets stay the same.

Each tool step is sent with `"tool": true`. The island counts these steps for "Step N". A step from a
failed tool, or a note from the daemon, has no flag, so it is not counted.

#### Remarks

A remark is the text that the model writes before it calls a tool. For example: "The stream failed, I
try again." `mapping.py` (the KDE agent) and `pill.ts` (the terminal Pi) send it when the assistant
message ends. The rules are the same in both:

- Only a message with text and at least one tool call gives a remark. The final answer has no tool
  call, so it gives no remark. It waits for done, as before. The thinking gives no remark.
- The remark is the last non-empty line. The lines before it are added while the whole text fits in
  140 characters. Whitespace is collapsed.
- A last line longer than 140 characters is cut at a word. The text ends with "…".

`test/remark-cases.json` holds the shared cases. `test/pill.test.mjs` and `agent/test_mapping.py` both read it.

Messages (JSON datagrams to `$KDE_AGENT_PILL_DIR/pill.sock`, default `/tmp/kde-agent`, mode 0700):
`{"kind": "status", "state": ...}`, `{"kind": "step", "text": ...}` (an action label; `step` from inside
a running script works the same; `"tool": true` marks a tool call, which counts toward "Step N"),
`{"kind": "remark", "text": ...}` (the model's short text before a tool call, at most 200 characters; the
line shows the latest one, see "Remarks"), `{"kind": "text", "text": ...}` (collected, not shown until done),
`{"kind": "takeover", "seconds": N}` (0 ends it), `{"kind": "clear"}`, and `{"kind": "ask", ...}` for the
question's title. `{"kind": "thinking"}` is accepted and ignored. The clicks go back as
`{"event": "stop" | "pause" | "resume"}` to `pill-events.sock`. With no listener the click is dropped.
The voice input sends `{"kind": "status", "state": "listening" | "hearing" | "transcribing"}`. A follow-up
take sends `{"kind": "status", "state": "listening", "followup": true}`: the answer stays, and a small line
shows the take. Any other status ends the take. `idle` ends it with nothing heard: the answer closes into
the idle line. The KDE agent's field sends `ask`, `ask_hide` and `ask_open` to the daemon (see "KDE agent").
`ask_open` is sent when a click on the island opens the field. The daemon then grabs the monitor's picture (see "Screenshots").

#### Position: under the top panel, or at the top edge

- The island sits below a panel on the top edge. Plasma's panel reserves no space when windows can
  cover it, so the compositor does not move the island. The overlay moves it instead.
- `panel.py` reads the panel's thickness from `~/.config/plasma-org.kde.plasma.desktop-appletsrc` (the
  panels at location 3) and `~/.config/plasmashellrc` (their thickness). Both files are only read.
  The largest top panel counts for every screen. No panel gives 0.
- The overlay watches those two files. A new thickness takes effect at once. The overlay also reads
  them every 30 s, in case it missed a change.
- **A panel that hides** (auto-hide, dodge windows). The KWin script below also reports the top panel:
  its height while it shows, 0 while it is hidden. KWin sends the report the moment the panel shows or
  hides (`hiddenChanged`), so the island moves with the panel: under it while it shows, at the top
  edge while it is hidden. The move takes 200 ms and eases out. This report wins over the two files;
  without it (no KWin script), the files give the offset.
- **Each move step is drawn.** A layer-shell margin is double-buffered: KWin applies it on the next
  surface commit, and Qt commits only when it renders a frame. So every window asks for a frame when
  its margin changes (`onMarginTopChanged`, `onMarginLeftChanged`). Before this, a move with no other
  change drew only its first step: after a quick show and hide of the panel, the island stopped a few
  pixels down.
- **Full screen.** While a full-screen window is active on the island's output, the island moves up
  to the top edge (0 px). When that window leaves full screen, or stops being the active window, the
  island moves back below the panel. The move takes 200 ms and eases out. Only the output with the
  full-screen window moves its island.
- The overlay learns which window is active from a small KWin script (`fullscreen.py`). At start, it
  loads the script through KWin's scripting D-Bus interface, and it runs. The script calls the overlay
  at `org.kdeagent.Island` when the active window changes, goes full screen or leaves it, or closes,
  and when a top panel shows, hides, moves or changes size (`PanelChanged`).
  Nothing polls. At exit, the overlay unloads the script. The script file goes in the overlay's
  runtime folder. Nothing is written under `~/.config`.
- If the session bus is missing, the name is taken, or KWin does not load the script, the overlay logs
  one line (`fullscreen detection is off`). The island then stays under the panel.
- `KDE_AGENT_ISLAND_TOP=<px>` sets a fixed offset. `0` puts the island flush with the top edge. A
  fixed offset never moves: the full-screen move and the config watch are off.
- Below a panel, the island has no bleed. Its top corners are rounded, and its input and blur
  outline follows the same shape. At the top edge, the island still bleeds 16 px above the screen.
- The top glow strip (`Edge.qml`, 26 px) leaves a gap under the island. The gap is the island's width
  plus 12 px on each side. It is only made when the island reaches the strip: an offset under 26 px,
  which is the top edge or the move up.
- Windows of one layer stack in the order they are made. When a new glow strip is made, the island is
  made again after it, so the island stays on top of the strips.

### Pi side

- `pill.ts` maps Pi's events to island messages. `agent_start` clears the island and shows thinking.
  Thinking is not shown; text deltas are collected and shown when the run is done. `tool_execution_start`
  gives acting and the tool's action label (`toolLabel`), with `tool: true` for the counter. A failed
  `tool_execution_end` gives a step line (`failureStep`). `message_end` of an assistant message with text
  and a tool call gives a remark (`remarkFromMessage`, `remarkText`; see "Remarks"). `agent_settled` gives
  done, or stopped when the run was aborted.
- Stop aborts the turn (`ctx.abort()`) and restarts the desktop REPL. Pause sets the operator
  pause: `desktop_script` refuses new runs with `PAUSED_MESSAGE` until Resume, and the flag file
  `/tmp/kde-agent/pause` makes a running script wait before its next input.
- **Off by default.** A terminal Pi session starts no pill bridge and drives no island, and it does not
  take `pill-events.sock` over. Set `KDE_AGENT_PILL=on` to turn the pill on for that session: its
  turns, steps, Stop and Pause then show on the island. The overlay still runs as the computer-use-linux
  indicator (cursor, halo, keycaps) for `desktop_script`. The takeover countdown of a terminal run stays
  off the island too (`input/takeover.py`, the `pill` flag of the wait heartbeat).
- Node cannot send unix datagrams, so `overlay/pill_bridge.py` runs as a child process: JSON lines
  in (messages), JSON lines out (clicks). The bridge starts an overlay only with
  `KDE_AGENT_PILL_AUTOSTART=1`. Otherwise the overlay runs when the launcher starts it on the
  first desktop action, or when you run `overlay/overlay-indicator` in the session.
- One pill per process. Subagents run in the same process, and each one loads this extension again.
  The first session that starts owns the pill. A process-wide slot records the owner. A child
  session (its header names a parent session) never owns the pill. Its steps and its clicks do not
  reach the pill. When the owner shuts down, the slot is free, and the next session can claim it.

### Environment

- `KDE_AGENT_OVERLAY=off`: no overlay, so the upstream indicator and no pill.
- `KDE_AGENT_PILL_DIR`: the directory of the pill sockets (default `/tmp/kde-agent`).
- `KDE_AGENT_PILL=on`: a terminal Pi session drives the island (default: off). The KDE agent ignores it.
- `KDE_AGENT_PILL_AUTOSTART=1`: the pill bridge starts the overlay when a message finds none.
- `KDE_AGENT_ISLAND_TOP=<px>`: the island's top offset (0 = flush with the top edge). Default: the
  top panel's thickness (see "Position: under the top panel").
- `KDE_AGENT_ISLAND_HIDE_S=<s>`: seconds with no activity before the island hides (default 60; 0 =
  never). See "Typing".
- `KDE_AGENT_OVERLAY_OFFSCREEN=1`: tests only. The offscreen Qt platform, no Wayland.
- `KDE_AGENT_MODE=1`: set by the KDE agent for its Pi process. This extension then starts no
  pill bridge; the agent daemon owns the pill (see "KDE agent").
- `KDE_AGENT_XDG_DIR`: where the writable XDG copies go (default `/tmp/kde-agent/kde-xdg`).
- The Qt platform theme is always `generic`, whatever the session sets. The KDE theme blocks on
  D-Bus at startup and writes a KConfig file, which showed "Configuration file ... not writable"
  when `~/.config` was read-only. `overlay-indicator` and `overlay.py` both set this. When the
  XDG config, data or state dir is read-only, they point it at a writable copy (the rules of
  `bin/kde-run`).

### Startup and shutdown

- The two sockets are bound before Qt and QML load, so a sender gets no `ECONNREFUSED` during
  startup. Datagrams wait in the kernel until the event loop reads them.
- SIGTERM, SIGINT and SIGHUP end the overlay cleanly, and the socket files are removed. A dead
  overlay (SIGKILL) leaves them behind; the next overlay replaces them.

### Limits

- Needs wlr-layer-shell. On GNOME the launcher keeps the upstream indicator, and the island does
  not show. Without layer-shell the overlay exits with "the compositor has no wlr-layer-shell".
- The look, the input region and the blur call are verified offscreen. The blur itself (KWin) and
  the hover on a live pointer are a live desktop test. Offscreen there is no KWin, so the blur
  falls back to the solid fill, and the ctypes call is made against a real window only when the
  session check is forced (the tests use a fake library, see `test_blur.py`).
- `python3 overlay/shots.py OUTDIR` renders the review scenes to PNG offscreen (cursor, glide,
  ripple, keycaps, typing line, edge halo, the island's line, paused line, expanded steps, short and
  capped answers with scroll, idle line and its hover, error, the buttons). The island scenes 13 to 17
  are the counter ("Step 3 · 12 s"), the remark under the line, the hover view with a remark, a long label
  with the counter ("Step 12 · 1 m 05 s"), and a long remark that is elided.
- Pause holds a running script before its next input. Only Stop ends it.
- `~/.cache/kde-agent/bin/computer-use-linux` is shared by all checkouts. The extension that
  loads last writes it.
- Only one owner listens on `pill-events.sock`: the KDE agent's daemon, or one terminal session with
  `KDE_AGENT_PILL=on`. A second owner takes it over.

### Tests

From this folder, `npm test` runs `test/pill.test.mjs` (the labels, the clicks, the remarks), the launcher tests,
and `python3 -m unittest discover -s overlay`. The Python tests cover the protocol, the capture
handshake, the animation state, the sprite (`test_sprite.py`), the environment rules and the socket
files (`test_environment.py`), the island's state machine and geometry (`test_island.py`: the lines, the
counter and its text, the run's clock, the remark, the answer, the hold, the cap, the animation, the
outlines), the blur helper with a fake library (`test_blur.py`), the ask field (`test_ask.py`), the top
panel's thickness and the island's offset from temporary config files (`test_panel.py`), the overlay
in-process on the offscreen Qt platform (`test_qt.py`, `test_ask_qt.py`: the steady opacity, the counter
and the remark in the window, the counter's update each second, the sprite, the island's windows, the
bridge calls, the buttons, the mask and the blur re-applied on each shape change, the offset under the
panel, the glow gap and the stacking), and the processes (the command line, one instance, the capture reply
over a real socket, startup datagrams, SIGTERM cleanup, the wrapper's environment, the bridge). They run in
temporary directories and never touch a live overlay.

## KDE agent: a desktop Pi with an ask field

`agent/` runs a second, small Pi for the desktop: the strata local model at thinking low, six shell
and file tools, bladebro's browser tools, `desktop_script`, and one skill. The operator talks to it
with one shortcut (`kde-agent talk`), or types under the island (click it, see "Typing" in the
overlay section). A terminal can ask with `kde-agent ask`. The terminal Pi and its full tool set are
not changed.

### Install with the script

`agent/install.sh` sets up the hotkey for `kde-agent talk`. Run it in a normal terminal, outside the
Pi sandbox. It needs a KDE Plasma session and `python3`:

    kde-agent/agent/install.sh                    # Meta+Space
    kde-agent/agent/install.sh --key Meta+Shift+T

It does this:

- Writes `~/.local/share/applications/net.local.kde-agent-talk.desktop`. Its command is this
  checkout's `bin/kde-agent talk`.
- Writes the key to `~/.config/kglobalshortcutsrc`, in `[services][net.local.kde-agent-talk.desktop]`.
- Tells kglobalaccel about the change over D-Bus. Nothing restarts. If kglobalaccel does not answer,
  the key works after the next login.
- Sets the key active on every run. kglobalaccel loads a saved key, but does not activate it, so the
  installer sends the flags SetPresent and NoAutoloading (6). Without SetPresent the key does nothing.
- Removes the old `.desktop` entries that run this checkout's `kde-agent`, such as
  `net.local.kde-agent.desktop`. It prints each removal.
- Copies `kglobalshortcutsrc` to `kglobalshortcutsrc.kde-agent.bak` before it edits the file.

Flags:

- `--key KEY`: the key. The default is `Meta+Space`.
- `--force`: take the key away from the action that has it now. Without it, the script stops.
- `--autostart`: run the daemon with the graphical session (user unit `kde-agent.service`). Without
  it, the daemon starts on the first key press.
- `--uninstall`: remove the entry, the shortcut, the unit and the old entries.
- `--dry-run`: print every file write and command. Change nothing.

Run it again at any time. A second run changes nothing.

Conflict: one key belongs to one action. On the operator's PC, `Meta+Space` belongs to
"Mouse Tiler: Toggle Visibility" (component `kwin`, a KWin script). The script stops and names that
action. Choose another key with `--key`, or run `--force`. `--force` sets the other action to `none`.
Its default stays in the file, so System Settings can set it back.

Test: press the key, say a question, and pause. The answer shows under the pill.

The steps below set the same shortcut by hand.

### Bind the hotkey

One shortcut does everything: `kde-agent talk`. Bind only that one. This is for Plasma 6. The old
"Custom Shortcuts" page is gone. Add a command shortcut like this:

1. Open System Settings > Keyboard > Shortcuts.
2. Click "Add New" at the bottom. Choose "Command or Script…".
3. Name: "KDE agent: talk".
4. Command: the launcher in your checkout, for example
   `/home/jackdaw/GitHub/pi-extra/kde-agent/agent/bin/kde-agent talk`
5. Click the new entry. Click "Add custom shortcut" (or the "+ Add" field for the key). Press the
   key you want, for example Meta+Shift+T (Meta+V is taken: it opens the clipboard history). When a
   key is already in use, System Settings shows a conflict message: choose another key.
6. Click "Apply".

The names of the menu items can change in other Plasma versions. The steps do not use a command line
tool to set the shortcut. `~/.config` is read-only in the agent's sandbox, so a script cannot write
the shortcut file. Set it in System Settings.

What a press does:

- **Every press, and every open field:** the daemon grabs the monitor's picture into memory first. The
  talk key, a follow-up take, a click that opens the ask field and `kde-agent toggle` that opens it all do
  this. The model can fetch that picture for 60 s, and a question that comes next names it. See "Screenshots".
- **Idle:** the daemon starts if it is not running. The island shows "Listening…", and the microphone
  opens at once. An open ask field closes. Speak. The take ends at the first pause ("Hearing you…" while
  you speak). Then "Munching…" while the take is transcribed, then the answer.
- **After an answer to a microphone question:** the island starts a follow-up take by itself. You do not
  press the key. The answer stays on the island. A small line under it says "Listening for a follow-up…".
  Speak within 6 s (`KDE_AGENT_FOLLOWUP_MS`). The agent answers your words in the same conversation.
  Then the next follow-up take starts. When you say nothing, the take ends and no more takes start. The
  answer stays for the rest of its hold time, then the island shows the idle line.
- **While the microphone records:** a press ends the take now. What was said is kept: it is
  transcribed and asked.
- **While a follow-up take listens:** a press ends the take now. What was said is kept, as above. When
  nothing was said, the take ends with no question.
- **While an answer runs:** nothing new starts. The island says "Still working. Click Stop to cancel."
- **While the take is transcribed:** a press changes nothing. The take is already ending.
- **While a follow-up take listens:** a typed question, `kde-agent stop`, `kde-agent new` or a change of
  conversation ends the take with no question. A typed question and a `kde-agent talk --wav` answer
  do not start a follow-up take.

The follow-up is on by default. Set `KDE_AGENT_FOLLOWUP=off` to turn it off (`0`, `false` and `no`
do the same).

`kde-agent toggle` still shows or hides the ask field for scripts. No shortcut needs it.

`talk`, `toggle`, `ask` and `start` start the daemon (`agentd.py`) when it is not running. The other
commands only talk to a running daemon. The Pi process starts with the first question. A conversation
lasts until `kde-agent new`, a question that starts with "new conversation", or a pause of 10 minutes
(see "Conversations").

### Commands

    kde-agent talk [--wav FILE]   the shortcut: one spoken question (voice in, see "Guide helper")
    kde-agent ask "question"      ask and print the answer (--json: all fields; - reads stdin)
    kde-agent toggle              show or hide the ask field (for scripts; not a shortcut)
kde-agent shot [--monitor]    a screenshot now of the focused window (--monitor: the monitor under the cursor); prints the path of its JPEG
    kde-agent search "query" [-n 5] [--show]   find videos; --show puts them on the pill as cards
    kde-agent cards [--clear] [JSON|-]         show cards, or hide them
    kde-agent pip choose N [--corner C]        play card N in a corner (picture-in-picture)
    kde-agent pip play URL | pause | resume | close | corner C
    kde-agent pip size W|small|medium|large|bigger|smaller   the player's width (854 to 1920)
    kde-agent remember "fact" | forget KEY | memory
    kde-agent stop                stop the answer that runs, or the follow-up take that listens (the pill's Stop does the same)
    kde-agent new                 start a new conversation
    kde-agent sessions [--json]   the recent conversations, newest first (at most 15); * is the current one
    kde-agent resume ID|WORDS     go back to an earlier conversation (after the current answer ends)
    kde-agent terminal [ID|WORDS] continue a conversation in a Konsole terminal (default: the current one)
    kde-agent status              the daemon's state, as JSON
    kde-agent quit                stop the daemon and its Pi process
    kde-agent print-command       the pi-bolt command line the daemon starts

`ask` prints the names of the tools it used on stderr (for example `tools: bash`). It exits 1
when the answer did not finish (error, stop).

### Conversations

Every conversation is a Pi session file in `<agent home>/sessions` (`KDE_AGENT_HOME`, default
`~/.cache/kde-agent/agent-home`; Pi's `--session-dir`). The session-name extension (`session-name/index.ts` of this repo) gives each one a
name, from a short model title of its first question; until then the name is the first words of that
question. Nothing else is changed in the files: Pi writes them as it always does.

- **New conversation.** A question that starts with "new conversation", "new chat", "start over" or
  "start a new conversation" (any case; filler such as "okay" or "hey" and punctuation before it do not
  count) starts a new one in the daemon. The rest of the sentence is the first question. Without a rest
  the daemon only resets: the island shows a short answer, "New conversation" with "Started a new
  conversation. Ask your question.". When the phrase was spoken, a follow-up take then listens for the
  first question (see "What a press does"). No model call is made for the phrase.
  "What is a new chat?" is a question, not a reset. `kde-agent new` does the reset alone.
- **Pause.** After 10 minutes without an answer (`KDE_AGENT_IDLE_NEW_S`, seconds; 0 turns it off),
  the next question starts a new conversation. The island shows "New conversation after a pause.".
- **Going back.** `kde-agent sessions` lists the conversations. `kde-agent resume ID` (an id prefix
  from the list) or `kde-agent resume WORDS` (words of the name) opens one. Two or more matches are an
  error that lists them, so the model can ask the operator which one. The model runs these during its
  own answer: the switch waits until that answer has ended, then it happens. The first question after a
  resume continues that conversation, however late it comes; the pause rule counts from its first answer.
- **Continue in a terminal.** `kde-agent terminal [ID|WORDS]` opens the conversation in Konsole with the
  operator's terminal Pi (`pi --session FILE`, through the fish `pi` function and its read-only sandbox,
  in the agent's folder so the sandbox can write there). Launched through `kde-agent/bin/host-run`.
  During an answer it waits until the answer has ended. The daemon never writes a file that another Pi
  writes: when the handed conversation is the one it has open, the daemon first starts a new conversation
  of its own.
- A conversation that another Pi process has open (a terminal Pi was started on it: `--session FILE` in
  its command line, found in `/proc`) is refused by both `resume` and `terminal`. Two Pi processes never
  write one file. Close that window first.
- One change waits at a time: a second resume or terminal during the same answer replaces the first.
- The island shows a short step for each: "Back in the conversation: NAME", "Opening in the terminal: NAME".
- The model's own instructions for these are in `agent/SYSTEM.md` ("Conversations").

### Screenshots: the monitor at a key press, and the screenshot tool

A key press keeps a picture of the screen in memory. The model fetches it only when it needs to see the screen.
Nothing is sent to the model by itself, and no file is written.

- **When.** A microphone take starts (the talk key, and each follow-up take by itself). The ask field opens
  (a click on the island: the overlay sends `ask_open`; `kde-agent toggle` that opens it). A take that
  came from `kde-agent talk --wav` is not a key press: no picture. Closing the field takes none.
- **What.** The whole active monitor (the screen the focus is on), not the window.
- **How.** The daemon grabs the monitor in a thread, so the select loop is not blocked. `agent/screen.py` asks
  KWin for it (`org.kde.KWin.ScreenShot2` on the session bus). KWin sends the raw pixels through a pipe: about 20 ms
  for a 3440 x 1440 monitor on this PC (2 ms for a window). When that call fails, or `KDE_AGENT_GRAB=spectacle` is set, Spectacle takes
  the picture instead (`spectacle -i -b -n -m`, into a temporary folder that is removed at once, with its own
  config and no notification). Spectacle is stopped after 10 s.
- **Kept.** In memory only, for 60 s at most. The model's first screenshot request takes it, and it is gone after
  that. Another press replaces it.
- **The model.** It calls the `screenshot` tool (`screenshot.ts`). With no argument it gets the focused window.
  `mode: "monitor"` gives the whole screen. If a press picture is held, the tool returns it at once and says how old
  it is. Otherwise (or after it was taken) the tool takes a new picture of the mode asked. The picture comes back
  as an image in the tool result. The island shows "Looking at the screen".
- **The question.** While a press picture is held, the prompt gets one line before the operator's words:

      Screen: a screenshot of the monitor from the key press (<N> s ago) is held. To see it, call the screenshot tool.

  The island and the answer keep the plain question. When the picture is still being grabbed as the question is
  ready, the question waits for it, up to 3 s. After 3 s the question goes without the line. A stop during the wait
  sends nothing to the agent.
- **A request during a grab.** The tool waits for the grab in progress (up to 25 s, the daemon's limit), then
  returns the press picture.
- **A failure.** The reason goes to `agentd.log` in the pill directory. The question goes without the line, and
  the island shows nothing extra.
- **Size.** A picture wider than 1920 pixels is scaled to 1920 when it is sent (HAMMING filter), and encoded as
  a JPEG at quality 85. Encoding is done only for a picture that is sent.
- **Off.** `KDE_AGENT_PRESS_SHOT=off` (also `0`, `false`, `no`) turns the key-press picture off. The screenshot
  tool still takes new pictures.
- **The agent reads the picture.** `desktop_script` refuses to read files of its own shots folder, because those
  are already in its result. It does not refuse the `shot-` files of `kde-agent shot`.

`kde-agent shot [--monitor]` takes a picture now, in the CLI's own process. It needs no daemon. It writes a JPEG,
`<pill dir>/shots/shot-<epoch ms>.jpg` (six stay), and prints its path. `--monitor` takes the monitor instead of the
active window. On a failure it prints the reason on stderr and exits 1.

### Tools, skill and extensions

Tools (the allow-list, in this order): `read`, `write`, `edit`, `bash`, `grep`, `find`;
`mcp__bladebro__act`, `mcp__bladebro__see`, `mcp__bladebro__state`, `mcp__bladebro__run`,
`mcp__bladebro__vision`; `screenshot`; `desktop_script`. Everything else is off: other built-in tools (`ls`),
web search, `ask_user_question`, todo, codemode, subagents, computer-use-linux's own tools.

Skill: `web-fetch-fallback` only. Extensions: `builtin:mcp` (bladebro registers its server
through it), pi-localllm-provider (the strata provider), pi-prefix-cache-compaction, patch-guard,
session-name (when the repo has it: it names the conversations), kde-agent (with
`KDE_AGENT_MODE=1`), and bladebro's extension. No other package loads
(`--no-extensions`, then each one with `-e`). The full command is in `agent/pi_command.py`.

The prompt is `agent/SYSTEM.md`: who the agent is, the tool order (shell and file tools first,
bladebro second, the screenshot tool and `desktop_script` last), the safety rules (no terminal, only the windows the task
names, facts only), the screen recipe (call the screenshot tool; no `desktop_script` for a question about the screen),
and the rules for `windows` and for failed commands.

### Stop

- Pill: Stop. The answer ends (aborted), the conversation stays. A follow-up take that listens ends with no question.
- `kde-agent stop`: the same.
- `kde-agent new`: refused while an answer runs. Stop first.
- `kde-agent quit`: stops the daemon and its Pi process. The next command starts them again.

### Files and environment

Everything is in `KDE_AGENT_PILL_DIR` (default `/tmp/kde-agent`, mode 0700): `agent.sock`
(the CLI), `pill-events.sock` (the pill's clicks and asks), `agentd.lock`, `agentd.log` (the
daemon), `pi.log` (the Pi process's stderr). The overlay's `pill.sock` is the shared contract
(`overlay/protocol.py`).

- `KDE_AGENT_PI`: the pi-bolt program (default: `pi-bolt` on PATH).
- `KDE_AGENT_HOME`: the Pi project folder of the agent (default
  `~/.cache/kde-agent/agent-home`). It holds `.pi/mcp.json`, which turns off the user's MCP
  servers (the `rea` server is not started for the desktop agent), and an empty
  `.pi/APPEND_SYSTEM.md`, which hides the terminal rules in `~/.pi/agent/APPEND_SYSTEM.md`. The
  folder is trusted for the Pi process only (`--approve`). Nothing under `~/.pi` is written.
- `KDE_AGENT_OVERLAY=off`: no overlay, so no pill and no ask field.
- `KDE_AGENT_STATE_DIR`: the takeover flag file (`pause`). The pill's Pause writes it.
- `KDE_AGENT_MEMORY`: the memory file (default `~/.pi/agent/kde-agent/memory.json`). See "Guide helper".
- `KDE_AGENT_PIP_CORNER`: the picture-in-picture corner when a command does not name one (default `br`).
- `KDE_AGENT_PIP_WIDTH`: the picture-in-picture width at the start (default 854; clamped to 854 to 1920).
- `KDE_AGENT_IDLE_NEW_S`: seconds without an answer before the next question starts a new conversation
  (default 600; 0 turns it off).
- `KDE_AGENT_FOLLOWUP`: `off`, `0`, `false` or `no` turns off the follow-up take after a microphone
  answer (default: on). `KDE_AGENT_FOLLOWUP_MS`: the follow-up's no-speech window (default 6000).
- `KDE_AGENT_TERMINAL_CMD`: the command `kde-agent terminal` runs instead of Konsole (words; `{session}`
  and `{home}` are replaced). Tests use it to record the launch; the default is host-run + Konsole.
- `KDE_AGENT_DRY_RUN=1`: a test run. The picture-in-picture is recorded but never sent to the overlay, and
  `pip choose` and `pip play` do not wait for a player.
- `talk.log` (in the pill directory): the voice input engine's stderr.
- `shots/` (in the pill directory, mode 0700): the pictures `kde-agent shot` writes (`shot-<ms>.jpg`; six stay).
  A key press's picture is never written to disk: it is held in memory (see "Screenshots").
- `KDE_AGENT_PRESS_SHOT=off` turns off the picture at a key press (see "Screenshots").
- `KDE_AGENT_GRAB`: the route of a picture, `kwin` (the default) or `spectacle` (skips KWin). Tests use `spectacle`.
- `KDE_AGENT_SPECTACLE`: the Spectacle command used when KWin is not (words; default `spectacle`). Tests use a fake one.
- `KDE_AGENT_SOCKET`: the daemon's socket. The daemon sets it for the Pi process, so the screenshot tool finds it.

### Measured (2026-12-12, strata local model)

| | terminal Pi | KDE agent |
|---|---|---|
| system prompt | 20,553 characters | 2,400 characters (`SYSTEM.md` is 1,554) |
| tools active at the start of a turn | 34 | 12 |
| prompt tokens, first request | 19,746 (5,770 new, 13,976 cached) | 6,801 (627 new, 6,156 cached) |

Answers from the live run: "What is 2+2? Answer in one word." gave `Four` with no tool.
"How many files are in /tmp/cul-test? Use a shell command." used `bash` only and gave 56 entries,
49 of them regular files.

### Limits

- The keyboard focus of the field (a click, Enter, Esc) is checked offscreen only. The field takes
  the keyboard only when it is open with it (`KeyboardInteractivityExclusive`, after a click on the
  island or `toggle`). See "Checking it live".
- The daemon owns `pill-events.sock`. A terminal Pi takes it over only with `KDE_AGENT_PILL=on`.
- The takeover countdown is written by the watcher to `/tmp/kde-agent/pill.sock`, whatever
  `KDE_AGENT_PILL_DIR` says.
- Pause, in the KDE agent: the flag file makes a running `desktop_script` wait before its next
  input. A new run is not refused; it waits at its first input.
- The screenshot at a key press is tested with a fake grabber and a fake Spectacle only. The KWin call is checked
  live (timing, the pixel order, a Spectacle comparison); the model's reading of the JPEG is not checked live yet.
- A question while another runs is refused (one conversation at a time, one local model).
- A Pi process that stops or is restarted (abort did not settle) starts a new conversation. The old one
  is still in `sessions`: `kde-agent resume` brings it back.
- The terminal hand-over is tested with a recorder (no window). Konsole with host-run is checked live only.
- The session names come from a model call (glm53 on the other server). Without it, the first words of the
  question are the name.

### Tests

`agent/`: `test_mapping.py` (events to pill messages, the label tables, the remark rules and their shared cases),
`test_pi_command.py` (the command line, the
override, the session folder), `test_conversations.py` (the new-conversation phrase, the session files,
the name match, the terminal command), `test_agentd.py` (the daemon with `fake_pi.py` and real sockets:
sessions, resume, terminal, the phrase, the pause, a remark before a tool call), `test_cli.py` (the CLI starts a real daemon process; `kde-agent shot`).
`test_screen.py` (the KWin pixels through a fake bus call: the formats, the pipe, the byte order; the Spectacle fallback
with a fake runner; the JPEG and its size; the six kept; the CLI). `test_press.py` (the daemon with a fake grabber and a fake
Spectacle: the press picture in memory, the Screen line, the wait of 3 s, a stop during the wait, a failed grab, the
switch, the 60 s limit, the screenshot command: the press picture once, then new pictures, the modes, a stuck grab).
`test/screenshot.test.mjs` (the tool's socket protocol against a fake daemon on a real socket; the reply's text and image). `overlay/test_ask.py` and `test_ask_qt.py` (the panel, offscreen Qt;
`ask_open` on a click). `test/helpers.test.mjs` (the `shot()` message without a window; the shots folder kept by
`prepareShotDir`). `test/desktop-script.test.mjs` (the read of a screen picture is not blocked). `test/agent-mode.test.mjs` (no
bridge in agent mode). `test/session-name.test.mjs` (the naming over RPC). None of them reaches the desktop,
the model or a terminal window.

## Guide helper: voice in, cards, picture-in-picture, memory (WP3b)

While a game runs, the operator presses a hotkey and talks: "find a guide for building a nether
portal in minecraft". The agent searches YouTube, shows five numbered cards in a strip under the
status pill (left to right, top of the screen, never the middle), and asks which one. The operator
says "video three". The agent plays it in a window in a corner (default bottom right, 854 x 480). The
agent keeps the operator's decisions (a corner, "just pick the best one") and uses them next time.
Answers are text only: nothing is spoken.

### Voice in: `kde-agent talk`

    kde-agent talk              start listening; run it again to stop
    kde-agent talk --wav FILE   use an audio file instead of the microphone (tests and checks)

- The daemon starts `agent/voice/talk_engine.mjs` (Node). It uses Pi Voice's engine, read from the
  installed package: the `transcribe-cpp` build, the catalog model named in `~/.pi/agent/pi-voice.json`
  (cohere-transcribe-2.0-nano), Pi Voice's Silero voice-activity model, its language detector
  (voxlingua107, limited to the preferred languages `en` and `vi`, as Pi Voice does for Auto) and its
  recorder (`@handy-computer/recorder`, the default microphone at 16 kHz). Nothing of Pi Voice runs.
- Follow-up takes: after each answer to a microphone question, the daemon starts a take with no key press.
  It waits `KDE_AGENT_FOLLOWUP_MS` (6000) for speech. Speech is asked, and the answer starts the next
  follow-up. Silence ends the chain: no "did not hear" line comes. The answer stays for the rest of its hold, then the island
  shows the idle line.
  `KDE_AGENT_FOLLOWUP=off` turns the chain off. See "What a press does".
- The take ends at the first pause after the speech (Silero, 2.0 s of quiet, so a short pause inside a sentence does not end it), after 8 s with no
  speech, after 30 s, or when `kde-agent talk` runs again (SIGUSR1). Then the whole take is
  transcribed (4 threads) and sent to the agent as a question. The island shows "Listening…", "Hearing
  you…", "Munching…", then the usual thinking and answer.
- The microphone opens before the models load. The models load while it records, so nothing said at
  the start is lost, and "Listening…" is true from the press on.
- The hotkey: bind `kde-agent talk` in System Settings ("Bind the hotkey" above). Pressing it again stops
  the take. True hold-to-talk needs key-release events, which KDE global shortcuts do not give, so the
  operator presses once to start and once to stop (or waits for the pause).
- Check input: a WAV made with Piper (a test fixture, not speech output) of "find a guide for building
  a nether portal in minecraft" comes out as "Find a guide for building a nether portal in Minecraft."
  (English detected at 100 %, 0.4 s).

### Videos: `kde-agent search`, cards, `kde-agent pip choose`

    kde-agent search "building a nether portal" --show   five videos, shown as cards
    kde-agent search "query"                             the list as JSON (no cards)
    kde-agent pip choose 3 [--corner br]                 play card 3 in a corner
    kde-agent cards --clear                              hide the cards

- Search: `yt-dlp "ytsearchN:<query>" --dump-json --flat-playlist`. Each result has id, title, channel,
  duration, thumbnail and page URL. The CLI runs yt-dlp (60 s limit); the daemon never waits on it.
- Cards: `{"kind": "cards", "state": "show", "items": [...]}` on the pill socket. Each card has the
  number (1..9, the "big number" the operator says), the thumbnail (loaded asynchronously by the
  overlay), the title (two lines), the channel and the duration. The strip is click-through and takes
  no keyboard. The cards hide when a choice is made, after 60 s with no choice, or on
  `kde-agent cards --clear`. The page URL is kept by the daemon, never sent to the overlay.
- Choice: `kde-agent pip choose N` reads card N from the daemon, asks yt-dlp for the progressive stream
  (`best[height<=480][acodec!=none][vcodec!=none]`, one fallback `best[height<=480]`), checks that the
  stream answers (see "The stream probe"), sends the stream URL to the player, hides the cards, and waits
  for the player's answer (see "The state report").
- Player (the PiP): `overlay/qml/Pip.qml`, a layer-shell window in the overlay with QtMultimedia
  (PySide6 6.12, FFmpeg backend). Measured offscreen: QtMultimedia decodes the progressive stream
  (640x360, with audio) and renders its frames, so mpv is not needed. Anchored to a corner, 854 x 480
  by default (see "Player size"), 24 px from the edges, click-through, no keyboard
  (`KeyboardInteractivityNone`, no activation on show): the game keeps its focus and its clicks. A
  capture hides the picture (not the sound), then shows it again. Controls: `kde-agent pip
  pause|resume|close|corner tl|tr|bl|br`, or words such as "bottom left". The overlay does not exit while
  a picture-in-picture plays (`check_exit`).

#### The stream probe

YouTube refuses a new stream URL with HTTP 403 for the first second or two after yt-dlp prints it.
Then the same URL answers with 206. The player opens the URL at once, so it gives up on the 403.
`kde-agent` therefore probes the URL before it sends it to the player (`agent/guide.py`, `wait_for_stream`):

- Each try sends `GET` with `Range: bytes=0-1023` and a browser User-Agent. The timeout is 5 s.
- HTTP 200 or 206: the stream is ready.
- HTTP 403, HTTP 5xx, or no answer: the probe tries again after 1 s. It stops after about 8 s.
- Any other status, such as 404: the probe stops at once. The URL is not a stream.
- Still refused at the end: the command fails with `YouTube refused the video stream (HTTP 403)`.
  No player starts. Other sites get "the video site refused the video stream".

The probe is a parameter (`probe=` in `resolve_stream`). The tests use fakes, so no test opens a
connection.

#### Player retries and the seek back

QtMultimedia can still fail after the probe. A player error does this (`Pip.qml`):

- The player loads the stream again after 1.5 s (`retryDelay`). It does this at most 4 times
  (`maxRetries`) for each source. A new play starts the count again, also for the same URL.
- An error in the middle of the video: once the stream can seek, the player goes back to the last
  position it played.
- When the fourth retry fails, the player reports `error` (see below) and stops retrying.

#### The state report: playing or error

The player tells the daemon what happens. The overlay sends one datagram to `pill-events.sock`:

    {"event": "pip", "state": "playing", "url": "<stream URL>"}
    {"event": "pip", "state": "error", "text": "<short error>", "url": "<stream URL>"}

- `playing`: the video plays (its first frame, or the state Playing with the media buffered). It is
  sent once for each play.
- `error`: the retries failed. The text is the player's error text (200 characters at most).
- The daemon keeps the state as `pip.status` in `kde-agent status`. It is `starting` after a play, then
  `playing` or `error`; the error text is in `pip.error`. A pause, a resume or a corner change does not
  change it.
- The daemon ignores a report about another stream. A late report of an old video cannot change a new one.
- `kde-agent pip choose N` and `kde-agent pip play URL` wait for the report. They read the daemon's
  state every 0.5 s, for 15 s at most (`PIP_WAIT_S` in `kde_agent.py`). Then:
  - `playing`: `kde-agent: playing <title> in the <corner> corner`. Exit 0.
  - `error`: `kde-agent: the video did not play: <error>`. Exit 1.
  - No report in 15 s: `kde-agent: the player gave no answer in 15 s`. Exit 1.
  - The picture-in-picture is closed or replaced before it plays: exit 1.
- `KDE_AGENT_DRY_RUN=1`: the command does not wait. It prints the same line as before.

#### Player size: `kde-agent pip size`

    kde-agent pip size bigger            25 % wider (the height follows: 16:9)
    kde-agent pip size smaller           25 % narrower
    kde-agent pip size small             854 pixels wide (854 x 480)
    kde-agent pip size medium            1280 pixels wide (1280 x 720)
    kde-agent pip size large             1600 pixels wide (1600 x 900)
    kde-agent pip size 1100              any width in pixels

- The default is 854 x 480. It is also the minimum. The maximum is 1920 x 1080.
- A width outside 854 to 1920 is clamped to that range. The height is the width times 9 / 16, rounded.
- The overlay keeps the player on its output: at most the output's width less 24 px on each side. On a
  narrow screen the player can be narrower than 854 px.
- `bigger` and `smaller` use the width the daemon keeps, so repeated steps add up.
- The size is kept for the next video. `pip size` works with no video playing.
- The daemon sends `{"kind": "pip", "state": "size", "width": W}` to the overlay before each play, and
  after each change.
- `KDE_AGENT_PIP_WIDTH` sets the start width. It takes a width or a size word. Anything else is 854.

### Memory: `kde-agent remember`, `forget`, `memory`

    kde-agent remember "picture-in-picture in the bottom right"
    kde-agent forget m2                    (or some of its words)
    kde-agent memory

- One JSON file: `~/.pi/agent/kde-agent/memory.json` (`DEFAULT_MEMORY_PATH` in `agent/memory.py`, the
  one constant; `KDE_AGENT_MEMORY` overrides it). Writes are atomic, mode 0600. A file that is not
  valid JSON is never overwritten: the command says where it is.
- At ask time the daemon puts the facts in front of the question ("Operator memory ... Apply them
  without asking again ... Operator says: <question>"). The pill and the result keep the plain
  question. The facts are read on every ask, so an edit applies at once.
- Up to 60 facts of 300 characters. A fact already there is not added twice. `forget` with words
  refuses when more than one fact matches.
- The agent writes facts itself when the operator states a lasting preference (SYSTEM.md). The
  location is the one open operator decision: change `DEFAULT_MEMORY_PATH` in one place.

### Pill messages of the guide

The pill keeps its own kinds and states. The guide adds:

| Kind | Fields | Who sends it |
|---|---|---|
| `step` | `text` | the daemon and the tool steps: "Searching videos for ...", "Found 5 videos. ...", "Opening picture-in-picture: <title>", "Still working. Click Stop to cancel." |
| `cards` | `state` show or hide, `items` | the daemon (`kde-agent cards`, `search --show`) |
| `pip` | `state` play, pause, resume, close, corner, size; `url`, `text`, `corner`, `width` | the daemon (`kde-agent pip`) |

A follow-up take sends `listening` with `followup: true`: the island keeps the answer and shows a small line.
The voice input has its own status states: `listening`, `hearing` and `transcribing` (the island shows
Listening…, Hearing you…, Munching…). They are not run states: no pause or stop button.
The agent's thinking stream is not sent to the pill any more; the pill shows steps (`mapping.py`
turns a `kde-agent` bash call into a human step, and a successful call adds no end line).

### Daemon and CLI: what changed

- `agentd.py`: `talk` (the engine's events in the select loop, a second `talk` sends SIGUSR1), `cards`,
  `cards_get`, `pip`, the memory in front of each question, the thinking stream left out of the pill,
  the PATH of the agent's bash (`agent/bin` first, so `kde-agent` works from the model's shell).
- `kde_agent.py`: the commands above. `search`, `remember`, `forget` and `memory` read or write files
  and need no daemon; the others start it when it is not running.
- `guide.py`: the stream probe, the size words and steps, the default width. `protocol.py`: the size
  message and the player's report (`encode_pip_event`). `Pip.qml`: the retries, the seek back, the reports.
- `talk.py`: the settings (from pi-voice.json and the catalog), the engine's command line, and the
  event reader (a non-blocking pipe). A second press before the engine's first event is sent with that
  event, so a quick double press is not lost.

### Environment

- `KDE_AGENT_NPM_ROOT`: the node_modules of the Pi packages (default `<agent dir>/npm/node_modules`).
- `KDE_AGENT_STT_MODEL`, `KDE_AGENT_STT_VAD`: override the transcription and VAD models
  (default: the model path in pi-voice.json, pi-voice's Silero model).
- `KDE_AGENT_FOLLOWUP` (on; `off`, `0`, `false`, `no` turn it off), `KDE_AGENT_FOLLOWUP_MS` (6000): the
  follow-up take after an answer, and its no-speech window.
- `KDE_AGENT_STT_THREADS` (4), `KDE_AGENT_TALK_SILENCE_MS` (2000), `KDE_AGENT_TALK_NO_SPEECH_MS`
  (8000), `KDE_AGENT_TALK_MAX_MS` (30000), `KDE_AGENT_NODE`.
- `KDE_AGENT_PIP_CORNER` (`br`), `KDE_AGENT_PIP_WIDTH` (854; a width from 854 to 1920, or a size word),
  `KDE_AGENT_MEMORY`, `KDE_AGENT_DRY_RUN=1`.

### Tests

- `npm test` runs the Node tests of the endpointer and the argument parser (`test/talk-engine.test.mjs`),
  the agent's Python suite (`guide`, `memory`, `talk`, the daemon with the fake talk engine
  `fake_talk.py`, the CLI against a real daemon with yt-dlp replaced), and the overlay's suite (the
  pure state, and the two windows on the offscreen Qt platform, plus a QtMultimedia decode of a
  silent generated video with no audio output).
- Nothing in the tests opens a microphone, loads a model, touches the internet or plays sound. The
  player tests use a local HTTP server on 127.0.0.1 and a short silent video (ffmpeg). The stream probe
  uses a fake fetch. The CLI's wait tests run a real daemon; a helper thread sends the player's report.

### Checking it live (main agent)

1. Bind `kde-agent talk` to a shortcut. Press it, say "find a guide for building a nether portal",
   pause. The island shows Listening…, Munching…, then the five cards and the answer. Say nothing for
   6 s: the small follow-up line goes. After the rest of the answer's hold, the island shows the idle line.
2. Say "video three". The picture-in-picture plays bottom right. Check that the game keeps its focus
   and its input (type in the game during playback).
3. `kde-agent pip corner tl`, `pip pause`, `pip resume`, `pip close`. `kde-agent pip size bigger`, then
   `kde-agent pip size small`. The command prints the size; `kde-agent status` shows `pip.status`.
4. `kde-agent remember "picture-in-picture in the top left"`, then search again: the agent uses
   the corner without asking.
5. `kde-agent status` shows `cards`, `pip`, `memory`.

### Limits

- One talk at a time; a question is refused while the agent answers.
- Voice input loads the transcription model (about 0.4 s here, more on a cold cache) each time.
- No hold-to-talk (see above). A stop press during the model load waits for the model first.
- yt-dlp's stream URLs expire after a few hours; a video that is playing keeps its stream, a new
  choice resolves a new one.
- The picture-in-picture and the cards are verified offscreen; the live layer-shell placement, the
  focus behaviour and the audio output are not verified until the live test. The offscreen output is
  800 px wide, so the tests check the size fitted to it.
- The retries and the seek back are verified offscreen, with a local server. The stream probe is tested
  with fakes only. Its effect on YouTube's 403 window, and the seek on a real stream, need the live test.
- The picture-in-picture plays the video's sound through the default audio output (QtMultimedia). `pip pause`
  stops both picture and sound. Nothing is spoken: the agent's answers are text only.
- Non-YouTube pages work with `kde-agent pip play URL` when yt-dlp supports them; `search` is YouTube only.

## Install

    ln -sfn ~/GitHub/pi-extra/kde-agent ~/.pi/agent/extensions/kde-agent

Then `/reload`. Compiled Pi-Bolt: recompile after a change.

## Notes

- After `pi-bolt install` the package postinstall is blocked by npm
  `allowScripts`. Run `node npm/install.js` in
  `~/.pi/agent/npm/node_modules/@avifen/computer-use-linux` once.
- AT-SPI must be on: `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`.
- Inside the sandbox, start KDE programs with `bin/kde-run` (see above), and
  give CLI calls a `timeout`.
