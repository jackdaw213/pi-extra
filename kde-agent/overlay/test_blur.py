"""The blur helper (blur.py) with a fake library. No KWin, no Qt: the real call is never made here."""

import ctypes
import unittest

from blur import LIB_PATH, SYMBOL, BlurBehind, kde_session_env


class FakeFunction:
    def __init__(self):
        self.calls = []

    def __call__(self, window, enable, region):
        self.calls.append((window, enable, region))


class FakeLibrary:
    """A stand-in for ctypes.CDLL: attribute access gives the symbol, or fails like CDLL does."""

    def __init__(self, symbols=None):
        self.symbols = symbols if symbols is not None else {SYMBOL: FakeFunction()}

    def __getattr__(self, name):
        if name in self.symbols:
            return self.symbols[name]
        raise AttributeError(name)


class BlurBehindTests(unittest.TestCase):
    def setUp(self):
        self.logged = []
        self.library = FakeLibrary()

    def blur(self, library=None, session=True, load=None):
        return BlurBehind(
            log=self.logged.append,
            session_ok=lambda: session,
            load=load or (lambda path: library or self.library),
        )

    def test_the_default_library_and_symbol_are_the_plasma_ones(self):
        self.assertEqual(LIB_PATH, "/usr/lib/libKF6WindowSystem.so.6")
        self.assertEqual(SYMBOL, "_ZN14KWindowEffects16enableBlurBehindEP7QWindowbRK7QRegion")

    def test_check_finds_the_function_in_a_kde_session(self):
        blur = self.blur()
        self.assertTrue(blur.check())
        self.assertTrue(blur.available)
        self.assertEqual(self.logged, [])

    def test_apply_calls_the_function_with_the_window_true_and_the_region(self):
        blur = self.blur()
        blur.check()
        self.assertTrue(blur.apply(0x1000, 0x2000))
        self.assertEqual(self.library.symbols[SYMBOL].calls, [(0x1000, True, 0x2000)])

    def test_apply_does_nothing_when_blur_is_off(self):
        blur = self.blur(session=False)
        blur.check()
        self.assertFalse(blur.apply(0x1000, 0x2000))
        self.assertEqual(self.library.symbols[SYMBOL].calls, [])

    def test_a_missing_library_is_logged_once_and_blur_is_off(self):
        def missing(path):
            raise OSError("cannot open shared object file")

        blur = self.blur(load=missing)
        self.assertFalse(blur.check())
        self.assertFalse(blur.check())
        self.assertFalse(blur.apply(1, 2))
        self.assertEqual(len(self.logged), 1)
        self.assertIn("did not load", self.logged[0])

    def test_a_missing_symbol_is_logged_once_and_blur_is_off(self):
        blur = self.blur(library=FakeLibrary(symbols={}))
        self.assertFalse(blur.check())
        self.assertEqual(len(self.logged), 1)
        self.assertIn("no _ZN14", self.logged[0])

    def test_a_session_that_is_not_kde_is_not_used(self):
        blur = self.blur(session=False)
        self.assertFalse(blur.check())
        self.assertIn("not KDE", self.logged[0])

    def test_check_runs_once(self):
        loads = []

        def counting(path):
            loads.append(path)
            return self.library

        blur = self.blur(load=counting)
        blur.check()
        blur.check()
        self.assertEqual(len(loads), 1)

    def test_the_argument_types_are_a_window_a_bool_and_a_region_pointer(self):
        seen = {}

        class Recording:
            def __getattr__(self, name):
                return self

            def __setattr__(self, name, value):
                seen[name] = value

            def __call__(self, *args):
                seen["called"] = args

        library = FakeLibrary(symbols={SYMBOL: Recording()})
        blur = self.blur(library=library)
        blur.check()
        self.assertEqual(seen["argtypes"], [ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p])


class SessionEnvTests(unittest.TestCase):
    def test_a_kde_desktop_is_a_kde_session(self):
        self.assertTrue(kde_session_env({"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertTrue(kde_session_env({"XDG_CURRENT_DESKTOP": "GNOME:KDE"}))

    def test_other_desktops_and_no_desktop_are_not(self):
        self.assertFalse(kde_session_env({"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.assertFalse(kde_session_env({}))
        self.assertFalse(kde_session_env({"XDG_CURRENT_DESKTOP": "KDE-LIKE"}))


if __name__ == "__main__":
    unittest.main()
