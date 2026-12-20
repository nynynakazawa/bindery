"""The manifest chain check and object reads stay bounded on long histories.

Regression: every sync that found a newer remote manifest ran one ``git
show`` per commit in the whole history, and every sync ran one per remote
file. On a VM with 3,395 commits that made each sync take minutes.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from bindery import sync
from bindery.config import Config

from test_sync import _bare, _pair

MASTER = b"k" * 32
SYNC_ID = "history-test"


@pytest.fixture(autouse=True)
def non_keychain(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")


def _paths(tmp_path: Path) -> sync.SyncPaths:
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    config = Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False)
    paths = sync.paths_for(config)
    paths.root.mkdir(parents=True)
    sync._initialise_repo(paths, sync.validate_remote(str(_bare(tmp_path))), write=True)
    return paths


def _chain(count: int) -> list[dict]:
    docs, previous = [], None
    for generation in range(1, count + 1):
        doc = {"generation": generation, "previous_hash": previous, "files": {f"n{generation}.md": {}}}
        docs.append(doc)
        previous = sync._manifest_hash(doc)
    return docs


def _commit_all(paths: sync.SyncPaths, contents: list[dict[str, bytes]]) -> str:
    """One commit per item, each tree holding exactly that item's files."""
    stream = bytearray()
    for index, files in enumerate(contents):
        stream += b"commit refs/heads/main\ncommitter t <t@example.test> %d +0000\ndata 0\ndeleteall\n" % (index + 1)
        for name, data in files.items():
            stream += b"M 100644 inline %s\ndata %d\n%s\n" % (name.encode(), len(data), data)
    subprocess.run(["git", "-C", str(paths.repo), "fast-import", "--quiet"], input=bytes(stream), check=True)
    return subprocess.run(["git", "-C", str(paths.repo), "rev-parse", "main"], check=True,
                          capture_output=True, text=True).stdout.strip()


def _manifest(doc: dict, master: bytes = MASTER) -> dict[str, bytes]:
    return {"manifest.enc": sync.encrypt_manifest(master, SYNC_ID, int(doc["generation"]), sync._json_bytes(doc))}


def _full_index(paths, master, sync_id, commit):
    """The pre-0.1.2 index: one ``git show`` for every commit in the history."""
    candidates = {}
    if not commit:
        return candidates
    for item in sync._git_text(paths, "rev-list", commit, check=False).splitlines():
        blob = sync._git_show(paths, item, "manifest.enc")
        if not blob:
            continue
        try:
            generation, plaintext = sync.decrypt_manifest(master, sync_id, blob)
            document = json.loads(plaintext.decode("utf-8"))
        except (sync.SyncBlocked, UnicodeDecodeError, ValueError, TypeError):
            continue
        if isinstance(document, dict) and isinstance(document.get("files"), dict):
            candidates[sync._sha256(plaintext)] = (document, generation)
    return candidates


def _outcome(monkeypatch, index, state, doc, commit, paths):
    monkeypatch.setattr(sync, "_manifest_candidates", index)
    try:
        sync._check_rollback(dict(state), doc, sync._manifest_hash(doc), int(doc["generation"]),
                             paths=paths, master=MASTER, sync_id=SYNC_ID, remote_commit=commit)
    except sync.SyncBlocked as exc:
        return str(exc)
    return "accepted"


def test_chain_decisions_match_the_full_history_index(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    docs = _chain(30)
    stray = {"generation": 12, "previous_hash": "f" * 64, "files": {}}
    contents = [_manifest(doc) for doc in docs[:15]]
    contents.append({"other.txt": b"a commit without a manifest"})
    contents.append(_manifest(stray, master=b"o" * 32))  # another key: skipped
    contents += [_manifest(doc) for doc in docs[15:]]
    contents.insert(8, _manifest(docs[4]))  # the same manifest again, another nonce
    head = _commit_all(paths, contents)
    lazy = sync._manifest_candidates
    tip = docs[-1]
    unknown_previous = {"generation": 31, "previous_hash": "e" * 64, "files": {}}
    gap = {"generation": 32, "previous_hash": sync._manifest_hash(tip), "files": {}}
    scenarios = [
        ({"accepted_generation": 27, "accepted_manifest": sync._manifest_hash(docs[26])}, tip),
        ({"accepted_generation": 0}, tip),
        ({"accepted_generation": 3, "accepted_manifest": sync._manifest_hash(docs[2])}, tip),
        ({"accepted_generation": 27, "accepted_manifest": "d" * 64}, tip),
        ({"accepted_generation": 27, "accepted_manifest": sync._manifest_hash(docs[26])}, unknown_previous),
        ({"accepted_generation": 27, "accepted_manifest": sync._manifest_hash(docs[26])}, gap),
        ({"accepted_generation": 0}, docs[0]),
    ]
    outcomes = []
    for state, doc in scenarios:
        expected = _outcome(monkeypatch, _full_index, state, doc, head, paths)
        assert _outcome(monkeypatch, lazy, state, doc, head, paths) == expected
        outcomes.append(expected)
    assert outcomes[:3] == ["accepted"] * 3
    assert "accepted checkpoint" in outcomes[3]
    assert "disconnected" in outcomes[4]
    assert "gap" in outcomes[5]


def _git_calls_for_recent_check(tmp_path: Path, monkeypatch, length: int) -> tuple[list[str], int]:
    paths = _paths(tmp_path)
    docs = _chain(length)
    head = _commit_all(paths, [_manifest(doc) for doc in docs])
    calls: list[str] = []
    real_git = sync._git

    def counting(paths, *args, **kwargs):
        calls.append(args[0])
        if args[0] == "cat-file":
            calls.extend(["spec"] * (kwargs.get("input_data") or b"").count(b"\n"))
        return real_git(paths, *args, **kwargs)

    history = sync._manifest_candidates(paths, MASTER, SYNC_ID, head)
    state = {"accepted_generation": length - 3, "accepted_manifest": sync._manifest_hash(docs[length - 4])}
    with monkeypatch.context() as patch:
        patch.setattr(sync, "_manifest_candidates", lambda *args: history)
        patch.setattr(sync, "_git", counting)
        sync._check_rollback(state, docs[-1], sync._manifest_hash(docs[-1]), length,
                             paths=paths, master=MASTER, sync_id=SYNC_ID, remote_commit=head)
    return calls, history.manifests_read


def test_a_few_generations_behind_reads_a_bounded_part_of_a_long_history(tmp_path, monkeypatch):
    short_calls, short_read = _git_calls_for_recent_check(tmp_path / "short", monkeypatch, 20)
    long_calls, long_read = _git_calls_for_recent_check(tmp_path / "long", monkeypatch, 600)
    assert "show" not in long_calls
    assert [call for call in long_calls if call != "spec"] == ["rev-list", "cat-file", "cat-file"]
    # Only the first window of the 600 commits is handed to git.
    assert long_calls.count("spec") == 2 * sync.MANIFEST_WINDOW_FIRST
    assert long_read == short_read <= 4


def test_a_far_behind_check_walks_the_whole_history_in_growing_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "MANIFEST_WINDOW_FIRST", 4)
    monkeypatch.setattr(sync, "MANIFEST_WINDOW_MAX", 16)
    paths = _paths(tmp_path)
    docs = _chain(60)
    head = _commit_all(paths, [_manifest(doc) for doc in docs])
    batches: list[int] = []
    real_cat_file = sync._cat_file

    def counting(paths, mode, specs):
        if mode == "--batch":
            batches.append(len(specs))
        return real_cat_file(paths, mode, specs)

    monkeypatch.setattr(sync, "_cat_file", counting)
    sync._check_rollback({"accepted_generation": 0}, docs[-1], sync._manifest_hash(docs[-1]), 60,
                         paths=paths, master=MASTER, sync_id=SYNC_ID, remote_commit=head)
    assert batches == [4, 8, 16, 16, 16]


def test_a_failed_history_listing_is_retryable_not_disconnected(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    docs = _chain(5)
    head = _commit_all(paths, [_manifest(doc) for doc in docs])
    real_git = sync._git

    def killed_rev_list(paths, *args, **kwargs):
        if args[:1] == ("rev-list",):
            result = real_git(paths, *args, **kwargs)
            # Partial output from a git the OOM killer stopped.
            return subprocess.CompletedProcess(result.args, -9, result.stdout[:41], b"")
        return real_git(paths, *args, **kwargs)

    monkeypatch.setattr(sync, "_git", killed_rev_list)
    with pytest.raises(sync.GitReadError):
        sync._check_rollback({"accepted_generation": 2, "accepted_manifest": sync._manifest_hash(docs[1])},
                             docs[-1], sync._manifest_hash(docs[-1]), 5,
                             paths=paths, master=MASTER, sync_id=SYNC_ID, remote_commit=head)


def test_blob_batches_are_bounded_in_size(tmp_path):
    paths = _paths(tmp_path)
    blobs = [bytes([index]) * 1000 for index in range(10)]
    head = _commit_all(paths, [{f"b{index}": blob for index, blob in enumerate(blobs)}])
    specs = [f"{head}:b{index}" for index in range(10)] + [f"{head}:absent"]
    calls = []
    real_cat_file = sync._cat_file

    def counting(paths, mode, specs):
        calls.append((mode, len(specs)))
        return real_cat_file(paths, mode, specs)

    sync._cat_file, original = counting, sync._cat_file
    try:
        read = list(sync._iter_blobs(paths, specs, chunk_bytes=3000))
    finally:
        sync._cat_file = original
    assert read == [*zip(specs[:10], blobs), (specs[10], None)]
    assert calls[0] == ("--batch-check", 11)
    assert [count for mode, count in calls[1:]] == [3, 3, 3, 1]


def test_a_blob_larger_than_a_chunk_is_left_to_the_single_object_read(tmp_path):
    paths = _paths(tmp_path)
    head = _commit_all(paths, [{"small": b"s" * 10, "large": b"L" * 5000}])
    specs = [f"{head}:small", f"{head}:large"]
    assert list(sync._iter_blobs(paths, specs, chunk_bytes=1000)) == [(specs[0], b"s" * 10), (specs[1], None)]


def test_a_sync_reads_remote_objects_without_a_process_per_file(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    for index in range(25):
        (a / f"n{index}.md").write_text(f"note {index}", encoding="utf-8")
    ca, cb = _pair(a, b, _bare(tmp_path), tmp_path)
    (a / "n0.md").write_text("changed", encoding="utf-8")
    assert sync.run_sync(ca).exit_code == 0

    calls: list[str] = []
    real_git = sync._git

    def counting(paths, *args, **kwargs):
        calls.append(args[0])
        return real_git(paths, *args, **kwargs)

    monkeypatch.setattr(sync, "_git", counting)
    assert sync.run_sync(cb).exit_code == 0
    assert (b / "n0.md").read_text(encoding="utf-8") == "changed"
    assert calls.count("show") <= 1
    assert calls.count("cat-file") <= 6
    calls.clear()
    assert sync.run_sync(cb).exit_code == 0
    assert calls.count("show") <= 1
