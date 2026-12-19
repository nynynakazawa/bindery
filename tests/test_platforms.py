"""Platform branches, checked on any host by pretending to be each OS.

There is no Windows machine in the loop, so the Windows scheduler and
process handling are pinned here: the exact files written, their encoding,
and the commands run. A regression that sends Windows back to systemd paths
fails these tests on Linux.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from bindery import platforms, sync
from bindery.config import Config

TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


class Completed:
    returncode = 0
    stdout = b""
    stderr = b""


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


@pytest.fixture
def calls(monkeypatch):
    recorded: list[list[str]] = []

    def fake_run(command, **kwargs):
        recorded.append(list(command))
        return Completed()

    monkeypatch.setattr(sync.subprocess, "run", fake_run)
    return recorded


def _config(tmp_path, name="vault"):
    vault = tmp_path / name
    vault.mkdir()
    return Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False, project="")


def _windows_python(tmp_path, monkeypatch, *, pythonw=True, console=True):
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_text("")
    if pythonw:
        (scripts / "pythonw.exe").write_text("")
    if console:
        (scripts / "bindery.exe").write_text("")
    monkeypatch.setattr(sync.sys, "executable", str(scripts / "python.exe"))
    return scripts


def test_scheduler_kind_per_platform(monkeypatch):
    for value, kind in (("darwin", "macos"), ("linux", "systemd"), ("win32", "windows")):
        monkeypatch.setattr(sync.sys, "platform", value)
        assert platforms.scheduler_kind() == kind
    monkeypatch.setattr(sync.sys, "platform", "freebsd14")
    with pytest.raises(platforms.UnsupportedPlatform):
        platforms.scheduler_kind()


def test_windows_install_registers_a_task_and_writes_no_systemd_units(tmp_path, monkeypatch, home, calls):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    scripts = _windows_python(tmp_path, monkeypatch)
    config = _config(tmp_path)

    result = sync.install_scheduler(config, interval=301, write=True)
    assert result.exit_code == 0, result.message

    key = sync.vault_key(config.vault)
    task_xml = sync.paths_for(config).root / "scheduler-task.xml"
    assert task_xml.is_file()
    # The old bug: anything that was not macOS got systemd units.
    assert not (home / ".config" / "systemd").exists()
    assert calls == [["schtasks", "/Create", "/TN", f"Bindery\\Sync-{key}", "/XML", str(task_xml), "/F"]]

    raw = task_xml.read_bytes()
    assert raw[:2] in (b"\xff\xfe", b"\xfe\xff"), "schtasks needs a UTF-16 byte-order mark"
    root = ET.fromstring(raw)
    exec_node = root.find(f"{TASK_NS}Actions/{TASK_NS}Exec")
    command = exec_node.find(f"{TASK_NS}Command").text
    arguments = exec_node.find(f"{TASK_NS}Arguments").text
    # Windowless interpreter from the same environment, not bindery.exe.
    assert command == str(scripts / "pythonw.exe")
    expected = ["-m", "bindery", "sync", "--vault", str(config.vault), "--state-dir", str(config.state_dir)]
    assert arguments == subprocess.list2cmdline(expected)
    interval = root.find(f"{TASK_NS}Triggers/{TASK_NS}TimeTrigger/{TASK_NS}Repetition/{TASK_NS}Interval").text
    assert interval == "PT6M"  # 301 s rounds up to whole minutes
    settings = root.find(f"{TASK_NS}Settings")
    assert settings.find(f"{TASK_NS}MultipleInstancesPolicy").text == "IgnoreNew"
    principal = root.find(f"{TASK_NS}Principals/{TASK_NS}Principal")
    assert principal.find(f"{TASK_NS}LogonType").text == "InteractiveToken"

    assert sync.scheduler_status(config) == ("installed", 301)
    status = sync.sync_status(config)
    assert status["scheduler"] == "installed"

    calls.clear()
    assert sync.uninstall_scheduler(config, write=True).exit_code == 0
    assert calls == [["schtasks", "/Delete", "/TN", f"Bindery\\Sync-{key}", "/F"]]
    assert not task_xml.exists()
    assert sync.scheduler_status(config) == ("absent", None)


def test_windows_task_keeps_non_ascii_paths_and_hold_flag(tmp_path, monkeypatch, home, calls):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    _windows_python(tmp_path, monkeypatch)
    config = _config(tmp_path, "メモ & notes")
    assert sync.install_scheduler(config, write=True, hold_secrets=True).exit_code == 0
    root = ET.fromstring((sync.paths_for(config).root / "scheduler-task.xml").read_bytes())
    arguments = root.find(f"{TASK_NS}Actions/{TASK_NS}Exec/{TASK_NS}Arguments").text
    assert str(config.vault) in arguments
    assert "メモ & notes" in arguments
    assert arguments.endswith("--hold-secrets")


def test_windows_dry_run_prints_the_task_without_registering(tmp_path, monkeypatch, home, calls, capsys):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    _windows_python(tmp_path, monkeypatch)
    config = _config(tmp_path)
    assert sync.install_scheduler(config, write=False).exit_code == 0
    output = capsys.readouterr().out
    assert "<Exec>" in output and "PT5M" in output
    assert calls == []
    assert not (sync.paths_for(config).root / "scheduler-task.xml").exists()


def test_windows_refuses_percent_paths_instead_of_running_the_wrong_directory(tmp_path, monkeypatch, home, calls):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    _windows_python(tmp_path, monkeypatch)
    config = _config(tmp_path, "vault%USERNAME%")
    result = sync.install_scheduler(config, write=True, emit=False)
    assert result.exit_code == 1
    assert "%" in result.message
    assert calls == []
    assert not (sync.paths_for(config).root / "scheduler-task.xml").exists()


def test_windows_program_prefers_pythonw_then_console_script(tmp_path, monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    scripts = _windows_python(tmp_path, monkeypatch, pythonw=False)
    assert platforms.scheduler_program(scripts / "python.exe", lambda name: None) == [str(scripts / "bindery.exe")]
    (scripts / "pythonw.exe").write_text("")
    assert platforms.scheduler_program(scripts / "python.exe", lambda name: None) == [
        str(scripts / "pythonw.exe"), "-m", "bindery",
    ]


def test_macos_install_reloads_the_agent(tmp_path, monkeypatch, home, calls):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    uid = 501
    monkeypatch.setattr(os, "getuid", lambda: uid, raising=False)
    config = _config(tmp_path)
    assert sync.install_scheduler(config, interval=120, write=True).exit_code == 0
    key = sync.vault_key(config.vault)
    plist_path = home / "Library" / "LaunchAgents" / f"com.bindery.sync.{key}.plist"
    plist = plistlib.loads(plist_path.read_bytes())
    assert plist["StartInterval"] == 120
    assert plist["ProgramArguments"][-4:] == ["--vault", str(config.vault), "--state-dir", str(config.state_dir)]
    assert calls == [
        ["launchctl", "bootout", f"gui/{uid}/com.bindery.sync.{key}"],
        ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)],
    ]


def test_unsupported_platform_writes_nothing(tmp_path, monkeypatch, home, calls):
    monkeypatch.setattr(sync.sys, "platform", "freebsd14")
    config = _config(tmp_path)
    result = sync.install_scheduler(config, write=True, emit=False)
    assert result.exit_code == 2
    assert "freebsd" in result.message
    assert calls == []
    assert not any(home.rglob("*"))
    assert sync.sync_status(config)["scheduler"] == "unsupported"


def test_process_group_options_use_new_session_or_windows_group(monkeypatch):
    if hasattr(os, "setsid"):
        assert platforms.process_group_options() == {"start_new_session": True}
    monkeypatch.delattr(os, "setsid", raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    assert platforms.process_group_options() == {"creationflags": 0x200}


def test_kill_process_tree_uses_taskkill_without_killpg(monkeypatch):
    monkeypatch.delattr(os, "killpg", raising=False)
    seen = []

    def fake_run(command, **kwargs):
        seen.append(command)
        return Completed()

    monkeypatch.setattr(platforms.subprocess, "run", fake_run)

    class Process:
        pid = 4242
        killed = False

        def kill(self):
            self.killed = True

    process = Process()
    platforms.kill_process_tree(process)
    assert seen == [["taskkill", "/PID", "4242", "/T", "/F"]]
    assert not process.killed

    class Failed(Completed):
        returncode = 128

    monkeypatch.setattr(platforms.subprocess, "run", lambda command, **kwargs: Failed())
    platforms.kill_process_tree(process)
    assert process.killed  # git itself still stops


def test_git_timeout_survives_a_descendant_holding_windows_pipes_open(monkeypatch):
    monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.delattr(os, "setsid", raising=False)
    calls = []

    class Process:
        pid = 4242

        def communicate(self, input=None, timeout=None):
            calls.append(("communicate", timeout))
            assert timeout is not None, "a surviving descendant can keep the pipes open"
            raise subprocess.TimeoutExpired("git", timeout)

        def kill(self):
            calls.append(("kill",))

        def wait(self, *, timeout):
            calls.append(("wait", timeout))
            return 1

    def taskkill(command, **kwargs):
        calls.append(("taskkill", command))
        return subprocess.CompletedProcess(command, 128)

    monkeypatch.setattr(platforms.subprocess, "Popen", lambda *args, **kwargs: Process())
    monkeypatch.setattr(platforms.subprocess, "run", taskkill)

    with pytest.raises(subprocess.TimeoutExpired) as original:
        sync._run_killing_group(["git"], input_data=None, env={}, timeout=0.5)

    assert original.value.timeout == 0.5
    assert calls == [
        ("communicate", 0.5),
        ("taskkill", ["taskkill", "/PID", "4242", "/T", "/F"]),
        ("kill",),
        ("communicate", 5),
        ("wait", 5),
    ]


def test_key_store_is_a_file_everywhere_but_macos(tmp_path, monkeypatch):
    for value, expected in (("darwin", "keychain"), ("linux", "file"), ("win32", "file")):
        monkeypatch.setattr(sync.sys, "platform", value)
        assert platforms.default_key_store() == expected

    monkeypatch.setattr(sync.sys, "platform", "win32")
    config = _config(tmp_path)
    paths = sync.paths_for(config)
    state = {"sync_id": "sid"}
    sync.store_key(config, state, paths, b"k" * 32)
    assert state["key_store"] == "file"
    assert paths.key.is_file()
    assert sync.load_key(config, state, paths) == b"k" * 32
    assert "access control" in platforms.key_store_description("file")
    monkeypatch.setattr(sync.sys, "platform", "linux")
    assert "0600" in platforms.key_store_description("file")
    assert platforms.key_store_description("keychain") == "macOS Keychain"


def test_status_says_what_protects_the_key(tmp_path, monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")
    config = _config(tmp_path)
    assert sync.sync_status(config)["key_protection"] == "not configured"
    paths = sync.paths_for(config)
    paths.root.mkdir(parents=True)
    sync._save_state(paths, {"configured": True, "key_store": "file"})
    assert "0600" in sync.sync_status(config)["key_protection"]


def test_windows_drive_paths_are_local_remotes(monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "win32")
    remote = sync.validate_remote("C:\\remotes\\vault.git")
    assert remote.kind == "path"
    assert sync.validate_remote("D:/remotes/vault.git").kind == "path"
    # scp destinations are unaffected.
    assert sync.validate_remote("host:vault.git").kind == "scp"
