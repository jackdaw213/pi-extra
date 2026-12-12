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


class KdeAgentStepTests(unittest.TestCase):
    """WP3b: a kde-agent call in bash shows as a human step, and a successful one adds no step line."""

    def test_the_commands_read_as_plain_steps(self):
        import mapping as m
        self.assertEqual(m.kde_agent_step('kde-agent search "building a nether portal" -n 5 --show'),
                         "Searching videos for building a nether portal")
        self.assertEqual(m.kde_agent_step("kde-agent pip choose 2"), "Opening picture-in-picture")
        self.assertEqual(m.kde_agent_step("kde-agent pip corner tl"), "Moving picture-in-picture")
        self.assertEqual(m.kde_agent_step("/home/x/bin/kde-agent remember 'bottom right'"), "Remembering a fact")
        self.assertIsNone(m.kde_agent_step("ls -la"))

    def test_the_bash_step_text_is_the_human_one(self):
        import mapping as m
        self.assertEqual(m.tool_summary("bash", {"command": "kde-agent pip close"}), "Closing picture-in-picture")
        self.assertEqual(m.tool_summary("bash", {"command": "ls -la\nmore"}), "bash: ls -la")

    def test_a_successful_kde_agent_call_adds_no_end_line_and_a_failed_one_says_why(self):
        import mapping as m
        ok = {"content": [{"type": "text", "text": "kde-agent: playing"}]}
        self.assertEqual(m.tool_end_step("bash", {"command": "kde-agent pip choose 9"}, ok, False), "")
        failed = {"content": [{"type": "text", "text": "kde-agent: no card 9 (the pill shows 5)"}]}
        self.assertEqual(m.tool_end_step("bash", {"command": "kde-agent pip choose 9"}, failed, True), "Failed: kde-agent: no card 9 (the pill shows 5)")
        self.assertEqual(m.tool_end_step("bash", {"command": "ls"}, ok, False), "bash done")


class ToolArgsFromStartTests(unittest.TestCase):
    """The end step of a tool call is labelled from the start event's args (the end event may have none)."""

    def test_the_end_without_args_uses_the_start_args(self):
        import mapping as m
        run = m.Run(question="q", source="pill")
        start = {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash", "args": {"command": "kde-agent pip choose 9"}}
        messages, _ = m.pill_for_event(start, run, False)
        self.assertEqual(messages[-1]["text"], "Opening picture-in-picture")
        end = {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash", "isError": True,
               "result": {"content": [{"type": "text", "text": "kde-agent: no card 9"}]}}
        messages, _ = m.pill_for_event(end, run, False)
        self.assertEqual([x for x in messages if x["kind"] == "step"], [{"kind": "step", "text": "Failed: kde-agent: no card 9"}])
        self.assertNotIn("c1", run.tool_args, "the call's args are forgotten after its end")

    def test_a_successful_kde_agent_end_stays_quiet_without_args_too(self):
        import mapping as m
        run = m.Run(question="q", source="pill")
        m.pill_for_event({"type": "tool_execution_start", "toolCallId": "c2", "toolName": "bash", "args": {"command": "kde-agent cards --clear"}}, run, False)
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolCallId": "c2", "toolName": "bash", "isError": False, "result": {"content": []}}, run, False)
        self.assertEqual([x for x in messages if x["kind"] == "step"], [])

    def test_an_unknown_end_without_a_start_keeps_the_plain_line(self):
        import mapping as m
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolCallId": "zz", "toolName": "bash", "isError": False}, m.Run(question="q", source="pill"), False)
        self.assertEqual(messages[0]["text"], "bash done")
