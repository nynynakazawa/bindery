# Bindery

**One shared memory for Claude Code, Codex, and Antigravity CLI.**

[日本語版 README](README.ja.md)

Bindery is an [MCP](https://modelcontextprotocol.io) server that gives your
coding agents a single, persistent knowledge base, **scoped to the project
you are in**. A decision written by one client can be found by another.
Notes that agents actually read get ranked higher and ones that stop
being read fade, so the memory sharpens with use. Your notes stay as plain
Markdown on disk, so Obsidian, `grep`, and `git` all keep working.

---

## Why this exists

Three problems, in the order people usually hit them.

**Every session starts from zero.** You re-explain the architecture, the
decisions you already made, and the two approaches you already rejected. That
re-explanation is pure token cost, paid again on every new terminal.

**Pointing an agent at a note folder does not scale.** Once a vault is large,
loading it is slow, and loading *part* of it means guessing which part. Past a
certain size the agent either runs out of context or reads the wrong files.

**Every agent keeps its own memory.** Claude Code and Codex each have native
memory files (`CLAUDE.md`, `AGENTS.md`, Codex Memories), but those do not cross
over. Work done in one is invisible to another unless they share a knowledge base.

**A memory that only stores is a filing cabinet.** Notes pile up, nothing is ever
consolidated, and nobody can tell which ones are earning their keep or what the
collection is missing.

Bindery answers all three with one idea: **keep the Markdown, replace the
loading.** Notes stay files. Retrieval becomes a search that returns matching
passages under a hard token budget, from an index all connected agents share.

---

## What it does

- **Shared across agents.** Both clients point at the same vault and therefore
  the same index. A note written by one is searchable by the other immediately.
- **Passage retrieval, not file loading.** Notes are split at Markdown headings.
  A match returns that section, not the whole document.
- **A hard token budget.** Every search response is capped (2,000 tokens by
  default). When matches do not fit, they are dropped and the response says so,
  so you can tell "nothing matched" from "too much matched".
- **Japanese and English out of the box.** Full-text search uses SQLite FTS5
  with the `trigram` tokenizer, which indexes CJK without a morphological
  analyser. Two-character queries (`認証`, `設計`) fall back to a substring scan,
  because trigram cannot represent them.
- **Obsidian-compatible.** `[[wiki links]]` become a navigable graph. The vault
  is only ever read and written as Markdown files.
- **It grows on its own.** Reading a search result is treated as evidence that
  it helped, and that reranks future results; notes that stop being read decay
  back down; questions that returned nothing are logged as knowledge gaps in the
  agents' own words. No model calls, no configuration, no curation required.
- **Project-scoped by default.** A decision made in one repository is not an
  answer about another. Searches cover the current project plus notes marked as
  applying everywhere, widening on request - or automatically, when the project
  has nothing to say.
- **You choose what is indexed.** Point it at an existing Obsidian vault and
  `--include` the directories that belong to work. Everything indexed can reach
  the model; nothing outside the boundary is read.
- **Journal, then graduate.** `memory_learn` appends what an agent learned to a
  daily journal. When a topic recurs across enough days, it is surfaced as ready
  to become a durable note of its own.
- **Automatic session records.** When a client disconnects, the server writes
  down what it observed by itself - the questions that came back empty, the
  notes that were touched. No model call, no agent cooperation required.
- **Measured, not asserted.** `bench/` scores retrieval on a corpus shaped like
  a coding agent's memory. Every default in this list is there because the
  numbers say it earns its place; see [bench/README.md](bench/README.md).
- **Consolidation, so growth does not become sprawl.** Near-duplicate passages and
  never-retrieved notes are detected automatically and reported by
  `memory_review`.
- **Hybrid retrieval, fixed.** Exact match, BM25 over the full-text index, and
  dense vectors, fused with Reciprocal Rank Fusion. Not a setting: keyword
  search scores zero on every paraphrase in the benchmark, semantic search
  loses exact identifiers and two-character Japanese outright, and fusing them
  beats both on every aggregate. The embedding model is local, multilingual,
  and downloaded once by `setup`.
- **Nothing forgotten because nobody wrote it down.** Finished sessions from
  every agent are imported as searchable episodes - reduced, never summarised,
  so no model call and no invented detail. What survives is what happened;
  hidden reasoning, telemetry, and successful command output do not.
- **Three layers, one search.** Durable notes state what is true, journal
  entries state what somebody concluded that day, episodes record what
  happened. You never pick between them: it is a prior on the ranking, so a
  written note outranks a transcript of working it out, and the transcript is
  still there when nothing better is.
- **Secrets are stripped from anything captured automatically.** Key material,
  provider tokens, anything named like a password, and `<private>` blocks -
  unconditionally, with no setting to turn it off.

## What it deliberately does not do

Cut on purpose, to keep the tool surface and the install small:

| Omitted | Why |
| --- | --- |
| Hosted cloud sync, team workspaces | Bindery does not run a hosted sync service. Encrypted sync to an opt-in Git remote is available for a remote you control. |
| Accounts, auth, multi-tenancy | Single-user tool. |
| LLM-based memory extraction | It would call a paid API on every write - the opposite of the goal. |
| Whole-codebase AST indexing | A different problem. Use a code-intelligence server alongside this. |
| Dashboards, web UI | Your editor is the UI. |
| Automatic merging or deletion of notes | Duplicates and stale notes are *detected* automatically, but acting on them needs judgment. Silently rewriting your notes is how a memory layer destroys what it was meant to protect. |
| Reasoning traces, formation metrics | Unproven value for the token cost they add. |

The tool surface is **eight tools**. That number is a design decision, not an
accident: tool schemas are sent to the model on every session, so every tool has
a standing token cost whether or not it is ever called. A test asserts the count,
so raising it is a deliberate act.

---

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/) (`brew install uv`).

```bash
git clone https://github.com/nynynakazawa/bindery.git && cd bindery
uv tool install .
```

That puts `bindery` on your PATH in its own isolated environment. `pipx install .`
does the same if you already use pipx.

Prefer these over `pip install -e .`. A bare `pip install` fails outright on a
Homebrew or system Python ([PEP 668](https://peps.python.org/pep-0668/)), and
inside a project `.venv` the `bindery` command exists only while that venv is
activated - which it is not when an agent launches the server. Use `pip` only
inside a virtualenv you manage yourself, and expect to point your agents at the
full path.

Reinstalling from a checkout needs `--reinstall`, not `--force`: with an
unchanged version number, `--force` reuses the cached build and you get the
old code.

`setup` downloads the embedding model on first run - about 220 MB, once, local,
no API calls and no per-query cost.

## Set up

**Use `setup --write`.** It is the recommended path and the only one that
completes every step - indexing the vault, configuring every agent it finds, and
installing the agent instructions without which nothing is ever recorded.

```bash
export BINDERY_VAULT="$HOME/Obsidian/MyVault"   # an existing Obsidian vault works as-is

bindery setup            # preview: lists every file it would touch
bindery setup --write    # do it
```

That is the whole installation. `setup --write` fetches the embedding model,
indexes the vault, records which sessions already exist so that none of your
history is ingested, configures every agent it finds, registers the Claude Code
and Codex hooks that sync after each turn (see [Agent Stop hooks](#agent-stop-hooks)),
installs the agent instructions, and then proves it works by writing a note and searching for it:

```
checking:
  write and retrieve   ok
  semantic search      fastembed
  vector index         sqlite-vec
  agents configured    claude, codex, cursor, vscode
  indexed              1,284 note(s), 4,102 passage(s)

Bindery is ready. Memory will now maintain itself.
```

Re-running it changes nothing that is already correct.

### Choosing what gets indexed

If your vault holds more than work notes - a diary, client material, anything
personal - draw the boundary before the first index. Everything indexed can come
back from a search and land in an agent's context, which for a hosted model
means leaving the machine.

```bash
bindery setup --write --include projects --include engineering
```

`--include` is an allowlist: name a directory and nothing outside it is read,
by search, by `memory_read`, or by anything else. `--exclude` removes a subtree
from an otherwise whole vault. Both take vault-relative paths and match on path
segments, so `--exclude private` does not also cover `private-api-notes.md`.
`bindery status` prints the boundary currently in force.

### Projects

A decision made in one repository is not an answer about another, so notes carry
the project they belong to and searches default to the current one plus notes
marked as applying everywhere.

Which project a directory belongs to is resolved in this order:

| | Source | |
| --- | --- | --- |
| 1 | `BINDERY_PROJECT` | explicit, for one process |
| 2 | a `.bindery-project` file, found by walking up | explicit, travels with the repository |
| 3 | the workspace registry | explicit, central, adds nothing to your trees |
| 4 | the git remote, or the repository root | inferred |
| 5 | the directory's own name | inferred, last resort |

Inference alone is not enough once directories nest. `~/work/Product` and
`~/work/Product/Sales` are one project, but the second is often its own git
repository, so it would be called "Sales" - a name that says nothing about what
it is the sales of, and a memory that cannot see the decisions recorded one
level up. So name the boundary once:

```bash
bindery project add Product ~/work/Product   # everything beneath it, including Sales
bindery project list                          # what is registered, and what you are in now
bindery project which ~/work/Product/Sales    # and why
```

Add `--marker` to also write a `.bindery-project` file, so the name travels
with the repository instead of living only on this machine.

A home directory is deliberately no project at all. Naming it after itself
produces a project that matches nothing, and every search from there - which is
where a desktop app starts - would report an empty project and silently widen.

Notes get their project from front matter if they have it, and from their
top-level folder otherwise - so a vault already organised one folder per project
works with no metadata at all. Anything written through `memory_write` or
`memory_learn` records the project automatically; pass `project=""` for
knowledge that is true everywhere.

Narrowing never costs you an answer. When the current project has nothing to
say, the search widens by itself and says so; when it answers but other projects
also match, the result says how many; and every passage is labelled with where
it came from.

`setup` previews by default rather than acting, because its last step appends to
the agent policy files in your home directory - long, hand-maintained files worth
looking at before something edits them. Existing files are backed up, never
replaced, and re-running changes nothing.

<details>
<summary>Doing it by hand instead</summary>

The individual commands below are what `setup --write` runs for you. Reach for
them when you want one piece on its own - a different scope, one agent only, or
the instruction block pasted somewhere of your choosing. Otherwise skip to
[Tools](#tools).

</details>

## Connect your agents

No single client is the primary one. `install` with no argument emits the
configuration for every supported client and tells you which it can see:

```bash
bindery install              # print config for all clients
bindery install --write      # apply it (backs up first, never clobbers
                                  # servers you already configured)
bindery install antigravity # or just Antigravity CLI
```

For reference, here are examples of the forms it produces:

```jsonc
// Claude Code - .mcp.json
{ "mcpServers": { "bindery": {
    "command": "bindery", "args": ["serve"],
    "env": { "BINDERY_VAULT": "/Users/you/Obsidian/MyVault" } } } }
```

```toml
# Codex - ~/.codex/config.toml
[mcp_servers.bindery]
command = "bindery"
args = ["serve"]

[mcp_servers.bindery.env]
BINDERY_VAULT = "/Users/you/Obsidian/MyVault"
```

```jsonc
// Antigravity CLI - ~/.gemini/config/mcp_config.json
{ "mcpServers": { "bindery": {
    "command": "bindery", "args": ["serve"],
    "env": { "BINDERY_VAULT": "/Users/you/Obsidian/MyVault" } } } }
```

With `--local`, Antigravity CLI uses `.agents/mcp_config.json` in the project.

For Antigravity CLI, `install` writes the Vault and environment-backed index
boundaries into both the server arguments and its environment. It also writes
the project scope as an explicit `--project` argument, so `--include`,
`--exclude`, and project scope remain in force even when the client does not
pass the environment through unchanged. Confirm the registration with:

```bash
agy mcp list
```

The configuration paths above were checked with agy 1.4.2 and agy 1.5.13.
At project scope, Antigravity also reads the existing `AGENTS.md`, so the
project instruction block written by `bindery prompt --write` applies there.

**Point every client at the same `BINDERY_VAULT`.** That single shared value
is what makes the memory shared - the index location is derived from it.

## Teach the agents to use it

This step is not optional, and it is the one people skip.

An MCP server can only answer calls. It cannot make an agent record anything,
so nothing is written unless the agent decides to write it. These instructions
are that decision:

```bash
bindery prompt --global --write   # also writes ~/.gemini/GEMINI.md when ~/.gemini exists
bindery prompt --write            # or just this project's CLAUDE.md / AGENTS.md
bindery prompt                    # or print, and paste where you like
```

Prefer `--global`. A vault shared across projects needs instructions that are
shared across projects too; installing per project means repeating the step in
every checkout and forgetting it in most of them, and an agent that was never
told to record anything records nothing.

The block is client-neutral and identical in both files.

Note that `install` does **not** do this step. Configuring the server and
teaching the agents to use it are separate things, and only the second one
determines whether anything is ever written down.

---

## What gets remembered

Three layers, written to different places and searched together.

| | Written by | Where | Weight |
| --- | --- | --- | ---: |
| **Durable** | `memory_write`, or you, in Obsidian | anywhere in the vault | 1.00 |
| **Journal** | `memory_learn` | `journal/<project>/<date>.md` | 0.90 |
| **Episode** | imported automatically from finished sessions | `journal/episodes/<project>/` | 0.65 |

You never choose between them. A search covers all three, and the weights make
a note somebody wrote outrank a transcript of them working it out - while
leaving the transcript there for when nothing better exists.

Episodes are what stops `memory_learn` being the single point of failure. An
agent that forgets to record something still leaves a transcript, and finished
transcripts are imported at the next server start - so a Claude session that
ended overnight is searchable from Codex in the morning, with no daemon and no
editor hook.

They are **reduced, not summarised**. Nothing calls a model: a summary is a
second thing that can be wrong, and it discards the detail that turns out to
matter. What is thrown away is what was never knowledge - hidden reasoning,
telemetry, protocol noise, dependency paths, and command output that reported
success. Failures and test results are kept verbatim. In practice a 33 MB
transcript becomes about 15 KB.

Two rules make this safe to leave on:

- **Your history is not ingested.** `setup` records every session that already
  exists and imports only what finishes afterwards.
- **Secrets are stripped unconditionally.** Key material, provider tokens,
  anything named like a password, long encoded blobs, and `<private>…</private>`
  blocks. There is no setting to turn it off, because redaction that is
  occasionally too eager loses a word from an old transcript, and redaction
  that is too permissive publishes a credential.

Set `BINDERY_EPISODES=0` to turn capture off entirely.

## Tools

| Tool | Purpose |
| --- | --- |
| `memory_search` | Search and return matching passages under a token budget. Takes `scope`: `project` (default), `global`, or `all`. |
| `memory_read` | Read one note in full, truncated at the budget. |
| `memory_write` | Create or overwrite a note and index it immediately. |
| `memory_learn` | Record what this session learned into today's journal. |
| `memory_review` | Gaps, load-bearing notes, duplicates, stale notes, promotion candidates. |
| `memory_links` | Outgoing and incoming `[[wiki links]]` for a note. |
| `memory_status` | Vault path, index size, current project, index boundary, semantic search state. |
| `memory_reindex` | Rescan the vault after external edits. |

A prompt that works well in `CLAUDE.md` and `AGENTS.md`:

> Before starting work, call `memory_search` for relevant prior decisions.
> Whenever you learn something the next session would otherwise have to
> rediscover - a decision, a constraint, a dead end, a fix that worked - record
> it with `memory_learn` and tag the topic.
> Use `memory_write` for durable reference notes.

`memory_learn` is what closes the loop. Searching alone teaches the ranking what
matters, but only writing adds knowledge - and **`memory_learn` is never called
automatically**. No threshold triggers it; MCP servers cannot initiate anything.
The instructions installed by `bindery prompt` are the entire mechanism,
which is why that step matters more than it looks.

What *is* automatic is the session record described below - but it captures
activity, not insight.

## CLI

```bash
bindery project list             # which directories belong to which project
bindery serve                    # MCP server on stdio (what agents launch)
bindery index [--force] [--embed]
bindery search "認証方式" [--limit N] [--max-tokens N] [--json]
bindery status                   # exits non-zero when something is wrong
bindery setup [--write]          # everything below, in one pass
bindery review [--json] [--min-count N]
bindery install [claude|codex] [--write]
bindery prompt [--write] [--global]
bindery status --json             # one JSON object for Bindery.app
bindery clients --json            # detected clients and live connections
bindery clients list --json       # every known client and its permissions
bindery clients set codex write off --json   # turn one tool off for one client (or "other")
bindery notes list|show <path>|write <path> --json   # read and write notes (write: stdin)
bindery daemon [--json]           # keep the vault in sync in the foreground
bindery sync --now [--wait]       # sync now (asks the daemon if one is running)
bindery sync install --mode daemon --write   # start the daemon at login instead of a timer
bindery sync init --remote <URL>  # preview an encrypted remote
bindery sync init --remote <URL> --write
bindery sync                      # one encrypted sync run
bindery sync status --json
bindery sync init --remote <URL> --key-store file --write
bindery sync pair <ssh-host> --remote-key-store file
bindery sync install --interval 300 --write
bindery sync uninstall --write
```

When a sync operation fails with `--json`, stdout remains one JSON status object,
the `error` field contains the cause, and the command keeps its non-zero exit
code. A one-line summary is also written to stderr; key material is omitted.

`review` is the one to run every few weeks. It answers: what did the agents keep
asking that I never wrote down, which notes are doing the work, and what has
turned into clutter.

## Encrypted vault sync

Bindery can synchronise one Vault between machines through a Git remote that you
control. The Vault itself is never a Git working tree. Bindery keeps the local
transport repository under `~/.bindery/sync/<vault-key>/repo`; its Git objects
contain only `format.json`, `manifest.enc`, and AES-GCM ciphertext blobs named
by HMAC-derived identifiers.

The remote must be an SSH URL, scp-style destination, `file://` URL, or absolute
local path. Passwords, `ext::`, HTTP remotes, and public hosts such as GitHub,
GitLab, and Bitbucket are refused unless `--allow-public-host` is supplied.
For a private Mac mini on Tailscale, create a bare repository on that machine,
then run `sync init` and `sync` on the first Vault. On the second machine,
`sync pair <ssh-host>` sends the key, remote URL, and trust checkpoint over SSH
standard input, so it can start syncing without `sync init`. Run one sync on
each machine.

```bash
git init --bare ~/bindery-sync/zawabooks.git       # on the private host
bindery sync init --remote nakazawaserver:bindery-sync/zawabooks.git --write
bindery sync
bindery sync pair nakazawaserver --replace         # on the first machine
bindery sync                                            # on the paired machine
```

The master key is 32 random bytes. Bindery derives separate AES-256-GCM,
HMAC-name, and key-ID keys with HKDF-SHA256. `--key-store auto` is the default
and can also be set with `BINDERY_KEY_STORE`. On macOS it tries the Keychain
under service `bindery-sync`; if a non-interactive session receives
"User interaction is not allowed" it falls back to a `0600` file in the state
directory. `--key-store keychain` or `--key-store file` selects one explicitly.
The selected store is recorded as `key_store` in sync state and status; the key
itself is never written to state JSON. `sync pair --remote-key-store` selects
the store requested on the peer, including when the peer runs `accept-key` from
a scheduler or an SSH session. Only macOS uses a key store. On Linux and
Windows, `auto` keeps the key in a file in the state directory; on Windows
`0600` has no effect, so the file is as private as the user profile's access
control makes it. `sync status --json` reports what protects the key as
`key_protection`.

File storage is on the same device as the plaintext Vault. The protected target
does not change: the remote and its backups remain the data that the encryption
is intended to protect. Device backups include the key when they include the
state directory, so protect those backups accordingly. The key never enters
Git, the Vault, logs, or process arguments. `bindery sync key export` prints a
recovery string with a warning; store it in a password manager. Losing the key
leaves each local plaintext Vault intact, but makes the remote ciphertext
unreadable.

The manifest is encrypted too. It records relative paths, object IDs, SHA-256
hashes, byte sizes, and the machine label that last wrote a file. Each
manifest has a monotonic generation and a `previous_hash` link. Bindery follows
authenticated manifests back to the accepted checkpoint; Git parent links are
not used as trust evidence.
AES-GCM authentication failures, generation rollback, disconnected history,
unsafe paths, and non-Markdown conflicts stop the run as `blocked`. Markdown
conflicts keep both versions under a deterministic `.conflict-<sha12>.md` name;
the content hash decides which version remains at the original path. Generated
conflict copies are three-way targets too. If the same plan updates such a copy,
the existing bytes are retained under that copy's own deterministic
`.conflict-<sha12>.md` name. The
machine registry is `.bindery-sync/machines.json`, and a reused label with a
different machine ID is blocked.

If the remote manifest still tracks a path that is now outside the configured
boundary, sync stops and names the path. Remove it deliberately after checking
that the deletion should propagate to every machine; Bindery never silently
untracks it.

To behave the same on macOS, Linux and Windows, what goes to the remote has one
form. Markdown line endings are compared and sent as LF, so a Windows editor
saving a note with CRLF is neither a change nor a conflict, and the note on
disk is not rewritten; files written by sync use LF. A file name that is not
NFC (for example, copied from an old HFS+ volume) is renamed to NFC when no
file already has that name and listed in `normalized_paths`; when one does,
sync stops and names both. Two paths that differ only in case also stop the
sync. Names Windows cannot hold, such as `a:b.md` or `con.md`, are listed in
`unportable_paths`; a Windows machine neither writes nor deletes them and
keeps them in the shared manifest. A POSIX file name containing `\` is not
synced and is listed in `skipped_paths`.

This protects note contents and path names in the remote and in transit from a
remote observer or a tampered remote. It does not protect a machine that has
both the plaintext Vault and the key. Git still reveals commit count and order,
file count, ciphertext sizes, and update frequency. The regular-expression
secret detector can miss short or unknown credential formats. By default,
Bindery syncs Markdown notes that contain suspected secrets and lists them in
`sync status --json`. The remote stores ciphertext, and paired devices receive
the notes as plaintext in their Vaults. To hold local changes that contain
suspected secrets, run `bindery sync --hold-secrets` or set
`BINDERY_SYNC_HOLD_SECRETS=1`. Notes received from the remote are still applied
and flagged.

The transaction is stored with encrypted object references, so a stopped apply
can resume without putting plaintext in state. Conflict copies are written
before the primary path, and an apply hash mismatch discards the plan and
rescans up to three times in one run. Encryption counts are tracked per key ID
and increment only for actual encryption calls.

The scheduler is opt-in and defaults to a dry run. `sync install --write`
creates a user LaunchAgent on macOS, a systemd user service and timer on
Linux, or a Task Scheduler task `Bindery\Sync-<key>` on Windows (runs while
the user is logged on, through `pythonw.exe` so no console window opens).
Windows refuses paths containing `%`, which Task Scheduler would expand. Use `sync install --write --hold-secrets` or set
`BINDERY_SYNC_HOLD_SECRETS=1` at installation to enable holding in scheduled runs.
Before creating a new key, `sync rekey --write` fetches and completes a
normal sync, including merge, apply, and push. It checks that local and remote
HEADs match, then uses a force-with-lease push for the new root. If a peer
changes the remote HEAD while the root is being built, the push is rejected and
the old key remains active. The old key and local transport repository are
archived instead of deleted.
Rekeying requires pairing every machine again. Old Git objects can remain readable with the old key through reflogs,
unreachable objects, and backups. Removing them requires a separate remote
maintenance step such as `git reflog expire --expire=now --all && git gc
--prune=now`; remote backups must be removed separately.

## Sync daemon

`bindery daemon` keeps one vault in sync while it runs, replacing the periodic
timer:

- it watches the vault and syncs 2 seconds after edits stop (at most 10 seconds
  after the first one, even while an agent keeps writing);
- every 30-60 seconds it asks the remote for its latest commit with
  `git ls-remote`, which transfers no notes, and syncs when it changed;
- every 30 minutes it runs a full sync regardless.

Only one daemon runs per vault; a second one exits with status 3. With
`--json` it prints one JSON event per line and stops when its standard input
closes, which is how Bindery.app runs it. `bindery sync status --json` reports
it under `daemon`.

To start it at login and restart it if it fails, install it instead of the
timer (this removes the timer for the same vault, and the reverse):

```bash
bindery sync install --mode daemon --write    # launchd / systemd user service / Task Scheduler
```

`bindery sync --now` asks a running daemon to sync and returns at once
(`--wait` waits for the result); without a daemon it syncs in place.

### Agent Stop hooks

Optional: syncing right after each agent turn, without waiting for the file
watcher. `bindery setup --write` registers them; to do only this step:

```bash
bindery install --hooks            # show what would change
bindery install --hooks --write    # apply
```

- Claude Code: adds a `hooks.Stop` entry running `bindery hook claude` to
  `~/.claude/settings.json` (`$CLAUDE_CONFIG_DIR/settings.json` when
  `CLAUDE_CONFIG_DIR` is set). Your other hooks and settings (and comments) stay,
  and a second run adds nothing.
- Codex: adds `notify = ["bindery", "hook", "codex"]` above the first table of
  `~/.codex/config.toml` and of each `~/.codex-homes/*/config.toml`. Codex
  allows one `notify`; if a file already has one that is not Bindery's, it is
  left alone and reported - call `bindery hook codex` from your program.

Bindery writes the full path of the `bindery` it runs from, so the hooks work
even when `bindery` is not on the agent's PATH. Files that cannot be parsed are
reported and left untouched. To edit by hand instead, see
[`templates/hooks/`](templates/hooks/).

`bindery hook` ignores the arguments the agent adds, never reads stdin, and
always exits 0, so a sync problem can never stop an agent from finishing.

### Leases: who is writing a note

When an agent writes a note with `memory_write`, it takes a ten-minute lease
on it, renewed while it keeps writing. Another agent - on this machine or, after
the next sync, on another one - is told `lease_held` with the holder and expiry
instead of overwriting it. `memory_learn` never takes a lease, so agents can
record to the same journal at once. If a note is edited directly (an editor, a
tool that bypasses Bindery) while someone else holds its lease, the edit stays
on disk but is not sent until the lease ends; `sync status` lists it in
`lease_deferred_paths`.

### Automatic merging

When two machines changed the same note, Bindery first tries a three-way merge
(`git merge-file`) against the version both last agreed on. Edits to different
parts of the note merge without a conflict copy. What overlaps is kept as two
versions, as before.

Optionally, a command of your choice can then merge what is left. Put it in
`<state-dir>/settings.json` (default `~/.bindery/settings.json`) as an argv
array; `{base}`, `{local}`, `{remote}`, `{output}` and `{path}` are replaced,
and no shell is involved:

```json
{"merge_command": ["python3", "/path/to/templates/merge/llm-merge.py",
                   "{base}", "{local}", "{remote}", "{output}", "{path}", "--", "claude", "-p"],
 "merge_timeout_seconds": 120}
```

[`templates/merge/llm-merge.py`](templates/merge/llm-merge.py) turns any LLM
CLI (`claude -p`, `codex exec --skip-git-repo-check`, `gemini -p`,
`ollama run <model>`) into a merge command. Codex needs `--skip-git-repo-check`
because the command runs in a temporary directory, not a trusted Git repository;
without it `codex exec` stops with "Not inside a trusted directory". **The full text of both versions is passed to that command**, and to
its service if it is a cloud model. The result is used only if it has no
conflict markers, keeps the front matter intact, is not empty or oversized, and
adds no secret-like text; otherwise both versions stay and the failure is listed
in `merge_failures`. Notes with secret-like content are never merged
automatically. If the command reports that it needs to log in again, Bindery
shows `merge_auth_required` and stops calling it for an hour or until the
setting changes.

### Clients and permissions

`bindery install` knows the MCP clients listed in
[docs/agent-mcp-registry.md](docs/agent-mcp-registry.md): Claude Code and
Desktop, Codex, Antigravity, Gemini CLI, Cursor, VS Code, Copilot CLI, Devin,
Kiro, Junie, Qwen Code, Amp, Warp, Zed, OpenCode, Kilo Code, Cline, Trae,
Mistral Vibe, Jan, 5ire, and more. `bindery install <id> --write`
writes that client's file in its own format - including JSON with comments, such
as Zed's `settings.json`, whose comments and other settings are kept, and TOML or
list-shaped server tables (Mistral Vibe, the community Grok CLI), where only
Bindery's own entry is replaced; clients whose configuration Bindery
cannot write safely (YAML files, settings only in the app, or details that could
not be confirmed) get the JSON to paste instead. Every registration sets
`BINDERY_CLIENT=<id>` so the server knows who is calling.

Each tool (`search read write learn review links reindex status`) can be turned
off per client. In Connections, expand the undetected section to see clients that Bindery did not find.
The GUI uses `permission_clients` in the JSON response to group desktop, CLI and editor permissions by product.

Each variant inherits its previous settings. The example disables writes across Codex and then allows them for the CLI alone.
Setting the same tool on the parent again clears its individual overrides.
If multiple variants share a registration and Bindery cannot distinguish them, all candidates must allow the tool.
Unidentified clients and those without individual controls share the `other` setting.

```bash
bindery clients list --json
bindery clients set codex write off --json
bindery clients set codex-cli write on --json
bindery clients set other learn off --json
```

The server refuses a turned-off tool on every call, takes effect without a
restart, and also hides it from the tool list. Settings live in
`<state-dir>/permissions.json` and are not synced.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `BINDERY_VAULT` | `./memory` | Directory of Markdown notes. |
| `BINDERY_STATE_DIR` | `~/.bindery` | Where the index lives. |
| `BINDERY_KEY_STORE` | `auto` | Sync key storage: `auto`, `keychain`, or `file`. |
| `BINDERY_MAX_TOKENS` | `2000` | Default search response cap. |
| `BINDERY_LIMIT` | `8` | Default passages per search. |
| `BINDERY_CHUNK_TOKENS` | `400` | Target passage size. |
| `BINDERY_SEMANTIC` | on | Set to `0` to force keyword-only. |
| `BINDERY_FASTEMBED_CACHE_DIR` | per-user cache | Where the embedding model is kept. Defaults to `$XDG_CACHE_HOME/bindery/fastembed` (`~/.cache/...`), `~/Library/Caches/bindery/fastembed` on macOS, `%LOCALAPPDATA%\bindery\fastembed` on Windows; fastembed's own `FASTEMBED_CACHE_PATH` is honoured when this is unset. |
| `BINDERY_AUTOCAPTURE` | on | Set to `0` to stop writing session records. |
| `BINDERY_INCLUDE` | unset | Comma-separated directories to index, to the exclusion of all others. |
| `BINDERY_EXCLUDE` | unset | Comma-separated directories never to index. |
| `BINDERY_PROJECT` | detected | Name of the codebase these searches are about. Empty disables scoping. |
| `BINDERY_EPISODES` | on | Set to `0` to stop importing finished sessions. |

`bindery install` writes to every client it finds:

| Client | File |
| --- | --- |
| Claude Code — app, CLI, and VS Code extension | `~/.claude.json` (inside `$CLAUDE_CONFIG_DIR` when set) |
| Codex — CLI, IDE extension, app | `~/.codex/config.toml` |
| Codex, per-account (`codex-multi`) | `~/.codex-homes/<account>/config.toml` |
| Antigravity CLI | `~/.gemini/config/mcp_config.json` (or `.agents/mcp_config.json` per project) |
| VS Code, Copilot agent mode | `~/Library/Application Support/Code/User/mcp.json` |
| Cursor | `~/.cursor/mcp.json` |

Every one of them has to be pointed at the same vault, or the agents that were
missed start each session with nothing. Per-account Codex homes are the easiest
to overlook: a server registered in `~/.codex` is invisible from all of them.

Growth tuning lives in `growth.py` as named constants - `USAGE_HALF_LIFE_DAYS`,
`USAGE_BOOST_WEIGHT`, `DUPLICATE_THRESHOLD`, `STALE_AFTER_DAYS`,
`PROMOTION_MIN_ENTRIES`. They are deliberately not environment variables: they
change retrieval behaviour and should be changed with a test run, not a shell
export.

---

## How it works

```
Obsidian / your editor          Claude Code            Codex
        |                            |                   |
        | edits .md                  |  MCP stdio        |  MCP stdio
        v                            v                   v
   ┌─────────────┐            ┌──────────────────────────────┐
   │   Vault     │  scan  ->  │   Bindery MCP server    │
   │  *.md files │            │  chunk / index / retrieve    │
   └─────────────┘            └──────────────┬───────────────┘
   source of truth                           │
                                             v
                                 ┌───────────────────────┐
                                 │ SQLite (WAL)          │
                                 │  FTS5 trigram + BM25  │
                                 │  vectors (optional)   │
                                 └───────────────────────┘
```

**Markdown is the source of truth.** The database is a derived index. Delete it
and it rebuilds; your notes are never trapped inside it.

**Chunking is where the savings come from.** A retrieval system that returns
whole notes will hand an agent a 4,000-token document because one sentence
matched. Returning the matching section instead is the difference between a
memory layer that pays for itself and one that costs more than it saves.

**Two rankings, fused.** BM25 over the trigram index, and - when embeddings are
installed - cosine similarity over chunk vectors. They are combined with
Reciprocal Rank Fusion, which needs no score calibration between two metrics
living on different scales.

**Incremental by content hash.** A file that is touched but not edited costs
nothing to rescan. The server also rescans on startup, so edits made in Obsidian
while no agent was running are picked up automatically.

**Concurrency.** SQLite in WAL mode with a busy timeout, so connected agents can hold
the index open at once.

### The growth loop

```
   search ──> what was asked, and what answered it ──┐
      ^                                              │
      │                                              v
   ranking <── usage weight (frequency x recency) <── telemetry
      ^                                              │
      │                                              v
   retrieval quality                        review: gaps, duplicates,
                                            stale notes, promotions
```

**Being read is the signal - being shown is not.** This distinction is the
whole design. Counting "appeared in results" as usefulness is a loop with no
ground truth in it: a note ranks third, so it is shown, so it scores, so it
ranks higher, so it is shown more. Whether it ever answered anything never
enters into it. So appearing in results is recorded as an *impression*, which
changes no ranking, and only an agent following a result through to
`memory_read` counts as use. `memory_review` reports notes that are shown
constantly and never opened, which the old loop would have promoted instead of
flagged.

To be plain about what this is: a note's weight is `log(reads)` times an
exponential recency decay with a 30-day half-life, and the boost is capped at
25%. That is popularity-and-recency reranking on a confirmed signal, not a
learned model. History may break ties; it must never outrank a content match.

**Usage is keyed by note path, not chunk id.** Chunk ids are rebuilt on every
reindex; keying on them would erase everything the system had learned each time
a file was edited.

**Misses are recorded too.** A query that returns nothing is the clearest
statement the system ever gets about what it is missing, phrased by the agent
that wanted it. Repeats of the same miss become `knowledge_gaps`.

**Automatic capture has a threshold, and it is deliberately strict.** When a
client disconnects, the server writes a record to `journal/sessions/` only if
the session produced at least `AUTO_CAPTURE_MIN_SIGNALS` (2) *signals*. A signal
is an unanswered question, a note written, or a learning recorded - never a
successful search, because a session that found everything it needed taught the
system nothing. Sessions below the threshold write nothing at all, which is what
keeps routine lookups from filling the vault.

**Session records are written but never indexed.** This looks like an
inconsistency and is the opposite. Those records list the questions a session
could *not* answer. Index them and the record of a missing answer starts
matching the very query it was written about, so the second time anyone asks,
the gap looks answered and quietly disappears from `memory_review` - broken
precisely because it had been detected once. A note saying "nobody knew X" must
never be retrievable as an answer about X. Gaps live in the queries table, which
nothing written into the vault can contaminate.

**Consolidation stops at detection.** Near-duplicates are found with bottom-k
shingle sketches and scored by *containment* rather than Jaccard, because the
redundancy that matters usually looks like one passage being another plus a
sentence - an asymmetry Jaccard punishes and containment reports correctly.
Candidate pairs come from an inverted index over sketch values, which keeps the
comparison well clear of quadratic.

## Tests

```bash
pip install -e '.[dev]'
pytest
```

## License

Apache-2.0. See [LICENSE](LICENSE).

Bindery is a clean-room implementation. [NOTICE](NOTICE) records the
projects whose designs informed it - Memorix, codebase-memory-mcp, mem0,
Basic Memory, and ByteRover/Cipher - and states explicitly that no code from any
of them is included. In particular, no code was taken from Basic Memory
(AGPL-3.0) or ByteRover/Cipher (Elastic License 2.0), so this project is neither
a derivative work of the former nor subject to the latter's restrictions.
