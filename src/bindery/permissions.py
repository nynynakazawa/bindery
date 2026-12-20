"""Per-client permissions for the memory tools (design §9).

Eight keys, one per ``memory_<key>`` tool, all on by default. Variants inherit
their registration defaults. Unidentified callers use the "other" group.

The file is ``<state-dir>/permissions.json``. It is not synced: which agents
are installed, and how far each is trusted, is a decision about this machine.

Enforcement is in the server, at the start of every tool call. Hiding a tool
from ``tools/list`` is done too, but clients cache that list, so it is only a
hint; the check in the call is the one that holds.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from . import clients_registry
from .safeio import atomic_write, file_lock

KEYS = ("search", "read", "write", "learn", "review", "links", "reindex", "status")
OTHER = clients_registry.OTHER


# Registration stays at the shared config file. Only permissions split by host.
SPLITS = {
    "codex": ("codex-app", "codex-cli", "codex-vscode"),
    "claude": ("claude-app", "claude-cli", "claude-vscode"),
    "devin": ("devin-app", "devin-cli"),
    "kiro": ("kiro-ide", "kiro-cli"),
    "cline": ("cline-cli", "cline-vscode"),
    "copilot-xcode-eclipse": ("copilot-xcode", "copilot-eclipse"),
}
PARENT = {child: parent for parent, children in SPLITS.items() for child in children}
PROMOTED = {"copilot-jetbrains", "tabnine", "tabnine-ide"}


def _group(client_id: str) -> str:
    if client_id in PARENT or client_id in PROMOTED or client_id in SPLITS:
        return client_id
    return clients_registry.permission_group(client_id)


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
    groups = _load(state_dir)
    client_id = clients_registry.canonical_id(client_id)

    def settings(group: str) -> dict:
        value = groups.get(group)
        return value if isinstance(value, dict) else {}

    def child_settings(child: str) -> dict:
        parent = PARENT.get(child, child)
        values = settings(clients_registry.permission_group(parent)).copy()
        if parent in SPLITS:
            values.update(settings(parent))
        values.update(settings(_group(child)))
        return values

    # A shared registration without a reliable host must satisfy every candidate.
    candidates = [child_settings(child) for child in SPLITS.get(client_id, (client_id,))]
    return {key: all(row.get(key) is not False for row in candidates) for key in KEYS}


def allowed(state_dir: Path, client_id: str, key: str) -> bool:
    if key not in KEYS:
        return True
    return effective(state_dir, client_id)[key]


def resolve_target(target: str) -> str:
    """Resolve a registration or permission-only target to its storage key."""
    if target == OTHER or target in PARENT:
        return target
    client = clients_registry.get(target)
    if client is None:
        raise PermissionError_(f"unknown client id: {target}")
    return _group(client.id)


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
        if group == OTHER:
            # Preserve pre-upgrade defaults before changing the shared fallback.
            for separate in PROMOTED | {"copilot-xcode-eclipse"}:
                if not isinstance(groups.get(separate), dict):
                    groups[separate] = {}
                groups[separate].setdefault(key, entry.get(key) is not False)
        entry[key] = bool(value)
        groups[group] = entry
        for child in SPLITS.get(group, ()):
            override = groups.get(child)
            if isinstance(override, dict):
                override.pop(key, None)
                if not override:
                    del groups[child]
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


def _host_from_path(parent: str, executable: str) -> str | None:
    path = executable.lower().replace("\\", "/").removesuffix(".exe")
    if len(path) > 2 and path[1:3] == ":/":
        path = path[2:]
    if not path.startswith("/"):
        return None
    name = Path(path).name
    extension = {"codex": "openai.chatgpt", "claude": "anthropic.claude-code",
                 "cline": "saoudrizwan.claude-dev"}.get(parent)
    if extension and re.search(r"/extensions/" + re.escape(extension) + r"(?:-[0-9][^/]*)?/", path):
        return parent + "-vscode"
    if parent == "copilot-xcode-eclipse":
        if "/github copilot for xcode.app/contents/" in path or "/xcode.app/contents/" in path:
            return "copilot-xcode"
        if "/eclipse.app/contents/" in path or name == "eclipse":
            return "copilot-eclipse"
        return None
    if parent == "codex" and "/chatgpt.app/contents/" in path:
        return "codex-app"
    if parent == "claude" and "/.local/share/claude/versions/" in path:
        return "claude-cli"
    if parent == "kiro" and name == "kiro-cli":
        return "kiro-cli"
    if parent in {"kiro", "devin", "claude", "codex"} and (
        path.endswith((f"/programs/{parent}/{parent}", f"/opt/{parent}/{parent}"))
        or f"/{parent}/resources/" in path or f"/{parent}/app-" in path
        or ("/windowsapps/openai.codex_" in path and parent == "codex")
    ):
        return "kiro-ide" if parent == "kiro" else parent + "-app"
    if f"/{parent}.app/contents/" in path:
        return {"kiro": "kiro-ide", "cline": None}.get(parent, parent + "-app")
    if parent == "cline" and "/visual studio code.app/contents/" in path:
        return "cline-vscode"
    if "/extensions/" in path or ".app/contents/" in path:
        return None
    if name == ("kiro-cli" if parent == "kiro" else parent) and (
        "/bin/" in path or "/@openai/codex" in path or "/npm/" in path
    ):
        return parent + "-cli"
    return None


def _ancestor_paths():
    if os.name == "nt":
        import psutil

        try:
            for process in psutil.Process().parents()[:6]:
                yield process.exe()
        except (psutil.Error, OSError):
            pass
        return
    pid = os.getppid()
    for _ in range(6):
        if pid <= 1:
            break
        try:
            result = subprocess.run(["/bin/ps", "-o", "ppid=,comm=", "-p", str(pid)],
                                    capture_output=True, text=True, check=False, timeout=2)
            ppid, executable = result.stdout.strip().split(None, 1)
            next_pid = int(ppid)
        except (OSError, subprocess.SubprocessError, ValueError):
            break
        if Path("/proc/self/exe").exists():
            try:
                executable = os.readlink(f"/proc/{pid}/exe")
            except OSError:
                break
        pid = next_pid
        yield executable


def resolve_permission_id(client_id: str) -> str:
    """Use the enclosing host when it embeds a CLI, stopping at terminal boundaries."""
    parent = clients_registry.canonical_id(client_id)
    if parent not in SPLITS:
        return client_id
    candidate = client_id
    for executable in _ancestor_paths():
        name = Path(executable).stem.lower().lstrip("-")
        if name in {"sh", "zsh", "bash", "fish", "dash", "tmux", "cmd", "powershell", "pwsh"}:
            break
        host = _host_from_path(parent, executable)
        if host:
            if not host.endswith("-cli"):
                return host
            candidate = host
    return candidate
