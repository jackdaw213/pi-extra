"""The pi-bolt command line of the KDE agent (pi_command.py): the tool list, the extensions, the MCP override."""

import json
import os
import shutil
import tempfile
import unittest

import pi_command as pc
from fixtures import make_agent_dir, patched_environ


class PiCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-pi-cmd-")
        self.agent = make_agent_dir(self.root)
        self.env = patched_environ({"PI_CODING_AGENT_DIR": self.agent, "KDE_AGENT_PI": "/opt/pi-test"})
        self.env.__enter__()
        self.paths = pc.default_paths(agent_home=os.path.join(self.root, "home"))

    def tearDown(self):
        self.env.__exit__(None, None, None)
        shutil.rmtree(self.root, ignore_errors=True)

    def argv(self):
        return pc.pi_argv(self.paths)

    def values(self, flag):
        argv = self.argv()
        return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]

    def test_rpc_mode_with_the_pinned_model_and_thinking(self):
        argv = self.argv()
        self.assertEqual(argv[0], "/opt/pi-test")
        self.assertEqual(argv[1:3], ["--mode", "rpc"])
        self.assertEqual(self.values("--provider"), ["strata"])
        self.assertEqual(self.values("--model"), ["local"])
        self.assertEqual(self.values("--thinking"), ["low"])

    def test_the_tool_allowlist_is_exact(self):
        tools = self.values("--tools")[0].split(",")
        self.assertEqual(tools, ["read", "write", "edit", "bash", "grep", "find",
                                 "mcp__bladebro__act", "mcp__bladebro__see", "mcp__bladebro__state",
                                 "mcp__bladebro__run", "mcp__bladebro__vision", "screenshot", "desktop_script"])
        self.assertEqual(tools[-1], "desktop_script", "desktop_script is the last resort")
        self.assertEqual(tools[-2], "screenshot", "the screenshot tool comes before it")

    def test_no_discovery_and_only_the_named_extensions(self):
        argv = self.argv()
        self.assertIn("--no-extensions", argv)
        self.assertIn("--no-skills", argv)
        self.assertIn("--no-context-files", argv)
        self.assertNotIn("--no-session", argv)
        extensions = self.values("-e")
        self.assertEqual(extensions[0], "builtin:mcp", "bladebro registers its server through the built-in MCP support")
        self.assertIn(os.path.join(self.agent, "npm", "node_modules", "pi-localllm-provider", "index.ts"), extensions)
        self.assertIn(os.path.join(self.agent, "npm", "node_modules", "pi-prefix-cache-compaction", "src", "index.ts"), extensions)
        self.assertIn(os.path.join(self.agent, "npm", "node_modules", "bladebro", "pi-extension.ts"), extensions)
        self.assertIn(os.path.join(self.agent, "extensions", "patch-guard.ts"), extensions)
        self.assertTrue(any(e.endswith(os.path.join("kde-agent", "index.ts")) for e in extensions))
        self.assertIn(pc.session_name_entry(), extensions)
        self.assertEqual(len(extensions), 7)

    def test_skill_and_system_prompt(self):
        self.assertEqual(self.values("--skill"), [os.path.join(self.agent, "skills", "web-fetch-fallback")])
        self.assertEqual(self.values("--system-prompt"), [pc.os.path.join(pc.HERE, "SYSTEM.md")])

    def test_missing_required_files_are_named(self):
        self.assertEqual(pc.missing_files(self.paths), [])
        os.unlink(os.path.join(self.agent, "npm", "node_modules", "bladebro", "pi-extension.ts"))
        missing = pc.missing_files(self.paths)
        self.assertEqual(len(missing), 1)
        self.assertIn("bladebro", missing[0])

    def test_patch_guard_is_optional(self):
        os.unlink(os.path.join(self.agent, "extensions", "patch-guard.ts"))
        self.assertEqual(pc.missing_files(self.paths), [])
        self.assertEqual(len(self.values("-e")), 6)

    def test_conversations_are_kept_in_the_agent_home(self):
        self.assertEqual(self.values("--session-dir"), [os.path.join(self.root, "home", "sessions")])
        self.assertEqual(self.values("--session-dir"), [pc.session_dir(self.paths.agent_home)])

    def test_the_session_name_extension_is_loaded_from_the_repo(self):
        self.assertEqual(pc.session_name_entry(), os.path.normpath(os.path.join(pc.PROJECT_ROOT, "..", "session-name", "index.ts")))
        self.assertTrue(os.path.isfile(pc.session_name_entry()), "the repo ships session-name/index.ts")
        self.assertIn(pc.session_name_entry(), self.values("-e"))

    def test_the_session_name_extension_is_skipped_when_absent(self):
        import dataclasses

        paths = dataclasses.replace(self.paths, session_name=os.path.join(self.root, "absent", "index.ts"))
        argv = pc.pi_argv(paths)
        self.assertNotIn(os.path.join(self.root, "absent", "index.ts"), argv)
        self.assertEqual(len([a for a in argv if a == "-e"]), 6)

    def test_package_entry_reads_the_manifest(self):
        path = os.path.join(self.agent, "npm", "node_modules", "bladebro", "package.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"pi": {"extensions": ["./other.ts"]}}, handle)
        self.assertEqual(pc.package_entry("bladebro", "pi-extension.ts"), os.path.join(self.agent, "npm", "node_modules", "bladebro", "other.ts"))


class AgentHomeTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-pi-home-")
        self.agent = make_agent_dir(self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_user_servers_are_turned_off_for_the_agent(self):
        paths = pc.default_paths(agent_home=os.path.join(self.root, "home"))
        with patched_environ({"PI_CODING_AGENT_DIR": self.agent}):
            home = pc.prepare_agent_home(paths)
        with open(os.path.join(home, ".pi", "mcp.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"mcpServers": {"rea": {"enabled": False}}})

    def test_an_empty_project_append_prompt_shadows_the_operator_file(self):
        paths = pc.default_paths(agent_home=os.path.join(self.root, "home"))
        with open(os.path.join(self.agent, "APPEND_SYSTEM.md"), "w", encoding="utf-8") as handle:
            handle.write("terminal rules\n")
        with patched_environ({"PI_CODING_AGENT_DIR": self.agent}):
            home = pc.prepare_agent_home(paths)
        with open(os.path.join(home, ".pi", "APPEND_SYSTEM.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "")

    def test_the_session_folder_is_created_with_the_override(self):
        paths = pc.default_paths(agent_home=os.path.join(self.root, "home"))
        with patched_environ({"PI_CODING_AGENT_DIR": self.agent}):
            home = pc.prepare_agent_home(paths)
        self.assertTrue(os.path.isdir(os.path.join(home, "sessions")))

    def test_the_override_follows_the_user_file(self):
        paths = pc.default_paths(agent_home=os.path.join(self.root, "home"))
        with patched_environ({"PI_CODING_AGENT_DIR": self.agent}):
            pc.prepare_agent_home(paths)
            with open(os.path.join(self.agent, "mcp.json"), "w", encoding="utf-8") as handle:
                json.dump({"mcpServers": {"rea": {}, "docs": {}}}, handle)
            home = pc.prepare_agent_home(paths)
        with open(os.path.join(home, ".pi", "mcp.json"), encoding="utf-8") as handle:
            self.assertEqual(sorted(json.load(handle)["mcpServers"]), ["docs", "rea"])

    def test_an_absent_user_file_gives_no_override(self):
        self.assertEqual(pc.user_mcp_servers(os.path.join(self.root, "nothing")), [])


if __name__ == "__main__":
    unittest.main()
