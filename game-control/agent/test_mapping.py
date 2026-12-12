"""The mapping from Pi's events to pill messages (mapping.py). Pure: no sockets, no processes."""

import unittest

import mapping as m


class ClipTests(unittest.TestCase):
    def test_keeps_the_last_characters(self):
        self.assertEqual(m.clip_text("abcdef", 3), "def")

    def test_drops_carriage_returns_and_control_characters(self):
        self.assertEqual(m.clip_text("a\r\x01b\x7fc", 10), "abc")


class ToolLabelTests(unittest.TestCase):
    """Design section 2: the short action label of each tool call. The table is the same as pill.ts's."""

    def test_host_run_opens_the_program_with_its_friendly_name(self):
        self.assertEqual(m.tool_label("bash", {"command": "host-run dolphin /tmp"}), "Open Dolphin")
        self.assertEqual(m.tool_label("bash", {"command": "host-run kcalc"}), "Open KCalc")
        self.assertEqual(m.tool_label("bash", {"command": "host-run systemsettings"}), "Open System Settings")
        self.assertEqual(m.tool_label("bash", {"command": "/home/x/bin/host-run zen-browser"}), "Open Zen Browser")
        self.assertEqual(m.tool_label("bash", {"command": "host-run gimp"}), "Open gimp", "an unknown program is named as it is")

    def test_known_commands_have_their_labels(self):
        cases = {
            'yt-dlp "ytsearch5:nether portal" --dump-json': "Searching videos",
            "mv a.txt b.txt": "Rename file",
            "mkdir -p folder4": "Create folder",
            "find ~ -name x": "Looking at files",
            "ls -la /tmp": "Looking at files",
            "grep -r foo .": "Looking at files",
            "make build": "Running a command",
            "": "Running a command",
        }
        for command, label in cases.items():
            self.assertEqual(m.tool_label("bash", {"command": command}), label, command)

    def test_the_first_known_segment_of_a_chain_gives_the_label(self):
        self.assertEqual(m.tool_label("bash", {"command": "cd /tmp && mkdir folder4"}), "Create folder")
        self.assertEqual(m.tool_label("bash", {"command": "make && host-run dolphin"}), "Open Dolphin")
        self.assertEqual(m.tool_label("bash", {"command": "ls | grep x"}), "Looking at files")

    def test_file_tools_name_the_file_by_its_base_name(self):
        self.assertEqual(m.tool_label("read", {"path": "/home/a/notes.txt"}), "Reading notes.txt")
        self.assertEqual(m.tool_label("edit", {"path": "/home/a/x/config.json"}), "Editing config.json")
        self.assertEqual(m.tool_label("write", {"path": "/tmp/out.md"}), "Writing out.md")
        self.assertEqual(m.tool_label("read", {}), "Reading a file")

    def test_search_tools_say_searching_files(self):
        self.assertEqual(m.tool_label("grep", {"pattern": "x"}), "Searching files")
        self.assertEqual(m.tool_label("find", {"path": "/tmp"}), "Searching files")

    def test_bladebro_opens_the_site_reads_the_page_or_clicks_the_name(self):
        self.assertEqual(m.tool_label("mcp__bladebro__act", {"url": "https://www.youtube.com/results?q=x"}), "Opening youtube.com")
        self.assertEqual(m.tool_label("mcp__bladebro__see", {"url": "https://wiki.example.org/a"}), "Opening wiki.example.org")
        self.assertEqual(m.tool_label("mcp__bladebro__see", {}), "Reading the page")
        self.assertEqual(m.tool_label("mcp__bladebro__act", {"action": "click", "label": "Accept all"}), "Clicking Accept all")
        self.assertEqual(m.tool_label("mcp__bladebro__act", {"text": "Next"}), "Clicking Next")
        self.assertEqual(m.tool_label("mcp__bladebro__act", {"action": "type", "label": "Search"}), "Using the browser")
        self.assertEqual(m.tool_label("mcp__bladebro__run", {"steps": []}), "Using the browser")

    def test_desktop_script_is_its_label_argument_or_the_desktop(self):
        self.assertEqual(m.tool_label("desktop_script", {"label": "Create folder folder4", "code": "..."}), "Create folder folder4")
        self.assertEqual(m.tool_label("desktop_script", {"label": "   ", "code": "..."}), "Using the desktop")
        self.assertEqual(m.tool_label("desktop_script", {"windows": ["KCalc"]}), "Using the desktop")

    def test_an_unknown_tool_gives_its_name(self):
        self.assertEqual(m.tool_label("web_fetch", None), "web_fetch")
        self.assertEqual(m.tool_label("mcp__bladebro__state", None), "Using the browser", "bladebro's other tools share the browser label")

    def test_a_long_label_is_clipped(self):
        self.assertLessEqual(len(m.tool_label("bash", {"command": "host-run " + "x" * 500})), m.LABEL_CHARS)


class SiteHostTests(unittest.TestCase):
    def test_the_host_without_www(self):
        self.assertEqual(m.site_host("https://www.reddit.com/r/x"), "reddit.com")
        self.assertEqual(m.site_host("http://localhost:8080/a"), "localhost")
        self.assertEqual(m.site_host("not a url"), "")
        self.assertEqual(m.site_host(None), "")


class ToolEndTests(unittest.TestCase):
    def test_a_successful_tool_adds_no_end_step(self):
        ok = {"content": [{"type": "text", "text": "fine"}]}
        self.assertEqual(m.tool_end_step("read", {"path": "/a/b.txt"}, ok, False), "")
        self.assertEqual(m.tool_end_step("desktop_script", {"label": "Save"}, ok, False), "")

    def test_a_failed_file_tool_says_which_step_failed(self):
        self.assertEqual(m.tool_end_step("read", {"path": "/a/b.txt"}, None, True), "Reading b.txt failed")

    def test_a_failed_desktop_script_gives_its_first_error_line(self):
        err = {"content": [{"type": "text", "text": "ERROR: window not in allow-list: Zen\nhint: x"}]}
        self.assertEqual(m.tool_end_step("desktop_script", {}, err, True), "Failed: ERROR: window not in allow-list: Zen")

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
        self.assertEqual(messages, [{"kind": "status", "state": "acting"}, {"kind": "step", "text": "Looking at files"}])
        self.assertEqual(notes, {"tool": "bash"})

    def test_paused_keeps_the_status(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_start", "toolName": "bash", "args": {}}, None, True)
        self.assertEqual(messages, [{"kind": "step", "text": "bash"}])

    def test_a_tool_end_reports_done_or_failed(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolName": "read", "isError": True}, None, False)
        self.assertEqual(messages[0], {"kind": "step", "text": "Reading a file failed"})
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
        self.assertEqual(m.tool_label("bash", {"command": "kde-agent pip close"}), "Closing picture-in-picture")
        self.assertEqual(m.tool_label("bash", {"command": "ls -la\nmore"}), "Looking at files")

    def test_a_successful_kde_agent_call_adds_no_end_line_and_a_failed_one_says_why(self):
        import mapping as m
        ok = {"content": [{"type": "text", "text": "kde-agent: playing"}]}
        self.assertEqual(m.tool_end_step("bash", {"command": "kde-agent pip choose 9"}, ok, False), "")
        failed = {"content": [{"type": "text", "text": "kde-agent: no card 9 (the pill shows 5)"}]}
        self.assertEqual(m.tool_end_step("bash", {"command": "kde-agent pip choose 9"}, failed, True), "Failed: kde-agent: no card 9 (the pill shows 5)")
        self.assertEqual(m.tool_end_step("bash", {"command": "ls"}, ok, False), "", "a successful command adds no end line")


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

    def test_an_unknown_successful_end_adds_no_step_and_a_failed_one_says_so(self):
        import mapping as m
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolCallId": "zz", "toolName": "bash", "isError": False}, m.Run(question="q", source="pill"), False)
        self.assertEqual([x for x in messages if x["kind"] == "step"], [])
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolCallId": "zy", "toolName": "bash", "isError": True}, m.Run(question="q", source="pill"), False)
        self.assertEqual([x for x in messages if x["kind"] == "step"], [{"kind": "step", "text": "bash failed"}])
