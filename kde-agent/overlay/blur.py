"""KDE Plasma's blur behind a window: KWindowEffects::enableBlurBehind, from Python through ctypes.

libKF6WindowSystem is installed with Plasma, so no package is needed. The call takes a QWindow*, a
bool and a QRegion* (the blur region, in window coordinates): the overlay gets both pointers from
shiboken6 and passes a region with the surface's rounded outline. The same look as the Plasma panel.

KWin only: the check needs a Wayland or X11 session on KDE (XDG_CURRENT_DESKTOP names KDE). When the
library or its symbol is missing, or the session is not KWin, the check fails once, logs why, and
the surfaces use their solid fill instead (a less transparent one, see Island.qml).

The library and the session are injected, so the tests use a fake library and never call KWin.
"""

from __future__ import annotations

import ctypes
from typing import Callable, Optional

LIB_PATH = "/usr/lib/libKF6WindowSystem.so.6"
SYMBOL = "_ZN14KWindowEffects16enableBlurBehindEP7QWindowbRK7QRegion"
KDE_DESKTOP_ENV = "XDG_CURRENT_DESKTOP"


def kde_session_env(env: dict) -> bool:
    """True when the desktop named in the environment is KDE (Plasma)."""
    return "KDE" in env.get(KDE_DESKTOP_ENV, "").split(":")


class BlurBehind:
    """One blur function for every window of the overlay. `available` is known after check()."""

    def __init__(
        self,
        log: Callable[[str], None],
        session_ok: Callable[[], bool],
        load: Optional[Callable[[str], object]] = None,
        library: str = LIB_PATH,
        symbol: str = SYMBOL,
    ) -> None:
        self.log = log
        self.session_ok = session_ok
        self.load = load or ctypes.CDLL
        self.library = library
        self.symbol = symbol
        self.available = False
        self.checked = False
        self._function = None
        self._logged = False

    def check(self) -> bool:
        """Find the function and check the session, once. Logs once when blur is off."""
        if self.checked:
            return self.available
        self.checked = True
        try:
            lib = self.load(self.library)
        except OSError as err:
            return self._off(f"{self.library} did not load ({err})")
        try:
            function = getattr(lib, self.symbol)
        except AttributeError:
            return self._off(f"no {self.symbol} in {self.library}")
        if not self.session_ok():
            return self._off("the session is not KDE on Wayland or X11 (KWin does the blur)")
        function.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p]
        function.restype = None
        self._function = function
        self.available = True
        return True

    def apply(self, window: int, region: int) -> bool:
        """Blur behind `window` inside `region` (C++ pointers). False when blur is off."""
        if not self.available or self._function is None:
            return False
        self._function(window, True, region)
        return True

    def _off(self, reason: str) -> bool:
        if not self._logged:
            self.log(f"blur behind is off: {reason}; the island uses a solid fill")
            self._logged = True
        self.available = False
        return False
