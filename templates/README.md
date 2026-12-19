# Templates

Files to copy or merge into other programs' configuration. Bindery never
writes these for you, because each target file belongs to another program
and usually holds your own settings.

| File | Goes into | What it does |
| --- | --- | --- |
| `hooks/claude-code-settings.json` | `~/.claude/settings.json` (merge the `hooks.Stop` entry) | After every Claude Code turn, asks the Bindery daemon to sync now |
| `hooks/codex-config.toml` | `~/.codex/config.toml` (the `notify` line) | The same for Codex |
| `merge/settings.example.json` | `<state-dir>/settings.json` | Turns on stage two of automatic merging |
| `merge/llm-merge.py` | anywhere; referenced by `merge_command` | Lets any LLM CLI (claude, codex, gemini, ollama, ...) act as the merge tool |

The hooks only make syncing faster. Without them the daemon still notices the
changed files within a few seconds; with them it does not wait for the file
watcher's quiet period. See the README section "Sync daemon".
