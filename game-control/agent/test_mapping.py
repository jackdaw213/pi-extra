"""The mapping from Pi's events to pill messages (mapping.py). Pure: no sockets, no processes."""

import unittest

import mapping as m


class ClipTests(unittest.TestCase):
    def test_keeps_the_last_characters(self):
        self.assertEqual(m.clip_text("abcdef", 3), "def")

    def test_drops_carriage_returns_and_control_characters(self):
        self.assertEqual(m.clip_text("a\r\x01b\x7fc", 10), "abc")


class ToolSummaryTests(unittest.TestCase):
    def test_desktop_script_names_its_windows(self):
        self.assertEqual(m.tool_summary("desktop_script", {"windows": ["KCalc", "Dolphin"]}), "desktop_script: KCalc, Dolphin")

    def test_bash_shows_the_first_command_line(self):
        self.assertEqual(m.tool_summary("bash", {"command": "ls /tmp\nrm x"}), "bash: ls /tmp")

    def test_a_path_argument_is_shown(self):
        self.assertEqual(m.tool_summary("read", {"path": "/tmp/a.txt"}), "read: /tmp/a.txt")

    def test_an_unknown_shape_gives_the_tool_name(self):
        self.assertEqual(m.tool_summary("mcp__bladebro__see", None), "mcp__bladebro__see")


class DesktopStepTests(unittest.TestCase):
    def test_the_last_log_line_is_the_step(self):
        text = "ok (12 ms)\nvalue: 1\nlogs:\nstep one\nstep two"
        self.assertEqual(m.desktop_step(text, False), "step two")

    def test_no_logs_gives_done(self):
        self.assertEqual(m.desktop_step("ok (5 ms)\nvalue: 1", False), "desktop_script done")

    def test_an_error_gives_its_first_line(self):
        self.assertEqual(m.desktop_step("ERROR: window not in allow-list: Zen\nhint: x", True), "desktop_script failed: ERROR: window not in allow-list: Zen")

    def test_result_text_joins_text_blocks_only(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "image", "data": "x"}, {"type": "text", "text": "b"}]}
        self.assertEqual(m.result_text(result), "a\nb")


class PillForEventTests(unittest.TestCase):
    def test_agent_start_shows_thinking(self):
        messages, notes = m.pill_for_event({"type": "agent_start"}, None, False)
        self.assertEqual(messages, [{"kind": "status", "state": "thinking"}])
        self.assertEqual(notes, {})

    def test_text_and_thinking_deltas_go_to_their_kinds(self):
        run = m.Run(question="q", source="cli")
        text_msgs, _ = m.pill_for_event({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "4"}}, run, False)
        think_msgs, _ = m.pill_for_event({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "hmm"}}, run, False)
        self.assertEqual(text_msgs, [{"kind": "text", "text": "4"}])
        self.assertEqual(think_msgs, [{"kind": "thinking", "text": "hmm"}])
        self.assertEqual(run.answer, "4", "only the text is the answer")

    def test_a_tool_start_acts_and_records_the_tool(self):
        messages, notes = m.pill_for_event({"type": "tool_execution_start", "toolName": "bash", "args": {"command": "ls"}}, None, False)
        self.assertEqual(messages, [{"kind": "status", "state": "acting"}, {"kind": "step", "text": "bash: ls"}])
        self.assertEqual(notes, {"tool": "bash"})

    def test_paused_keeps_the_status(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_start", "toolName": "bash", "args": {}}, None, True)
        self.assertEqual(messages, [{"kind": "step", "text": "bash"}])

    def test_a_tool_end_reports_done_or_failed(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolName": "read", "isError": True}, None, False)
        self.assertEqual(messages[0], {"kind": "step", "text": "read failed"})
        self.assertEqual(messages[1], {"kind": "status", "state": "thinking"})

    def test_an_error_message_is_noted(self):
        messages, notes = m.pill_for_event({"type": "agent_end", "messages": [{"role": "assistant", "stopReason": "error", "errorMessage": "boom"}]}, None, False)
        self.assertEqual(messages, [])
        self.assertEqual(notes, {"error": "boom"})

    def test_settled_reports_aborted(self):
        _, notes = m.pill_for_event({"type": "agent_settled", "aborted": True}, None, False)
        self.assertEqual(notes, {"aborted": True})

    def test_unknown_events_give_nothing(self):
        self.assertEqual(m.pill_for_event({"type": "queue_update"}, None, False), ([], {}))

    def test_settle_state(self):
        self.assertEqual(m.settle_state(False, None), "done")
        self.assertEqual(m.settle_state(True, None), "stopped")
        self.assertEqual(m.settle_state(False, "boom"), "error")
        self.assertEqual(m.settle_state(True, "boom"), "stopped")


class AssistantErrorTests(unittest.TestCase):
    def test_the_last_assistant_message_decides(self):
        self.assertIsNone(m.assistant_error([{"role": "assistant", "stopReason": "error", "errorMessage": "x"}, {"role": "assistant", "stopReason": "stop"}]))
        self.assertIsNone(m.assistant_error(None))


if __name__ == "__main__":
    unittest.main()
