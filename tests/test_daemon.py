"""`bindery daemon`, `sync --now`, and the daemon-mode scheduler (design §4, §5)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import random
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from bindery import daemon, platforms, sync
from bindery.cli import main
from bindery.config import Config
from tests.subprocess_helpers import stdio_process
from tests.test_platforms import TASK_NS, _windows_python, calls, home  # noqa: F401 - fixtures
from tests.test_sync_portable import _init, _ok


class FakeClock:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 1_800_000_000.0

    def advance(self, seconds: float, *, wall_extra: float = 0.0) -> None:
        self.mono += seconds
        self.wall += seconds + wall_extra


class Result:
    def __init__(self, exit_code=0):
        self.exit_code = exit_code
        self.status = {}


def _daemon(config, clock, *, head=("abc", None)):
    events: list[dict] = []
    runs: list[str] = []

    def runner(_config):
        return Result(0)

    d = daemon.Daemon(
        config, emit=events.append, watcher="polling", sync_runner=runner,
        probe=lambda _c: head if not callable(head) else head(),
        resolver=lambda _c: [], monotonic=lambda: clock.mono, wall=lambda: clock.wall,
        rng=random.Random(1),
    )
    original = d.run_sync

    def tracking(reason, request_id=None):
        runs.append(reason)
        return original(reason, request_id)

    d.run_sync = tracking
    return d, events, runs


@pytest.fixture
def configured(config, monkeypatch):
    monkeypatch.setattr(sync, "sync_is_configured", lambda _c: True)
    return config


# ------------------------------------------------------------ pure pieces

def test_debounce_waits_for_quiet_but_not_forever():
    d = daemon.Debouncer(quiet=2, max_wait=10)
    d.note(0)
    assert not d.due(1.9)
    assert d.due(2.0)
    d.reset()
    for t in range(0, 10):
        d.note(t)
        assert not d.due(t + 0.5) or t + 0.5 >= 10
    assert d.due(10.0), "a steady stream of writes still syncs within 10 s"


def test_remote_checks_jitter_and_back_off_while_offline():
    schedule = daemon.RemoteSchedule(random.Random(0))
    for _ in range(20):
        assert 30 <= schedule.schedule(0) <= 60
    intervals = [schedule.schedule(0, offline=True) for _ in range(6)]
    assert intervals == [90, 180, 300, 300, 300, 300]
    assert 30 <= schedule.schedule(0) <= 60, "back to normal once online"


# ------------------------------------------------------------ the loop

def test_watch_events_sync_once_after_the_quiet_period(configured, monkeypatch):
    clock = FakeClock()
    d, events, runs = _daemon(configured, clock)
    monkeypatch.setattr(daemon, "differs_from_base", lambda _c, _rel: True)
    assert d.start()
    try:
        d.remote.next_at = clock.mono + 999
        for rel in ("a.md", "b.md", "a.md"):
            d.events.put(rel)
        d.step()
        assert runs == []
        clock.advance(1)
        d.step()
        assert runs == []
        clock.advance(1.5)
        d.step()
        assert runs == ["watch"]
        clock.advance(5)
        d.step()
        assert runs == ["watch"]
    finally:
        d.finish()
    names = [e["event"] for e in events]
    assert names[0] == "started" and "sync_finished" in names and names[-1] == "stopping"
    finished = next(e for e in events if e["event"] == "sync_finished")
    assert finished["exit_code"] == 0 and "status" in finished and finished["at"].endswith("Z")


def test_events_matching_the_synced_version_do_not_sync(configured, monkeypatch):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock)
    monkeypatch.setattr(daemon, "differs_from_base", lambda _c, _rel: False)
    assert d.start()
    try:
        d.remote.next_at = clock.mono + 999
        d.events.put("a.md")
        d.step()
        clock.advance(3)
        d.step()
        assert runs == []
    finally:
        d.finish()


def test_a_new_remote_commit_triggers_a_sync(configured):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock, head=("feedface", None))
    assert d.start()
    try:
        clock.advance(61)
        d.step()
        assert runs == ["remote"]
        assert d.status["last_remote_check"]["ok"] is True
    finally:
        d.finish()


def test_offline_remote_checks_back_off(configured):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock, head=(None, "ssh: Could not resolve hostname x"))
    assert d.start()
    try:
        clock.advance(61)
        d.step()
        assert runs == []
        assert d.remote.next_at - clock.mono == 90
        assert d.status["last_remote_check"]["offline"] is True
    finally:
        d.finish()


def test_waking_from_sleep_checks_the_remote_at_once(configured):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock, head=("feedface", None))
    assert d.start()
    try:
        d.remote.next_at = clock.mono + 50
        clock.advance(1, wall_extra=3600)
        d.step()
        assert runs == ["remote"]
    finally:
        d.finish()


def test_fallback_sync_runs_every_thirty_minutes(configured):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock, head=(None, None))
    assert d.start()
    try:
        d.remote.next_at = clock.mono + 10**6
        clock.advance(daemon.FALLBACK_INTERVAL + 1)
        d.step()
        assert runs == ["fallback"]
    finally:
        d.finish()


def test_a_request_file_syncs_and_records_the_request(configured):
    clock = FakeClock()
    d, _events, runs = _daemon(configured, clock)
    assert d.start()
    try:
        request_id = daemon.request_sync(configured)
        d.step()
        assert runs == ["request"]
        saved = daemon.read_status(configured)
        assert saved["last_request_id"] == request_id and saved["last_request_exit_code"] == 0
        assert not daemon.request_path(configured).exists()
    finally:
        d.finish()


def test_a_second_daemon_reports_already_running(config):
    clock = FakeClock()
    first, _e1, _r1 = _daemon(config, clock)
    second, events, _r2 = _daemon(config, clock)
    assert first.start()
    try:
        assert daemon.is_running(config)
        assert second.run() == daemon.EXIT_ALREADY_RUNNING
        assert events == [{"event": "already_running", "at": events[0]["at"], "pid": os.getpid()}]
    finally:
        first.finish()
    assert not daemon.is_running(config)


def test_status_reports_the_daemon(config):
    clock = FakeClock()
    d, _events, _runs = _daemon(config, clock)
    assert sync.sync_status(config)["daemon"]["running"] is False
    assert d.start()
    try:
        status = sync.sync_status(config)["daemon"]
        assert status["running"] is True and status["pid"] == os.getpid()
        assert status["watcher"] == "polling"
    finally:
        d.finish()


def test_an_installed_timer_is_flagged(configured, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(sync, "scheduler_mode", lambda _c: "timer")
    d, events, _runs = _daemon(configured, clock)
    assert d.start()
    d.finish()
    assert any(e["event"] == "warning" and e["code"] == "timer_installed" for e in events)


def test_polling_sees_creation_change_and_deletion(config):
    previous = daemon._snapshot(config)
    (config.vault / "n.md").write_text("one", encoding="utf-8")
    changed, previous = daemon.poll_changes(config, previous)
    assert changed == ["n.md"]
    (config.vault / "n.md").write_text("one two", encoding="utf-8")
    changed, previous = daemon.poll_changes(config, previous)
    assert changed == ["n.md"]
    (config.vault / "n.md").unlink()
    changed, _ = daemon.poll_changes(config, previous)
    assert changed == ["n.md"]


def test_temporary_and_excluded_files_are_ignored(config):
    assert daemon.relevant_path(config, config.vault / "a.md") == "a.md"
    assert daemon.relevant_path(config, config.vault / "a.md.tmp") is None
    assert daemon.relevant_path(config, config.vault / ".obsidian" / "workspace.json") is None
    assert daemon.relevant_path(config, config.vault.parent / "outside.md") is None


@pytest.mark.parametrize("broken_pipe", [False, True], ids=["eof", "broken-pipe"])
def test_stdin_watch_stops_when_parent_pipe_closes(config, monkeypatch, broken_pipe):
    class ParentPipe(io.BytesIO):
        def read(self, size=-1):
            chunk = super().read(size)
            if not chunk and broken_pipe:
                raise BrokenPipeError("parent closed stdin")
            return chunk

    buf = ParentPipe(b"ignored input")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(buf))
    instance, _, _ = _daemon(config, FakeClock())
    daemon._watch_stdin(instance)
    assert instance.stop.is_set()
    assert instance.stop_reason == "stdin_closed"


# ------------------------------------------------------------ a real process

_DAEMON_EVENT_TIMEOUT = 60.0


def _spawn(config, *extra):
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "PYTHONIOENCODING": "utf-8",
    }
    # Pytest's faulthandler only traces the test runner. Get the daemon's
    # stacks on stderr before the event wait kills an unresponsive daemon.
    script = (
        "import faulthandler, runpy; "
        f"faulthandler.dump_traceback_later({_DAEMON_EVENT_TIMEOUT - 5}, repeat=True); "
        "runpy.run_module('bindery', run_name='__main__', alter_sys=True)"
    )
    return stdio_process(
        sys.executable, "-c", script, "daemon", "--json", "--vault", str(config.vault),
        "--state-dir", str(config.state_dir), *extra, env=env,
    )


async def _next_event(stdout, wanted: str, timeout: float = _DAEMON_EVENT_TIMEOUT) -> dict:
    seen = []
    try:
        async with asyncio.timeout(timeout):
            while line := await stdout.readline():
                event = json.loads(line)
                if event["event"] == wanted:
                    return event
                seen.append(event)
    except TimeoutError as exc:
        raise AssertionError(f"timed out waiting for {wanted}; preceding events: {seen}") from exc
    raise AssertionError(f"stdout closed before {wanted}; preceding events: {seen}")


def test_missing_daemon_event_times_out_with_stdout_still_open():
    async def read():
        stdout = asyncio.StreamReader()
        stdout.feed_data(b'{"event":"started"}\n')
        await _next_event(stdout, "stopping", timeout=0.05)

    with pytest.raises(AssertionError, match="timed out waiting for stopping.*started"):
        asyncio.run(read())


def test_the_daemon_process_syncs_an_edit_and_stops_when_stdin_closes(tmp_path):
    ca, _remote = _init(tmp_path, {"note.md": b"# Note\n\none\n"})
    _ok(ca)

    async def run():
        async with _spawn(ca) as process:
            started = await _next_event(process.stdout, "started")
            assert started["pid"] == process.pid and started["watcher"] in {"native", "polling"}
            startup = await _next_event(process.stdout, "sync_finished")
            assert startup["exit_code"] == 0, startup
            async with _spawn(ca) as second:
                await _next_event(second.stdout, "already_running")
                assert await asyncio.wait_for(second.wait(), timeout=30) == daemon.EXIT_ALREADY_RUNNING
            (ca.vault / "note.md").write_text("# Note\n\none\ntwo\n", encoding="utf-8")
            sync_started = await _next_event(process.stdout, "sync_started")
            assert sync_started["reason"] == "watch"
            finished = await _next_event(process.stdout, "sync_finished")
            assert finished["exit_code"] == 0, finished
            process.stdin.close()
            stopping = await _next_event(process.stdout, "stopping", timeout=30)
            assert stopping["reason"] == "stdin_closed"
            assert await asyncio.wait_for(process.wait(), timeout=30) == 0

    asyncio.run(run())


# ------------------------------------------------------------ sync --now

def test_sync_now_without_a_daemon_syncs_here(tmp_path, capsys):
    ca, _remote = _init(tmp_path, {"note.md": b"x\n"})
    code = main(["sync", "--now", "--json", "--vault", str(ca.vault), "--state-dir", str(ca.state_dir)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["exit_code"] == 0 and out["status"]["git"] == "ok"


def test_sync_now_with_a_daemon_only_files_a_request(config, capsys):
    holder = daemon.InstanceLock(daemon.lock_path(config))
    assert holder.acquire()
    try:
        code = main(["sync", "--now", "--json", "--vault", str(config.vault), "--state-dir", str(config.state_dir)])
        out = json.loads(capsys.readouterr().out)
        assert code == 0 and out["requested"] is True
        assert json.loads(daemon.request_path(config).read_text(encoding="utf-8"))["id"] == out["request_id"]
    finally:
        holder.release()


def test_sync_now_quiet_never_fails_a_hook(config, capsys):
    # Sync is not initialized, which is a blocked (exit 2) sync.
    code = main(["sync", "--now", "--quiet", "--vault", str(config.vault), "--state-dir", str(config.state_dir)])
    assert code == 0
    assert capsys.readouterr().out == ""


def test_sync_now_wait_times_out_when_the_daemon_never_answers(config, capsys):
    holder = daemon.InstanceLock(daemon.lock_path(config))
    assert holder.acquire()
    try:
        code = main(["sync", "--now", "--wait", "--timeout", "1", "--json",
                     "--vault", str(config.vault), "--state-dir", str(config.state_dir)])
        out = json.loads(capsys.readouterr().out)
        assert code == 1 and out["error"] == "timeout"
    finally:
        holder.release()


# ------------------------------------------------------------ daemon-mode scheduler

def test_windows_daemon_task_starts_at_logon_and_restarts(tmp_path, monkeypatch, home, calls):  # noqa: F811
    monkeypatch.setattr(sync.sys, "platform", "win32")
    monkeypatch.setenv("USERNAME", "ユーザー")
    monkeypatch.setenv("USERDOMAIN", "PC")
    scripts = _windows_python(tmp_path, monkeypatch)
    config = Config.resolve(vault=tmp_path / "vault", state_dir=tmp_path / "state", semantic=False, project="")
    config.vault.mkdir()
    timer_xml = sync.paths_for(config).root / "scheduler-task.xml"
    assert sync.install_scheduler(config, write=True).exit_code == 0
    assert timer_xml.exists()
    calls.clear()

    result = sync.install_scheduler(config, write=True, mode="daemon")
    assert result.exit_code == 0, result.message
    key = sync.vault_key(config.vault)
    task_xml = sync.paths_for(config).root / "daemon-task.xml"
    assert not timer_xml.exists(), "switching to the daemon removes the timer"
    assert calls == [
        ["schtasks", "/Delete", "/TN", f"Bindery\\Sync-{key}", "/F"],
        ["schtasks", "/Create", "/TN", f"Bindery\\Daemon-{key}", "/XML", str(task_xml), "/F"],
        ["schtasks", "/Run", "/TN", f"Bindery\\Daemon-{key}"],
    ]
    root = ET.fromstring(task_xml.read_bytes())
    trigger = root.find(f"{TASK_NS}Triggers/{TASK_NS}LogonTrigger")
    assert trigger.find(f"{TASK_NS}UserId").text == "PC\\ユーザー"
    settings = root.find(f"{TASK_NS}Settings")
    assert settings.find(f"{TASK_NS}ExecutionTimeLimit").text == "PT0S"
    assert settings.find(f"{TASK_NS}RestartOnFailure/{TASK_NS}Interval").text == "PT1M"
    exec_node = root.find(f"{TASK_NS}Actions/{TASK_NS}Exec")
    assert exec_node.find(f"{TASK_NS}Command").text == str(scripts / "pythonw.exe")
    assert exec_node.find(f"{TASK_NS}Arguments").text.startswith("-m bindery daemon --vault")
    assert sync.sync_status(config)["scheduler_mode"] == "daemon"
    assert sync.scheduler_status(config) == ("installed", None)

    calls.clear()
    assert sync.uninstall_scheduler(config, write=True).exit_code == 0
    assert ["schtasks", "/Delete", "/TN", f"Bindery\\Daemon-{key}", "/F"] in calls
    assert not task_xml.exists()
    assert sync.sync_status(config)["scheduler_mode"] is None


def test_systemd_daemon_is_a_restarting_service_without_a_timer(tmp_path, monkeypatch, home, calls):  # noqa: F811
    monkeypatch.setattr(sync.sys, "platform", "linux")
    config = Config.resolve(vault=tmp_path / "vault", state_dir=tmp_path / "state", semantic=False, project="")
    config.vault.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    assert sync.install_scheduler(config, write=True, mode="daemon").exit_code == 0
    key = sync.vault_key(config.vault)
    unit = home / ".config" / "systemd" / "user" / f"bindery-daemon-{key}.service"
    body = unit.read_text(encoding="utf-8")
    assert "Type=simple" in body and "Restart=on-failure" in body and "WantedBy=default.target" in body
    assert " daemon --vault " in body
    assert not list((home / ".config" / "systemd" / "user").glob("*.timer"))
    assert ["systemctl", "--user", "enable", "--now", unit.name] in calls


def test_macos_daemon_keeps_alive_only_after_a_crash(tmp_path, monkeypatch, home, calls):  # noqa: F811
    import plistlib

    monkeypatch.setattr(sync.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: home)
    config = Config.resolve(vault=tmp_path / "vault", state_dir=tmp_path / "state", semantic=False, project="")
    config.vault.mkdir()
    location = platforms.daemon_location(sync.vault_key(config.vault), sync.paths_for(config).root)
    job = platforms.daemon_job(location, ["/bin/bindery", "daemon"], tmp_path / "log")
    plist = plistlib.loads(job.contents[0])
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["RunAtLoad"] is True and "StartInterval" not in plist
    assert location.name.startswith("com.bindery.daemon.")


# ------------------------------------------------------------ hooks and templates

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def test_hook_ignores_the_payload_codex_appends_and_never_fails(config, capsys):
    code = main(["hook", "--vault", str(config.vault), "--state-dir", str(config.state_dir),
                 "codex", '{"type": "agent-turn-complete", "turn-id": "1"}'])
    assert code == 0
    assert capsys.readouterr().out == ""


def test_hook_files_a_request_tagged_with_the_client(config, monkeypatch):
    monkeypatch.delenv("BINDERY_CLIENT", raising=False)
    holder = daemon.InstanceLock(daemon.lock_path(config))
    assert holder.acquire()
    try:
        assert main(["hook", "--vault", str(config.vault), "--state-dir", str(config.state_dir), "claude"]) == 0
        assert json.loads(daemon.request_path(config).read_text(encoding="utf-8"))["client"] == "claude"
    finally:
        holder.release()


def test_hook_templates_parse():
    import tomllib

    settings = json.loads((TEMPLATES / "hooks" / "claude-code-settings.json").read_text(encoding="utf-8"))
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == "bindery hook claude"
    codex = tomllib.loads((TEMPLATES / "hooks" / "codex-config.toml").read_text(encoding="utf-8"))
    assert codex["notify"] == ["bindery", "hook", "codex"]
    example = json.loads((TEMPLATES / "merge" / "settings.example.json").read_text(encoding="utf-8"))
    from bindery import merge

    assert merge.merge_command(example)[0] == "python3"


def test_llm_merge_template_turns_any_cli_into_a_merge_command(tmp_path):
    fake = tmp_path / "fake-llm.py"
    fake.write_text("import sys\nprint('```\\nmerged by model\\n```')\n", encoding="utf-8")
    for name, text in (("base", "b\n"), ("local", "l\n"), ("remote", "r\n")):
        (tmp_path / f"{name}.md").write_text(text, encoding="utf-8")
    output = tmp_path / "out.md"
    result = subprocess.run(
        [sys.executable, str(TEMPLATES / "merge" / "llm-merge.py"), str(tmp_path / "base.md"),
         str(tmp_path / "local.md"), str(tmp_path / "remote.md"), str(output), "note.md",
         "--", sys.executable, str(fake)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == "merged by model\n"

    fake.write_text("print('BINDERY-CONFLICT')\n", encoding="utf-8")
    output.unlink()
    result = subprocess.run(
        [sys.executable, str(TEMPLATES / "merge" / "llm-merge.py"), str(tmp_path / "base.md"),
         str(tmp_path / "local.md"), str(tmp_path / "remote.md"), str(output), "note.md",
         "--", sys.executable, str(fake)],
        capture_output=True, text=True,
    )
    assert result.returncode == 3 and not output.exists()


# ------------------------------------------------------------ crash isolation

def test_a_daemon_that_died_without_stopping_is_reported_on_the_next_start(configured):
    # Regression: a daemon OOM-killed mid-sync left daemon.json at "syncing"
    # and nothing said so; the next start looked like any other.
    daemon.status_path(configured).parent.mkdir(parents=True, exist_ok=True)
    daemon.status_path(configured).write_text(json.dumps({
        "pid": 4242, "state": "syncing", "started_at": "2026-12-20T00:40:00Z",
        "sync_started_at": "2026-12-20T00:48:00Z", "last_event": "sync_started",
    }), encoding="utf-8")
    clock = FakeClock()
    d, events, _runs = _daemon(configured, clock)
    assert d.start()
    try:
        warning = next(e for e in events if e.get("code") == "previous_exit_abnormal")
        assert warning["previous"]["pid"] == 4242 and "during a sync" in warning["message"]
        assert daemon.read_status(configured)["previous_exit"]["sync_started_at"] == "2026-12-20T00:48:00Z"
    finally:
        d.stop.set()
        d.finish()
    # A clean stop is not reported as abnormal the next time.
    d2, events2, _ = _daemon(configured, clock)
    assert d2.start()
    try:
        assert not [e for e in events2 if e.get("code") == "previous_exit_abnormal"]
    finally:
        d2.stop.set()
        d2.finish()


def test_the_daemon_syncs_in_a_child_process(tmp_path):
    ca, _remote = _init(tmp_path, {"note.md": b"# Note\n\none\n"})
    _ok(ca)
    (ca.vault / "note.md").write_text("# Note\n\ntwo\n", encoding="utf-8")
    events: list[dict] = []
    d = daemon.Daemon(ca, emit=events.append, watcher="polling", resolver=lambda _c: [])
    command = d._sync_command()
    assert command[0] == sys.executable and "sync" in command and "--no-semantic" in command
    assert d.run_sync("test") == 0
    state = sync._load_state(sync.paths_for(ca))
    assert state["git"] == "ok" and "sync_in_progress" not in state


def test_a_killed_sync_child_is_recorded_and_the_daemon_carries_on(tmp_path, monkeypatch):
    # The OOM killer, or kill -9, ending a sync must end only that sync.
    ca, _remote = _init(tmp_path, {"note.md": b"# Note\n\none\n"})
    _ok(ca)
    paths = sync.paths_for(ca)
    state = sync._load_state(paths)
    state.update({"git": "blocked", "blocked_reason": "encrypted object x is missing"})
    sync._save_state(paths, state)
    events: list[dict] = []
    d = daemon.Daemon(ca, emit=events.append, watcher="polling", resolver=lambda _c: [])
    real_command = d._sync_command
    monkeypatch.setattr(d, "_sync_command",
                        lambda: [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]
                        if os.name != "nt" else [sys.executable, "-c", "import os; os._exit(137)"])
    assert d.run_sync("test") == 1
    crashed = next(e for e in events if e.get("code") == "sync_crashed")
    assert "ended abnormally" in crashed["message"]
    state = sync._load_state(paths)
    assert state["git"] == "error" and state["blocked_reason"] is None
    assert "ended abnormally" in state["last_error"]

    monkeypatch.setattr(d, "_sync_command", real_command)
    assert d.run_sync("retry") == 0
    assert sync._load_state(paths)["git"] == "ok"


def test_a_hung_sync_child_is_stopped_after_the_timeout(tmp_path, monkeypatch):
    ca, _remote = _init(tmp_path, {"note.md": b"# Note\n"})
    _ok(ca)
    monkeypatch.setenv("BINDERY_DAEMON_SYNC_TIMEOUT", "1")
    events: list[dict] = []
    d = daemon.Daemon(ca, emit=events.append, watcher="polling", resolver=lambda _c: [])
    monkeypatch.setattr(d, "_sync_command", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    assert d.run_sync("test") == 1
    assert "did not finish within 1s" in sync._load_state(sync.paths_for(ca))["last_error"]


def test_the_sync_child_ignores_a_bindery_package_in_the_working_directory(tmp_path, monkeypatch):
    ca, _remote = _init(tmp_path, {"note.md": b"# Note\n"})
    _ok(ca)
    shadow = tmp_path / "checkout"
    (shadow / "bindery").mkdir(parents=True)
    (shadow / "bindery" / "__init__.py").write_text("raise SystemExit(99)\n", encoding="utf-8")
    monkeypatch.chdir(shadow)
    events: list[dict] = []
    d = daemon.Daemon(ca, emit=events.append, watcher="polling", resolver=lambda _c: [])
    assert d.run_sync("test") == 0, events
