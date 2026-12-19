"""`bindery notes list|show|write --json` (design §12.5).

The person at the keyboard (or the GUI acting for them) reading and editing
notes. Not subject to client permissions (§9) - those govern agents - but
subject to leases: a note an agent is writing is not overwritten from here.
"""

from __future__ import annotations

import datetime as _dt
import sqlite3
from pathlib import Path

from . import leases, portable
from .indexer import is_indexable, iter_markdown, note_title, parse_frontmatter, parse_tags


class NoteError(ValueError):
    """A request the caller must fix; exit code 2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _iso_mtime(path: Path) -> str:
    moment = _dt.datetime.fromtimestamp(path.stat().st_mtime, _dt.timezone.utc).replace(microsecond=0)
    return moment.isoformat().replace("+00:00", "Z")


def _rel(config, path: Path) -> str:
    return portable.nfc(path.relative_to(config.vault.resolve()).as_posix())


def _describe(path: Path, text: str) -> tuple[str, list[str]]:
    meta, body = parse_frontmatter(text)
    return note_title(path, meta, body), parse_tags(meta.get("tags", ""))


def _index_counts(config) -> dict[str, tuple[int, int]]:
    """passages and embedded passages per path, read without changing the index."""
    db = config.db_path
    if not db.is_file():
        return {}
    try:
        with sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True) as conn:
            rows = conn.execute(
                """SELECT n.path, COUNT(c.id), COUNT(v.chunk_id)
                   FROM notes n LEFT JOIN chunks c ON c.note_id = n.id
                   LEFT JOIN vectors v ON v.chunk_id = c.id GROUP BY n.path"""
            ).fetchall()
    except sqlite3.DatabaseError:
        return {}
    return {str(path): (int(passages), int(embedded)) for path, passages, embedded in rows}


def list_notes(config) -> dict:
    counts = _index_counts(config)
    current = leases.all_current(config)
    notes = []
    for path in iter_markdown(config):
        rel = _rel(config, path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        title, tags = _describe(path, text)
        passages, embedded = counts.get(rel, (0, 0))
        notes.append({
            "path": rel, "title": title, "updated_at": _iso_mtime(path), "tags": tags,
            "passages": passages, "embedded": embedded, "lease": leases.public(current.get(rel)),
        })
    return {"notes": notes}


def resolve(config, rel: str, *, must_exist: bool) -> tuple[str, Path]:
    raw = rel.replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw.split("/", 1)[0]:
        raise NoteError("invalid_path", f"not a vault-relative path: {rel!r}")
    rel = portable.nfc(raw)
    parts = rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise NoteError("invalid_path", f"not a vault-relative path: {rel!r}")
    if not rel.lower().endswith(".md"):
        raise NoteError("invalid_path", f"only Markdown notes (.md): {rel!r}")
    vault = config.vault.resolve()
    target = (vault / rel)
    try:
        target.resolve().relative_to(vault)
    except ValueError as exc:
        raise NoteError("invalid_path", f"outside the vault: {rel!r}") from exc
    if not is_indexable(rel, include=config.include, exclude=config.exclude):
        raise NoteError("invalid_path", f"outside the configured index boundary: {rel!r}")
    if must_exist and not target.is_file():
        raise NoteError("not_found", f"no such note: {rel}")
    return rel, target


def show_note(config, rel: str) -> dict:
    rel, target = resolve(config, rel, must_exist=True)
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise NoteError("invalid_input", f"not UTF-8: {rel}") from exc
    title, tags = _describe(target, content)
    return {"path": rel, "title": title, "content": content, "updated_at": _iso_mtime(target),
            "tags": tags, "lease": leases.public(leases.current(config, rel))}


def write_note(config, rel: str, content: str) -> dict:
    """Write under a lease and the vault lock, index it, then ask for a sync.

    Raises ``leases.LeaseHeld`` when someone else is writing the note.
    """
    from . import daemon, sync
    from .indexer import index_path, refresh_embeddings
    from .safeio import update_text
    from .store import Store

    rel, target = resolve(config, rel, must_exist=False)
    holder = leases.holder_for(config)
    leases.acquire(config, rel, holder)
    try:
        body = content.replace("\r\n", "\n")
        with sync.vault_lock(config):
            target.parent.mkdir(parents=True, exist_ok=True)
            update_text(target, lambda _current: body, lock_dir=config.state_dir)
        leases.record_write(config, rel, holder, sync._sha256(body.encode("utf-8")))
        store = Store(config.db_path)
        try:
            index_path(config, store, target)
            refresh_embeddings(config, store, store.chunk_ids_for(rel))
            store.commit()
        finally:
            store.close()
    finally:
        leases.release(config, rel, holder)
    outcome: dict = {"ok": True, "path": rel}
    if daemon.is_running(config):
        outcome["sync"] = {"requested": True, "request_id": daemon.request_sync(config)}
    elif sync.sync_is_configured(config):
        result = sync.run_sync(config, lock_timeout=30.0)
        outcome["sync"] = {"requested": False, "exit_code": result.exit_code}
    else:
        outcome["sync"] = {"requested": False, "exit_code": None}
    return outcome
