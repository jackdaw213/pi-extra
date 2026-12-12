#!/usr/bin/env python3
"""Render the overlay's scenes to PNG, offscreen, for review. Never touches a live desktop.

    python3 overlay/shots.py OUTDIR

Each scene runs the real Overlay on the Qt offscreen platform with a fake clock, so every frame
is exact. Each layer-shell window is grabbed (QQuickWindow.grabWindow) and composed at its
layer-shell position on a 3440x1440 canvas. Offscreen, anchors and margins are not applied by the
compositor, so this script places the windows itself. Zoomed crops (4x, nearest) show the edges.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

W, H = 3440, 1440
EDGE_THICKNESS = 26


def _offscreen_environment() -> tuple[str, str]:
    runtime = tempfile.mkdtemp(prefix="gc-shots-rt-")
    pills = tempfile.mkdtemp(prefix="gc-shots-pills-")
    os.chmod(runtime, 0o700)
    os.chmod(pills, 0o700)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["GAME_CONTROL_OVERLAY_OFFSCREEN"] = "1"
    os.environ["XDG_RUNTIME_DIR"] = runtime
    os.environ["GAME_CONTROL_PILL_DIR"] = pills
    os.environ.pop("WAYLAND_DISPLAY", None)
    return runtime, pills


class _Clock:
    def __init__(self) -> None:
        self.now = time.monotonic()

    def __call__(self) -> float:
        return self.now


class Scene:
    """One overlay with a fake clock and a 3440x1440 virtual output."""

    def __init__(self) -> None:
        import socket as _socket

        import overlay as ov
        from PySide6.QtGui import QGuiApplication

        self.ov = ov
        self.runtime, self.pills = _offscreen_environment()
        self.app = QGuiApplication.instance() or QGuiApplication([ov.BIN])
        self.lock = ov._take_instance_lock(self.runtime)
        self.overlay = ov.Overlay(self.app, self.runtime, self.lock, self.pills)
        self.clock = _Clock()
        o = self.overlay
        o.clock = self.clock
        o.indicator.clock = self.clock
        o.pill.clock = self.clock
        o.last_render = self.clock.now
        o.last_activity = self.clock.now
        self.screen = self.app.screens()[0]
        o.outputs = lambda: [(self.screen, ov.Rect(0, 0, W, H))]
        self._socket = _socket
        self.indicator_path = os.path.join(self.runtime, "computer-use-linux-indicator.sock")
        self.pill_path = os.path.join(self.pills, "pill.sock")

    def close(self) -> None:
        import shutil

        self.overlay.close()
        shutil.rmtree(self.runtime, ignore_errors=True)
        shutil.rmtree(self.pills, ignore_errors=True)

    # -- driving ----------------------------------------------------------

    def pump(self, seconds: float = 0.0) -> None:
        self.app.processEvents()
        if seconds:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.002)

    def advance(self, seconds: float, step: float = 1 / 60) -> None:
        """Move the clock forward in frames, rendering each one (what the frame loop does)."""
        left = seconds
        while left > 1e-9:
            dt = min(step, left)
            self.clock.now += dt
            left -= dt
            self.overlay.render()
            self.app.processEvents()

    def send_indicator(self, payload: dict) -> None:
        import json

        sock = self._socket.socket(self._socket.AF_UNIX, self._socket.SOCK_DGRAM)
        try:
            sock.sendto(json.dumps(payload).encode(), self.indicator_path)
        finally:
            sock.close()
        # Read the datagram now, as the notifier would, at the current fake time.
        self.overlay.on_indicator_readable()

    def send_pill(self, payload: dict) -> None:
        """A pill message, applied as the pill socket's notifier would apply it."""
        import json

        from protocol import parse_pill

        message = parse_pill(json.dumps(payload).encode())
        assert message is not None, payload
        self.overlay.touch()
        self.overlay.pill.apply(message, self.clock.now)
        self.overlay.kick()

    # -- pictures ---------------------------------------------------------

    def windows(self) -> list[tuple[tuple, object]]:
        return sorted(self.overlay.surfaces.live.items(), key=lambda item: (item[0][0], str(item[0][1:])))

    def position(self, key: tuple, window) -> tuple[int, int]:
        if key[0] == "edge":
            side = key[2]
            if side == "bottom":
                return 0, H - EDGE_THICKNESS
            if side == "right":
                return W - EDGE_THICKNESS, 0
            return 0, 0
        return int(window.property("marginLeft") or 0), int(window.property("marginTop") or 0)

    def compose(self):
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QImage, QLinearGradient, QBrush, QPainter, QPen

        canvas = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(canvas)
        # A stand-in desktop: a dark gradient and a white page, so the translucent panels show.
        grad = QLinearGradient(QPointF(0, 0), QPointF(W, H))
        grad.setColorAt(0.0, QColor(31, 42, 61))
        grad.setColorAt(1.0, QColor(15, 21, 32))
        painter.fillRect(0, 0, W, H, QBrush(grad))
        painter.fillRect(QRectF(560, 260, 1320, 880), QColor(245, 245, 240))
        painter.setPen(QPen(QColor(190, 190, 185), 2))
        for row in range(14):
            painter.drawLine(600, 320 + row * 52, 1840, 320 + row * 52)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for key, window in self.windows():
            image = window.grabWindow()
            x, y = self.position(key, window)
            painter.drawImage(x, y, image)
        painter.end()
        return canvas


def save(image, path: str) -> None:
    if not image.save(path, "PNG"):
        raise OSError(f"could not write {path}")


def zoom(image, x: int, y: int, w: int, h: int, factor: int = 4):
    from PySide6.QtCore import Qt

    crop = image.copy(x, y, w, h)
    return crop.scaled(w * factor, h * factor, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)


def render_all(outdir: str) -> list[str]:
    """Render every review scene into outdir. Returns the file names written."""
    os.makedirs(outdir, exist_ok=True)
    written: list[str] = []

    def picture(scene: Scene, name: str) -> object:
        scene.pump(0.02)
        image = scene.compose()
        path = os.path.join(outdir, name + ".png")
        save(image, path)
        written.append(path)
        return image

    scene = Scene()
    try:
        # 1. cursor at rest: after a click, settled (glide done, sway done, pulse gone).
        scene.send_indicator({"agent": "Pi", "tool": "click", "x": 1000, "y": 500, "space": [W, H]})
        scene.advance(3.0)
        image = picture(scene, "01-cursor-rest")
        save(zoom(image, 960, 460, 96, 96), os.path.join(outdir, "01-cursor-rest-zoom.png"))
        written.append(os.path.join(outdir, "01-cursor-rest-zoom.png"))

        # 2. cursor mid-glide: 0.12 s into a glide of about 0.3 s.
        scene.send_indicator({"agent": "Pi", "tool": "click", "x": 2300, "y": 900, "space": [W, H]})
        scene.advance(0.12)
        image = picture(scene, "02-cursor-glide")
        tip = scene.overlay.indicator.cursor_position(scene.clock.now)
        save(zoom(image, int(tip[0]) - 100, int(tip[1]) - 100, 200, 200), os.path.join(outdir, "02-cursor-glide-zoom.png"))
        written.append(os.path.join(outdir, "02-cursor-glide-zoom.png"))

        # 3. click ripple: the glide has landed; the press is 0.08 s old, the ring is growing.
        scene.advance(0.28)
        image = picture(scene, "03-click-ripple")
        save(zoom(image, 2240, 840, 120, 120), os.path.join(outdir, "03-click-ripple-zoom.png"))
        written.append(os.path.join(outdir, "03-click-ripple-zoom.png"))
        scene.advance(3.0)

        # 4. keycaps: a shortcut, one second after it was pressed.
        scene.send_indicator({"agent": "Pi", "tool": "press_key", "x": 2300, "y": 900, "space": [W, H], "keys": ["Ctrl", "Shift", "T"]})
        scene.advance(1.0)
        image = picture(scene, "04-keycaps")
        save(zoom(image, 2280, 880, 260, 80), os.path.join(outdir, "04-keycaps-zoom.png"))
        written.append(os.path.join(outdir, "04-keycaps-zoom.png"))
        scene.advance(3.0)

        # 5. typing line: the last characters typed, with the caret.
        scene.send_indicator({"agent": "Pi", "tool": "type_text", "x": 2300, "y": 900, "space": [W, H], "text": "Hello, world. This is the sentence typed into the field"})
        scene.advance(1.0)
        image = picture(scene, "05-typing-line")
        save(zoom(image, 2280, 880, 480, 80), os.path.join(outdir, "05-typing-line-zoom.png"))
        written.append(os.path.join(outdir, "05-typing-line-zoom.png"))
        scene.advance(3.0)

        # 6. edge halo: the glow along the screen edges while an action runs (fresh action).
        scene.send_indicator({"agent": "Pi", "tool": "scroll", "x": 1700, "y": 700, "space": [W, H]})
        scene.advance(2.6)
        image = picture(scene, "06-edge-halo")
        save(zoom(image, 0, 0, 200, 120), os.path.join(outdir, "06-edge-halo-zoom.png"))
        written.append(os.path.join(outdir, "06-edge-halo-zoom.png"))
    finally:
        scene.close()

    scene = Scene()
    try:
        # 7. pill: thinking with streamed text and the current step.
        scene.send_pill({"kind": "status", "state": "thinking", "source": "extension"})
        scene.send_pill({"kind": "thinking", "text": "The Save dialog is open. Its button is at the bottom right, so I will check the window title first and then click it."})
        scene.send_pill({"kind": "step", "text": "desktop_script: click Save"})
        scene.advance(1.0)
        image = picture(scene, "07-pill-thinking")
        save(zoom(image, 1320, 20, 800, 200, 2), os.path.join(outdir, "07-pill-thinking-zoom.png"))
        written.append(os.path.join(outdir, "07-pill-thinking-zoom.png"))
        scene.advance(3.0)

        # 8. takeover countdown.
        scene.send_pill({"kind": "takeover", "seconds": 4, "text": "No input detected \u2014 resuming in 4 s", "source": "takeover"})
        scene.advance(1.0)
        image = picture(scene, "08-pill-takeover")
        save(zoom(image, 1320, 20, 800, 200, 2), os.path.join(outdir, "08-pill-takeover-zoom.png"))
        written.append(os.path.join(outdir, "08-pill-takeover-zoom.png"))
        scene.send_pill({"kind": "takeover", "seconds": 0, "source": "takeover"})
        scene.send_pill({"kind": "status", "state": "paused", "source": "extension"})
        scene.advance(1.0)
        picture(scene, "08b-pill-paused")
        scene.advance(3.0)

        # 9. pill idle: after the demo ended, steady, before it fades out (8 s).
        scene.send_pill({"kind": "status", "state": "done", "source": "extension"})
        scene.send_pill({"kind": "status", "state": "idle", "source": "extension"})
        scene.advance(2.0)
        image = picture(scene, "09-pill-idle")
        save(zoom(image, 1320, 20, 800, 200, 2), os.path.join(outdir, "09-pill-idle-zoom.png"))
        written.append(os.path.join(outdir, "09-pill-idle-zoom.png"))
    finally:
        scene.close()

    scene = Scene()
    try:
        # 10. the buttons at rest, under the pointer, and pressed (synthetic mouse events).
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QColor, QImage, QPainter
        from PySide6.QtTest import QTest

        scene.send_pill({"kind": "status", "state": "thinking", "source": "extension"})
        scene.send_pill({"kind": "step", "text": "desktop_script: click Save"})
        scene.advance(1.0)
        key, window = next((k, w) for k, w in scene.windows() if k[0] == "pill")
        pause = next(item for item in _pill_buttons(window.contentItem()) if item.property("label") == "Pause")
        centre = pause.mapToScene(QPointF(pause.width() / 2, pause.height() / 2))
        point = QPoint(int(centre.x()), int(centre.y()))
        images = []
        scene.pump(0.2)
        scene.advance(0.3)
        # The colour changes are QML transitions on real time: wait, do not step the fake clock.
        QTest.mouseMove(window, point)
        scene.pump(0.4)
        images.append(window.grabWindow())
        QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        scene.pump(0.4)
        images.append(window.grabWindow())
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        QTest.mouseMove(window, QPoint(0, 0))
        scene.pump(0.4)
        rest = window.grabWindow()
        # Three rows, 3x: at rest, under the pointer, pressed. The crop is the Pause and Stop area.
        row_h = 130
        strip = QImage(510, 3 * row_h, QImage.Format.Format_ARGB32_Premultiplied)
        strip.fill(QColor(20, 20, 24))
        painter = QPainter(strip)
        for row, image in enumerate((rest, images[0], images[1])):
            painter.drawImage(0, row * row_h + 5, zoom(image, 600, 14, 170, 40, 3))
        painter.end()
        save(strip, os.path.join(outdir, "10-pill-buttons.png"))
        written.append(os.path.join(outdir, "10-pill-buttons.png"))
    finally:
        scene.close()
    return written


def _pill_buttons(item) -> list:
    """Every PillButton (the items with a label) under item."""
    found = []
    for child in item.childItems():
        if child.property("label") is not None and child.property("label") != "":
            found.append(child)
        found.extend(_pill_buttons(child))
    return found


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.stderr.write(__doc__)
        sys.exit(2)
    for path in render_all(sys.argv[1]):
        print(path)
