"""Paths and line endings that differ between macOS, Linux and Windows.

Each test syncs real vaults through a real bare repository. The Windows
peer is simulated by patching ``sys.platform``; what is checked is the
policy (what gets written, kept, or reported), not NTFS itself.
"""

from __future__ import annotations

import json
import subprocess
import unicodedata
from pathlib import Path

import pytest

from bindery import portable, sync
from bindery.config import Config


@pytest.fixture(autouse=True)
def posix_by_default(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")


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
    assert names == [nfc]
    assert result.status["normalized_paths"] == [nfc]
    assert nfc in _remote_files(ca, remote)

    # The report is of the last run only.
    assert _ok(ca, include_paths=True).status["normalized_paths"] == []


def test_nfd_and_nfc_twins_block_without_renaming_either(tmp_path):
    nfd = unicodedata.normalize("NFD", "café.md")
    nfc = unicodedata.normalize("NFC", "café.md")
    ca, remote = _init(tmp_path, {nfd: b"decomposed\n", nfc: b"composed\n"})
    result = sync.run_sync(ca)
    assert result.exit_code == 2
    assert "Unicode normalization" in result.message
    assert (ca.vault / nfd).read_bytes() == b"decomposed\n"
    assert (ca.vault / nfc).read_bytes() == b"composed\n"


def test_case_only_twins_block_with_both_names(tmp_path):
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


def test_posix_reports_names_a_windows_peer_cannot_write(tmp_path):
    ca, remote = _init(tmp_path, {"a:b.md": b"colon\n", "con.md": b"device\n", "fine.md": b"ok\n"})
    result = _ok(ca, include_paths=True)
    assert result.status["unportable_paths"] == ["a:b.md", "con.md"]
    assert result.status["unportable_count"] == 2
    # POSIX peers still sync them normally.
    assert set(_remote_files(ca, remote)) >= {"a:b.md", "con.md", "fine.md"}
    assert sync.sync_status(ca)["unportable_count"] == 2


def test_windows_peer_keeps_but_does_not_write_unrepresentable_names(tmp_path, monkeypatch):
    ca, remote = _init(tmp_path, {"a:b.md": b"colon v1\n", "fine.md": b"ok\n"})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)

    monkeypatch.setattr(sync.sys, "platform", "win32")
    result = _ok(cb, include_paths=True)
    assert (cb.vault / "fine.md").read_bytes() == b"ok\n"
    assert not (cb.vault / "a:b.md").exists()
    assert result.status["unportable_paths"] == ["a:b.md"]
    assert _remote_files(cb, remote)["a:b.md"] == b"colon v1\n", "a Windows peer must not publish a deletion"

    (cb.vault / "from-windows.md").write_bytes(b"hello\r\n")
    _ok(cb)
    monkeypatch.setattr(sync.sys, "platform", "linux")
    (ca.vault / "a:b.md").write_bytes(b"colon v2\n")
    _ok(ca)
    assert (ca.vault / "from-windows.md").read_bytes() == b"hello\n"

    monkeypatch.setattr(sync.sys, "platform", "win32")
    _ok(cb)
    assert not (cb.vault / "a:b.md").exists()
    assert _remote_files(cb, remote)["a:b.md"] == b"colon v2\n"

    monkeypatch.setattr(sync.sys, "platform", "linux")
    _ok(ca)
    assert (ca.vault / "a:b.md").read_bytes() == b"colon v2\n"


def test_backslash_in_a_posix_name_is_skipped_and_reported(tmp_path):
    ca, remote = _init(tmp_path, {"back\\slash.md": b"odd\n", "fine.md": b"ok\n"})
    result = _ok(ca, include_paths=True)
    assert result.status["skipped_paths"] == ["back\\slash.md"]
    assert result.status["skipped_count"] == 1
    shared = _remote_files(ca, remote)
    assert "fine.md" in shared
    assert not any("slash" in rel for rel in shared)
    assert (ca.vault / "back\\slash.md").read_bytes() == b"odd\n"
