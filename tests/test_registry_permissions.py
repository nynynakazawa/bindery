"""Client registry (design §8), per-client permissions (§9), and `notes` (§12.5)."""

from __future__ import annotations

import asyncio
import io
import json
import os

import pytest

from bindery import clients_registry, leases, permissions
from bindery.cli import _client_targets, _detect_clients, main
from bindery.config import Config


@pytest.fixture
def config(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_text("# A\n\n本文。\n", encoding="utf-8")
    return Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False, project="")


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: root)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    monkeypatch.delenv("BINDERY_CLIENT", raising=False)
    return root


def _cli(config, *argv):
    return [*argv, "--vault", str(config.vault), "--state-dir", str(config.state_dir)]


# ------------------------------------------------------------ registry data

def test_every_registry_entry_is_well_formed():
    ids = [client.id for client in clients_registry.REGISTRY]
    assert len(ids) == len(set(ids))
    for client in clients_registry.REGISTRY:
        assert client.group in {"major", "other"}
        assert client.format in clients_registry.FORMATS
        if client.format == "manual":
            assert not client.paths, f"{client.id}: manual clients must not name a file"
            assert client.note, f"{client.id}: say how to register by hand"
        else:
            assert client.paths, client.id
    # Nothing unverified is ever written to a guessed path.
    assert all(c.format == "manual" for c in clients_registry.REGISTRY if not c.verified)


def test_core_targets_are_unchanged_by_the_registry(config, home):
    assert set(_client_targets(config)) == {"claude", "antigravity", "codex", "vscode", "cursor"}
    assert set(_client_targets(config, extended=True)) >= {"gemini-cli", "copilot-cli", "zed", "trae", "kimi-code"}


@pytest.mark.parametrize("platform, expected", [
    ("darwin", "Library/Application Support/Claude/claude_desktop_config.json"),
    ("linux", ".config/Claude/claude_desktop_config.json"),
    ("win32", "Roaming/Claude/claude_desktop_config.json"),
])
def test_claude_desktop_path_per_os(home, monkeypatch, platform, expected):
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    path = clients_registry.user_path(clients_registry.get("claude-desktop"))
    assert path.as_posix().endswith(expected)


def test_environment_overrides_move_the_file(home, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(home / "elsewhere"))
    assert clients_registry.user_path(clients_registry.get("copilot-cli")) == home / "elsewhere" / "mcp-config.json"


# ------------------------------------------------------------ install

@pytest.mark.parametrize("client, relative, container, check", [
    ("gemini-cli", ".gemini/settings.json", "mcpServers", lambda e: "type" not in e),
    ("copilot-cli", ".copilot/mcp-config.json", "mcpServers", lambda e: e["type"] == "local" and e["tools"] == ["*"]),
    ("amp", ".config/amp/settings.json", "amp.mcpServers", lambda e: "command" in e),
    ("zed", ".config/zed/settings.json", "context_servers", lambda e: "command" in e),
    ("kilo-code", ".config/kilo/kilo.jsonc", "mcp",
     lambda e: e["type"] == "local" and e["command"][-1] == "serve" and "environment" in e),
    ("kimi-code", ".kimi-code/mcp.json", "mcpServers", lambda e: "command" in e),
])
def test_extended_clients_get_their_own_shape(config, home, client, relative, container, check):
    assert main(["install", client, "--write", "--vault", str(config.vault)]) == 0
    written = json.loads((home / relative).read_text(encoding="utf-8"))
    entry = written[container]["bindery"]
    assert check(entry)
    env = entry.get("env") or entry.get("environment")
    assert env["BINDERY_CLIENT"] == client
    assert env["BINDERY_VAULT"] == str(config.vault)


def test_grok_build_uses_the_codex_toml_shape(config, home):
    import tomllib

    assert main(["install", "grok-build", "--write", "--vault", str(config.vault)]) == 0
    entry = tomllib.loads((home / ".grok" / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["bindery"]
    assert entry["env"]["BINDERY_CLIENT"] == "grok-build"


def test_codex_accounts_identify_as_codex(config, home):
    (home / ".codex-homes" / "codexb").mkdir(parents=True)
    assert _client_targets(config)["codex:codexb"]["env"]["BINDERY_CLIENT"] == "codex"


def test_an_unverified_client_is_printed_never_written(config, home, capsys):
    assert main(["install", "visual-studio", "--write", "--vault", str(config.vault)]) == 2
    out = capsys.readouterr().out
    assert '"mcpServers"' in out and "unverified" in out
    assert not any(p.is_file() for p in home.rglob("*"))


def test_a_commented_settings_file_keeps_its_comments(config, home):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    original = '// Zed settings\n{\n  "theme": "One Dark", // dark\n}\n'
    path.write_text(original, encoding="utf-8")
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 0
    written = path.read_text(encoding="utf-8")
    assert written.startswith('// Zed settings\n{\n  "theme": "One Dark", // dark\n')
    assert "context_servers" in written


def test_a_broken_commented_settings_file_is_left_alone(config, home, capsys):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    original = '// Zed settings\n{\n  "theme": "One Dark" /* unterminated\n}\n'
    path.write_text(original, encoding="utf-8")
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 1
    assert path.read_text(encoding="utf-8") == original
    assert "not valid JSON" in capsys.readouterr().err


def test_install_all_reaches_a_detected_extended_client(config, home):
    (home / ".qwen").mkdir()
    main(["install", "--write", "--vault", str(config.vault)])
    assert "bindery" in json.loads((home / ".qwen" / "settings.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "qwen-code" in _detect_clients(extended=True)
    assert not (home / ".kiro").exists()


# ------------------------------------------------------------ permissions

def test_clients_list_follows_the_contract(config, home, capsys):
    assert main(["clients", "list", "--json", *_cli(config)]) == 0
    payload = json.loads(capsys.readouterr().out)
    claude = next(c for c in payload["clients"] if c["id"] == "claude")
    assert claude["label"] and claude["group"] == "major" and isinstance(claude["detected"], bool)
    assert claude["permissions"] == {key: True for key in permissions.KEYS}
    assert {c["group"] for c in payload["clients"]} == {"major", "other"}


def test_set_a_permission_for_one_client(config, capsys):
    assert main(["clients", "set", "codex", "write", "off", "--json", "--state-dir", str(config.state_dir)]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "id": "codex", "permission": "write", "value": False}
    assert permissions.effective(config.state_dir, "codex")["write"] is False
    assert permissions.effective(config.state_dir, "codex:codexb")["write"] is False
    assert permissions.effective(config.state_dir, "claude")["write"] is True


def test_the_other_group_shares_one_set(config, capsys):
    assert main(["clients", "set", "kimi-code", "learn", "off", "--json", "--state-dir", str(config.state_dir)]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "other"
    for client in ("openhands", "other", "unknown", "some-future-agent"):
        assert permissions.effective(config.state_dir, client)["learn"] is False
    assert permissions.effective(config.state_dir, "claude")["learn"] is True


@pytest.mark.parametrize("argv, error", [
    (["nonesuch", "write", "off"], "unknown_client"),
    (["claude", "delete", "off"], "unknown_permission"),
    (["claude", "write", "invalid"], "invalid_input"),
])
def test_clients_set_input_errors_follow_the_json_contract(config, capsys, argv, error):
    assert main(_cli(config, "clients", "set", *argv, "--json")) == 2
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert set(payload) == {"ok", "error", "message"}
    assert payload["ok"] is False
    assert payload["error"] == error
    assert isinstance(payload["message"], str) and payload["message"]
    assert payload["message"] in err
    assert not permissions.path_for(config.state_dir).exists()


def test_clients_set_invalid_value_without_json_reports_to_stderr(config, capsys):
    assert main(_cli(config, "clients", "set", "claude", "write", "invalid")) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "'invalid'" in err and "'on'" in err and "'off'" in err
    assert not permissions.path_for(config.state_dir).exists()


def test_the_legacy_clients_json_is_unchanged(config, home, capsys):
    assert main(["clients", "--json", "--vault", str(config.vault), "--state-dir", str(config.state_dir)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"clients", "connections", "error"}


def test_changes_apply_without_restarting(config):
    assert permissions.allowed(config.state_dir, "claude", "search")
    permissions.set_permission(config.state_dir, "claude", "search", False)
    assert not permissions.allowed(config.state_dir, "claude", "search")
    permissions.set_permission(config.state_dir, "claude", "search", True)
    assert permissions.allowed(config.state_dir, "claude", "search")


def test_client_id_comes_from_the_environment():
    assert permissions.resolve_client_id({"BINDERY_CLIENT": "codex"}) == "codex"


# ------------------------------------------------------------ server enforcement

def _server(config, monkeypatch, client):
    from bindery.server import MemoryServer

    monkeypatch.setenv("BINDERY_CLIENT", client)
    return MemoryServer(config)


def test_a_disabled_tool_is_refused_on_the_server(config, monkeypatch):
    permissions.set_permission(config.state_dir, "codex", "write", False)
    server = _server(config, monkeypatch, "codex")
    reply = server.call_tool("memory_write", {"path": "x.md", "content": "body"})
    assert reply == "permission denied: write is turned off for codex in Bindery"
    assert not (config.vault / "x.md").exists()
    assert "A" in server.call_tool("memory_read", {"path": "a.md"})


def test_unknown_callers_use_the_other_group(config, monkeypatch):
    permissions.set_permission(config.state_dir, "other", "search", False)
    server = _server(config, monkeypatch, "brand-new-agent")
    assert server.call_tool("memory_search", {"query": "本文"}).startswith("permission denied: search")


def test_disabled_tools_are_hidden_from_the_list(config, monkeypatch):
    from bindery.server import build_server

    monkeypatch.setenv("BINDERY_CLIENT", "claude")
    mcp, _memory = build_server(config)
    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert "memory_reindex" in names
    permissions.set_permission(config.state_dir, "claude", "reindex", False)
    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert "memory_reindex" not in names and "memory_search" in names


# ------------------------------------------------------------ server leases

def test_a_note_one_agent_is_writing_is_refused_to_another(config, monkeypatch):
    claude = _server(config, monkeypatch, "claude")
    assert claude.call_tool("memory_write", {"path": "n.md", "content": "by claude"}).startswith("Wrote")
    codex = _server(config, monkeypatch, "codex")
    reply = codex.call_tool("memory_write", {"path": "n.md", "content": "by codex"})
    assert reply.startswith("lease_held: n.md is being edited by claude@")
    assert "by claude" in (config.vault / "n.md").read_text(encoding="utf-8")
    claude.release_leases()
    assert codex.call_tool("memory_write", {"path": "n.md", "content": "by codex"}).startswith("Wrote")


def test_learn_takes_no_lease_but_respects_one(config, monkeypatch):
    one = _server(config, monkeypatch, "claude")
    two = _server(config, monkeypatch, "codex")
    assert one.call_tool("memory_learn", {"content": "first"}).startswith("Recorded")
    assert two.call_tool("memory_learn", {"content": "second"}).startswith("Recorded")
    journal = next((config.vault / "journal").rglob("*.md"))
    rel = journal.relative_to(config.vault).as_posix()
    editor = leases.holder_for(config, "gui")
    leases.acquire(config, rel, editor)
    assert two.call_tool("memory_learn", {"content": "third"}).startswith("lease_held")
    leases.release(config, rel, editor)


# ------------------------------------------------------------ notes CLI

def _stdin(monkeypatch, text: str):
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode("utf-8")), encoding="utf-8"))


def test_notes_list_and_show(config, capsys):
    (config.vault / "p").mkdir()
    (config.vault / "p" / "d.md").write_text("---\ntitle: Decision\ntags: [sync, db]\n---\nbody\n", encoding="utf-8")
    (config.vault / "plain.md").write_text("no heading\n", encoding="utf-8")
    main(["index", *_cli(config)])
    capsys.readouterr()
    assert main(["notes", "list", "--json", *_cli(config)]) == 0
    notes = {n["path"]: n for n in json.loads(capsys.readouterr().out)["notes"]}
    assert notes["p/d.md"]["title"] == "Decision" and notes["p/d.md"]["tags"] == ["sync", "db"]
    assert notes["a.md"]["title"] == "A" and notes["plain.md"]["title"] == "plain"
    assert notes["a.md"]["passages"] >= 1 and notes["a.md"]["embedded"] == 0
    assert notes["a.md"]["lease"] is None and notes["a.md"]["updated_at"].endswith("Z")
    assert main(["notes", "show", "p/d.md", "--json", *_cli(config)]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["content"].endswith("body\n") and shown["title"] == "Decision"
    assert set(shown) == {"path", "title", "content", "updated_at", "tags", "lease"}


def test_notes_write_indexes_and_reports(config, capsys, monkeypatch):
    _stdin(monkeypatch, "# New\n\nwritten from the GUI\n")
    assert main(["notes", "write", "new/n.md", "--json", *_cli(config)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["path"] == "new/n.md"
    assert (config.vault / "new" / "n.md").read_text(encoding="utf-8").endswith("written from the GUI\n")
    assert leases.current(config, "new/n.md") is None, "the CLI releases its lease"
    main(["notes", "list", "--json", *_cli(config)])
    listed = {n["path"]: n for n in json.loads(capsys.readouterr().out)["notes"]}
    assert listed["new/n.md"]["passages"] >= 1


def test_notes_write_refuses_while_an_agent_holds_the_lease(config, capsys, monkeypatch):
    agent = leases.holder_for(config, "claude")
    leases.acquire(config, "a.md", agent)
    _stdin(monkeypatch, "overwrite")
    assert main(["notes", "write", "a.md", "--json", *_cli(config)]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False and payload["error"] == "lease_held"
    assert payload["lease"]["holder"].startswith("claude@") and payload["lease"]["expires_at"].endswith("Z")
    assert (config.vault / "a.md").read_text(encoding="utf-8").startswith("# A")


@pytest.mark.parametrize("path", ["../escape.md", "/abs.md", "note.txt", "a/../../b.md"])
def test_notes_rejects_bad_paths(config, capsys, monkeypatch, path):
    _stdin(monkeypatch, "x")
    assert main(["notes", "write", path, "--json", *_cli(config)]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_path"


def test_notes_show_missing_is_exit_2(config, capsys):
    assert main(["notes", "show", "nope.md", "--json", *_cli(config)]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "not_found"
