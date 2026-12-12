"""Is a full-screen window active on the island's output? KWin (Plasma 6, Wayland) tells the overlay.

The island moves to the top edge while this is so (panel.py). KWin knows each window's state. Its
D-Bus API reads a window by its id, and it has no call for the active window. (The Plasma window-
management protocol was not tried.) So the overlay loads a small KWin script:

  1. The overlay owns the D-Bus name org.gamecontrol.Island (object /Island) on the session bus.
  2. It loads the script with org.kde.kwin.Scripting (loadScript, then run on the script object).
  3. The script runs inside KWin. It calls the overlay (callDBus) when the active window changes,
     goes full screen or leaves it, or closes. Nothing polls.
  4. The overlay unloads the script when it exits. A copy that a crashed overlay left loaded is
     unloaded when the next overlay starts.

Nothing is written under ~/.config. The script file is in the overlay's runtime folder (mode 0600).

A failure never reaches the frame loop. If the session bus, KWin or the name is missing, start()
logs one line, and the island stays under the panel.

The D-Bus and KWin calls are in KWinLink. FullscreenDetector takes a link as a parameter, so the
tests use a fake link. test_fullscreen_dbus.py runs the real link on a private bus.
"""

from __future__ import annotations

import json
import os
from typing import Callable, Optional

SCRIPT_NAME = "game-control-island-fullscreen"
SCRIPT_FILE = "island-fullscreen.js"
SERVICE = "org.gamecontrol.Island"
OBJECT_PATH = "/Island"
INTERFACE = "org.gamecontrol.Island"
# The method the script calls: (the active window's output name, whether it is full screen).
REPORT = "FullscreenChanged"
CONNECTION_NAME = "game-control-island"
KWIN_SERVICE = "org.kde.KWin"
KWIN_SCRIPTING = "/Scripting"
KWIN_SCRIPTING_IFACE = "org.kde.kwin.Scripting"
KWIN_SCRIPT_IFACE = "org.kde.kwin.Script"
CALL_TIMEOUT_MS = 2000

# The script body. The constants above are written in front of it by script_source().
SCRIPT_BODY = """
var watched = {};

// Send one report to the overlay.
function send(output, fullScreen) {
    print("game-control island: active window fullScreen=" + fullScreen + " output=" + output);
    callDBus(SERVICE, OBJECT_PATH, INTERFACE, REPORT, output, fullScreen);
}

// Tell the overlay what the active window is now.
function report() {
    var win = workspace.activeWindow;
    var fullScreen = !!(win && win.fullScreen);
    var output = (win && win.output) ? String(win.output.name) : "";
    send(output, fullScreen);
}

// Listen to one window's full-screen and output changes. Once per window.
function watch(win) {
    if (!win) {
        return;
    }
    var key = String(win.internalId);
    if (watched[key]) {
        return;
    }
    watched[key] = true;
    win.fullScreenChanged.connect(report);
    win.outputChanged.connect(report);
}

workspace.windowActivated.connect(function (win) {
    watch(win);
    report();
});
// The active window closed. Unless another window takes focus at once, nothing is activated, so say so here.
workspace.windowRemoved.connect(function (win) {
    if (win === workspace.activeWindow) {
        send("", false);
    }
});
watch(workspace.activeWindow);
report();
print("game-control island: full-screen watch loaded");
"""


def script_source() -> str:
    """The KWin script (JavaScript): the D-Bus target as constants, then the body."""
    constants = {"SERVICE": SERVICE, "OBJECT_PATH": OBJECT_PATH, "INTERFACE": INTERFACE, "REPORT": REPORT}
    head = "\n".join(f"var {name} = {json.dumps(value)};" for name, value in constants.items())
    return head + "\n" + SCRIPT_BODY


def write_script(runtime: str) -> str:
    """Write the script into the runtime folder (mode 0600) and return its path."""
    path = os.path.join(runtime, SCRIPT_FILE)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(script_source())
    return path


def _quietly(call: Callable[[], object]) -> None:
    """Run a cleanup call. A failure here has nothing to report to: the overlay is ending or the step never happened."""
    try:
        call()
    except Exception:  # noqa: BLE001 - cleanup only
        pass


class FullscreenDetector:
    """Whether a full-screen window is active, and on which output. Off until start() works.

    `log` gets one line when start() fails. `on_change` runs when the state changes, so the
    frame loop can move the island.
    """

    def __init__(self, runtime: str, log: Callable[[str], None], on_change: Callable[[], None]) -> None:
        self.runtime = runtime
        self.log = log
        self.on_change = on_change
        self.active = False
        self.output = ""
        self.link = None
        self.script: Optional[str] = None

    def start(self, link) -> bool:
        """Take the name, write and load the script. True when it runs; False after one log line when it cannot."""
        try:
            link.register(self.report)
        except Exception as err:  # noqa: BLE001 - detection is optional: any failure keeps the island under the panel
            # The name is not ours, so nothing is unloaded or released here: another process's script stays as it is.
            self.log(f"fullscreen detection is off ({err}); the island stays under the panel")
            return False
        self.link = link
        try:
            self.script = write_script(self.runtime)
            link.load(self.script)
        except Exception as err:  # noqa: BLE001 - as above
            self.log(f"fullscreen detection is off ({err}); the island stays under the panel")
            self.stop()
            return False
        return True

    def stop(self) -> None:
        """Unload the script, release the name and forget the state. Safe to call again."""
        link, self.link = self.link, None
        was_active = self.active
        self.active = False
        self.output = ""
        if was_active:
            self.on_change()
        if link is None:
            return
        _quietly(link.unload)
        _quietly(link.unregister)
        if self.script is not None:
            _quietly(lambda: os.unlink(self.script))
            self.script = None

    def report(self, output: str, fullscreen: bool) -> None:
        """A report from the script: `output` is the active window's output, `fullscreen` its state."""
        before = (self.active, self.output)
        self.active = bool(fullscreen)
        self.output = str(output) if self.active else ""
        if (self.active, self.output) != before:
            self.on_change()

    def on_output(self, name: str) -> bool:
        """True when the active window is full screen on the output called `name`.

        A window whose output KWin does not name matches only a screen with no name. Qt names every
        Wayland output, so that window never moves an island (the safe default).
        """
        return self.active and name == self.output


class KWinLink:
    """The Qt side: the D-Bus name the script calls, and KWin's scripting calls.

    `address` names a private bus for the tests. Empty means the session bus. `name` is the Qt
    connection's name. Qt shares a named connection in one process, so the tests give each link its own.
    """

    def __init__(self, address: str = "", name: str = CONNECTION_NAME) -> None:
        self.address = address
        self.name = name
        self.bus = None
        self.receiver = None

    def _connection(self):
        from PySide6.QtDBus import QDBusConnection

        if self.bus is None:
            if self.address:
                bus = QDBusConnection.connectToBus(self.address, self.name)
            else:
                bus = QDBusConnection.sessionBus()
            if not bus.isConnected():
                raise RuntimeError("no D-Bus session bus")
            self.bus = bus
        return self.bus

    def register(self, on_report: Callable[[str, bool], None]) -> None:
        """Own SERVICE and publish the receiver at OBJECT_PATH. Raises when the name is taken."""
        from PySide6.QtDBus import QDBusConnection

        bus = self._connection()
        if not bus.registerService(SERVICE):
            raise RuntimeError(f"the name {SERVICE} is already taken")
        receiver = _receiver(on_report)
        if not bus.registerObject(OBJECT_PATH, receiver, QDBusConnection.RegisterOption.ExportAllSlots):
            bus.unregisterService(SERVICE)
            raise RuntimeError(f"cannot publish {OBJECT_PATH}")
        self.receiver = receiver

    def unregister(self) -> None:
        if self.bus is None or self.receiver is None:
            return
        self.bus.unregisterObject(OBJECT_PATH)
        self.bus.unregisterService(SERVICE)
        self.receiver = None

    def _call(self, path: str, interface: str, method: str, *args) -> list:
        from PySide6.QtDBus import QDBusInterface, QDBusMessage

        proxy = QDBusInterface(KWIN_SERVICE, path, interface, self._connection())
        proxy.setTimeout(CALL_TIMEOUT_MS)
        reply = proxy.call(method, *args)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            raise RuntimeError(f"{method}: {reply.errorMessage()}")
        return list(reply.arguments())

    def unload(self) -> None:
        """Unload this script by name. A script that is not loaded is not an error."""
        self._call(KWIN_SCRIPTING, KWIN_SCRIPTING_IFACE, "unloadScript", SCRIPT_NAME)

    def load(self, path: str) -> None:
        """Load the script from `path` and run it. A copy that is still loaded is unloaded first."""
        self.unload()
        (script_id,) = self._call(KWIN_SCRIPTING, KWIN_SCRIPTING_IFACE, "loadScript", path, SCRIPT_NAME)
        if int(script_id) < 0:
            raise RuntimeError("KWin would not load the script")
        self._call(f"{KWIN_SCRIPTING}/Script{int(script_id)}", KWIN_SCRIPT_IFACE, "run")


def _receiver(on_report: Callable[[str, bool], None]):
    """The QObject the script calls. Its D-Bus interface is INTERFACE; the slot is REPORT."""
    from PySide6.QtCore import ClassInfo, QObject, Slot

    @ClassInfo({"D-Bus Interface": INTERFACE})
    class _Receiver(QObject):
        @Slot(str, bool)
        def FullscreenChanged(self, output: str, fullscreen: bool) -> None:  # noqa: N802 (the D-Bus method name)
            on_report(output, fullscreen)

    return _Receiver()
