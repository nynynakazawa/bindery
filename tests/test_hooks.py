"""Registering `bindery hook` with Claude Code and Codex (bindery.hooks)."""

from __future__ import annotations

import json
import tomllib

import pytest

from bindery import hooks, jsonc
from bindery.cli import main
from bindery.config import Config

BINDERY = "/opt/tools/bin/bindery"


@pytest.fixture
def config(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    return Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False, project="")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home with Claude Code, Codex, and two Codex accounts."""
    import bindery.cli as cli

    root = tmp_path / "home"
    for directory in (".claude", ".codex", ".codex-homes/codexb", ".codex-homes/codexc"):
        (root / directory).mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: root)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(cli, "_server_command", lambda: (BINDERY, []))
    # Detection must come from the fake home, not this machine's PATH.
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    return root


def _install(config, *extra):
    return main(["install", "--hooks", *extra, "--vault", str(config.vault),
                 "--state-dir", str(config.state_dir)])


def _claude_stop(home):
    return jsonc.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["Stop"]


# ------------------------------------------------------------ recognising ours


@pytest.mark.parametrize("command", [
    "bindery hook claude",
    "/opt/tools/bin/bindery hook claude",
    "'/path with space/bindery' hook claude",
    "C:\\tools\\bindery.exe hook claude",
    '"C:\\Program Files\\Bindery\\bindery.exe" hook claude',
    ["C:\\tools\\bindery.exe", "hook", "claude"],
    ["/usr/bin/python3", "-m", "bindery", "hook", "claude"],
])
@pytest.mark.parametrize("os_name", ["posix", "nt"])
def test_bindery_hooks_are_recognised_in_any_form(command, os_name, monkeypatch):
    # A settings file can be written on one OS and read on another, so the
    # answer must not depend on where the check runs.
    monkeypatch.setattr(hooks.os, "name", os_name)
    assert hooks.is_bindery_hook(command, "claude")


@pytest.mark.parametrize("command", [
    "bindery hook codex", "notify-send done", "my-bindery-wrapper hook claude", "", None, ["hook", "claude"],
])
def test_other_commands_are_not_ours(command):
    assert not hooks.is_bindery_hook(command, "claude")


# ------------------------------------------------------------ Claude Code


def test_claude_keeps_existing_hooks_and_keys(config, home):
    path = home / ".claude" / "settings.json"
    path.write_text(json.dumps({
        "model": "opus",
        "permissions": {"allow": ["Bash(ls:*)"]},
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}],
        },
    }, indent=2), encoding="utf-8")

    assert _install(config, "--write") == 0
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["model"] == "opus"
    assert data["permissions"] == {"allow": ["Bash(ls:*)"]}
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "guard"
    stop = data["hooks"]["Stop"]
    assert stop[0] == {"hooks": [{"type": "command", "command": "say done"}]}
    assert stop[1] == {"hooks": [{"type": "command", "command": f"{BINDERY} hook claude", "timeout": 30}]}


def test_claude_creates_settings_and_is_idempotent(config, home, capsys):
    assert _install(config, "--write") == 0
    first = (home / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert len(_claude_stop(home)) == 1
    assert _install(config, "--write") == 0
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == first
    assert "already registered" in capsys.readouterr().out


def test_claude_template_form_counts_as_registered(config, home):
    path = home / ".claude" / "settings.json"
    original = json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "bindery hook claude", "timeout": 30}]}]}}, indent=2)
    path.write_text(original, encoding="utf-8")
    assert _install(config, "--write") == 0
    assert path.read_text(encoding="utf-8") == original


def test_claude_hook_goes_under_claude_config_dir(config, home, monkeypatch):
    account = home / "accounts" / "b"
    account.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(account))
    assert hooks.claude_settings_path() == account / "settings.json"
    assert _install(config, "claude", "--write") == 0
    data = jsonc.loads((account / "settings.json").read_text(encoding="utf-8"))
    assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == f"{BINDERY} hook claude"
    assert not (home / ".claude" / "settings.json").exists()


def test_claude_settings_path_defaults_to_dot_claude(home):
    assert hooks.claude_settings_path() == home / ".claude" / "settings.json"


def test_claude_settings_with_comments_keep_them(config, home):
    path = home / ".claude" / "settings.json"
    path.write_text('{\n  // my settings\n  "model": "opus",\n}\n', encoding="utf-8")
    assert _install(config, "--write") == 0
    written = path.read_text(encoding="utf-8")
    assert written.startswith('{\n  // my settings\n  "model": "opus",\n')
    assert len(_claude_stop(home)) == 1


@pytest.mark.parametrize("original", [
    '{"hooks": {"Stop": [}',             # not JSON at all
    '{"hooks": {"Stop": {"oops": 1}}}',  # Stop is not a list
    '{"hooks": ["Stop"]}',               # hooks is not an object
    "[]",
])
def test_broken_claude_settings_are_left_untouched(config, home, capsys, original):
    path = home / ".claude" / "settings.json"
    path.write_text(original, encoding="utf-8")
    assert _install(config, "claude", "--write") == 1
    assert path.read_text(encoding="utf-8") == original
    assert "left untouched" in capsys.readouterr().err


def test_claude_crlf_settings_get_crlf_lines():
    original = '{\r\n  // my settings\r\n  "model": "opus",\r\n}\r\n'
    updated, status = hooks.register_claude(original, "bindery hook claude")
    assert status == hooks.ADDED
    assert updated.startswith('{\r\n  // my settings\r\n  "model": "opus",\r\n')
    assert "\n" not in updated.replace("\r\n", "")
    assert jsonc.loads(updated)["hooks"]["Stop"][0]["hooks"][0]["command"] == "bindery hook claude"


# ------------------------------------------------------------ Codex


def test_codex_crlf_config_gets_crlf_lines():
    original = 'model = "gpt"\r\n\r\n# servers\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
    updated, status = hooks.register_codex(original, [BINDERY, "hook", "codex"])
    assert status == hooks.ADDED
    assert updated == (
        'model = "gpt"\r\n\r\n'
        f'notify = ["{BINDERY}", "hook", "codex"]\r\n\r\n'
        '# servers\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
    )
    assert hooks.register_codex(updated, [BINDERY, "hook", "codex"]) == (updated, hooks.PRESENT)


def test_codex_without_notify_gets_ours_above_the_first_table(config, home):
    path = home / ".codex" / "config.toml"
    original = (
        'model = "gpt"\n'
        "\n"
        "# servers\n"
        "[mcp_servers.other]\n"
        'command = "other"\n'
    )
    path.write_text(original, encoding="utf-8")
    assert _install(config, "codex", "--write") == 0
    written = path.read_text(encoding="utf-8")
    assert written == (
        'model = "gpt"\n'
        "\n"
        f'notify = ["{BINDERY}", "hook", "codex"]\n'
        "\n"
        "# servers\n"
        "[mcp_servers.other]\n"
        'command = "other"\n'
    )
    data = tomllib.loads(written)
    assert data["notify"] == [BINDERY, "hook", "codex"]
    assert data["mcp_servers"]["other"]["command"] == "other"


def test_codex_notify_on_a_file_with_no_tables_or_no_file(config, home):
    path = home / ".codex" / "config.toml"
    path.write_text('model = "gpt"', encoding="utf-8")
    assert _install(config, "codex", "--write") == 0
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {
        "model": "gpt", "notify": [BINDERY, "hook", "codex"]}
    account = home / ".codex-homes" / "codexb" / "config.toml"
    assert _install(config, "codex:codexb", "--write") == 0
    assert tomllib.loads(account.read_text(encoding="utf-8")) == {"notify": [BINDERY, "hook", "codex"]}


@pytest.mark.parametrize("notify", [
    '["bindery", "hook", "codex"]',
    f'["{BINDERY}", "hook", "codex"]',
])
def test_codex_existing_bindery_notify_is_left_as_is(config, home, capsys, notify):
    path = home / ".codex" / "config.toml"
    original = f"notify = {notify}\n\n[tui]\nx = 1\n"
    path.write_text(original, encoding="utf-8")
    assert _install(config, "codex", "--write") == 0
    assert path.read_text(encoding="utf-8") == original
    assert "already registered" in capsys.readouterr().out


def test_codex_someone_elses_notify_is_never_replaced(config, home, capsys):
    path = home / ".codex" / "config.toml"
    original = 'notify = ["notify-send", "Codex"]\n'
    path.write_text(original, encoding="utf-8")
    assert _install(config, "--write") == 0  # reported, not a failure
    assert path.read_text(encoding="utf-8") == original
    out = capsys.readouterr().out
    assert "already has its own notify - left alone" in out
    assert "bindery hook codex" in out
    # The other agents were still registered.
    assert tomllib.loads((home / ".codex-homes" / "codexb" / "config.toml").read_text(encoding="utf-8"))[
        "notify"] == [BINDERY, "hook", "codex"]
    assert len(_claude_stop(home)) == 1


def test_codex_broken_toml_is_left_untouched(config, home, capsys):
    path = home / ".codex" / "config.toml"
    original = "[mcp_servers\nbroken =\n"
    path.write_text(original, encoding="utf-8")
    assert _install(config, "codex", "--write") == 1
    assert path.read_text(encoding="utf-8") == original
    assert "not valid TOML" in capsys.readouterr().err


def test_every_codex_account_is_registered(config, home):
    assert _install(config, "--write") == 0
    for path in (home / ".codex" / "config.toml",
                 home / ".codex-homes" / "codexb" / "config.toml",
                 home / ".codex-homes" / "codexc" / "config.toml"):
        assert tomllib.loads(path.read_text(encoding="utf-8"))["notify"] == [BINDERY, "hook", "codex"]


def test_an_agent_that_is_not_installed_gets_no_hook(config, tmp_path, monkeypatch):
    import bindery.cli as cli

    bare = tmp_path / "bare"
    (bare / ".claude").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: bare)
    monkeypatch.setattr(cli, "_server_command", lambda: (BINDERY, []))
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert _install(config, "--write") == 0
    assert (bare / ".claude" / "settings.json").exists()
    assert not (bare / ".codex").exists()


def test_hooks_for_an_unsupported_client_are_refused(config, home, capsys):
    assert _install(config, "cursor", "--write") == 2
    assert "Hooks can be registered for" in capsys.readouterr().err


# ------------------------------------------------------------ dry run and setup


def test_dry_run_writes_nothing(config, home, capsys):
    (home / ".codex" / "config.toml").write_text('notify = ["other"]\n', encoding="utf-8")
    before = sorted(p.relative_to(home) for p in home.rglob("*"))
    assert _install(config) == 0
    assert sorted(p.relative_to(home) for p in home.rglob("*")) == before
    out = capsys.readouterr().out
    assert "would add Stop hook" in out
    assert "would add notify" in out
    assert "left alone" in out
    assert "--write" in out


def test_setup_registers_hooks_and_a_notify_conflict_is_not_a_failure(config, home, capsys, monkeypatch):
    monkeypatch.chdir(home)
    (home / ".codex" / "config.toml").write_text('notify = ["other"]\n', encoding="utf-8")
    status = main(["setup", "--write", "--vault", str(config.vault), "--no-semantic",
                   "--state-dir", str(config.state_dir)])
    out = capsys.readouterr().out
    assert "agent hooks" in out
    assert "left alone" in out
    assert len(_claude_stop(home)) == 1
    assert tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))["notify"] == ["other"]
    assert status == 0, out


def test_setup_dry_run_only_says_it_would_register(config, home, capsys, monkeypatch):
    monkeypatch.chdir(home)
    main(["setup", "--vault", str(config.vault), "--state-dir", str(config.state_dir)])
    assert "would add Stop hook" in capsys.readouterr().out
    assert not (home / ".claude" / "settings.json").exists()
    assert not (home / ".codex" / "config.toml").exists()
