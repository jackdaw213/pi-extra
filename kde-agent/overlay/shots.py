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
    os.environ["KDE_AGENT_OVERLAY_OFFSCREEN"] = "1"
    os.environ["XDG_RUNTIME_DIR"] = runtime
    os.environ["KDE_AGENT_PILL_DIR"] = pills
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
        """A pill message: sent over pill.sock and read by the overlay's own reader (as the notifier does)."""
        import json

        sock = self._socket.socket(self._socket.AF_UNIX, self._socket.SOCK_DGRAM)
        try:
            sock.sendto(json.dumps(payload).encode(), self.pill_path)
        finally:
            sock.close()
        self.overlay.on_pill_readable()

    def settle_island(self) -> None:
        """Let the window appear and its first hover event arrive, reset the hover (the offscreen pointer may
        rest over the island), then let the shape and the QML animations (real time) settle."""
        self.advance(0.3)
        self.pump(0.3)
        self.overlay.island_hover(False)
        self.advance(1.0)
        self.pump(0.45)

    def island_item(self, name: str):
        from PySide6.QtCore import QObject

        window = self.overlay.surfaces.live.get(("island", self.screen.name()))
        return None if window is None else window.findChild(QObject, name)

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

    def crop(image, x: int, y: int, w: int, h: int):
        return image.copy(x, y, w, h)

    def island_picture(scene: Scene, name: str) -> object:
        """The whole canvas, and the island's strip (centre top) at 1x. QML animations run in real time: wait for them."""
        scene.pump(0.45)
        image = picture(scene, name)
        save(crop(image, 1000, 0, 1440, 620), os.path.join(outdir, name + "-top.png"))
        written.append(os.path.join(outdir, name + "-top.png"))
        return image

    # 7. the line: the current action, bold, with the accent dot (the agent works).
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "thinking", "source": "agent"})
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "step", "text": "Searching videos for nether portal", "tool": True, "source": "agent"})
        scene.settle_island()
        island_picture(scene, "01-island-line")
    finally:
        scene.close()

    # 8. the line while paused: amber, the countdown of the takeover.
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "step", "text": "Create folder folder4", "tool": True, "source": "agent"})
        scene.send_pill({"kind": "takeover", "seconds": 4, "source": "takeover"})
        scene.settle_island()
        island_picture(scene, "02-island-paused")
    finally:
        scene.close()

    # 9. hover: the steps (the last four, the newest at the bottom), play/pause and stop.
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        for text in ("Open Dolphin", "Create folder folder4", "Open the folder", "Searching videos for nether portal"):
            scene.send_pill({"kind": "step", "text": text, "tool": True, "source": "agent"})
        scene.settle_island()
        scene.overlay.island_hover(True)
        scene.advance(1.0)
        scene.pump(0.3)
        island_picture(scene, "03-island-expanded")
        from PySide6.QtCore import Qt as _Qt

        buttons = scene.compose().copy(1940, 0, 110, 44)
        save(buttons.scaled(440, 176, _Qt.AspectRatioMode.IgnoreAspectRatio, _Qt.TransformationMode.FastTransformation), os.path.join(outdir, "03-island-buttons-zoom.png"))
        written.append(os.path.join(outdir, "03-island-buttons-zoom.png"))
    finally:
        scene.close()

    # 10. an answer: short, then the cap at 35 % of the 1440 px screen (504 px) with the text scrolled inside.
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "ask", "state": "answer", "text": "What is 2+2?", "source": "agent"})
        scene.send_pill({"kind": "text", "text": "Four.", "source": "agent"})
        scene.send_pill({"kind": "status", "state": "done", "source": "agent"})
        scene.settle_island()
        island_picture(scene, "04-island-answer-short")
    finally:
        scene.close()

    scene = Scene()
    try:
        long_text = "\n".join(
            f"Line {n}: the video shows how to build the nether portal, step {n} of the guide, with the obsidian frame first."
            for n in range(1, 41)
        )
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "ask", "state": "answer", "text": "Find a guide for the nether portal", "source": "agent"})
        scene.send_pill({"kind": "text", "text": long_text, "source": "agent"})
        scene.send_pill({"kind": "status", "state": "done", "source": "agent"})
        scene.settle_island()
        island_picture(scene, "05-island-answer-cap")
        flick = scene.island_item("islandAnswer")
        if flick is not None:
            flick.setProperty("contentY", 520.0)
        scene.advance(0.3)
        island_picture(scene, "06-island-answer-cap-scrolled")
    finally:
        scene.close()

    # 11. the idle line after the answer closed (the last result's title), and the hover that shows it again.
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "ask", "state": "answer", "text": "What is 2+2?", "source": "agent"})
        scene.send_pill({"kind": "text", "text": "Four.", "source": "agent"})
        scene.send_pill({"kind": "status", "state": "done", "source": "agent"})
        scene.settle_island()
        scene.overlay.island_close()
        scene.advance(1.0)
        island_picture(scene, "07-island-idle")
        scene.overlay.island_hover(True)
        scene.advance(1.0)
        island_picture(scene, "08-island-idle-hover")
    finally:
        scene.close()

    # 12. the error: a red dot and the short error line.
    scene = Scene()
    try:
        scene.send_pill({"kind": "status", "state": "acting", "source": "agent"})
        scene.send_pill({"kind": "status", "state": "error", "text": "The model returned an error: quota exceeded", "source": "agent"})
        scene.settle_island()
        island_picture(scene, "09-island-error")
    finally:
        scene.close()

    def settle_line(scene: Scene) -> None:
        """The line without a hover, the shape settled. The fake clock moves only a little (0.2 s), so a counter
        read at a chosen time keeps its second."""
        scene.overlay.island_hover(False)
        scene.advance(0.2, step=0.05)
        scene.pump(0.45)

    def pill(scene: Scene, kind: str, **fields) -> None:
        scene.send_pill({"kind": kind, "source": "agent", **fields})

    # 13. the counter: "Step 3 · 12 s", twelve seconds into the run, after three tool steps.
    scene = Scene()
    try:
        pill(scene, "status", state="thinking")
        for text in ("Open Dolphin", "Create folder folder4", "Searching videos for nether portal"):
            scene.advance(3.0, step=0.05)
            pill(scene, "status", state="acting")
            pill(scene, "step", text=text, tool=True)
        scene.advance(3.5, step=0.05)  # 12.5 s after the run started (the steps came at 3, 6 and 9 s)
        settle_line(scene)
        island_picture(scene, "13-island-counter")
    finally:
        scene.close()

    # 14. the remark: the model's sentence before its tool call, one dim line under the headline (the line is taller).
    scene = Scene()
    try:
        pill(scene, "status", state="thinking")
        pill(scene, "remark", text="The stream failed, I try again.")
        pill(scene, "status", state="acting")
        scene.advance(4.0, step=0.05)
        pill(scene, "step", text="Reading notes.txt (a/)", tool=True)
        scene.advance(0.5, step=0.05)  # 4.5 s after the run started: "Step 1 · 4 s"
        settle_line(scene)
        island_picture(scene, "14-island-remark")
    finally:
        scene.close()

    # 15. the remark in the hover view: the remark, the last four steps (the newest at the bottom), the buttons.
    scene = Scene()
    try:
        pill(scene, "status", state="thinking")
        for text in ("Open Dolphin", "Create folder folder4", "Open the folder"):
            scene.advance(2.0, step=0.05)
            pill(scene, "status", state="acting")
            pill(scene, "step", text=text, tool=True)
        scene.advance(2.0, step=0.05)
        pill(scene, "status", state="thinking")
        pill(scene, "remark", text="Four steps should do it. I search for the guide next.")
        scene.advance(2.0, step=0.05)
        pill(scene, "status", state="acting")
        pill(scene, "step", text="Searching videos for nether portal", tool=True)
        scene.advance(0.5, step=0.05)
        scene.overlay.island_hover(True)
        scene.advance(1.0, step=0.05)
        scene.pump(0.45)
        island_picture(scene, "15-island-remark-expanded")
    finally:
        scene.close()

    # 16. a long label with the counter: the label is cut at the counter's left edge; the counter is whole.
    # Twelve tool steps and 65 s: "Step 12 · 1 m 05 s".
    scene = Scene()
    try:
        pill(scene, "status", state="thinking")
        for number in range(11):
            scene.advance(5.0, step=0.05)
            pill(scene, "status", state="acting")
            pill(scene, "step", text=f"Reading chapter {number + 1} of the guide", tool=True)
        scene.advance(10.0, step=0.05)  # the twelfth step comes at 65 s
        label = "Copying the monthly report folder to the backup disk on the NAS"[:60]  # a label is at most 60
        pill(scene, "status", state="acting")
        pill(scene, "step", text=label, tool=True)
        scene.advance(0.5, step=0.05)  # 65.5 s after the run started
        settle_line(scene)
        island_picture(scene, "16-island-counter-cut-label")
    finally:
        scene.close()

    # 17. a long remark: one line, elided at the right, under a short step.
    scene = Scene()
    try:
        pill(scene, "status", state="thinking")
        remark = "I could not find the file in the first folder, so I now look in the second folder with the old exports."
        assert len(remark) <= 140, len(remark)  # the daemon sends at most 140 characters
        pill(scene, "remark", text=remark)
        pill(scene, "status", state="acting")
        pill(scene, "step", text="Listing files in exports/", tool=True)
        scene.advance(1.0, step=0.05)
        settle_line(scene)
        island_picture(scene, "17-island-remark-elided")
    finally:
        scene.close()
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.stderr.write(__doc__)
        sys.exit(2)
    for path in render_all(sys.argv[1]):
        print(path)
