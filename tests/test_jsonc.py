"""Editing JSON with comments in place (bindery.jsonc) and installing into it."""

from __future__ import annotations

import json
import re

import pytest

from bindery import jsonc
from bindery.cli import _client_targets, _registered_entry, main
from bindery.config import Config

ENTRY = {"command": "/opt/bin/bindery", "args": ["--vault", "/v", "serve"], "env": {"BINDERY_VAULT": "/v"}}


def _strict(text: str) -> object:
    return json.loads(jsonc.strip(text))


# ------------------------------------------------------------------ parsing


def test_loads_accepts_comments_trailing_commas_and_strict_json():
    text = '{\n  // line\n  "a": [1, 2,], /* block */\n  "b": {"c": null,},\n}\n'
    assert jsonc.loads(text) == {"a": [1, 2], "b": {"c": None}}
    assert jsonc.loads('{"a": 1}') == {"a": 1}
    assert jsonc.loads("// nothing\n", empty={}) == {}
    with pytest.raises(jsonc.JsoncError):
        jsonc.loads("// nothing\n")


def test_comment_markers_inside_strings_are_text():
    text = '{"url": "http://x//y", "s": "/* no */ { [ \\" ,}", // real\n}'
    assert jsonc.loads(text) == {"url": "http://x//y", "s": '/* no */ { [ " ,}'}
    assert _strict(text) == jsonc.loads(text)


@pytest.mark.parametrize("broken", [
    "{", '{"a": 1 "b": 2}', '{"a": /* never closed }', '{"a": 1}}', "{'a': 1}", '{"a": "\x01"}',
])
def test_broken_documents_are_errors(broken):
    with pytest.raises(jsonc.JsoncError):
        jsonc.loads(broken)
    with pytest.raises(jsonc.JsoncError):
        jsonc.set_member(broken, ["x"], 1)


# ------------------------------------------------------------------ editing


@pytest.mark.parametrize("original", ["", "  \n", "{}", "{ }", "{\n}\n", "// header only\n"])
def test_empty_documents_get_the_whole_path(original):
    updated = jsonc.set_member(original, ["context_servers", "bindery"], ENTRY)
    assert _strict(updated) == {"context_servers": {"bindery": ENTRY}}
    if original.startswith("//"):
        assert updated.startswith("// header only\n")


def test_a_missing_container_is_added_and_everything_else_kept():
    original = (
        "// Zed settings\n"
        "{\n"
        '  "theme": "One Dark", // the dark one\n'
        "  /* fonts */\n"
        '  "buffer_font_size": 15,\n'
        "}\n"
    )
    updated = jsonc.set_member(original, ["context_servers", "bindery"], ENTRY)
    assert updated.startswith(original[: original.index("}\n")])
    assert updated.endswith("}\n")
    assert _strict(updated) == {"theme": "One Dark", "buffer_font_size": 15,
                                "context_servers": {"bindery": ENTRY}}
    # The trailing comma style of the document is carried on.
    assert '"buffer_font_size": 15,\n  "context_servers": {' in updated


def test_an_existing_container_gains_bindery_beside_other_servers():
    original = (
        "{\n"
        '  "context_servers": {\n'
        "    // mine\n"
        '    "other": {"command": "other-server", "args": []} // keep me\n'
        "  },\n"
        '  "vim_mode": true\n'
        "}\n"
    )
    updated = jsonc.set_member(original, ["context_servers", "bindery"], ENTRY)
    assert '"other": {"command": "other-server", "args": []}, // keep me\n' in updated
    assert "    // mine\n" in updated
    assert updated.endswith('  },\n  "vim_mode": true\n}\n')
    assert _strict(updated)["context_servers"] == {
        "other": {"command": "other-server", "args": []}, "bindery": ENTRY}


def test_an_existing_entry_has_only_its_value_replaced():
    original = (
        "{\n"
        '  "context_servers": {\n'
        '    "bindery": { /* old */ "command": "old", "args": [] }, // ours\n'
        '    "z": {"command": "z"},\n'
        "  },\n"
        "}\n"
    )
    updated = jsonc.set_member(original, ["context_servers", "bindery"], ENTRY)
    head, tail = original.split('{ /* old */ "command": "old", "args": [] }')
    assert updated.startswith(head) and updated.endswith(tail)
    assert _strict(updated)["context_servers"]["bindery"] == ENTRY
    assert "/* old */" not in updated


def test_nested_values_and_tabs_are_preserved():
    original = '{\n\t"a": {"b": [1, {"c": [2,],},],},\n\t/* trailing note */\n}'
    updated = jsonc.set_member(original, ["mcp", "bindery"], {"x": 1})
    assert '\t"a": {"b": [1, {"c": [2,],},],},\n\t"mcp": {\n\t\t"bindery": {\n\t\t\t"x": 1\n\t\t}\n\t},' in updated
    assert "/* trailing note */" in updated
    assert _strict(updated) == {"a": {"b": [1, {"c": [2]}]}, "mcp": {"bindery": {"x": 1}}}


def test_a_dotted_container_name_is_one_key():
    updated = jsonc.set_member('{"amp.mcpServers": {}}', ["amp.mcpServers", "bindery"], {"x": 1})
    assert _strict(updated) == {"amp.mcpServers": {"bindery": {"x": 1}}}


def test_a_non_object_on_the_path_is_refused():
    with pytest.raises(jsonc.JsoncError):
        jsonc.set_member('{"mcp": [] // list\n}', ["mcp", "bindery"], {})
    with pytest.raises(jsonc.JsoncError):
        jsonc.set_member("[1, 2] // array", ["mcp"], {})


def test_append_keeps_existing_items_and_comments():
    original = '{\n  "hooks": {\n    "Stop": [\n      {"hooks": []}, // mine\n    ],\n  },\n}\n'
    updated = jsonc.append_item(original, ["hooks", "Stop"], {"n": 1})
    assert '      {"hooks": []}, // mine\n      {\n        "n": 1\n      },\n    ],' in updated
    assert _strict(updated) == {"hooks": {"Stop": [{"hooks": []}, {"n": 1}]}}
    assert _strict(jsonc.append_item("{} // x", ["hooks", "Stop"], 1)) == {"hooks": {"Stop": [1]}}
    assert _strict(jsonc.append_item('{"hooks": {"Stop": []}}', ["hooks", "Stop"], 1)) == {"hooks": {"Stop": [1]}}


# ------------------------------------------------------------------ install


@pytest.fixture
def config(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    return Config.resolve(vault=vault, state_dir=tmp_path / "state", semantic=False, project="")


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: root)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return root


ZED = """// Zed settings
//
// For information on how to configure Zed, see the Zed documentation.
{
  "ui_font_size": 16,
  "buffer_font_size": 15, // a bit smaller
  "context_servers": {
    /* someone else's server */
    "other": {
      "command": "other-mcp",
      "args": ["--flag"],
    },
  },
  "theme": {"mode": "system", "light": "One Light", "dark": "One Dark"},
}
"""

KILO = """{
  "$schema": "https://app.kilo.ai/config.json",
  // providers
  "provider": {"x": {"options": {"url": "http://localhost:1234/v1"}}},
}
"""


def test_install_into_zed_settings_with_comments(config, home):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(ZED, encoding="utf-8")

    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 0
    written = path.read_text(encoding="utf-8")
    for line in ZED.splitlines():
        assert line in written
    data = _strict(written)
    assert data["context_servers"]["other"]["command"] == "other-mcp"
    assert data["context_servers"]["bindery"]["env"]["BINDERY_CLIENT"] == "zed"

    # The entry reads back through the JSONC path, and a second install
    # replaces it rather than adding another.
    spec = _client_targets(config, extended=True)["zed"]
    assert _registered_entry(spec)["env"]["BINDERY_VAULT"] == str(config.vault)
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 0
    again = path.read_text(encoding="utf-8")
    # Count the key, not the string: on Windows the command is
    # `python.exe -m bindery`, so "bindery" also appears in args.
    assert len(re.findall(r'"bindery"\s*:', again)) == 1
    assert again == written


def test_install_into_kilo_jsonc(config, home):
    path = home / ".config" / "kilo" / "kilo.jsonc"
    path.parent.mkdir(parents=True)
    path.write_text(KILO, encoding="utf-8")

    assert main(["install", "kilo-code", "--write", "--vault", str(config.vault)]) == 0
    written = path.read_text(encoding="utf-8")
    assert "  // providers\n" in written
    entry = _strict(written)["mcp"]["bindery"]
    assert entry["type"] == "local" and entry["command"][-1] == "serve"
    assert _strict(written)["provider"] == {"x": {"options": {"url": "http://localhost:1234/v1"}}}


def test_reinstall_into_jsonc_inherits_index_boundaries(config, home):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{\n  // keep\n  "context_servers": {"bindery": {"command": "old", '
        '"args": ["--include", "work", "serve"], "env": {}},},\n}\n',
        encoding="utf-8",
    )
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 0
    entry = _strict(path.read_text(encoding="utf-8"))["context_servers"]["bindery"]
    assert entry["env"]["BINDERY_INCLUDE"] == "work"
    assert entry["args"][-3:] == ["--include", "work", "serve"]


def test_strict_json_is_still_rewritten_as_before(config, home):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"theme":"x"}', encoding="utf-8")
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 0
    written = path.read_text(encoding="utf-8")
    data = json.loads(written)
    assert written == json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    assert list(data) == ["theme", "context_servers"]


def test_a_non_object_container_in_jsonc_is_left_alone(config, home, capsys):
    path = home / ".config" / "zed" / "settings.json"
    path.parent.mkdir(parents=True)
    original = '{\n  // odd\n  "context_servers": [],\n}\n'
    path.write_text(original, encoding="utf-8")
    assert main(["install", "zed", "--write", "--vault", str(config.vault)]) == 1
    assert path.read_text(encoding="utf-8") == original
    assert "non-object" in capsys.readouterr().err


def test_crlf_files_get_crlf_lines():
    original = '{\r\n  // keep\r\n  "a": [1],\r\n}\r\n'
    for updated in (jsonc.set_member(original, ["b", "c"], {"d": 1}),
                    jsonc.append_item(original, ["a"], 2)):
        assert updated.startswith('{\r\n  // keep\r\n')
        assert "\n" not in updated.replace("\r\n", "")
    assert jsonc.loads(jsonc.append_item(original, ["a"], 2)) == {"a": [1, 2]}


def test_mixed_line_endings_are_left_as_they_are():
    original = '{\r\n  "a": 1\n}\n'
    updated = jsonc.set_member(original, ["b"], 2)
    assert updated.startswith('{\r\n  "a": 1')
    assert jsonc.loads(updated) == {"a": 1, "b": 2}
