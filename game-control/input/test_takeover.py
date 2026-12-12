"""Unit and integration tests for takeover.py (the takeover pause watcher).

Run from game-control/:  python3 -m unittest discover -s input -v

No desktop is touched. The fake idlewatch below prints scripted events; the real
idlewatch is never run here. Times are passed in (fake clocks) wherever the logic
is pure, so the tests do not depend on timing.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any

import warnings

import takeover
from takeover import (
    ACTING_MESSAGE,
    IDLE_TIMEOUT_S,
    INJECT_GRACE_S,
    RESUME_S,
    Answer,
    Journal,
    Paths,
    PillSender,
    PillTracker,
    Watcher,
    append_span,
    classify,
    covered,
    parse_span,
    span_line,
    takeover_message,
)

HERE = os.path.dirname(os.path.abspath(__file__))

# ensure() starts a detached watcher and does not wait for it: that is the point. Its Popen
# object is garbage collected while the watcher runs, which is not a leak here.
warnings.filterwarnings("ignore", category=ResourceWarning)


def fake_idlewatch_source(events: list[str], exit_after: bool) -> str:
    """A stand-in for idlewatch: prints the given "<time> <kind>" lines, then waits (or exits)."""
    return (
        f"#!{sys.executable}\n"
        "import sys, time\n"
        f"for line in {json.dumps(events)}:\n"
        "    print(line, flush=True)\n"
        + ("sys.exit(4)\n" if exit_after else "time.sleep(600)\n")
    )


def write_fake_idlewatch(directory: str, events: list[str], exit_after: bool = False) -> str:
    path = os.path.join(directory, "fake-idlewatch")
    with open(path, "w") as fh:
        fh.write(fake_idlewatch_source(events, exit_after))
    os.chmod(path, 0o755)
    return path


class TempState(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="gc-takeover-")
        os.chmod(self.dir, 0o700)
        self.paths = Paths(self.dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Pure classification
# ---------------------------------------------------------------------------


class ClassifyTests(unittest.TestCase):
    def test_constants_are_the_contract(self) -> None:
        self.assertEqual(IDLE_TIMEOUT_S, 0.2)
        self.assertEqual(INJECT_GRACE_S, 0.3)
        self.assertEqual(RESUME_S, 5.0)

    def test_just_started_with_no_event_is_unknown(self) -> None:
        r = classify(100.1, started=100.0, last_kind=None, events=[], spans=[])
        self.assertEqual((r.state, r.last_user, r.remaining), ("unknown", None, 0.0))

    def test_no_idle_after_start_means_input_since_start(self) -> None:
        r = classify(101.0, started=100.0, last_kind=None, events=[], spans=[])
        self.assertEqual(r.state, "active")
        self.assertEqual(r.last_user, 101.0)
        self.assertEqual(r.remaining, RESUME_S)

    def test_silent_idlewatch_after_five_seconds(self) -> None:
        r = classify(106.0, started=100.0, last_kind=None, events=[], spans=[])
        self.assertEqual(r.state, "silent")
        self.assertEqual(r.remaining, 0.0)

    def test_idle_event_means_last_input_was_idle_time_before_it(self) -> None:
        # idle at 10.2 with the timeout 0.2 s: the last input was at 10.0.
        r = classify(10.5, started=0.0, last_kind="idle", events=[(10.2, "idle")], spans=[])
        self.assertEqual(r.state, "idle")
        self.assertAlmostEqual(r.last_user, 10.0)
        self.assertAlmostEqual(r.remaining, RESUME_S - 0.5)

    def test_user_input_then_active_counts_now(self) -> None:
        r = classify(20.0, started=0.0, last_kind="input", events=[(19.9, "input")], spans=[])
        self.assertEqual(r.state, "active")
        self.assertEqual(r.last_user, 20.0)
        self.assertEqual(r.remaining, RESUME_S)

    def test_resume_after_five_seconds_idle(self) -> None:
        r = classify(30.0, started=0.0, last_kind="idle", events=[(10.2, "idle")], spans=[])
        self.assertEqual(r.remaining, 0.0)

    def test_our_injection_is_not_user_input(self) -> None:
        # Our input event 0.1 s into a 0.05 s injection, then idle: nothing from the user.
        spans = [(9.9, 10.05, "eis")]
        r = classify(15.0, started=0.0, last_kind="idle", events=[(10.2, "idle"), (10.0, "input")], spans=spans)
        self.assertIsNone(r.last_user)
        self.assertEqual(r.remaining, 0.0)

    def test_input_within_grace_after_injection_is_ours(self) -> None:
        spans = [(10.0, 10.0, "repl")]
        inside = [(10.0 + INJECT_GRACE_S, "input"), (10.0 + INJECT_GRACE_S + 0.2, "idle")]
        self.assertIsNone(classify(15.0, started=0.0, last_kind="idle", events=inside, spans=spans).last_user)
        later = 10.0 + INJECT_GRACE_S + 0.05
        outside = [(later, "input"), (later + 0.2, "idle")]
        self.assertAlmostEqual(classify(15.0, started=0.0, last_kind="idle", events=outside, spans=spans).last_user, later)

    def test_user_input_after_our_injection_counts(self) -> None:
        # We injected at 10.0-10.1. The operator types at 10.6 (after the grace), then stops.
        spans = [(10.0, 10.1, "eis")]
        events = [(10.0, "input"), (10.8, "idle"), (10.6, "input")]
        r = classify(11.0, started=0.0, last_kind="idle", events=events, spans=spans)
        self.assertAlmostEqual(r.last_user, 10.6)

    def test_continuous_user_input_without_events_is_active(self) -> None:
        # One input event at 10.0, then no idle: the operator is still typing at 14.0.
        r = classify(14.0, started=0.0, last_kind="input", events=[(10.0, "input")], spans=[])
        self.assertEqual(r.state, "active")
        self.assertEqual(r.last_user, 14.0)

    def test_masked_input_inside_our_span_still_counts_when_idle_comes_later(self) -> None:
        # We injected 10.0-11.0 (keys). Then the operator types at 11.8, then stops.
        # idle at 12.0 (0.2 after 11.8): the last input is 11.8, outside the span.
        spans = [(10.0, 11.0, "eis")]
        events = [(10.1, "input"), (12.0, "idle")]
        r = classify(12.5, started=0.0, last_kind="idle", events=events, spans=spans)
        self.assertAlmostEqual(r.last_user, 11.8)

    def test_idle_candidate_inside_span_is_ours(self) -> None:
        # idle at 6.0 comes from our last injection at 5.7-5.8: the candidate 5.8 is ours.
        spans = [(5.7, 5.8, "eis")]
        r = classify(7.0, started=0.0, last_kind="idle", events=[(5.0, "input"), (6.0, "idle")], spans=spans)
        self.assertAlmostEqual(r.last_user, 5.0)

    def test_covered_boundaries(self) -> None:
        spans = [(10.0, 11.0, "eis")]
        self.assertTrue(covered(10.0, spans))
        self.assertTrue(covered(11.0 + INJECT_GRACE_S, spans))
        self.assertFalse(covered(11.0 + INJECT_GRACE_S + 0.01, spans))
        self.assertFalse(covered(9.99, spans))

    def test_remaining_decreases_with_time(self) -> None:
        events = [(10.0, "input"), (10.2, "idle")]
        later = classify(12.0, started=0.0, last_kind="idle", events=events, spans=[])
        self.assertAlmostEqual(later.remaining, RESUME_S - 2.0, places=6)


class ParseSpanTests(unittest.TestCase):
    def test_valid_span(self) -> None:
        self.assertEqual(parse_span(span_line(1.0, 2.5, "eis").rstrip(b"\n")), (1.0, 2.5, "eis"))

    def test_rejects_garbage_and_bad_shapes(self) -> None:
        for raw in [b"", b"not json", b"[]", b'{"k":"other"}', b'{"k":"span","b":"1","e":2}', b'{"k":"span","b":true,"e":2}',
                    b'{"k":"span","b":3,"e":2}', b'{"k":"span","b":1e400,"e":1e400}']:
            self.assertIsNone(parse_span(raw), raw)


class PillTests(unittest.TestCase):
    def test_countdown_then_acting(self) -> None:
        pill = PillTracker()
        seq = [4.2, 3.9, 3.1, 2.4, 1.2, 0.3, 0.0]
        out = [pill.step(remaining=r, waiting=True, manual=False) for r in seq]
        secs = [m[0]["seconds"] for m in out if m and m[0]["kind"] == "takeover"]
        self.assertEqual(secs, [5, 4, 3, 2, 1])  # one message per whole second; 0.3 s still shows 1
        self.assertEqual(out[-1], [ACTING_MESSAGE])
        self.assertEqual(pill.step(remaining=0.0, waiting=False, manual=False), [])

    def test_message_text_and_source(self) -> None:
        m = takeover_message(3)
        self.assertEqual(m, {"kind": "takeover", "seconds": 3, "text": "No input detected \u2014 resuming in 3 s", "source": "takeover"})
        self.assertEqual(ACTING_MESSAGE, {"kind": "status", "state": "acting"})

    def test_no_countdown_when_not_waiting_or_manual(self) -> None:
        pill = PillTracker()
        self.assertEqual(pill.step(remaining=4.0, waiting=False, manual=False), [])
        self.assertEqual(pill.step(remaining=4.0, waiting=True, manual=True), [])

    def test_new_input_restarts_the_countdown(self) -> None:
        pill = PillTracker()
        pill.step(remaining=2.0, waiting=True, manual=False)
        out = pill.step(remaining=5.0, waiting=True, manual=False)
        self.assertEqual(out, [takeover_message(5)])

    def test_sender_is_quiet_without_a_pill(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            PillSender(os.path.join(d, "missing.sock")).send({"kind": "clear"})  # no exception

    def test_sender_delivers_a_datagram(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pill.sock")
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            listener.bind(path)
            try:
                PillSender(path).send(takeover_message(4))
                listener.settimeout(2)
                data, _ = listener.recvfrom(4096)
                self.assertEqual(json.loads(data), takeover_message(4))
            finally:
                listener.close()


class JournalTests(TempState):
    def test_append_then_read(self) -> None:
        self.assertTrue(append_span(1.0, 1.5, "eis", self.paths.journal))
        self.assertTrue(append_span(2.0, 2.0, "repl", self.paths.journal))
        spans = Journal(self.paths.journal).read()
        self.assertEqual(spans, [(1.0, 1.5, "eis"), (2.0, 2.0, "repl")])

    def test_append_fails_soft_without_a_folder(self) -> None:
        self.assertFalse(append_span(1.0, 2.0, "eis", os.path.join(self.dir, "missing", "j")))

    def test_incremental_reads_and_partial_lines(self) -> None:
        j = Journal(self.paths.journal)
        with open(self.paths.journal, "wb") as fh:
            fh.write(span_line(1.0, 1.0, "eis") + b'{"k":"span","b":2')
        self.assertEqual(j.read(), [(1.0, 1.0, "eis")])
        with open(self.paths.journal, "ab") as fh:
            fh.write(b',"e":2.5,"by":"repl"}\n')
        self.assertEqual(j.read(), [(2.0, 2.5, "repl")])
        self.assertEqual(j.read(), [])

    def test_garbage_lines_are_skipped(self) -> None:
        with open(self.paths.journal, "wb") as fh:
            fh.write(b"garbage\n" + span_line(3.0, 3.0, "eis"))
        self.assertEqual(Journal(self.paths.journal).read(), [(3.0, 3.0, "eis")])

    def test_truncation_restarts_from_the_top(self) -> None:
        j = Journal(self.paths.journal)
        with open(self.paths.journal, "wb") as fh:
            fh.write(span_line(1.0, 1.0, "eis") * 3)
        self.assertEqual(len(j.read()), 3)
        with open(self.paths.journal, "wb") as fh:
            fh.write(span_line(9.0, 9.0, "repl"))
        self.assertEqual(j.read(), [(9.0, 9.0, "repl")])

    def test_rotation_moves_a_big_journal_aside(self) -> None:
        j = Journal(self.paths.journal)
        with open(self.paths.journal, "wb") as fh:
            fh.write(span_line(1.0, 1.0, "eis"))
        j.read()
        with open(self.paths.journal, "ab") as fh:
            fh.write(b" " * takeover.JOURNAL_ROTATE_BYTES)
        j.read()  # read to the end first: rotation only moves what has been read
        j.rotate_if_big()
        self.assertTrue(os.path.exists(self.paths.journal + ".1"))
        self.assertFalse(os.path.exists(self.paths.journal))

    def test_first_read_skips_an_old_journal_but_keeps_its_tail(self) -> None:
        with open(self.paths.journal, "wb") as fh:
            fh.write(span_line(0.0, 0.0, "eis") * 2000)  # far more than the keep window
            fh.write(span_line(5.0, 5.0, "repl"))
        spans = Journal(self.paths.journal).read()
        self.assertTrue(spans and spans[-1] == (5.0, 5.0, "repl"))
        self.assertLess(len(spans), 2000)


# ---------------------------------------------------------------------------
# The watcher, driven by hand (no process)
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class WatcherLogicTests(TempState):
    def make(self, start: float = 1000.0) -> tuple[Watcher, FakeClock, list[dict[str, Any]]]:
        clock = FakeClock(start)
        sent: list[dict[str, Any]] = []
        w = Watcher(self.paths, idlewatch="/nonexistent/idlewatch", clock=clock, pill=sent.append)
        w.idle_error = None  # the fake: idlewatch "runs"; events are fed by hand
        w.next_start = float("inf")  # and is never restarted
        return w, clock, sent

    def feed(self, w: Watcher, line: str, now: float) -> None:
        w.add_event_line(line.encode(), now)

    def test_user_input_gives_a_pause_and_a_countdown(self) -> None:
        w, clock, sent = self.make()
        self.feed(w, "1000.5 input", 1000.5)
        self.feed(w, "1000.7 idle", 1000.7)  # the operator stops at 1000.5
        clock.now = 1001.0
        w.handle({"op": "check", "wait": True, "pill": True}, 1001.0)
        w.tick(1001.0)
        self.assertEqual(sent, [takeover_message(5)])  # 4.5 s left: 5 on the pill
        w.handle({"op": "check", "wait": True, "pill": True}, 1002.0)
        w.tick(1002.0)
        self.assertEqual(sent[-1], takeover_message(4))  # 3.5 s left

    def test_countdown_ends_with_acting_after_five_quiet_seconds(self) -> None:
        w, _clock, sent = self.make()
        self.feed(w, "1000.5 input", 1000.5)
        self.feed(w, "1000.7 idle", 1000.7)  # last input 1000.5, no more
        for t in [1001.0, 1002.0, 1003.0, 1004.0, 1005.6, 1005.7]:
            w.handle({"op": "check", "wait": True, "pill": True}, t)
            w.tick(t)
        self.assertEqual(sent[-1], ACTING_MESSAGE)
        self.assertEqual([m["seconds"] for m in sent if m.get("kind") == "takeover"], [5, 4, 3, 2])
        self.assertEqual(sent.count(ACTING_MESSAGE), 1)

    def test_a_run_that_does_not_show_on_the_island_sends_no_countdown(self) -> None:
        # A terminal session's run (no pill flag): the watcher still pauses the run, but tells the island nothing.
        w, _clock, sent = self.make()
        self.feed(w, "1000.5 input", 1000.5)
        self.feed(w, "1000.7 idle", 1000.7)
        for t in [1001.0, 1002.0, 1005.6, 1005.7]:
            w.handle({"op": "check", "wait": True}, t)
            w.tick(t)
        self.assertEqual(sent, [])
        self.assertEqual(w.answer(1001.0)["remaining"] > 0, True, "the pause itself still holds the run")

    def test_manual_pause_sends_no_countdown(self) -> None:
        w, _clock, sent = self.make()
        self.feed(w, "1000.5 input", 1000.5)
        w.handle({"op": "check", "wait": True, "manual": True}, 1001.0)
        w.tick(1001.0)
        self.assertEqual(sent, [])

    def test_check_answer_shape(self) -> None:
        w, _clock, _sent = self.make()
        self.feed(w, "1000.5 idle", 1000.5)
        reply = w.handle({"op": "check"}, 1001.0)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["state"], "idle")
        self.assertAlmostEqual(reply["remaining"], RESUME_S - (1001.0 - 1000.3), places=2)

    def test_ping_and_unknown_ops(self) -> None:
        w, _clock, _sent = self.make()
        self.assertTrue(w.handle({"op": "ping"}, 1.0)["pong"])
        self.assertFalse(w.handle({"op": "nope"}, 1.0)["ok"])
        self.assertFalse(w.handle([1, 2], 1.0)["ok"])

    def test_spans_from_the_journal_make_our_input_invisible(self) -> None:
        w, _clock, _sent = self.make()
        self.feed(w, "1000.5 input", 1000.5)  # our key event
        self.feed(w, "1000.7 idle", 1000.7)
        append_span(1000.4, 1000.6, "repl", self.paths.journal)
        reply = w.handle({"op": "check"}, 1001.0)
        self.assertIsNone(reply["last_user"])
        self.assertEqual(reply["remaining"], 0.0)

    def test_idlewatch_missing_is_reported_not_raised(self) -> None:
        clock = FakeClock(0.0)
        w = Watcher(self.paths, idlewatch=os.path.join(self.dir, "nope"), clock=clock)
        w.start_idlewatch(0.0)
        reply = w.handle({"op": "check"}, 0.0)
        self.assertFalse(reply["ok"])
        self.assertIn("not built", reply["error"])
        self.assertEqual(reply["remaining"], 0.0)

    def test_silent_idlewatch_is_an_error_answer(self) -> None:
        w, _clock, _sent = self.make(start=1000.0)
        reply = w.handle({"op": "check"}, 1010.0)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["state"], "silent")


# ---------------------------------------------------------------------------
# The fake idlewatch as a real process: output, exit, restart
# ---------------------------------------------------------------------------


class IdlewatchProcessTests(TempState):
    def test_events_are_read_from_the_process(self) -> None:
        now = time.time()
        fake = write_fake_idlewatch(self.dir, [f"{now - 0.5:.3f} idle", f"{now - 0.2:.3f} input", "garbage line", "1.0 nonsense"])
        w = Watcher(self.paths, idlewatch=fake)
        w.start_idlewatch(time.time())
        deadline = time.time() + 3
        while len(w.events) < 2 and time.time() < deadline:
            w.poll_idlewatch(time.time())
            time.sleep(0.01)
        self.assertEqual([kind for _t, kind in w.events], ["idle", "input"])
        self.assertEqual(w.last_kind, "input")
        w.stop_idlewatch()

    def test_exit_is_reported_and_restarted_later(self) -> None:
        fake = write_fake_idlewatch(self.dir, ["1.0 idle"], exit_after=True)
        w = Watcher(self.paths, idlewatch=fake)
        w.start_idlewatch(100.0)
        deadline = time.time() + 3
        while w.proc is not None and time.time() < deadline:
            w.poll_idlewatch(100.0)
            time.sleep(0.01)
        self.assertIsNone(w.proc)
        self.assertIn("exited (status 4)", w.idle_error or "")
        self.assertEqual(w.next_start, 100.0 + takeover.RESTART_S)
        w.poll_idlewatch(100.0 + takeover.RESTART_S)  # restarts (and exits again, fine)
        self.assertIsNotNone(w.proc)
        w.stop_idlewatch()


# ---------------------------------------------------------------------------
# The daemon: socket, ensure, lock, clean exit
# ---------------------------------------------------------------------------


class DaemonTests(TempState):
    def start_daemon(self, events: list[str], exit_after: bool = False, idle_exit: float = 60.0) -> subprocess.Popen[bytes]:
        fake = write_fake_idlewatch(self.dir, events, exit_after=exit_after)
        return subprocess.Popen(
            [sys.executable, os.path.join(HERE, "takeover.py"), "serve", "--state-dir", self.dir, "--idlewatch", fake, "--idle-exit", str(idle_exit)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def wait_for_ping(self, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: Exception | None = None
        while time.time() < deadline:
            try:
                return takeover.request(self.paths.socket, {"op": "ping"}, timeout=0.5)
            except (OSError, ValueError) as exc:
                last = exc
                time.sleep(0.05)
        raise AssertionError(f"no ping: {last}")

    def test_serve_answers_and_stops_cleanly_on_sigterm(self) -> None:
        now = time.time()
        proc = self.start_daemon([f"{now:.3f} idle"])
        try:
            ping = self.wait_for_ping()
            self.assertTrue(ping["ok"])
            self.assertEqual(ping["idlewatch"], "running")
            reply = takeover.request(self.paths.socket, {"op": "check"})
            self.assertTrue(reply["ok"])
            self.assertIn(reply["state"], ("idle", "active"))
            self.assertIsInstance(reply["remaining"], (int, float))
            status = takeover.request(self.paths.socket, {"op": "status"})
            self.assertEqual(status["spans"], 0)
            self.assertFalse(takeover.request(self.paths.socket, {"op": "bogus"})["ok"])
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(self.paths.socket), "the socket is removed on exit")

    def test_a_span_written_before_a_query_counts_at_once(self) -> None:
        now = time.time()
        proc = self.start_daemon([f"{now - 0.3:.3f} input"])
        try:
            self.wait_for_ping()
            before = takeover.request(self.paths.socket, {"op": "check"})
            self.assertGreater(before["remaining"], 0, "the input was the operator's: pause")
            # The REPL writes a span for its own input, then asks: the answer must already know.
            append_span(now - 0.35, time.time() + 10, "repl", self.paths.journal)
            after = takeover.request(self.paths.socket, {"op": "check"})
            self.assertEqual(after["remaining"], 0.0)
            self.assertIsNone(after["last_user"])
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)

    def test_ensure_starts_once_and_reuses_the_running_watcher(self) -> None:
        now = time.time()
        fake = write_fake_idlewatch(self.dir, [f"{now:.3f} idle"])
        first = takeover.ensure(self.paths, idlewatch=fake, timeout=10)
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["started"])
        try:
            second = takeover.ensure(self.paths, idlewatch=fake, timeout=10)
            self.assertTrue(second["ok"])
            self.assertFalse(second["started"])
        finally:
            pid = takeover.request(self.paths.socket, {"op": "ping"})["pid"]
            os.kill(pid, signal.SIGTERM)
            self._wait_gone(pid)

    def test_a_second_watcher_refuses_the_lock(self) -> None:
        now = time.time()
        proc = self.start_daemon([f"{now:.3f} idle"])
        try:
            self.wait_for_ping()
            other = subprocess.run(
                [sys.executable, os.path.join(HERE, "takeover.py"), "serve", "--state-dir", self.dir, "--idlewatch", "/nonexistent"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(other.returncode, 3, other.stderr)
            self.assertIn("lock held", other.stderr)
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)

    def test_ensure_reports_a_missing_idlewatch_as_running_with_the_reason(self) -> None:
        result = takeover.ensure(self.paths, idlewatch=os.path.join(self.dir, "absent"), timeout=10)
        try:
            self.assertTrue(result["ok"], result)
            self.assertIn("not built", result["idlewatch"])
        finally:
            pid = takeover.request(self.paths.socket, {"op": "ping"})["pid"]
            os.kill(pid, signal.SIGTERM)
            self._wait_gone(pid)

    def test_ensure_fails_soft_without_a_folder(self) -> None:
        bad = Paths(os.path.join(self.dir, "file-not-dir"))
        with open(bad.state_dir, "w") as fh:
            fh.write("x")
        result = takeover.ensure(bad, idlewatch="/nonexistent", timeout=1)
        self.assertFalse(result["ok"])
        self.assertIn("error", result)

    def _wait_gone(self, pid: int) -> None:
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.05)


class PrivateDirTests(TempState):
    def test_ensure_private_dir_sets_mode_0700(self) -> None:
        target = os.path.join(self.dir, "sub")
        takeover.ensure_private_dir(target)
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o700)

    def test_ensure_private_dir_refuses_a_file(self) -> None:
        target = os.path.join(self.dir, "f")
        with open(target, "w"):
            pass
        with self.assertRaises(OSError):
            takeover.ensure_private_dir(target)


if __name__ == "__main__":
    unittest.main()
