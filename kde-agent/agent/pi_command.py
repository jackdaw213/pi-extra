"""The pi-bolt command line of the KDE agent: one RPC process, a small tool set, a few extensions.

Everything the agent loads is listed here, so the operator can read the whole set in one place.
Nothing else loads: `--no-extensions` turns off discovery, and each extension is named with `-e`.
The paths come from the installed packages (their package.json `pi.extensions` entry), so a
package update does not break this file.

Conversations are kept: `--session-dir <agent_home>/sessions` (one JSONL file per conversation). The
session-name extension (the repo's session-name/index.ts, when it is there) names them. Pi starts a
new conversation at each start; agentd switches between them (conversations.py).

Two details matter:

- MCP. Bladebro registers its server through the built-in MCP support (`-e builtin:mcp`). That
  support also reads ~/.pi/agent/mcp.json and would start every server in it (here: rea, which
  the KDE agent does not use). The agent runs with a project folder of its own (`agent_home`),
  and a project `.pi/mcp.json` there turns each user-level server off. `--approve` trusts that
  one folder for this process. Nothing under ~/.pi is written.
- Tools. `--tools` takes an exact list. Bladebro's tools are named mcp__bladebro__<tool>; the
  list names the five it has, so a new bladebro tool stays off until someone adds it here.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)

# Shell and Pi file tools first, bladebro second, the screenshot tool and desktop_script last.
# The screenshot tool (index.ts, screenshot.ts) asks the daemon for a picture: the press picture or a new one.
SHELL_TOOLS = ["read", "write", "edit", "bash", "grep", "find"]
BLADEBRO_TOOLS = ["act", "see", "state", "run", "vision"]
SCREENSHOT_TOOL = "screenshot"
DESKTOP_TOOL = "desktop_script"
TOOL_ORDER = SHELL_TOOLS + [f"mcp__bladebro__{name}" for name in BLADEBRO_TOOLS] + [SCREENSHOT_TOOL, DESKTOP_TOOL]

PROVIDER = "strata"
MODEL = "local"
THINKING = "low"
SKILL_NAME = "web-fetch-fallback"
SESSIONS_DIR_NAME = "sessions"
PI_BIN_ENV = "KDE_AGENT_PI"
AGENT_HOME_ENV = "KDE_AGENT_HOME"


def agent_dir() -> str:
    """Pi's config dir (settings, packages, user MCP config): PI_CODING_AGENT_DIR or ~/.pi/agent."""
    return os.environ.get("PI_CODING_AGENT_DIR", "").strip() or os.path.expanduser("~/.pi/agent")


def default_agent_home() -> str:
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(cache, "kde-agent", "agent-home")


def pi_binary() -> str:
    """The pi-bolt program: KDE_AGENT_PI, else pi-bolt on PATH."""
    return os.environ.get(PI_BIN_ENV, "").strip() or shutil.which("pi-bolt") or "pi-bolt"


def skill_path() -> str:
    """The one skill the KDE agent loads (the operator's web-fetch-fallback, read from the agent dir)."""
    return os.path.join(agent_dir(), "skills", SKILL_NAME)


def package_entry(package: str, fallback: str) -> str:
    """The extension entry of an installed npm package (its package.json `pi.extensions[0]`)."""
    root = os.path.join(agent_dir(), "npm", "node_modules", package)
    try:
        with open(os.path.join(root, "package.json"), encoding="utf-8") as handle:
            entries = json.load(handle).get("pi", {}).get("extensions", [])
        if entries:
            return os.path.normpath(os.path.join(root, entries[0]))
    except (OSError, ValueError, AttributeError):
        pass
    return os.path.join(root, fallback)


@dataclass
class AgentPaths:
    """Every file the agent loads, by role."""

    system_prompt: str
    skill: str
    localllm: str
    prefix_cache: str
    patch_guard: str
    kde_agent: str
    bladebro: str
    agent_home: str
    session_name: str = ""


def session_dir(agent_home: str) -> str:
    """Where Pi keeps the conversations (`--session-dir`): a folder of the agent home."""
    return os.path.join(agent_home, SESSIONS_DIR_NAME)


def session_name_entry() -> str:
    """The session-name extension of the repo (kde-agent/../session-name/index.ts)."""
    return os.path.normpath(os.path.join(PROJECT_ROOT, "..", "session-name", "index.ts"))


def default_paths(agent_home: Optional[str] = None) -> AgentPaths:
    return AgentPaths(
        system_prompt=os.path.join(HERE, "SYSTEM.md"),
        skill=skill_path(),
        localllm=package_entry("pi-localllm-provider", "index.ts"),
        prefix_cache=package_entry("pi-prefix-cache-compaction", "src/index.ts"),
        patch_guard=os.path.join(agent_dir(), "extensions", "patch-guard.ts"),
        kde_agent=os.path.join(PROJECT_ROOT, "index.ts"),
        bladebro=package_entry("bladebro", "pi-extension.ts"),
        agent_home=agent_home or os.environ.get(AGENT_HOME_ENV, "").strip() or default_agent_home(),
        session_name=session_name_entry(),
    )


def missing_files(paths: AgentPaths) -> list[str]:
    """The required files that do not exist. patch-guard is optional (the operator may remove it)."""
    required = {
        "system prompt": paths.system_prompt,
        "pi-localllm-provider": paths.localllm,
        "pi-prefix-cache-compaction": paths.prefix_cache,
        "kde-agent": paths.kde_agent,
        "bladebro": paths.bladebro,
        "web-fetch-fallback skill": paths.skill,
    }
    return [f"{label}: {path}" for label, path in required.items() if not os.path.exists(path)]


def pi_argv(paths: AgentPaths, pi: Optional[str] = None) -> list[str]:
    """The argv of `pi-bolt --mode rpc` for the KDE agent. Pure: no file is read or written."""
    extensions = ["builtin:mcp", paths.localllm, paths.prefix_cache]
    if os.path.exists(paths.patch_guard):
        extensions.append(paths.patch_guard)
    if paths.session_name and os.path.exists(paths.session_name):
        extensions.append(paths.session_name)
    extensions += [paths.kde_agent, paths.bladebro]
    argv = [
        pi or pi_binary(),
        "--mode",
        "rpc",
        "--session-dir",
        session_dir(paths.agent_home),
        "--approve",
        "--provider",
        PROVIDER,
        "--model",
        MODEL,
        "--thinking",
        THINKING,
        "--system-prompt",
        paths.system_prompt,
        "--no-context-files",
        "--no-skills",
        "--skill",
        paths.skill,
        "--no-prompt-templates",
        "--no-extensions",
    ]
    for extension in extensions:
        argv += ["-e", extension]
    argv += ["--tools", ",".join(TOOL_ORDER)]
    return argv


def user_mcp_servers(config_dir: str) -> list[str]:
    """The server names in the user's mcp.json (an absent or unreadable file gives none)."""
    try:
        with open(os.path.join(config_dir, "mcp.json"), encoding="utf-8") as handle:
            servers = json.load(handle).get("mcpServers", {})
    except (OSError, ValueError, AttributeError):
        return []
    return sorted(name for name in servers if isinstance(name, str)) if isinstance(servers, dict) else []


def project_mcp_override(names: list[str]) -> str:
    """A project .pi/mcp.json that turns off every named user-level server (see the module doc)."""
    return json.dumps({"mcpServers": {name: {"enabled": False} for name in names}}, indent=2) + "\n"


def prepare_agent_home(paths: AgentPaths, config_dir: Optional[str] = None) -> str:
    """Create the agent's project folder with the MCP override. Returns the folder.

    The override lists the user-level servers that exist now, so the KDE agent starts none of
    them. Rewritten on every start: a new server in mcp.json is turned off at the next start.
    """
    home = paths.agent_home
    os.makedirs(os.path.join(home, ".pi"), mode=0o700, exist_ok=True)
    os.makedirs(session_dir(home), mode=0o700, exist_ok=True)
    names = user_mcp_servers(config_dir or agent_dir())
    override = os.path.join(home, ".pi", "mcp.json")
    text = project_mcp_override(names)
    try:
        with open(override, encoding="utf-8") as handle:
            current = handle.read()
    except OSError:
        current = None
    if current != text:
        with open(override, "w", encoding="utf-8") as handle:
            handle.write(text)
    # An empty project APPEND_SYSTEM.md replaces the operator's agent-dir file of the same name
    # (the trusted project file takes precedence). That file holds terminal rules (subagents,
    # workflows, writing style) that do not belong in the desktop agent's prompt.
    append = os.path.join(home, ".pi", "APPEND_SYSTEM.md")
    if not os.path.exists(append):
        with open(append, "w", encoding="utf-8") as handle:
            handle.write("")
    return home
