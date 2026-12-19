"""Operating-system differences, kept in one place.

Bindery runs on macOS, Linux and Windows. The differences that matter are
few - which service manager runs the periodic sync, how to stop a process
together with the ssh it started, and where the sync key is kept - and each
used to be an ``if sys.platform == "darwin"`` with everything else assumed to
be Linux. That assumption wrote systemd units on Windows. This module makes
each choice explicit and refuses platforms it does not know.

Two rules decide how a branch is chosen:

* Policy (which scheduler, which key store, which file names can be written)
  reads ``sys.platform`` at call time, never at import time, so tests can
  exercise the Windows branch on a Linux machine by patching it.
* Process mechanics (process groups, killing a tree) depend on what the
  running interpreter can actually do, so they test for the API itself.
  Pretending to be Windows in a test must not make real ``git`` calls use
  Windows-only Popen flags that do not exist here.
"""

from __future__ import annotations

import os
import plistlib
import re
import signal
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape


class UnsupportedPlatform(RuntimeError):
    """No scheduler implementation exists for this operating system."""


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_windows() -> bool:
    return sys.platform == "win32"


def is_linux() -> bool:
    return sys.platform.startswith("linux")


# --------------------------------------------------------------------------
# Key storage
# --------------------------------------------------------------------------

def default_key_store() -> str:
    """Where ``--key-store auto`` keeps the sync key on this platform.

    Only macOS has a key store Bindery uses: the login Keychain. Linux and
    Windows keep the key in a file inside the state directory. The Secret
    Service on Linux needs an unlocked desktop keyring that headless machines
    and systemd user timers usually do not have, and Windows DPAPI would
    change how ``sync key export`` recovery works, so neither is used yet.
    """
    return "keychain" if is_macos() else "file"


def key_store_description(store: str | None) -> str:
    """One line on what actually protects the key, for status and the GUI."""
    if store == "keychain":
        return "macOS Keychain"
    if store != "file":
        return "not configured"
    if is_windows():
        # chmod only toggles the read-only bit on Windows. The file is as
        # private as the profile directory's ACL makes it.
        return "file in the state directory, protected by the user profile's access control"
    return "file in the state directory, readable only by this user (0600)"


# --------------------------------------------------------------------------
# Process trees
# --------------------------------------------------------------------------

def process_group_options() -> dict:
    """Popen keyword arguments that put a child in its own process group.

    Killing only ``git`` on timeout leaves its ssh child holding the
    connection open, so the whole group must be addressable.
    """
    if hasattr(os, "setsid"):
        return {"start_new_session": True}
    flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return {"creationflags": flag} if flag else {}


def kill_process_tree(process: subprocess.Popen) -> None:
    """Stop ``process`` and everything it started. Best effort, never raises."""
    if hasattr(os, "killpg"):
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    else:
        # Windows has no process groups to signal. taskkill /T walks the
        # parent-child tree, which reaches ssh.exe started by git.exe.
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, check=False, timeout=10,
            )
            if result.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def stop_timed_out_process(process: subprocess.Popen) -> None:
    """Kill and reap a timed-out child without waiting indefinitely for pipe EOF."""
    kill_process_tree(process)
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        # A surviving descendant can still own the pipe handles, for example
        # if taskkill could not find the original parent. Wait on the process
        # itself so those handles cannot prevent its caller from timing out.
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


# --------------------------------------------------------------------------
# Scheduler
# --------------------------------------------------------------------------

#: Values reported as ``scheduler_kind``. ``macos`` and ``systemd`` predate
#: Windows support and are kept so existing status consumers keep working.
SCHEDULER_KINDS = ("macos", "systemd", "windows")

#: Folder and name prefix in Task Scheduler. A folder keeps Bindery's tasks
#: together and away from the root of the user's task library.
WINDOWS_TASK_FOLDER = "Bindery"


def scheduler_kind() -> str:
    if is_macos():
        return "macos"
    if is_linux():
        return "systemd"
    if is_windows():
        return "windows"
    raise UnsupportedPlatform(f"no supported scheduler on platform {sys.platform!r}")


@dataclass(frozen=True, slots=True)
class SchedulerLocation:
    """Where a scheduler job lives, without rendering it."""

    kind: str
    #: Files Bindery writes. All of them existing means "installed".
    files: tuple[Path, ...]
    #: Name the service manager knows the job by.
    name: str


@dataclass(frozen=True, slots=True)
class SchedulerJob:
    location: SchedulerLocation
    #: Exact bytes to write, in the same order as ``location.files``.
    contents: tuple[bytes, ...]
    #: Run before installing; failure is expected (nothing loaded yet).
    prepare: tuple[tuple[str, ...], ...] = ()
    #: Run after writing; any failure fails the install.
    install: tuple[tuple[str, ...], ...] = ()
    #: Shown by a dry run.
    preview: str = ""
    uninstall: tuple[tuple[str, ...], ...] = field(default=())


def scheduler_location(key: str, sync_root: Path) -> SchedulerLocation:
    """Paths for the job of the vault identified by ``key``.

    ``sync_root`` is the per-vault state directory. Windows keeps its task
    definition there, because Task Scheduler stores the registered copy in
    its own database and Bindery only needs a marker it can check cheaply.
    """
    kind = scheduler_kind()
    if kind == "macos":
        label = f"com.bindery.sync.{key}"
        path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        return SchedulerLocation(kind, (path,), label)
    if kind == "systemd":
        service = Path.home() / ".config" / "systemd" / "user" / f"bindery-sync-{key}.service"
        return SchedulerLocation(kind, (service, service.with_suffix(".timer")), service.with_suffix(".timer").name)
    return SchedulerLocation(kind, (Path(sync_root) / "scheduler-task.xml",), f"{WINDOWS_TASK_FOLDER}\\Sync-{key}")


def scheduler_program(interpreter: Path, which: Callable[[str], str | None]) -> list[str]:
    """The program part of the scheduled command line.

    Do not resolve ``interpreter``: in a uv/pipx tool environment the venv's
    python is a symlink to a shared interpreter, and following it leaves the
    venv, so the job starts a Python that cannot import bindery.

    On Windows prefer ``pythonw.exe -m bindery`` from the same environment.
    The console ``bindery.exe`` would flash a terminal window on every run.
    """
    interpreter = Path(interpreter).absolute()
    if is_windows():
        windowless = interpreter.parent / "pythonw.exe"
        if windowless.is_file():
            return [str(windowless), "-m", "bindery"]
        beside = interpreter.parent / "bindery.exe"
    else:
        beside = interpreter.parent / "bindery"
    if beside.is_file():
        return [str(beside)]
    found = which("bindery")
    if found:
        return [str(Path(found).absolute())]
    return [str(interpreter), "-m", "bindery"]


def _reject_controls(values: list[str]) -> None:
    for value in values:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("scheduler paths must not contain newlines or control characters")


def systemd_quote(value: str) -> str:
    _reject_controls([value])
    value = value.replace("$", "$$").replace("%", "%%")
    if re.fullmatch(r"[A-Za-z0-9_./:+-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "\\x20") + '"'


def windows_command_line(arguments: list[str]) -> str:
    """Join arguments the way CreateProcess splits them.

    Task Scheduler expands ``%NAME%`` in actions and offers no escape for a
    literal percent sign, so such a path is refused rather than silently run
    against a different directory.
    """
    _reject_controls(arguments)
    if any("%" in value for value in arguments):
        raise ValueError("Windows scheduled tasks cannot run paths containing '%'")
    return subprocess.list2cmdline(arguments)


def _windows_task_xml(arguments: list[str], interval: int, description: str) -> bytes:
    windows_command_line(arguments)
    rest = subprocess.list2cmdline(arguments[1:])
    # Repetition is expressed in whole minutes; Task Scheduler's minimum is
    # one minute and it does not accept arbitrary seconds reliably.
    minutes = max(1, -(-int(interval) // 60))
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{_xml_escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT{minutes}M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2000-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_escape(arguments[0])}</Command>
      <Arguments>{_xml_escape(rest)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""
    # schtasks /XML misreads non-ASCII in UTF-8 files; the documented
    # encoding is UTF-16 with a byte-order mark, which "utf-16" writes.
    return xml.replace("\n", "\r\n").encode("utf-16")


def scheduler_job(location: SchedulerLocation, arguments: list[str], interval: int, log_path: Path) -> SchedulerJob:
    """Render the periodic sync job for ``location``.

    Rendering is pure: nothing is written and nothing is run, so every
    platform's output can be checked on any platform.
    """
    if interval <= 0:
        raise ValueError("interval must be positive")
    if location.kind == "macos":
        plist = {
            "Label": location.name,
            "ProgramArguments": list(arguments),
            "StartInterval": int(interval),
            "RunAtLoad": True,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        rendered = plistlib.dumps(plist)
        (path,) = location.files
        uid = os.getuid() if hasattr(os, "getuid") else 0
        return SchedulerJob(
            location,
            (rendered,),
            # bootstrap refuses a label that is already loaded (error 5) and
            # launchd keeps running the old definition, so unload it first.
            # A missing job is the normal first-install case, not an error.
            prepare=(("launchctl", "bootout", f"gui/{uid}/{location.name}"),),
            install=(("launchctl", "bootstrap", f"gui/{uid}", str(path)),),
            uninstall=(("launchctl", "bootout", f"gui/{uid}/{location.name}"),),
            preview=rendered.decode("utf-8"),
        )
    if location.kind == "systemd":
        command = " ".join(systemd_quote(v) for v in arguments)
        service = f"[Unit]\nDescription=Bindery encrypted sync\n\n[Service]\nType=oneshot\nExecStart={command}\n"
        timer = (
            "[Unit]\nDescription=Bindery encrypted sync timer\n\n[Timer]\n"
            f"OnBootSec={interval}s\nOnUnitActiveSec={interval}s\nPersistent=true\n\n"
            "[Install]\nWantedBy=timers.target\n"
        )
        return SchedulerJob(
            location,
            (service.encode("utf-8"), timer.encode("utf-8")),
            install=(
                ("systemctl", "--user", "daemon-reload"),
                ("systemctl", "--user", "enable", "--now", location.name),
            ),
            uninstall=(("systemctl", "--user", "disable", "--now", location.name),),
            preview=service + timer,
        )
    if location.kind == "windows":
        xml = _windows_task_xml(arguments, interval, "Bindery encrypted sync")
        (path,) = location.files
        return SchedulerJob(
            location,
            (xml,),
            # /F replaces an existing task of the same name, so a reinstall
            # needs no separate removal step.
            install=(("schtasks", "/Create", "/TN", location.name, "/XML", str(path), "/F"),),
            uninstall=(("schtasks", "/Delete", "/TN", location.name, "/F"),),
            preview=xml.decode("utf-16"),
        )
    raise UnsupportedPlatform(f"unknown scheduler kind {location.kind!r}")


# --------------------------------------------------------------------------
# Daemon mode (design §4.5): start `bindery daemon` at login, restart on failure
# --------------------------------------------------------------------------

#: Seconds before a crashed daemon is restarted. Long enough that a daemon
#: refusing to start (another one already holds the vault) does not spin.
DAEMON_RESTART_SECONDS = 60


def daemon_location(key: str, sync_root: Path) -> SchedulerLocation:
    """Where the login-started daemon job for vault ``key`` lives.

    Separate names from the timer job, so switching modes can remove one
    without touching the other and status can tell which is installed.
    """
    kind = scheduler_kind()
    if kind == "macos":
        label = f"com.bindery.daemon.{key}"
        return SchedulerLocation(kind, (Path.home() / "Library" / "LaunchAgents" / f"{label}.plist",), label)
    if kind == "systemd":
        service = Path.home() / ".config" / "systemd" / "user" / f"bindery-daemon-{key}.service"
        return SchedulerLocation(kind, (service,), service.name)
    return SchedulerLocation(kind, (Path(sync_root) / "daemon-task.xml",), f"{WINDOWS_TASK_FOLDER}\\Daemon-{key}")


def _windows_daemon_xml(arguments: list[str], description: str) -> bytes:
    windows_command_line(arguments)
    rest = subprocess.list2cmdline(arguments[1:])
    domain, user = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    # A logon trigger without a user fires for every account and needs
    # administrator rights to register; naming the current user does not.
    user_id = f"\n      <UserId>{_xml_escape(domain + chr(92) + user if domain else user)}</UserId>" if user else ""
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{_xml_escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>{user_id}
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_escape(arguments[0])}</Command>
      <Arguments>{_xml_escape(rest)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""
    return xml.replace("\n", "\r\n").encode("utf-16")


def daemon_job(location: SchedulerLocation, arguments: list[str], log_path: Path) -> SchedulerJob:
    """Render the long-running daemon job. Pure, like ``scheduler_job``."""
    if location.kind == "macos":
        plist = {
            "Label": location.name,
            "ProgramArguments": list(arguments),
            "RunAtLoad": True,
            # Restart only after a crash; a clean stop stays stopped.
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": DAEMON_RESTART_SECONDS,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        rendered = plistlib.dumps(plist)
        (path,) = location.files
        uid = os.getuid() if hasattr(os, "getuid") else 0
        return SchedulerJob(
            location,
            (rendered,),
            prepare=(("launchctl", "bootout", f"gui/{uid}/{location.name}"),),
            install=(("launchctl", "bootstrap", f"gui/{uid}", str(path)),),
            uninstall=(("launchctl", "bootout", f"gui/{uid}/{location.name}"),),
            preview=rendered.decode("utf-8"),
        )
    if location.kind == "systemd":
        command = " ".join(systemd_quote(v) for v in arguments)
        service = (
            "[Unit]\nDescription=Bindery sync daemon\n\n[Service]\nType=simple\n"
            f"ExecStart={command}\nRestart=on-failure\nRestartSec={DAEMON_RESTART_SECONDS}\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
        return SchedulerJob(
            location,
            (service.encode("utf-8"),),
            install=(
                ("systemctl", "--user", "daemon-reload"),
                ("systemctl", "--user", "enable", "--now", location.name),
            ),
            uninstall=(("systemctl", "--user", "disable", "--now", location.name),),
            preview=service,
        )
    if location.kind == "windows":
        xml = _windows_daemon_xml(arguments, "Bindery sync daemon")
        (path,) = location.files
        return SchedulerJob(
            location,
            (xml,),
            install=(
                ("schtasks", "/Create", "/TN", location.name, "/XML", str(path), "/F"),
                # A logon trigger waits for the next logon; start it now too.
                ("schtasks", "/Run", "/TN", location.name),
            ),
            uninstall=(
                ("schtasks", "/End", "/TN", location.name),
                ("schtasks", "/Delete", "/TN", location.name, "/F"),
            ),
            preview=xml.decode("utf-16"),
        )
    raise UnsupportedPlatform(f"unknown scheduler kind {location.kind!r}")
