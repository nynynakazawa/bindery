"""Advisory, expiring leases on vault notes.

A lease says "this note is being written by <client>@<machine> until T".
It exists to stop two agents from writing the same note at the same time,
which the sync would otherwise turn into a conflict copy. It never blocks
the sync itself and never protects a note from a human: an editor that does
not ask is detected afterwards (see ``sync._lease_deferred_paths``), not
prevented.

Two tables are consulted:

* the local table ``<state-dir>/leases-<vault-key>.json``, guarded by a file
  lock, which is authoritative on this machine;
* the leases other machines published in the encrypted manifest, which the
  last sync copied into the sync state as ``remote_leases``. These lag by up
  to one sync interval, so leases are strong on one machine and best-effort
  across machines; the three-way merge absorbs the rest.

Each local entry also carries an ``owner`` token. Two Claude sessions on the
same machine share the holder string ``claude@<machine>`` but not the token,
so they still exclude each other. The token never leaves this machine.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from .safeio import atomic_write, file_lock

#: How long a lease lives without a heartbeat.
LEASE_SECONDS = 600
#: How often a holder that is still writing renews its leases.
HEARTBEAT_SECONDS = 120
#: A published lease with less than this left is republished by the next sync.
REPUBLISH_BELOW_SECONDS = 300


class LeaseHeld(RuntimeError):
    """Someone else holds a valid lease on the path."""

    def __init__(self, path: str, lease: dict) -> None:
        super().__init__(f"{path} is being edited by {lease.get('holder')} until {lease.get('expires_at')}")
        self.path = path
        self.lease = {"holder": lease.get("holder"), "expires_at": lease.get("expires_at")}


@dataclass(frozen=True, slots=True)
class Holder:
    """Who is asking: the public holder string and a private owner token."""

    name: str
    owner: str


def _utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def iso(moment: _dt.datetime) -> str:
    return moment.astimezone(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: object) -> _dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    return moment


def client_id() -> str:
    """The calling client, from BINDERY_CLIENT; ``unknown`` when unset (§12.2)."""
    value = os.environ.get("BINDERY_CLIENT", "").strip()
    return value or "unknown"


def holder_for(config, client: str | None = None, owner: str | None = None) -> Holder:
    from .sync import machine_label

    name = f"{client or client_id()}@{machine_label(config)}"
    return Holder(name, owner or uuid.uuid4().hex)


def machine_of(holder: str) -> str:
    return holder.rsplit("@", 1)[1] if "@" in holder else ""


def table_path(config) -> Path:
    from .sync import vault_key

    return Path(config.state_dir) / f"leases-{vault_key(config.vault)}.json"


def _valid(entry: object, now: _dt.datetime) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("holder"), str):
        return False
    expires = parse_iso(entry.get("expires_at"))
    return expires is not None and expires > now


def _read_table(path: Path) -> dict[str, dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    leases = value.get("leases") if isinstance(value, dict) else None
    return dict(leases) if isinstance(leases, dict) else {}


def _write_table(path: Path, leases: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps({"version": 1, "leases": leases}, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _locked(config):
    path = table_path(config)
    return file_lock(path, Path(config.state_dir), 10.0)


def local_leases(config, *, now: _dt.datetime | None = None) -> dict[str, dict]:
    """Unexpired entries of this machine's table, including private fields."""
    now = now or _utcnow()
    return {path: dict(entry) for path, entry in _read_table(table_path(config)).items() if _valid(entry, now)}


def remote_leases(config, *, now: _dt.datetime | None = None) -> dict[str, dict]:
    """Unexpired leases other machines published, as of the last sync."""
    from .sync import _load_state, machine_label, paths_for

    now = now or _utcnow()
    state = _load_state(paths_for(config))
    raw = state.get("remote_leases")
    if not isinstance(raw, dict):
        return {}
    here = machine_label(config)
    return {
        path: {"holder": entry["holder"], "expires_at": entry["expires_at"]}
        for path, entry in raw.items()
        if isinstance(path, str) and _valid(entry, now) and machine_of(entry["holder"]) != here
    }


def public(entry: dict | None) -> dict | None:
    """The contract shape of a lease (§12.5): holder and expiry only."""
    if not entry:
        return None
    return {"holder": entry.get("holder"), "expires_at": entry.get("expires_at")}


def current(config, path: str, *, now: _dt.datetime | None = None) -> dict | None:
    """The lease that governs ``path`` right now, or None."""
    now = now or _utcnow()
    local = local_leases(config, now=now).get(path)
    if local is not None:
        return local
    return remote_leases(config, now=now).get(path)


def all_current(config, *, now: _dt.datetime | None = None) -> dict[str, dict]:
    now = now or _utcnow()
    merged = dict(remote_leases(config, now=now))
    merged.update(local_leases(config, now=now))
    return merged


def acquire(config, path: str, holder: Holder, *, seconds: int = LEASE_SECONDS,
            now: _dt.datetime | None = None) -> dict:
    """Take or extend the lease on ``path``; raise LeaseHeld if another has it."""
    now = now or _utcnow()
    with _locked(config):
        table = _read_table(table_path(config))
        existing = table.get(path)
        if _valid(existing, now) and existing.get("owner") != holder.owner:
            raise LeaseHeld(path, existing)
        remote = remote_leases(config, now=now).get(path)
        if remote is not None:
            raise LeaseHeld(path, remote)
        entry = {
            "holder": holder.name,
            "owner": holder.owner,
            "acquired_at": (existing or {}).get("acquired_at") if _valid(existing, now) else iso(now),
            "expires_at": iso(now + _dt.timedelta(seconds=seconds)),
        }
        if _valid(existing, now) and existing.get("sha256"):
            entry["sha256"] = existing["sha256"]
        table = {p: e for p, e in table.items() if _valid(e, now)}
        table[path] = entry
        _write_table(table_path(config), table)
        return dict(entry)


def check(config, path: str, holder: Holder, *, now: _dt.datetime | None = None) -> None:
    """Raise LeaseHeld if someone other than ``holder`` holds ``path``; take nothing."""
    now = now or _utcnow()
    local = local_leases(config, now=now).get(path)
    if local is not None and local.get("owner") != holder.owner:
        raise LeaseHeld(path, local)
    remote = remote_leases(config, now=now).get(path)
    if remote is not None:
        raise LeaseHeld(path, remote)


def record_write(config, path: str, holder: Holder, sha256: str) -> None:
    """Remember what the holder last wrote, so a different hash means a direct edit."""
    with _locked(config):
        table = _read_table(table_path(config))
        entry = table.get(path)
        if isinstance(entry, dict) and entry.get("owner") == holder.owner:
            entry["sha256"] = sha256
            _write_table(table_path(config), table)


def renew(config, paths: list[str], holder: Holder, *, seconds: int = LEASE_SECONDS,
          now: _dt.datetime | None = None) -> list[str]:
    """Heartbeat: extend the holder's own leases. Returns the paths still held."""
    now = now or _utcnow()
    kept: list[str] = []
    with _locked(config):
        table = _read_table(table_path(config))
        for path in paths:
            entry = table.get(path)
            if _valid(entry, now) and entry.get("owner") == holder.owner:
                entry["expires_at"] = iso(now + _dt.timedelta(seconds=seconds))
                kept.append(path)
        _write_table(table_path(config), {p: e for p, e in table.items() if _valid(e, now)})
    return kept


def release(config, path: str, holder: Holder) -> None:
    with _locked(config):
        table = _read_table(table_path(config))
        entry = table.get(path)
        if isinstance(entry, dict) and entry.get("owner") == holder.owner:
            del table[path]
            _write_table(table_path(config), table)


def release_all(config, holder: Holder) -> None:
    with _locked(config):
        table = _read_table(table_path(config))
        kept = {p: e for p, e in table.items() if not (isinstance(e, dict) and e.get("owner") == holder.owner)}
        if kept != table:
            _write_table(table_path(config), kept)


def published(config, *, now: _dt.datetime | None = None) -> dict[str, dict]:
    """This machine's leases in manifest form: holder and expiry, nothing private."""
    return {path: public(entry) for path, entry in local_leases(config, now=now).items()}
