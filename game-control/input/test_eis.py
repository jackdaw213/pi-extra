"""Unit tests for eis.py. No libei, no D-Bus, no KWin: a fake backend records the events.

Run from game-control/:  python3 -m unittest discover -s input -v
"""

from __future__ import annotations

import contextlib
import io
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from typing import Any

import eis


class FakeBackend(eis.Backend):
    """Records every event. Can refuse calls to test error paths."""

    name = "fake"

    def __init__(self, *, rel: bool = True, absolute: bool = True) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.rel = rel
        self.absolute = absolute
        self.fail_press_on: int | None = None
        self.fail_release_on: set[int] = set()
        self.fail_with: BaseException | None = None  # raised by the next key() call
        self.wait_hook: Any = None
        self.sync_calls = 0

    def key(self, code: int, pressed: bool) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        if pressed and code == self.fail_press_on:
            raise eis.InputError("press refused by fake KWin")
        if not pressed and code in self.fail_release_on:
            raise eis.InputError("release refused by fake KWin")
        self.events.append(("key", code, pressed))

    def button(self, code: int, pressed: bool) -> None:
        self.events.append(("button", code, pressed))

    def move_rel(self, dx: int, dy: int) -> None:
        if not self.rel:
            raise eis.InputError("KWin offers no relative pointer device")
        self.events.append(("rel", dx, dy))

    def move_abs(self, x: float, y: float) -> None:
        if not self.absolute:
            raise eis.InputError("KWin offers no absolute pointer device")
        self.events.append(("abs", x, y))

    def scroll(self, dx: float, dy: float, discrete: bool) -> None:
        self.events.append(("scroll", dx, dy, discrete))

    def wait(self, seconds: float) -> None:
        self.events.append(("wait", seconds))
        if self.wait_hook is not None:
            self.wait_hook(seconds)

    def sync(self) -> bool:
        self.sync_calls += 1
        return True

    def devices(self) -> list[dict[str, Any]]:
        return [{"name": "fake", "capabilities": ["keyboard"], "ready": True}]

    def inputs(self) -> list[tuple[Any, ...]]:
        """Events that reached KWin (waits removed)."""
        return [event for event in self.events if event[0] != "wait"]


def keys_of(backend: FakeBackend) -> list[tuple[int, bool]]:
    return [(event[1], event[2]) for event in backend.inputs() if event[0] == "key"]


SHIFT = eis._EVDEV_KEYS["KEY_LEFTSHIFT"]
CTRL = eis._EVDEV_KEYS["KEY_LEFTCTRL"]
ALT = eis._EVDEV_KEYS["KEY_LEFTALT"]
A = eis._EVDEV_KEYS["KEY_A"]
N = eis._EVDEV_KEYS["KEY_N"]
ONE = eis._EVDEV_KEYS["KEY_1"]
EIGHT = eis._EVDEV_KEYS["KEY_8"]
EQUAL = eis._EVDEV_KEYS["KEY_EQUAL"]


class KeyNameTests(unittest.TestCase):
    def test_known_codes(self) -> None:
        expected = {
            "KEY_A": 30,
            "KEY_ENTER": 28,
            "KEY_LEFTCTRL": 29,
            "KEY_1": 2,
            "KEY_0": 11,
            "KEY_KPASTERISK": 55,
            "KEY_ESC": 1,
            "KEY_SPACE": 57,
            "KEY_LEFTMETA": 125,
        }
        for name, code in expected.items():
            self.assertEqual(eis._EVDEV_KEYS[name], code, name)

    def test_name_forms_resolve(self) -> None:
        cases = {
            "KEY_A": 30,
            "key_a": 30,
            "a": 30,
            "A": 30,
            "enter": 28,
            "return": 28,
            "ctrl": 29,
            "control": 29,
            "shift": 42,
            "alt": 56,
            "super": 125,
            "meta": 125,
            "esc": 1,
            "escape": 1,
            "f5": 63,
            "space": 57,
            "backspace": 14,
            "-": 12,
            "=": 13,
            "1": 2,
            "KEY_F12": 88,
        }
        for spec, code in cases.items():
            self.assertEqual(eis.key_code(spec), code, spec)

    def test_integer_codes(self) -> None:
        self.assertEqual(eis.key_code(30), 30)
        self.assertEqual(eis.key_code(767), 767)

    def test_bad_keys_are_refused(self) -> None:
        for bad in (0, 768, -1, True, 30.0, None, [30], "", "   ", "KEY_NOPE", "é"):
            with self.subTest(bad=bad), self.assertRaises(eis.CommandError):
                eis.key_code(bad)

    def test_shifted_symbol_names_the_fix(self) -> None:
        with self.assertRaisesRegex(eis.CommandError, "needs shift"):
            eis.key_code("!")

    def test_every_table_name_round_trips(self) -> None:
        for name, code in eis._EVDEV_KEYS.items():
            self.assertEqual(eis.key_code(name), code, name)
            self.assertEqual(eis.key_name(code), name)

    def test_unknown_code_has_numeric_name(self) -> None:
        self.assertEqual(eis.key_name(300), "code:300")


class TextTests(unittest.TestCase):
    def test_calculator_sample(self) -> None:
        self.assertEqual(
            eis.text_keys("123*45="),
            [(2, False), (3, False), (4, False), (EIGHT, True), (5, False), (6, False), (EQUAL, False)],
        )

    def test_shift_pairs_on_us_layout(self) -> None:
        cases = {
            "a": (30, False),
            "A": (30, True),
            "!": (2, True),
            "@": (3, True),
            "~": (41, True),
            "`": (41, False),
            "_": (12, True),
            "+": (13, True),
            "{": (26, True),
            "}": (27, True),
            "|": (43, True),
            "\\": (43, False),
            ":": (39, True),
            '"': (40, True),
            "<": (51, True),
            ">": (52, True),
            "?": (53, True),
            ")": (11, True),
            "(": (10, True),
            "0": (11, False),
            "\n": (28, False),
            "\t": (15, False),
            " ": (57, False),
        }
        for char, expected in cases.items():
            with self.subTest(char=char):
                self.assertEqual(eis.text_keys(char), [expected])

    def test_printable_ascii_is_typeable(self) -> None:
        printable = "".join(chr(value) for value in range(32, 127))
        self.assertEqual(len(eis.text_keys(printable)), len(printable))

    def test_refusal_lists_every_bad_character_once(self) -> None:
        with self.assertRaises(eis.CommandError) as ctx:
            eis.text_keys("é€é\x0b")
        message = str(ctx.exception)
        self.assertIn("'é'", message)
        self.assertIn("'€'", message)
        self.assertIn("'\\x0b'", message)
        self.assertEqual(message.count("'é'"), 1)

    def test_key_list_rules(self) -> None:
        self.assertEqual(eis.key_list(["ctrl", "shift", "n"]), [CTRL, SHIFT, N])
        for bad in ([], ["a", "a"], [str(i) for i in range(9)], "ctrl+n"):
            with self.subTest(bad=bad), self.assertRaises(eis.CommandError):
                eis.key_list(bad)


class ValidationTests(unittest.TestCase):
    """Every bad command is refused, and no event reaches the backend."""

    BAD: tuple[dict[str, Any], ...] = (
        {},
        {"op": "nope"},
        {"op": 5},
        {"op": "key"},
        {"op": "key", "code": True},
        {"op": "key", "code": 30, "action": "hit"},
        {"op": "chord", "keys": []},
        {"op": "chord", "keys": "ctrl+n"},
        {"op": "chord", "keys": ["a", "a"]},
        {"op": "hold", "keys": ["a"], "ms": 30001},
        {"op": "hold", "keys": ["a"], "ms": -1},
        {"op": "hold", "keys": ["a"], "ms": "100"},
        {"op": "hold", "keys": ["a"], "ms": 1.5},
        {"op": "hold", "keys": ["a"]},
        {"op": "type"},
        {"op": "type", "text": 5},
        {"op": "type", "text": "é"},
        {"op": "type", "text": "a" * (eis.MAX_TYPE_CHARS + 1)},
        {"op": "move_rel", "dx": 1.5, "dy": 0},
        {"op": "move_rel", "dx": True, "dy": 0},
        {"op": "move_rel", "dx": 20000, "dy": 0},
        {"op": "move_rel", "dx": 1},
        {"op": "move_abs", "x": "a", "y": 1},
        {"op": "move_abs", "x": float("nan"), "y": 1},
        {"op": "move_abs", "x": 1, "y": float("inf")},
        {"op": "button", "button": "x"},
        {"op": "button", "button": "left", "action": "hold"},
        {"op": "scroll", "dx": "x"},
        {"op": "scroll", "discrete": "yes"},
        {"op": "scroll", "discrete": True, "dx": 1.5},
        {"op": "scroll", "dy": 10**9},
    )

    def test_bad_commands_send_nothing(self) -> None:
        for command in self.BAD:
            with self.subTest(command=command):
                backend = FakeBackend()
                reply = eis.Controller(backend).handle(command)
                self.assertFalse(reply["ok"], reply)
                self.assertIn("error", reply)
                self.assertEqual(backend.events, [])

    def test_non_object_and_bad_json(self) -> None:
        backend = FakeBackend()
        controller = eis.Controller(backend)
        self.assertFalse(controller.handle("ping")["ok"])
        self.assertFalse(controller.handle([])["ok"])
        self.assertFalse(controller.handle_line(b"{bad")["ok"])
        self.assertEqual(backend.events, [])

    def test_ping_and_shape_of_replies(self) -> None:
        controller = eis.Controller(FakeBackend())
        reply = controller.handle({"op": "ping"})
        self.assertTrue(reply["ok"])
        self.assertTrue(reply["pong"])


class ControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.controller = eis.Controller(self.backend)

    def run_op(self, **command: Any) -> dict[str, Any]:
        return self.controller.handle(command)

    def test_tap_is_press_then_release(self) -> None:
        self.assertTrue(self.run_op(op="key", code="a", action="tap")["ok"])
        self.assertEqual(keys_of(self.backend), [(A, True), (A, False)])
        self.assertEqual(self.controller.held(), {"keys": [], "buttons": []})

    def test_press_then_release_bookkeeping(self) -> None:
        self.assertTrue(self.run_op(op="key", code="shift", action="press")["ok"])
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTSHIFT"])
        again = self.run_op(op="key", code="shift", action="press")
        self.assertFalse(again["ok"])
        self.assertIn("already held", again["error"])
        released = self.run_op(op="key", code="shift", action="release")
        self.assertTrue(released["was_held"])
        self.assertEqual(self.controller.held()["keys"], [])
        noop = self.run_op(op="key", code="shift", action="release")
        self.assertFalse(noop["was_held"])
        self.assertEqual(keys_of(self.backend), [(SHIFT, True), (SHIFT, False)])

    def test_chord_presses_in_order_and_releases_in_reverse(self) -> None:
        reply = self.run_op(op="chord", keys=["ctrl", "shift", "n"])
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(
            keys_of(self.backend),
            [(CTRL, True), (SHIFT, True), (N, True), (N, False), (SHIFT, False), (CTRL, False)],
        )

    def test_chord_is_refused_when_a_key_is_held(self) -> None:
        self.run_op(op="key", code="ctrl", action="press")
        reply = self.run_op(op="chord", keys=["ctrl", "n"])
        self.assertFalse(reply["ok"])
        self.assertIn("KEY_LEFTCTRL already held", reply["error"])
        self.assertEqual(keys_of(self.backend), [(CTRL, True)])

    def test_hold_waits_then_releases(self) -> None:
        reply = self.run_op(op="hold", keys=["shift"], ms=250)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(keys_of(self.backend), [(SHIFT, True), (SHIFT, False)])
        waits = [event[1] for event in self.backend.events if event[0] == "wait"]
        self.assertIn(0.25, waits)
        self.assertEqual(self.controller.held()["keys"], [])

    def test_hold_releases_when_second_press_fails(self) -> None:
        self.backend.fail_press_on = N
        reply = self.run_op(op="hold", keys=["ctrl", "n"], ms=100)
        self.assertFalse(reply["ok"])
        self.assertEqual(keys_of(self.backend), [(CTRL, True), (CTRL, False)])
        self.assertEqual(self.controller.held()["keys"], [])

    def test_hold_releases_when_shutdown_arrives_during_wait(self) -> None:
        def stop(seconds: float) -> None:
            if seconds >= 1.0:  # the hold's own wait, not the 10 ms gap between presses
                raise eis.Shutdown("SIGTERM")

        self.backend.wait_hook = stop
        with self.assertRaises(eis.Shutdown):
            self.controller.handle({"op": "hold", "keys": ["ctrl", "shift"], "ms": 5000})
        self.assertEqual(
            keys_of(self.backend),
            [(CTRL, True), (SHIFT, True), (SHIFT, False), (CTRL, False)],
        )
        self.assertEqual(self.controller.held()["keys"], [])

    def test_failed_release_stays_tracked_for_retry(self) -> None:
        self.run_op(op="key", code="shift", action="press")
        self.backend.fail_release_on.add(SHIFT)
        reply = self.run_op(op="key", code="shift", action="release")
        self.assertFalse(reply["ok"])
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTSHIFT"])
        self.backend.fail_release_on.clear()
        self.assertEqual(self.run_op(op="release_all")["released"], ["KEY_LEFTSHIFT"])
        self.assertEqual(self.controller.held()["keys"], [])

    def test_type_sends_shift_around_shifted_characters(self) -> None:
        reply = self.run_op(op="type", text="A1")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["typed"], 2)
        self.assertEqual(
            keys_of(self.backend),
            [(SHIFT, True), (A, True), (A, False), (SHIFT, False), (ONE, True), (ONE, False)],
        )

    def test_type_calculator_sample(self) -> None:
        self.run_op(op="type", text="123*45=")
        pressed = [code for code, down in keys_of(self.backend) if down]
        self.assertEqual(pressed, [2, 3, 4, SHIFT, EIGHT, 5, 6, EQUAL])
        self.assertEqual(self.controller.held(), {"keys": [], "buttons": []})

    def test_type_is_refused_while_shift_is_held(self) -> None:
        self.run_op(op="key", code="shift", action="press")
        reply = self.run_op(op="type", text="A")
        self.assertFalse(reply["ok"])
        self.assertEqual(keys_of(self.backend), [(SHIFT, True)])

    def test_type_refusal_sends_nothing_for_any_char(self) -> None:
        reply = self.run_op(op="type", text="ok é")
        self.assertFalse(reply["ok"])
        self.assertIn("'é'", reply["error"])
        self.assertEqual(self.backend.events, [])

    def test_release_all_is_reverse_order_keys_then_buttons(self) -> None:
        self.run_op(op="key", code="ctrl", action="press")
        self.run_op(op="key", code="shift", action="press")
        self.run_op(op="button", button="left", action="press")
        reply = self.run_op(op="release_all")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["released"], ["KEY_LEFTSHIFT", "KEY_LEFTCTRL", "left button"])
        self.assertEqual(
            self.backend.inputs()[-3:],
            [("key", SHIFT, False), ("key", CTRL, False), ("button", 0x110, False)],
        )
        self.assertEqual(self.controller.held(), {"keys": [], "buttons": []})
        self.assertGreaterEqual(self.backend.sync_calls, 1)

    def test_release_all_with_nothing_held_sends_nothing(self) -> None:
        reply = self.run_op(op="release_all")
        self.assertEqual(reply, {"released": [], "failed": [], "ok": True})
        self.assertEqual(self.backend.events, [])
        self.assertEqual(self.backend.sync_calls, 0)

    def test_release_all_reports_failures_and_keeps_them(self) -> None:
        self.run_op(op="key", code="ctrl", action="press")
        self.run_op(op="key", code="shift", action="press")
        self.backend.fail_release_on.add(CTRL)
        reply = self.run_op(op="release_all")
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["released"], ["KEY_LEFTSHIFT"])
        self.assertEqual(len(reply["failed"]), 1)
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTCTRL"])

    def test_release_held_on_disconnect(self) -> None:
        self.run_op(op="key", code="shift", action="press")
        self.controller.release_held("client disconnected")
        self.assertEqual(keys_of(self.backend), [(SHIFT, True), (SHIFT, False)])
        self.assertEqual(self.controller.held()["keys"], [])

    def test_shutdown_releases_and_requests_stop(self) -> None:
        self.run_op(op="key", code="alt", action="press")
        reply = self.run_op(op="shutdown")
        self.assertTrue(reply["ok"])
        self.assertTrue(self.controller.stop_requested)
        self.assertEqual(keys_of(self.backend), [(ALT, True), (ALT, False)])

    def test_move_rel_sends_one_relative_event(self) -> None:
        reply = self.run_op(op="move_rel", dx=20, dy=-5)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.backend.inputs(), [("rel", 20, -5)])

    def test_move_rel_zero_sends_nothing(self) -> None:
        self.assertTrue(self.run_op(op="move_rel", dx=0, dy=0)["ok"])
        self.assertEqual(self.backend.inputs(), [])

    def test_move_rel_needs_a_relative_device(self) -> None:
        backend = FakeBackend(rel=False)
        reply = eis.Controller(backend).handle({"op": "move_rel", "dx": 1, "dy": 0})
        self.assertFalse(reply["ok"])
        self.assertIn("relative pointer", reply["error"])

    def test_move_abs_steps_off_the_target_first(self) -> None:
        self.run_op(op="move_abs", x=100, y=50)
        self.assertEqual(self.backend.inputs(), [("abs", 99.0, 50.0), ("abs", 100.0, 50.0)])

    def test_move_abs_at_zero_steps_positive(self) -> None:
        self.run_op(op="move_abs", x=0, y=0)
        self.assertEqual(self.backend.inputs(), [("abs", 1.0, 0.0), ("abs", 0.0, 0.0)])

    def test_move_abs_while_button_held_goes_straight(self) -> None:
        self.run_op(op="button", button="left", action="press")
        self.backend.events.clear()
        self.run_op(op="move_abs", x=100, y=50)
        self.assertEqual(self.backend.inputs(), [("abs", 100.0, 50.0)])

    def test_move_abs_needs_an_absolute_device(self) -> None:
        backend = FakeBackend(absolute=False)
        reply = eis.Controller(backend).handle({"op": "move_abs", "x": 1, "y": 1})
        self.assertFalse(reply["ok"])
        self.assertIn("absolute pointer", reply["error"])
        self.assertEqual(backend.events, [])

    def test_button_click_press_wait_release(self) -> None:
        reply = self.run_op(op="button", button="right")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.backend.inputs(), [("button", 0x111, True), ("button", 0x111, False)])
        self.assertEqual(self.controller.held()["buttons"], [])

    def test_button_press_then_click_is_refused(self) -> None:
        self.run_op(op="button", button="left", action="press")
        reply = self.run_op(op="button", button="left")
        self.assertFalse(reply["ok"])
        self.assertIn("already held", reply["error"])

    def test_button_release_when_not_held_is_a_noop(self) -> None:
        reply = self.run_op(op="button", button="middle", action="release")
        self.assertEqual(reply["was_held"], False)
        self.assertEqual(self.backend.inputs(), [])

    def test_scroll_smooth_and_discrete(self) -> None:
        self.run_op(op="scroll", dy=-120)
        self.run_op(op="scroll", dy=2, discrete=True)
        self.assertEqual(
            self.backend.inputs(),
            [("scroll", 0.0, -120.0, False), ("scroll", 0, 2, True)],
        )

    def test_zero_scroll_sends_nothing(self) -> None:
        self.assertTrue(self.run_op(op="scroll")["ok"])
        self.assertEqual(self.backend.inputs(), [])

    def test_status_reports_devices_and_held(self) -> None:
        self.run_op(op="key", code="ctrl", action="press")
        status = self.run_op(op="status")
        self.assertTrue(status["ok"])
        self.assertEqual(status["backend"], "fake")
        self.assertEqual(status["held"], {"keys": ["KEY_LEFTCTRL"], "buttons": []})
        self.assertEqual(status["devices"][0]["name"], "fake")

    def test_lost_connection_is_fatal_and_forgets_held_state(self) -> None:
        self.run_op(op="key", code="ctrl", action="press")
        self.backend.fail_with = eis.EISLost("KWin closed the EIS connection")
        reply = self.run_op(op="key", code="shift", action="press")
        self.assertFalse(reply["ok"])
        self.assertTrue(reply["fatal"])
        self.assertTrue(self.controller.fatal)
        self.assertEqual(self.controller.held(), {"keys": [], "buttons": []})

    def test_unexpected_backend_error_is_reported_not_raised(self) -> None:
        self.backend.fail_with = ZeroDivisionError("boom")
        reply = self.run_op(op="key", code="a", action="press")
        self.assertFalse(reply["ok"])
        self.assertIn("internal error", reply["error"])


class ServerTests(unittest.TestCase):
    def test_client_disconnect_releases_held_keys(self) -> None:
        backend = FakeBackend()
        controller = eis.Controller(backend)
        server = eis.Server(controller, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        client_side, server_side = socket.socketpair()
        worker = threading.Thread(target=server.serve_connection, args=(server_side,))
        worker.start()
        client_side.sendall(b'{"op":"key","code":"shift","action":"press"}\n')
        reply = client_side.recv(4096)
        self.assertIn(b'"ok":true', reply)
        client_side.close()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(keys_of(backend), [(SHIFT, True), (SHIFT, False)])
        self.assertEqual(controller.held()["keys"], [])
        server._listener.close()

    def test_protocol_over_a_real_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "input.sock")
            listener = eis.bind_listener(path)
            backend = FakeBackend()
            controller = eis.Controller(backend)
            server = eis.Server(controller, listener, idle_exit_s=0)
            runner = threading.Thread(target=server.run)
            runner.start()
            try:
                replies = []
                for command in (
                    b'{"op":"ping"}\n',
                    b'{"op":"key","code":"ctrl","action":"press"}\n',
                    b'{"op":"status"}\n',
                    b'{"op":"shutdown"}\n',
                ):
                    replies.append(self._roundtrip(path, command))
                self.assertTrue(replies[0]["pong"])
                self.assertEqual(replies[2]["held"]["keys"], [])  # the earlier client released on disconnect
                self.assertEqual(replies[3], {"ok": True, "stopping": True})
            finally:
                runner.join(timeout=5)
                listener.close()
            self.assertFalse(runner.is_alive())

    def test_idle_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            listener = eis.bind_listener(os.path.join(tmp, "s.sock"))
            server = eis.Server(eis.Controller(FakeBackend()), listener, idle_exit_s=0.2)
            server.run()
            listener.close()

    def test_one_command_per_line_many_per_connection(self) -> None:
        backend = FakeBackend()
        server = eis.Server(eis.Controller(backend), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        client_side, server_side = socket.socketpair()
        worker = threading.Thread(target=server.serve_connection, args=(server_side,))
        worker.start()
        client_side.sendall(b'{"op":"ping"}\n{"op":"move_rel","dx":3,"dy":4}\n')
        buf = b""
        while buf.count(b"\n") < 2:
            buf += client_side.recv(4096)
        client_side.close()
        worker.join(timeout=5)
        self.assertEqual(buf.count(b"\n"), 2)
        self.assertEqual(backend.inputs(), [("rel", 3, 4)])
        server._listener.close()

    @staticmethod
    def _roundtrip(path: str, payload: bytes) -> dict[str, Any]:
        import json

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(path)
            sock.sendall(payload)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        return json.loads(buf.split(b"\n", 1)[0])


class DaemonFilesTests(unittest.TestCase):
    def test_socket_dir_and_socket_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "game")
            eis.ensure_private_dir(sub)
            self.assertEqual(stat.S_IMODE(os.stat(sub).st_mode), 0o700)
            listener = eis.bind_listener(os.path.join(sub, "input.sock"))
            try:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(sub, "input.sock")).st_mode), 0o600)
            finally:
                listener.close()

    def test_wrong_mode_dir_is_refused_outside_the_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            with self.assertRaises(eis.InputError):
                eis.ensure_private_dir(tmp)

    def test_regular_file_is_not_replaced_by_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "input.sock")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("keep me")
            with self.assertRaises(eis.InputError):
                eis.bind_listener(path)
            self.assertTrue(os.path.exists(path))

    def test_second_daemon_is_refused_by_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, eis.LOCK_NAME)
            first = eis.acquire_lock(lock)
            try:
                with self.assertRaisesRegex(eis.InputError, "another EIS input daemon"):
                    eis.acquire_lock(lock)
            finally:
                os.close(first)

    def test_client_without_daemon_does_not_start_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(eis.InputError):
                eis.connect_or_start(os.path.join(tmp, "absent.sock"), start=False)

    def test_cli_rejects_bad_json_without_contacting_a_daemon(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = eis.main(["client", "{not json"])
        self.assertEqual(status, 2)
        self.assertIn('"ok": false', out.getvalue())


class KeyCodeTableTests(unittest.TestCase):
    def test_table_matches_kernel_header_values(self) -> None:
        # Spot checks against /usr/include/linux/input-event-codes.h.
        self.assertEqual(eis._EVDEV_KEYS["KEY_GRAVE"], 41)
        self.assertEqual(eis._EVDEV_KEYS["KEY_APOSTROPHE"], 40)
        self.assertEqual(eis._EVDEV_KEYS["KEY_BACKSLASH"], 43)
        self.assertEqual(eis._EVDEV_KEYS["KEY_SLASH"], 53)
        self.assertEqual(eis._EVDEV_KEYS["KEY_RIGHTALT"], 100)
        self.assertEqual(eis._EVDEV_KEYS["KEY_RIGHTCTRL"], 97)

    def test_character_map_codes_match_names(self) -> None:
        self.assertEqual(eis._CHAR_KEYS["q"][0], eis._EVDEV_KEYS["KEY_Q"])
        self.assertEqual(eis._CHAR_KEYS["z"][0], eis._EVDEV_KEYS["KEY_Z"])
        self.assertEqual(eis._CHAR_KEYS["`"][0], eis._EVDEV_KEYS["KEY_GRAVE"])
        self.assertEqual(eis._CHAR_KEYS["/"][0], eis._EVDEV_KEYS["KEY_SLASH"])
        self.assertEqual(eis._CHAR_KEYS["="][0], eis._EVDEV_KEYS["KEY_EQUAL"])


class JournalMarkTests(unittest.TestCase):
    """Every injection is recorded as a takeover span (input/takeover.py), and nothing else is."""

    def setUp(self) -> None:
        self.spans: list[tuple[float, float]] = []
        self.backend = FakeBackend()
        self.controller = eis.Controller(self.backend, mark=lambda b, e: self.spans.append((b, e)))

    def test_injecting_ops_are_recorded_as_spans(self) -> None:
        self.controller.handle({"op": "key", "code": 30, "action": "tap"})
        self.controller.handle({"op": "type", "text": "ab"})
        self.controller.handle({"op": "move_rel", "dx": 1, "dy": 0})
        self.assertEqual(len(self.spans), 3)
        for begin, end in self.spans:
            self.assertLessEqual(begin, end)

    def test_queries_are_not_recorded(self) -> None:
        for op in ("ping", "status"):
            self.controller.handle({"op": op})
        self.assertEqual(self.spans, [])

    def test_a_refused_injection_is_still_recorded(self) -> None:
        # A refused op sent no key, but recording it costs nothing and keeps the rule simple.
        self.controller.handle({"op": "key", "code": "not-a-key"})
        self.assertEqual(len(self.spans), 1)

    def test_a_hold_span_covers_the_hold(self) -> None:
        self.backend.wait_hook = lambda seconds: time.sleep(seconds)  # the fake does not really wait
        self.controller.handle({"op": "hold", "keys": ["shift"], "ms": 120})
        (begin, end), = self.spans
        self.assertGreaterEqual(end - begin, 0.1)

    def test_a_failing_mark_never_stops_input(self) -> None:
        def broken(_b: float, _e: float) -> None:
            raise OSError("disk full")

        controller = eis.Controller(FakeBackend(), mark=broken)
        reply = controller.handle({"op": "key", "code": 30, "action": "tap"})
        self.assertTrue(reply["ok"])

    def test_ydotool_datagrams_are_one_span_per_batch(self) -> None:
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            receiver = eis.YdotoolReceiver(server)
            for etype, code, value in [(eis.EV_KEY, 30, 1), (eis.EV_SYN, eis.SYN_REPORT, 0), (eis.EV_KEY, 30, 0)]:
                client.send(eis.YDOTOOL_EVENT.pack(0, 0, etype, code, value))
            self.assertEqual(receiver.drain(self.controller), 3)
            self.assertEqual(len(self.spans), 1)
            self.assertEqual(self.backend.events, [("key", 30, True), ("key", 30, False)])
            self.assertEqual(receiver.drain(self.controller), 0)
            self.assertEqual(len(self.spans), 1, "an empty drain records nothing")
        finally:
            client.close()
            server.close()

    def test_the_stale_key_watchdog_release_is_recorded(self) -> None:
        self.controller.ydotool_event(eis.EV_KEY, 30, 1)  # a ydotool client presses a key
        self.spans.clear()
        self.controller.release_stale_ydotool(now=time.monotonic() + eis.DGRAM_HOLD_TIMEOUT_S + 1)
        self.assertEqual(len(self.spans), 1)
        self.assertEqual(self.backend.events[-1], ("key", 30, False))

    def test_the_daemon_writes_eis_spans_to_the_journal(self) -> None:
        written: list[tuple[float, float, str]] = []
        original = eis.append_span
        eis.append_span = lambda b, e, source, journal=None: written.append((b, e, source))
        try:
            eis._journal_mark(1.0, 2.0)
        finally:
            eis.append_span = original
        self.assertEqual(written, [(1.0, 2.0, "eis")])


if __name__ == "__main__":
    unittest.main()
