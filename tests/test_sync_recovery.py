"""Recovery from interrupted syncs and missing or unreadable encrypted objects.

Each test starts from a state an earlier version left a machine stuck in -
"encrypted object ... is missing" held as ``blocked``, git lock files left by
a killed process, a transaction whose objects are gone - and checks that the
next sync finishes on its own, without losing a version.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from bindery import sync
from bindery.config import Config


@pytest.fixture(autouse=True)
def non_keychain(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")


def _bare(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    return remote


def _pair(a, b, remote, tmp_path):
    ca = Config.resolve(vault=a, state_dir=tmp_path / "state-a", semantic=False)
    cb = Config.resolve(vault=b, state_dir=tmp_path / "state-b", semantic=False)
    assert sync.init_sync(ca, str(remote), write=True).exit_code == 0
    assert sync.run_sync(ca).exit_code == 0
    pa, pb = sync.paths_for(ca), sync.paths_for(cb)
    state_a = json.loads(pa.state.read_text(encoding="utf-8"))
    state_b = {
        "configured": True,
        "remote": str(remote),
        "sync_id": state_a["sync_id"],
        "machine": sync.machine_label(cb),
    }
    pb.root.mkdir(parents=True)
    sync._initialise_repo(pb, sync.validate_remote(str(remote)), write=True)
    sync._ensure_format(pb, write=True)
    sync.store_key(cb, state_b, pb, sync.load_key(ca, state_a, pa))
    sync._save_state(pb, state_b)
    assert sync.run_sync(cb).exit_code == 0
    return ca, cb


def _state(config) -> dict:
    return json.loads(sync.paths_for(config).state.read_text(encoding="utf-8"))


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@invalid"}
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env).stdout.decode().strip()


def _object_for(config, rel: str) -> str:
    master = sync.load_key(config, _state(config), sync.paths_for(config))
    return sync.object_id(sync.derive_keys(master)[1], rel)


def _push_commit_without(tmp_path: Path, remote: Path, obj: str, *, manifest: bytes | None = None) -> None:
    """Publish a remote commit whose tree lacks ``objects/<obj>.enc``.

    This is the state "encrypted object ... is missing" reported: the
    manifest of the remote's newest commit names an object the commit does
    not carry.
    """
    scratch = tmp_path / f"scratch-{obj[:6]}"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(remote), str(scratch)], check=True, capture_output=True)
    _git(scratch, "rm", "-q", f"objects/{obj}.enc")
    if manifest is not None:
        (scratch / "manifest.enc").write_bytes(manifest)
        _git(scratch, "add", "manifest.enc")
    _git(scratch, "commit", "-q", "-m", "drop object")
    _git(scratch, "push", "-q", "origin", "HEAD:main")


def test_a_failing_git_read_is_a_retryable_error_not_blocked(tmp_path, monkeypatch):
    # Regression: _git_show returned b"" for *any* git failure - an OOM-killed
    # or out-of-memory git included - and that became "encrypted object ...
    # is missing", a blocked sync waiting for a person.
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "note.md").write_text("one", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)
    (a / "note.md").write_text("two", encoding="utf-8")
    assert sync.run_sync(ca).exit_code == 0

    real_git = sync._git
    obj = _object_for(cb, "note.md")

    def oom_git(paths, *args, **kwargs):
        if args[:1] == ("show",) and args[1].endswith(f"objects/{obj}.enc"):
            return subprocess.CompletedProcess(["git", *args], -9, b"", b"")
        # The batched read must fail the same way, and fall back to the
        # per-object read rather than mistake the failure for absence.
        if args[:2] == ("cat-file", "--batch") and f"objects/{obj}.enc".encode() in (kwargs.get("input_data") or b""):
            return subprocess.CompletedProcess(["git", *args], -9, b"", b"")
        return real_git(paths, *args, **kwargs)

    monkeypatch.setattr(sync, "_git", oom_git)
    # Nothing on B holds "two" yet, so the read cannot be recovered locally.
    result = sync.run_sync(cb)
    assert result.exit_code == 1
    state = _state(cb)
    assert state["git"] == "error"
    assert not state.get("blocked_reason")
    assert "git could not read" in state["last_error"]
    assert "sync_in_progress" not in state

    monkeypatch.setattr(sync, "_git", real_git)
    assert sync.run_sync(cb).exit_code == 0
    assert (b / "note.md").read_text(encoding="utf-8") == "two"
    assert _state(cb)["git"] == "ok"


def test_a_failing_git_read_is_served_from_an_exact_local_copy(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "note.md").write_text("same", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)
    (a / "other.md").write_text("new", encoding="utf-8")
    assert sync.run_sync(ca).exit_code == 0

    real_git = sync._git
    obj = _object_for(cb, "note.md")

    def flaky_git(paths, *args, **kwargs):
        if args[:1] == ("show",) and args[1].endswith(f"objects/{obj}.enc"):
            return subprocess.CompletedProcess(["git", *args], 128, b"", b"fatal: Out of memory, malloc failed")
        if args[:2] == ("cat-file", "--batch") and f"objects/{obj}.enc".encode() in (kwargs.get("input_data") or b""):
            return subprocess.CompletedProcess(["git", *args], 128, b"", b"fatal: Out of memory, malloc failed")
        return real_git(paths, *args, **kwargs)

    monkeypatch.setattr(sync, "_git", flaky_git)
    assert sync.run_sync(cb).exit_code == 0
    assert (b / "other.md").read_text(encoding="utf-8") == "new"
    assert (b / "note.md").read_text(encoding="utf-8") == "same"


def test_a_remote_commit_missing_an_object_recovers_and_is_repaired(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for vault in (a, b, c):
        vault.mkdir()
    (a / "note.md").write_text("kept", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)
    obj = _object_for(ca, "note.md")
    _push_commit_without(tmp_path, remote, obj)
    # B has the version only as plaintext: remove its own ciphertext copy
    # so the vault is the source that is used.
    (sync.paths_for(cb).repo / "objects" / f"{obj}.enc").unlink()

    result = sync.run_sync(cb)
    assert result.exit_code == 0, result.message
    state = _state(cb)
    assert state["git"] == "ok"
    assert state["recovered_objects"]["count"] == 1
    assert (b / "note.md").read_text(encoding="utf-8") == "kept"
    # The repair commit carries the object again ...
    head = subprocess.run(["git", "--git-dir", str(remote), "ls-tree", "--name-only", "main", "objects/"],
                          capture_output=True, text=True, check=True).stdout
    assert f"objects/{obj}.enc" in head

    # ... so a machine with no copy of its own can join.
    cc = Config.resolve(vault=c, state_dir=tmp_path / "state-c", semantic=False)
    pc = sync.paths_for(cc)
    state_a = _state(ca)
    state_c = {"configured": True, "remote": str(remote), "sync_id": state_a["sync_id"], "machine": sync.machine_label(cc)}
    pc.root.mkdir(parents=True)
    sync._initialise_repo(pc, sync.validate_remote(str(remote)), write=True)
    sync._ensure_format(pc, write=True)
    sync.store_key(cc, state_c, pc, sync.load_key(ca, state_a, sync.paths_for(ca)))
    sync._save_state(pc, state_c)
    assert sync.run_sync(cc).exit_code == 0
    assert (c / "note.md").read_text(encoding="utf-8") == "kept"


def test_a_missing_object_is_found_in_the_remote_history(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for vault in (a, b, c):
        vault.mkdir()
    (a / "note.md").write_text("from history", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, _cb = _pair(a, b, remote, tmp_path)
    _push_commit_without(tmp_path, remote, _object_for(ca, "note.md"))

    # C has neither the plaintext nor any ciphertext: only history has it.
    cc = Config.resolve(vault=c, state_dir=tmp_path / "state-c", semantic=False)
    pc = sync.paths_for(cc)
    state_a = _state(ca)
    state_c = {"configured": True, "remote": str(remote), "sync_id": state_a["sync_id"], "machine": sync.machine_label(cc)}
    pc.root.mkdir(parents=True)
    sync._initialise_repo(pc, sync.validate_remote(str(remote)), write=True)
    sync._ensure_format(pc, write=True)
    sync.store_key(cc, state_c, pc, sync.load_key(ca, state_a, sync.paths_for(ca)))
    sync._save_state(pc, state_c)
    result = sync.run_sync(cc)
    assert result.exit_code == 0, result.message
    assert (c / "note.md").read_text(encoding="utf-8") == "from history"


def test_an_object_no_copy_exists_for_stays_blocked_with_the_reason(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "note.md").write_text("base", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)

    # Publish a manifest naming a version that exists nowhere.
    pa = sync.paths_for(ca)
    state_a = _state(ca)
    master = sync.load_key(ca, state_a, pa)
    sync_id = state_a["sync_id"]
    sync._fetch(pa)
    head = sync._remote_head(pa)
    document, manifest_hash, generation = sync._read_remote_manifest(pa, master, sync_id, head)
    ghost_obj = sync.object_id(sync.derive_keys(master)[1], "ghost.md")
    files = dict(document["files"])
    files["ghost.md"] = {"sha256": "0" * 64, "size": 5, "machine": "a", "object": ghost_obj}
    new_doc = sync._manifest_document(files, generation + 1, manifest_hash)
    blob = sync.encrypt_manifest(master, sync_id, generation + 1, sync._json_bytes(new_doc))
    scratch = tmp_path / "scratch"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(remote), str(scratch)], check=True, capture_output=True)
    (scratch / "manifest.enc").write_bytes(blob)
    _git(scratch, "add", "manifest.enc")
    _git(scratch, "commit", "-q", "-m", "ghost")
    _git(scratch, "push", "-q", "origin", "HEAD:main")

    result = sync.run_sync(cb)
    assert result.exit_code == 2
    state = _state(cb)
    assert state["git"] == "blocked"
    assert ghost_obj in state["blocked_reason"]
    assert "no matching copy" in state["blocked_reason"]
    assert not (b / "ghost.md").exists()
    assert "sync_in_progress" not in state


def test_git_locks_left_by_a_killed_sync_are_cleared(tmp_path):
    # Regression: a sync killed inside `git add` or `git fetch` left
    # index.lock / a ref .lock, and every later sync failed on "File exists".
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "note.md").write_text("one", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, _cb = _pair(a, b, remote, tmp_path)
    pa = sync.paths_for(ca)
    git_dir = pa.repo / ".git"
    (git_dir / "index.lock").write_bytes(b"")
    ref_lock = git_dir / "refs" / "remotes" / "bindery" / "main.lock"
    ref_lock.parent.mkdir(parents=True, exist_ok=True)
    ref_lock.write_bytes(b"")
    state = _state(ca)
    state["sync_in_progress"] = {"pid": 999999, "started_at": "2026-12-20T00:48:00Z"}
    state.update({"git": "blocked", "blocked_reason": "encrypted object x is missing"})
    sync._save_state(pa, state)
    (a / "note.md").write_text("two", encoding="utf-8")

    # A lock this young may belong to a git that outlived the killed sync:
    # this run leaves it, fails with a retryable error, and does not block.
    result = sync.run_sync(ca)
    assert result.exit_code == 1
    state = _state(ca)
    assert state["git"] == "error" and state["blocked_reason"] is None
    assert state["git_locks_suspect"] and (git_dir / "index.lock").exists()

    old = os.path.getmtime(git_dir / "index.lock") - sync.INTERRUPTED_GIT_LOCK_SECONDS - 5
    for lock in (git_dir / "index.lock", ref_lock):
        os.utime(lock, (old, old))
    result = sync.run_sync(ca)
    assert result.exit_code == 0, result.message
    state = _state(ca)
    assert state["git"] == "ok" and state["blocked_reason"] is None
    assert "sync_in_progress" not in state and "git_locks_suspect" not in state
    assert not (git_dir / "index.lock").exists() and not ref_lock.exists()
    interrupted = state["last_interrupted"]
    assert interrupted["started_at"] == "2026-12-20T00:48:00Z"
    assert set(interrupted["git_locks_removed"]) == {"index.lock", "refs/remotes/bindery/main.lock"}
    assert result.status["last_interrupted"]["started_at"] == "2026-12-20T00:48:00Z"


def test_a_fresh_git_lock_is_kept_when_no_sync_was_interrupted(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    config = Config.resolve(vault=a, state_dir=tmp_path / "state", semantic=False)
    assert sync.init_sync(config, str(_bare(tmp_path)), write=True).exit_code == 0
    paths = sync.paths_for(config)
    assert sync.run_sync(config).exit_code == 0
    lock = paths.repo / ".git" / "index.lock"
    lock.write_bytes(b"")
    assert sync._clear_stale_git_locks(paths, interrupted=False) == ([], ["index.lock"])
    assert sync._clear_stale_git_locks(paths, interrupted=True) == ([], ["index.lock"])
    assert lock.exists()
    old = lock.stat().st_mtime - sync.INTERRUPTED_GIT_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    assert sync._clear_stale_git_locks(paths, interrupted=False) == ([], ["index.lock"])
    assert sync._clear_stale_git_locks(paths, interrupted=True) == (["index.lock"], [])
    lock.write_bytes(b"")
    old = lock.stat().st_mtime - sync.STALE_GIT_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    assert sync._clear_stale_git_locks(paths, interrupted=False) == (["index.lock"], [])


_KILL_DURING_APPLY = textwrap.dedent("""
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from bindery import sync, safeio
    from bindery.config import Config
    sync.sys.platform = "linux"
    config = Config.resolve(vault=sys.argv[2], state_dir=sys.argv[3], semantic=False)
    vault = str(config.vault)
    real = sync.atomic_write
    def dying_write(path, data, **kw):
        real(path, data, **kw)
        # A note write, so the kill lands inside the plan's application
        # (the machine registry is written before any plan exists).
        if str(path).startswith(vault + os.sep) and ".bindery-sync" not in str(path):
            os._exit(137)  # as an OOM kill would: no cleanup, no state write
    sync.atomic_write = dying_write
    sync.run_sync(config)
    os._exit(0)
""")


def _killed_mid_apply(config) -> int:
    src = Path(sync.__file__).resolve().parents[1]
    env = {**os.environ, "BINDERY_KEY_STORE": os.environ.get("BINDERY_KEY_STORE", "file")}
    return subprocess.run(
        [sys.executable, "-c", _KILL_DURING_APPLY, str(src), str(config.vault), str(config.state_dir)],
        env=env, capture_output=True, timeout=120,
    ).returncode


def test_a_sync_killed_while_applying_resumes_on_the_next_run(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)
    for name in ("one", "two", "three"):
        (a / f"{name}.md").write_text(f"{name} from A", encoding="utf-8")
    assert sync.run_sync(ca).exit_code == 0

    assert _killed_mid_apply(cb) == 137
    state = _state(cb)
    assert state["sync_in_progress"]  # the kill left the run marked
    assert sync.paths_for(cb).transaction.exists()

    result = sync.run_sync(cb)
    assert result.exit_code == 0, result.message
    for name in ("one", "two", "three"):
        assert (b / f"{name}.md").read_text(encoding="utf-8") == f"{name} from A"
    state = _state(cb)
    assert state["git"] == "ok" and state["last_interrupted"]
    assert not sync.paths_for(cb).transaction.exists()
    assert sync.run_sync(ca).exit_code == 0
    assert sorted(p.name for p in a.glob("*.md")) == ["one.md", "three.md", "two.md"]


def test_a_transaction_whose_objects_are_gone_is_replanned(tmp_path):
    # Regression: "sync transaction object is missing" blocked the vault
    # until someone deleted transaction.json by hand.
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    remote = _bare(tmp_path)
    ca, cb = _pair(a, b, remote, tmp_path)
    for name in ("one", "two", "three"):
        (a / f"{name}.md").write_text(f"{name} from A", encoding="utf-8")
    assert sync.run_sync(ca).exit_code == 0

    assert _killed_mid_apply(cb) == 137
    pb = sync.paths_for(cb)
    transaction = json.loads(pb.transaction.read_text(encoding="utf-8"))
    for item in transaction["items"]:
        if item["object_id"]:
            (pb.repo / "objects" / f"{item['object_id']}.enc").unlink(missing_ok=True)

    result = sync.run_sync(cb)
    assert result.exit_code == 0, result.message
    for name in ("one", "two", "three"):
        assert (b / f"{name}.md").read_text(encoding="utf-8") == f"{name} from A"


def _join(tmp_path, ca, remote, name="c"):
    vault = tmp_path / name
    vault.mkdir()
    config = Config.resolve(vault=vault, state_dir=tmp_path / f"state-{name}", semantic=False)
    paths = sync.paths_for(config)
    state_a = _state(ca)
    state = {"configured": True, "remote": str(remote), "sync_id": state_a["sync_id"], "machine": sync.machine_label(config)}
    paths.root.mkdir(parents=True)
    sync._initialise_repo(paths, sync.validate_remote(str(remote)), write=True)
    sync._ensure_format(paths, write=True)
    sync.store_key(config, state, paths, sync.load_key(ca, state_a, sync.paths_for(ca)))
    sync._save_state(paths, state)
    return config


def test_an_unreadable_history_keeps_the_error_retryable(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "note.md").write_text("only in history", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, _cb = _pair(a, b, remote, tmp_path)
    obj = _object_for(ca, "note.md")
    _push_commit_without(tmp_path, remote, obj)
    cc = _join(tmp_path, ca, remote)

    real_git = sync._git
    head = {}

    def failing_history(paths, *args, **kwargs):
        if args[:1] == ("show",) and args[1].endswith(f"objects/{obj}.enc") and not args[1].startswith(head.get("h", "-")):
            return subprocess.CompletedProcess(["git", *args], -9, b"", b"")
        result = real_git(paths, *args, **kwargs)
        if args[:2] == ("rev-parse", "--verify") and "remotes" in args[2]:
            head["h"] = result.stdout.decode().strip()
        return result

    monkeypatch.setattr(sync, "_git", failing_history)
    result = sync.run_sync(cc)
    assert result.exit_code == 1, result.message
    assert _state(cc)["git"] == "error" and not _state(cc).get("blocked_reason")

    monkeypatch.setattr(sync, "_git", real_git)
    assert sync.run_sync(cc).exit_code == 0
    assert (cc.vault / "note.md").read_text(encoding="utf-8") == "only in history"


def test_a_repair_survives_an_interrupted_application(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    for name in ("one", "two"):
        (a / f"{name}.md").write_text(f"{name} from A", encoding="utf-8")
    remote = _bare(tmp_path)
    ca, _cb = _pair(a, b, remote, tmp_path)
    obj = _object_for(ca, "one.md")
    _push_commit_without(tmp_path, remote, obj)
    cc = _join(tmp_path, ca, remote)

    assert _killed_mid_apply(cc) == 137
    transaction = json.loads(sync.paths_for(cc).transaction.read_text(encoding="utf-8"))
    assert transaction["recovered_objects"] == [obj]
    assert sync.run_sync(cc).exit_code == 0
    tree = subprocess.run(["git", "--git-dir", str(remote), "ls-tree", "--name-only", "main", "objects/"],
                          capture_output=True, text=True, check=True).stdout
    assert f"objects/{obj}.enc" in tree
