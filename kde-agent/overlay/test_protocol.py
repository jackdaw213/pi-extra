"""Unit tests of the overlay's protocol, paths, capture handshake and animation state.

No Qt and no display: these run anywhere. Run with the rest of the suite from kde-agent/:
    python3 -m unittest discover -s overlay -v
"""

from __future__ import annotations

import fcntl
import json
import os
import socket
import tempfile
import unittest

from capture import HIDE_SETTLE, CaptureGate, lock_held
from paths import capture_lock, fix_environment, indicator_lock, indicator_socket, pill_events_socket, pill_socket
from protocol import (
    CAPTURE_REPLY_EMPTY,
    CAPTURE_REPLY_SHOWN,
    HELP,
    PILL_KINDS,
    UsageError,
    agent_color,
    encode_event,
    parse_indicator,
    parse_invocation,
    parse_pill,
)
from scene import (
    FADE_IN,
    FADE_OUT,
    GLIDE,
    IDLE_BEFORE_FADE,
    KEYS_SHOWN,
    PULSE,
    SETTLE,
    Glide,
    Indicator,
    Rect,
    bounding_box,
    output_index,
    spread,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ParseInvocationTest(unittest.TestCase):
    def test_upstream_command_line_rules(self) -> None:
        self.assertEqual(parse_invocation([]), "run")
        self.assertEqual(parse_invocation(["--"]), "run")
        self.assertEqual(parse_invocation(["--help"]), "help")
        self.assertEqual(parse_invocation(["x", "-h"]), "help")
        with self.assertRaisesRegex(UsageError, "unexpected argument '--help'"):
            parse_invocation(["--", "--help"])
        with self.assertRaisesRegex(UsageError, "unknown option '--version'"):
            parse_invocation(["--version"])
        with self.assertRaisesRegex(UsageError, "unexpected argument '-'"):
            parse_invocation(["-"])
        with self.assertRaisesRegex(UsageError, "unexpected argument 'extra'"):
            parse_invocation(["extra"])

    def test_help_names_the_binary_and_the_flags(self) -> None:
        self.assertIn("computer-use-linux-indicator", HELP)
        self.assertIn("-h, --help", HELP)


class IndicatorDatagramTest(unittest.TestCase):
    def test_capture_phases(self) -> None:
        self.assertEqual(parse_indicator(b'{"capture":"begin"}').capture, "begin")
        self.assertEqual(parse_indicator(b'{"capture":"end"}').capture, "end")
        self.assertIsNone(parse_indicator(b'{"capture":"middle"}'))

    def test_action_fields(self) -> None:
        event = parse_indicator(
            json.dumps(
                {"agent": "Claude", "tool": "click", "x": 3000, "y": 1500.0, "space": [3840, 2160], "keys": ["ctrl", "l"], "text": "hi"}
            ).encode()
        )
        self.assertEqual((event.agent, event.tool, event.x, event.y), ("Claude", "click", 3000, 1500))
        self.assertEqual(event.space, (3840, 2160))
        self.assertEqual(event.keys, ["ctrl", "l"])
        self.assertEqual(event.text, "hi")

    def test_wrong_types_are_dropped_and_the_rest_is_kept(self) -> None:
        event = parse_indicator(b'{"tool":"click","x":true,"y":"5","space":[1],"keys":"ctrl","agent":7}')
        self.assertEqual(event.tool, "click")
        self.assertIsNone(event.x)
        self.assertIsNone(event.y)
        self.assertIsNone(event.space)
        self.assertEqual(event.keys, [])
        self.assertEqual(event.agent, "")

    def test_invalid_datagrams_are_none(self) -> None:
        for data in (b"", b"not json", b"[1,2]", b"\xff\xfe", b'"text"'):
            self.assertIsNone(parse_indicator(data), data)

    def test_text_keeps_the_empty_string(self) -> None:
        event = parse_indicator(b'{"tool":"type_text","text":""}')
        self.assertEqual(event.text, "")


class PillDatagramTest(unittest.TestCase):
    def test_status_needs_a_known_state(self) -> None:
        message = parse_pill(b'{"kind":"status","state":"thinking","source":"extension"}')
        self.assertEqual((message.kind, message.state, message.source), ("status", "thinking", "extension"))
        self.assertIsNone(parse_pill(b'{"kind":"status","state":"dancing"}'))
        self.assertIsNone(parse_pill(b'{"kind":"status"}'))

    def test_unknown_kinds_are_dropped(self) -> None:
        self.assertIsNone(parse_pill(b'{"kind":"ask","text":"x"}'))
        self.assertIsNone(parse_pill(b"{}"))
        self.assertIsNone(parse_pill(b"[]"))
        self.assertIsNone(parse_pill(b"nope"))

    def test_takeover_seconds_are_clamped(self) -> None:
        self.assertEqual(parse_pill(b'{"kind":"takeover","seconds":4}').seconds, 4)
        self.assertEqual(parse_pill(b'{"kind":"takeover","seconds":-3}').seconds, 0)
        self.assertEqual(parse_pill(b'{"kind":"takeover","seconds":1e9}').seconds, 3600)
        self.assertEqual(parse_pill(b'{"kind":"takeover"}').seconds, 0)
        self.assertEqual(parse_pill(b'{"kind":"takeover","seconds":"5"}').seconds, 0)

    def test_text_and_source_are_capped(self) -> None:
        long_text = "x" * 10_000
        message = parse_pill(json.dumps({"kind": "text", "text": long_text, "source": "s" * 300}).encode())
        self.assertEqual(len(message.text), 4_000)
        self.assertEqual(len(message.source), 40)

    def test_oversized_datagrams_are_dropped(self) -> None:
        self.assertIsNone(parse_pill(b'{"kind":"text","text":"' + b"x" * 20_000 + b'"}'))

    def test_outgoing_events(self) -> None:
        self.assertEqual(json.loads(encode_event("stop")), {"event": "stop"})
        self.assertEqual(json.loads(encode_event("pause")), {"event": "pause"})
        self.assertEqual(json.loads(encode_event("resume")), {"event": "resume"})
        with self.assertRaises(ValueError):
            encode_event("ask")


class AgentColorTest(unittest.TestCase):
    def test_known_agents_and_fallback(self) -> None:
        self.assertEqual(agent_color("Claude"), (0xE0, 0x8A, 0x67))
        self.assertEqual(agent_color("Pi"), (0xC0, 0x8A, 0xF0))
        self.assertEqual(agent_color("Pipeline Bot"), (0x9B, 0x8C, 0xFF))
        self.assertEqual(agent_color(""), (0x9B, 0x8C, 0xFF))


class GeometryTest(unittest.TestCase):
    def test_spread_maps_capture_pixels_over_the_layout(self) -> None:
        layout = bounding_box([Rect(0, 0, 1920, 1080)])
        self.assertEqual(spread((3000, 1500), (3840, 2160), layout), (1500.0, 750.0))
        self.assertEqual(spread((300, 150), None, layout), (300.0, 150.0))
        self.assertEqual(spread((10, 20), (0, 0), layout), (10.0, 20.0))

    def test_outputs_span_the_layout_and_points_land_on_one(self) -> None:
        rects = [Rect(1920, 0, 1280, 720), Rect(0, 0, 1920, 1080)]
        self.assertEqual(bounding_box(rects), Rect(0, 0, 3200, 1080))
        self.assertIsNone(bounding_box([]))
        self.assertEqual(output_index((2000, 100), rects), 0)
        self.assertEqual(output_index((100, 100), rects), 1)
        # Off every output: the nearest one.
        self.assertEqual(output_index((3300, 900), rects), 0)
        self.assertIsNone(output_index((0, 0), []))


class CaptureHandshakeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="gc-capture-")
        self.lock_path = os.path.join(self.dir, "computer-use-linux-indicator.capture")

    def tearDown(self) -> None:
        for name in os.listdir(self.dir):
            os.unlink(os.path.join(self.dir, name))
        os.rmdir(self.dir)

    def test_a_shared_lock_held_by_a_server_is_seen(self) -> None:
        gate = CaptureGate(self.lock_path)
        self.assertFalse(gate.held())
        server = os.open(self.lock_path, os.O_RDWR)
        try:
            fcntl.flock(server, fcntl.LOCK_SH)
            self.assertTrue(gate.held())
            self.assertTrue(lock_held(gate.fd))
        finally:
            os.close(server)
        self.assertFalse(gate.held())
        gate.close()

    def test_begin_says_shown_only_when_something_was_on_screen(self) -> None:
        gate = CaptureGate(self.lock_path)
        self.assertEqual(gate.begin(had_surfaces=False, now=10.0), CAPTURE_REPLY_EMPTY)
        self.assertTrue(gate.suspended)
        gate.close()
        gate = CaptureGate(self.lock_path)
        self.assertEqual(gate.begin(had_surfaces=True, now=10.0), CAPTURE_REPLY_SHOWN)
        gate.close()

    def test_surfaces_removed_just_before_a_capture_still_count(self) -> None:
        gate = CaptureGate(self.lock_path)
        gate.note_removed(10.0)
        self.assertEqual(gate.begin(False, now=10.0 + HIDE_SETTLE / 2), CAPTURE_REPLY_SHOWN)
        gate.close()
        gate = CaptureGate(self.lock_path)
        gate.note_removed(10.0)
        self.assertEqual(gate.begin(False, now=10.0 + HIDE_SETTLE * 2), CAPTURE_REPLY_EMPTY)
        gate.close()

    def test_suspension_lasts_while_a_capture_holds_the_lock(self) -> None:
        gate = CaptureGate(self.lock_path)
        gate.begin(False, now=0.0)
        server = os.open(self.lock_path, os.O_RDWR)
        fcntl.flock(server, fcntl.LOCK_SH)
        self.assertTrue(gate.resume_if_free())
        os.close(server)
        self.assertFalse(gate.resume_if_free())
        self.assertFalse(gate.suspended)
        gate.close()

    def test_begin_and_reply_travel_over_the_datagram_socket(self) -> None:
        # The overlay answers a server on its own socket, at the sender's address
        # (an abstract name for servers, as upstream binds them).
        overlay_path = os.path.join(self.dir, "computer-use-linux-indicator.sock")
        overlay = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        overlay.bind(overlay_path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        server.bind("\0gc-test-capture-server")
        try:
            server.sendto(b'{"capture":"begin"}', overlay_path)
            data, sender = overlay.recvfrom(64)
            self.assertEqual(json.loads(data), {"capture": "begin"})
            overlay.sendto(CAPTURE_REPLY_SHOWN, sender)
            reply, _ = server.recvfrom(64)
            self.assertEqual(reply, CAPTURE_REPLY_SHOWN)
        finally:
            overlay.close()
            server.close()


class PathsTest(unittest.TestCase):
    def test_runtime_falls_back_when_xdg_is_not_writable(self) -> None:
        home = tempfile.mkdtemp(prefix="gc-home-")
        env = {"XDG_RUNTIME_DIR": "/nonexistent-gc-runtime", "WAYLAND_DISPLAY": "wayland-1"}
        runtime = fix_environment(env, home)
        self.assertEqual(runtime, os.path.join(home, ".cache", "kde-agent", "runtime"))
        self.assertEqual(env["XDG_RUNTIME_DIR"], runtime)
        self.assertEqual(oct(os.stat(runtime).st_mode & 0o777), "0o700")
        # A relative WAYLAND_DISPLAY is made absolute against the original runtime dir, as the launcher does.
        self.assertEqual(env["WAYLAND_DISPLAY"], "/nonexistent-gc-runtime/wayland-1")

    def test_a_writable_runtime_dir_is_kept(self) -> None:
        keep = tempfile.mkdtemp(prefix="gc-keep-")
        env = {"XDG_RUNTIME_DIR": keep, "WAYLAND_DISPLAY": "wayland-1"}
        self.assertEqual(fix_environment(env, "/unused"), keep)
        self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-1")

    def test_names_follow_upstream(self) -> None:
        self.assertEqual(indicator_socket("/r"), "/r/computer-use-linux-indicator.sock")
        self.assertEqual(indicator_lock("/r"), "/r/computer-use-linux-indicator.lock")
        self.assertEqual(capture_lock("/r"), "/r/computer-use-linux-indicator.capture")
        self.assertEqual(pill_socket("/p"), "/p/pill.sock")
        self.assertEqual(pill_events_socket("/p"), "/p/pill-events.sock")


class IndicatorAnimationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.ind = Indicator(self.clock)
        self.layout = Rect(0, 0, 1000, 800)

    def click(self, x: int = 500, y: int = 400, tool: str = "click") -> None:
        from protocol import IndicatorEvent

        self.ind.on_event(IndicatorEvent(agent="Claude", tool=tool, x=x, y=y, space=(1000, 800)), self.layout)

    def test_the_glide_lands_exactly_and_arcs(self) -> None:
        glide = Glide((0.0, 0.0), (300.0, 400.0), press=False, start=0.0)
        self.assertEqual(glide.position(glide.duration), (300.0, 400.0))
        self.assertEqual(glide.position(glide.duration * 3), (300.0, 400.0))
        middle = glide.position(glide.duration / 2)
        # The arc bows off the straight line from (0,0) to (300,400).
        off_line = abs(middle[0] * 400 - middle[1] * 300) / 500
        self.assertGreater(off_line, 1.0)

    def test_glide_duration_is_clamped(self) -> None:
        self.assertAlmostEqual(Glide((0, 0), (1, 0), False, 0).duration, 0.2)
        self.assertAlmostEqual(Glide((0, 0), (4000, 0), False, 0).duration, GLIDE - 0.03)

    def test_a_click_ripples_after_landing_and_a_move_does_not(self) -> None:
        self.click()
        self.ind.tick(self.clock.now)
        self.assertIsNotNone(self.ind.glide)
        self.clock.advance(GLIDE)
        self.ind.tick(self.clock.now)
        self.assertIsNone(self.ind.glide)
        self.assertEqual(self.ind.cursor, (500.0, 400.0))
        self.assertIsNotNone(self.ind.pulse)
        frame = self.ind.frame(self.clock.now)
        self.assertIsNotNone(frame.pulse)
        self.assertAlmostEqual(frame.pulse[0], 0.0, places=2)
        self.clock.advance(PULSE + 0.01)
        self.ind.tick(self.clock.now)
        self.assertIsNone(self.ind.pulse)

        self.clock.advance(1.0)
        self.click(tool="move")
        self.clock.advance(GLIDE)
        self.ind.tick(self.clock.now)
        self.assertIsNone(self.ind.pulse)

    def test_the_press_scale_lasts_a_moment_after_the_ripple(self) -> None:
        self.click()
        self.clock.advance(GLIDE)
        self.ind.tick(self.clock.now)
        self.assertEqual(self.ind.frame(self.clock.now).scale, 0.88)
        self.clock.advance(0.13)
        self.assertEqual(self.ind.frame(self.clock.now).scale, 1.0)

    def test_the_first_glide_comes_from_the_lower_right(self) -> None:
        self.click(100, 100)
        glide = self.ind.glide
        self.assertEqual(glide.start_point, (100 + 90.0, 100 + 120.0))

    def test_the_sway_settles_after_the_landing(self) -> None:
        self.click()
        self.assertEqual(self.ind.frame(self.clock.now).angle, 0.0)
        self.clock.advance(GLIDE)
        self.ind.tick(self.clock.now)
        self.clock.advance(0.1)
        self.assertNotEqual(self.ind.frame(self.clock.now).angle, 0.0)
        self.assertTrue(self.ind.settling(self.clock.now))
        self.clock.advance(SETTLE + GLIDE)
        self.assertEqual(self.ind.frame(self.clock.now).angle, 0.0)
        self.assertFalse(self.ind.settling(self.clock.now))

    def test_keycaps_fade_in_and_out_within_their_time(self) -> None:
        from protocol import IndicatorEvent

        self.ind.on_event(IndicatorEvent(agent="Claude", tool="press_key", keys=["ctrl", "l"]), self.layout)
        self.assertEqual(self.ind.frame(self.clock.now).keys, ["ctrl", "l"])
        self.assertEqual(self.ind.frame(self.clock.now).keys_alpha, 0.0)
        self.clock.advance(0.12)
        self.assertAlmostEqual(self.ind.frame(self.clock.now).keys_alpha, 1.0)
        self.clock.advance(KEYS_SHOWN - 0.12 - 0.15)
        self.assertGreater(self.ind.frame(self.clock.now).keys_alpha, 0.0)
        self.assertLess(self.ind.frame(self.clock.now).keys_alpha, 1.0)
        self.clock.advance(0.2)
        self.ind.tick(self.clock.now)
        self.assertEqual(self.ind.frame(self.clock.now).keys, [])
        self.assertIsNone(self.ind.keyboard)

    def test_typed_text_shows_its_last_forty_characters(self) -> None:
        from protocol import IndicatorEvent

        self.ind.on_event(IndicatorEvent(agent="Claude", tool="type_text", text="a" * 60 + "END"), self.layout)
        text = self.ind.frame(self.clock.now).text
        self.assertTrue(text.startswith("…"))
        self.assertEqual(len(text), 41)
        self.assertTrue(text.endswith("END"))

    def test_the_caret_blinks_twice_a_second(self) -> None:
        from protocol import IndicatorEvent

        self.ind.on_event(IndicatorEvent(agent="Claude", tool="type_text", text="x"), self.layout)
        self.assertTrue(self.ind.frame(self.clock.now).blink)
        self.clock.advance(0.45)
        self.assertFalse(self.ind.frame(self.clock.now).blink)

    def test_the_overlay_fades_after_idling_and_hides(self) -> None:
        self.click()
        self.clock.advance(GLIDE)
        self.ind.tick(self.clock.now)
        self.assertTrue(self.ind.active)
        self.clock.advance(IDLE_BEFORE_FADE + 0.01)
        self.ind.tick(self.clock.now)
        self.assertIsNotNone(self.ind.fading)
        self.clock.advance(FADE_OUT / 2)
        self.assertLess(self.ind.frame(self.clock.now).alpha, 0.6)
        self.clock.advance(FADE_OUT / 2 + 0.01)
        self.ind.tick(self.clock.now)
        self.assertFalse(self.ind.active)
        # The cursor stays where it was, as a resting hand does.
        self.assertEqual(self.ind.cursor, (500.0, 400.0))

    def test_the_opacity_fades_in_on_show(self) -> None:
        self.click()
        self.assertAlmostEqual(self.ind.frame(self.clock.now).alpha, 0.0)
        self.clock.advance(FADE_IN)
        self.assertAlmostEqual(self.ind.frame(self.clock.now).alpha, 1.0)

    def test_an_agent_colour_reaches_the_frame(self) -> None:
        self.click()
        self.assertEqual(self.ind.frame(self.clock.now).color, (0xE0, 0x8A, 0x67))



class RemarkDatagramTest(unittest.TestCase):
    """The remark kind (the model's short text before a tool call) and the tool flag of a step."""

    def test_a_remark_is_a_known_kind_with_its_text(self) -> None:
        message = parse_pill(b'{"kind":"remark","text":"The stream failed, I try again.","source":"agent"}')
        self.assertEqual((message.kind, message.text), ("remark", "The stream failed, I try again."))
        self.assertIn("remark", PILL_KINDS)

    def test_a_remark_is_at_most_200_characters(self) -> None:
        message = parse_pill(json.dumps({"kind": "remark", "text": "r" * 900}).encode())
        self.assertEqual(len(message.text), 200)

    def test_a_remark_without_text_is_kept_empty(self) -> None:
        self.assertEqual(parse_pill(b'{"kind":"remark"}').text, "")
        self.assertEqual(parse_pill(b'{"kind":"remark","text":7}').text, "")

    def test_a_tool_step_says_so_with_tool_true_only(self) -> None:
        self.assertIs(parse_pill(b'{"kind":"step","text":"Open Dolphin","tool":true}').tool, True)
        self.assertIs(parse_pill(b'{"kind":"step","text":"Open Dolphin"}').tool, False)
        self.assertIs(parse_pill(b'{"kind":"step","text":"Open Dolphin","tool":"yes"}').tool, False, "only a JSON true counts")
        self.assertIs(parse_pill(b'{"kind":"remark","text":"x","tool":true}').tool, False, "the flag is for steps")


if __name__ == "__main__":
    unittest.main()
