"""`bindery daemon`: keep one vault in sync while the machine is on (design §4).

One daemon per vault, in the foreground. It replaces the five-minute timer
with three triggers:

* local edits, seen by a file watcher and debounced (2 s of quiet, or 10 s
  after the first change at the latest);
* remote commits, seen by a cheap ``git ls-remote`` every 30-60 s that
  transfers no objects;
* a full sync every 30 minutes regardless, for anything the other two missed
  (a watcher queue overflow, changes made while asleep).

Every sync is an ordinary ``run_sync`` under the ordinary sync lock, so a
daemon, a timer, ``sync --now`` and the GUI can all run at once without
corrupting anything - they only queue behind one another.

The daemon is also how the GUI learns what is happening: with ``--json`` it
writes one JSON object per line to stdout (§12.6) and treats EOF on stdin as
a request to stop, which is the one stop signal that works on all three OSes
even when the parent dies without saying so.
"""

from __future__ import annotations

import json
import os
import queue
import random
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from . import portable
from .safeio import _acquire, _release, atomic_write

DEBOUNCE_QUIET = 2.0
DEBOUNCE_MAX = 10.0
REMOTE_BASE = 45.0
REMOTE_JITTER = 15.0
REMOTE_MAX = 300.0
FALLBACK_INTERVAL = 1800.0
POLL_INTERVAL = 5.0
#: A jump of the wall clock against the monotonic clock this large means the
#: machine slept; check the remote at once instead of waiting out the timer.
SLEEP_JUMP = 30.0
TICK = 0.25

EXIT_ALREADY_RUNNING = 3

#: Default ceiling for one sync run in its child process, in seconds. Each
#: git network operation has its own budget (``BINDERY_SYNC_NETWORK_TIMEOUT``);
#: this only stops a child that hangs for good. Override with
#: ``BINDERY_DAEMON_SYNC_TIMEOUT``.
SYNC_PROCESS_TIMEOUT = 3600.0


def _sync_process_timeout() -> float:
    raw = os.environ.get("BINDERY_DAEMON_SYNC_TIMEOUT", "").strip()
    try:
        value = float(raw) if raw else SYNC_PROCESS_TIMEOUT
    except ValueError:
        value = SYNC_PROCESS_TIMEOUT
    return value if value > 0 else SYNC_PROCESS_TIMEOUT


def _now_iso() -> str:
    from .sync import _now

    return _now()


# --------------------------------------------------------------------------
# Files under <state-dir>/sync/<vault-key>/
# --------------------------------------------------------------------------

def _root(config) -> Path:
    from .sync import paths_for

    return paths_for(config).root


def lock_path(config) -> Path:
    return _root(config) / "daemon.lock"


def status_path(config) -> Path:
    return _root(config) / "daemon.json"


def request_path(config) -> Path:
    return _root(config) / "sync-now.request"


class InstanceLock:
    """A non-blocking exclusive lock held for the life of the daemon."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        handle.seek(0)
        try:
            _acquire(handle, 0)
        except Exception:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle is not None:
            _release(self.handle)
            self.handle.close()
            self.handle = None


def is_running(config) -> bool:
    """Whether a daemon holds this vault's lock right now."""
    path = lock_path(config)
    if not path.exists():
        return False
    probe = InstanceLock(path)
    if probe.acquire():
        probe.release()
        return False
    return True


def read_status(config) -> dict:
    try:
        value = json.loads(status_path(config).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def status_for(config) -> dict:
    """The ``daemon`` object of ``sync status --json`` (§4.6)."""
    try:
        running = is_running(config)
    except OSError:
        running = False
    saved = read_status(config)
    return {
        "running": running,
        "pid": saved.get("pid") if running else None,
        "watcher": saved.get("watcher") if running else None,
        "state": saved.get("state") if running else "stopped",
        "started_at": saved.get("started_at") if running else None,
        "last_event": saved.get("last_event"),
        "last_event_at": saved.get("last_event_at"),
        "next_remote_check_at": saved.get("next_remote_check_at") if running else None,
        "last_remote_check": saved.get("last_remote_check"),
    }


def request_sync(config, *, client: str | None = None) -> str:
    """Ask a running daemon to sync now. Returns the request id."""
    request_id = uuid.uuid4().hex
    path = request_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps({"id": request_id, "client": client or os.environ.get("BINDERY_CLIENT", "") or "unknown",
                                   "at": _now_iso()}) + "\n")
    return request_id


def wait_for_request(config, request_id: str, timeout: float, *, poll: float = 0.2) -> int | None:
    """The exit code of the sync that served ``request_id``, or None on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        saved = read_status(config)
        if saved.get("last_request_id") == request_id:
            return int(saved.get("last_request_exit_code", 1))
        if not is_running(config):
            return None
        time.sleep(poll)
    return None


# --------------------------------------------------------------------------
# Scheduling pieces, kept free of I/O so they can be tested with fake clocks
# --------------------------------------------------------------------------

class Debouncer:
    """Fire after ``quiet`` seconds without events, or ``max_wait`` after the first."""

    def __init__(self, quiet: float = DEBOUNCE_QUIET, max_wait: float = DEBOUNCE_MAX) -> None:
        self.quiet, self.max_wait = quiet, max_wait
        self.first: float | None = None
        self.last: float | None = None

    def note(self, now: float) -> None:
        if self.first is None:
            self.first = now
        self.last = now

    @property
    def pending(self) -> bool:
        return self.first is not None

    def due(self, now: float) -> bool:
        if self.first is None or self.last is None:
            return False
        return now - self.last >= self.quiet or now - self.first >= self.max_wait

    def reset(self) -> None:
        self.first = self.last = None


class RemoteSchedule:
    """When to run the next ``ls-remote``: 45 s ± 15 s, doubling while offline up to 5 min."""

    def __init__(self, rng: random.Random | None = None, *, base: float = REMOTE_BASE,
                 jitter: float = REMOTE_JITTER, ceiling: float = REMOTE_MAX) -> None:
        self.rng = rng or random.Random()
        self.base, self.jitter, self.ceiling = base, jitter, ceiling
        self.backoff = 0.0
        self.next_at = 0.0

    def schedule(self, now: float, *, offline: bool = False) -> float:
        if offline:
            self.backoff = min(self.ceiling, (self.backoff or self.base) * 2)
            interval = self.backoff
        else:
            self.backoff = 0.0
            interval = self.base + self.rng.uniform(-self.jitter, self.jitter)
        self.next_at = now + interval
        return interval

    def check_now(self, now: float) -> None:
        self.next_at = now


# --------------------------------------------------------------------------
# Probes
# --------------------------------------------------------------------------

def remote_head(config) -> tuple[str | None, str | None]:
    """(commit at the remote's main, error message) using ``git ls-remote``."""
    from . import sync

    paths = sync.paths_for(config)
    if not (paths.repo / ".git").is_dir():
        return None, "sync repository is not initialized"
    try:
        result = sync._git(paths, "ls-remote", "bindery", f"refs/heads/{sync.DEFAULT_BRANCH}",
                           check=False, timeout=sync._network_timeout())
    except sync.SyncError as exc:
        return None, str(exc)
    if result.returncode:
        return None, result.stderr.decode("utf-8", "replace")
    line = result.stdout.decode("ascii", "replace").strip().splitlines()
    return (line[0].split()[0] if line else None), None


def differs_from_base(config, rel: str) -> bool:
    """Whether ``rel`` on disk differs from what the last sync agreed on.

    Filters the daemon's own writes (and saves that changed nothing) out of
    the watcher's events without a fetch.
    """
    from . import sync

    state = sync._load_state(sync.paths_for(config))
    files = sync._manifest_files(sync._base_from_state(state))
    entry = files.get(rel)
    target = config.vault / rel
    try:
        if not target.is_file():
            return entry is not None
        return entry is None or sync._sha256(sync._vault_bytes(target)) != entry.get("sha256")
    except OSError:
        return True


def relevant_path(config, path: str | Path) -> str | None:
    """The vault-relative path for a watcher event, or None to ignore it."""
    from . import sync

    vault = config.vault.resolve()
    try:
        rel = Path(path).resolve().relative_to(vault).as_posix()
    except (ValueError, OSError):
        return None
    if not rel or rel.endswith(".tmp"):
        return None
    rel = portable.nfc(rel)
    if sync._boundary_excluded(rel, config):
        return None
    return rel


# --------------------------------------------------------------------------
# Watchers
# --------------------------------------------------------------------------

def _snapshot(config) -> dict[str, tuple[int, int]]:
    snapshot: dict[str, tuple[int, int]] = {}
    vault = config.vault
    if not vault.exists():
        return snapshot
    for path in vault.rglob("*"):
        try:
            if path.is_dir() or path.is_symlink():
                continue
            rel = relevant_path(config, path)
            if rel is None:
                continue
            stat = path.stat()
            snapshot[rel] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            continue
    return snapshot


def poll_changes(config, previous: dict[str, tuple[int, int]]) -> tuple[list[str], dict[str, tuple[int, int]]]:
    current = _snapshot(config)
    changed = sorted({rel for rel in set(previous) | set(current) if previous.get(rel) != current.get(rel)})
    return changed, current


class Watcher(threading.Thread):
    """Feeds changed vault paths into a queue, natively or by polling."""

    def __init__(self, config, events: "queue.Queue[str]", stop: threading.Event, *,
                 mode: str = "auto", on_fallback: Callable[[str], None] | None = None) -> None:
        super().__init__(name="bindery-watcher", daemon=True)
        self.config, self.events, self.stop = config, events, stop
        self.on_fallback = on_fallback
        self.kind = "polling"
        if mode in {"auto", "native"}:
            try:
                import watchfiles  # noqa: F401

                self.kind = "native"
            except ImportError:
                self.kind = "polling"

    def run(self) -> None:
        if self.kind == "native":
            try:
                self._run_native()
                return
            except Exception as exc:  # inotify limits, network drives, ...
                self.kind = "polling"
                if self.on_fallback:
                    self.on_fallback(f"{exc.__class__.__name__}: {exc}")
        self._run_polling()

    def _run_native(self) -> None:
        import watchfiles

        for changes in watchfiles.watch(self.config.vault, stop_event=self.stop, debounce=200, step=50,
                                        rust_timeout=1000, yield_on_timeout=False, raise_interrupt=False):
            for _change, raw in changes:
                rel = relevant_path(self.config, raw)
                if rel is not None:
                    self.events.put(rel)
            if self.stop.is_set():
                return

    def _run_polling(self) -> None:
        previous = _snapshot(self.config)
        while not self.stop.wait(POLL_INTERVAL):
            changed, previous = poll_changes(self.config, previous)
            for rel in changed:
                self.events.put(rel)


# --------------------------------------------------------------------------
# The daemon
# --------------------------------------------------------------------------

class Daemon:
    def __init__(self, config, *, emit: Callable[[dict], None], hold_secrets: bool = False,
                 watcher: str = "auto", sync_runner: Callable | None = None,
                 probe: Callable | None = None, resolver: Callable | None = None,
                 monotonic: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 rng: random.Random | None = None) -> None:
        self.config = config
        self._emit = emit
        self.hold_secrets = hold_secrets
        self.watcher_mode = watcher
        self.sync_runner = sync_runner
        self.probe = probe or remote_head
        self.resolver = resolver
        self.monotonic, self.wall = monotonic, wall
        self.events: queue.Queue[str] = queue.Queue()
        self.stop = threading.Event()
        self.stop_reason = "stopped"
        self.debouncer = Debouncer()
        self.remote = RemoteSchedule(rng)
        self.pending: set[str] = set()
        self.status: dict = {}
        self.watcher_kind = "polling"
        self.lock = InstanceLock(lock_path(config))

    # -------------------------------------------------------------- output

    def emit(self, event: str, **fields) -> None:
        record = {"event": event, "at": _now_iso(), **fields}
        self._emit(record)
        if event not in {"sync_started"}:
            self._save_status(last_event=event, last_event_at=record["at"])

    def _save_status(self, **changes) -> None:
        self.status.update(changes)
        try:
            path = status_path(self.config)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(self.status, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError:
            pass

    def request_stop(self, reason: str) -> None:
        if not self.stop.is_set():
            self.stop_reason = reason
            self.stop.set()

    # ---------------------------------------------------------------- sync

    def _configured(self) -> bool:
        from .sync import sync_is_configured

        try:
            return sync_is_configured(self.config)
        except Exception:
            return False

    def run_sync(self, reason: str, request_id: str | None = None) -> int:
        from . import sync

        self.emit("sync_started", reason=reason)
        self._save_status(state="syncing", sync_started_at=_now_iso())
        try:
            if self.sync_runner is not None:
                result = self.sync_runner(self.config)
                exit_code = int(result.exit_code)
            else:
                exit_code = self._run_sync_process()
        except Exception as exc:  # never let one bad run end the daemon
            exit_code = 1
            self.emit("warning", code="sync_crashed", message=f"{exc.__class__.__name__}: {exc}")
        status = sync.sync_status(self.config, include_paths=True)
        changes = {"state": "idle"}
        if request_id:
            changes.update(last_request_id=request_id, last_request_exit_code=exit_code)
        self._save_status(**changes)
        self.emit("sync_finished", exit_code=exit_code, status=status)
        deferred = status.get("lease_deferred_paths") or []
        if deferred:
            self.emit("warning", code="lease_deferred", paths=deferred,
                      message="edited while another writer holds the lease; held back until the lease ends")
        state = sync._load_state(sync.paths_for(self.config))
        if exit_code == 0:
            for report in state.get("last_merge_reports", []) or []:
                if isinstance(report, dict):
                    self.emit("merge_failed", path=report.get("path"), reason=report.get("reason"))
        self._resolve_merges()
        return exit_code

    def _sync_command(self) -> list[str]:
        """``bindery sync --json`` for this vault, run by this same interpreter.

        The child must run the code this daemon runs. ``python -c`` puts the
        working directory first on ``sys.path``, where a checkout of some
        other project could hold a ``bindery`` package; drop it, and put this
        package's root first unless the interpreter already finds it there
        (an installed package, where prepending site-packages is not wanted).
        """
        package_root = str(Path(__file__).resolve().parents[1])
        bootstrap = ("import sys; root = sys.argv.pop(1); "
                     "sys.path[:] = [p for p in sys.path if p not in ('', '.')]; "
                     "root in sys.path or sys.path.insert(0, root); "
                     "from bindery.cli import main; raise SystemExit(main(sys.argv[1:]))")
        command = [sys.executable, "-c", bootstrap, package_root, "sync", "--json",
                   "--vault", str(self.config.vault), "--state-dir", str(self.config.state_dir)]
        if not self.config.semantic:
            command.append("--no-semantic")
        for directory in self.config.include or []:
            command += ["--include", directory]
        for directory in self.config.exclude or []:
            command += ["--exclude", directory]
        if self.hold_secrets:
            command.append("--hold-secrets")
        return command

    def _run_sync_process(self) -> int:
        """Run one sync in a child process and return its exit code.

        In a child, not in this process, for two reasons. Indexing loads the
        embedding model, and a long-lived daemon kept its hundreds of
        megabytes (and the ONNX runtime's arenas) resident for good - 1.5GB
        on an 8GB VM, enough for the OOM killer to pick the daemon. And a
        sync that is killed, runs out of memory or hangs now ends only
        itself: the daemon records what happened and syncs again later.
        """
        from . import platforms

        environment = dict(os.environ)
        environment["BINDERY_DAEMON_CHILD"] = "1"
        # The result is read back as UTF-8; on Windows a pipe would otherwise
        # use the ANSI code page and fail on a non-ASCII vault path.
        environment["PYTHONIOENCODING"] = "utf-8"
        options = platforms.process_group_options()
        if os.name == "nt":
            # A daemon started windowless must not open a console per sync.
            options["creationflags"] = options.get("creationflags", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen(
            self._sync_command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=None, env=environment, **options,
        )
        timeout = _sync_process_timeout()
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            platforms.stop_timed_out_process(process)
            return self._sync_process_failed(f"sync did not finish within {int(timeout)}s and was stopped")
        code = process.returncode
        if code in (0, 1, 2):
            try:
                reported = json.loads(stdout.decode("utf-8", "replace").strip().splitlines()[-1])
                return int(reported.get("exit_code", code))
            except (ValueError, IndexError, AttributeError, TypeError):
                pass
            if code == 0:
                return 0
        return self._sync_process_failed(_describe_exit(code))

    def _sync_process_failed(self, detail: str) -> int:
        """Record a sync that ended without reporting, so the state says so.

        The child could not write its own result. Its ``sync_in_progress``
        marker stays, so the next run cleans up after it; until then the
        state shows a retryable error rather than whatever it showed before.
        """
        from . import sync
        from .safeio import LockTimeout

        message = f"sync process ended abnormally: {detail}"
        self.emit("warning", code="sync_crashed", message=message)
        try:
            with sync.sync_lock(self.config, timeout=5):
                paths = sync.paths_for(self.config)
                state = sync._load_state(paths)
                state.update({"git": "error", "blocked_reason": None, "last_error": message,
                              "last_abnormal_exit": {"at": _now_iso(), "detail": detail}})
                sync._save_state(paths, state)
        except (LockTimeout, OSError):
            pass
        return 1

    def _resolve_merges(self) -> None:
        from . import merge

        try:
            events = (self.resolver or merge.resolve_pending)(self.config)
        except Exception as exc:
            self.emit("warning", code="merge_resolver_failed", message=f"{exc.__class__.__name__}: {exc}")
            return
        for event in events:
            fields = {k: v for k, v in event.items() if k != "event"}
            self.emit(event["event"], **fields)

    # ---------------------------------------------------------------- loop

    def _check_remote(self, now: float) -> None:
        from . import sync

        head, error = self.probe(self.config)
        checked_at = _now_iso()
        if error:
            offline = sync._is_offline_error(error)
            self.remote.schedule(now, offline=offline)
            self._save_status(last_remote_check={"at": checked_at, "ok": False,
                                                 "offline": offline, "error": " ".join(error.split())[:200]})
        else:
            self.remote.schedule(now)
            self._save_status(last_remote_check={"at": checked_at, "ok": True, "head": head})
            state = sync._load_state(sync.paths_for(self.config))
            if head and head != state.get("base_commit"):
                self.run_sync("remote")
        self._save_status(next_remote_check_at=_iso_after(self.wall(), self.remote.next_at - now))

    def _drain_events(self, now: float) -> None:
        while True:
            try:
                rel = self.events.get_nowait()
            except queue.Empty:
                return
            self.pending.add(rel)
            self.debouncer.note(now)

    def _take_request(self) -> str | None:
        path = request_path(self.config)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            payload = {}
        path.unlink(missing_ok=True)
        return str(payload.get("id") or uuid.uuid4().hex) if isinstance(payload, dict) else uuid.uuid4().hex

    def _warn_about_timer(self) -> None:
        from . import sync

        try:
            mode = sync.scheduler_mode(self.config)
        except Exception:
            return
        if mode == "timer":
            message = ("the periodic sync timer is still installed for this vault; the daemon replaces it. "
                       "Run: bindery sync install --mode daemon --write (or bindery sync uninstall --write)")
            print(f"bindery daemon: {message}", file=sys.stderr)
            self.emit("warning", code="timer_installed", message=message)

    def step(self) -> None:
        """One pass of the loop; separated so tests can drive it."""
        now = self.monotonic()
        self._drain_events(now)
        request_id = self._take_request()
        if request_id is not None:
            self.debouncer.reset()
            self.pending.clear()
            self.run_sync("request", request_id)
            self.fallback_at = self.monotonic() + FALLBACK_INTERVAL
            return
        if self.debouncer.due(now):
            changed = [rel for rel in sorted(self.pending) if differs_from_base(self.config, rel)]
            self.debouncer.reset()
            self.pending.clear()
            if changed and self._configured():
                self.run_sync("watch")
                self.fallback_at = self.monotonic() + FALLBACK_INTERVAL
                return
        wall_offset = self.wall() - now
        if abs(wall_offset - self.wall_offset) > SLEEP_JUMP:
            self.remote.check_now(now)
        self.wall_offset = wall_offset
        if self._configured() and now >= self.remote.next_at:
            self._check_remote(now)
        if self._configured() and self.monotonic() >= self.fallback_at:
            self.run_sync("fallback")
            self.fallback_at = self.monotonic() + FALLBACK_INTERVAL

    def start(self) -> bool:
        """Take the instance lock and announce the start. False if another daemon runs."""
        if not self.lock.acquire():
            saved = read_status(self.config)
            self._emit({"event": "already_running", "at": _now_iso(), "pid": saved.get("pid")})
            return False
        self.watcher = Watcher(self.config, self.events, self.stop, mode=self.watcher_mode,
                               on_fallback=self._on_watcher_fallback)
        self.watcher_kind = self.watcher.kind
        previous = read_status(self.config)
        self.status = {"pid": os.getpid(), "started_at": _now_iso(), "state": "idle",
                       "watcher": self.watcher_kind, "vault": str(self.config.vault)}
        abnormal = previous.get("state") not in (None, "stopped")
        if abnormal:
            # The last daemon never reached finish(): killed, OOM-killed, or
            # the machine went down. We hold the instance lock, so it is gone.
            self.status["previous_exit"] = {
                "pid": previous.get("pid"), "state": previous.get("state"),
                "started_at": previous.get("started_at"), "last_event": previous.get("last_event"),
                "last_event_at": previous.get("last_event_at"), "sync_started_at": previous.get("sync_started_at"),
                "detected_at": _now_iso(),
            }
        self._save_status()
        self.emit("started", pid=os.getpid(), vault=str(self.config.vault), watcher=self.watcher_kind)
        if abnormal:
            during = " during a sync" if previous.get("state") == "syncing" else ""
            self.emit("warning", code="previous_exit_abnormal", previous=self.status["previous_exit"],
                      message=f"the previous daemon (pid {previous.get('pid')}) ended without stopping{during}; "
                              "syncing now to reconcile its state")
        if not self._configured():
            self.emit("warning", code="sync_not_configured",
                      message="sync is not initialized for this vault; run bindery sync init --remote ... --write")
        self._warn_about_timer()
        now = self.monotonic()
        self.wall_offset = self.wall() - now
        self.fallback_at = now + FALLBACK_INTERVAL
        self.remote.schedule(now)
        self.watcher.start()
        return True

    def _on_watcher_fallback(self, detail: str) -> None:
        self.watcher_kind = "polling"
        self._save_status(watcher="polling")
        self.emit("warning", code="watcher_polling", message=f"file watcher unavailable, polling every {int(POLL_INTERVAL)}s ({detail})")

    def finish(self) -> None:
        self.emit("stopping", reason=self.stop_reason)
        self._save_status(state="stopped")
        self.lock.release()

    def run(self, on_started: Callable[[], None] | None = None) -> int:
        if not self.start():
            return EXIT_ALREADY_RUNNING
        if on_started is not None:
            on_started()
        try:
            if self._configured():
                self.run_sync("startup")
            while not self.stop.is_set():
                self.step()
                self.stop.wait(TICK)
        except KeyboardInterrupt:
            self.stop_reason = "interrupt"
        finally:
            self.stop.set()
            self.finish()
        return 0


def _describe_exit(code: int | None) -> str:
    if code is not None and code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = f"signal {-code}"
        hint = " (possibly the out-of-memory killer)" if name == "SIGKILL" else ""
        return f"killed by {name}{hint}"
    return f"exit status {code} without a result"


def _iso_after(wall_now: float, seconds: float) -> str:
    import datetime as _dt

    moment = _dt.datetime.fromtimestamp(wall_now + max(0.0, seconds), _dt.timezone.utc).replace(microsecond=0)
    return moment.isoformat().replace("+00:00", "Z")


def _watch_windows_stdin_pipe(stream, stop: threading.Event) -> bool:
    """Watch a Windows stdin pipe without leaving a blocking read pending."""
    import _winapi
    import msvcrt

    try:
        fd = stream.fileno()
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return False
    except (OSError, ValueError):
        return False

    # An outstanding read on a synchronous pipe can block other operations
    # on the handle, including when launching a child process.
    handle = msvcrt.get_osfhandle(fd)
    while not stop.is_set():
        available, _ = _winapi.PeekNamedPipe(handle)
        if available:
            if not os.read(fd, min(available, 4096)):
                break
        else:
            stop.wait(TICK)
    return True


def _watch_stdin(daemon: Daemon) -> None:
    """Stop when stdin closes: the parent (GUI) went away or asked us to stop."""
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    try:
        if os.name != "nt" or not _watch_windows_stdin_pipe(stream, daemon.stop):
            while stream.read(1):
                pass
    except (OSError, ValueError):
        pass
    if not daemon.stop.is_set():
        daemon.request_stop("stdin_closed")


def main(config, *, json_output: bool = False, exit_on_stdin_eof: bool = False,
         hold_secrets: bool = False, watcher: str = "auto") -> int:
    lock = threading.Lock()

    def emit(record: dict) -> None:
        with lock:
            if json_output:
                sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            else:
                detail = {k: v for k, v in record.items() if k not in {"event", "at", "status"}}
                if isinstance(record.get("status"), dict):
                    detail["git"] = record["status"].get("git")
                    if record["status"].get("error"):
                        detail["error"] = record["status"]["error"]
                text = json.dumps(detail, ensure_ascii=False) if detail else ""
                print(f"{record['at']} {record['event']} {text}".rstrip(), file=sys.stderr, flush=True)

    daemon = Daemon(config, emit=emit, hold_secrets=hold_secrets, watcher=watcher)
    reader = threading.Thread(target=_watch_stdin, args=(daemon,), name="bindery-stdin", daemon=True)

    def started() -> None:
        # Only once this process owns the vault: a refused second daemon
        # must not leave a thread blocked in a read of stdin, which aborts
        # the interpreter at shutdown.
        if json_output or exit_on_stdin_eof:
            reader.start()

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            signal.signal(number, lambda signum, _frame: daemon.request_stop(signal.Signals(signum).name.lower()))
        except (ValueError, OSError):
            pass
    code = daemon.run(on_started=started)
    if reader.is_alive():
        # Stopped by a signal while the reader still blocks on stdin; a
        # normal interpreter shutdown would abort on that buffered read.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code
