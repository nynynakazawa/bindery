"""Every MCP client Bindery knows how to register with (design §8).

Data, not code: supporting another client that uses one of the known file
formats is one more ``Client(...)`` line. Only the formats themselves are
code (``cli._entry_for`` and friends).

Sources are in docs/agent-mcp-registry.md. The rule is the one that file
follows: a path is written here only when the client's own documentation
confirms it. When it does not, the client is listed with format ``manual``
and ``verified=False``: ``bindery install <id>`` prints the generic
``mcpServers`` JSON for the user to paste, and nothing is written to a
guessed location.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

#: Formats Bindery can write. ``manual`` means "print, do not write".
#:   mcpServers       {"mcpServers": {"bindery": {command, args, env}}}
#:   servers          {"servers": {"bindery": {"type": "stdio", ...}}}  (VS Code)
#:   copilot          mcpServers plus "type": "local" and "tools": ["*"]
#:   amp              {"amp.mcpServers": {...}}
#:   context_servers  {"context_servers": {...}}  (Zed)
#:   opencode         {"mcp": {"bindery": {"type": "local", "command": [...], "environment": {...}}}}
#:   toml             [mcp_servers.bindery] (Codex, Grok Build)
FORMATS = ("mcpServers", "servers", "copilot", "amp", "context_servers", "opencode", "toml", "manual")

MAJOR, OTHER = "major", "other"


@dataclass(frozen=True, slots=True)
class Client:
    id: str
    label: str
    group: str
    format: str
    #: User-scope config file per platform: keys "darwin", "linux", "win32"
    #: or "*" for all. Tokens: "~" home, "{APPDATA}", "{XDG_CONFIG}",
    #: "{ENV:NAME|default}" an environment variable with a fallback.
    paths: dict[str, str] = field(default_factory=dict)
    #: Project-scope file, relative to the working directory (``--local``).
    project_path: str | None = None
    executables: tuple[str, ...] = ()
    #: Files or directories whose presence means "installed" (same tokens).
    markers: tuple[str, ...] = ()
    verified: bool = True
    note: str = ""
    #: The five clients supported before the registry; vault discovery only
    #: trusts these, because their files are plain JSON/TOML Bindery wrote.
    core: bool = False


def _p(**paths: str) -> dict[str, str]:
    return {("*" if key == "all" else key): value for key, value in paths.items()}


_CODE_USER = _p(darwin="~/Library/Application Support/Code/User/mcp.json",
                linux="~/.config/Code/User/mcp.json",
                win32="{APPDATA}/Code/User/mcp.json")

REGISTRY: tuple[Client, ...] = (
    # ------------------------------------------------------------ core
    Client("claude", "Claude Code (app, CLI, and VS Code extension)", MAJOR, "mcpServers",
           _p(all="~/.claude.json"), ".mcp.json", ("claude",), ("~/.claude",), core=True),
    Client("antigravity", "Antigravity CLI", MAJOR, "mcpServers",
           _p(all="~/.gemini/config/mcp_config.json"), ".agents/mcp_config.json", ("agy",),
           ("~/.gemini/antigravity-cli",), core=True),
    Client("codex", "Codex (CLI, IDE extension, app)", MAJOR, "toml",
           _p(all="~/.codex/config.toml"), None, ("codex",), ("~/.codex",),
           note="Also covers the ChatGPT desktop app, which shares this file.", core=True),
    Client("vscode", "VS Code (Copilot agent mode)", MAJOR, "servers", _CODE_USER, None, (),
           ("@parent",), core=True,
           note="The default-profile path is the widely used one; the docs only name the profiles folder."),
    Client("cursor", "Cursor", MAJOR, "mcpServers", _p(all="~/.cursor/mcp.json"), None, (),
           ("~/.cursor",), core=True),
    # ------------------------------------------------------------ major
    Client("claude-desktop", "Claude Desktop", MAJOR, "mcpServers",
           _p(darwin="~/Library/Application Support/Claude/claude_desktop_config.json",
              linux="{XDG_CONFIG}/Claude/claude_desktop_config.json",
              win32="{APPDATA}/Claude/claude_desktop_config.json"),
           None, (), ("@parent",), note="Restart the app after registering."),
    Client("gemini-cli", "Gemini CLI", MAJOR, "mcpServers", _p(all="~/.gemini/settings.json"),
           ".gemini/settings.json", ("gemini",), ("~/.gemini/settings.json",)),
    Client("grok-build", "Grok Build (xAI CLI)", MAJOR, "toml", _p(all="~/.grok/config.toml"),
           ".grok/config.toml", (), ("~/.grok/config.toml",),
           note="Detected by its config file: the unofficial grok-cli installs an executable of the same name."),
    Client("devin", "Devin Desktop / Devin CLI (formerly Windsurf)", MAJOR, "mcpServers",
           _p(darwin="{XDG_CONFIG}/devin/mcp_config.json", linux="{XDG_CONFIG}/devin/mcp_config.json",
              win32="{APPDATA}/devin/mcp_config.json"),
           ".devin/mcp_config.json", ("devin",), ("@parent",)),
    Client("copilot-cli", "GitHub Copilot CLI", MAJOR, "copilot",
           _p(all="{ENV:COPILOT_HOME|~/.copilot}/mcp-config.json"), ".mcp.json", ("copilot",),
           ("{ENV:COPILOT_HOME|~/.copilot}",)),
    Client("kiro", "Kiro (IDE and kiro-cli)", MAJOR, "mcpServers", _p(all="~/.kiro/settings/mcp.json"),
           ".kiro/settings/mcp.json", ("kiro-cli",), ("~/.kiro",)),
    Client("amazon-q", "Amazon Q Developer (IDE plugin)", MAJOR, "mcpServers",
           _p(all="~/.aws/amazonq/mcp.json"), ".amazonq/mcp.json", (), ("~/.aws/amazonq",)),
    Client("junie", "JetBrains Junie", MAJOR, "mcpServers",
           _p(darwin="~/.junie/mcp/mcp.json", linux="~/.junie/mcp/mcp.json"), ".junie/mcp/mcp.json",
           ("junie",), ("~/.junie",), note="The Windows path is not documented; paste the JSON there."),
    Client("qwen-code", "Qwen Code", MAJOR, "mcpServers", _p(all="~/.qwen/settings.json"),
           ".qwen/settings.json", ("qwen",), ("~/.qwen",)),
    Client("amp", "Amp", MAJOR, "amp", _p(all="~/.config/amp/settings.json"), ".amp/settings.json",
           ("amp",), ("~/.config/amp",)),
    Client("warp", "Warp", MAJOR, "mcpServers", _p(all="~/.warp/.mcp.json"), ".warp/.mcp.json", (),
           ("~/.warp",)),
    Client("zed", "Zed", MAJOR, "context_servers",
           _p(darwin="{XDG_CONFIG}/zed/settings.json", linux="{XDG_CONFIG}/zed/settings.json",
              win32="{APPDATA}/Zed/settings.json"),
           None, (), ("@parent",),
           note="Zed's settings.json usually has comments; Bindery leaves such a file untouched and says so."),
    Client("factory-droid", "Factory Droid", MAJOR, "mcpServers", _p(all="~/.factory/mcp.json"),
           ".factory/mcp.json", ("droid",), ("~/.factory",)),
    Client("auggie", "Augment Code (Auggie CLI)", MAJOR, "mcpServers", _p(all="~/.augment/settings.json"),
           ".augment/settings.json", ("auggie",), ("~/.augment",)),
    Client("lm-studio", "LM Studio", MAJOR, "mcpServers", _p(all="~/.lmstudio/mcp.json"), None, (),
           ("~/.lmstudio",)),
    Client("kilo-code", "Kilo Code", MAJOR, "opencode",
           _p(darwin="{XDG_CONFIG}/kilo/kilo.jsonc", linux="{XDG_CONFIG}/kilo/kilo.jsonc"), "kilo.jsonc",
           ("kilo",), ("{XDG_CONFIG}/kilo",)),
    Client("cline", "Cline (CLI)", MAJOR, "mcpServers",
           _p(all="{ENV:CLINE_DIR|~/.cline}/data/settings/cline_mcp_settings.json"), None, ("cline",),
           ("{ENV:CLINE_DIR|~/.cline}",),
           note="This is the CLI's file. The VS Code extension's location is not documented; add it there by hand."),
    Client("continue", "Continue", MAJOR, "manual", {}, None, (), ("~/.continue",),
           note="Configured in YAML (~/.continue/config.yaml, a list under mcpServers); add the entry by hand."),
    Client("goose", "goose", MAJOR, "manual", {}, None, ("goose",), (),
           note="Configured in YAML (extensions: in config.yaml) or with `goose configure`."),
    Client("opencode", "OpenCode", MAJOR, "manual", {}, None, ("opencode",), (), verified=False,
           note="Config file location is unverified; use `opencode mcp add --global bindery -- <command>`."),
    Client("visual-studio", "Visual Studio 2022/2026", MAJOR, "manual", {}, None, (), (), verified=False,
           note="%USERPROFILE%\\.mcp.json uses the VS Code \"servers\" schema; the stdio form is unverified."),
    Client("jetbrains-ai-assistant", "JetBrains AI Assistant", MAJOR, "manual", {}, None, (), (),
           note="Settings | Tools | AI Assistant | Model Context Protocol: paste the JSON."),
    Client("trae", "Trae", MAJOR, "manual", {}, None, (), (), verified=False,
           note="Official documentation could not be read; paste the JSON in Trae's MCP settings."),
    # ------------------------------------------------------------ other ("その他のAI")
    Client("kimi-code", "Kimi Code CLI", OTHER, "mcpServers",
           _p(all="{ENV:KIMI_CODE_HOME|~/.kimi-code}/mcp.json"), ".kimi-code/mcp.json", ("kimi",),
           ("{ENV:KIMI_CODE_HOME|~/.kimi-code}",)),
    Client("openhands", "OpenHands CLI", OTHER, "mcpServers", _p(all="~/.openhands/mcp.json"), None,
           ("openhands",), ("~/.openhands",)),
    Client("ibm-bob", "IBM Bob", OTHER, "mcpServers", _p(all="~/.bob/settings/mcp.json"), ".bob/mcp.json",
           (), ("~/.bob",)),
    Client("tabnine", "Tabnine CLI", OTHER, "mcpServers", _p(all="~/.tabnine/agent/settings.json"),
           ".tabnine/agent/settings.json", ("tabnine",), ("~/.tabnine/agent",)),
    Client("anythingllm", "AnythingLLM Desktop", OTHER, "mcpServers",
           _p(darwin="~/Library/Application Support/anythingllm-desktop/storage/plugins/anythingllm_mcp_servers.json",
              linux="{XDG_CONFIG}/anythingllm-desktop/storage/plugins/anythingllm_mcp_servers.json",
              win32="{APPDATA}/anythingllm-desktop/storage/plugins/anythingllm_mcp_servers.json"),
           None, (), ("@parent",)),
    Client("crush", "Crush", OTHER, "manual", {}, None, ("crush",), (),
           note="crushrc line: mcp add bindery --command <command> --args ... --env BINDERY_CLIENT crush"),
    Client("mcphost", "MCPHost (Ollama host)", OTHER, "manual", {}, None, ("mcphost",), (),
           note="Archived project; ~/.mcphost.json accepts the mcpServers JSON."),
    Client("jan", "Jan", OTHER, "manual", {}, None, (), (), verified=False,
           note="mcp_config.json in Jan's data folder; the folder differs by OS and is unverified."),
    Client("boltai", "BoltAI", OTHER, "manual", {}, None, (), (), verified=False,
           note="~/.boltai/mcp.json; the top-level key is unverified. BoltAI can import from Claude Desktop."),
    Client("raycast", "Raycast AI", OTHER, "manual", {}, None, (), (), note="Use 'Import MCP Servers' with the JSON."),
    Client("cherry-studio", "Cherry Studio", OTHER, "manual", {}, None, (), (), note="Settings > MCP > import JSON."),
    Client("5ire", "5ire", OTHER, "manual", {}, None, (), (), note="Tools > New."),
    Client("msty", "Msty Studio", OTHER, "manual", {}, None, (), (), note="Toolbox > Add New Tool > JSON."),
    Client("mistral-vibe", "Mistral Vibe CLI", OTHER, "manual", {}, None, ("vibe",), (), verified=False,
           note="Use `vibe mcp add`; the config path is unverified."),
    Client("copilot-jetbrains", "GitHub Copilot for JetBrains / Xcode / Eclipse", OTHER, "manual", {}, None, (), (),
           verified=False, note="Open mcp.json from the plugin; use the \"servers\" schema without \"type\"."),
    Client("pearai", "PearAI", OTHER, "manual", {}, None, (), (), verified=False,
           note="No official MCP documentation found."),
    Client("muse", "Muse (Meta Muse Code)", OTHER, "manual", {}, None, ("muse",), (), verified=False,
           note="Official documentation could not be read."),
    Client("pi", "Pi coding agent", OTHER, "manual", {}, None, (), (), verified=False,
           note="~/.pi/agent/mcp.json is reported by third parties only."),
)

BY_ID: dict[str, Client] = {client.id: client for client in REGISTRY}


def get(client_id: str) -> Client | None:
    return BY_ID.get(canonical_id(client_id))


def canonical_id(client_id: str) -> str:
    """``codex:<account>`` (a codex-multi home) is the Codex client."""
    return client_id.split(":", 1)[0]


def permission_group(client_id: str) -> str:
    """The key permissions are stored under: a major client's id, or ``other``."""
    client = get(client_id)
    return client.id if client is not None and client.group == MAJOR else OTHER


def _platform_key() -> str:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform == "win32":
        return "win32"
    return "linux"


def expand(template: str) -> Path:
    home = Path.home()
    value = template
    while "{ENV:" in value:
        start = value.index("{ENV:")
        end = value.index("}", start)
        name, _, fallback = value[start + 5:end].partition("|")
        value = value[:start] + (os.environ.get(name, "").strip() or fallback) + value[end + 1:]
    appdata = os.environ.get("APPDATA", "").strip() or str(home / "AppData" / "Roaming")
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip() or str(home / ".config")
    value = value.replace("{APPDATA}", appdata).replace("{XDG_CONFIG}", xdg)
    if value == "~" or value.startswith("~/"):
        value = str(home) + value[1:]
    return Path(value)


def user_path(client: Client) -> Path | None:
    template = client.paths.get(_platform_key()) or client.paths.get("*")
    return expand(template) if template else None


def writable(client: Client) -> bool:
    return client.format != "manual" and user_path(client) is not None
