"""Permission variants are independent of MCP registration targets."""

import json

import pytest

from bindery import permissions
from bindery.cli import main


FAMILIES = {
    "Codex": ("codex-app", "codex-cli", "codex-vscode"),
    "Claude": ("claude-app", "claude-cli", "claude-vscode", "claude-desktop"),
    "Devin": ("devin-app", "devin-cli"),
    "Kiro": ("kiro-ide", "kiro-cli"),
    "Cline": ("cline-cli", "cline-vscode"),
    "GitHub Copilot": ("copilot-xcode", "copilot-eclipse", "vscode", "copilot-cli", "copilot-jetbrains"),
    "Tabnine": ("tabnine", "tabnine-ide"),
}


def test_clients_list_adds_permission_rows_without_replacing_registration_rows(config, capsys):
    assert main(["clients", "list", "--json", "--vault", str(config.vault),
                 "--state-dir", str(config.state_dir)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload["clients"], list)
    rows = payload["permission_clients"]
    by_id = {row["id"]: row for row in rows}
    assert len(by_id) == len(rows)
    for family, children in FAMILIES.items():
        for child in children:
            row = by_id[child]
            assert row["family"].casefold() == family.casefold()
            assert row["label"] and row["group"] == "major"
            assert isinstance(row["detected"], bool)
            assert set(row["permissions"]) == set(permissions.KEYS)
    for parent in ("codex", "claude", "devin", "kiro", "cline"):
        assert parent not in by_id
    assert {"codex", "claude"} <= {row["id"] for row in payload["clients"]}


def test_child_overrides_inherit_each_parent_key_and_parent_set_clears_only_that_key(config):
    state = config.state_dir
    permissions.set_permission(state, "codex", "write", False)
    permissions.set_permission(state, "codex-cli", "write", True)
    permissions.set_permission(state, "codex-cli", "learn", False)
    assert permissions.effective(state, "codex-cli")["write"] is True
    assert permissions.effective(state, "codex-app")["write"] is False
    assert permissions.effective(state, "claude-cli")["write"] is True
    assert permissions.effective(state, "codex-app")["learn"] is True

    permissions.set_permission(state, "codex", "write", False)
    assert permissions.effective(state, "codex-cli")["write"] is False
    permissions.set_permission(state, "codex", "write", True)
    assert permissions.effective(state, "codex-cli")["write"] is True
    assert permissions.effective(state, "codex-cli")["learn"] is False


def test_ambiguous_parent_uses_conservative_permissions(config):
    state = config.state_dir
    permissions.set_permission(state, "claude-cli", "search", False)
    assert permissions.effective(state, "claude")["search"] is False
    assert permissions.effective(state, "claude-app")["search"] is True
    permissions.set_permission(state, "claude", "search", True)
    assert permissions.effective(state, "claude")["search"] is True
    assert permissions.effective(state, "claude-cli")["search"] is True


@pytest.mark.parametrize("child", ["devin-app", "devin-cli", "kiro-ide", "kiro-cli",
                                    "cline-cli", "cline-vscode", "copilot-xcode",
                                    "copilot-eclipse", "vscode", "copilot-cli",
                                    "copilot-jetbrains", "tabnine", "tabnine-ide"])
def test_variants_inherit_their_original_group_then_are_independent(config, child):
    state = config.state_dir
    state.mkdir(exist_ok=True)
    permissions.path_for(state).write_text(json.dumps({"version": 1, "groups": {"other": {"learn": False}}}))

    parent = permissions.PARENT.get(child, child)
    if permissions.clients_registry.permission_group(parent) != "other":
        assert permissions.effective(state, child)["learn"] is True
        permissions.set_permission(state, parent, "learn", False)
    assert permissions.effective(state, child)["learn"] is False
    permissions.set_permission(state, "other", "learn", True)
    assert permissions.effective(state, child)["learn"] is False
    permissions.set_permission(state, "other", "learn", False)
    permissions.set_permission(state, child, "learn", True)
    assert permissions.effective(state, child)["learn"] is True
    assert permissions.effective(state, "other")["learn"] is False


def test_unsplit_clients_keep_legacy_other_behavior(config):
    permissions.set_permission(config.state_dir, "other", "search", False)
    assert permissions.effective(config.state_dir, "kimi-code")["search"] is False
    assert permissions.effective(config.state_dir, "cursor")["search"] is True


@pytest.mark.parametrize(("parent", "path", "expected"), [
    ("codex", "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex", "codex-app"),
    ("codex", "/usr/local/bin/codex", "codex-cli"),
    ("claude", "/home/example/.local/share/claude/versions/2.1.0", "claude-cli"),
    ("claude", "/Applications/Claude.app/Contents/MacOS/Claude", "claude-app"),
    ("codex", r"C:\Users\example\.vscode\extensions\openai.chatgpt-1.2.3\bin\codex.exe", "codex-vscode"),
    ("claude", "/home/example/.vscode/extensions/anthropic.claude-code-1.0/bin/claude", "claude-vscode"),
    ("kiro", "/opt/kiro/kiro-cli", "kiro-cli"),
    ("kiro", "/opt/kiro/kiro", "kiro-ide"),
    ("codex", "/tmp/unknown", None),
    ("codex", "codex", None),
])
def test_host_executable(parent, path, expected):
    assert permissions._host_from_path(parent, path) == expected


def test_server_enforces_variant_without_changing_registration(config, monkeypatch):
    from bindery.server import MemoryServer

    monkeypatch.setenv("BINDERY_CLIENT", "codex")
    monkeypatch.setattr(permissions, "resolve_permission_id", lambda client: "codex-cli")
    server = MemoryServer(config)
    assert server.client_id == "codex"
    permissions.set_permission(config.state_dir, "codex-app", "status", False)
    assert not server.call_tool("memory_status", {}).startswith("permission denied")
    permissions.set_permission(config.state_dir, "codex-cli", "status", False)
    assert server.call_tool("memory_status", {}).startswith("permission denied")


def test_host_resolution_stops_at_login_shell_and_prioritizes_embedded_app(monkeypatch):
    cli = "/usr/local/bin/claude"
    app = "/Applications/Claude.app/Contents/MacOS/Claude"
    monkeypatch.setattr(permissions, "_ancestor_paths", lambda: [cli, "-zsh", app])
    assert permissions.resolve_permission_id("claude") == "claude-cli"
    monkeypatch.setattr(permissions, "_ancestor_paths", lambda: [cli, app])
    assert permissions.resolve_permission_id("claude") == "claude-app"
