"""The mapping from Pi's events to pill messages (mapping.py). Pure: no sockets, no processes."""

import json
import os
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
            "mv a.txt b.txt": "Renaming a.txt to b.txt",
            "mkdir -p folder4": "Creating folder folder4",
            "find ~ -name x": "Finding files in ~",
            "ls -la /tmp": "Listing files in tmp",
            "grep -r foo .": 'Searching for "foo" in files',
            "make build": "Running make build",
            "": "Running a command",
        }
        for command, label in cases.items():
            self.assertEqual(m.tool_label("bash", {"command": command}), label, command)

    def test_the_first_known_segment_of_a_chain_gives_the_label(self):
        self.assertEqual(m.tool_label("bash", {"command": "cd /tmp && mkdir folder4"}), "Creating folder folder4")
        self.assertEqual(m.tool_label("bash", {"command": "make && host-run dolphin"}), "Running make", "the first meaningful segment")
        self.assertEqual(m.tool_label("bash", {"command": "ls | grep x"}), "Listing files in this folder")

    def test_file_tools_name_the_file_by_its_base_name(self):
        self.assertEqual(m.tool_label("read", {"path": "/home/a/notes.txt"}), "Reading notes.txt (a/)")
        self.assertEqual(m.tool_label("edit", {"path": "/home/a/x/config.json"}), "Editing config.json (x/)")
        self.assertEqual(m.tool_label("write", {"path": "/tmp/out.md"}), "Writing out.md (tmp/)")
        self.assertEqual(m.tool_label("read", {"path": "pics/photo.png"}), "Looking at image photo.png (pics/)")
        self.assertEqual(m.tool_label("read", {}), "Reading a file")

    def test_search_tools_say_searching_files(self):
        self.assertEqual(m.tool_label("grep", {"pattern": "x"}), 'Searching for "x" in files')
        self.assertEqual(m.tool_label("find", {"path": "/tmp"}), "Finding files in tmp")
        self.assertEqual(m.tool_label("grep", {"path": "src/"}), "Searching files", "no pattern")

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
        self.assertEqual(m.tool_label("desktop_script", {"windows": ["KCalc"]}), "Working in KCalc")
        self.assertEqual(m.tool_label("desktop_script", {"label": "Save note", "windows": ["Kate"]}), "Save note")

    def test_an_unknown_tool_gives_its_name(self):
        self.assertEqual(m.tool_label("web_fetch", None), "Web fetch")
        self.assertEqual(m.tool_label("get_subagent_result", {"agent_id": "explore-2"}), "Waiting for helper explore-2")
        self.assertEqual(m.tool_label("mcp__bladebro__state", None), "Using the browser", "bladebro's other tools share the browser label")

    def test_a_long_label_is_clipped(self):
        self.assertLessEqual(len(m.tool_label("bash", {"command": "host-run " + "x" * 500})), m.LABEL_CHARS)


class LabelRuleTests(unittest.TestCase):
    """The label rules of design section 2, one group per kind of step (the same rules as pill.ts)."""

    def test_a_bash_step_says_what_the_command_does_and_on_what(self):
        self.assertEqual(m.bash_label("cd /tmp && mkdir folder4"), "Creating folder folder4", "cd is skipped")
        self.assertEqual(m.bash_label("cd /x"), "Running a command", "nothing meaningful is left")
        self.assertEqual(m.bash_label("make build"), "Running make build")
        self.assertEqual(m.bash_label("make"), "Running make")

    def test_bash_skips_echo_environment_assignments_sudo_timeout_and_redirections(self):
        self.assertEqual(m.bash_label("echo start; cat notes.txt"), "Reading notes.txt")
        self.assertEqual(m.bash_label("FOO=1 BAR=2 make test"), "Running make test")
        self.assertEqual(m.bash_label("sudo -u root systemctl restart x"), "Checking services")
        self.assertEqual(m.bash_label("timeout -s KILL 10s make build"), "Running make build")
        self.assertEqual(m.bash_label("timeout 5 sleep 5"), "Waiting")
        self.assertEqual(m.bash_label("ls 2>&1 | grep x"), "Listing files in this folder")
        self.assertEqual(m.bash_label("ls > out.txt"), "Listing files in this folder")
        self.assertEqual(m.bash_label("git -C /x/y log --oneline"), "Reading git history")

    def test_bash_files_folders_and_search(self):
        self.assertEqual(m.bash_label("ls -la /home/a/kde-agent/overlay/"), "Listing files in overlay/ (kde-agent/)")
        self.assertEqual(m.bash_label("cat -n /x/y/z.md | head -20"), "Reading z.md (y/)")
        self.assertEqual(m.bash_label("head -n 5 notes/a.md"), "Reading a.md (notes/)")
        self.assertEqual(m.bash_label("grep -rn 'needle here' src/"), 'Searching for "needle here" in src/')
        self.assertEqual(m.bash_label("rg needle"), 'Searching for "needle" in files')
        self.assertEqual(m.bash_label("fd -e py . src/"), "Finding files in src/")
        self.assertEqual(m.bash_label("mv /x/a.txt /y/b.txt"), "Renaming a.txt (x/) to b.txt (y/)")
        self.assertEqual(m.bash_label("mv a b c dir/"), "Moving files to dir/")
        self.assertEqual(m.bash_label("cp -r src/ backup/"), "Copying src/ to backup/")
        self.assertEqual(m.bash_label("rm x"), "Deleting x")
        self.assertEqual(m.bash_label("rm -rf a b c"), "Deleting 3 items")
        self.assertEqual(m.bash_label("touch notes/new.md"), "Creating file new.md (notes/)")

    def test_bash_git_tests_packages_and_scripts(self):
        self.assertEqual(m.bash_label("git status"), "Checking git status")
        self.assertEqual(m.bash_label("git diff HEAD~1"), "Comparing changes")
        self.assertEqual(m.bash_label("git add -A"), "Staging changes")
        self.assertEqual(m.bash_label("git commit -m msg"), "Committing changes")
        self.assertEqual(m.bash_label("git worktree add ../x"), "Managing git worktrees")
        self.assertEqual(m.bash_label("git merge gc-island2"), "Merging branches")
        self.assertEqual(m.bash_label("git checkout main"), "Running git checkout")
        self.assertEqual(m.bash_label("npm test"), "Running the tests")
        self.assertEqual(m.bash_label("pytest -q"), "Running the tests")
        self.assertEqual(m.bash_label("node --test test/pill.test.mjs"), "Running the tests")
        self.assertEqual(m.bash_label("python3 -m unittest discover -s overlay"), "Running the tests")
        self.assertEqual(m.bash_label("npm install"), "Installing packages")
        self.assertEqual(m.bash_label("python3 agent/fake_pi.py --x"), "Running fake_pi.py")
        self.assertEqual(m.bash_label("node -e 'console.log(1)'"), "Running a script")

    def test_bash_network_and_system(self):
        self.assertEqual(m.bash_label("curl -s https://www.example.com/a?b=c"), "Fetching example.com")
        self.assertEqual(m.bash_label("wget http://files.example.org:8080/x.zip"), "Fetching files.example.org")
        self.assertEqual(m.bash_label("ssh -p 2222 pi@box.local"), "Connecting to box.local")
        self.assertEqual(m.bash_label("journalctl -b -p err"), "Reading system logs")
        self.assertEqual(m.bash_label("pgrep -af overlay"), "Checking processes")
        self.assertEqual(m.bash_label("du -sh ~/Pictures"), "Checking disk space")

    def test_file_tools_name_the_folder_in_brackets_and_images_as_images(self):
        self.assertEqual(m.tool_label("read", {"path": "pics/photo.png"}), "Looking at image photo.png (pics/)")
        self.assertEqual(m.tool_label("edit", {"path": "pics/photo.JPEG"}), "Looking at image photo.JPEG (pics/)")
        self.assertEqual(m.tool_label("edit", {"path": "mapping.py"}), "Editing mapping.py", "no parent for a bare name")
        self.assertEqual(m.tool_label("read", {"path": "/"}), "Reading /")
        self.assertEqual(m.tool_label("read", {"path": "."}), "Reading a file", "a path that names nothing")
        self.assertEqual(m.tool_label("write", {}), "Writing a file")

    def test_search_and_list_tools(self):
        self.assertEqual(
            m.tool_label("grep", {"pattern": "a very long pattern that goes past the limit", "path": "src/"}),
            'Searching for "a very long pattern that" in src/',
        )
        self.assertEqual(m.tool_label("grep", {"pattern": "x", "path": "/home/a/kde-agent/overlay/scene.py"}), 'Searching for "x" in scene.py (overlay/)')
        self.assertEqual(m.tool_label("find", {"pattern": "*.ts", "path": "dir/"}), 'Finding files "*.ts" in dir/')
        self.assertEqual(m.tool_label("find", {"pattern": "*.ts"}), 'Finding files "*.ts" in this folder')
        self.assertEqual(m.tool_label("ls", {"path": "dir/"}), "Listing dir/")
        self.assertEqual(m.tool_label("ls", {}), "Listing files")

    def test_the_other_tools(self):
        self.assertEqual(m.tool_label("desktop_script", {"windows": []}), "Using the desktop")
        self.assertEqual(m.tool_label("Agent", {"description": "Check the logs", "prompt": "x"}), "Starting helper: Check the logs")
        self.assertEqual(m.tool_label("Agent", {"prompt": "x"}), "Starting a helper")
        self.assertEqual(m.tool_label("steer_subagent", {"agent_id": "x", "message": "y"}), "Steering a helper")
        self.assertEqual(m.tool_label("list_subagents", {}), "Checking helpers")
        self.assertEqual(m.tool_label("SubagentWorkflow", {}), "Running a workflow")
        self.assertEqual(m.tool_label("mcp__pi__codemode", {}), "Running a tool script")
        self.assertEqual(m.tool_label("mcp__pi__todo", {}), "Updating the task list")
        self.assertEqual(m.tool_label("ask_user_question", {}), "Asking you a question")
        self.assertEqual(m.tool_label("web_search", {"query": "nether portal guide"}), "Searching the web: nether portal guide")
        self.assertEqual(m.tool_label("web_search", {"queries": ["one", "two"]}), "Searching the web: one")
        self.assertEqual(m.tool_label("fetch_content", {"url": "https://www.reddit.com/r/minecraft"}), "Reading reddit.com")
        self.assertEqual(m.tool_label("fetch_content", {"urls": ["https://example.com/a"]}), "Reading example.com")
        self.assertEqual(m.tool_label("web_extract", {}), "Reading a page")

    def test_an_unknown_tool_name_reads_as_words(self):
        self.assertEqual(m.tool_label("get_subagent_result", None), "Waiting for a helper")
        self.assertEqual(m.tool_label("mcp__other__do_thing", {}), "Do thing")
        self.assertEqual(m.tool_label("SomeCamelTool", {}), "Some camel tool")
        self.assertEqual(m.tool_label("", {}), "Using a tool")

    def test_a_label_is_at_most_label_chars_whatever_the_input(self):
        long = "x" * 500
        for name, args in [
            ("bash", {"command": f"make {long}"}),
            ("bash", {"command": f"mv {long}.txt {long}.txt"}),
            ("bash", {"command": f'grep "{long}" {long}/{long}.txt'}),
            ("read", {"path": f"{long}/{long}.png"}),
            ("web_search", {"query": long}),
            ("desktop_script", {"label": long}),
            ("Agent", {"description": long}),
        ]:
            self.assertLessEqual(len(m.tool_label(name, args)), m.LABEL_CHARS, name)

    def test_the_shared_cases_give_the_labels_of_pill_ts(self):
        """test/tool-labels.json: the same rows as test/pill.test.mjs reads. Both must give the same label."""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test", "tool-labels.json")
        with open(path, encoding="utf-8") as handle:
            rows = json.load(handle)
        self.assertGreater(len(rows), 100)
        for row in rows:
            self.assertEqual(m.tool_label(row["tool"], row["args"]), row["label"], f'{row["tool"]} {row["args"]}')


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
        self.assertEqual(m.tool_end_step("read", {"path": "/a/b.txt"}, None, True), "Reading b.txt (a/) failed")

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
        self.assertEqual(messages, [{"kind": "status", "state": "acting"}, {"kind": "step", "text": "Listing files in this folder", "tool": True}])
        self.assertEqual(notes, {"tool": "bash"})

    def test_paused_keeps_the_status(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_start", "toolName": "bash", "args": {}}, None, True)
        self.assertEqual(messages, [{"kind": "step", "text": "Running a command", "tool": True}])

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
        self.assertEqual(m.kde_agent_step("kde-agent pip size bigger"), "Resizing picture-in-picture")
        self.assertEqual(m.kde_agent_step("/home/x/bin/kde-agent remember 'bottom right'"), "Remembering a fact")
        self.assertIsNone(m.kde_agent_step("ls -la"))

    def test_the_screenshot_steps_say_what_happens(self):
        import mapping as m
        self.assertEqual(m.kde_agent_step("kde-agent shot"), "Taking a screenshot")
        self.assertEqual(m.tool_label("bash", {"command": "kde-agent shot --monitor"}), "Taking a screenshot")
        # A file in the shots folder is the screen: the read says so. Other files and other tools keep their own labels.
        self.assertEqual(m.tool_label("read", {"path": "/tmp/kde-agent/shots/press-1797151230109.jpg"}), "Looking at the screen")
        self.assertEqual(m.tool_label("read", {"path": "./shots/shot-5.png"}), "Looking at the screen")
        self.assertEqual(m.tool_label("read", {"path": "/tmp/shots-old/a.jpg"}), "Looking at image a.jpg (shots-old/)")
        self.assertEqual(m.tool_label("read", {"path": "/x/shots/deep/a.jpg"}), "Looking at image a.jpg (deep/)", "only the shots folder itself")
        self.assertEqual(m.tool_label("edit", {"path": "/tmp/kde-agent/shots/notes.txt"}), "Editing notes.txt (shots/)", "an edit is not a look")

    def test_the_screenshot_tool_is_looking_at_the_screen(self):
        import mapping as m
        self.assertEqual(m.tool_label("screenshot", {"mode": "monitor"}), "Looking at the screen")
        self.assertEqual(m.tool_label("screenshot", None), "Looking at the screen")

    def test_the_bash_step_text_is_the_human_one(self):
        import mapping as m
        self.assertEqual(m.tool_label("bash", {"command": "kde-agent pip close"}), "Closing picture-in-picture")
        self.assertEqual(m.tool_label("bash", {"command": "ls -la\nmore"}), "Listing files in this folder")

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
        self.assertEqual([x for x in messages if x["kind"] == "step"], [{"kind": "step", "text": "Running a command failed"}])


class RemarkTests(unittest.TestCase):
    """The remark: the text an assistant message writes before its tool call. Shown under the island's headline."""

    def test_a_message_with_text_and_a_tool_call_is_a_remark(self):
        message = {"role": "assistant", "content": [{"type": "text", "text": "The stream failed, I try again."}, {"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}]}
        messages, notes = m.pill_for_event({"type": "message_end", "message": message}, None, False)
        self.assertEqual(messages, [{"kind": "remark", "text": "The stream failed, I try again."}])
        self.assertEqual(notes, {})

    def test_the_final_answer_gives_no_remark(self):
        message = {"role": "assistant", "content": [{"type": "text", "text": "Four."}], "stopReason": "stop"}
        self.assertEqual(m.pill_for_event({"type": "message_end", "message": message}, None, False), ([], {}))

    def test_a_tool_call_with_no_text_gives_no_remark(self):
        message = {"role": "assistant", "content": [{"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}]}
        self.assertEqual(m.pill_for_event({"type": "message_end", "message": message}, None, False), ([], {}))

    def test_thinking_is_not_part_of_the_remark(self):
        message = {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "the stream may have failed"},
            {"type": "text", "text": "Trying again."},
            {"type": "toolCall", "id": "t", "name": "read", "arguments": {"path": "a.txt"}},
        ]}
        self.assertEqual(m.remark_from_message(message), "Trying again.")

    def test_a_user_or_a_broken_message_gives_no_remark(self):
        tool = {"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}
        self.assertEqual(m.remark_from_message({"role": "user", "content": [{"type": "text", "text": "hi"}, tool]}), "")
        self.assertEqual(m.remark_from_message({"role": "assistant", "content": "plain"}), "")
        self.assertEqual(m.remark_from_message(None), "")
        self.assertEqual(m.remark_from_message({"role": "assistant", "content": [{"type": "text", "text": 5}, tool]}), "")

    def test_the_remark_does_not_change_the_answer(self):
        run = m.Run(question="q", source="cli")
        message = {"role": "assistant", "content": [{"type": "text", "text": "Trying again."}, {"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}]}
        m.pill_for_event({"type": "message_end", "message": message}, run, False)
        self.assertEqual(run.answer, "", "the answer is the streamed text only, as before")

    def test_a_tool_step_is_flagged_and_a_failure_step_is_not(self):
        messages, _ = m.pill_for_event({"type": "tool_execution_start", "toolName": "read", "args": {"path": "/a/b.txt"}}, None, False)
        self.assertIn({"kind": "step", "text": "Reading b.txt (a/)", "tool": True}, messages)
        messages, _ = m.pill_for_event({"type": "tool_execution_end", "toolName": "read", "isError": True, "args": {"path": "/a/b.txt"}}, None, False)
        self.assertEqual([x for x in messages if x["kind"] == "step"], [{"kind": "step", "text": "Reading b.txt (a/) failed"}])

    def test_remark_text_keeps_the_last_line_and_the_lines_before_it_while_they_fit(self):
        self.assertEqual(m.remark_text("Let me check.\n\n  The   log says\tit failed twice. "), "Let me check. The log says it failed twice.")
        self.assertEqual(m.remark_text("a" * 100 + "\n" + "b" * 100), "b" * 100, "the line before would not fit: only the last one")
        self.assertEqual(m.remark_text("   \n\t\n"), "")
        self.assertEqual(m.remark_text(""), "")

    def test_a_long_last_line_is_cut_at_a_word_with_an_ellipsis(self):
        # 300 characters of words: the cut comes at the last space that fits, so 26 whole words and the ellipsis.
        self.assertEqual(m.remark_text("word " * 60), "word " * 26 + "word\u2026")

    def test_a_long_line_with_no_space_is_cut_in_code_points(self):
        text = m.remark_text("x" * 300)
        self.assertEqual(text, "x" * 139 + "\u2026")
        emoji = m.remark_text("\U0001F642" * 150)
        self.assertEqual(len(emoji), m.REMARK_CHARS, "counted in characters, not in UTF-16 units")
        self.assertTrue(emoji.endswith("\u2026"))

    def test_control_characters_are_dropped(self):
        self.assertEqual(m.remark_text("Ok\x07 go on"), "Ok go on")

    def test_the_shared_cases_give_the_remarks_of_pill_ts(self):
        """test/remark-cases.json: the same rows as test/pill.test.mjs reads. Both must give the same remark."""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test", "remark-cases.json")
        with open(path, encoding="utf-8") as handle:
            rows = json.load(handle)
        self.assertGreater(len(rows), 8)
        for row in rows:
            self.assertEqual(m.remark_text(row["text"]), row["remark"], repr(row["text"])[:60])
            self.assertLessEqual(len(row["remark"]), m.REMARK_CHARS)


if __name__ == "__main__":
    unittest.main()
