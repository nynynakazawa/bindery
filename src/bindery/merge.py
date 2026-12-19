"""Two-stage automatic merging of notes both sides changed (design §7).

Stage one is ``git merge-file``: deterministic, the same on every machine and
OS, and already a dependency of sync. It runs inside the sync, under the sync
lock, and either produces a clean merge or nothing.

Stage two runs a command the user configured (``merge_command`` in
``<state-dir>/settings.json``) - any CLI: claude, codex, gemini, an ollama
wrapper, a script. It runs *after* the sync, outside every lock, because an
LLM can take minutes. Until it succeeds, the sync has already kept both
versions (the primary path and a ``.conflict-<sha12>.md`` copy), which is
also exactly what is left behind whenever stage two fails, so no failure can
lose either side.

The command is an argv array, never a shell string. Note names and contents
reach it only as placeholder substitutions inside single arguments, so they
cannot inject a command.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import platforms
from .redact import contains_secret
from .safeio import atomic_write

#: Placeholders a merge_command argument may contain.
PLACEHOLDERS = ("{base}", "{local}", "{remote}", "{output}", "{path}")
DEFAULT_TIMEOUT = 120.0
#: After an authentication failure, stage two is not retried for this long
#: unless the settings change.
AUTH_BACKOFF_SECONDS = 3600
#: Words in a failing command's output that mean "log in again".
AUTH_MARKERS = (
    "unauthorized", "401", "not logged in", "login", "log in", "authenticate",
    "authentication", "expired", "credentials", "api key",
)
#: How many failures status keeps; older ones are dropped.
MAX_FAILURES = 50

_MARKER_LINE = re.compile(r"^(<{7}|>{7})( |$)|^={7}$", re.MULTILINE)


class MergeSettingsError(ValueError):
    """settings.json has a merge_command Bindery will not run."""


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

def settings_path(state_dir: Path) -> Path:
    return Path(state_dir) / "settings.json"


def load_settings(state_dir: Path) -> dict:
    try:
        value = json.loads(settings_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def merge_command(settings: dict) -> list[str] | None:
    """The configured argv, or None. A shell string is refused, not split."""
    command = settings.get("merge_command")
    if command in (None, [], ""):
        return None
    if not isinstance(command, list) or not command or not all(isinstance(a, str) and a for a in command):
        raise MergeSettingsError("merge_command must be a non-empty array of strings (argv), not a shell string")
    return list(command)


def merge_timeout(settings: dict) -> float:
    raw = settings.get("merge_timeout_seconds", DEFAULT_TIMEOUT)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def settings_fingerprint(settings: dict) -> str:
    relevant = {"merge_command": settings.get("merge_command"), "merge_timeout_seconds": settings.get("merge_timeout_seconds")}
    return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# Stage one: git merge-file
# --------------------------------------------------------------------------

def three_way(base: bytes, local: bytes, remote: bytes, *, work_dir: Path) -> bytes | None:
    """Merge with ``git merge-file``; None unless the merge is clean.

    The working files live under ``work_dir`` (inside the per-vault state
    directory, 0700), never in the vault, and are removed afterwards.
    """
    if local == remote:
        return local
    if base == local:
        return remote
    if base == remote:
        return local
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        work_dir.chmod(0o700)
    except OSError:
        pass
    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        root = Path(tmp)
        files = {}
        for name, data in (("local", local), ("base", base), ("remote", remote)):
            files[name] = root / f"{name}.md"
            files[name].write_bytes(data)
        try:
            result = subprocess.run(
                ["git", "merge-file", "-p", "-L", "local", "-L", "base", "-L", "remote",
                 str(files["local"]), str(files["base"]), str(files["remote"])],
                capture_output=True, check=False, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return None
    # Exit status is the number of conflicts; negative values are errors.
    if result.returncode != 0:
        return None
    return result.stdout


# --------------------------------------------------------------------------
# Validation of a stage-two result (§7.3)
# --------------------------------------------------------------------------

def _front_matter_state(text: str) -> str:
    """'none', 'ok', or 'broken' for a leading YAML front matter block."""
    if not text.startswith("---"):
        return "none"
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return "none"
    for line in lines[1:]:
        if line.strip() == "---":
            return "ok"
    return "broken"


def validate_output(output: bytes, local: bytes, remote: bytes) -> str | None:
    """Return why ``output`` must be rejected, or None to accept it."""
    try:
        text = output.decode("utf-8")
        local_text = local.decode("utf-8")
        remote_text = remote.decode("utf-8")
    except UnicodeDecodeError:
        return "output is not UTF-8"
    if _MARKER_LINE.search(text):
        return "output still contains conflict markers"
    if not text.strip() and (local_text.strip() or remote_text.strip()):
        return "output is empty"
    if len(output) > 2 * max(len(local), len(remote)) + 4096:
        return "output is implausibly large"
    state = _front_matter_state(text)
    if state == "broken":
        return "front matter is not closed"
    if state == "none" and "ok" in (_front_matter_state(local_text), _front_matter_state(remote_text)):
        return "front matter was removed"
    known = set(local_text.splitlines()) | set(remote_text.splitlines())
    for line in text.splitlines():
        if line not in known and contains_secret(line):
            return "output introduces secret-like content"
    return None


def is_auth_failure(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in AUTH_MARKERS)


# --------------------------------------------------------------------------
# Stage two: run merge_command
# --------------------------------------------------------------------------

class CommandResult:
    __slots__ = ("ok", "output", "reason", "auth")

    def __init__(self, ok: bool, output: bytes = b"", reason: str = "", auth: bool = False) -> None:
        self.ok, self.output, self.reason, self.auth = ok, output, reason, auth


def run_merge_command(command: list[str], rel: str, base: bytes, local: bytes, remote: bytes,
                      *, work_dir: Path, timeout: float) -> CommandResult:
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        work_dir.chmod(0o700)
    except OSError:
        pass
    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        root = Path(tmp)
        names = {"base": root / "base.md", "local": root / "local.md", "remote": root / "remote.md",
                 "output": root / "output.md"}
        names["base"].write_bytes(base)
        names["local"].write_bytes(local)
        names["remote"].write_bytes(remote)
        values = {"{base}": str(names["base"]), "{local}": str(names["local"]), "{remote}": str(names["remote"]),
                  "{output}": str(names["output"]), "{path}": rel}

        def substitute(arg: str) -> str:
            for key, value in values.items():
                arg = arg.replace(key, value)
            return arg

        argv = [substitute(arg) for arg in command]
        resolved = shutil.which(argv[0])
        if resolved is None and not Path(argv[0]).is_file():
            return CommandResult(False, reason=f"merge command not found: {command[0]}")
        env = dict(os.environ)
        env.update({
            "BINDERY_MERGE_BASE": values["{base}"], "BINDERY_MERGE_LOCAL": values["{local}"],
            "BINDERY_MERGE_REMOTE": values["{remote}"], "BINDERY_MERGE_OUTPUT": values["{output}"],
            "BINDERY_MERGE_PATH": rel,
        })
        try:
            process = subprocess.Popen(
                [resolved or argv[0], *argv[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd=root, env=env, **platforms.process_group_options(),
            )
        except OSError as exc:
            return CommandResult(False, reason=f"merge command could not start: {exc.__class__.__name__}")
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            platforms.kill_process_tree(process)
            process.communicate()
            return CommandResult(False, reason=f"merge command timed out after {int(timeout)}s")
        if process.returncode != 0:
            detail = (stderr + b"\n" + stdout).decode("utf-8", "replace")
            if is_auth_failure(detail):
                return CommandResult(False, reason="merge command needs to log in again", auth=True)
            return CommandResult(False, reason=f"merge command exited with status {process.returncode}")
        if not names["output"].is_file():
            return CommandResult(False, reason="merge command did not write {output}")
        return CommandResult(True, names["output"].read_bytes())


# --------------------------------------------------------------------------
# Resolver: applies pending stage-two merges recorded by the sync
# --------------------------------------------------------------------------

def _record_failure(state: dict, path: str, reason: str, at: str) -> dict:
    failure = {"path": path, "reason": reason, "at": at}
    failures = [f for f in state.get("merge_failures", []) if isinstance(f, dict)]
    failures.append(failure)
    state["merge_failures"] = failures[-MAX_FAILURES:]
    return failure


def resolve_pending(config, *, now: float | None = None) -> list[dict]:
    """Run merge_command on each pending conflict. Returns daemon events.

    Safe to call at any time: it does nothing without a configured command,
    while an authentication back-off is in force, or when there is nothing
    pending. A pending entry whose files changed since the sync recorded it
    (the user resolved it by hand, or a later sync moved on) is dropped.
    """
    from . import sync

    now = time.time() if now is None else now
    events: list[dict] = []
    paths = sync.paths_for(config)
    state = sync._load_state(paths)
    pending = [p for p in state.get("pending_merges", []) if isinstance(p, dict)]
    if not pending:
        return events
    settings = load_settings(config.state_dir)
    at = sync._now()
    try:
        command = merge_command(settings)
    except MergeSettingsError as exc:
        with sync.sync_lock(config, timeout=30):
            state = sync._load_state(paths)
            for item in state.get("pending_merges", []):
                if isinstance(item, dict):
                    events.append({"event": "merge_failed", "path": item.get("path"), "reason": str(exc)})
                    _record_failure(state, str(item.get("path")), str(exc), at)
            state["pending_merges"] = []
            sync._save_state(paths, state)
        return events
    if command is None:
        return events
    fingerprint = settings_fingerprint(settings)
    auth = state.get("merge_auth_required")
    if isinstance(auth, dict) and auth.get("fingerprint") == fingerprint and now - float(auth.get("epoch", 0)) < AUTH_BACKOFF_SECONDS:
        return events

    master = sync.load_key(config, state, paths)
    sync_id = str(state.get("sync_id", ""))
    timeout = merge_timeout(settings)
    work_dir = paths.root / "merge"
    resolved: set[str] = set()
    failures: list[tuple[str, str]] = []
    auth_hit = False
    for item in pending:
        rel = str(item.get("path", ""))
        conflict = str(item.get("conflict_path", ""))
        try:
            sync._safe_rel(rel)
            sync._safe_rel(conflict)
        except sync.SyncBlocked:
            resolved.add(rel)
            continue
        primary_path, conflict_path = config.vault / rel, config.vault / conflict
        if sync._current_sha(primary_path) != item.get("primary_sha256") or sync._current_sha(conflict_path) != item.get("conflict_sha256"):
            resolved.add(rel)
            continue
        try:
            base = sync._read_object_at(paths, master, sync_id, str(item.get("base_commit")), str(item.get("base_object")))
        except sync.SyncError:
            failures.append((rel, "the common ancestor is no longer available"))
            resolved.add(rel)
            continue
        if sync._sha256(base) != item.get("base_sha256"):
            failures.append((rel, "the common ancestor does not match the recorded hash"))
            resolved.add(rel)
            continue
        local = sync._vault_bytes(primary_path)
        remote = sync._vault_bytes(conflict_path)
        result = run_merge_command(command, rel, base, local, remote, work_dir=work_dir, timeout=timeout)
        if result.auth:
            auth_hit = True
            break
        if not result.ok:
            failures.append((rel, result.reason))
            resolved.add(rel)
            continue
        output = result.output.replace(b"\r\n", b"\n")
        reason = validate_output(output, local, remote)
        if reason:
            failures.append((rel, reason))
            resolved.add(rel)
            continue
        with sync.vault_lock(config):
            if sync._current_sha(primary_path) != item.get("primary_sha256") or sync._current_sha(conflict_path) != item.get("conflict_sha256"):
                resolved.add(rel)
                continue
            atomic_write(primary_path, output)
            conflict_path.unlink(missing_ok=True)
        resolved.add(rel)
        events.append({"event": "merged", "path": rel, "stage": "command"})

    with sync.sync_lock(config, timeout=30):
        state = sync._load_state(paths)
        state["pending_merges"] = [
            p for p in state.get("pending_merges", [])
            if isinstance(p, dict) and str(p.get("path")) not in resolved
        ]
        for rel, reason in failures:
            _record_failure(state, rel, reason, at)
            events.append({"event": "merge_failed", "path": rel, "reason": reason})
        if auth_hit:
            state["merge_auth_required"] = {"command": command[0], "at": at, "epoch": now, "fingerprint": fingerprint}
            events.append({"event": "auth_required", "command": command[0]})
        elif state.get("merge_auth_required") and (resolved or failures):
            # The command ran far enough to produce or reject a result, so
            # whatever login it needed is in place again.
            state["merge_auth_required"] = None
        sync._save_state(paths, state)
    return events
