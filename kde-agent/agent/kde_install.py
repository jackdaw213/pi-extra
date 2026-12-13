#!/usr/bin/env python3
"""Helpers for install.sh: the KDE agent's global shortcut on KDE Plasma 6.

    key KEY                                  canonical name and Qt key code (tab-separated)
    conflicts FILE KEY [--skip GROUP]...     other actions bound to KEY (group, action, description, component)
    get FILE GROUP KEY                       the raw value (exit 1 when absent)
    kwrite FILE GROUP KEY VALUE              set a value; the fallback when kwriteconfig6 is missing
    has-group FILE GROUP                     exit 0 when the group exists
    remove-group FILE GROUP                  delete a group and its keys
    unbind FILE GROUP ACTION KEY             the raw value of ACTION without KEY (exit 1 when KEY is not bound)
    quote desktop|unit PATH                  PATH quoted for an Exec= line, or for a systemd ExecStart=
    stale DIR AGENT [--keep NAME] [--legacy PATH]...
                                             .desktop files in DIR whose Exec runs AGENT or an old PATH of it
    kglobalaccel install|remove ...          register/unregister actions on kglobalaccel over D-Bus (busctl)

GROUP is the group path with the levels joined by "/", for example services/net.local.kde-agent-talk.desktop.
Exit codes: 0 done, 1 refused or not found, 2 bad input, 3 kglobalaccel did not answer.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Callable, Iterable, Optional

SERVICE = "org.kde.kglobalaccel"
OBJECT = "/kglobalaccel"
INTERFACE = "org.kde.KGlobalAccel"
ACTION = "_launch"
SET_PRESENT = 2  # KGlobalAccelD::SetShortcutFlag SetPresent: the key is active now, not only saved
NO_AUTOLOADING = 4  # KGlobalAccelD::SetShortcutFlag NoAutoloading
# Sent with every setShortcutKeys for our action. Without SET_PRESENT, kglobalaccel keeps the action inactive.
SHORTCUT_FLAGS = SET_PRESENT | NO_AUTOLOADING
PREFIX = "kde-agent install:"

# Qt::KeyboardModifier bits and the key codes this installer can write (Qt 6 values).
MODIFIERS = (("Meta", 0x10000000), ("Ctrl", 0x04000000), ("Alt", 0x08000000), ("Shift", 0x02000000))
MODIFIER_NAMES = {
    "meta": "Meta", "super": "Meta", "win": "Meta",
    "ctrl": "Ctrl", "control": "Ctrl",
    "alt": "Alt", "option": "Alt",
    "shift": "Shift",
}
NAMED_KEYS = {
    "space": ("Space", 0x20),
    "tab": ("Tab", 0x01000001),
    "backspace": ("Backspace", 0x01000003),
    "return": ("Return", 0x01000004),
    "enter": ("Enter", 0x01000005),
    "esc": ("Esc", 0x01000000),
    "escape": ("Esc", 0x01000000),
    "insert": ("Ins", 0x01000006),
    "ins": ("Ins", 0x01000006),
    "delete": ("Del", 0x01000007),
    "del": ("Del", 0x01000007),
    "pause": ("Pause", 0x01000008),
    "print": ("Print", 0x01000009),
    "home": ("Home", 0x01000010),
    "end": ("End", 0x01000011),
    "left": ("Left", 0x01000012),
    "up": ("Up", 0x01000013),
    "right": ("Right", 0x01000014),
    "down": ("Down", 0x01000015),
    "pageup": ("PgUp", 0x01000016),
    "pgup": ("PgUp", 0x01000016),
    "pagedown": ("PgDown", 0x01000017),
    "pgdown": ("PgDown", 0x01000017),
}


class UsageError(ValueError):
    """Bad input from the command line or a file (exit 2)."""


# -- keys ---------------------------------------------------------------------------

def parse_key(text: str) -> Optional[tuple[str, int]]:
    """("Meta+Space", 268435488) for "Meta+Space" or "meta+space"; None when the text is not a key."""
    parts = text.strip().split("+")
    if any(part == "" for part in parts):
        return None
    *mods, key = parts
    names: set[str] = set()
    for mod in mods:
        name = MODIFIER_NAMES.get(mod.lower())
        if name is None or name in names:
            return None
        names.add(name)
    modifier_bits = sum(bits for name, bits in MODIFIERS if name in names)
    lower = key.lower()
    if len(key) == 1 and key.isascii() and key.isalpha():
        display, code = key.upper(), ord(key.upper())
    elif len(key) == 1 and key.isascii() and key.isdigit():
        display, code = key, ord(key)
    elif lower in NAMED_KEYS:
        display, code = NAMED_KEYS[lower]
    elif re.fullmatch(r"f([1-9]|[12][0-9]|3[0-5])", lower):
        number = int(lower[1:])
        display, code = f"F{number}", 0x01000030 + number - 1
    else:
        return None
    shown = "+".join([name for name, _ in MODIFIERS if name in names] + [display])
    return shown, modifier_bits | code


def signature(token: str) -> tuple:
    """Equal for two spellings of one key. Text that is not a key compares as lower-case text."""
    parsed = parse_key(token)
    if parsed is not None:
        return ("key", parsed[1])
    return ("text", token.strip().lower())


def require_key(text: str) -> tuple[str, int]:
    parsed = parse_key(text)
    if parsed is None:
        raise UsageError(
            f"{PREFIX} not a key: {text!r}. Use modifiers Meta, Ctrl, Alt, Shift and one key, "
            "for example Meta+Space, Meta+Shift+T or Ctrl+Alt+F5"
        )
    return parsed


# -- KConfig text (kglobalshortcutsrc) ------------------------------------------------

_KCONFIG_ESCAPES = {"s": " ", "t": "\t", "n": "\n", "r": "\r", "\\": "\\"}


def kconfig_unescape(text: str) -> str:
    """KConfig stores a tab as \\t, a backslash as \\\\ and a space at either end as \\s."""
    out: list[str] = []
    index = 0
    while index < len(text):
        ch = text[index]
        if ch == "\\" and index + 1 < len(text) and text[index + 1] in _KCONFIG_ESCAPES:
            out.append(_KCONFIG_ESCAPES[text[index + 1]])
            index += 2
            continue
        out.append(ch)
        index += 1
    return "".join(out)


def kconfig_escape(text: str) -> str:
    out = text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    body = out.strip(" ")
    lead = len(out) - len(out.lstrip(" "))
    trail = len(out) - len(out.rstrip(" "))
    if not body:
        return "\\s" * len(out)
    return "\\s" * lead + body + "\\s" * trail


def parse_header(line: str) -> Optional[tuple[str, ...]]:
    stripped = line.strip()
    if len(stripped) >= 2 and stripped[0] == "[" and stripped[-1] == "]":
        return tuple(stripped[1:-1].split("]["))
    return None


def split_group(text: str) -> tuple[str, ...]:
    levels = tuple(part for part in text.split("/") if part)
    if not levels:
        raise UsageError(f"{PREFIX} the group name is empty")
    return levels


def group_header(group: tuple[str, ...]) -> str:
    return "[" + "][".join(group) + "]"


def read_lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().splitlines()
    except FileNotFoundError:
        return []


def write_lines(path: str, lines: list[str]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    text = "\n".join(lines) + "\n" if lines else ""
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".kde-agent-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def find_group(lines: list[str], group: tuple[str, ...]) -> Optional[int]:
    for index, line in enumerate(lines):
        if parse_header(line) == group:
            return index
    return None


def group_end(lines: list[str], start: int) -> int:
    index = start + 1
    while index < len(lines) and parse_header(lines[index]) is None:
        index += 1
    return index


def key_index(lines: list[str], start: int, end: int, key: str) -> Optional[int]:
    for index in range(start + 1, end):
        line = lines[index]
        if "=" in line and not line.lstrip().startswith("#") and line.split("=", 1)[0].strip() == key:
            return index
    return None


def get_value(lines: list[str], group: tuple[str, ...], key: str) -> Optional[str]:
    """The value with KConfig's escapes undone (a tab is a tab)."""
    start = find_group(lines, group)
    if start is None:
        return None
    index = key_index(lines, start, group_end(lines, start), key)
    if index is None:
        return None
    return kconfig_unescape(lines[index].split("=", 1)[1])


def set_value(lines: list[str], group: tuple[str, ...], key: str, value: str) -> None:
    line = f"{key}={kconfig_escape(value)}"
    start = find_group(lines, group)
    if start is None:
        if lines and lines[-1].strip() != "":
            lines.append("")
        lines.append(group_header(group))
        lines.append(line)
        return
    end = group_end(lines, start)
    index = key_index(lines, start, end, key)
    if index is not None:
        lines[index] = line
        return
    insert_at = end
    while insert_at - 1 > start and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    lines.insert(insert_at, line)


def remove_group(lines: list[str], group: tuple[str, ...]) -> tuple[bool, list[str]]:
    removed = False
    result: list[str] = []
    index = 0
    while index < len(lines):
        if parse_header(lines[index]) == group:
            removed = True
            index += 1
            while index < len(lines) and parse_header(lines[index]) is None:
                index += 1
            # The blank line that separated this group from the one before it goes too, at the end of the file.
            if result and result[-1].strip() == "" and index >= len(lines):
                result.pop()
            continue
        result.append(lines[index])
        index += 1
    return removed, result


def shortcut_fields(value: str) -> tuple[list[str], list[str]]:
    """The key tokens of "Keys,Default,Description" and the fields after the keys (default, description)."""
    fields = value.split(",", 2)
    tokens = [token.strip() for token in fields[0].split("\t")]
    return [token for token in tokens if token not in ("", "none")], fields[1:]


def unbind_value(lines: list[str], group: tuple[str, ...], action: str, key_text: str) -> Optional[str]:
    """The new raw value of `action` without the key (keeps the default and the description)."""
    value_text = get_value(lines, group, action)
    if value_text is None:
        return None
    tokens, rest = shortcut_fields(value_text)
    target = signature(key_text)
    kept = [token for token in tokens if signature(token) != target]
    if len(kept) == len(tokens):
        return None
    new_keys = "\t".join(kept) if kept else "none"
    return ",".join([new_keys] + rest)


def find_conflicts(lines: list[str], key_text: str, skip: Iterable[str]) -> list[tuple[tuple[str, ...], str, str]]:
    """(group, action, description) for every other action bound to the key."""
    target = signature(key_text)
    skipped = set(skip)
    results: list[tuple[tuple[str, ...], str, str]] = []
    group: Optional[tuple[str, ...]] = None
    for line in lines:
        header = parse_header(line)
        if header is not None:
            group = header
            continue
        if group is None or "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("_k_") or "/".join(group) in skipped:
            continue
        tokens, rest = shortcut_fields(kconfig_unescape(value))
        if any(signature(token) == target for token in tokens):
            description = rest[1] if len(rest) > 1 else key
            results.append((group, key, description))
    return results


def component_label(group: tuple[str, ...]) -> str:
    if len(group) == 2 and group[0] == "services":
        return group[1]
    return "/".join(group)


# -- desktop files ----------------------------------------------------------------------

DESKTOP_SPECIAL = set(' \t\n"\'\\><~|&;$*?#()`')
UNIT_SPECIAL = set(' \t\n"\'\\;$%')


def quote_desktop(arg: str) -> str:
    """An Exec= argument: %% for percent signs, double quotes with escapes when needed."""
    arg = arg.replace("%", "%%")
    if arg and not any(ch in DESKTOP_SPECIAL for ch in arg):
        return arg
    body = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return '"' + body + '"'


def quote_unit(arg: str) -> str:
    """A systemd ExecStart= argument: $$ and %% for the specials, double quotes with escapes when needed."""
    if arg and not any(ch in UNIT_SPECIAL for ch in arg):
        return arg
    body = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$").replace("%", "%%")
    return '"' + body + '"'


def desktop_exec(path: str) -> Optional[str]:
    in_entry = False
    try:
        lines = read_lines(path)
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        header = parse_header(line)
        if header is not None:
            in_entry = header == ("Desktop Entry",)
            continue
        if in_entry and line.startswith("Exec="):
            return line[len("Exec="):]
    return None


def exec_program(value: str) -> str:
    """The program (first word) of an Exec= value, with its quotes and escapes undone."""
    value = value.lstrip()
    if value.startswith('"'):
        out: list[str] = []
        index = 1
        while index < len(value):
            ch = value[index]
            if ch == "\\" and index + 1 < len(value):
                out.append(value[index + 1])
                index += 2
                continue
            if ch == '"':
                break
            out.append(ch)
            index += 1
        return "".join(out)
    words = value.split()
    return words[0] if words else ""


def stale_desktops(directory: str, agent: str, keep: str, legacy: Iterable[str] = ()) -> list[str]:
    """Desktop files in `directory` whose Exec runs `agent` (any subcommand), except the file named `keep`.

    `legacy` holds program paths of an earlier checkout of the same project (before a rename). Such a path
    may no longer exist, so it is matched as text; realpath would not help.
    """
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return []
    agent_real = os.path.realpath(agent)
    legacy_paths = {os.path.normpath(path) for path in legacy}
    found: list[str] = []
    for name in names:
        if not name.endswith(".desktop") or name == keep:
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        value = desktop_exec(path)
        if not value:
            continue
        program = exec_program(value)
        if os.path.isabs(program) and (
            os.path.realpath(program) == agent_real or os.path.normpath(program) in legacy_paths
        ):
            found.append(path)
    return found


# -- kglobalaccel over D-Bus ------------------------------------------------------------

class BusError(RuntimeError):
    """kglobalaccel did not answer (no busctl, no service, or the call failed)."""


class Bus:
    """busctl calls to org.kde.KGlobalAccel. Results are the JSON "data" list of the reply."""

    def __init__(self, dry_run: bool, out: Callable[[str], None] = print) -> None:
        self.dry_run = dry_run
        self.out = out

    def call(self, method: str, signature_text: str, args: list[str]) -> Optional[list]:
        argv = ["busctl", "--user", "--json=short", "call", SERVICE, OBJECT, INTERFACE, method, signature_text, *args]
        if self.dry_run:
            self.out("would run: " + shlex.join(argv))
            return None
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as err:
            raise BusError(str(err)) from err
        if proc.returncode != 0:
            raise BusError((proc.stderr or proc.stdout).strip() or f"busctl exited with {proc.returncode}")
        text = proc.stdout.strip()
        if not text:
            return None
        try:
            return json.loads(text)["data"]
        except (ValueError, KeyError, TypeError):
            return None  # not a reply we can read: callers then treat the key as not set and say so


def sequences(data: Optional[list]) -> list[list[int]]:
    """Key sequences of an a(ai) reply: each is a list of four key codes (zero-padded)."""
    if not data:
        return []
    return [entry[0] for entry in data[0]]


def same_key(sequence: list[int], code: int) -> bool:
    return tuple(value for value in sequence if value) == (code,)


def sequence_args(seqs: list[list[int]]) -> list[str]:
    """busctl arguments for an a(ai) value: the count, then per sequence 4 and its four key codes."""
    args = [str(len(seqs))]
    for seq in seqs:
        padded = list(seq) + [0] * (4 - len(seq))
        args += ["4"] + [str(value) for value in padded[:4]]
    return args


def action_id(component: str, name: str) -> list[str]:
    """kglobalaccel's action id: component unique name, action unique name, component friendly, action friendly."""
    return [component, ACTION, name, name]


def kga_install(bus: Bus, component: str, name: str, key_text: str, steal: bool) -> int:
    """Register the action, take the key from other actions when asked, and make the key active.

    doRegister loads the saved key, but leaves it inactive. So the key is set on every run, with
    SetPresent|NoAutoloading, also when the key was already loaded. The reply must name the key.
    Returns 0 when kglobalaccel has the key for this action, 1 when another action keeps it.
    """
    canon, code = require_key(key_text)
    aid = action_id(component, name)
    bus.call("doRegister", "as", ["4", *aid])
    if steal:
        reply = bus.call("globalShortcutsByKey", "(ai)(i)", ["4", str(code), "0", "0", "0", "0"])
        for entry in (reply[0] if reply else []):
            unique, friendly, other_component, other_friendly = entry[0], entry[1], entry[2], entry[3]
            if (other_component, unique) == (component, ACTION):
                continue
            other = [other_component, unique, other_friendly, friendly]
            current = sequences(bus.call("shortcutKeys", "as", ["4", *other]))
            remaining = [seq for seq in current if not same_key(seq, code)]
            bus.call("setForeignShortcutKeys", "asa(ai)", ["4", *other, *sequence_args(remaining)])
            bus.out(f"{PREFIX} took {canon} from {unique} (component {other_component})")
    loaded = any(same_key(seq, code) for seq in sequences(bus.call("shortcutKeys", "as", ["4", *aid])))
    reply = bus.call("setShortcutKeys", "asa(ai)u", ["4", *aid, *sequence_args([[code]]), str(SHORTCUT_FLAGS)])
    if bus.dry_run:
        return 0
    if any(same_key(seq, code) for seq in sequences(reply)):
        if loaded:
            bus.out(f"{PREFIX} kglobalaccel has {canon} for {name}; set it active")
        else:
            bus.out(f"{PREFIX} kglobalaccel set {canon} for {name}")
        return 0
    bus.out(f"{PREFIX} kglobalaccel kept {canon} for another action; {name} did not get the key")
    return 1


def kga_remove(bus: Bus, component: str) -> int:
    reply = bus.call("unregister", "ss", [component, ACTION])
    if bus.dry_run:
        return 0
    removed = bool(reply and reply[0])
    bus.out(f"{PREFIX} kglobalaccel {'unregistered' if removed else 'did not have'} {component}")
    return 0


# -- command line ----------------------------------------------------------------------

def cmd_key(args) -> int:
    canon, code = require_key(args.key)
    print(f"{canon}\t{code}")
    return 0


def cmd_conflicts(args) -> int:
    lines = read_lines(args.file)
    require_key(args.key)
    for group, action, description in find_conflicts(lines, args.key, args.skip):
        print(f"{'/'.join(group)}\t{action}\t{description}\t{component_label(group)}")
    return 0


def cmd_get(args) -> int:
    value = get_value(read_lines(args.file), split_group(args.group), args.key_name)
    if value is None:
        return 1
    print(value)
    return 0


def cmd_kwrite(args) -> int:
    lines = read_lines(args.file)
    set_value(lines, split_group(args.group), args.key_name, args.value)
    write_lines(args.file, lines)
    return 0


def cmd_has_group(args) -> int:
    return 0 if find_group(read_lines(args.file), split_group(args.group)) is not None else 1


def cmd_remove_group(args) -> int:
    lines = read_lines(args.file)
    removed, result = remove_group(lines, split_group(args.group))
    if removed:
        write_lines(args.file, result)
        print("removed")
    else:
        print("absent")
    return 0


def cmd_unbind(args) -> int:
    value = unbind_value(read_lines(args.file), split_group(args.group), args.action, args.key)
    if value is None:
        return 1
    print(value)
    return 0


def cmd_quote(args) -> int:
    print(quote_desktop(args.path) if args.style == "desktop" else quote_unit(args.path))
    return 0


def cmd_stale(args) -> int:
    for path in stale_desktops(args.directory, args.agent, args.keep or "", args.legacy):
        print(path)
    return 0


def cmd_kglobalaccel(args) -> int:
    bus = Bus(dry_run=args.dry_run)
    try:
        if args.action == "install":
            return kga_install(bus, args.component, args.name, args.key, args.steal)
        return kga_remove(bus, args.component)
    except BusError as err:
        print(f"{PREFIX} kglobalaccel did not answer: {err}", file=sys.stderr)
        return 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kde_install.py", description="Helpers for install.sh (the KDE agent's shortcut).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("key")
    p.add_argument("key")
    p.set_defaults(func=cmd_key)

    p = sub.add_parser("conflicts")
    p.add_argument("file")
    p.add_argument("key")
    p.add_argument("--skip", action="append", default=[], metavar="GROUP")
    p.set_defaults(func=cmd_conflicts)

    p = sub.add_parser("get")
    p.add_argument("file")
    p.add_argument("group")
    p.add_argument("key_name", metavar="key")
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("kwrite")
    p.add_argument("file")
    p.add_argument("group")
    p.add_argument("key_name", metavar="key")
    p.add_argument("value")
    p.set_defaults(func=cmd_kwrite)

    p = sub.add_parser("has-group")
    p.add_argument("file")
    p.add_argument("group")
    p.set_defaults(func=cmd_has_group)

    p = sub.add_parser("remove-group")
    p.add_argument("file")
    p.add_argument("group")
    p.set_defaults(func=cmd_remove_group)

    p = sub.add_parser("unbind")
    p.add_argument("file")
    p.add_argument("group")
    p.add_argument("action")
    p.add_argument("key")
    p.set_defaults(func=cmd_unbind)

    p = sub.add_parser("quote")
    p.add_argument("style", choices=["desktop", "unit"])
    p.add_argument("path")
    p.set_defaults(func=cmd_quote)

    p = sub.add_parser("stale")
    p.add_argument("directory")
    p.add_argument("agent")
    p.add_argument("--keep", default="")
    p.add_argument("--legacy", action="append", default=[], metavar="PATH")
    p.set_defaults(func=cmd_stale)

    p = sub.add_parser("kglobalaccel")
    kga_sub = p.add_subparsers(dest="action", required=True)
    install = kga_sub.add_parser("install")
    install.add_argument("--component", required=True)
    install.add_argument("--name", required=True)
    install.add_argument("--key", required=True)
    install.add_argument("--steal", action="store_true", help="take the key away from the other actions that have it")
    install.add_argument("--dry-run", action="store_true")
    remove = kga_sub.add_parser("remove")
    remove.add_argument("--component", required=True)
    remove.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_kglobalaccel)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except UsageError as err:
        print(str(err), file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as err:
        print(f"{PREFIX} cannot use {getattr(args, 'file', '') or getattr(args, 'directory', '')}: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
