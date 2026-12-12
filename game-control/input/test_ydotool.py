"""Tests for the ydotool-compatible route: bin/ydotool (client) and eis.py (daemon side).

No libei, no D-Bus, no KWin. The shim sends to a real SOCK_DGRAM socket in a temp
dir; the daemon side uses the fake backend from test_eis.py.

Run from game-control/:  python3 -m unittest discover -s input -v
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import socket
import stat
import tempfile
import threading
import unittest
from typing import Any

import eis
from test_eis import FakeBackend

SHIM_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "ydotool")


def _load_shim() -> Any:
    loader = importlib.machinery.SourceFileLoader("ydotool_shim", SHIM_PATH)
    spec = importlib.util.spec_from_loader("ydotool_shim", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


shim = _load_shim()

EV_KEY, EV_REL, EV_SYN = eis.EV_KEY, eis.EV_REL, eis.EV_SYN
SYN = (EV_SYN, 0, 0)
SHIFT = eis._EVDEV_KEYS["KEY_LEFTSHIFT"]


class Receiver:
    """A bound datagram socket that collects what the shim sends. Context manager."""

    def __init__(self, tmp: str) -> None:
        self.path = os.path.join(tmp, ".ydotool_socket")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(self.path)
        self.sock.setblocking(False)

    def events(self) -> list[tuple[int, int, int]]:
        out: list[tuple[int, int, int]] = []
        while True:
            try:
                data = self.sock.recv(256)
            except BlockingIOError:
                return out
            parsed = eis.parse_input_event(data)
            out.append(parsed if parsed is not None else ("bad", len(data), 0))

    def close(self) -> None:
        self.sock.close()


def run_shim(argv: list[str], *, stdin: bytes | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Run one command against a fresh receiver. Returns status, events, stdout, stderr."""
    with tempfile.TemporaryDirectory() as tmp:
        receiver = Receiver(tmp)
        stdin_fd = 0
        write_fd = None
        if stdin is not None:
            read_fd, write_fd = os.pipe()
            os.write(write_fd, stdin)
            os.close(write_fd)
            stdin_fd = read_fd
        out, err = io.StringIO(), io.StringIO()
        try:
            status = shim.main(
                argv,
                env={"YDOTOOL_SOCKET": receiver.path, **(env or {})},
                stdin_fd=stdin_fd,
                stdout=out,
                stderr=err,
                sleep=lambda _s: None,
            )
            events = receiver.events()
        finally:
            receiver.close()
            if stdin is not None:
                os.close(stdin_fd)
        return {"status": status, "events": events, "out": out.getvalue(), "err": err.getvalue()}


def keys(events: list[tuple[int, int, int]]) -> list[tuple[int, int]]:
    """(code, value) of the EV_KEY events, SYN frames removed."""
    return [(code, value) for etype, code, value in events if etype == EV_KEY]


class ShimKeyTests(unittest.TestCase):
    def test_press_and_release_pairs_with_syn_frames(self) -> None:
        result = run_shim(["key", "-d", "0", "29:1", "30:1", "30:0", "29:0"])
        self.assertEqual(result["status"], 0)
        self.assertEqual(
            result["events"],
            [
                (EV_KEY, 29, 1), SYN, (EV_KEY, 30, 1), SYN,
                (EV_KEY, 30, 0), SYN, (EV_KEY, 29, 0), SYN,
            ],
        )

    def test_probe_sequence_matches_ydotool_key_1_1_1_0(self) -> None:
        result = run_shim(["key", "-d", "100", "1:1", "1:0"])
        self.assertEqual(result["events"], [(EV_KEY, 1, 1), SYN, (EV_KEY, 1, 0), SYN])

    def test_bad_token_sends_nothing(self) -> None:
        result = run_shim(["key", "29:1", "bogus"])
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["events"], [])
        self.assertIn("bad token 'bogus'", result["err"])

    def test_code_outside_the_key_range_is_refused(self) -> None:
        self.assertEqual(run_shim(["key", "0:1"])["status"], 1)
        self.assertEqual(run_shim(["key", "900:1"])["status"], 1)

    def test_hex_code_is_accepted(self) -> None:
        self.assertEqual(shim.parse_key_token("0x1d:1"), (29, 1))

    def test_no_arguments_prints_help_and_sends_nothing(self) -> None:
        result = run_shim(["key"])
        self.assertEqual(result["status"], 0)
        self.assertIn("Syntax: <keycode>:<pressed>", result["out"])
        self.assertEqual(result["events"], [])


class ShimTypeTests(unittest.TestCase):
    def test_lowercase_letters_map_to_their_keys(self) -> None:
        result = run_shim(["type", "-d", "0", "-H", "0", "--", "ab"])
        self.assertEqual(keys(result["events"]), [(30, 1), (30, 0), (48, 1), (48, 0)])

    def test_shifted_character_wraps_in_shift(self) -> None:
        result = run_shim(["type", "-d", "0", "-H", "0", "--", "A"])
        self.assertEqual(keys(result["events"]), [(SHIFT, 1), (30, 1), (30, 0), (SHIFT, 0)])

    def test_calculator_sample_on_the_us_layout(self) -> None:
        # 123*45= : '*' is shift+8
        result = run_shim(["type", "-d", "0", "-H", "0", "--", "123*45="])
        typed = []
        for code, value in keys(result["events"]):
            if value == 1 and code != SHIFT:
                typed.append(code)
        expected = [eis._EVDEV_KEYS[f"KEY_{c}"] for c in "123"] + [eis._EVDEV_KEYS["KEY_8"]]
        expected += [eis._EVDEV_KEYS[f"KEY_{c}"] for c in "45"] + [eis._EVDEV_KEYS["KEY_EQUAL"]]
        self.assertEqual(typed, expected)
        # 1, 2, 3 are six key events (press and release each); then shift+8 for '*'
        self.assertEqual(keys(result["events"])[6:8], [(SHIFT, 1), (eis._EVDEV_KEYS["KEY_8"], 1)])

    def test_stdin_text_has_no_escapes(self) -> None:
        result = run_shim(["type", "--file", "-", "-d", "0", "-H", "0"], stdin=b"\\n")
        self.assertEqual(keys(result["events"]), [(43, 1), (43, 0), (eis._EVDEV_KEYS["KEY_N"], 1), (eis._EVDEV_KEYS["KEY_N"], 0)])

    def test_argument_escapes_are_on_by_default(self) -> None:
        result = run_shim(["type", "-d", "0", "-H", "0", "--", "a\\nb"])
        self.assertEqual([code for code, value in keys(result["events"]) if value == 1], [30, 28, 48])

    def test_escape_can_be_turned_off(self) -> None:
        result = run_shim(["type", "-e", "0", "-d", "0", "-H", "0", "--", "\\"])
        self.assertEqual(keys(result["events"]), [(43, 1), (43, 0)])

    def test_unmapped_characters_are_skipped_like_ydotool(self) -> None:
        result = run_shim(["type", "-f", "-", "-d", "0", "-H", "0"], stdin="é\r".encode())
        self.assertEqual(result["events"], [])
        self.assertEqual(result["status"], 0)

    def test_empty_stdin_sends_nothing_and_succeeds(self) -> None:
        result = run_shim(["type", "--file", "-"], stdin=b"")
        self.assertEqual((result["status"], result["events"]), (0, []))

    def test_missing_file_is_an_error(self) -> None:
        result = run_shim(["type", "-f", "/nonexistent/ydotool-test-file"])
        self.assertEqual(result["status"], 2)
        self.assertIn("failed to open", result["err"])

    def test_no_text_prints_help(self) -> None:
        result = run_shim(["type"])
        self.assertIn("Usage: type", result["out"])
        self.assertEqual(result["events"], [])

    def test_tab_and_newline_map_to_their_keys(self) -> None:
        result = run_shim(["type", "-f", "-", "-d", "0", "-H", "0"], stdin=b"\t\n")
        self.assertEqual([code for code, value in keys(result["events"]) if value == 1], [15, 28])


class ShimMousemoveTests(unittest.TestCase):
    def test_relative_move_is_one_frame(self) -> None:
        result = run_shim(["mousemove", "--", "5", "-7"])
        self.assertEqual(result["events"], [(EV_REL, 0, 5), (EV_REL, 1, -7), SYN])

    def test_absolute_move_starts_at_the_corner(self) -> None:
        result = run_shim(["mousemove", "--absolute", "--", "10", "20"])
        self.assertEqual(
            result["events"],
            [(EV_REL, 0, eis.INT32_MIN), (EV_REL, 1, eis.INT32_MIN), SYN, (EV_REL, 0, 10), (EV_REL, 1, 20), SYN],
        )

    def test_wheel_sends_horizontal_then_vertical(self) -> None:
        result = run_shim(["mousemove", "--wheel", "--", "0", "-3"])
        self.assertEqual(result["events"], [(EV_REL, 6, 0), (EV_REL, 8, -3), SYN])

    def test_absolute_wheel_is_refused(self) -> None:
        result = run_shim(["mousemove", "-a", "-w", "--", "0", "1"])
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["events"], [])

    def test_one_position_is_refused(self) -> None:
        self.assertEqual(run_shim(["mousemove", "--", "5"])["status"], 1)

    def test_named_options_fill_the_slots(self) -> None:
        result = run_shim(["mousemove", "-x", "3", "-y", "4"])
        self.assertEqual(result["events"], [(EV_REL, 0, 3), (EV_REL, 1, 4), SYN])


class ShimClickTests(unittest.TestCase):
    def test_click_is_down_then_up_on_the_button_code(self) -> None:
        result = run_shim(["click", "0xC0"])
        self.assertEqual(result["events"], [(EV_KEY, 0x110, 1), SYN, (EV_KEY, 0x110, 0), SYN])
        self.assertEqual(result["out"], "c0 110\n")

    def test_right_button_down_only(self) -> None:
        result = run_shim(["click", "41"])  # 0x41 is right down
        self.assertEqual(result["events"], [(EV_KEY, 0x111, 1), SYN])

    def test_press_release_option(self) -> None:
        result = run_shim(["click", "-P", "0x02"])
        self.assertEqual(result["events"], [(EV_KEY, 0x112, 1), SYN, (EV_KEY, 0x112, 0), SYN])
        self.assertIn("Click Event 0", result["out"])


class ShimMainTests(unittest.TestCase):
    def test_help_forms(self) -> None:
        for argv in ([], ["--help"], ["-h"], ["help"], ["--hx"]):
            result = run_shim(argv)
            self.assertEqual(result["status"], 0, argv)
            self.assertIn("Available commands:", result["out"])

    def test_unknown_command(self) -> None:
        result = run_shim(["bogus"])
        self.assertEqual(result["status"], 1)
        self.assertIn("Unknown command: bogus", result["err"])

    def test_bad_option_is_a_usage_error(self) -> None:
        result = run_shim(["key", "--nonsense", "29:1"])
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["events"], [])

    def test_no_daemon_names_the_socket_and_sends_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "absent.sock")
            err = io.StringIO()
            status = shim.main(["key", "29:1"], env={"YDOTOOL_SOCKET": path}, stdout=io.StringIO(), stderr=err)
            self.assertEqual(status, 2)
            self.assertIn(path, err.getvalue())
            self.assertIn("ydotoold", err.getvalue())
            self.assertFalse(os.path.exists(path))

    def test_socket_path_order(self) -> None:
        self.assertEqual(shim.socket_path({"YDOTOOL_SOCKET": "/x/s"}), "/x/s")
        self.assertEqual(shim.socket_path({"XDG_RUNTIME_DIR": "/run/u"}), "/run/u/.ydotool_socket")
        self.assertEqual(shim.socket_path({}), "/tmp/.ydotool_socket")
        self.assertEqual(shim.socket_path({"YDOTOOL_SOCKET": ""}), "/tmp/.ydotool_socket")

    def test_auto_start_only_for_the_daemon_socket(self) -> None:
        self.assertTrue(shim.Link._may_start(_FakeLink("/tmp/game-control/.ydotool_socket")))
        self.assertFalse(shim.Link._may_start(_FakeLink("/tmp/other/.ydotool_socket")))

    def test_eis_py_is_found_next_to_the_shim(self) -> None:
        found = shim.eis_py({})
        self.assertIsNotNone(found)
        self.assertTrue(found.endswith(os.path.join("input", "eis.py")))
        self.assertIsNone(shim.eis_py({"GAME_CONTROL_EIS_PY": "/nonexistent/eis.py"}))

    def test_shim_is_executable(self) -> None:
        self.assertTrue(os.stat(SHIM_PATH).st_mode & stat.S_IXUSR)


class _FakeLink:
    """Stand-in with the attributes Link._may_start reads."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.eis = "/some/eis.py"


# ---------------------------------------------------------------------------
# Daemon side: datagram parsing and the controller
# ---------------------------------------------------------------------------


def ev(etype: int, code: int, value: int) -> tuple[int, int, int]:
    return (etype, code, value)


class ParseTests(unittest.TestCase):
    def test_round_trip_with_the_shim_encoding(self) -> None:
        data = shim.EVENT.pack(0, 0, EV_KEY, 29, 1)
        self.assertEqual(eis.parse_input_event(data), (EV_KEY, 29, 1))

    def test_other_sizes_are_ignored(self) -> None:
        self.assertIsNone(eis.parse_input_event(b""))
        self.assertIsNone(eis.parse_input_event(b"\x00" * (eis.YDOTOOL_EVENT.size - 1)))
        self.assertIsNone(eis.parse_input_event(b"\x00" * (eis.YDOTOOL_EVENT.size + 1)))

    def test_event_size_is_the_kernel_struct(self) -> None:
        # struct input_event: two 8-byte timeval fields, u16 type, u16 code, s32 value
        self.assertEqual(eis.YDOTOOL_EVENT.size, 24)


class DgramControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.controller = eis.Controller(self.backend)

    def feed(self, *events: tuple[int, int, int]) -> None:
        for etype, code, value in events:
            self.controller.ydotool_event(etype, code, value)

    def test_key_press_and_release(self) -> None:
        self.feed(ev(EV_KEY, 29, 1), ev(EV_SYN, 0, 0), ev(EV_KEY, 29, 0), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("key", 29, True), ("key", 29, False)])
        self.assertEqual(self.controller.held()["keys"], [])

    def test_autorepeat_and_double_press_are_ignored(self) -> None:
        self.feed(ev(EV_KEY, 30, 1), ev(EV_KEY, 30, 2), ev(EV_KEY, 30, 1), ev(EV_KEY, 30, 0))
        self.assertEqual(self.backend.inputs(), [("key", 30, True), ("key", 30, False)])

    def test_release_of_a_key_never_pressed_is_a_noop(self) -> None:
        self.feed(ev(EV_KEY, 30, 0))
        self.assertEqual(self.backend.inputs(), [])

    def test_out_of_range_codes_are_ignored(self) -> None:
        self.feed(ev(EV_KEY, 0, 1), ev(EV_KEY, 0x300, 1))
        self.assertEqual(self.backend.inputs(), [])

    def test_buttons_press_and_release(self) -> None:
        self.feed(ev(EV_KEY, 0x110, 1), ev(EV_SYN, 0, 0), ev(EV_KEY, 0x110, 0), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("button", 0x110, True), ("button", 0x110, False)])

    def test_relative_frame_waits_for_syn(self) -> None:
        self.feed(ev(EV_REL, 0, 5))
        self.assertEqual(self.backend.inputs(), [])
        self.feed(ev(EV_REL, 1, -7), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("rel", 5, -7)])

    def test_zero_relative_frame_sends_nothing(self) -> None:
        self.feed(ev(EV_REL, 0, 0), ev(EV_REL, 1, 0), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [])

    def test_absolute_move_is_reset_then_position(self) -> None:
        self.feed(
            ev(EV_REL, 0, eis.INT32_MIN), ev(EV_REL, 1, eis.INT32_MIN), ev(EV_SYN, 0, 0),
            ev(EV_REL, 0, 40), ev(EV_REL, 1, 50), ev(EV_SYN, 0, 0),
        )
        # step off by one first, as the JSON move_abs op does, then the target
        self.assertEqual(self.backend.inputs(), [("abs", 39.0, 50.0), ("abs", 40.0, 50.0)])

    def test_absolute_to_zero_steps_positive(self) -> None:
        self.feed(
            ev(EV_REL, 0, eis.INT32_MIN), ev(EV_REL, 1, eis.INT32_MIN), ev(EV_SYN, 0, 0),
            ev(EV_REL, 0, 0), ev(EV_REL, 1, 0), ev(EV_SYN, 0, 0),
        )
        self.assertEqual(self.backend.inputs(), [("abs", 1.0, 0.0), ("abs", 0.0, 0.0)])

    def test_absolute_move_with_no_position_frame_does_not_leak_into_relative(self) -> None:
        self.feed(ev(EV_REL, 0, eis.INT32_MIN), ev(EV_REL, 1, eis.INT32_MIN), ev(EV_SYN, 0, 0))
        self.feed(ev(EV_KEY, 30, 1), ev(EV_KEY, 30, 0))  # a key clears the pending absolute
        self.feed(ev(EV_REL, 0, 3), ev(EV_REL, 1, 4), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("key", 30, True), ("key", 30, False), ("rel", 3, 4)])

    def test_wheel_is_discrete_with_ydotool_sign(self) -> None:
        # ydotool: REL_WHEEL -3 means three steps down; our scroll positive dy is down
        self.feed(ev(EV_REL, 6, 0), ev(EV_REL, 8, -3), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("scroll", 0.0, 3.0, True)])
        self.feed(ev(EV_REL, 6, 2), ev(EV_REL, 8, 0), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs()[-1], ("scroll", 2.0, 0.0, True))

    def test_wheel_steps_are_clamped(self) -> None:
        self.feed(ev(EV_REL, 8, -10**6), ev(EV_SYN, 0, 0))
        self.assertEqual(self.backend.inputs(), [("scroll", 0.0, float(eis.MAX_SCROLL_CLICKS), True)])

    def test_failed_key_is_logged_and_the_next_event_runs(self) -> None:
        logged: list[str] = []
        controller = eis.Controller(self.backend, log=logged.append)
        self.backend.fail_press_on = 30
        controller.ydotool_event(EV_KEY, 30, 1)
        controller.ydotool_event(EV_KEY, 31, 1)
        self.assertTrue(any("refused" in line for line in logged))
        self.assertEqual(controller.held()["keys"], ["KEY_S"])

    def test_lost_eis_in_a_datagram_is_fatal(self) -> None:
        self.backend.fail_with = eis.EISLost("KWin closed the EIS connection")
        self.controller.ydotool_event(EV_KEY, 30, 1)
        self.assertTrue(self.controller.fatal)

    def test_stale_ydotool_keys_are_released_after_silence(self) -> None:
        self.controller.ydotool_event(EV_KEY, 29, 1)  # ctrl, held by ydotool
        self.controller.release_stale_ydotool(now=self.controller._dgram_at + 1.0)
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTCTRL"])
        self.controller.release_stale_ydotool(now=self.controller._dgram_at + eis.DGRAM_HOLD_TIMEOUT_S + 0.1)
        self.assertEqual(self.controller.held()["keys"], [])
        self.assertEqual(self.backend.inputs()[-1], ("key", 29, False))

    def test_watchdog_does_not_release_json_holds(self) -> None:
        self.controller.handle({"op": "key", "code": "shift", "action": "press"})
        self.controller.ydotool_event(EV_KEY, 29, 1)
        self.controller.release_stale_ydotool(now=self.controller._dgram_at + 60)
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTSHIFT"])

    def test_json_disconnect_keeps_ydotool_holds(self) -> None:
        self.controller.ydotool_event(EV_KEY, 29, 1)
        self.controller.handle({"op": "key", "code": "shift", "action": "press"})
        self.controller.release_held("client disconnected", source="json")
        self.assertEqual(self.controller.held()["keys"], ["KEY_LEFTCTRL"])

    def test_shutdown_releases_everything_including_ydotool_holds(self) -> None:
        self.controller.ydotool_event(EV_KEY, 29, 1)
        self.controller.shutdown()
        self.assertEqual(self.controller.held()["keys"], [])

    def test_shim_sequence_drives_the_backend(self) -> None:
        # The events the shim sends for "type A" with zero delays, applied in order.
        for etype, code, value in shim_events(["type", "-d", "0", "-H", "0", "--", "A"]):
            self.controller.ydotool_event(etype, code, value)
        self.assertEqual(
            self.backend.inputs(),
            [("key", SHIFT, True), ("key", 30, True), ("key", 30, False), ("key", SHIFT, False)],
        )


def shim_events(argv: list[str]) -> list[tuple[int, int, int]]:
    return run_shim(argv)["events"]


class DgramReceiverTests(unittest.TestCase):
    def test_drain_applies_every_queued_datagram(self) -> None:
        backend = FakeBackend()
        controller = eis.Controller(backend)
        sender, receiver_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            receiver = eis.YdotoolReceiver(receiver_sock)
            for event in ((EV_KEY, 30, 1), (EV_SYN, 0, 0), (EV_KEY, 30, 0), (EV_SYN, 0, 0)):
                sender.send(shim.EVENT.pack(0, 0, *event))
            sender.send(b"short")  # wrong size: ignored
            self.assertEqual(receiver.drain(controller), 5)
            self.assertEqual(backend.inputs(), [("key", 30, True), ("key", 30, False)])
            self.assertEqual(receiver.drain(controller), 0)  # empty queue does not block
        finally:
            sender.close()
            receiver_sock.close()


class DgramSocketFilesTests(unittest.TestCase):
    def test_bind_is_mode_0600_and_replaces_a_stale_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".ydotool_socket")
            stale = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            stale.bind(path)
            stale.close()  # the file stays, nothing listens on it
            sock = eis.bind_ydotoold(path)
            try:
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertTrue(eis._ydotool_answers(path))
            finally:
                sock.close()
                os.unlink(path)

    def test_live_socket_is_not_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".ydotool_socket")
            live = eis.bind_ydotoold(path)
            try:
                with self.assertRaisesRegex(eis.InputError, "another ydotool socket is live"):
                    eis.bind_ydotoold(path)
            finally:
                live.close()
                os.unlink(path)

    def test_regular_file_is_not_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".ydotool_socket")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("keep")
            with self.assertRaises(eis.InputError):
                eis.bind_ydotoold(path)
            self.assertTrue(os.path.isfile(path))

    def test_ensure_returns_at_once_when_the_socket_answers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".ydotool_socket")
            live = eis.bind_ydotoold(path)
            try:
                # Must not start a daemon: the call returns without spawning one.
                eis.ensure_daemon(os.path.join(tmp, "input.sock"), path)
            finally:
                live.close()
                os.unlink(path)


class ServerDgramTests(unittest.TestCase):
    def test_server_applies_datagrams_then_idles_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "input.sock")
            ydo_path = os.path.join(tmp, ".ydotool_socket")
            listener = eis.bind_listener(json_path)
            ydo = eis.bind_ydotoold(ydo_path)
            backend = FakeBackend()
            controller = eis.Controller(backend)
            server = eis.Server(controller, listener, idle_exit_s=1.5, ydotool=eis.YdotoolReceiver(ydo))
            runner = threading.Thread(target=server.run)
            runner.start()
            try:
                # The shim sends to the same path a client would use.
                result = run_shim_to(ydo_path, ["key", "-d", "0", "29:1", "29:0"])
                self.assertEqual(result["status"], 0)
            finally:
                runner.join(timeout=10)
                listener.close()
                ydo.close()
                os.unlink(ydo_path)
            self.assertFalse(runner.is_alive())
            self.assertEqual(backend.inputs(), [("key", 29, True), ("key", 29, False)])

    def test_json_client_and_ydotool_share_the_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "input.sock")
            ydo_path = os.path.join(tmp, ".ydotool_socket")
            listener = eis.bind_listener(json_path)
            ydo = eis.bind_ydotoold(ydo_path)
            backend = FakeBackend()
            controller = eis.Controller(backend)
            server = eis.Server(controller, listener, idle_exit_s=2.0, ydotool=eis.YdotoolReceiver(ydo))
            runner = threading.Thread(target=server.run)
            runner.start()
            try:
                reply = ServerDgramTests._json(json_path, b'{"op":"ping"}\n')
                self.assertTrue(reply["pong"])
                run_shim_to(ydo_path, ["mousemove", "--", "2", "3"])
                reply = ServerDgramTests._json(json_path, b'{"op":"move_rel","dx":1,"dy":1}\n')
                self.assertTrue(reply["ok"])
            finally:
                runner.join(timeout=10)
                listener.close()
                ydo.close()
                os.unlink(ydo_path)
            self.assertEqual(backend.inputs(), [("rel", 2, 3), ("rel", 1, 1)])

    @staticmethod
    def _json(path: str, payload: bytes) -> dict[str, Any]:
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


def run_shim_to(path: str, argv: list[str]) -> dict[str, Any]:
    """Run the shim against an existing receiver path. The receiver is the daemon's socket."""
    out, err = io.StringIO(), io.StringIO()
    status = shim.main(argv, env={"YDOTOOL_SOCKET": path}, stdout=out, stderr=err, sleep=lambda _s: None)
    return {"status": status, "out": out.getvalue(), "err": err.getvalue()}


if __name__ == "__main__":
    unittest.main()
