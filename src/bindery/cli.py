"""Command line interface.

`serve` is what the agents run. The remaining commands exist so that a human
can inspect and repair the index without going through an agent, which matters
when the thing being debugged is the agent's own memory.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import subprocess
import datetime as _dt
import tomllib
import shlex
from pathlib import Path

from . import __version__, hooks, jsonc
from .config import Config, _clean_prefixes
from .episodes import set_baseline
from .indexer import index_path, reindex
from .search import search
from .safeio import ConcurrentUpdate, atomic_config_update, atomic_write, update_text
from .store import SCHEMA_VERSION, Store
from .workspace import MARKER as MARKER_HINT
from .workspace import resolve as resolve_project


class ConfigWriteError(RuntimeError):
    """A requested configuration update could not be applied safely."""


class _RegisteredArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _add_common(parser: argparse.ArgumentParser, *, suppress_defaults: bool = False) -> None:
    absent = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument("--vault", default=absent,
                        help="Directory of Markdown notes (default: $BINDERY_VAULT).")
    parser.add_argument("--state-dir", default=absent, help="Where to keep the index.")
    parser.add_argument("--no-semantic", action="store_true", default=absent,
                        help="Keyword search only.")
    parser.add_argument(
        "--include",
        action="append",
        default=absent,
        metavar="DIR",
        help=(
            "Index ONLY this vault-relative directory. Repeatable. Naming any "
            "directory excludes everything else - use it when the vault holds "
            "more than work notes."
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=absent,
        metavar="DIR",
        help="Never index this vault-relative directory. Repeatable.",
    )



def _add_project(parser: argparse.ArgumentParser, *, suppress_defaults: bool = False) -> None:
    """Name the codebase whose memory this command is about.

    Every subcommand takes it, and it means the same thing in all of them. It
    briefly did not: `install` and `setup` used `--project` for which config
    file to write, so `setup --project alpha` was a parse error rather than a
    way to name a project. That flag is `--local` now.
    """
    parser.add_argument(
        "--project",
        default=argparse.SUPPRESS if suppress_defaults else None,
        help=(
            "Name the codebase these notes belong to (default: detected from the "
            "git remote of the working directory). Pass '' to disable scoping."
        ),
    )


def _add_serve_options(parser: argparse.ArgumentParser) -> None:
    _add_common(parser, suppress_defaults=True)
    _add_project(parser, suppress_defaults=True)
    parser.add_argument("--max-tokens", type=int, help="Default response budget.")
    parser.add_argument("--limit", type=int, help="Default passages per search.")


def _vault_from_registered_clients() -> str | None:
    """The vault every registered client agrees on, if exactly one.

    Apps launched from Finder (Bindery.app) and plain shells do not inherit
    BINDERY_VAULT, but the client configs written by `install` record it.
    When they all name the same vault, that is the user's vault.
    """
    try:
        probe = Config.resolve()
        vaults = {v for v in (_registered_vault(spec) for spec in _client_targets(probe, "user").values()) if v}
    except Exception:
        return None
    return vaults.pop() if len(vaults) == 1 else None


def _vault_is_configured(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "vault", None) or os.environ.get("BINDERY_VAULT", "").strip())


def _config_from(args: argparse.Namespace) -> Config:
    command = getattr(args, "command", None)
    uses_registered_vault = (
        command in {"status", "sync", "daemon", "hook", "clients", "notes", "read", "recent", "ranking"}
        or (command == "search" and getattr(args, "json", False))
    )
    if uses_registered_vault and not _vault_is_configured(args):
        agreed = _vault_from_registered_clients()
        if agreed:
            args.vault = agreed
    return Config.resolve(
        vault=getattr(args, "vault", None),
        state_dir=getattr(args, "state_dir", None),
        max_tokens=getattr(args, "max_tokens", None),
        limit=getattr(args, "limit", None),
        semantic=False if getattr(args, "no_semantic", False) else None,
        include=getattr(args, "include", None),
        exclude=getattr(args, "exclude", None),
        project=getattr(args, "project", None),
    )


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    serve(_config_from(args))
    return 0


def _reindex_config(args: argparse.Namespace) -> Config | None:
    """Only refresh a discovered index when clients agree on its contents and location."""
    if _vault_is_configured(args):
        return _config_from(args)

    agreed = None
    settings = None
    unreadable = None
    parser = _RegisteredArgumentParser(add_help=False)
    _add_common(parser)
    _add_project(parser)
    serve_parser = parser.add_subparsers(required=True).add_parser("serve", add_help=False)
    _add_serve_options(serve_parser)
    # A refresh can remove notes outside its boundary, so agreeing on the
    # vault alone is insufficient when the CLI selects one automatically.
    for spec in _client_targets(Config.resolve(project=""), "user").values():
        try:
            entry = _registered_entry(spec)
        except (OSError, ValueError, TypeError, AttributeError):
            unreadable = spec["path"]
            continue
        if not entry:
            continue
        try:
            registered = _parse_registered_serve(parser, entry)
        except ValueError:
            print(f"Cannot interpret Bindery settings in {spec['path']}. "
                  "Specify --vault and the intended index settings explicitly.", file=sys.stderr)
            return None
        if not registered.vault:
            continue
        candidate = argparse.Namespace(**vars(args))
        candidate.vault = registered.vault
        for name in ("state_dir", "include", "exclude"):
            if getattr(args, name, None) or os.environ.get(f"BINDERY_{name.upper()}", "").strip():
                continue
            setattr(candidate, name, getattr(registered, name))
        config = _config_from(candidate)
        effective = (config.vault, config.state_dir.resolve(), set(config.include), set(config.exclude))
        if settings is not None and settings != effective:
            print("Registered clients disagree on vault, state-dir, include or exclude. "
                  "Specify --vault and the intended index settings explicitly.", file=sys.stderr)
            return None
        agreed, settings = config, effective
    if agreed is not None and unreadable is not None:
        print(f"Cannot verify registered Bindery settings in {unreadable}. "
              "Specify --vault and the intended index settings explicitly.", file=sys.stderr)
        return None
    return agreed or _config_from(args)


def _parse_registered_serve(parser: argparse.ArgumentParser, entry: dict) -> argparse.Namespace:
    launch_args = entry.get("args", [])
    env = entry.get("env", {})
    if not isinstance(launch_args, list) or not all(isinstance(arg, str) for arg in launch_args):
        raise ValueError("Invalid Bindery arguments")
    if not isinstance(env, dict):
        raise ValueError("Invalid Bindery environment")
    if launch_args[:2] == ["-m", "bindery"]:
        launch_args = launch_args[2:]
    registered = parser.parse_args(launch_args or ["serve"])
    for name in ("vault", "state_dir", "include", "exclude"):
        value = env.get(f"BINDERY_{name.upper()}", "")
        if not isinstance(value, str):
            raise ValueError("Invalid Bindery setting")
        if value.strip() and not getattr(registered, name):
            setattr(registered, name, value.split(",") if name in {"include", "exclude"} else value.strip())
    return registered


def cmd_index(args: argparse.Namespace) -> int:
    config = _reindex_config(args)
    if config is None:
        return 2
    store = Store(config.db_path)
    report = reindex(config, store, force=args.force)
    if args.embed:
        count = _embed_missing(config, store)
        print(f"embedded {count} passage(s)")
        # Catches the case where sqlite-vec was installed after the vectors
        # were: they are all in `vectors`, and the ANN index has never seen
        # them. Cheap when it is already in step.
        if store.ann_enabled:
            print(f"nearest-neighbour index: {store.rebuild_vector_index()} vector(s)")
    print(json.dumps(report.as_dict(), indent=2))
    store.close()
    return 0


def _embed_missing(config: Config, store: Store) -> int:
    """Fill in vectors for passages that do not have one yet."""
    if not config.semantic:
        return 0
    from .embed import load_backend

    # Explicit: the user asked for embeddings, so a recent failed fetch from a
    # background sync must not stop this one from trying.
    backend = load_backend(explicit=True)
    if backend is None:
        print(
            "No embedding backend installed; keyword search remains active.\n"
            "Install one with:  uv tool install --force 'bindery-mcp[semantic]'",
            file=sys.stderr,
        )
        return 0
    from .indexer import refresh_embeddings

    done = refresh_embeddings(config, store)
    return done


def cmd_search(args: argparse.Namespace) -> int:
    if args.json:
        return cmd_dashboard(args)
    config = _reindex_config(args)
    if config is None:
        return 2
    store = Store(config.db_path)
    reindex(config, store)
    hits, meta = search(config, store, args.query, limit=args.limit, max_tokens=args.max_tokens)
    print(f"{meta['returned']} passage(s), ~{meta['tokens']} tokens "
          f"({meta['truncated']} dropped by budget)\n")
    for hit in hits:
        where = hit.chunk.path + (f" # {hit.chunk.breadcrumb}" if hit.chunk.breadcrumb else "")
        print(f"--- {where}  [{hit.matched_by}]")
        print(hit.chunk.body)
        print()
    store.close()
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    from . import dashboard

    try:
        config = _config_from(args)
        if not _vault_is_configured(args):
            raise dashboard.DashboardError("未索引")
        result = dashboard.payload(
            config,
            args.command,
            value=getattr(args, "query", getattr(args, "path", "")),
            limit=getattr(args, "limit", None),
            max_tokens=getattr(args, "max_tokens", None),
        )
        error = None
    except dashboard.DashboardError as exc:
        result, error = dashboard.EMPTY_PAYLOADS[args.command], str(exc)
    except (OSError, sqlite3.DatabaseError, ValueError, RuntimeError, OverflowError):
        result, error = dashboard.EMPTY_PAYLOADS[args.command], "Vault または索引を読み取れません"
    print(json.dumps({**result, "error": error}))
    return 0


def _read_status_db(config: Config) -> dict | None:
    """Read index health without opening Store or changing the database."""
    path = config.db_path
    if not path.is_file():
        return None
    try:
        with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "meta" not in tables:
                return {"stats": {"notes": 0, "chunks": 0, "links": 0, "vectors": 0},
                        "migration": True, "rebuild": False}
            row = conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
            migration = row is None or str(row[0]) != str(SCHEMA_VERSION)
            stats: dict[str, int] = {}
            for table in ("notes", "chunks", "links", "vectors"):
                stats[table] = (
                    int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    if table in tables else 0
                )
            rebuild_row = conn.execute(
                "SELECT value FROM meta WHERE key='rebuild_required'"
            ).fetchone()
            rebuild = bool(rebuild_row and str(rebuild_row[0]) == "1")
            return {"stats": stats, "migration": migration, "rebuild": rebuild}
    except (OSError, sqlite3.DatabaseError):
        return {"stats": {"notes": 0, "chunks": 0, "links": 0, "vectors": 0},
                "migration": True, "rebuild": False, "unreadable": True}


def cmd_status(args: argparse.Namespace) -> int:
    config = _config_from(args)
    explicitly_configured = _vault_is_configured(args)
    db_info = _read_status_db(config) if explicitly_configured else None
    stats = (db_info or {"stats": {"notes": 0, "chunks": 0, "links": 0, "vectors": 0}})["stats"]
    backend = None
    if not getattr(args, "json", False):
        from .embed import load_backend
        backend = (
            load_backend()
            if db_info and config.vault.exists() and not db_info.get("migration") and config.semantic
            else None
        )

    problems: list[str] = []
    if not explicitly_configured:
        problems.append("vault is not specified; index is not initialized (未索引)")
    elif not config.vault.exists():
        problems.append(f"vault does not exist: {config.vault}")
    elif db_info is None:
        problems.append(f"vault is not indexed (未索引): {config.vault}")
    elif db_info.get("unreadable"):
        problems.append(f"index cannot be read without changing it: {config.db_path}")
    elif db_info.get("migration") or db_info.get("rebuild"):
        problems.append("index needs migration or rebuild; run: bindery index")
    elif stats["notes"] == 0:
        problems.append(f"vault has no indexed Markdown notes: {config.vault}")
    if not getattr(args, "json", False) and config.semantic and db_info and not db_info.get("migration") and backend is None:
        problems.append("semantic search requested but no backend installed "
                        "(uv tool install --force 'bindery-mcp[semantic]') - keyword search still works")
    if backend is not None and stats["vectors"] < stats["chunks"]:
        problems.append(f"{stats['chunks'] - stats['vectors']} passage(s) not embedded yet "
                        "(run: bindery index --embed)")

    if getattr(args, "json", False):
        problems = list(problems)
        payload = {
            "version": __version__,
            "vault": str(config.vault),
            "vault_exists": config.vault.exists(),
            "indexed": bool(db_info and not db_info.get("migration") and not db_info.get("unreadable")),
            "notes": stats["notes"] if db_info else None,
            "passages": stats["chunks"] if db_info else None,
            "embedded": stats["vectors"] if db_info else None,
            "semantic": "configured" if config.semantic else "off (keyword only)",
            "state_dir": str(config.state_dir),
            "error": "; ".join(problems) if problems else None,
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    print(f"bindery {__version__}")
    print(f"  vault          {config.vault}")
    print(f"  index          {config.db_path}")
    print(f"  notes          {stats['notes']}")
    print(f"  passages       {stats['chunks']}")
    print(f"  links          {stats['links']}")
    print(f"  embedded       {stats['vectors']}")
    print(f"  max tokens     {config.max_tokens}")
    from .workspace import resolve

    print(f"  project        {resolve(state_dir=config.state_dir).describe()}")
    print(f"  semantic       {backend.name if backend else 'off (keyword only)'}")
    if backend:
        print("  vector index   read-only status")
    if problems:
        print("\nissues:")
        for problem in problems:
            print(f"  ! {problem}")
    else:
        print("\nready")
    return 1 if problems else 0


#: Where each JSON format keeps its servers (see clients_registry.FORMATS).
_JSON_CONTAINERS = {
    "mcpServers": "mcpServers",
    "servers": "servers",
    "copilot": "mcpServers",
    "amp": "amp.mcpServers",
    "context_servers": "context_servers",
    "opencode": "mcp",
    "servers-notype": "servers",
    "jan": "mcpServers",
    "5ire": "mcpServers",
}

#: grok-dev keeps servers in a list, each naming itself with "id".
_GROK_PATH = ["mcp", "servers"]


def _container(spec: dict) -> str:
    return _JSON_CONTAINERS[spec["format"]]


def _find_json_entry(fmt: str, document: dict) -> object:
    """The raw ``bindery`` entry in a parsed JSON config, or None.

    Raises ValueError when the place the entry belongs has the wrong shape,
    so callers leave such a file alone instead of guessing.
    """
    if fmt == "grok-community":
        mcp = document.get("mcp", {})
        servers = mcp.get("servers", []) if isinstance(mcp, dict) else None
        if not isinstance(servers, list):
            raise ValueError("a non-list 'mcp.servers'")
        return next((item for item in servers if isinstance(item, dict) and item.get("id") == "bindery"), None)
    container = _JSON_CONTAINERS[fmt]
    servers = document.get(container, {})
    if not isinstance(servers, dict):
        raise ValueError(f"a non-object {container!r}")
    return servers.get("bindery")


def _find_vibe_entry(document: dict) -> object:
    servers = document.get("mcp_servers", [])
    if not isinstance(servers, list):
        raise ValueError("'mcp_servers' is not an array of tables")
    return next((item for item in servers if isinstance(item, dict) and item.get("name") == "bindery"), None)


def _normalize_entry(fmt: str, entry: object) -> object:
    """Read any format's entry back as {command, args, env}."""
    if fmt != "opencode" or not isinstance(entry, dict):
        return entry
    command = entry.get("command")
    if not isinstance(command, list) or not command:
        return entry
    return {"command": command[0], "args": list(command[1:]), "env": entry.get("environment", {})}


def _registered_entry(spec: dict) -> dict | None:
    if spec.get("path") is None or spec["format"] == "manual":
        return None
    path = Path(spec["path"])
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    if spec["format"] == "toml":
        entry = tomllib.loads(raw).get("mcp_servers", {}).get("bindery")
    elif spec["format"] == "vibe-toml":
        entry = _find_vibe_entry(tomllib.loads(raw))
    else:
        document = jsonc.loads(raw)
        if not isinstance(document, dict):
            raise ValueError("Invalid client configuration")
        entry = _normalize_entry(spec["format"], _find_json_entry(spec["format"], document))
    if entry is not None and not isinstance(entry, dict):
        raise ValueError("Invalid Bindery registration")
    return entry


def _registered_vault(spec: dict) -> str | None:
    try:
        entry = _registered_entry(spec)
        args = entry.get("args", []) if isinstance(entry, dict) else []
        if "--vault" in args:
            return str(args[args.index("--vault") + 1])
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        return None
    return None


_INTERPRETERS = {"node", "python", "python3", "bun", "deno", "sh", "bash", "zsh", "env"}


def _classify_executable(executable: str, command: str = "") -> str:
    """Name the agent from a process's executable, never from its arguments.

    Matching words anywhere in the command line misreads prompts: an agent
    asked about "bindery" or "claude" would be attributed to the wrong client.
    When the executable is an interpreter (an npm-installed CLI runs as node),
    the script it runs is the program, so look at that path instead.
    """
    name = Path(executable).name.lower()
    if name in _INTERPRETERS or name.startswith("python"):
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = command.split()
        script = next((part for part in parts[1:] if not part.startswith("-")), "")
        name = Path(script).name.lower()
    if name in {"agy", "antigravity"} or name.startswith("antigravity"):
        return "antigravity"
    if name in {"claude", "claude-code"} or name.startswith("claude"):
        return "claude"
    if name.startswith("codex"):
        return "codex"
    return "unknown"


def _process_vault(command: str) -> str | None:
    try:
        parts = shlex.split(command)
    except ValueError:
        return None
    try:
        return parts[parts.index("--vault") + 1]
    except (ValueError, IndexError):
        return None


def _connections() -> list[dict]:
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart=,command="],
            capture_output=True, text=True, check=False, timeout=5,
        )
        # `comm` is the executable path alone, which may contain spaces
        # (".../Application Support/..."), so it cannot be cut out of `command`.
        names = subprocess.run(
            ["ps", "-axo", "pid=,comm="],
            capture_output=True, text=True, check=False, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    executables: dict[int, str] = {}
    for line in names.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            executables[int(parts[0])] = parts[1]
    rows: dict[int, dict] = {}
    for line in result.stdout.splitlines():
        match = re.match(r"\s*(\d+)\s+(\d+)\s+(.{24})\s+(.*)", line)
        if not match:
            continue
        pid, ppid = int(match.group(1)), int(match.group(2))
        started = None
        try:
            started = _dt.datetime.strptime(match.group(3), "%a %b %d %H:%M:%S %Y").replace(tzinfo=_dt.datetime.now().astimezone().tzinfo).isoformat()
        except ValueError:
            pass
        rows[pid] = {"pid": pid, "ppid": ppid, "command": match.group(4), "started_at": started}
    found: list[dict] = []
    for row in rows.values():
        if "bindery" not in row["command"] or "serve" not in row["command"]:
            continue
        current = row
        client = "unknown"
        visited: set[int] = set()
        current = rows.get(row["ppid"])  # the server itself is never the client
        while current and current["pid"] not in visited:
            visited.add(current["pid"])
            executable = executables.get(current["pid"], current["command"].split(" ", 1)[0])
            detected = _classify_executable(executable, current["command"])
            if detected != "unknown":
                client = detected
                break
            current = rows.get(current["ppid"])
        found.append({"client": client, "pid": row["pid"], "started_at": row["started_at"], "vault": _process_vault(row["command"])})
    return sorted(found, key=lambda item: item["pid"])


def _json_error(code: str, message: str, exit_code: int, **extra) -> int:
    """The §12.1 failure shape: one JSON object on stdout, prose on stderr."""
    print(json.dumps({"ok": False, "error": code, "message": message, **extra}, ensure_ascii=False))
    print(f"bindery: {message}", file=sys.stderr)
    return exit_code


_PERMISSION_FAMILIES = {
    "codex": "Codex", "claude": "Claude", "devin": "Devin", "kiro": "Kiro",
    "cline": "Cline", "copilot-xcode-eclipse": "GitHub Copilot",
}
_PERMISSION_LABELS = {
    "claude-desktop": ("Claude", "Claude Desktop"),
    "vscode": ("GitHub Copilot", "VS Code"),
    "copilot-cli": ("GitHub Copilot", "CLI"),
    "copilot-jetbrains": ("GitHub Copilot", "JetBrains"),
    "tabnine": ("Tabnine", "CLI"), "tabnine-ide": ("Tabnine", "IDE"),
}
_HOST_LABELS = {"app": "App", "cli": "CLI", "vscode": "VS Code", "ide": "IDE",
                "xcode": "Xcode", "eclipse": "Eclipse"}


def _permission_detected(client_id: str) -> bool:
    home = Path.home()
    parent, host = client_id.rsplit("-", 1)
    if host == "cli":
        name = "kiro-cli" if parent == "kiro" else parent
        # Finder launches the GUI without the interactive shell's PATH.
        paths = [os.environ.get("PATH", ""), home / ".volta/bin", home / ".local/bin",
                 Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
        return shutil.which(name, path=os.pathsep.join(map(str, paths))) is not None
    if host == "vscode":
        extension = {"codex": "openai.chatgpt", "claude": "anthropic.claude-code",
                     "cline": "saoudrizwan.claude-dev"}[parent]
        return any(path.is_dir() for root in (".vscode", ".vscode-insiders", ".vscode-server")
                   for path in (home / root / "extensions").glob(extension + "-*"))
    if host == "eclipse":
        return any((home / ".eclipse").glob("**/com.microsoft.copilot*")) or any(
            (home / ".p2/pool/plugins").glob("com.microsoft.copilot*"))
    app = "GitHub Copilot for Xcode" if host == "xcode" else _PERMISSION_FAMILIES[parent]
    for root in (Path("/Applications"), home / "Applications"):
        if (root / (app + ".app")).is_dir():
            return True
        if parent == "codex" and (root / "ChatGPT.app/Contents/Resources/codex-cli").is_dir():
            return True
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        return any((folder / (app + ".exe")).is_file() for folder in
                   (local / "Programs" / app, local / app, local / "Microsoft/WindowsApps"))
    return any((root / (app.lower() + ".desktop")).is_file()
               for root in (home / ".local/share/applications", Path("/usr/share/applications")))


def cmd_clients_list(args: argparse.Namespace) -> int:
    """`clients list --json` (§12.4): every registry client and its permissions."""
    from . import clients_registry, permissions

    config = _config_from(args)
    detected = _detect_clients(extended=True)
    clients = []
    for client in clients_registry.REGISTRY:
        clients.append({
            "id": client.id,
            "label": client.label,
            "group": client.group,
            "detected": client.id in detected,
            "permissions": permissions.effective(config.state_dir, client.id),
            "registrable": clients_registry.writable(client),
            "verified": client.verified,
        })
    payload = {"clients": clients, "other": {"permissions": permissions.effective(config.state_dir, "other")}}
    if getattr(args, "json", False):
        rows = []
        for row in clients:
            parent = row["id"]
            if parent in permissions.SPLITS:
                for child in permissions.SPLITS[parent]:
                    rows.append({
                        **row, "id": child, "group": clients_registry.MAJOR,
                        "family": _PERMISSION_FAMILIES[parent],
                        "label": ("Claude Code (App)" if child == "claude-app" else
                                  "Desktop" if child.endswith("-app") else _HOST_LABELS[child.rsplit("-", 1)[1]]),
                        "detected": _permission_detected(child),
                        "permissions": permissions.effective(config.state_dir, child),
                        "registrable": False,
                    })
            elif parent in _PERMISSION_LABELS:
                family, label = _PERMISSION_LABELS[parent]
                rows.append({**row, "family": family, "label": label, "group": clients_registry.MAJOR})
            else:
                rows.append(row)
        payload["permission_clients"] = rows
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    for row in clients:
        off = [key for key, on in row["permissions"].items() if not on]
        mark = "*" if row["detected"] else " "
        print(f"{mark} {row['id']:<24} {row['group']:<6} {('off: ' + ', '.join(off)) if off else 'all on'}")
    return 0


def cmd_clients_set(args: argparse.Namespace) -> int:
    from . import permissions

    if args.value not in ("on", "off"):
        message = f"invalid permission value: {args.value!r} (expected 'on' or 'off')"
        if getattr(args, "json", False):
            return _json_error("invalid_input", message, 2)
        print(f"bindery: {message}", file=sys.stderr)
        return 2

    config = _config_from(args)
    value = args.value == "on"
    try:
        group = permissions.set_permission(config.state_dir, args.target, args.permission, value)
    except permissions.PermissionError_ as exc:
        code = "unknown_permission" if args.permission not in permissions.KEYS else "unknown_client"
        return _json_error(code, str(exc), 2)
    payload = {"ok": True, "id": group if group == permissions.OTHER else args.target,
               "permission": args.permission, "value": value}
    print(json.dumps(payload, ensure_ascii=False) if getattr(args, "json", False)
          else f"{payload['id']}: {args.permission} {'on' if value else 'off'}")
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    """`notes list|show|write` (§12.5); without an action, the dashboard payload."""
    from . import leases, notes

    action = getattr(args, "notes_action", None)
    if action is None:
        return cmd_dashboard(args)
    config = _config_from(args)
    try:
        if action == "list":
            payload = notes.list_notes(config)
        elif action == "show":
            payload = notes.show_note(config, args.path)
        else:
            raw = sys.stdin.buffer.read()
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                return _json_error("invalid_input", "the note on standard input is not UTF-8", 2)
            payload = notes.write_note(config, args.path, content)
    except leases.LeaseHeld as exc:
        return _json_error("lease_held", str(exc), 3, lease=exc.lease)
    except notes.NoteError as exc:
        return _json_error(exc.code, str(exc), 2)
    except OSError as exc:
        return _json_error("io_error", f"{exc.__class__.__name__}: {exc}", 1)
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_clients(args: argparse.Namespace) -> int:
    action = getattr(args, "clients_action", None)
    if action == "list":
        return cmd_clients_list(args)
    if action == "set":
        return cmd_clients_set(args)
    config = _config_from(args)
    targets = _client_targets(config, "user")
    clients = []
    for client_id, spec in sorted(targets.items()):
        # The JSON contract uses the canonical IDs for the three primary
        # clients, while account-specific Codex profiles remain visible.
        canonical = client_id.split(":", 1)[0]
        clients.append({
            "id": canonical,
            "label": spec["label"],
            "detected": canonical in _detect_clients() or client_id in _detect_clients(),
            "registered": _registered_vault(spec) is not None,
            "config_path": str(spec["path"]),
            "vault": _registered_vault(spec),
        })
    payload = {"clients": clients, "connections": _connections(), "error": None}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _sync_result_output(result, *, json_output: bool) -> int:
    status = dict(result.status or {})
    if result.exit_code:
        error = status.get("error") or status.get("last_error") or status.get("blocked_reason") or result.message
        if error:
            error = " ".join(str(error).split())
            status["error"] = error
            print(f"bindery sync: {error}", file=sys.stderr)
    if json_output:
        print(json.dumps({"exit_code": result.exit_code, "status": status}, ensure_ascii=False))
        return result.exit_code
    if result.message:
        print(result.message)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return result.exit_code


def cmd_sync(args: argparse.Namespace) -> int:
    from . import sync

    action = getattr(args, "sync_action", "run")
    hold_secrets = getattr(args, "hold_secrets", False)
    if hold_secrets and action not in {"run", "init", "pair", "accept-key", "install", "rekey"}:
        return _sync_result_output(
            sync.SyncResult(2, {}, f"--hold-secrets does not apply to sync {action.replace('key-export', 'key export')}"),
            json_output=getattr(args, "json", False),
        )
    config = _config_from(args)
    if action == "status":
        json_output = getattr(args, "json", False)
        payload = sync.sync_status(config, include_paths=json_output)
        if json_output:
            print(json.dumps(payload))
            return 0
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if action == "init":
        result = sync.init_sync(
            config,
            args.remote,
            write=args.write,
            allow_public_host=args.allow_public_host,
            key_store=getattr(args, "key_store", None),
            hold_secrets=hold_secrets,
        )
        return _sync_result_output(result, json_output=getattr(args, "json", False))
    if action == "pair":
        result = sync.pair(
            config,
            args.host,
            replace=args.replace,
            remote_vault=args.remote_vault,
            remote_bindery=getattr(args, "remote_bindery", None),
            remote_key_store=getattr(args, "remote_key_store", None),
            key_store=getattr(args, "key_store", None),
            peer_remote=getattr(args, "peer_remote", None),
            hold_secrets=hold_secrets,
        )
        return _sync_result_output(result, json_output=getattr(args, "json", False))
    if action == "accept-key":
        result = sync.accept_key(
            config,
            args.sync_id,
            sys.stdin.buffer.read(),
            replace=args.replace,
            key_store=getattr(args, "key_store", None),
            hold_secrets=hold_secrets,
        )
        return _sync_result_output(result, json_output=getattr(args, "json", False))
    if action == "key-export":
        try:
            print(sync.key_export(config))
            return 0
        except Exception as exc:
            print(f"! {exc}", file=sys.stderr)
            return 1
    if action == "install":
        json_output = getattr(args, "json", False)
        result = sync.install_scheduler(
            config, args.interval, write=args.write, emit=not json_output,
            hold_secrets=hold_secrets, mode=getattr(args, "mode", "timer"),
        )
        return _sync_result_output(result, json_output=json_output)
    if action == "uninstall":
        json_output = getattr(args, "json", False)
        result = sync.uninstall_scheduler(config, write=args.write, emit=not json_output)
        return _sync_result_output(result, json_output=json_output)
    if action == "rekey":
        result = sync.rekey(
            config,
            write=args.write,
            purge_remote=args.purge_remote,
            key_store=getattr(args, "key_store", None),
            hold_secrets=hold_secrets,
        )
        return _sync_result_output(result, json_output=getattr(args, "json", False))
    if getattr(args, "now", False):
        return _sync_now(config, args, hold_secrets=hold_secrets)
    result = sync.run_sync(
        config,
        allow_public_host=getattr(args, "allow_public_host", False),
        key_store=getattr(args, "key_store", None),
        include_paths=getattr(args, "json", False),
        hold_secrets=hold_secrets,
        # The daemon runs each sync as this command; give it the patience
        # it had when it synced in-process, behind a hook's `sync --now`.
        lock_timeout=30.0 if os.environ.get("BINDERY_DAEMON_CHILD") == "1" else 10.0,
    )
    return _sync_result_output(result, json_output=getattr(args, "json", False))


def _sync_now(config: Config, args: argparse.Namespace, *, hold_secrets: bool) -> int:
    """`sync --now` (§5): ask the daemon and return at once, or sync here.

    ``--quiet`` is for agent Stop hooks. It prints nothing and always exits 0:
    a hook that fails can stop the agent from finishing its turn, and a sync
    problem is reported by `sync status` and the daemon, not by the agent.
    """
    from . import daemon, sync

    json_output = getattr(args, "json", False)
    quiet = getattr(args, "quiet", False)
    timeout = max(1.0, float(getattr(args, "timeout", None) or 120.0))
    if daemon.is_running(config):
        request_id = daemon.request_sync(config)
        if not getattr(args, "wait", False):
            if json_output and not quiet:
                print(json.dumps({"exit_code": 0, "requested": True, "request_id": request_id,
                                  "status": sync.sync_status(config)}, ensure_ascii=False))
            elif not quiet:
                print("sync requested from the running daemon", file=sys.stderr)
            return 0
        code = daemon.wait_for_request(config, request_id, timeout)
        if code is None:
            if not quiet:
                message = f"the daemon did not finish the sync within {int(timeout)}s"
                payload = {"ok": False, "error": "timeout", "message": message, "exit_code": 1,
                           "status": sync.sync_status(config, include_paths=json_output)}
                print(json.dumps(payload, ensure_ascii=False) if json_output else message,
                      file=sys.stdout if json_output else sys.stderr)
            return 0 if quiet else 1
        if json_output and not quiet:
            print(json.dumps({"exit_code": code, "requested": True, "request_id": request_id,
                              "status": sync.sync_status(config, include_paths=True)}, ensure_ascii=False))
        return 0 if quiet else code
    result = sync.run_sync(
        config,
        allow_public_host=getattr(args, "allow_public_host", False),
        key_store=getattr(args, "key_store", None),
        include_paths=json_output,
        hold_secrets=hold_secrets,
        lock_timeout=30.0,
    )
    if quiet:
        return 0
    return _sync_result_output(result, json_output=json_output)


def cmd_hook(args: argparse.Namespace) -> int:
    """Agent Stop hook: `sync --now --quiet` for the named client.

    A separate command because hooks append their own arguments - Codex's
    ``notify`` passes the turn's JSON as the last argument, which `sync`
    would reject. Everything after the client name is ignored, stdin is not
    read, and the exit status is always 0 so a hook can never keep an agent
    from finishing its turn.
    """
    try:
        if args.client:
            os.environ["BINDERY_CLIENT"] = args.client
        config = _config_from(args)
        hook_args = argparse.Namespace(json=False, quiet=True, wait=False, timeout=None,
                                       allow_public_host=False, key_store=None)
        _sync_now(config, hook_args, hold_secrets=False)
    except Exception as exc:  # pragma: no cover - a hook must never fail the agent
        print(f"bindery hook: {exc.__class__.__name__}", file=sys.stderr)
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    from . import daemon

    config = _config_from(args)
    return daemon.main(
        config,
        json_output=getattr(args, "json", False),
        exit_on_stdin_eof=getattr(args, "exit_on_stdin_eof", False),
        hold_secrets=getattr(args, "hold_secrets", False),
        watcher=getattr(args, "watcher", "auto"),
    )


def cmd_review(args: argparse.Namespace) -> int:
    """Human-facing view of the growth loop."""
    from .growth import find_duplicates, hot_paths, knowledge_gaps, promotion_candidates, stale_notes

    config = _config_from(args)
    store = Store(config.db_path)
    reindex(config, store)

    gaps = knowledge_gaps(store, min_count=args.min_count)
    hot = hot_paths(store)
    duplicates = find_duplicates(store)
    stale = stale_notes(store)
    promote = promotion_candidates(store)

    if args.json:
        print(json.dumps({
            "knowledge_gaps": [{"query": g.query, "asked": g.count} for g in gaps],
            "load_bearing_notes": [{"path": p, "retrievals": u, "weight": round(w, 3)} for p, u, w in hot],
            "near_duplicates": [{"a": d.left, "b": d.right, "similarity": d.similarity} for d in duplicates],
            "stale_notes": [{"path": p, "age_days": a} for p, a in stale],
            "promotion_candidates": [{"tag": c.tag, "journal_entries": c.entries} for c in promote],
        }, ensure_ascii=False, indent=2))
        store.close()
        return 0

    def section(title, rows, render, total=None):
        shown = len(rows)
        count = total if total is not None else shown
        suffix = f" - showing {shown} of {count}" if count > shown else ""
        print(f"\n{title}{suffix}")
        if not rows:
            print("  (none)")
            return
        for row in rows:
            print("  " + render(row))

    print("bindery review")
    section("knowledge gaps (asked, never answered)", gaps,
            lambda g: f"{g.count}x  {g.query}")
    section("load-bearing notes", hot,
            lambda r: f"{r[1]:>4} reads  weight {r[2]:.2f}  {r[0]}")
    section("shown but never read", store.shown_but_unread(),
            lambda r: f"{r[1]:>4} times shown  {r[0]}")
    section("near-duplicates", duplicates[:10],
            lambda d: f"{d.similarity:.2f}  {d.left}  <->  {d.right}",
            total=len(duplicates))
    section("stale notes (never retrieved)", stale,
            lambda r: f"{r[1]:>7.0f}d  {r[0]}")
    section("promotion candidates (recurring journal topics)", promote,
            lambda c: f"{c.entries}x  #{c.tag}")
    store.close()
    return 0


#: The instruction block that closes the growth loop.
#:
#: An MCP server cannot make an agent record anything - it can only answer
#: calls. These sentences are therefore the entire mechanism by which learning
#: gets written down, which is why they ship as a first-class artifact rather
#: than as an example buried in the README. The same text works verbatim in
#: CLAUDE.md and AGENTS.md; neither agent is the primary one.
AGENT_INSTRUCTIONS = """\
## Shared memory (Bindery)

You share a persistent memory with the other coding agents on this machine.
It is not scratch space - what you write, the next session reads.

- **Before starting work**, call `memory_search` for prior decisions on the
  topic. Do this even when you think you know the answer; a past decision
  overrides a fresh guess.
- Searches are **scoped to the current project** by default, plus notes marked
  as applying everywhere. If the answer might not be project-specific - a
  language idiom, a tool's behaviour, a workflow preference - repeat the search
  with `scope="all"`. The result will tell you when matches exist elsewhere.
  Treat a decision from another repository as context, never as this project's
  decision.
- **When you learn something the next session would otherwise rediscover**,
  call `memory_learn` immediately - do not wait until the end. Record it when
  any of these is true:
  - you made a design decision, or rejected an alternative, and why
  - you found a constraint that is not obvious from the code
  - a fix worked and the reason was not self-evident
  Always pass `tags`. Tags are what let a recurring topic graduate into a
  durable note of its own.
- **Record what failed, not only what worked.** A dead end is worth more than
  a success, because nothing in the repository records it and the next session
  will otherwise spend the same hours on it. Write down what was attempted,
  the error or behaviour you actually observed, the root cause if you found
  one, and what you did instead.
- **When a decision changes, update the note that stated it** - do not add a
  second note saying the opposite. Search first, edit the existing durable
  note with `memory_write`, and let the journal keep the history. Two live
  notes disagreeing is how a memory starts giving wrong answers confidently.
- **Never record credentials, tokens, keys, or personal data**, even in
  passing, and even inside a quoted command or error message.
- **Do not** record routine progress, restatements of the code, or anything
  you could recover by reading the repository. Noise costs the same tokens as
  signal and crowds it out.
- Use `memory_write` for durable reference notes, `memory_learn` for the
  running record of what a session figured out.
- Both record the current project automatically. Pass `project=""` when what
  you learned is true regardless of which codebase you are in.
- Finished sessions are captured automatically, so nothing is lost if you
  forget - but a captured transcript is a record of what happened, not a
  conclusion. Results marked as coming from a session are weaker evidence than
  a note somebody wrote, and should be confirmed before being acted on.
"""


def _server_command() -> tuple[str, list[str]]:
    """How an agent should start *this* installation of the server.

    Asking PATH for ``bindery`` is not the same question. PATH can resolve to a
    different copy than the one now running - an activated project virtualenv,
    or one left behind by an earlier install elsewhere - and the agents would
    then be pointed at a server the user did not just install, or at a path
    that disappears when that virtualenv does. The console script sitting
    beside the running interpreter is unambiguous, so prefer it, and fall back
    to ``python -m`` for installs that have no script at all.
    """
    beside = Path(sys.executable).parent / "bindery"
    if not beside.exists():
        beside = beside.with_suffix(".exe")
    found = shutil.which("bindery")
    if beside.exists():
        # Same file reached two ways: prefer the PATH name, which is the
        # stable one users and uv keep pointing at across upgrades.
        if found and Path(found).resolve() == beside.resolve():
            return found, []
        return str(beside), []
    if found:
        return found, []
    return sys.executable, ["-m", "bindery"]


def _client_targets(config: Config, scope: str = "user", pinned_project: str | None = None,
                   *, extended: bool = False) -> dict[str, dict]:
    """Config payloads for supported clients, keyed by client id.

    Driven by ``clients_registry``. Without ``extended`` only the five core
    clients (and Codex account homes) are returned: vault discovery reads
    every target's file, and it should trust only files whose format Bindery
    has always written. ``install`` and ``setup`` pass ``extended=True``.

    Scope matters and clients express it differently. Codex keeps MCP servers
    in one global ``config.toml``; Claude Code and Antigravity have both
    project and user scopes. User scope is the default so the memory works
    across projects, and project scope is opt-in where the client supports it.
    """
    from . import clients_registry

    command, extra = _server_command()
    args = [*extra, "--vault", str(config.vault)]
    # The project is decided per session, from the directory the agent starts
    # in. Writing the name detected where `install` happened to run would pin
    # every future session to that one project, so it is written only when
    # the user named it on the command line.
    if pinned_project is not None:
        args.extend(("--project", pinned_project))
    base = {
        "command": command, "launch_args": args, "vault": str(config.vault),
        "lock_dir": config.state_dir,
    }
    boundaries = {"include": config.include, "exclude": config.exclude}
    targets: dict[str, dict] = {}
    for client in clients_registry.REGISTRY:
        if not (client.core or extended):
            continue
        fmt = client.format
        target_scope = "user"
        if fmt == "manual":
            path = None
        elif scope == "project" and client.project_path:
            path, target_scope = clients_registry.project_file(client, Path.cwd()), "project"
        else:
            path = clients_registry.user_path(client)
        if path is None:
            fmt = "manual"
        targets[client.id] = _with_index_boundaries({
            **base, "client_id": client.id, "label": client.label, "path": path, "scope": target_scope,
            "format": fmt, "group": client.group, "verified": client.verified, "note": client.note,
        }, boundaries)
    for home in _codex_account_homes():
        # codex-multi gives each account its own CODEX_HOME, and a server
        # registered in ~/.codex is invisible from all of them. Skipping these
        # is how background Codex runs end up with no shared memory at all -
        # which is the one thing this project exists to provide.
        targets[f"codex:{home.name}"] = _with_index_boundaries({
            **base, "client_id": "codex", "label": f"Codex account '{home.name}'",
            "path": home / "config.toml", "scope": "user", "format": "toml", "group": "major",
            "verified": True, "note": "",
        }, boundaries)
    return targets


def _with_index_boundaries(spec: dict, boundaries: dict[str, list[str]]) -> dict:
    args = list(spec["launch_args"])
    env = {"BINDERY_VAULT": spec["vault"]}
    if spec.get("client_id"):
        # Lets the server tell which client launched it, for permissions,
        # lease holders, and logs (§8, §12.2).
        env["BINDERY_CLIENT"] = spec["client_id"]
    # Some clients only apply one of the two forms when starting the server.
    for name, prefixes in boundaries.items():
        for prefix in prefixes:
            args.extend((f"--{name}", prefix))
        if prefixes:
            env[f"BINDERY_{name.upper()}"] = ",".join(prefixes)
    return {**spec, "args": [*args, "serve"], "env": env, "boundaries": boundaries}


def _inherit_index_boundaries(spec: dict, entry: object, inherit: set[str]) -> dict:
    if not inherit or not isinstance(entry, dict):
        return spec
    before_serve: dict[str, list[str]] = {}
    options: dict[str, list[str]] = {}
    args = entry.get("args")
    if isinstance(args, list) and all(isinstance(arg, str) for arg in args):
        remaining = iter(args)
        for arg in remaining:
            flag, equals, value = arg.partition("=")
            if flag == "serve":
                before_serve, options = options, {}
            elif flag in {"--include", "--exclude", "--vault", "--project", "--state-dir", "-m"}:
                value = value if equals else next(remaining, None)
                if flag in {"--include", "--exclude"} and value is not None:
                    options.setdefault(flag[2:], []).append(value)
    # The CLI prefers args over env, and options after `serve` override the
    # same options before it. Carry forward the effective settings.
    options = before_serve | options
    env = entry.get("env")
    boundaries = dict(spec["boundaries"])
    for name in inherit:
        value = env.get(f"BINDERY_{name.upper()}") if isinstance(env, dict) else None
        if name in options:
            boundaries[name] = _clean_prefixes(options[name])
        elif isinstance(value, str):
            boundaries[name] = _clean_prefixes(value.split(","))
    return _with_index_boundaries(spec, boundaries)


def _codex_account_homes() -> list[Path]:
    """Extra CODEX_HOME directories, as created by codex-multi.

    Each is a separate Codex account with its own config, so each needs its
    own registration. Sorted so that output is stable.
    """
    root = Path.home() / ".codex-homes"
    if not root.is_dir():
        return []
    return sorted(child for child in root.iterdir() if child.is_dir())


_CORE_IDS = {"claude", "antigravity", "codex", "vscode", "cursor"}


def _detect_clients(*, extended: bool = False) -> set[str]:
    """Which agents look installed. Absence is a hint, never a blocker."""
    from . import clients_registry

    found: set[str] = set()
    for client in clients_registry.REGISTRY:
        if not (client.core or extended):
            continue
        if any(shutil.which(name) for name in client.executables):
            found.add(client.id)
            continue
        for marker in client.markers:
            if marker == "@parent":
                path = clients_registry.user_path(client)
                present = path is not None and path.parent.is_dir()
            else:
                present = clients_registry.expand(marker).exists()
            if present:
                found.add(client.id)
                break
    for home in _codex_account_homes():
        found.add(f"codex:{home.name}")
    return found


def _entry_for(spec: dict) -> dict:
    """The server entry itself, in whichever shape this client expects."""
    entry = {
        "command": spec["command"],
        "args": spec["args"],
        "env": spec["env"],
    }
    fmt = spec["format"]
    if fmt == "servers":
        # VS Code requires the transport to be named explicitly.
        return {"type": "stdio", **entry}
    if fmt == "copilot":
        return {"type": "local", **entry, "tools": ["*"]}
    if fmt == "opencode":
        return {"type": "local", "command": [spec["command"], *spec["args"]],
                "environment": spec["env"], "enabled": True}
    if fmt == "jan":
        # Jan writes "active": false for servers it has not been told to start.
        return {**entry, "active": True}
    if fmt == "5ire":
        # 5ire identifies servers by "key" and only starts active ones.
        return {"key": "bindery", **entry, "isActive": True}
    if fmt == "grok-community":
        return {"id": "bindery", "label": "Bindery", "enabled": True, "transport": "stdio", **entry}
    return entry


def _render_json(spec: dict) -> str:
    if spec["format"] == "manual":
        # The shape most clients accept (docs/agent-mcp-registry.md).
        generic = {"mcpServers": {"bindery": {"command": spec["command"], "args": spec["args"], "env": spec["env"]}}}
        note = f"\n# {spec['note']}" if spec.get("note") else ""
        unverified = "" if spec.get("verified", True) else "\n# Registration details for this client are unverified."
        return json.dumps(generic, ensure_ascii=False, indent=2) + note + unverified
    if spec["format"] == "grok-community":
        return json.dumps({"mcp": {"servers": [_entry_for(spec)]}}, ensure_ascii=False, indent=2)
    return json.dumps({_container(spec): {"bindery": _entry_for(spec)}}, ensure_ascii=False, indent=2)


def _render_claude(spec: dict) -> str:
    return _render_json(spec)


def _render_codex(spec: dict) -> str:
    def toml_string(value: str) -> str:
        # TOML basic strings use the same escapes as JSON for the characters
        # that can occur in paths and command arguments.
        return json.dumps(str(value), ensure_ascii=False)

    arg_list = ", ".join(toml_string(a) for a in spec["args"])
    lines = [
        "[mcp_servers.bindery]",
        f"command = {toml_string(spec['command'])}",
        f"args = [{arg_list}]",
        "",
        "[mcp_servers.bindery.env]",
    ]
    lines += [f"{key} = {toml_string(value)}" for key, value in spec["env"].items()]
    return "\n".join(lines)


def _write_json(spec: dict, inherit: set[str]) -> tuple[str, dict]:
    """Merge into a JSON config, preserving everything else.

    ``~/.claude.json`` is not a config file the user wrote - it is live
    application state, tens of kilobytes of it. So this reads, adds one key
    under the client's server map, and writes the whole document back
    unchanged otherwise, after taking a backup. The same care applies to
    VS Code's and Cursor's files, which hold other people's servers.

    Files with comments or trailing commas (Zed's settings.json, Kilo Code's
    kilo.jsonc) cannot take that round trip without losing the comments, so
    they are edited in place instead: only the ``bindery`` entry - or the
    insertion that creates it - changes, and the result is checked before it
    is written (see :mod:`bindery.jsonc`). Strict JSON keeps the round trip
    it has always had.
    """
    path: Path = spec["path"]
    replaced = False
    applied = spec

    def transform(raw: str) -> str:
        nonlocal replaced, applied
        existing: object = {}
        strict = True
        if raw.strip():
            try:
                existing = json.loads(raw)
            except ValueError:
                strict = False
                try:
                    existing = jsonc.loads(raw, empty={})
                except ValueError as exc:
                    raise ConfigWriteError(
                        f"{path} is not valid JSON (or JSON with comments) - left untouched."
                    ) from exc
            if not isinstance(existing, dict):
                raise ConfigWriteError(f"{path} is not a JSON object - left untouched.")
        fmt = spec["format"]
        try:
            current = _find_json_entry(fmt, existing)
        except ValueError as exc:
            raise ConfigWriteError(f"{path} has {exc} - left untouched.") from exc
        replaced = current is not None
        applied = _inherit_index_boundaries(spec, _normalize_entry(fmt, current), inherit)
        entry = _entry_for(applied)
        try:
            if fmt == "grok-community":
                return _put_grok_entry(raw, existing, strict, entry)
            container = _container(spec)
            if strict:
                existing.setdefault(container, {})["bindery"] = entry
                return json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
            return jsonc.set_member(raw, [container, "bindery"], entry)
        except ValueError as exc:
            raise ConfigWriteError(f"{path} could not be edited safely ({exc}) - left untouched.") from exc

    atomic_config_update(
        path,
        transform,
        lock_dir=spec["lock_dir"],
    )
    verb = "updated" if replaced else "wrote"
    return f"{verb} {path} ({spec['scope']} scope)", applied


def _put_grok_entry(raw: str, existing: dict, strict: bool, entry: dict) -> str:
    """Replace the list item whose id is ``bindery``, or append one; keep every other server."""
    mcp = existing.setdefault("mcp", {})
    if not isinstance(mcp, dict):
        raise ValueError("'mcp' is not an object")
    servers = list(mcp.get("servers", []))
    position = next((index for index, item in enumerate(servers)
                     if isinstance(item, dict) and item.get("id") == "bindery"), None)
    if strict:
        if position is None:
            servers.append(entry)
        else:
            servers[position] = entry
        mcp["servers"] = servers
        return json.dumps(existing, ensure_ascii=False, indent=2) + "\n"
    if position is None:
        return jsonc.append_item(raw, _GROK_PATH, entry)
    # Replacing one item of a commented list rewrites that list (comments
    # inside it are lost); everything outside it is kept byte for byte.
    servers[position] = entry
    return jsonc.set_member(raw, _GROK_PATH, servers)


def _write_claude(spec: dict) -> str:
    return _write_json(spec, set())[0]


def _write_target(spec: dict, inherit: set[str]) -> tuple[str, dict]:
    """Apply one client's configuration, in whatever format it uses."""
    if spec["format"] == "manual":
        raise ConfigWriteError(
            f"{spec['label']} cannot be registered automatically"
            + (f": {spec['note']}" if spec.get("note") else "") + " - add the JSON above by hand."
        )
    if spec["format"] == "toml":
        return _write_codex(spec, inherit)
    if spec["format"] == "vibe-toml":
        return _write_vibe(spec, inherit)
    return _write_json(spec, inherit)


def _render_target(spec: dict) -> str:
    if spec["format"] == "toml":
        return _render_codex(spec)
    if spec["format"] == "vibe-toml":
        return _render_vibe(spec)
    return _render_json(spec)


#: A TOML table header, either ``[table]`` or ``[[array.of.tables]]``.
_TOML_HEADER = re.compile(r"^\s*\[\[?([^\[\]]*)\]\]?\s*$")


def _owns_codex_table(header: str) -> bool:
    """Is this table one that `install` wrote, and may therefore rewrite?

    Only ``mcp_servers.bindery`` and its subtables. Quotes are stripped because
    TOML lets a key be written bare or quoted and both name the same table.
    """
    name = "".join(header.split()).replace('"', "").replace("'", "")
    return name == "mcp_servers.bindery" or name.startswith("mcp_servers.bindery.")


def _drop_codex_block(current: str) -> tuple[str, bool]:
    """Remove our own tables from a Codex config, leaving every other one.

    Splitting on table headers rather than parsing and re-emitting TOML is
    deliberate: this file belongs to the user, and a round trip through a
    parser would silently reformat their comments and quoting.
    """
    kept: list[str] = []
    dropping = False
    found = False
    for line in current.splitlines(keepends=True):
        header = _TOML_HEADER.match(line)
        if header:
            dropping = _owns_codex_table(header.group(1))
            found = found or dropping
        if not dropping:
            kept.append(line)
    return "".join(kept), found


def _write_codex(spec: dict, inherit: set[str]) -> tuple[str, dict]:
    """Write the server block, replacing an earlier one rather than duplicating it.

    Leaving an existing block untouched was the safer-looking choice and the
    wrong one: `bindery` moves when it is reinstalled elsewhere, and a stale
    ``command`` path means Codex silently loses the memory while the config
    still looks configured. The block is ours, keyed by our own name, so we
    replace it; anything else in the file is copied through untouched.
    """
    path: Path = spec["path"]
    replaced = False
    applied = spec

    def transform(current: str) -> str:
        nonlocal replaced, applied
        remainder, replaced = _drop_codex_block(current)
        if inherit and replaced:
            try:
                servers = tomllib.loads(current).get("mcp_servers", {})
            except ValueError as exc:
                raise ConfigWriteError(f"{path} is not valid TOML - left untouched.") from exc
            applied = _inherit_index_boundaries(spec, servers.get("bindery"), inherit)
        else:
            applied = spec
        remainder = remainder.rstrip("\n")
        separator = "\n\n" if remainder else ""
        return remainder + separator + _render_codex(applied) + "\n"

    atomic_config_update(path, transform, lock_dir=spec["lock_dir"])
    return (f"updated {path}" if replaced else f"wrote {path}"), applied


def _toml_string(value: str) -> str:
    # TOML basic strings use the same escapes as JSON for the characters
    # that can occur in paths and command arguments.
    return json.dumps(str(value), ensure_ascii=False)


def _render_vibe(spec: dict) -> str:
    arg_list = ", ".join(_toml_string(a) for a in spec["args"])
    lines = [
        "[[mcp_servers]]",
        'name = "bindery"',
        'transport = "stdio"',
        f"command = {_toml_string(spec['command'])}",
        f"args = [{arg_list}]",
        "",
        "[mcp_servers.env]",
    ]
    lines += [f"{key} = {_toml_string(value)}" for key, value in spec["env"].items()]
    return "\n".join(lines)


def _toml_table_name(header: str) -> str:
    return "".join(header.split()).replace('"', "").replace("'", "")


def _drop_vibe_block(current: str) -> tuple[str, bool]:
    """Remove the ``[[mcp_servers]]`` element named bindery, with its subtables.

    In TOML a table such as ``[mcp_servers.env]`` belongs to the most recent
    ``[[mcp_servers]]`` element, so an element runs from its header to the
    next header that is neither a subtable of ``mcp_servers`` nor part of it.
    Each element is parsed on its own to read its name; other servers, and
    everything else in the file, are copied through as text.
    """
    preamble: list[str] = []
    blocks: list[tuple[bool, list[str]]] = []  # (is an mcp_servers element, lines)
    current_block: list[str] | None = None
    in_element = False
    for line in current.splitlines(keepends=True):
        header = _TOML_HEADER.match(line)
        if header:
            name = _toml_table_name(header.group(1))
            starts_element = line.lstrip().startswith("[[") and name == "mcp_servers"
            continues_element = in_element and name.startswith("mcp_servers.")
            if starts_element or not continues_element:
                in_element = starts_element
                current_block = []
                blocks.append((starts_element, current_block))
        (preamble if current_block is None else current_block).append(line)
    found = False
    kept = list(preamble)
    for is_element, lines in blocks:
        if is_element:
            try:
                element = tomllib.loads("".join(lines)).get("mcp_servers", [{}])[0]
            except ValueError:
                element = {}
            if element.get("name") == "bindery":
                found = True
                continue
        kept.extend(lines)
    return "".join(kept), found


def _write_vibe(spec: dict, inherit: set[str]) -> tuple[str, dict]:
    """Replace Bindery's element of ``[[mcp_servers]]`` in Mistral Vibe's config.toml.

    Same approach as :func:`_write_codex`: text is split on table headers so
    the user's comments and quoting survive, and only our own element - found
    by ``name = "bindery"`` - is replaced. The input and the result must both
    parse, and the result must hold exactly one bindery server, or the file
    is left untouched.
    """
    path: Path = spec["path"]
    replaced = False
    applied = spec

    def transform(current: str) -> str:
        nonlocal replaced, applied
        try:
            before = tomllib.loads(current)
            existing = _find_vibe_entry(before)
        except ValueError as exc:
            raise ConfigWriteError(f"{path} is not a Vibe config Bindery can edit ({exc}) - left untouched.") from exc
        remainder, replaced = _drop_vibe_block(current)
        if existing is not None and not replaced:
            raise ConfigWriteError(f"{path} defines bindery in a form Bindery cannot edit safely - left untouched.")
        applied = _inherit_index_boundaries(spec, existing, inherit) if replaced else spec
        remainder = remainder.rstrip("\n")
        separator = "\n\n" if remainder else ""
        updated = remainder + separator + _render_vibe(applied) + "\n"
        try:
            after = tomllib.loads(updated)
            servers = after.get("mcp_servers", [])
            named = [item for item in servers if isinstance(item, dict) and item.get("name") == "bindery"]
            others_before = [item for item in before.get("mcp_servers", []) if item is not existing]
            others_after = [item for item in servers if item.get("name") != "bindery"]
        except (ValueError, AttributeError, TypeError) as exc:
            raise ConfigWriteError(f"{path} could not be edited safely ({exc}) - left untouched.") from exc
        rest_before = {key: value for key, value in before.items() if key != "mcp_servers"}
        rest_after = {key: value for key, value in after.items() if key != "mcp_servers"}
        if len(named) != 1 or others_before != others_after or rest_before != rest_after:
            raise ConfigWriteError(f"{path} could not be edited safely - left untouched.")
        return updated

    atomic_config_update(path, transform, lock_dir=spec["lock_dir"])
    return (f"updated {path}" if replaced else f"wrote {path}"), applied


#: Where each agent reads standing instructions from.
#:
#: Project scope covers one repository; user scope covers every session on the
#: machine. A memory shared across projects wants user scope - installing per
#: project means repeating the step in every checkout and forgetting it in most
#: of them, and an agent that was never told to record anything records nothing.
PROMPT_TARGETS = {
    "project": [Path("AGENTS.md"), Path("CLAUDE.md")],
    "user": [
        Path(".codex") / "AGENTS.md",
        Path(".claude") / "CLAUDE.md",
        Path(".gemini") / "GEMINI.md",
    ],
}


#: Markers around the block Bindery owns, so that improving the instructions
#: reaches installs that already have an older version. Without them the only
#: safe move was to leave an existing block alone - which meant every
#: improvement to the one mechanism that makes anything get recorded applied
#: to new users only.
BLOCK_BEGIN = "<!-- bindery:begin - managed by `bindery prompt`, edits will be replaced -->"
BLOCK_END = "<!-- bindery:end -->"

#: The heading of blocks written before the markers existed.
LEGACY_HEADING = "## Shared memory (Bindery)"


def _managed_block() -> str:
    return f"{BLOCK_BEGIN}\n{AGENT_INSTRUCTIONS.strip()}\n{BLOCK_END}\n"


def _apply_instructions(current: str) -> tuple[str, str]:
    """Insert or refresh the block, leaving everything around it alone.

    Returns the new text and what happened, so the caller can say so.
    """
    block = _managed_block()
    if BLOCK_BEGIN in current and BLOCK_END in current:
        start = current.index(BLOCK_BEGIN)
        end = current.index(BLOCK_END) + len(BLOCK_END)
        tail = current[end:].lstrip("\n")
        rebuilt = current[:start] + block + ("\n" + tail if tail else "")
        return rebuilt, "unchanged" if rebuilt == current else "updated"

    if LEGACY_HEADING in current:
        # Written before the markers. The block runs to the next heading of
        # the same level, or to the end of the file - it contains none of its
        # own, so this cannot swallow anything that was not ours.
        start = current.index(LEGACY_HEADING)
        rest = current[start + len(LEGACY_HEADING):]
        offset = rest.find("\n## ")
        end = len(current) if offset == -1 else start + len(LEGACY_HEADING) + offset + 1
        tail = current[end:].lstrip("\n")
        rebuilt = current[:start] + block + ("\n" + tail if tail else "")
        return rebuilt, "updated"

    prefix = "" if not current else ("\n" if current.endswith("\n") else "\n\n")
    return current + prefix + block, "added"


def cmd_prompt(args: argparse.Namespace) -> int:
    """Emit the agent instructions that make the memory actually accumulate."""
    if not args.write:
        print(AGENT_INSTRUCTIONS)
        return 0

    scope = "user" if args.user else "project"
    root = Path.home() if args.user else Path.cwd()
    lock_dir = Config.resolve().state_dir
    written: list[str] = []
    failed = False
    for relative in PROMPT_TARGETS[scope]:
        target = root / relative
        if not target.parent.exists():
            if (
                scope == "user"
                and relative == Path(".gemini") / "GEMINI.md"
                and "antigravity" in _detect_clients()
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
            else:
                print(f"- {target}: parent directory missing - skipped.")
                continue
        action = "unchanged"

        def transform(current: str) -> str:
            nonlocal action
            updated, action = _apply_instructions(current)
            return updated

        try:
            atomic_config_update(target, transform, lock_dir=lock_dir)
        except (ConcurrentUpdate, ConfigWriteError, OSError, UnicodeError) as exc:
            print(f"- {target}: failed ({exc})", file=sys.stderr)
            failed = True
            continue
        if action == "unchanged":
            print(f"- {target}: already up to date.")
            continue
        written.append(f"{target} ({action})")

    if written:
        print("appended to:")
        for path in written:
            print(f"  {path}")
    else:
        print("nothing written.")
    return 1 if failed else 0


def cmd_project(args: argparse.Namespace) -> int:
    """Inspect and edit which directories count as which project.

    Exists because the alternative - inferring it from the directory name -
    silently splits one project into several depending on where the editor was
    opened, and nothing in the output ever says that is what happened.
    """
    from .workspace import MARKER, load_registry, resolve, save_registry

    config = _config_from(args)
    state_dir = config.state_dir
    action = args.action or "list"

    if action == "which":
        # `which PATH` puts the path in the NAME slot, since the positionals
        # are shared with `add NAME PATH`. Accept it from either.
        given = args.path or args.name
        target = Path(given).expanduser() if given else Path.cwd()
        print(f"{target}")
        print(f"  project: {resolve(target, state_dir=state_dir).describe()}")
        return 0

    if action == "list":
        entries = load_registry(state_dir)
        if not entries:
            print("No registered workspaces. Every directory falls back to git or its own name.")
        for entry in entries:
            print(f"  {entry['name']:<24} {entry['path']}")
        here = resolve(Path.cwd(), state_dir=state_dir)
        print(f"\nhere: {Path.cwd()}\n  project: {here.describe()}")
        return 0

    if action == "add":
        if not args.name:
            print("usage: bindery project add NAME [PATH]", file=sys.stderr)
            return 2
        target = Path(args.path).expanduser() if args.path else Path.cwd()
        target = target.resolve()
        if not target.is_dir():
            print(f"not a directory: {target}", file=sys.stderr)
            return 2
        entries = [e for e in load_registry(state_dir) if Path(e["path"]) != target]
        entries.append({"name": args.name, "path": str(target)})
        save_registry(state_dir, entries)
        print(f"{args.name} -> {target}")
        if args.marker:
            marker = target / MARKER
            atomic_write(marker, args.name + "\n")
            print(f"wrote {marker}")
        return 0

    if action == "remove":
        entries = load_registry(state_dir)
        kept = [
            e for e in entries
            if e["name"] != args.name and Path(e["path"]) != Path(args.name).expanduser()
        ]
        if len(kept) == len(entries):
            print(f"nothing registered as {args.name!r}", file=sys.stderr)
            return 1
        save_registry(state_dir, kept)
        print(f"removed {args.name}")
        return 0

    print(f"unknown action: {action}", file=sys.stderr)
    return 2


def _hook_targets() -> dict[str, tuple[str, str, Path]]:
    """Every file that can carry a Bindery hook: id -> (agent, label, path).

    Keyed like the install targets, so ``install codex:<account> --hooks``
    names one Codex account the same way ``install`` does.
    """
    from . import clients_registry

    targets = {"claude": ("claude", "Claude Code", hooks.claude_settings_path())}
    codex_path = clients_registry.user_path(clients_registry.get("codex"))
    if codex_path is not None:
        targets["codex"] = ("codex", "Codex", codex_path)
    for home in _codex_account_homes():
        targets[f"codex:{home.name}"] = ("codex", f"Codex account '{home.name}'", home / "config.toml")
    return targets


def _register_hooks(config: Config, *, write: bool, only: str | None = None, indent: str = "") -> bool:
    """Register `bindery hook <agent>` with Claude Code and Codex. True on failure.

    A Codex ``notify`` that belongs to someone else is reported and skipped,
    never replaced, and does not count as a failure: Codex runs only one
    notify program, the hook is an optimisation, and the daemon still syncs
    without it. A file that cannot be parsed is a failure and stays untouched.
    """
    command, extra = _server_command()
    targets = _hook_targets()
    detected = _detect_clients() if only is None else set(targets)
    failed = False
    for key, (agent, label, path) in targets.items():
        if (only is not None and key != only) or key not in detected:
            continue
        argv = [command, *extra, "hook", agent]
        what = "Stop hook" if agent == "claude" else "notify"
        status = hooks.PRESENT

        def transform(raw: str, agent: str = agent, argv: list[str] = argv) -> str:
            nonlocal status
            if agent == "claude":
                updated, status = hooks.register_claude(raw, hooks.command_line(argv))
            else:
                updated, status = hooks.register_codex(raw, argv)
            return updated

        try:
            if write:
                atomic_config_update(path, transform, lock_dir=config.state_dir)
            else:
                transform(path.read_text(encoding="utf-8") if path.exists() else "")
        except (hooks.HookError, ConcurrentUpdate, OSError, UnicodeError) as exc:
            print(f"{indent}! {label}: {path}: {exc} - left untouched", file=sys.stderr)
            failed = True
            continue
        if status == hooks.CONFLICT:
            print(f"{indent}! {label}: {path} already has its own notify - left alone.")
            print(f"{indent}  Codex runs one notify program; to sync after each turn, call "
                  f"`bindery hook codex` from yours.")
        elif status == hooks.PRESENT:
            print(f"{indent}{label}: {what} already registered in {path}")
        elif write:
            print(f"{indent}{label}: added {what} to {path}")
        else:
            print(f"{indent}{label}: would add {what} to {path}")
    return failed


def _install_hooks(args: argparse.Namespace) -> int:
    config = _config_from(args)
    targets = _hook_targets()
    if args.client and args.client not in targets:
        print(f"Hooks can be registered for: {', '.join(targets)} (not {args.client!r}).", file=sys.stderr)
        return 2
    mode = "" if args.write else " (dry run - nothing will be written)"
    print(f"# Agent hooks: sync right after each turn{mode}")
    failed = _register_hooks(config, write=args.write, only=args.client)
    if not args.write:
        print("\nRe-run with --write to apply. Existing files are backed up, never replaced.")
    return 1 if failed else 0


def cmd_install(args: argparse.Namespace) -> int:
    """Print - or apply - client configuration.

    With no client named, every supported client is emitted, so no one client
    is treated as the primary one.
    """
    if getattr(args, "hooks", False):
        return _install_hooks(args)
    config = _config_from(args)
    scope = "project" if getattr(args, "local", False) else "user"
    targets = _client_targets(config, scope, pinned_project=getattr(args, "project", None), extended=True)
    if args.client and args.client not in targets:
        print(f"Unknown client {args.client!r}. Known: {', '.join(sorted(targets))}", file=sys.stderr)
        return 2
    chosen = [args.client] if args.client else sorted(targets)
    detected = _detect_clients(extended=True)
    failed = False
    needs_hand = False
    inherit = {name for name in ("include", "exclude") if getattr(args, name, None) is None}

    for index, client in enumerate(chosen):
        spec = targets[client]
        if index:
            print()
        if client not in detected and not args.client:
            # Writing a config for an agent that is not installed leaves
            # litter for something the user may never run. Naming the client
            # explicitly still forces it, for installing ahead of the agent.
            # Only the core clients are listed, so the output stays readable
            # with dozens of registry entries.
            if spec.get("client_id") in _CORE_IDS:
                print(f"# {spec['label']} - not installed on this machine, skipped")
            continue
        if spec["format"] == "manual":
            print(f"# {spec['label']} - cannot be written automatically; add this by hand")
            print()
            print(_render_target(spec))
            needs_hand = needs_hand or (args.write and bool(args.client))
            continue
        print(f"# {spec['label']} - {spec['scope']} scope - {spec['path']}")
        print()
        if args.write:
            try:
                message, applied = _write_target(spec, inherit)
                print(_render_target(applied))
                print(f"\n{message}")
            except (ConfigWriteError, ConcurrentUpdate, OSError, UnicodeError) as exc:
                print(f"! failed to update {spec['path']}: {exc}", file=sys.stderr)
                failed = True
        else:
            print(_render_target(spec))

    print()
    print("# Point every client at the SAME BINDERY_VAULT - that is what shares the memory.")
    print(f"# Vault: {config.vault}")
    print("#")
    print("# This command configures the servers. It does NOT teach the agents to use them -")
    print("# nothing is ever recorded unless the agents are told to record it:")
    print("#   bindery prompt --global --write")
    print("#")
    print("# Or do the whole thing at once:")
    print("#   bindery setup --write")
    return 1 if failed else (2 if needs_hand else 0)


def cmd_setup(args: argparse.Namespace) -> int:
    """Do every setup step in one pass, and prove it worked.

    The measure of this command is that nothing is left for the user to decide
    afterwards: no retrieval mode to pick, no embedding model to fetch, no
    per-agent configuration to repeat, and no way to end up with a working
    install that quietly retrieves worse than the one in the README.

    Defaults to a dry run, because the instructions step edits the agent policy
    files in your home directory - usually long and hand-maintained.
    """
    config = _config_from(args)
    mode = "APPLYING" if args.write else "DRY RUN - nothing will be written"
    print(f"bindery setup ({mode})")
    print(f"  vault:   {config.vault}")
    print(f"  project: {resolve_project(state_dir=config.state_dir).describe()}")

    steps = 6
    print(f"\n[1/{steps}] semantic search")
    if not config.semantic:
        print("  turned off (BINDERY_SEMANTIC=0 or --no-semantic) - keyword search only")
    elif args.write:
        _prepare_semantic(config)
    else:
        print("  would download the embedding model on first use (~220MB, once)")

    print(f"\n[2/{steps}] index")
    store = None
    if args.write:
        store = Store(config.db_path)
        report = reindex(config, store)
        print(f"  {report.scanned} note(s) scanned, {report.added} added, {report.updated} updated")
        embedded = _embed_missing(config, store)
        if embedded:
            print(f"  {embedded} passage(s) embedded")
        if store.ann_enabled:
            store.rebuild_vector_index()
    else:
        print(f"  would index {config.vault}")

    print(f"\n[3/{steps}] session capture")
    if args.write:
        seen = set_baseline(config)
        print(f"  {seen} existing session(s) marked as history and left alone")
        print("  new sessions will be captured as they finish")
    else:
        print("  would record existing sessions as a baseline and capture only new ones")

    print(f"\n[4/{steps}] MCP server configuration")
    targets = _client_targets(config, "project" if args.local else "user",
                              pinned_project=getattr(args, "project", None), extended=True)
    detected = _detect_clients(extended=True)
    config_failed = False
    for client in sorted(targets):
        spec = targets[client]
        if client not in detected:
            # Creating a config file for an agent that is not installed leaves
            # litter in a home directory for something the user may never use.
            # Naming the client explicitly still forces it.
            if spec.get("client_id") in _CORE_IDS:
                print(f"  {spec['label']}: not installed - skipped")
            continue
        if spec["format"] == "manual":
            print(f"  {spec['label']}: add by hand - see `bindery install {client}`")
            continue
        if args.write:
            try:
                message, _ = _write_target(spec, set())
                print(f"  {spec['label']}: {message}")
                if isinstance(message, str) and message.startswith("!"):
                    config_failed = True
            except (ConfigWriteError, ConcurrentUpdate, OSError, UnicodeError) as exc:
                print(f"  {spec['label']}: failed ({exc})", file=sys.stderr)
                config_failed = True
        else:
            print(f"  {spec['label']}: would write {spec['path']} [{spec['scope']} scope]")

    print(f"\n[5/{steps}] agent hooks (sync right after each turn)")
    hooks_failed = _register_hooks(config, write=args.write, indent="  ")

    print(f"\n[6/{steps}] agent instructions (this is the step that makes anything get recorded)")
    prompt_status = 0
    if args.write:
        prompt_status = cmd_prompt(argparse.Namespace(write=True, user=True))
    else:
        for relative in PROMPT_TARGETS["user"]:
            target = Path.home() / relative
            state = "exists" if target.exists() else "would be created"
            print(f"  would append to {target} ({state})")

    if not args.write:
        print("\nRe-run with --write to apply. Existing files are backed up, never replaced.")
        return 0

    ok = _health_check(config, store)
    if store is not None:
        store.close()
    print("\nRestart your agents so they pick up the new configuration.")
    return 0 if ok and not config_failed and not hooks_failed and prompt_status == 0 else 1


def _prepare_semantic(config: Config) -> None:
    """Fetch the embedding model now rather than during the first search.

    Downloading it lazily would mean the first question an agent asks takes a
    couple of minutes, with no indication of why.
    """
    from .embed import load_backend

    print("  fetching the embedding model if it is not already cached…")
    backend = load_backend(explicit=True)
    if backend is None:
        print("  ! no embedding backend available - keyword search will still work")
        return
    print(f"  {backend.name}: {getattr(backend, 'model_name', 'ready')} ({backend.dim} dims)")


def _health_check(config: Config, store: Store | None) -> bool:
    """Prove the thing works, rather than reporting that it was configured.

    Writing a note and finding it again exercises the whole path - locking,
    atomic write, indexing, embedding, and retrieval - which is the only claim
    worth making at the end of an install.
    """
    print("\nchecking:")
    owned = store is None
    store = store or Store(config.db_path)
    problems: list[str] = []

    # journal/ is always indexed, allowlist or not - it is Bindery's own area.
    probe_rel = "journal/.bindery-healthcheck.md"
    probe = config.vault / probe_rel
    try:
        update_text(
            probe,
            lambda _c: "---\nproject: \n---\n\n# health check\n\n"
                       "bindery-healthcheck-token 疎通確認\n",
            lock_dir=config.state_dir,
        )
        index_path(config, store, probe)
        hits, _ = search(config, store, "bindery-healthcheck-token", learn=False, scope="all")
        print(f"  write and retrieve   {'ok' if hits else 'FAILED'}")
        if not hits:
            problems.append("wrote a note but could not retrieve it")
    except Exception as exc:
        print(f"  write and retrieve   FAILED ({type(exc).__name__})")
        problems.append(str(exc))
    finally:
        probe.unlink(missing_ok=True)
        store.delete_note(probe_rel)
        store.commit()

    from .embed import load_backend

    backend = load_backend() if config.semantic else None
    print(f"  semantic search      {backend.name if backend else 'off (keyword only)'}")
    print(f"  vector index         {'sqlite-vec' if store.ann_enabled else 'exact scan'}")

    stats = store.stats()
    unembedded = stats["chunks"] - stats["vectors"]
    if backend and unembedded > 0:
        print(f"  ! {unembedded} passage(s) not embedded - run: bindery index --embed")

    # The agents launch the server by absolute path, so they work regardless -
    # but a human whose PATH is missing the directory gets "command not found"
    # from every instruction in the README, with nothing explaining why.
    on_path = shutil.which("bindery")
    installed = Path(sys.executable).parent / "bindery"
    if not on_path and installed.exists():
        print(f"  ! `bindery` is not on your PATH. Add: export PATH=\"{installed.parent}:$PATH\"")
        print("    Agents are unaffected - they use the full path.")

    clients = sorted(_detect_clients())
    print(f"  agents configured    {', '.join(clients) if clients else 'none detected'}")
    print(f"  indexed              {stats['notes']} note(s), {stats['chunks']} passage(s)")

    if owned:
        store.close()
    if problems:
        for problem in problems:
            print(f"  ! {problem}")
        print("\nBindery is NOT ready.")
        return False
    print("\nBindery is ready. Memory will now maintain itself.")
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bindery",
        description="One shared memory for Claude Code, Codex, and Antigravity CLI.",
    )
    parser.add_argument("--version", action="version", version=f"bindery {__version__}")
    # Server command lines generated for clients place the resolved boundary
    # before the subcommand. Keep the same options available after the
    # subcommand for the documented CLI form as well.
    _add_common(parser)
    _add_project(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the MCP server on stdio (what agents launch).")
    _add_serve_options(p_serve)
    p_serve.set_defaults(func=cmd_serve)

    p_index = sub.add_parser("index", help="Scan the vault and refresh the index.")
    _add_common(p_index, suppress_defaults=True)
    _add_project(p_index, suppress_defaults=True)
    p_index.add_argument("--force", action="store_true", help="Reindex every note.")
    p_index.add_argument("--embed", action="store_true", help="Also compute missing embeddings.")
    p_index.set_defaults(func=cmd_index)

    p_search = sub.add_parser("search", help="Search from the terminal.")
    _add_common(p_search, suppress_defaults=True)
    _add_project(p_search, suppress_defaults=True)
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int)
    p_search.add_argument("--max-tokens", type=int)
    p_search.add_argument("--json", action="store_true")
    p_search.set_defaults(func=cmd_search)

    for name, help_text in (
        ("notes", "List indexed notes and index totals."),
        ("read", "Read a Markdown note in the vault."),
        ("recent", "List recent journal entries."),
        ("ranking", "Rank notes and queries by usage."),
    ):
        dashboard_parser = sub.add_parser(name, help=help_text)
        _add_common(dashboard_parser, suppress_defaults=True)
        _add_project(dashboard_parser, suppress_defaults=True)
        dashboard_parser.add_argument("--json", action="store_true", help="Emit the Bindery.app JSON contract.")
        if name == "notes":
            notes_sub = dashboard_parser.add_subparsers(dest="notes_action")
            for action, action_help in (("list", "List notes with title, tags, index counts, and leases."),
                                        ("show", "Show one note in full."),
                                        ("write", "Write a note from standard input (UTF-8), under a lease.")):
                notes_parser = notes_sub.add_parser(action, help=action_help)
                _add_common(notes_parser, suppress_defaults=True)
                _add_project(notes_parser, suppress_defaults=True)
                notes_parser.add_argument("--json", action="store_true", help="Emit JSON (§12.5).")
                if action != "list":
                    notes_parser.add_argument("path", help="Vault-relative path, e.g. project/decision.md")
                notes_parser.set_defaults(func=cmd_notes)
            dashboard_parser.set_defaults(func=cmd_notes)
            continue
        if name == "read":
            dashboard_parser.add_argument("path")
        if name in {"recent", "ranking"}:
            dashboard_parser.add_argument("--limit", type=int)
        dashboard_parser.set_defaults(func=cmd_dashboard)

    p_status = sub.add_parser("status", help="Show index health. Exits non-zero on problems.")
    _add_common(p_status, suppress_defaults=True)
    _add_project(p_status, suppress_defaults=True)
    p_status.add_argument("--json", action="store_true", help="Emit the Bindery.app JSON contract.")
    p_status.set_defaults(func=cmd_status)

    p_clients = sub.add_parser("clients", help="Show detected and registered agent clients.")
    _add_common(p_clients, suppress_defaults=True)
    _add_project(p_clients, suppress_defaults=True)
    p_clients.add_argument("--json", action="store_true", help="Emit the Bindery.app JSON contract.")
    clients_sub = p_clients.add_subparsers(dest="clients_action")
    p_clients_list = clients_sub.add_parser("list", help="Every known client, its group, and its permissions.")
    _add_common(p_clients_list, suppress_defaults=True)
    p_clients_list.add_argument("--json", action="store_true")
    p_clients_list.set_defaults(func=cmd_clients)
    p_clients_set = clients_sub.add_parser("set", help="Turn one permission on or off for a client or for 'other'.")
    _add_common(p_clients_set, suppress_defaults=True)
    p_clients_set.add_argument("target", help="A client id, or 'other' for the その他のAI group.")
    p_clients_set.add_argument("permission", help="search, read, write, learn, review, links, reindex, or status.")
    p_clients_set.add_argument("value", metavar="{on,off}")
    p_clients_set.add_argument("--json", action="store_true")
    p_clients_set.set_defaults(func=cmd_clients)
    p_clients.set_defaults(func=cmd_clients)

    p_review = sub.add_parser("review", help="Show how the memory is growing and what needs attention.")
    _add_common(p_review, suppress_defaults=True)
    _add_project(p_review, suppress_defaults=True)
    p_review.add_argument("--min-count", type=int, default=2,
                          help="Minimum repeats before an unanswered query counts as a gap.")
    p_review.add_argument("--json", action="store_true")
    p_review.set_defaults(func=cmd_review)

    p_install = sub.add_parser("install", help="Print (or apply) configuration for every agent.")
    _add_common(p_install, suppress_defaults=True)
    _add_project(p_install, suppress_defaults=True)
    # Not a fixed `choices` list: the Codex account entries are discovered at
    # runtime, so the valid names depend on the machine.
    p_install.add_argument("client", nargs="?",
                           help="Limit output to one client. Default: all of them.")
    p_install.add_argument("--write", action="store_true",
                           help="Apply the configuration instead of printing it. Backs up first.")
    p_install.add_argument("--local", action="store_true",
                           help="Configure clients with project scope where supported "
                                "(Claude Code: ./.mcp.json; Antigravity: "
                                "./.agents/mcp_config.json). Codex remains global.")
    p_install.add_argument("--hooks", action="store_true",
                           help="Register `bindery hook` with Claude Code (Stop hook) and Codex "
                                "(notify) instead of the MCP servers. Never replaces another notify.")
    p_install.set_defaults(func=cmd_install)

    p_setup = sub.add_parser("setup", help="Index, configure every agent, and install the instructions.")
    _add_common(p_setup, suppress_defaults=True)
    _add_project(p_setup, suppress_defaults=True)
    p_setup.add_argument("--write", action="store_true",
                         help="Apply the changes. Without this, setup only reports what it would do.")
    p_setup.add_argument("--local", action="store_true",
                         help="Configure clients with project scope where supported "
                              "(Claude Code and Antigravity) instead of globally.")
    p_setup.set_defaults(func=cmd_setup)

    p_project = sub.add_parser(
        "project", help="Show or set which directories belong to which project."
    )
    _add_common(p_project, suppress_defaults=True)
    p_project.add_argument(
        "action", nargs="?", choices=["list", "which", "add", "remove"], default="list",
        help="list (default), which PATH, add NAME [PATH], remove NAME",
    )
    p_project.add_argument("name", nargs="?", help="Project name, for add/remove.")
    p_project.add_argument("path", nargs="?", help="Directory. Defaults to the current one.")
    p_project.add_argument(
        "--marker", action="store_true",
        help=f"Also write a {MARKER_HINT} file, so the name travels with the repository.",
    )
    p_project.set_defaults(func=cmd_project)

    p_prompt = sub.add_parser("prompt", help="Print the agent instructions that make the memory grow.")
    p_prompt.add_argument("--write", action="store_true",
                          help="Append to the agent instruction files instead of printing.")
    p_prompt.add_argument("--user", "--global", dest="user", action="store_true",
                          help="Write to the user-level agent instruction files, including "
                               "~/.gemini/GEMINI.md when ~/.gemini exists.")
    p_prompt.set_defaults(func=cmd_prompt)

    p_sync = sub.add_parser("sync", help="Synchronise a vault through an encrypted Git transport.")
    _add_common(p_sync, suppress_defaults=True)
    _add_project(p_sync, suppress_defaults=True)
    p_sync.add_argument("--json", action="store_true", help="Emit one JSON object and preserve the command exit code.")
    p_sync.add_argument("--allow-public-host", action="store_true", help="Allow an explicitly selected public Git host.")

    def _sync_hold_option(parser, *, default=argparse.SUPPRESS,
                          help_text="Hold local changes that contain suspected secrets."):
        parser.add_argument("--hold-secrets", action="store_true", default=default, help=help_text)

    _sync_hold_option(p_sync, default=False)
    p_sync.add_argument("--key-store", choices=("auto", "keychain", "file"), default=argparse.SUPPRESS,
                         help="Store the sync key in auto-selected Keychain/file storage.")
    sync_sub = p_sync.add_subparsers(dest="sync_action")

    def _sync_common(parser):
        _add_common(parser, suppress_defaults=True)
        _add_project(parser, suppress_defaults=True)
        parser.add_argument("--key-store", choices=("auto", "keychain", "file"), default=argparse.SUPPRESS,
                            help="Store the sync key in auto-selected Keychain/file storage.")

    p_sync.add_argument("--now", action="store_true",
                        help="Sync now: ask the running daemon and return at once, or sync here if none runs.")
    p_sync.add_argument("--wait", action="store_true", help="With --now, wait for the daemon's sync to finish.")
    p_sync.add_argument("--timeout", type=float, default=120.0, help="With --now --wait, seconds to wait.")
    p_sync.add_argument("--quiet", action="store_true",
                        help="With --now, print nothing and always exit 0 (for agent Stop hooks).")
    p_sync.set_defaults(func=cmd_sync, sync_action="run")
    p_sync_status = sync_sub.add_parser("status", help="Show encrypted sync state.")
    _sync_common(p_sync_status)
    p_sync_status.add_argument("--json", action="store_true")
    p_sync_status.set_defaults(func=cmd_sync, sync_action="status")

    p_sync_init = sync_sub.add_parser("init", help="Configure an encrypted remote.")
    _sync_common(p_sync_init)
    _sync_hold_option(p_sync_init, help_text="Hold suspected secrets in the preview or the first sync after --write.")
    p_sync_init.add_argument("--remote", required=True)
    p_sync_init.add_argument("--write", action="store_true")
    p_sync_init.add_argument("--json", action="store_true")
    p_sync_init.add_argument("--allow-public-host", action="store_true")
    p_sync_init.set_defaults(func=cmd_sync, sync_action="init")

    p_sync_pair = sync_sub.add_parser("pair", help="Send the key over SSH without putting it in argv.")
    _sync_common(p_sync_pair)
    _sync_hold_option(p_sync_pair, help_text="Hold suspected secrets in the peer's first sync after pairing.")
    p_sync_pair.add_argument("host")
    p_sync_pair.add_argument("--replace", action="store_true")
    p_sync_pair.add_argument("--remote-vault", help="Absolute Vault path on the peer machine.")
    p_sync_pair.add_argument("--remote-bindery", help="Absolute bindery executable on the peer machine.")
    p_sync_pair.add_argument("--peer-remote",
                             help="The remote URL as the peer machine should spell it (default: this "
                                  "machine's). Use a local path when the peer hosts the bare repository.")
    p_sync_pair.add_argument("--remote-key-store", choices=("auto", "keychain", "file"), default="auto",
                             help="Key storage to request on the peer machine.")
    p_sync_pair.add_argument("--json", action="store_true")
    p_sync_pair.set_defaults(func=cmd_sync, sync_action="pair")

    p_accept = sync_sub.add_parser("accept-key", help="Receive a key on stdin from a trusted peer.")
    _sync_common(p_accept)
    _sync_hold_option(p_accept, help_text="Hold suspected secrets in the first sync after accepting the key.")
    p_accept.add_argument("--sync-id", required=True)
    p_accept.add_argument("--replace", action="store_true")
    p_accept.add_argument("--json", action="store_true")
    p_accept.set_defaults(func=cmd_sync, sync_action="accept-key")

    p_key = sync_sub.add_parser("key", help="Key recovery operations.")
    _sync_common(p_key)
    key_sub = p_key.add_subparsers(dest="key_action", required=True)
    p_export = key_sub.add_parser("export", help="Print a recovery string.")
    _sync_common(p_export)
    p_export.set_defaults(func=cmd_sync, sync_action="key-export")

    p_install_sync = sync_sub.add_parser("install", help="Install the opt-in scheduler.")
    _sync_common(p_install_sync)
    _sync_hold_option(p_install_sync, help_text="Hold suspected secrets in scheduled runs.")
    p_install_sync.add_argument("--interval", type=int, default=300)
    p_install_sync.add_argument("--mode", choices=("timer", "daemon"), default="timer",
                                help="timer: run `sync` periodically (default). daemon: start `bindery daemon` "
                                     "at login and restart it if it fails. Installing one removes the other.")
    p_install_sync.add_argument("--write", action="store_true")
    p_install_sync.add_argument("--json", action="store_true")
    p_install_sync.set_defaults(func=cmd_sync, sync_action="install")

    p_uninstall_sync = sync_sub.add_parser("uninstall", help="Remove the scheduler.")
    _sync_common(p_uninstall_sync)
    p_uninstall_sync.add_argument("--write", action="store_true")
    p_uninstall_sync.add_argument("--json", action="store_true")
    p_uninstall_sync.set_defaults(func=cmd_sync, sync_action="uninstall")

    p_hook = sub.add_parser("hook", help="Agent Stop hook: request a sync and exit 0 (see templates/hooks).")
    _add_common(p_hook, suppress_defaults=True)
    p_hook.add_argument("client", nargs="?", default="",
                        help="Client id recorded with the request (claude, codex, ...).")
    p_hook.add_argument("payload", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    p_hook.set_defaults(func=cmd_hook)

    p_daemon = sub.add_parser("daemon", help="Keep the vault in sync in the foreground (watch, poll, sync).")
    _add_common(p_daemon, suppress_defaults=True)
    _add_project(p_daemon, suppress_defaults=True)
    p_daemon.add_argument("--json", action="store_true",
                          help="Write one JSON event per line to stdout and stop when stdin closes.")
    p_daemon.add_argument("--exit-on-stdin-eof", action="store_true",
                          help="Stop when stdin closes, without --json.")
    p_daemon.add_argument("--hold-secrets", action="store_true",
                          help="Hold local changes that contain suspected secrets.")
    p_daemon.add_argument("--watcher", choices=("auto", "native", "polling"), default="auto",
                          help=argparse.SUPPRESS)
    p_daemon.set_defaults(func=cmd_daemon)

    p_rekey = sync_sub.add_parser("rekey", help="Replace the encryption root (explicit and destructive).")
    _sync_common(p_rekey)
    _sync_hold_option(p_rekey)
    p_rekey.add_argument("--write", action="store_true")
    p_rekey.add_argument("--purge-remote", action="store_true")
    p_rekey.add_argument("--json", action="store_true")
    p_rekey.set_defaults(func=cmd_sync, sync_action="rekey")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))
