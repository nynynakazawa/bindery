"""Leases (design §6) and the two-stage automatic merge (§7), through real syncs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from bindery import leases, merge, sync
from tests.test_sync_portable import _init, _join, _ok, _remote_files


@pytest.fixture(autouse=True)
def posix_by_default(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")


BASE = b"# Note\n\nalpha\n\nmiddle one\nmiddle two\nmiddle three\n\nomega\n"


def _two_machines(tmp_path, files=None):
    ca, remote = _init(tmp_path, files or {"note.md": BASE})
    _ok(ca)
    cb = _join(ca, remote, tmp_path)
    _ok(cb)
    return ca, cb, remote


# --------------------------------------------------------------- stage one

def test_edits_to_different_lines_merge_without_a_conflict_copy(tmp_path):
    ca, cb, remote = _two_machines(tmp_path)
    (ca.vault / "note.md").write_bytes(BASE.replace(b"alpha", b"ALPHA from a"))
    (cb.vault / "note.md").write_bytes(BASE.replace(b"omega", b"OMEGA from b"))
    _ok(ca)
    result = _ok(cb)
    merged = (cb.vault / "note.md").read_bytes()
    assert b"ALPHA from a" in merged and b"OMEGA from b" in merged
    assert not list(cb.vault.glob("*.conflict-*"))
    assert result.status["merged_paths"] == ["note.md"]
    _ok(ca)
    assert (ca.vault / "note.md").read_bytes() == merged
    assert _remote_files(ca, remote)["note.md"] == merged


def test_overlapping_edits_keep_both_versions(tmp_path):
    ca, cb, _remote = _two_machines(tmp_path)
    (ca.vault / "note.md").write_bytes(BASE.replace(b"middle two", b"two by a"))
    (cb.vault / "note.md").write_bytes(BASE.replace(b"middle two", b"two by b"))
    _ok(ca)
    result = _ok(cb)
    copies = list(cb.vault.glob("note.conflict-*.md"))
    assert len(copies) == 1
    texts = {(cb.vault / "note.md").read_bytes(), copies[0].read_bytes()}
    assert any(b"two by a" in t for t in texts) and any(b"two by b" in t for t in texts)
    assert result.status["merged_paths"] == []
    # Without a merge_command nothing is queued for stage two.
    assert result.status["pending_merges"] == []


def test_secret_like_content_is_never_merged(tmp_path):
    ca, cb, _remote = _two_machines(tmp_path)
    secret = b"API_KEY=sk-abcdefghijklmnopqrstuvwxyz0123\n"
    (ca.vault / "note.md").write_bytes(BASE.replace(b"alpha", b"alpha\n" + secret))
    (cb.vault / "note.md").write_bytes(BASE.replace(b"omega", b"OMEGA from b"))
    _ok(ca)
    result = _ok(cb)
    assert list(cb.vault.glob("note.conflict-*.md")), "both versions must be kept"
    assert any("secret" in f["reason"] for f in result.status["merge_failures"])


def test_deletion_against_an_edit_keeps_the_edit_and_reports_it(tmp_path):
    ca, cb, _remote = _two_machines(tmp_path)
    (ca.vault / "note.md").unlink()
    (cb.vault / "note.md").write_bytes(BASE + b"more\n")
    _ok(ca)
    result = _ok(cb)
    assert (cb.vault / "note.md").read_bytes() == BASE + b"more\n"
    assert any(f["path"] == "note.md" and "deleted" in f["reason"] for f in result.status["merge_failures"])


def test_three_way_returns_none_on_overlap(tmp_path):
    base = b"a\nb\nc\n"
    assert merge.three_way(base, b"a\nX\nc\n", b"a\nY\nc\n", work_dir=tmp_path / "m") is None
    assert merge.three_way(base, b"A\nb\nc\n", b"a\nb\nC\n", work_dir=tmp_path / "m") == b"A\nb\nC\n"


# --------------------------------------------------------------- stage two

def _script(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "resolver.py"
    script.write_text(body, encoding="utf-8")
    return [sys.executable, str(script), "{base}", "{local}", "{remote}", "{output}", "{path}"]


def _conflicting(tmp_path, command):
    ca, cb, remote = _two_machines(tmp_path)
    (cb.state_dir).mkdir(parents=True, exist_ok=True)
    (cb.state_dir / "settings.json").write_text(json.dumps({"merge_command": command}), encoding="utf-8")
    (ca.vault / "note.md").write_bytes(BASE.replace(b"middle two", b"two by a"))
    (cb.vault / "note.md").write_bytes(BASE.replace(b"middle two", b"two by b"))
    _ok(ca)
    result = _ok(cb)
    return ca, cb, remote, result


def test_merge_command_resolves_a_conflict_outside_the_sync(tmp_path):
    command = _script(tmp_path, (
        "import sys, pathlib\n"
        "base, local, remote, out, rel = sys.argv[1:]\n"
        "text = pathlib.Path(local).read_text()\n"
        "pathlib.Path(out).write_text(text.replace('two by a', 'two by a and b').replace('two by b', 'two by a and b'))\n"
    ))
    ca, cb, _remote, result = _conflicting(tmp_path, command)
    assert [p["path"] for p in result.status["pending_merges"]] == ["note.md"]
    events = merge.resolve_pending(cb)
    assert events == [{"event": "merged", "path": "note.md", "stage": "command"}]
    assert b"two by a and b" in (cb.vault / "note.md").read_bytes()
    assert not list(cb.vault.glob("note.conflict-*.md"))
    assert sync.sync_status(cb)["pending_merges"] == []
    _ok(cb)
    _ok(ca)
    assert b"two by a and b" in (ca.vault / "note.md").read_bytes()


def test_a_result_with_conflict_markers_is_rejected_and_both_versions_stay(tmp_path):
    command = _script(tmp_path, (
        "import sys, pathlib\n"
        "pathlib.Path(sys.argv[4]).write_text('<<<<<<< ours\\nx\\n=======\\ny\\n>>>>>>> theirs\\n')\n"
    ))
    _ca, cb, _remote, _result = _conflicting(tmp_path, command)
    events = merge.resolve_pending(cb)
    assert events[0]["event"] == "merge_failed" and "marker" in events[0]["reason"]
    assert list(cb.vault.glob("note.conflict-*.md"))
    assert sync.sync_status(cb)["merge_failures"][-1]["path"] == "note.md"


def test_an_authentication_failure_asks_for_login_and_backs_off(tmp_path):
    command = _script(tmp_path, "import sys\nprint('Error: not logged in, please run login', file=sys.stderr)\nsys.exit(1)\n")
    _ca, cb, _remote, _result = _conflicting(tmp_path, command)
    events = merge.resolve_pending(cb)
    assert events == [{"event": "auth_required", "command": command[0]}]
    assert sync.sync_status(cb)["merge_auth_required"]["command"] == command[0]
    # Within the back-off window the command is not run again.
    assert merge.resolve_pending(cb) == []
    assert [p["path"] for p in sync.sync_status(cb)["pending_merges"]] == ["note.md"]


def test_a_shell_string_is_refused_rather_than_split(tmp_path):
    with pytest.raises(merge.MergeSettingsError):
        merge.merge_command({"merge_command": "claude -p 'merge {local}'"})


@pytest.mark.parametrize("output, reason", [
    (b"", "empty"),
    (b"---\ntitle: x\nbody\n", "front matter"),
    (b"fine\nAPI_KEY=sk-abcdefghijklmnopqrstuvwxyz0123\n", "secret"),
    (b"a\n=======\nb\n", "marker"),
])
def test_validation_rejects_broken_output(output, reason):
    assert reason in merge.validate_output(output, b"local\n", b"remote\n")


def test_validation_rejects_dropping_the_front_matter():
    assert "front matter" in merge.validate_output(b"body\n", b"---\ntitle: x\n---\nlocal\n", b"remote\n")


def test_validation_accepts_a_clean_merge():
    assert merge.validate_output(b"---\ntitle: x\n---\nboth\n", b"---\ntitle: x\n---\nlocal\n", b"remote\n") is None


# --------------------------------------------------------------- leases

def test_a_lease_excludes_other_holders_until_it_is_released(tmp_path, config):
    first = leases.holder_for(config, "claude")
    second = leases.holder_for(config, "codex")
    leases.acquire(config, "a.md", first)
    with pytest.raises(leases.LeaseHeld) as held:
        leases.acquire(config, "a.md", second)
    assert held.value.lease["holder"].startswith("claude@")
    leases.acquire(config, "a.md", first)  # extending one's own lease is fine
    leases.release(config, "a.md", first)
    leases.acquire(config, "a.md", second)


def test_two_sessions_of_the_same_client_still_exclude_each_other(config):
    one, two = leases.holder_for(config, "claude"), leases.holder_for(config, "claude")
    assert one.name == two.name
    leases.acquire(config, "a.md", one)
    with pytest.raises(leases.LeaseHeld):
        leases.acquire(config, "a.md", two)


def test_an_expired_lease_is_released_automatically(config):
    import datetime as dt

    past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=leases.LEASE_SECONDS + 5)
    leases.acquire(config, "a.md", leases.holder_for(config, "claude"), now=past)
    assert leases.current(config, "a.md") is None
    leases.acquire(config, "a.md", leases.holder_for(config, "codex"))


def test_renew_extends_only_the_holders_own_leases(config):
    import datetime as dt

    holder = leases.holder_for(config, "claude")
    start = dt.datetime.now(dt.timezone.utc)
    leases.acquire(config, "a.md", holder, now=start)
    before = leases.current(config, "a.md")["expires_at"]
    later = start + dt.timedelta(seconds=120)
    assert leases.renew(config, ["a.md", "b.md"], holder, now=later) == ["a.md"]
    assert leases.current(config, "a.md")["expires_at"] > before


def test_leases_travel_through_the_encrypted_manifest(tmp_path):
    ca, cb, _remote = _two_machines(tmp_path)
    holder = leases.holder_for(ca, "claude")
    leases.acquire(ca, "note.md", holder)
    _ok(ca)
    _ok(cb)
    remote_lease = leases.current(cb, "note.md")
    assert remote_lease["holder"] == holder.name
    with pytest.raises(leases.LeaseHeld):
        leases.acquire(cb, "note.md", leases.holder_for(cb, "codex"))
    leases.release(ca, "note.md", holder)
    _ok(ca)
    _ok(cb)
    assert leases.current(cb, "note.md") is None


def test_a_direct_edit_under_another_machines_lease_is_held_back(tmp_path):
    ca, cb, remote = _two_machines(tmp_path)
    holder = leases.holder_for(ca, "claude")
    leases.acquire(ca, "note.md", holder)
    _ok(ca)
    _ok(cb)
    (cb.vault / "note.md").write_bytes(BASE + b"edited on b while a holds it\n")
    result = _ok(cb)
    assert result.status["lease_deferred_paths"] == ["note.md"]
    assert _remote_files(cb, remote)["note.md"] == BASE
    assert (cb.vault / "note.md").read_bytes().endswith(b"while a holds it\n"), "the edit stays on disk"
    leases.release(ca, "note.md", holder)
    _ok(ca)
    result = _ok(cb)
    assert result.status["lease_deferred_paths"] == []
    assert _remote_files(cb, remote)["note.md"].endswith(b"while a holds it\n")


def test_a_local_edit_that_bypasses_the_holder_is_held_back(tmp_path):
    ca, _cb, remote = _two_machines(tmp_path)
    holder = leases.holder_for(ca, "claude")
    leases.acquire(ca, "note.md", holder)
    written = BASE + b"by the holder\n"
    (ca.vault / "note.md").write_bytes(written)
    leases.record_write(ca, "note.md", holder, sync._sha256(written))
    _ok(ca)
    assert _remote_files(ca, remote)["note.md"] == written
    (ca.vault / "note.md").write_bytes(written + b"by an editor\n")
    result = _ok(ca)
    assert result.status["lease_deferred_paths"] == ["note.md"]
    assert _remote_files(ca, remote)["note.md"] == written
