"""Client formats added after hands-on verification (docs/agent-mcp-registry.md).

Each new shape must survive the same things the original ones do: a second
install replaces Bindery's entry instead of adding another, every other key
and server in the file is kept, a file Bindery cannot read is left as it was,
and a reinstall without --include/--exclude keeps the boundary already there.
"""

from __future__ import annotations

import json
import tomllib

import pytest

from bindery import clients_registry
from bindery.cli import _client_targets, _detect_clients, _registered_entry, main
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
    monkeypatch.delenv("BINDERY_CLIENT", raising=False)
    monkeypatch.delenv("BINDERY_INCLUDE", raising=False)
    monkeypatch.delenv("BINDERY_EXCLUDE", raising=False)
    return root


def _install(config, client, *extra):
    return main(["install", client, "--write", "--vault", str(config.vault), *extra])


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


APP = "Library/Application Support"

# client id, file under the fake home, how to find the entry, extra checks
JSON_CASES = [
    ("opencode", ".config/opencode/opencode.jsonc", lambda d: d["mcp"]["bindery"],
     lambda e: e["type"] == "local" and e["command"][-1] == "serve" and e["enabled"] is True),
    ("pi", ".pi/agent/mcp.json", lambda d: d["mcpServers"]["bindery"], lambda e: "type" not in e),
    ("muse", ".config/muse/settings.json", lambda d: d["mcpServers"]["bindery"], lambda e: "command" in e),
    ("trae", f"{APP}/Trae/User/mcp.json", lambda d: d["mcpServers"]["bindery"], lambda e: "command" in e),
    ("jan", f"{APP}/Jan/data/mcp_config.json", lambda d: d["mcpServers"]["bindery"],
     lambda e: e["active"] is True),
    ("boltai", ".boltai/mcp.json", lambda d: d["mcpServers"]["bindery"], lambda e: "command" in e),
    ("pearai", f"{APP}/PearAI/User/globalStorage/pearai.pearai-roo-cline/settings/pearai_agent_mcp_settings.json",
     lambda d: d["mcpServers"]["bindery"], lambda e: "command" in e),
    ("copilot-jetbrains", ".config/github-copilot/intellij/mcp.json", lambda d: d["servers"]["bindery"],
     lambda e: "type" not in e),
    ("5ire", f"{APP}/5ire/mcp.json", lambda d: d["mcpServers"]["bindery"],
     lambda e: e["key"] == "bindery" and e["isActive"] is True),
    ("tabnine-ide", ".tabnine/mcp_servers.json", lambda d: d["mcpServers"]["bindery"], lambda e: "command" in e),
    ("grok-cli", ".grok/user-settings.json",
     lambda d: next(s for s in d["mcp"]["servers"] if s["id"] == "bindery"),
     lambda e: e["transport"] == "stdio" and e["enabled"] is True),
]


def _env(entry):
    return entry.get("env") or entry.get("environment")


@pytest.mark.parametrize("client, relative, find, check", JSON_CASES, ids=[c[0] for c in JSON_CASES])
def test_new_json_clients_write_their_shape(config, home, client, relative, find, check):
    assert _install(config, client) == 0
    entry = find(_read(home / relative))
    assert check(entry)
    assert _env(entry)["BINDERY_CLIENT"] == client
    assert _env(entry)["BINDERY_VAULT"] == str(config.vault)


# Other content each file may already hold, written the way the client does.
OTHERS = {
    "opencode": {"$schema": "https://opencode.ai/config.json",
                 "mcp": {"other": {"type": "local", "command": ["other"]}}},
    "pi": {"mcpServers": {"other": {"command": "other"}}},
    "muse": {"mcpServers": {"other": {"type": "stdio", "command": "other"}}, "schema_version": 1},
    "trae": {"servers": {"vscode-side": {"type": "stdio", "command": "x"}}, "inputs": [],
             "mcpServers": {"other": {"command": "other"}}},
    "jan": {"mcpServers": {"other": {"command": "other", "active": False}}, "mcpSettings": {"timeout": 30}},
    "boltai": {"mcpServers": {"other": {"command": "other"}}},
    "pearai": {"mcpServers": {"other": {"command": "other"}}},
    "copilot-jetbrains": {"servers": {"other": {"command": "other"}}},
    "5ire": {"mcpServers": {"other": {"key": "other", "command": "other", "isActive": False}}},
    "tabnine-ide": {"mcpServers": {"other": {"command": "other"}}},
    "grok-cli": {"defaultModel": "grok-4", "mcp": {"servers": [
        {"id": "first", "label": "First", "enabled": True, "transport": "stdio", "command": "a"},
        {"id": "bindery", "label": "Old", "enabled": False, "transport": "stdio", "command": "old",
         "args": ["--exclude", "private", "serve"], "env": {}},
        {"id": "last", "label": "Last", "enabled": True, "transport": "stdio", "command": "z"},
    ]}},
}


@pytest.mark.parametrize("client, relative, find, check", JSON_CASES, ids=[c[0] for c in JSON_CASES])
def test_reinstalling_replaces_only_bindery_and_keeps_the_rest(config, home, client, relative, find, check):
    path = home / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(OTHERS[client], indent=2), encoding="utf-8")
    assert _install(config, client) == 0
    assert _install(config, client) == 0
    data = _read(path)
    for key, value in OTHERS[client].items():
        if client == "grok-cli" and key == "mcp":
            continue  # a list, checked below
        if isinstance(value, dict):
            for name, server in value.items():
                assert data[key][name] == server, (key, name)
        else:
            assert data[key] == value
    if client == "grok-cli":
        servers = data["mcp"]["servers"]
        assert [s["id"] for s in servers] == ["first", "bindery", "last"]
        assert servers[0] == OTHERS[client]["mcp"]["servers"][0]
        assert servers[2] == OTHERS[client]["mcp"]["servers"][2]
        # The boundary of the entry it replaced is carried forward.
        assert servers[1]["env"]["BINDERY_EXCLUDE"] == "private"
    else:
        container = next(k for k in ("mcp", "mcpServers", "servers") if "bindery" in data.get(k, {}))
        assert list(data[container]).count("bindery") == 1
    assert check(find(data))


def test_grok_entry_is_read_back(config, home):
    assert _install(config, "grok-cli") == 0
    spec = _client_targets(config, extended=True)["grok-cli"]
    assert _registered_entry(spec)["env"]["BINDERY_VAULT"] == str(config.vault)


def test_grok_with_comments_is_edited_in_place(config, home):
    path = home / ".grok" / "user-settings.json"
    path.parent.mkdir(parents=True)
    path.write_text('{\n  // mine\n  "defaultModel": "grok-4",\n  "mcp": {"servers": [\n'
                    '    {"id": "a", "command": "a"},\n  ]},\n}\n', encoding="utf-8")
    assert _install(config, "grok-cli") == 0
    assert _install(config, "grok-cli") == 0
    text = path.read_text(encoding="utf-8")
    assert text.startswith('{\n  // mine\n  "defaultModel": "grok-4",')
    from bindery import jsonc
    servers = jsonc.loads(text)["mcp"]["servers"]
    assert [s["id"] for s in servers] == ["a", "bindery"]


@pytest.mark.parametrize("original", ['{"mcp": {"servers": {"bindery": {}}}}', '{"mcp": "x"}', "{broken"])
def test_grok_file_of_the_wrong_shape_is_left_alone(config, home, original):
    path = home / ".grok" / "user-settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(original, encoding="utf-8")
    assert _install(config, "grok-cli") == 1
    assert path.read_text(encoding="utf-8") == original


def test_jan_with_a_broken_file_is_left_alone(config, home):
    path = home / APP / "Jan" / "data" / "mcp_config.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"mcpServers": [] }', encoding="utf-8")
    assert _install(config, "jan") == 1
    assert path.read_text(encoding="utf-8") == '{"mcpServers": [] }'


def test_reinstall_inherits_the_boundary_in_list_and_flag_formats(config, home):
    for client in ("jan", "5ire", "copilot-jetbrains"):
        assert _install(config, client, "--include", "work") == 0
        assert _install(config, client) == 0
        spec = _client_targets(config, extended=True)[client]
        entry = _registered_entry(spec)
        assert entry["env"]["BINDERY_INCLUDE"] == "work", client
        assert entry["args"][-3:] == ["--include", "work", "serve"], client


# ------------------------------------------------------------ Mistral Vibe

VIBE = '''# my vibe config
active_model = "devstral"

[[mcp_servers]]
name = "other"
transport = "stdio"
command = "other-mcp"

[mcp_servers.env]
OTHER = "1"

[[mcp_servers]]
name = "bindery"
transport = "stdio"
command = "old-bindery"
args = ["--include", "work", "serve"]

[mcp_servers.env]
BINDERY_VAULT = "/old"
STALE = "yes"

[tools.bash]
permission = "ask" # keep this comment

[[mcp_servers]]
name = "late"
transport = "http"
url = "http://localhost:1"
'''


def _vibe(home):
    return home / ".vibe" / "config.toml"


def test_vibe_writes_an_array_of_tables_entry(config, home):
    assert _install(config, "mistral-vibe") == 0
    text = _vibe(home).read_text(encoding="utf-8")
    assert text.startswith("[[mcp_servers]]\n")
    (entry,) = tomllib.loads(text)["mcp_servers"]
    assert entry["name"] == "bindery" and entry["transport"] == "stdio"
    assert entry["env"]["BINDERY_CLIENT"] == "mistral-vibe"
    assert entry["args"][-1] == "serve"


def test_vibe_replaces_only_its_own_block(config, home):
    path = _vibe(home)
    path.parent.mkdir(parents=True)
    path.write_text(VIBE, encoding="utf-8")
    assert _install(config, "mistral-vibe") == 0
    assert _install(config, "mistral-vibe") == 0
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    names = [server["name"] for server in data["mcp_servers"]]
    assert names == ["other", "late", "bindery"]
    other, late, bindery = data["mcp_servers"]
    assert other == {"name": "other", "transport": "stdio", "command": "other-mcp", "env": {"OTHER": "1"}}
    assert late == {"name": "late", "transport": "http", "url": "http://localhost:1"}
    assert "STALE" not in bindery["env"] and "old-bindery" not in text
    assert bindery["env"]["BINDERY_VAULT"] == str(config.vault)
    # The old entry's boundary is carried forward.
    assert bindery["env"]["BINDERY_INCLUDE"] == "work"
    assert data["active_model"] == "devstral" and data["tools"]["bash"] == {"permission": "ask"}
    assert text.startswith("# my vibe config\n")
    assert 'permission = "ask" # keep this comment' in text


def test_vibe_honours_vibe_home(config, home, monkeypatch):
    monkeypatch.setenv("VIBE_HOME", str(home / "elsewhere"))
    assert _install(config, "mistral-vibe") == 0
    assert (home / "elsewhere" / "config.toml").is_file()


@pytest.mark.parametrize("original", [
    "this is = = not toml\n",
    'mcp_servers = [{name = "bindery", command = "inline"}]\n',
    '[mcp_servers]\nbindery = "a table, not an array"\n',
])
def test_vibe_file_it_cannot_edit_is_left_alone(config, home, original):
    path = _vibe(home)
    path.parent.mkdir(parents=True)
    path.write_text(original, encoding="utf-8")
    assert _install(config, "mistral-vibe") == 1
    assert path.read_text(encoding="utf-8") == original


def test_vibe_entry_is_read_back(config, home):
    assert _install(config, "mistral-vibe") == 0
    spec = _client_targets(config, extended=True)["mistral-vibe"]
    assert _registered_entry(spec)["env"]["BINDERY_VAULT"] == str(config.vault)


# ------------------------------------------------------------ file choice

def test_opencode_edits_an_existing_opencode_json(config, home):
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text('{\n  // mine\n  "theme": "dark"\n}\n', encoding="utf-8")
    assert _install(config, "opencode") == 0
    assert not (home / ".config" / "opencode" / "opencode.jsonc").exists()
    text = path.read_text(encoding="utf-8")
    assert "// mine" in text and '"bindery"' in text


def test_opencode_creates_jsonc_when_nothing_exists(config, home):
    assert clients_registry.user_path(clients_registry.get("opencode")) == \
        home / ".config" / "opencode" / "opencode.jsonc"


def test_kilo_prefers_an_existing_file_in_documented_order(home):
    directory = home / ".config" / "kilo"
    directory.mkdir(parents=True)
    kilo = clients_registry.get("kilo-code")
    assert clients_registry.user_path(kilo) == directory / "kilo.jsonc"
    (directory / "config.json").write_text("{}", encoding="utf-8")
    assert clients_registry.user_path(kilo) == directory / "config.json"
    (directory / "kilo.json").write_text("{}", encoding="utf-8")
    assert clients_registry.user_path(kilo) == directory / "kilo.json"
    (directory / "kilo.jsonc").write_text("{}", encoding="utf-8")
    assert clients_registry.user_path(kilo) == directory / "kilo.jsonc"


def test_project_scope_follows_the_same_preference(config, home, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert _client_targets(config, "project", extended=True)["opencode"]["path"] == project / "opencode.json"
    (project / "opencode.jsonc").write_text("{}", encoding="utf-8")
    assert _client_targets(config, "project", extended=True)["opencode"]["path"] == project / "opencode.jsonc"
    assert _client_targets(config, "project", extended=True)["pi"]["path"] == project / ".pi" / "mcp.json"


def test_claude_config_dir_moves_claude_json(config, home, monkeypatch):
    assert _client_targets(config)["claude"]["path"] == home / ".claude.json"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "accounts" / "b"))
    assert _client_targets(config)["claude"]["path"] == home / "accounts" / "b" / ".claude.json"
    assert clients_registry.expand("{ENV:CLAUDE_CONFIG_DIR|~/.claude}") == home / "accounts" / "b"


@pytest.mark.parametrize("platform, expected", [
    ("darwin", f"{APP}/Jan/data/mcp_config.json"),
    ("linux", ".local/share/Jan/data/mcp_config.json"),
    ("win32", "Roaming/Jan/data/mcp_config.json"),
])
def test_jan_path_per_os(home, monkeypatch, platform, expected):
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    assert clients_registry.user_path(clients_registry.get("jan")).as_posix().endswith(expected)


def test_boltai_is_macos_only(home, monkeypatch):
    monkeypatch.setattr("sys.platform", "linux")
    assert not clients_registry.writable(clients_registry.get("boltai"))


# ------------------------------------------------------------ detection

def test_grok_community_and_grok_build_are_told_apart_by_their_files(home, monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    grok = bin_dir / "grok"
    grok.write_text("#!/bin/sh\n", encoding="utf-8")
    grok.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    found = _detect_clients(extended=True)
    assert "grok-cli" not in found and "grok-build" not in found
    (home / ".grok").mkdir()
    (home / ".grok" / "user-settings.json").write_text("{}", encoding="utf-8")
    found = _detect_clients(extended=True)
    assert "grok-cli" in found and "grok-build" not in found
