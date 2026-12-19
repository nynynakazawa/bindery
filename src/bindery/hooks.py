"""Register `bindery hook <client>` with the agents that can run one.

The hooks only make syncing faster - the daemon notices changed files anyway -
so registering them must never cost the user anything they had. Both targets
are files the user edits by hand:

- Claude Code's ``~/.claude/settings.json`` (``$CLAUDE_CONFIG_DIR/settings.json``
  when that is set): an entry is appended to
  ``hooks.Stop``; every other hook and key stays, and the file is edited in
  place so comments survive (:mod:`bindery.jsonc`).
- Codex's ``config.toml``: Codex runs a single ``notify`` program. When there
  is none, ours is added above the first table. When there is one that is not
  ours, nothing is changed and the caller reports a conflict - replacing it
  would silently switch off whatever the user had built.

The transforms here are pure (text in, text out) so they can be dry-run and
tested without touching a home directory.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import tomllib
from pathlib import Path

from . import clients_registry, jsonc

#: The outcome of a registration, as reported to the user.
ADDED = "added"
PRESENT = "present"
CONFLICT = "conflict"

#: Claude Code waits this many seconds for a Stop hook before giving up.
CLAUDE_TIMEOUT = 30

_TOML_HEADER = re.compile(r"^\s*\[\[?([^\[\]]*)\]\]?\s*(#.*)?$")


class HookError(ValueError):
    """A hook could not be registered without risking the user's settings."""


def is_bindery_hook(argv: object, client: str) -> bool:
    """Is this command line `bindery hook <client>`, however bindery is reached?

    Matches the template's bare ``bindery hook claude`` as well as an absolute
    path to the script, ``bindery.exe``, and ``python -m bindery``.
    """
    if isinstance(argv, str):
        # The settings file may have been written by hand, on another OS, or
        # by an older Bindery, so both quoting conventions are tried whatever
        # this OS is: POSIX for '/path with space/bindery', Windows for an
        # unquoted C:\tools\bindery.exe (POSIX splitting eats backslashes).
        return any(_is_bindery_argv(split, client) for split in _splits(argv))
    return _is_bindery_argv(argv, client)


def _splits(command: str) -> list[list[str]]:
    splits = []
    for posix in (True, False):
        try:
            parts = shlex.split(command, posix=posix)
        except ValueError:
            continue
        splits.append(parts if posix else [arg.strip('"') for arg in parts])
    return splits


def _is_bindery_argv(argv: object, client: str) -> bool:
    if not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv):
        return False
    if len(argv) < 3 or argv[-2:] != ["hook", client]:
        return False
    head = argv[:-2]
    program = re.split(r"[\\/]", head[-1])[-1].lower()
    return program in {"bindery", "bindery.exe"} or head[-2:] == ["-m", "bindery"]


def command_line(argv: list[str]) -> str:
    """Render argv for a hook that Claude Code runs through a shell."""
    if os.name == "nt":
        import subprocess

        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


# --------------------------------------------------------------- Claude Code


def claude_settings_path() -> Path:
    """Claude Code's user settings: ``$CLAUDE_CONFIG_DIR/settings.json`` when set.

    Claude Code keeps both ``.claude.json`` and ``settings.json`` under
    ``CLAUDE_CONFIG_DIR`` (used for a second account), so the hook has to go
    where that Claude Code reads it, not into the default ``~/.claude``.
    """
    return clients_registry.expand("{ENV:CLAUDE_CONFIG_DIR|~/.claude}") / "settings.json"


def register_claude(raw: str, command: str) -> tuple[str, str]:
    """Add a Stop hook running ``command`` to Claude Code settings text."""
    try:
        data = jsonc.loads(raw, empty={}) if raw.strip() else {}
    except ValueError as exc:
        raise HookError(f"not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise HookError("not a JSON object")
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise HookError("'hooks' is not an object")
    stop = (hooks or {}).get("Stop")
    if stop is not None and not isinstance(stop, list):
        raise HookError("'hooks.Stop' is not a list")
    for group in stop or []:
        inner = group.get("hooks") if isinstance(group, dict) else None
        for hook in inner if isinstance(inner, list) else []:
            if isinstance(hook, dict) and is_bindery_hook(hook.get("command"), "claude"):
                return raw, PRESENT

    entry = {"hooks": [{"type": "command", "command": command, "timeout": CLAUDE_TIMEOUT}]}
    if not raw.strip():
        return json.dumps({"hooks": {"Stop": [entry]}}, ensure_ascii=False, indent=2) + "\n", ADDED
    try:
        return jsonc.append_item(raw, ["hooks", "Stop"], entry), ADDED
    except ValueError as exc:
        raise HookError(f"could not be edited safely ({exc})") from exc


# --------------------------------------------------------------------- Codex


def register_codex(raw: str, argv: list[str]) -> tuple[str, str]:
    """Add ``notify = argv`` to Codex config text, unless a notify exists.

    Returns the text unchanged with :data:`CONFLICT` when someone else's
    ``notify`` is already there.
    """
    if "\r\n" in raw and raw.count("\r\n") == raw.count("\n"):
        # A CRLF file (edited on Windows): insert CRLF lines too, rather than
        # leaving the file with mixed line endings.
        updated, status = register_codex(raw.replace("\r\n", "\n"), argv)
        return (raw, status) if status != ADDED else (updated.replace("\n", "\r\n"), status)
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise HookError(f"not valid TOML ({exc})") from exc
    if "notify" in data:
        return raw, (PRESENT if is_bindery_hook(data["notify"], "codex") else CONFLICT)

    line = "notify = [" + ", ".join(json.dumps(arg, ensure_ascii=False) for arg in argv) + "]\n"
    lines = raw.splitlines(keepends=True)
    header = next((i for i, text in enumerate(lines) if _TOML_HEADER.match(text)), None)
    if header is None:
        body = raw if not raw or raw.endswith("\n") else raw + "\n"
        updated = body + line
    else:
        # A comment directly above a table describes that table; stay above it.
        at = header
        while at > 0 and lines[at - 1].lstrip().startswith("#"):
            at -= 1
        updated = "".join(lines[:at]) + line + "\n" + "".join(lines[at:])

    expected = copy.deepcopy(data)
    expected["notify"] = list(argv)
    try:
        if tomllib.loads(updated) != expected:
            raise HookError("edit did not produce the expected document")
    except tomllib.TOMLDecodeError as exc:
        raise HookError(f"edit produced invalid TOML ({exc})") from exc
    return updated, ADDED
