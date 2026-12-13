"""The capture handshake: the overlay steps aside while a server takes a screenshot.

The protocol is upstream's (src/indicator.rs, `hold_for_capture`). A server holds a shared flock
on the capture lock for the length of each capture. The overlay draws nothing while any server
holds it. A `begin` datagram is answered with b"shown" (something was on screen, so the server
waits for the compositor to drop it) or b"empty". The kernel drops a dead server's lock, so a
crash cannot freeze the overlay.
"""

from __future__ import annotations

import fcntl
import os
from typing import Optional

from protocol import CAPTURE_REPLY_EMPTY, CAPTURE_REPLY_SHOWN

# Time for the compositor to drop overlay surfaces before a capture (upstream HIDE_SETTLE).
HIDE_SETTLE = 0.12


def lock_held(fd: int) -> bool:
    """Whether some server holds the capture lock. Probing takes it exclusively for an instant.

    A failed probe counts as held: an unknown state must not authorise drawing into a capture.
    """
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    fcntl.flock(fd, fcntl.LOCK_UN)
    return False


class CaptureGate:
    """Tracks the capture state of the overlay: whether it is suspended, and the reply to `begin`."""

    def __init__(self, lock_path: Optional[str] = None, fd: Optional[int] = None) -> None:
        if fd is None:
            if lock_path is None:
                raise ValueError("a lock path or a file descriptor is needed")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        self.fd = fd
        self.suspended = False
        self.removed_at: Optional[float] = None

    def held(self) -> bool:
        return lock_held(self.fd)

    def on_screen(self, had_surfaces: bool, now: float) -> bool:
        """Whether a capture taken now could contain the overlay (upstream `on_screen`)."""
        return had_surfaces or (self.removed_at is not None and now - self.removed_at < HIDE_SETTLE)

    def begin(self, had_surfaces: bool, now: float) -> bytes:
        """A server began a capture: suspend, and say whether it must wait for the compositor."""
        reply = CAPTURE_REPLY_SHOWN if self.on_screen(had_surfaces, now) else CAPTURE_REPLY_EMPTY
        self.suspended = True
        return reply

    def note_removed(self, now: float) -> None:
        """Surfaces were removed at `now`: a capture that starts within HIDE_SETTLE still waits."""
        self.removed_at = now

    def resume_if_free(self) -> bool:
        """Leave the suspended state when no capture holds the lock. Returns the new state."""
        if self.suspended and not self.held():
            self.suspended = False
        return self.suspended

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass
