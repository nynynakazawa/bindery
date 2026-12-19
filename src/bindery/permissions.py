"""Per-client permissions for the memory tools (design §9).

Eight keys, one per ``memory_<key>`` tool, all on by default. A major client
has its own set; every other client - and any server whose caller cannot be
identified - shares the one set of the "other" group ("その他のAI").

The file is ``<state-dir>/permissions.json``. It is not synced: which agents
are installed, and how far each is trusted, is a decision about this machine.

Enforcement is in the server, at the start of every tool call. Hiding a tool
from ``tools/list`` is done too, but clients cache that list, so it is only a
hint; the check in the call is the one that holds.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from . import clients_registry
from .safeio import atomic_write, file_lock

KEYS = ("search", "read", "write", "learn", "review", "links", "reindex", "status")
OTHER = clients_registry.OTHER


class PermissionError_(ValueError):
    """An unknown client id or permission key (exit code 2 in the CLI)."""


def path_for(state_dir: Path) -> Path:
    return Path(state_dir) / "permissions.json"


_cache: dict[Path, tuple[float, dict]] = {}


def _load(state_dir: Path) -> dict:
    """The stored overrides, re-read whenever the file's mtime changes."""
    path = path_for(state_dir)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        _cache.pop(path, None)
        return {}
    cached = _cache.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        value = {}
    groups = value.get("groups") if isinstance(value, dict) else None
    data = groups if isinstance(groups, dict) else {}
    _cache[path] = (mtime, data)
    return data


def effective(state_dir: Path, client_id: str) -> dict[str, bool]:
    stored = _load(state_dir).get(clients_registry.permission_group(client_id), {})
    stored = stored if isinstance(stored, dict) else {}
    return {key: stored.get(key) is not False for key in KEYS}


def allowed(state_dir: Path, client_id: str, key: str) -> bool:
    if key not in KEYS:
        return True
    return effective(state_dir, client_id)[key]


def resolve_target(target: str) -> str:
    """The stored group for a CLI target: a major id, or ``other``."""
    if target == OTHER:
        return OTHER
    client = clients_registry.get(target)
    if client is None:
        raise PermissionError_(f"unknown client id: {target}")
    return clients_registry.permission_group(client.id)


def set_permission(state_dir: Path, target: str, key: str, value: bool) -> str:
    if key not in KEYS:
        raise PermissionError_(f"unknown permission: {key} (one of {', '.join(KEYS)})")
    group = resolve_target(target)
    path = path_for(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path, Path(state_dir), 10.0):
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            current = {}
        groups = current.get("groups") if isinstance(current, dict) else None
        groups = groups if isinstance(groups, dict) else {}
        entry = groups.get(group) if isinstance(groups.get(group), dict) else {}
        entry[key] = bool(value)
        groups[group] = entry
        atomic_write(path, json.dumps({"version": 1, "groups": groups}, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    _cache.pop(path, None)
    return group


def denial(key: str, client_id: str) -> str:
    return f"permission denied: {key} is turned off for {client_id} in Bindery"


# --------------------------------------------------------------------------
# Who is calling
# --------------------------------------------------------------------------

def resolve_client_id(environ: dict | None = None) -> str:
    """BINDERY_CLIENT if set (§12.2); else guess from the parent process; else unknown.

    The guess covers registrations written before BINDERY_CLIENT existed. It
    uses the executable of the nearest ancestor that is a known agent, the
    same rule the dashboard uses, and never the command-line words.
    """
    environ = os.environ if environ is None else environ
    value = str(environ.get("BINDERY_CLIENT", "")).strip()
    if value:
        return value
    try:
        guessed = _guess_from_parents()
    except Exception:
        guessed = "unknown"
    return guessed or "unknown"


def _guess_from_parents(max_depth: int = 6) -> str:
    if not hasattr(os, "getppid") or os.name == "nt":
        return "unknown"
    from .cli import _classify_executable

    pid = os.getppid()
    for _ in range(max_depth):
        if pid <= 1:
            break
        # `comm` may contain spaces (".../Application Support/..."), so it
        # is read on its own rather than cut out of `command`.
        head = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                              capture_output=True, text=True, check=False, timeout=2).stdout.strip()
        if not head:
            break
        parts = head.split(None, 1)
        ppid = int(parts[0])
        executable = parts[1] if len(parts) > 1 else ""
        command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                                 capture_output=True, text=True, check=False, timeout=2).stdout.strip()
        detected = _classify_executable(executable, command)
        if detected != "unknown":
            return detected
        pid = ppid
    return "unknown"
