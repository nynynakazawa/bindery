"""Crash-safe, multi-process-safe writes to the vault.

Two agents mean two ``bindery serve`` processes, and the interesting race is
not in SQLite - WAL and a busy timeout already handle that - but in the
Markdown files, which have no transactions at all. ``memory_learn`` appends to
one journal file per day, so both agents read the same file, add their own
entry, and write the whole thing back:

    Claude                          Codex
    read journal -> A
                                    read journal -> A
    write A + claude's entry
                                    write A + codex's entry   <- Claude's entry is gone

Nothing errors. The file stays valid Markdown. One agent's memory simply never
existed. That is the worst failure mode this project can have, because the
whole premise is that what one agent writes, the other one reads.

Two mechanisms fix it, and both are needed:

*Locking* serialises the read-modify-write, so the second writer sees the first
writer's entry before adding its own.

*Atomic replacement* means a write is never partially visible. ``write_text``
truncates the file and then writes into it, so a crash - or a reader arriving
mid-write - sees a half-written note. Writing to a temporary file and renaming
it over the target makes the switch a single filesystem operation: readers see
either the whole old file or the whole new one, never a mixture. This is also
why readers do not need the lock.

Lock files live in the state directory rather than beside the notes, so the
vault stays a clean set of Markdown files that Obsidian and git can own.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

#: How long to wait for another process to finish its update before giving up.
#: Generous, because the critical section is a read and a write of one small
#: file - if it takes longer than this, something is wrong and failing loudly
#: beats corrupting the note.
LOCK_TIMEOUT = 10.0

#: Retry interval while the lock is held elsewhere.
LOCK_POLL = 0.02


class LockTimeout(RuntimeError):
    """Another process held the lock for longer than the caller would wait."""


class ConcurrentUpdate(RuntimeError):
    """A file changed while a read-modify-write operation was in progress."""


def lock_file_for(target: Path, lock_dir: Path) -> Path:
    """Where the lock for ``target`` lives.

    Keyed by the resolved path so that two processes reaching the same note by
    different routes - a symlinked vault, a relative path - still contend for
    the same lock.
    """
    key = hashlib.sha256(str(Path(target).resolve()).encode("utf-8")).hexdigest()[:16]
    return lock_dir / "locks" / f"{key}.lock"


def _acquire(handle, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:  # pragma: no cover - Windows
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise LockTimeout(f"could not lock within {timeout}s")
            time.sleep(LOCK_POLL)


def _release(handle) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


@contextmanager
def file_lock(target: Path, lock_dir: Path, timeout: float = LOCK_TIMEOUT) -> Iterator[None]:
    """Hold an exclusive advisory lock covering ``target``.

    Advisory, so it only excludes other Bindery processes - an external editor
    writing the same file at the same moment is out of scope, and no lock a
    user-space program can take would stop it anyway.
    """
    lock = lock_file_for(target, lock_dir)
    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock, "a+b")
    try:
        _acquire(handle, timeout)
        try:
            yield
        finally:
            _release(handle)
    finally:
        handle.close()


def _fsync_dir(directory: Path) -> None:
    """Persist the rename itself, not just the bytes it points at."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:  # pragma: no cover - not supported everywhere
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover - directory fsync is a no-op on some filesystems
        pass
    finally:
        os.close(fd)


def _replace_file(source: Path, target: Path) -> None:
    # Windows readers can briefly deny deletion of the destination.
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33} or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def atomic_write(path: Path, text: str | bytes, *, encoding: str = "utf-8") -> None:
    """Replace ``path`` with ``text`` in a single, all-or-nothing step.

    The temporary file is created in the destination directory because
    ``os.replace`` is only atomic within one filesystem.
    """
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if isinstance(text, bytes):
            with os.fdopen(fd, "wb") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        _replace_file(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(directory)


def _file_snapshot(path: Path) -> tuple[bool, str, str]:
    """Return existence, text, and a digest for one configuration file."""
    if not path.exists():
        return False, "", ""
    raw = path.read_bytes()
    return True, raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def _backup_path(path: Path) -> Path:
    """Choose a backup name without replacing an earlier backup."""
    plain = path.with_suffix(path.suffix + ".bak")
    if not plain.exists():
        return plain
    stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime())
    candidate = path.with_name(f"{path.name}.bak.{stamp}.{time.time_ns() % 1_000_000:06d}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(
            f"{path.name}.bak.{stamp}.{time.time_ns() % 1_000_000:06d}.{counter}"
        )
        counter += 1
    return candidate


def _backup_text(path: Path, text: str) -> Path:
    """Back up a UTF-8 configuration file using a recoverable unique name."""
    backup = _backup_path(path)
    atomic_write(backup, text)
    return backup


def atomic_config_update(
    path: Path,
    transform: Callable[[str], str],
    *,
    lock_dir: Path,
    backup: bool = True,
    timeout: float = LOCK_TIMEOUT,
) -> str:
    """Safely apply a read-modify-write transformation to a config file.

    The lock coordinates Bindery writers. The digest check also detects an
    external writer that does not use Bindery's lock. Such a race is retried
    once with fresh input; a second race leaves the file untouched and fails.
    """
    for attempt in range(2):
        with file_lock(path, lock_dir, timeout):
            existed, current, digest = _file_snapshot(path)
            updated = transform(current)
            now_existed, _now, now_digest = _file_snapshot(path)
            if (existed, digest) != (now_existed, now_digest):
                if attempt == 0:
                    continue
                raise ConcurrentUpdate(f"{path} changed during update")
            if updated == current:
                return updated
            if existed and backup:
                _backup_text(path, current)
            atomic_write(path, updated)
            return updated
    raise ConcurrentUpdate(f"{path} changed during update")


def update_text(
    path: Path,
    transform: Callable[[str], str],
    *,
    lock_dir: Path,
    timeout: float = LOCK_TIMEOUT,
) -> str:
    """Read, transform, and write ``path`` with nobody else in between.

    ``transform`` receives the current contents (empty string if the file does
    not exist) and returns the full new contents. It runs while the lock is
    held, so it must not block on anything slow.
    """
    with file_lock(path, lock_dir, timeout):
        current = ""
        if path.exists():
            current = path.read_text(encoding="utf-8")
        updated = transform(current)
        atomic_write(path, updated)
    return updated
