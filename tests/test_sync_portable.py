"""Paths and line endings that differ between macOS, Linux and Windows.

Each test syncs real vaults through a real bare repository. The Windows
peer is simulated by patching ``sys.platform``; what is checked is the
policy (what gets written, kept, or reported), not NTFS itself.
"""

from __future__ import annotations

import json
import os
import subprocess
import unicodedata
from pathlib import Path

import pytest

from bindery import portable, sync
from bindery.config import Config


@pytest.fixture(autouse=True)
def posix_by_default(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")


def _case_insensitive(directory: Path) -> bool:
    """True when ``directory``'s filesystem treats ``A`` and ``a`` as one name (APFS, NTFS)."""
    probe = directory / "Bindery-Case-Probe"
    probe.write_bytes(b"")
    try:
        return (directory / "bindery-case-probe").exists()
    finally:
        probe.unlink()


def _normalization_insensitive(directory: Path) -> bool:
    """True when an NFD name and its NFC spelling open the same file (APFS, HFS+)."""
    nfd = unicodedata.normalize("NFD", "probe-é")
    probe = directory / nfd
    probe.write_bytes(b"")
    try:
        return (directory / unicodedata.normalize("NFC", nfd)).exists()
    finally:
        probe.unlink()


def _rename_case(src: Path, dst: Path) -> None:
    """Rename to a spelling that differs only in case, on any filesystem."""
    step = src.with_name(src.name + ".case-step")
    os.rename(src, step)
    os.rename(step, dst)


def _bare(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    return remote


def _config(vault: Path, state: Path) -> Config:
    return Config.resolve(vault=vault, state_dir=state, semantic=False, project="")


def _init(tmp_path: Path, files: dict[str, bytes] | None = None):
    a = tmp_path / "a"
    a.mkdir()
    for name, data in (files or {}).items():
        (a / name).parent.mkdir(parents=True, exist_ok=True)
        (a / name).write_bytes(data)
    remote = _bare(tmp_path)
    ca = _config(a, tmp_path / "state-a")
    assert sync.init_sync(ca, str(remote), write=True).exit_code == 0
    return ca, remote


def _join(ca: Config, remote: Path, tmp_path: Path) -> Config:
    """Give a second vault A's key without syncing it yet."""
    b = tmp_path / "b"
    b.mkdir()
    cb = _config(b, tmp_path / "state-b")
    pa, pb = sync.paths_for(ca), sync.paths_for(cb)
    state_a = json.loads(pa.state.read_text(encoding="utf-8"))
    state_b = {"configured": True, "remote": str(remote), "sync_id": state_a["sync_id"], "machine": sync.machine_label(cb)}
    pb.root.mkdir(parents=True)
    sync._initialise_repo(pb, sync.validate_remote(str(remote)), write=True)
    sync._ensure_format(pb, write=True)
    sync.store_key(cb, state_b, pb, sync.load_key(ca, state_a, pa))
    sync._save_state(pb, state_b)
    return cb


def _head(remote: Path) -> str:
    return subprocess.run(
        ["git", "--git-dir", str(remote), "rev-parse", f"refs/heads/{sync.DEFAULT_BRANCH}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _remote_files(config: Config, remote: Path) -> dict[str, bytes]:
    paths = sync.paths_for(config)
    state = json.loads(paths.state.read_text(encoding="utf-8"))
    master = sync.load_key(config, state, paths)
    head = _head(remote)
    sync._fetch(paths)
    document, _hash, _generation = sync._read_remote_manifest(paths, master, state["sync_id"], head)
    return {
        rel: sync._content_for_entry(paths, master, state["sync_id"], entry, commit=head)
        for rel, entry in sync._manifest_files(document).items()
    }


def _ok(config: Config, **kwargs) -> sync.SyncResult:
    result = sync.run_sync(config, **kwargs)
    assert result.exit_code == 0, result.message
    return result


# --------------------------------------------------------------------------
# Line endings
# --------------------------------------------------------------------------

def test_crlf_note_travels_as_lf_and_the_local_file_is_left_alone(tmp_path):
    ca, remote = _init(tmp_path, {"note.md": b"one\r\ntwo\r\n", "image.bin": b"a\r\nb"})
    _ok(ca)
    assert (ca.vault / "note.md").read_bytes() == b"one\r\ntwo\r\n"
    shared = _remote_files(ca, remote)
    assert shared["note.md"] == b"one\ntwo\n"
    assert shared["image.bin"] == b"a\r\nb"  # binary bytes are never touched

    head = _head(remote)
    _ok(ca)
    assert _head(remote) == head, "an unchanged CRLF note must not look modified"

    cb = _join(ca, remote, tmp_path)
    _ok(cb)
    assert (cb.vault / "note.md").read_bytes() == b"one\ntwo\n"


def test_changing_only_line_endings_is_not_an_edit(tmp_path):
    ca, remote = _init(tmp_path, {"note.md": b"one\ntwo\n"})
    _ok(ca)
    head = _head(remote)
    (ca.vault / "note.md").write_bytes(b"one\r\ntwo\r\n")
    _ok(ca)
    assert _head(remote) == head


def test_windows_editor_and_mac_editor_do_not_conflict(tmp_path):
    ca, remote = _init(tmp_path, {"note.md": b"base\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    _ok(cb)
    # Windows side rewrites the note with CRLF but the same text.
    (ca.vault / "note.md").write_bytes(b"base\r\n")
    _ok(ca)
    # The other side really edits it.
    (cb.vault / "note.md").write_bytes(b"edited\n")
    _ok(cb)
    _ok(ca)
    assert (ca.vault / "note.md").read_bytes() == b"edited\n"
    assert not list(ca.vault.glob("*.conflict-*")) and not list(cb.vault.glob("*.conflict-*"))


def test_crlf_published_by_an_older_peer_is_applied_as_lf_and_republished(tmp_path, monkeypatch):
    ca, remote = _init(tmp_path, {"note.md": b"x\r\ny\r\n"})
    # Behave like a release without normalization on this one run.
    original = sync._vault_bytes
    monkeypatch.setattr(sync, "_vault_bytes", lambda path: path.read_bytes())
    _ok(ca)
    assert _remote_files(ca, remote)["note.md"] == b"x\r\ny\r\n"
    monkeypatch.setattr(sync, "_vault_bytes", original)

    cb = _join(ca, remote, tmp_path)
    _ok(cb)
    assert (cb.vault / "note.md").read_bytes() == b"x\ny\n"
    assert _remote_files(cb, remote)["note.md"] == b"x\ny\n"
    head = _head(remote)
    _ok(cb)
    assert _head(remote) == head
    _ok(ca)
    assert not list(ca.vault.glob("*.conflict-*"))


# --------------------------------------------------------------------------
# Unicode normalization and case
# --------------------------------------------------------------------------

def test_nfd_file_name_is_renamed_to_nfc_and_reported(tmp_path):
    nfd = unicodedata.normalize("NFD", "データ.md")
    nfc = unicodedata.normalize("NFC", "データ.md")
    assert nfd != nfc
    ca, remote = _init(tmp_path, {nfd: b"body\n"})
    result = _ok(ca, include_paths=True)
    names = [p.name for p in ca.vault.iterdir() if p.suffix == ".md"]
    assert nfc in _remote_files(ca, remote) and nfd not in _remote_files(ca, remote)
    if _normalization_insensitive(tmp_path):
        # APFS/HFS+: both spellings already open the one file, so there is
        # nothing to rename; the scan publishes the NFC spelling regardless.
        assert len(names) == 1 and unicodedata.normalize("NFC", names[0]) == nfc
        assert result.status["normalized_paths"] == []
    else:
        assert names == [nfc]
        assert result.status["normalized_paths"] == [nfc]

    # The report is of the last run only.
    assert _ok(ca, include_paths=True).status["normalized_paths"] == []


def test_nfd_and_nfc_twins_block_without_renaming_either(tmp_path):
    if _normalization_insensitive(tmp_path):
        pytest.skip("this filesystem cannot hold an NFD and an NFC twin; the second write replaces the first")
    nfd = unicodedata.normalize("NFD", "café.md")
    nfc = unicodedata.normalize("NFC", "café.md")
    ca, remote = _init(tmp_path, {nfd: b"decomposed\n", nfc: b"composed\n"})
    result = sync.run_sync(ca)
    assert result.exit_code == 2
    assert "Unicode normalization" in result.message
    assert (ca.vault / nfd).read_bytes() == b"decomposed\n"
    assert (ca.vault / nfc).read_bytes() == b"composed\n"


def test_case_only_twins_block_with_both_names(tmp_path):
    if _case_insensitive(tmp_path):
        pytest.skip("this filesystem cannot hold Note.md and note.md at once; the second write replaces the first")
    ca, remote = _init(tmp_path, {"Note.md": b"upper\n", "note.md": b"lower\n"})
    result = sync.run_sync(ca)
    assert result.exit_code == 2
    assert result.status["git"] == "blocked"
    assert "Note.md" in result.message and "note.md" in result.message
    assert (ca.vault / "Note.md").read_bytes() == b"upper\n"
    assert (ca.vault / "note.md").read_bytes() == b"lower\n"


def test_remote_case_twin_of_a_local_file_blocks_before_writing(tmp_path):
    ca, remote = _init(tmp_path, {"Plan.md": b"from A\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    (cb.vault / "plan.md").write_bytes(b"from B\n")
    result = sync.run_sync(cb)
    assert result.exit_code == 2
    assert "case-insensitive" in result.message
    assert sorted(p.name for p in cb.vault.glob("*.md")) == ["plan.md"]
    assert (cb.vault / "plan.md").read_bytes() == b"from B\n"


@pytest.mark.parametrize(("old", "new"), [
    ("journal/entry.md", "journal/Entry.md"),
    ("journal/bindery/daily/entry.md", "journal/Bindery/daily/entry.md"),
    ("journal/bindery/daily/entry.md", "journal/Bindery/Daily/Entry.md"),
])
def test_case_only_rename_reaches_both_peers(tmp_path, old, new):
    body = b"journal entry\n"
    ca, remote = _init(tmp_path, {old: body})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    _ok(cb)

    # Move the file through a distinct spelling, then use the new spelling
    # for each directory as well, even if lookups on this filesystem fold case.
    old_parts = old.split("/")
    new_parts = new.split("/")
    for i, (before, after) in enumerate(zip(old_parts, new_parts)):
        if before != after:
            parent = ca.vault.joinpath(*new_parts[:i])
            _rename_case(parent / before, parent / after)
    _ok(ca)
    _ok(cb)
    for config in (ca, cb):
        assert [p.relative_to(config.vault).as_posix() for p in config.vault.rglob("*.md")] == [new]
        assert (config.vault / new).read_bytes() == body
    shared = _remote_files(ca, remote)
    assert shared[new] == body and old not in shared
    _ok(cb)
    _ok(ca)
    assert _remote_files(ca, remote) == shared


def test_existing_directory_spelling_does_not_rename_incoming_notes(tmp_path):
    old = "journal/bindery/entry.md"
    disk_name = "journal/Bindery/entry.md"
    ca, remote = _init(tmp_path, {old: b"journal entry\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    (cb.vault / disk_name).parent.mkdir(parents=True)
    # A local-only file keeps the pre-existing directory from being removed.
    (cb.vault / "journal/Bindery/local.tmp").write_bytes(b"local\n")
    expected = disk_name if _case_insensitive(cb.vault) else old

    _ok(cb)
    assert [p.relative_to(cb.vault).as_posix() for p in cb.vault.rglob("*.md")] == [expected]
    head = _head(remote)
    _ok(cb)
    assert _head(remote) == head
    shared = _remote_files(ca, remote)
    assert old in shared and disk_name not in shared

    # Subsequent writes from a peer using the shared path still update the note.
    (ca.vault / old).write_bytes(b"appended journal entry\n")
    _ok(ca)
    _ok(cb)
    assert (cb.vault / expected).read_bytes() == b"appended journal entry\n"


@pytest.mark.parametrize("remote_advanced", [False, True])
def test_interrupted_case_rename_under_existing_directory_resumes(tmp_path, monkeypatch, remote_advanced):
    old = "journal/Bindery/entry.md"
    new = "journal/bindery/entry.md"
    body = b"edited journal entry\n"
    ca, remote = _init(tmp_path, {old: b"journal entry\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    _ok(cb)
    keep = cb.vault / "journal/Bindery/local.tmp"
    keep.write_bytes(b"local data\n")
    (ca.vault / old).write_bytes(body)
    _rename_case((ca.vault / old).parent, (ca.vault / new).parent)
    _ok(ca)

    original_write = sync.atomic_write

    def stop_after_write(path, data):
        original_write(path, data)
        if path == cb.vault / new:
            raise OSError("simulated stop after writing the renamed note")

    with monkeypatch.context() as patch:
        patch.setattr(sync, "atomic_write", stop_after_write)
        assert sync.run_sync(cb).exit_code == 1

    expected_notes = []
    if remote_advanced:
        # Advancing the remote prevents reuse of the interrupted plan.
        (ca.vault / "next.md").write_bytes(b"next entry\n")
        _ok(ca)
        expected_notes.append("next.md")
    _ok(cb)
    assert keep.read_bytes() == b"local data\n"
    expected = old if _case_insensitive(cb.vault) else new
    expected_notes.append(expected)
    assert sorted(p.relative_to(cb.vault).as_posix() for p in cb.vault.rglob("*.md")) == sorted(expected_notes)
    assert (cb.vault / expected).read_bytes() == body
    shared = _remote_files(ca, remote)
    assert shared[new] == body and old not in shared


def test_resync_after_local_case_correction_ignores_stale_checkpoint(tmp_path):
    old = "journal/bindery/entry.md"
    new = "journal/Bindery/entry.md"
    ca, remote = _init(tmp_path, {old: b"base\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    _ok(cb)

    # A legacy peer republishes the path under a different spelling. B
    # has the updated bytes under the old spelling and a stale checkpoint.
    (ca.vault / old).write_bytes(b"remote edit\n")
    _rename_case((ca.vault / old).parent, (ca.vault / new).parent)
    _ok(ca)
    (cb.vault / old).write_bytes(b"remote edit\n")
    result = sync.run_sync(cb)
    assert result.exit_code == 2
    assert result.status["git"] == "blocked"
    assert old in result.message and new in result.message
    assert (cb.vault / old).read_bytes() == b"remote edit\n"

    _rename_case((cb.vault / old).parent, (cb.vault / new).parent)
    result = _ok(cb)
    assert result.status["git"] == "ok"
    assert result.status["blocked_reason"] is None
    assert [p.relative_to(cb.vault).as_posix() for p in cb.vault.rglob("*.md")] == [new]
    assert (cb.vault / new).read_bytes() == b"remote edit\n"
    _ok(ca)


# --------------------------------------------------------------------------
# Names Windows cannot hold
# --------------------------------------------------------------------------

@pytest.mark.parametrize("rel, ok", [
    ("notes/plain.md", True),
    ("日本語/メモ.md", True),
    ("a:b.md", False),
    ("what?.md", False),
    ('say "hi".md', False),
    ("dir/con.md", False),
    ("CON", False),
    ("Aux.txt", False),
    ("com1.md", False),
    ("com10.md", True),
    ("console.md", True),
    ("trailing./x.md", False),
    ("trailing .md", True),
    ("space /x.md", False),
    ("tab\there.md", False),
])
def test_windows_name_rules(rel, ok):
    assert (portable.windows_name_problem(rel) is None) is ok


@pytest.mark.skipif(os.name == "nt", reason="requires a filesystem that can create POSIX-only names")
def test_posix_reports_names_a_windows_peer_cannot_write(tmp_path):
    ca, remote = _init(tmp_path, {"a:b.md": b"colon\n", "con.md": b"device\n", "fine.md": b"ok\n"})
    result = _ok(ca, include_paths=True)
    assert result.status["unportable_paths"] == ["a:b.md", "con.md"]
    assert result.status["unportable_count"] == 2
    # POSIX peers still sync them normally.
    assert set(_remote_files(ca, remote)) >= {"a:b.md", "con.md", "fine.md"}
    assert sync.sync_status(ca)["unportable_count"] == 2


def test_windows_peer_keeps_but_does_not_write_unrepresentable_names(tmp_path, monkeypatch):
    ca, remote = _init(tmp_path)
    cb = _join(ca, remote, tmp_path)
    monkeypatch.setattr(sync.sys, "platform", "win32")

    # Publish the POSIX peer's files directly to the bare remote so this test
    # also exercises the receiving side on a native Windows filesystem.
    paths = sync.paths_for(ca)
    state = sync._load_state(paths)
    master = sync.load_key(ca, state, paths)
    sync_id = state["sync_id"]
    name = "odd?.md"

    def publish(files, previous_head=None):
        previous_hash, generation = None, 0
        if previous_head:
            sync._fetch(paths)
            _, previous_hash, generation = sync._read_remote_manifest(paths, master, sync_id, previous_head)
        entries = {
            rel: {"sha256": sync._sha256(data), "size": len(data), "machine": state["machine"]}
            for rel, data in files.items()
        }
        sync._write_encrypted_tree(
            paths, ca, master, sync_id, entries, generation + 1, previous_hash,
            read_previous=files.get,
        )
        commit = sync._git_commit(paths, local_head=None, remote_head=previous_head)
        sync._push(paths, commit)

    publish({name: b"v1\n", "fine.md": b"ok\n"})
    result = _ok(cb, include_paths=True)
    assert (cb.vault / "fine.md").read_bytes() == b"ok\n"
    assert sorted(path.name for path in cb.vault.glob("*.md")) == ["fine.md"]
    assert result.status["unportable_paths"] == [name]
    assert _remote_files(cb, remote)[name] == b"v1\n", "a Windows peer must not publish a deletion"

    (cb.vault / "from-windows.md").write_bytes(b"hello\r\n")
    _ok(cb)
    files = _remote_files(cb, remote)
    assert files["from-windows.md"] == b"hello\n"
    assert files[name] == b"v1\n"
    publish({**files, name: b"v2\n"}, _head(remote))
    _ok(cb)
    assert sorted(path.name for path in cb.vault.glob("*.md")) == ["fine.md", "from-windows.md"]
    assert _remote_files(cb, remote)[name] == b"v2\n"
    if os.name != "nt":
        monkeypatch.setattr(sync.sys, "platform", "linux")
        _ok(ca)
        assert (ca.vault / name).read_bytes() == b"v2\n"
        assert (ca.vault / "from-windows.md").read_bytes() == b"hello\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows uses backslashes as path separators")
def test_backslash_in_a_posix_name_is_skipped_and_reported(tmp_path):
    ca, remote = _init(tmp_path, {"back\\slash.md": b"odd\n", "fine.md": b"ok\n"})
    result = _ok(ca, include_paths=True)
    assert result.status["skipped_paths"] == ["back\\slash.md"]
    assert result.status["skipped_count"] == 1
    shared = _remote_files(ca, remote)
    assert "fine.md" in shared
    assert not any("slash" in rel for rel in shared)
    assert (ca.vault / "back\\slash.md").read_bytes() == b"odd\n"
