#!/usr/bin/env python3
"""kde-agent overlay: a drop-in for computer-use-linux-indicator, plus the Dynamic Island.

Indicator (the upstream protocol, see protocol.py and capture.py): the same socket, the same
capture lock and acknowledgement, the same cursor, click ripple, keycaps and typing line, with
no upstream "is using your computer" pill. Click-through everywhere.

The island (the message contract is in protocol.py): top centre, from
$KDE_AGENT_PILL_DIR/pill.sock. Its shape follows what it shows (scene.Island). Only its rectangle
takes the pointer (the window mask), the play/pause, stop and close buttons send their events to
pill-events.sock, and KWin blurs it behind (blur.py). It sits below the top panel (panel.py): the
panel's thickness, or KDE_AGENT_ISLAND_TOP, is its top margin. While a full-screen window is
active on its output, it moves up to the top edge (fullscreen.py), and moves back when that ends.

Both are hidden while a server captures the screen, when idle, and the process exits after
ten idle minutes. One instance runs per session (lock file).

Run it with no arguments. It needs a Wayland session with wlr-layer-shell (KDE Plasma, sway,
wlroots). The launcher sets COMPUTER_USE_LINUX_INDICATOR_BIN to bin/computer-use-linux-indicator
(this folder). The pill comes from the KDE agent's daemon, or from a terminal Pi session with
KDE_AGENT_PILL=on (pill_bridge.py).

A hover on the island shows its last steps (what the agent did and does). While a run works, the line
shows its counter ("Step 3 · 12 s") and the model's last remark (a short text before a tool call).
A click on the island opens the ask field under it (ask.py) with the keyboard: Enter sends, Esc hides.
The island hides after a quiet minute (KDE_AGENT_ISLAND_HIDE_S).

The sockets are bound first, before Qt loads, so a sender never waits for the windows. SIGTERM,
SIGINT and SIGHUP end the loop cleanly and remove the socket files. The Qt platform theme is
always "generic" and the XDG dirs are writable (paths.qt_environment), so no KDE config dialog.

Environment:
  KDE_AGENT_PILL_DIR          default /tmp/kde-agent (pill.sock, pill-events.sock)
  KDE_AGENT_XDG_DIR           where the writable XDG copies go (default /tmp/kde-agent/kde-xdg)
  KDE_AGENT_ISLAND_TOP        the island's top offset in px (0 = flush with the top edge); default: the top panel's
                                 thickness. When set, the offset is fixed: it never moves for a full-screen window
  KDE_AGENT_ISLAND_HIDE_S     seconds with no activity before the island hides (default 60; 0 = never). Activity:
                                 a message, a hover, a run or a take, a takeover, cards, a picture-in-picture or the
                                 ask field. The next message or talk press shows the island again
  KDE_AGENT_OVERLAY_OFFSCREEN=1  tests only: run on the offscreen Qt platform, no Wayland
"""

from __future__ import annotations

import errno
import fcntl
import os
import signal
import socket
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ask import FIELD, ISLAND, AskPanel  # noqa: E402
from capture import CaptureGate  # noqa: E402
from fullscreen import FullscreenDetector, KWinLink  # noqa: E402
from panel import ConfigWatch, TopOffset, config_home, fixed_top, island_top  # noqa: E402
from paths import (  # noqa: E402
    capture_lock,
    ensure_private_dir,
    fix_environment,
    indicator_lock,
    indicator_socket,
    pill_dir,
    pill_events_socket,
    pill_socket,
    qt_environment,
)
from protocol import (  # noqa: E402
    BIN,
    HELP,
    MAX_DATAGRAM,
    USAGE_EXIT,
    UsageError,
    agent_color,
    encode_ask,
    encode_ask_hide,
    encode_ask_open,
    encode_event,
    encode_pip_event,
    parse_indicator,
    parse_invocation,
    parse_pill,
)
from scene import (  # noqa: E402
    BUBBLE_OFFSET,
    BUBBLE_SIZE,
    CURSOR_SIZE,
    EDGE,
    EDGE_ISLAND_PAD,
    EXIT_AFTER_IDLE,
    ISLAND_CAP_FRACTION,
    ISLAND_GAP,
    ISLAND_RADIUS,
    ISLAND_SHADOW,
    ISLAND_WINDOW_W,
    Indicator,
    Island,
    Rect,
    bounding_box,
    hide_seconds,
    output_index,
    rounded_outline,
)
from blur import BlurBehind, kde_session_env  # noqa: E402
from scene_guide import (  # noqa: E402
    CARD_GAP,
    CARD_HEIGHT,
    CARDS_GAP,
    PIP_MARGIN,
    Cards,
    Pip,
)
from sprite import SPRITE_SCALE, cursor_sprite  # noqa: E402

# The ask field: one line of text, 640 px wide like the island's line, with the panel's corners.
ASK_PANEL_W = 640
ASK_PANEL_H = 66
ISLAND_TEXT_PX = 18

OFFSCREEN_ENV = "KDE_AGENT_OVERLAY_OFFSCREEN"
LAYER_SHELL_MISSING = "Failed to initialize layer-shell integration"
SIDES = ("top", "bottom", "left", "right")
FRAME_BUSY_MS = 16
# The rest frame. The island's counter changes once a second, so a frame at least every second shows it
# (this is 250 ms: a new second reaches the window within a quarter second).
FRAME_REST_MS = 250
HOLD_POLL_MS = 40
EXIT_CHECK_MS = 5_000
PILL_PINK = agent_color("Pi")


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class Spec:
    """One window the frame needs: its QML component, creation-time values, and per-frame values."""

    kind: str
    screen: object
    initial: dict = field(default_factory=dict)
    props: dict = field(default_factory=dict)


class Surfaces:
    """The layer-shell windows, keyed by what they show. Creates, updates and destroys them."""

    def __init__(self, engine, components: dict, log: Callable[[str], None]) -> None:
        self.engine = engine
        self.components = components
        self.log = log
        self.live: dict[tuple, object] = {}
        self.cache: dict[tuple, dict] = {}
        self.graveyard: list[object] = []

    def count(self) -> int:
        return len(self.live)

    def sync(self, specs: dict[tuple, Spec]) -> int:
        """Make the windows match `specs`. Returns how many windows were destroyed."""
        destroyed = 0
        for key in list(self.live):
            if key not in specs:
                self.destroy(key)
                destroyed += 1
        # Windows of one layer stack in the order they were made. An edge strip made now would lie over a live
        # island, so the island is made again, after the strips (specs keeps the island last).
        if any(key[0] == "edge" and key not in self.live for key in specs):
            for key in [k for k in self.live if k[0] == "island"]:
                self.destroy(key)
                destroyed += 1
        for key, spec in specs.items():
            window = self.live.get(key)
            if window is None:
                window = self.create(key, spec)
                if window is None:
                    continue
            self.update(key, spec.props)
        return destroyed

    def clear(self) -> int:
        keys = list(self.live)
        for key in keys:
            self.destroy(key)
        return len(keys)

    def create(self, key: tuple, spec: Spec):
        component = self.components.get(spec.kind)
        if component is None:
            return None
        initial = dict(spec.initial)
        initial["outputScreen"] = spec.screen
        window = component.createWithInitialProperties(initial)
        if window is None:
            self.log(f"could not create {spec.kind}: {component.errorString()}")
            return None
        window.setVisible(True)
        self.live[key] = window
        self.cache[key] = {}
        return window

    def update(self, key: tuple, props: dict) -> None:
        window = self.live[key]
        cache = self.cache[key]
        for name, value in props.items():
            if name not in cache or cache[name] != value:
                window.setProperty(name, value)
                cache[name] = value

    def destroy(self, key: tuple) -> None:
        window = self.live.pop(key)
        self.cache.pop(key, None)
        window.setVisible(False)
        window.deleteLater()
        self.graveyard.append(window)

    def collect(self) -> None:
        """Drop the Python references to windows Qt has deleted (deleteLater ran)."""
        self.graveyard.clear()


@dataclass
class BoundSockets:
    """The indicator and pill sockets, bound before Qt starts. Datagrams wait in the kernel until
    the event loop reads them, so nothing sent during startup is lost."""

    indicator: socket.socket
    pill: socket.socket
    indicator_path: str
    pill_path: str
    events_path: str

    def unlink(self) -> None:
        """Remove the socket files, so a sender gets no ECONNREFUSED from a dead overlay."""
        for path in (self.indicator_path, self.pill_path):
            try:
                os.unlink(path)
            except OSError:
                pass


def bind_sockets(runtime: str, pills: str) -> BoundSockets:
    """Bind the two sockets. The caller holds the instance lock, so a leftover file is stale."""
    indicator_path = indicator_socket(runtime)
    pill_path = pill_socket(pills)
    events_path = pill_events_socket(pills)
    bound: list[socket.socket] = []
    try:
        for path in (indicator_path, pill_path):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            bound.append(sock)
            sock.bind(path)
            sock.setblocking(False)
    except OSError:
        for sock in bound:
            sock.close()
        raise
    return BoundSockets(bound[0], bound[1], indicator_path, pill_path, events_path)


def sprite_url(rgb: tuple[int, int, int]) -> str:
    """The image provider URL of the cursor sprite for an agent colour."""
    return "image://sprite/%02x%02x%02x" % rgb


DEFAULT_SPRITE_RGB = bytes((0x9B, 0x8C, 0xFF))


def make_sprite_provider():
    """The QML image provider that serves the cursor sprites (sprite.py), one per agent colour."""
    from PySide6.QtGui import QImage
    from PySide6.QtQuick import QQuickImageProvider

    class _Sprites(QQuickImageProvider):
        def __init__(self) -> None:
            super().__init__(QQuickImageProvider.ImageType.Image)
            self.images: dict[str, QImage] = {}

        def requestImage(self, image_id, size, requested_size):  # noqa: N802 (Qt name)
            image = self.images.get(image_id)
            if image is None:
                try:
                    rgb = bytes.fromhex(image_id)
                except ValueError:
                    rgb = DEFAULT_SPRITE_RGB
                if len(rgb) != 3:
                    rgb = DEFAULT_SPRITE_RGB
                tint = tuple(channel / 255.0 for channel in rgb)
                side, data = cursor_sprite(tint, SPRITE_SCALE)
                image = QImage(data, side, side, side * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
                if len(self.images) > 32:
                    self.images.clear()
                self.images[image_id] = image
            size.setWidth(image.width())
            size.setHeight(image.height())
            return image

    return _Sprites()


class Bridge:
    """The QObject that QML calls: the island's hover and buttons, and the ask field, go through here."""

    def __init__(
        self,
        send: Callable[[str], None],
        ask_submit: Optional[Callable[[str], None]] = None,
        ask_hide: Optional[Callable[[], None]] = None,
        ask_touch: Optional[Callable[[], None]] = None,
        island_hover: Optional[Callable[[bool], None]] = None,
        island_close: Optional[Callable[[], None]] = None,
        island_toggle: Optional[Callable[[], None]] = None,
        island_stop: Optional[Callable[[], None]] = None,
        ask_hover: Optional[Callable[[bool], None]] = None,
        ask_focus: Optional[Callable[[], None]] = None,
        ask_has_text: Optional[Callable[[bool], None]] = None,
        island_click: Optional[Callable[[], None]] = None,
        pip_event: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        from PySide6.QtCore import QObject, Slot

        class _Bridge(QObject):
            @Slot(str)
            def pillEvent(self, name: str) -> None:  # noqa: N802 (QML name)
                send(name)

            @Slot(bool)
            def islandHover(self, hovered: bool) -> None:  # noqa: N802 (QML name)
                if island_hover is not None:
                    island_hover(hovered)

            @Slot()
            def islandClick(self) -> None:  # noqa: N802 (QML name)
                if island_click is not None:
                    island_click()

            @Slot()
            def islandClose(self) -> None:  # noqa: N802 (QML name)
                if island_close is not None:
                    island_close()

            @Slot()
            def islandToggle(self) -> None:  # noqa: N802 (QML name)
                if island_toggle is not None:
                    island_toggle()

            @Slot()
            def islandStop(self) -> None:  # noqa: N802 (QML name)
                if island_stop is not None:
                    island_stop()

            @Slot(str)
            def askSubmit(self, text: str) -> None:  # noqa: N802 (QML name)
                if ask_submit is not None:
                    ask_submit(text)

            @Slot()
            def askHide(self) -> None:  # noqa: N802 (QML name)
                if ask_hide is not None:
                    ask_hide()

            @Slot()
            def askTouch(self) -> None:  # noqa: N802 (QML name)
                if ask_touch is not None:
                    ask_touch()

            @Slot(bool)
            def askHover(self, hovered: bool) -> None:  # noqa: N802 (QML name)
                if ask_hover is not None:
                    ask_hover(hovered)

            @Slot()
            def askFocus(self) -> None:  # noqa: N802 (QML name)
                if ask_focus is not None:
                    ask_focus()

            @Slot(bool)
            def askHasText(self, has_text: bool) -> None:  # noqa: N802 (QML name)
                if ask_has_text is not None:
                    ask_has_text(has_text)

            @Slot(str, str, str)
            def pipEvent(self, state: str, text: str, url: str) -> None:  # noqa: N802 (QML name)
                if pip_event is not None:
                    pip_event(state, text, url)

        self.qobject = _Bridge()


class Overlay:
    """The running overlay: the sockets, the frame loop, the capture gate and the windows."""

    def __init__(
        self,
        app,
        runtime: str,
        lock_fd: int,
        pills: str,
        bound: Optional[BoundSockets] = None,
        config: Optional[str] = None,
        detect_fullscreen: bool = False,
    ) -> None:
        from PySide6.QtCore import QSocketNotifier, QTimer, QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        self.app = app
        self.clock = time.monotonic
        self.indicator = Indicator(self.clock)
        self.island = Island(measure=make_measure(), hide_after=hide_seconds(os.environ))
        # The Plasma config folder the panel's thickness is read from (the real one: run() passes it before Qt's XDG copies).
        self.config = config if config is not None else config_home(os.environ, os.path.expanduser("~"))
        # KDE_AGENT_ISLAND_TOP set: the offset is fixed. It never moves, and the config is not watched.
        fixed = fixed_top(os.environ)
        self.top = TopOffset(lambda: island_top(os.environ, self.config), moves=fixed is None)
        self.top.refresh(self.clock())
        self.config_watch: Optional[ConfigWatch] = None
        self.fullscreen = FullscreenDetector(runtime, self.log, self.kick)
        self.ask = AskPanel(self.clock)
        # Whether the pointer is on the island (QML reports it). The island's open state follows it: see _hold_island.
        self._island_pointer = False
        self._island_want = False
        self.blur = BlurBehind(self.log, session_ok=self.blur_session_ok)
        self.blur.check()
        # The windows' input and blur regions (rounded outlines in window coordinates), set per frame.
        self._masks: dict[tuple, list[tuple[float, float]]] = {}
        self._regions: dict[tuple, tuple[object, tuple]] = {}
        self._island_bottom = 0.0
        self.cards = Cards(self.clock)
        self.pip = Pip()
        # The picture-in-picture window lives outside Surfaces: a capture hides it, it does not restart it.
        self.pip_window = None
        self.pip_props: dict = {}
        # The width of the output the player was created on: its size is kept within it (scene_guide.fit_pip_width).
        self.pip_output_width: Optional[int] = None
        self.lock_fd = lock_fd
        self.gate = CaptureGate(lock_path=capture_lock(runtime))
        self.last_activity = self.clock()
        self.last_render = self.clock()

        # The sockets are bound by run() before Qt starts; a test or other caller may bind here.
        self.bound = bound if bound is not None else bind_sockets(runtime, pills)
        self.indicator_path = self.bound.indicator_path
        self.pill_path = self.bound.pill_path
        self.events_path = self.bound.events_path
        self.indicator_sock = self.bound.indicator
        self.pill_sock = self.bound.pill
        self.events_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.events_sock.setblocking(False)

        self.engine = QQmlEngine()
        self.bridge = Bridge(
            self.send_pill_event,
            self.ask_submit,
            self.ask_dismiss,
            self.ask_touch,
            self.island_hover,
            self.island_close,
            self.island_toggle,
            self.island_stop,
            ask_hover=self.ask_hover,
            ask_focus=self.ask_focus,
            ask_has_text=self.ask_has_text,
            island_click=self.island_click,
            pip_event=self.send_pip_event,
        )
        self.engine.rootContext().setContextProperty("overlay", self.bridge.qobject)
        self.sprites = make_sprite_provider()
        self.engine.addImageProvider("sprite", self.sprites)
        here = os.path.join(HERE, "qml")
        self.components = {}
        for name in ("Edge", "Cursor", "Bubble", "Island", "AskPanel", "Cards", "Pip"):
            component = QQmlComponent(self.engine, QUrl.fromLocalFile(os.path.join(here, f"{name}.qml")))
            if component.isError():
                raise RuntimeError(f"{name}.qml: " + "; ".join(e.toString() for e in component.errors()))
            self.components[f"{name}.qml"] = component
        self.surfaces = Surfaces(self.engine, self.components, self.log)

        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.render)
        self.hold_timer = QTimer()
        self.hold_timer.setInterval(HOLD_POLL_MS)
        self.hold_timer.timeout.connect(self.poll_capture)
        self.exit_timer = QTimer()
        self.exit_timer.setInterval(EXIT_CHECK_MS)
        self.exit_timer.timeout.connect(self.check_exit)
        self.notifiers = [
            QSocketNotifier(self.indicator_sock.fileno(), QSocketNotifier.Type.Read),
            QSocketNotifier(self.pill_sock.fileno(), QSocketNotifier.Type.Read),
        ]
        self.notifiers[0].activated.connect(lambda _fd: self.on_indicator_readable())
        self.notifiers[1].activated.connect(lambda _fd: self.on_pill_readable())
        self.exit_timer.start()
        if fixed is None:
            self.config_watch = ConfigWatch(self.config, self.config_changed)
        if detect_fullscreen and fixed is None:
            self.fullscreen.start(KWinLink())
        self.kick()

    # -- sockets -----------------------------------------------------------

    def log(self, message: str) -> None:
        sys.stderr.write(f"[{BIN}] {message}\n")
        sys.stderr.flush()

    def touch(self) -> None:
        self.last_activity = self.clock()

    def send_pill_event(self, name: str) -> None:
        self._send_event(encode_event(name))

    def send_pip_event(self, state: str, text: str, url: str) -> None:
        """The player's report to the daemon: "playing" or "error" for the stream `url`."""
        try:
            data = encode_pip_event(state, text, url)
        except ValueError as err:
            self.log(f"picture-in-picture report refused: {err}")
            return
        self._send_event(data)

    def _send_event(self, data: bytes) -> None:
        try:
            self.events_sock.sendto(data, self.events_path)
        except OSError:
            pass  # no listener (the Pi extension is not running): not an error

    def ask_submit(self, text: str) -> None:
        """Enter in the ask field: the keyboard goes back at once, the question goes to the agent."""
        self.ask.submitted(self.clock())
        self._send_event(encode_ask(text))
        self.kick()

    def ask_touch(self) -> None:
        """A key in the ask field: the field's idle timer starts again."""
        self.ask.touch(self.clock())

    def ask_hover(self, hovered: bool) -> None:
        """The pointer entered or left the field. Leaving it closes the field unless it has text or the keyboard."""
        self.ask.hover(FIELD, hovered, self.clock())
        self._hold_island(self.clock())
        self.kick()

    def ask_focus(self) -> None:
        """The operator clicked the field: it takes the keyboard (Enter, Esc or the idle timeout gives it back)."""
        self.ask.focus(self.clock())
        self.kick()

    def ask_has_text(self, has_text: bool) -> None:
        self.ask.set_text(has_text, self.clock())
        self.kick()

    def ask_dismiss(self) -> None:
        """Esc in the ask field: hide it and tell the agent it is closed."""
        self.ask.dismissed()
        self._send_event(encode_ask_hide())
        self.kick()

    def island_hover(self, hovered: bool) -> None:
        """The pointer entered or left the island (its rectangle only): the island shows its last steps (or the
        last answer) at once. A hover never opens the ask field."""
        now = self.clock()
        self._island_pointer = hovered
        self.ask.hover(ISLAND, hovered, now)
        self._hold_island(now)
        self.kick()

    def island_click(self) -> None:
        """A click on the island (not on its buttons): the ask field opens under it with the keyboard."""
        if self.island.hidden:
            return
        if self.ask.open_from_island(self.clock()):
            # The field is new: the daemon takes its screenshot now (the focused window is still the one the operator looks at).
            self._send_event(encode_ask_open())
        self._hold_island(self.clock())
        self.kick()

    def _hold_island(self, now: float) -> None:
        """The island is open while the pointer is on it, or a click on it opened its field (so the field does not
        move). Applied only when that changes, so a close mark (close_answer) is not undone every frame."""
        want = self._island_pointer or (self.ask.visible and self.ask.from_island)
        if want != self._island_want:
            self._island_want = want
            self.island.set_hover(want, now)

    def _forget_island_pointer(self, now: float) -> None:
        """The island's window is gone: no leave event will come, so the pointer is not on it any more."""
        if self._island_pointer:
            self._island_pointer = False
            self.ask.hover(ISLAND, False, now)
        self._hold_island(now)

    def island_close(self) -> None:
        """The close mark: the answer closes into the idle line."""
        self.island.close_answer()
        self.kick()

    def island_toggle(self) -> None:
        """Play/pause: the event the island's state asks for, shown at once."""
        self._send_event(encode_event(self.island.toggle_pause()))
        self.kick()

    def island_stop(self) -> None:
        self._send_event(encode_event("stop"))
        self.kick()

    def blur_session_ok(self) -> bool:
        """KWin blurs a KDE session on Wayland or X11. The offscreen platform is never one."""
        return self.app.platformName() in ("wayland", "xcb") and kde_session_env(os.environ)

    def on_indicator_readable(self) -> None:
        while True:
            try:
                data, sender = self.indicator_sock.recvfrom(4096)
            except OSError:
                break
            event = parse_indicator(data)
            if event is None:
                continue
            self.touch()
            now = self.clock()
            if event.capture == "begin":
                had_surfaces = self.surfaces.count() > 0
                reply = self.gate.begin(had_surfaces, now)
                if self.surfaces.clear():
                    self.gate.note_removed(now)
                self.hold_timer.start()
                if sender:
                    try:
                        self.indicator_sock.sendto(reply, sender)
                    except OSError:
                        pass
            elif event.capture == "end":
                self.gate.resume_if_free()
            elif event.tool:
                self.indicator.on_event(event, self.layout())
            self.kick()

    def on_pill_readable(self) -> None:
        while True:
            try:
                data, _sender = self.pill_sock.recvfrom(MAX_DATAGRAM)
            except OSError:
                break
            message = parse_pill(data)
            if message is None:
                continue
            self.touch()
            self.island.apply(message, self.clock())
            self.ask.apply(message, self.clock())
            self.cards.apply(message, self.clock())
            self.pip.apply(message)
            self.kick()

    def poll_capture(self) -> None:
        """While a capture holds the lock, wait; resume as soon as it is free."""
        if not self.gate.suspended:
            self.hold_timer.stop()
            return
        if not self.gate.resume_if_free():
            self.hold_timer.stop()
            self.kick()

    # -- frame loop --------------------------------------------------------

    def config_changed(self) -> None:
        """A Plasma config file changed: the panel is read again now, not at the next 30 s check."""
        self.top.invalidate()
        self.kick()

    def kick(self, delay_ms: int = 0) -> None:
        """Run the frame loop within `delay_ms` (sooner if it is already due sooner)."""
        if self.timer.isActive():
            if self.timer.remainingTime() <= delay_ms:
                return
            self.timer.stop()
        self.timer.start(delay_ms)

    def outputs(self) -> list[tuple[object, Rect]]:
        result = []
        for screen in self.app.screens():
            geometry = screen.geometry()
            result.append((screen, Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())))
        return result

    def layout(self) -> Optional[Rect]:
        return bounding_box([rect for _screen, rect in self.outputs()])

    def render(self) -> None:
        """One frame: advance the animations, then make the windows match the state."""
        now = self.clock()
        self.indicator.tick(now)
        if self._island_pointer and not any(key[0] == "island" for key in self.surfaces.live):
            self._forget_island_pointer(now)
        if self.ask.tick(now) is not None:
            # The field closed itself (idle, or nothing holds it): the agent is told it is closed.
            self._send_event(encode_ask_hide())
        self._hold_island(now)
        self.cards.tick(now)
        # Cards, a picture-in-picture and the ask field keep the island on screen (its idle timer waits).
        self.island.set_external(self.cards.visible or self.pip.active or self.ask.visible, now)
        self.island.tick(now, now - self.last_render)
        self.last_render = now
        if self.gate.suspended:
            if self.surfaces.clear():
                self.gate.note_removed(now)
            self.sync_pip(self.outputs(), hidden=True)
            self.kick(FRAME_REST_MS)
            return
        outs = self.outputs()
        specs = self.build_specs(now, outs)
        if self.surfaces.sync(specs):
            self.gate.note_removed(now)
        self.surfaces.collect()
        self.apply_regions()
        self.sync_pip(outs, hidden=False)
        if _FATAL["reason"]:
            self.log(_FATAL["reason"])
            self.surfaces.clear()
            self.app.exit(1)
            return
        busy = self.indicator.busy(now) or self.island.busy(now) or self.ask.visible or self.top.moving
        self.kick(FRAME_BUSY_MS if busy else FRAME_REST_MS)

    def pip_output(self, outs: list[tuple[object, Rect]]) -> Optional[int]:
        """The output of the pill and the cards: the one under the cursor, else the first."""
        if not outs:
            return None
        if self.indicator.cursor is not None:
            return output_index(self.indicator.cursor, [rect for _screen, rect in outs])
        return 0

    def sync_pip(self, outs: list[tuple[object, Rect]], hidden: bool) -> None:
        """Make the picture-in-picture window match the player state (created on the first play)."""
        if self.pip_window is None:
            if not self.pip.active or not outs:
                return
            index = self.pip_output(outs) or 0
            screen, rect = outs[index][0], outs[index][1]
            self.pip_window = self.components["Pip.qml"].createWithInitialProperties({"outputScreen": screen})
            if self.pip_window is None:
                self.log(f"could not create the picture-in-picture window: {self.components['Pip.qml'].errorString()}")
                return
            self.pip_props = {}
            self.pip_output_width = rect.w
        props = dict(self.pip.frame(self.pip_output_width))
        props["hidden"] = hidden
        props["margin"] = PIP_MARGIN
        for name, value in props.items():
            if self.pip_props.get(name) != value:
                self.pip_window.setProperty(name, value)
                self.pip_props[name] = value

    def island_output(self, outs: list[tuple[object, Rect]], cursor: Optional[tuple[float, float]]) -> int:
        """The output of the island, the field and the cards: the one under the cursor, else the first."""
        if cursor is None or not outs:
            return 0
        return output_index(cursor, [rect for _screen, rect in outs]) or 0

    def cards_top(self) -> int:
        """The top edge of the cards strip: under the island's bottom edge, with a gap."""
        return round(self._island_bottom + CARDS_GAP)

    def apply_regions(self) -> None:
        """Each shaped window's input region and blur region: its current rounded outline."""
        for key, points in self._masks.items():
            window = self.surfaces.live.get(key)
            if window is not None:
                self.set_region(key, window, points)

    def set_region(self, key: tuple, window, points: list[tuple[float, float]]) -> None:
        """Only this outline takes the pointer; KWin blurs behind it. Set again only when it changes."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QPolygon, QRegion

        ints = tuple((round(x), round(y)) for x, y in points)
        cached = self._regions.get(key)
        if cached is not None and cached[0] is window and cached[1] == ints:
            return
        region = QRegion(QPolygon([QPoint(x, y) for x, y in ints]))
        window.setMask(region)
        if self.blur.available:
            import shiboken6

            self.blur.apply(shiboken6.getCppPointer(window)[0], shiboken6.getCppPointer(region)[0])
        self._regions[key] = (window, ints)

    def build_specs(self, now: float, outs: list[tuple[object, Rect]]) -> dict[tuple, Spec]:
        specs: dict[tuple, Spec] = {}
        rects = [rect for _screen, rect in outs]
        frame = self.indicator.frame(now)
        self._masks = {}
        island_index = self.island_output(outs, frame.cursor)
        # The island's top offset: under the top panel, or at the top edge while a full-screen window is active on
        # the island's output. It eases between the two (panel.py). Read here, so the panel is read on a frame that runs.
        full_screen = bool(outs) and self.fullscreen.on_output(outs[island_index][0].name())
        shown = self.fullscreen.panel_on(outs[island_index][0].name()) if outs else None
        offset = self.top.refresh(now, full_screen, shown)
        island = None
        cap = 0
        if outs:
            _screen, output = outs[island_index]
            cap = round(output.h * ISLAND_CAP_FRACTION)
            self.island.set_cap(cap)
            island = self.island.frame(now)
        shown = island is not None and island.presence > 0.001
        # Below the island: what sits under the island follows its bottom. With no island, the line
        # under the panel is the reference (the island would sit there).
        self._island_bottom = offset + island.shape_h if shown else float(offset)
        if frame.active and outs:
            for index, (screen, rect) in enumerate(outs):
                for side in SIDES:
                    props = {"tint": _hex(frame.color), "alpha": frame.alpha}
                    if side == "top":
                        # The island's span is left empty on its output's top strip when the island reaches that
                        # strip (its top is under EDGE px). Otherwise the strip is whole (-1 = no gap).
                        start = end = -1.0
                        if shown and index == island_index and offset < EDGE:
                            start = max(0.0, (rect.w - island.shape_w) / 2 - EDGE_ISLAND_PAD)
                            end = min(float(rect.w), (rect.w + island.shape_w) / 2 + EDGE_ISLAND_PAD)
                        props.update(gapStart=start, gapEnd=end)
                    specs[("edge", screen.name(), side)] = Spec(
                        "Edge.qml",
                        screen,
                        initial={
                            "side": side,
                            "outputWidth": int(rect.w),
                            "outputHeight": int(rect.h),
                            "thickness": EDGE,
                        },
                        props=props,
                    )
        if frame.cursor is not None and frame.active and outs:
            tip = frame.cursor
            index = output_index(tip, rects)
            screen, rect = outs[index]
            left = round(_clamp(tip[0] - CURSOR_SIZE / 2 - rect.x, 0, rect.w - CURSOR_SIZE))
            top = round(_clamp(tip[1] - CURSOR_SIZE / 2 - rect.y, 0, rect.h - CURSOR_SIZE))
            tip_x = tip[0] - (rect.x + left)
            tip_y = tip[1] - (rect.y + top)
            props = {
                "marginTop": top,
                "marginLeft": left,
                "tipX": tip_x,
                "tipY": tip_y,
                "sprite": sprite_url(frame.color),
                "tint": _hex(frame.color),
                "alpha": frame.alpha,
                "angle": frame.angle,
                "pressScale": frame.scale,
                "ringOn": False,
                "ringX": 0.0,
                "ringY": 0.0,
                "ringR": 0.0,
                "ringAlpha": 0.0,
            }
            if frame.pulse is not None:
                t, px, py = frame.pulse
                props.update(
                    ringOn=True,
                    ringX=px - (rect.x + left),
                    ringY=py - (rect.y + top),
                    ringR=10.0 + 30.0 * (1.0 - (1.0 - t) ** 3),
                    ringAlpha=0.9 * (1.0 - t) * frame.alpha,
                )
            specs[("cursor", screen.name())] = Spec(
                "Cursor.qml", screen, initial={"marginTop": top, "marginLeft": left}, props=props
            )
        if (frame.keys or frame.text is not None) and outs:
            if frame.cursor is not None:
                anchor = (frame.cursor[0] + BUBBLE_OFFSET[0], frame.cursor[1] + BUBBLE_OFFSET[1])
                index = output_index(frame.cursor, rects)
            else:
                index = 0
                screen_rect = rects[index]
                anchor = (
                    screen_rect.x + (screen_rect.w - BUBBLE_SIZE[0]) / 2,
                    screen_rect.y + self._island_bottom + ISLAND_GAP,
                )
            screen, rect = outs[index]
            left = round(_clamp(anchor[0] - rect.x, 0, rect.w - BUBBLE_SIZE[0]))
            top = round(_clamp(anchor[1] - rect.y, 0, rect.h - BUBBLE_SIZE[1]))
            specs[("bubble", screen.name())] = Spec(
                "Bubble.qml",
                screen,
                initial={"marginTop": top, "marginLeft": left},
                props={
                    "marginTop": top,
                    "marginLeft": left,
                    "tint": _hex(frame.color),
                    "alpha": frame.alpha * frame.keys_alpha,
                    "mode": "keys" if frame.keys else "text",
                    "keys": list(frame.keys),
                    "typed": frame.text or "",
                    "blink": frame.blink,
                },
            )
        if self.cards.visible and outs:
            # The cards strip sits under the island, centred on the island's output. Never in the middle.
            screen, rect = outs[island_index]
            card_width, strip = self.cards.layout(rect.w)
            left = round(max(0.0, (rect.w - strip) / 2))
            top = self.cards_top()
            specs[("cards", screen.name())] = Spec(
                "Cards.qml",
                screen,
                initial={"marginTop": top, "marginLeft": left},
                props={
                    "marginTop": top,
                    "marginLeft": left,
                    "items": self.cards.items,
                    "cardWidth": card_width,
                    "cardHeight": CARD_HEIGHT,
                    "cardGap": CARD_GAP,
                    "tint": _hex(PILL_PINK),
                },
            )
        if self.ask.visible and outs:
            # The field sits under the island (or under the cards strip when that shows), centred.
            screen, rect = outs[island_index]
            left = round((rect.w - ASK_PANEL_W) / 2)
            if self.cards.visible:
                top = self.cards_top() + CARD_HEIGHT + CARDS_GAP
            else:
                top = round(self._island_bottom + ISLAND_GAP)
            ask = self.ask.frame()
            specs[("ask", screen.name())] = Spec(
                "AskPanel.qml",
                screen,
                initial={"marginTop": top, "marginLeft": left, "editing": ask.editing},
                props={
                    "marginTop": top,
                    "marginLeft": left,
                    "editing": ask.editing,
                    "blurred": self.blur.available,
                    "tint": _hex(PILL_PINK),
                },
            )
            self._masks[("ask", screen.name())] = rounded_outline(0, 0, ASK_PANEL_W, ASK_PANEL_H, ISLAND_RADIUS, ISLAND_RADIUS)
        if shown:
            # The island: a window as wide as its widest shape, centred on the output, under the top panel (or at the top edge).
            # Below a panel (top > 0) there is no screen edge to clip its top, so its top corners are rounded.
            screen, rect = outs[island_index]
            window_w = round(ISLAND_WINDOW_W)
            window_h = round(cap + ISLAND_SHADOW)
            left = round((rect.w - window_w) / 2)
            flush = offset > 0
            specs[("island", screen.name())] = Spec(
                "Island.qml",
                screen,
                initial={"marginTop": offset, "marginLeft": left, "winWidth": window_w, "winHeight": window_h},
                props={
                    "marginTop": offset,
                    "marginLeft": left,
                    "flushTop": flush,
                    "winWidth": window_w,
                    "winHeight": window_h,
                    "presence": island.presence,
                    "shapeW": island.shape_w,
                    "shapeH": island.shape_h,
                    "targetW": island.target_w,
                    "mode": island.mode,
                    "expanded": island.expanded,
                    "headline": island.headline,
                    "dot": island.dot,
                    "bold": island.bold,
                    "rows": list(island.rows),
                    "stepSerial": island.step_serial,
                    "counter": island.counter,
                    "remark": island.remark,
                    "answer": island.answer,
                    "closable": island.close,
                    "followup": island.followup,
                    "paused": island.paused,
                    "running": island.active,
                    "blurred": self.blur.available,
                    "tint": _hex(PILL_PINK),
                },
            )
            x0 = (window_w - island.shape_w) / 2
            self._masks[("island", screen.name())] = rounded_outline(
                x0, 0, island.shape_w, island.shape_h, ISLAND_RADIUS if flush else 0, ISLAND_RADIUS
            )
        return specs

    def check_exit(self) -> None:
        """Exit after ten idle minutes, when nothing is on screen and no pill is active."""
        if _FATAL["reason"]:
            self.app.exit(1)
            return
        now = self.clock()
        if (
            self.surfaces.count() == 0
            and not self.indicator.active
            and self.island.presence <= 0.001
            and not self.ask.visible
            and not self.pip.active
            and not self.gate.suspended
            and now - self.last_activity >= EXIT_AFTER_IDLE
        ):
            self.app.quit()

    def close(self) -> None:
        """Remove the sockets and close the files. Runs when the event loop ends, however it ends."""
        self.fullscreen.stop()
        self.config_watch = None
        self.bound.unlink()
        if self.pip_window is not None:
            self.pip_window.setVisible(False)
            self.pip_window.deleteLater()
            self.pip_window = None
        for sock in (self.indicator_sock, self.pill_sock, self.events_sock):
            try:
                sock.close()
            except OSError:
                pass
        self.gate.close()


def make_measure():
    """The island's text measure: the wrapped size of a text, with the font the QML text uses."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QFont, QFontMetrics

    font = QFont()
    font.setPixelSize(ISLAND_TEXT_PX)
    metrics = QFontMetrics(font)

    def measure(text: str, width: float) -> tuple[float, float]:
        if not text:
            return 0.0, 0.0
        rect = metrics.boundingRect(QRect(0, 0, int(width), 1_000_000), int(Qt.TextFlag.TextWordWrap), text)
        return float(rect.width()), float(rect.height())

    return measure


def _take_instance_lock(runtime: str) -> Optional[int]:
    """The single-instance lock. None when another overlay holds it."""
    fd = os.open(indicator_lock(runtime), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as err:
        os.close(fd)
        if err.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            return None
        raise
    return fd


# Set by the Qt message handler. The frame loop reads it and exits.
_FATAL: dict[str, Optional[str]] = {"reason": None}


def _message_handler(_kind, _context, message: str) -> None:
    """Qt's log: keep it on stderr, and remember when the compositor has no layer-shell.

    Without layer-shell LayerShellQt leaves each window as an ordinary toplevel, which must not
    be drawn over the desktop. So the overlay exits, and the server treats it as unavailable.
    """
    if LAYER_SHELL_MISSING in message and not _FATAL["reason"]:
        _FATAL["reason"] = "the compositor has no wlr-layer-shell: the overlay cannot draw (the server falls back to no indicator)"
    sys.stderr.write(message + "\n")


# Set by the stop signals. Read by run(), which exits cleanly (and removes the socket files) at once.
_STOP: dict[str, object] = {"requested": False, "app": None}


def _request_stop(_signum, _frame) -> None:
    _STOP["requested"] = True
    app = _STOP["app"]
    if app is not None:
        app.quit()


def run() -> int:
    # Installed first: a signal at any later point ends the overlay cleanly, sockets removed.
    _STOP["requested"] = False
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        signal.signal(getattr(signal, name), _request_stop)
    home = os.path.expanduser("~")
    runtime = fix_environment(os.environ, home)
    # The Plasma config (the panel's thickness): read before qt_environment may point XDG_CONFIG_HOME at a copy.
    config = config_home(os.environ, home)
    try:
        lock_fd = _take_instance_lock(runtime)
    except OSError as err:
        sys.stderr.write(f"[{BIN}] lock file in {runtime}: {err}\n")
        return 1
    if lock_fd is None:
        return 0  # another overlay runs in this session
    offscreen = bool(os.environ.get(OFFSCREEN_ENV))
    if not os.environ.get("WAYLAND_DISPLAY") and not offscreen:
        sys.stderr.write(f"[{BIN}] no Wayland session (WAYLAND_DISPLAY is not set)\n")
        return 1
    if os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
        os.environ.setdefault("QT_WAYLAND_SHELL_INTEGRATION", "layer-shell")
        os.environ.setdefault("QT_WAYLAND_DISABLE_WINDOWDECORATION", "1")
    # The forced theme and the writable XDG dirs: before Qt reads its environment.
    qt_environment(os.environ, home)
    pills = pill_dir(os.environ)
    try:
        ensure_private_dir(pills)
    except OSError as err:
        sys.stderr.write(f"[{BIN}] {pills}: {err}\n")
        return 1
    if _STOP["requested"]:
        return 0
    # The sockets answer before the heavy part (Qt, QML) loads: a sender never sees ECONNREFUSED
    # during startup, and its datagrams wait in the kernel until the event loop reads them.
    try:
        bound = bind_sockets(runtime, pills)
    except OSError as err:
        sys.stderr.write(f"[{BIN}] could not bind the sockets in {runtime}: {err}\n")
        return 1
    if _STOP["requested"]:
        bound.unlink()
        return 0

    from PySide6.QtCore import qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication, QSurfaceFormat

    # Four samples per pixel for every window: the shapes and rounded rectangles are anti-aliased.
    surface = QSurfaceFormat()
    surface.setSamples(4)
    surface.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(surface)
    qInstallMessageHandler(_message_handler)
    app = QGuiApplication([BIN])
    app.setQuitOnLastWindowClosed(False)
    _STOP["app"] = app
    try:
        overlay = Overlay(app, runtime, lock_fd, pills, bound, config=config, detect_fullscreen=True)
    except (OSError, RuntimeError) as err:
        bound.unlink()
        sys.stderr.write(f"[{BIN}] {err}\n")
        return 1
    # Removes the sockets when the event loop ends, however it ends.
    app.aboutToQuit.connect(overlay.close)
    if _STOP["requested"]:
        overlay.close()
        return 0
    return app.exec()


def main(argv: Optional[list[str]] = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        mode = parse_invocation(arguments)
    except UsageError as err:
        sys.stderr.write(f"{BIN}: {err}\nUsage: {BIN}\nRun '{BIN} --help' for details.\n")
        return USAGE_EXIT
    if mode == "help":
        sys.stdout.write(HELP)
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main())
