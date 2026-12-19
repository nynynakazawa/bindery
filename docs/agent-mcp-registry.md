# MCP 対応エージェント／クライアントの登録方法一覧

調査日: 2026-12-19（文書調査）、2026-12-20（実機確認）。一次情報（公式ドキュメント、公式リポジトリの README・ソース、実際にインストールしたクライアントの挙動）で確認できた事実だけを「確認済み」としています。
第三者記事にしか載っていない情報は「未確認」と書き、推測では埋めていません。
未確認のクライアントへの登録は、汎用の `mcpServers` JSON（後述の「汎用形式」）に寄せる前提です。

### 実機確認の方法（2026-12-20）

- 環境: macOS の Mac mini 1台。無料で入手できるものだけを入れました（BoltAI は無料試用）。
- CLI（OpenCode、Pi、Muse Code、Mistral Vibe、Grok CLI コミュニティ版、Claude Code）は `/tmp` 配下に入れ、`HOME`（と `XDG_CONFIG_HOME`、各ツールのインストール先の環境変数）を空の一時ディレクトリに向けて実行しました。各ツール自身の `mcp add` を実行し、作られたファイルのパスと中身を読んでいます。
- GUI アプリ（Trae、VS Code、Jan、BoltAI、5ire、Cherry Studio、Msty、Raycast、Postman）は `/Applications` ではなく作業用ディレクトリにコピーし、可能なものはユーザーデータのディレクトリを分けて短時間起動しました。作られた設定ファイルを読み、必要ならアプリに同梱のソース（JavaScript バンドル、バイナリ内の文字列）でどのキーを読むかを確かめています。5ire では、この形で手書きしたファイルがアプリの再起動後も上書きされずに残ることを確かめました（UI に表示されるかまでは記録していません）。
- 入手できなかったもの（PearAI の macOS 版）や、プラグインの zip だけを調べたもの（Copilot for JetBrains）は、ソースで確認したと明記しています。
- 本文の [実機] は、この方法で確かめた項目です。[C] は公式文書・公式ソースで確認した項目です。

## 要約

| 区分 | 件数 | 内訳 |
|---|---:|---|
| 確認済み（設定ファイルの場所と形式の両方を公式か実機で確認） | 43 | Claude Code, Claude Desktop, Codex, ChatGPT desktop, Antigravity, Gemini CLI, Cursor, Grok Build, Devin Desktop/CLI（旧 Windsurf）, VS Code, Copilot CLI, Kilo Code, Continue, Zed, Junie, Kiro, Amazon Q（IDE）, Kimi Code, Qwen Code, Goose, Crush, Amp, Warp, LM Studio, mcphost, OpenHands, Factory Droid, Auggie, AnythingLLM, IBM Bob, **OpenCode, Pi, Muse Code, Mistral Vibe, Grok CLI コミュニティ版, Trae, Cline（CLI と拡張）, Tabnine（CLI と IDE）, Jan, BoltAI, 5ire, Copilot for JetBrains（ソース確認）, PearAI（ソース確認、macOS 未インストール）** |
| 一部未確認（形式は確認済み、パスか細部が未確認） | 2 | Visual Studio（stdio の書き方）, Copilot for Xcode / Eclipse（パス） |
| UI のみ（書き込める設定ファイルがない） | 5 | JetBrains AI Assistant, Raycast, Cherry Studio, Msty, Postman（Raycast・Cherry Studio・Msty・Postman は実機で確認） |
| 未確認（公式情報を取得できなかった） | 1 | Sourcegraph Cody |
| MCP 非対応・ローカル stdio 非対応・終了・対象外 | 7 | Roo Code（2026-05-15 終了）, Void（設定が暗号化され書き込めない）, Aider（ネイティブ対応なし）, Perplexity Mac（ローカル stdio 不可と明記）, Replit Agent（リモートのみ）, Plandex（対応を確認できず）, Ollama 本体（MCP クライアントではない） |
| **合計** | **58** | 2026-12-19 版の 57 件から、Copilot for JetBrains を Xcode / Eclipse と分けて 1 件増えた |

太字は 2026-12-20 の実機確認で「確認済み」に移したものです。Bindery が書き込む（`bindery install <id> --write`）のは確認済みのうち YAML・独自 DSL のもの（Continue, Goose, Crush）と mcphost を除いたクライアントです（`src/bindery/clients_registry.py`）。

### 設定形式の分類

| 形式 | stdio サーバーのキー構造 | 該当 |
|---|---|---|
| A. `mcpServers` JSON（汎用形式） | `{"mcpServers":{"<name>":{"command":"…","args":[…],"env":{…}}}}` | Claude Code, Claude Desktop, Antigravity, Gemini CLI, Cursor, Devin, Kiro, Amazon Q, Junie, Kimi Code, Qwen Code, Warp, LM Studio, OpenHands, Factory Droid, Auggie, AnythingLLM, IBM Bob, Cline, Roo Code, Tabnine（CLI と IDE）, Trae, Pi, Muse Code, BoltAI, PearAI, JetBrains AI（貼り付け）, Cherry Studio（取り込み） |
| A'. `mcpServers` JSON の変種 | Copilot CLI は `"type":"local"` と `"tools":["*"]` を付ける。mcphost は `command` が配列で `environment` を使う（旧形式は A と同じ）。Jan は `"active": true` がないと起動しない。5ire は `"key"`（サーバー名と同じ）と `"isActive": true` を持つ | Copilot CLI, mcphost, Jan, 5ire |
| B. `servers` JSON（`type` 必須） | `{"servers":{"<name>":{"type":"stdio","command":"…","args":[…],"env":{…}}}}` | VS Code, Visual Studio, Copilot for JetBrains/Xcode/Eclipse（`type` なし） |
| C. ドット付きキーの JSON | `{"amp.mcpServers":{"<name>":{"command":…,"args":…,"env":…}}}` | Amp |
| D. `context_servers` JSON | `{"context_servers":{"<name>":{"command":…,"args":…,"env":{}}}}` | Zed |
| E. `mcp` JSON（`command` が配列、`environment` を使う） | `{"mcp":{"<name>":{"type":"local","command":["npx","…"],"environment":{…}}}}`。OpenCode V2 は `mcp.servers.<name>` と1段深い | OpenCode, Kilo Code。Crush の旧 JSON も `mcp` キーだが、`command` は文字列で `env` を使う |
| F. TOML | `[mcp_servers.<name>]` に `command` / `args` / `env`。Mistral Vibe は `[[mcp_servers]]` の配列で `name` / `transport` を持ち、`env` は直後の `[mcp_servers.env]` に書く | Codex, ChatGPT desktop, Grok Build, Mistral Vibe |
| F'. リスト形式の JSON | `{"mcp":{"servers":[{"id":"<name>","label":"…","enabled":true,"transport":"stdio","command":"…","args":[…],"env":{…}}]}}` | Grok CLI コミュニティ版（grok-dev） |
| G. YAML | Goose: `extensions.<name>` に `type: stdio` / `cmd` / `args` / `envs`。Continue: `mcpServers` が **リスト**で `name` が必須 | Goose, Continue |
| H. 独自 DSL | `crushrc`（Bash 形式）に `mcp add <name> --command … --args … --env K V` と書く | Crush |
| I. UI のみ | — | JetBrains AI Assistant, Raycast, Cherry Studio, Msty, Postman |

### 2026年に起きた名称変更・統合（実装時に注意）

- **Cursor → Grok Build**: cursor.com の MCP ドキュメントは docs.grok.com へ 308 リダイレクトします。設定パスは引き続き `~/.cursor/mcp.json` です。改名日（2026-11-30 とされる）は報道でしか確認できず、未確認です。
- **Windsurf → Devin Desktop**（2026-06-02、公式 FAQ）: Cascade が開く MCP 設定は `~/.config/devin/mcp_config.json` に移りました。`~/.codeium/windsurf/mcp_config.json` は「discovery」機能を有効にしたときだけ読まれる旧ファイルです。
- **Gemini CLI → Antigravity CLI（`agy`）**: 2026-06-18 に Google AI Pro/Ultra と無料 Code Assist の利用者へのサービスが終了しました。Standard/Enterprise ライセンスでは引き続き使えます。
- **ChatGPT desktop は Codex の設定を共有します**: 公式に「The ChatGPT desktop app, Codex CLI, and IDE extension share this configuration.」とあります。
- **Kimi CLI → Kimi Code CLI**: 旧リポジトリは保守終了で、設定は `~/.kimi-code/` に移りました。
- **Amazon Q Developer CLI → Kiro CLI**（2025-11）: 初回インストール時に `~/.aws/amazonq/mcp.json` が `~/.kiro/settings/mcp.json` へ1度だけコピーされます。
- **Roo Code は終了しました**（2026-05-15 にリポジトリがアーカイブ）。後継は Kilo Code（OpenCode ベースに作り直され、設定形式が E に変わった）か Cline です。
- **Crush**: `crush.json` は非推奨になり、`crushrc` に移行しました。
- **mcphost** はアーカイブされ、`mark3labs/kit` へ移行しました。

### 他ツールの設定を読むクライアント（重複登録の注意）

- **Warp**: `~/.claude.json`、`.mcp.json`、`~/.codex/config.toml`、`.codex/config.toml`、`~/.agents/.mcp.json`、`.agents/.mcp.json` を読みます（自動起動はトグルを有効にしたときのみ）。
- **Grok Build（CLI）**: `~/.claude.json`、`.cursor/mcp.json`、プロジェクトの `.mcp.json` を、`config.toml` より低い優先度で読みます。
- **VS Code**: `.mcp.json`（ワークスペース直下）と `~/.copilot/mcp-config.json`（Copilot CLI と共有）も読みます。
- **Trae**: 同じ `User/mcp.json` を、Trae のエージェントは `mcpServers` として、VS Code から受け継いだ層は `servers` として読みます [実機]。
- **BoltAI**: `~/.cursor/mcp.json` も読みます [実機]。
- **Copilot for JetBrains**: リポジトリ直下の `.mcp.json` と `.github/mcp.json` も読みます（プラグインのソース）。
- **Visual Studio**: `.vscode/mcp.json` と `.cursor/mcp.json` も読みます。
- **Continue**: `.continue/mcpServers/` に置いた Claude/Cursor/Cline 形式の JSON をそのまま読みます。

このため、同じサーバーを複数のファイルに登録すると、これらのクライアントでは重複して見える可能性があります。

### Bindery の実装（フェーズ D）

この表は `src/bindery/clients_registry.py` に取り込みました。設定ファイルの場所と形式を公式か実機で確認できたものは
`bindery install <id> --write` で書き込み、YAML・独自形式・UI のみ・未確認のものは汎用 JSON を表示するだけにしています
（推測した場所には書きません）。Zed の `settings.json` や Kilo Code の `kilo.jsonc` のようなコメント・末尾カンマ付きの JSON（JSONC）は、
コメントと書式を残したまま `bindery` の項目だけを書き換えます（`src/bindery/jsonc.py`）。詳しくは [cross-platform-daemon-design.md §13.6](cross-platform-daemon-design.md) を参照してください。

書き込みの決まり（形式によらず同じ）:

- 2回目以降の `install` は既存の `bindery` の項目を置き換え、同じファイルの他のキーと他のサーバーは残します。Mistral Vibe では `name = "bindery"` の `[[mcp_servers]]` とその `[mcp_servers.env]` だけを、Grok CLI コミュニティ版では `mcp.servers` のうち `id` が `bindery` の要素だけを置き換えます。
- 読めないファイル、置き場所の形が違うファイル（`mcpServers` が配列、`mcp.servers` がオブジェクト、Vibe の `mcp_servers` がインライン配列など）は書き換えずにエラーにします。
- `--include` / `--exclude` を指定しない再登録では、既存の項目に書かれていた範囲を引き継ぎます。
- OpenCode は `opencode.json` があればそれを、なければ `opencode.jsonc` を編集します（`opencode mcp add` と同じ）。Kilo Code は `kilo.jsonc`、`kilo.json`、`config.json` の順で、すでにあるファイルを編集します。
- Claude Code は `CLAUDE_CONFIG_DIR` があれば `$CLAUDE_CONFIG_DIR/.claude.json` に書きます。

---

## 一覧表（要点）

「規模」はメジャー／マイナーの提案です。マイナーは「その他のAI」グループに入れます。パスの `~` はホームディレクトリです。

| id 候補 | 正式名称 | 状態 | 形式 | ユーザー全体の設定 | プロジェクト別の設定 | CLI 登録 | 規模 |
|---|---|---|---|---|---|---|---|
| `claude` | Claude Code | 確認済み | A | `~/.claude.json`（`CLAUDE_CONFIG_DIR` があれば `$CLAUDE_CONFIG_DIR/.claude.json`、実機） | `.mcp.json` | `claude mcp add` | メジャー |
| `claude-desktop` | Claude Desktop | 確認済み | A | OS別（下記） | なし | なし | メジャー |
| `codex` | OpenAI Codex（CLI / IDE / アプリ） | 確認済み | F | `~/.codex/config.toml`（`$CODEX_HOME`） | `.codex/config.toml`（信頼済みのみ） | `codex mcp add` | メジャー |
| `chatgpt-desktop` | ChatGPT desktop | 確認済み（Codex と共有） | F | `~/.codex/config.toml` | 同上 | `codex mcp add` | メジャー（codex に統合） |
| `antigravity` | Google Antigravity（IDE / App / CLI `agy`） | 確認済み | A | `~/.gemini/config/mcp_config.json` | `.agents/mcp_config.json` | `agy mcp add` | メジャー |
| `gemini-cli` | Gemini CLI | 確認済み（縮小中） | A | `~/.gemini/settings.json` | `.gemini/settings.json` | `gemini mcp add` | メジャー（縮小中、Antigravity へ移行） |
| `cursor` | Cursor（現 Grok Build エディタ） | 確認済み | A（`type` 必須と表記） | `~/.cursor/mcp.json` | `.cursor/mcp.json` | 未確認 | メジャー |
| `grok-build` | Grok Build（xAI 公式 CLI、`grok`） | 確認済み | F | `~/.grok/config.toml` | `.grok/config.toml` | `grok mcp add` | メジャー |
| `devin` | Devin Desktop（旧 Windsurf）/ Devin CLI | 確認済み | A | `~/.config/devin/mcp_config.json` | `.devin/mcp_config.json` | `devin mcp add` | メジャー |
| `vscode` | Visual Studio Code（GitHub Copilot エージェントモード） | 確認済み（既定プロファイルのパスは実機） | B | `<User>/mcp.json` | `.vscode/mcp.json` | `code --add-mcp` | メジャー |
| `copilot-cli` | GitHub Copilot CLI | 確認済み | A' | `~/.copilot/mcp-config.json`（`$COPILOT_HOME`） | `.mcp.json` / `.github/mcp.json` | `copilot mcp add` | メジャー |
| `visual-studio` | Visual Studio 2022 17.14+ / 2026 | 一部未確認 | B | `%USERPROFILE%\.mcp.json` | `.mcp.json` ほか | なし | メジャー（Windows のみ） |
| `copilot-jetbrains` | Copilot for JetBrains | 確認済み（プラグインのソース） | B（`type` なし） | `~/.config/github-copilot/intellij/mcp.json`（Windows は `%LOCALAPPDATA%\github-copilot\intellij\mcp.json`） | `.mcp.json` / `.github/mcp.json` | なし | マイナー |
| `copilot-xcode-eclipse` | Copilot for Xcode / Eclipse | 一部未確認 | B（`type` なし） | 未確認（UI から開く） | 未確認 | なし | マイナー |
| `cline` | Cline（VS Code 拡張 / CLI） | 確認済み（実機） | A | `~/.cline/data/settings/cline_mcp_settings.json`（CLI と拡張で共通） | なし | `cline mcp add` | メジャー |
| `kilo-code` | Kilo Code | 確認済み | E | `~/.config/kilo/kilo.jsonc`（`kilo.json` / `config.json` があればそちら） | `kilo.jsonc` / `.kilo/kilo.jsonc` | `kilo mcp add`（対話式） | メジャー |
| `continue` | Continue | 確認済み | G | `~/.continue/config.yaml` | `.continue/mcpServers/*.yaml\|json` | なし | メジャー |
| `zed` | Zed | 確認済み | D | `~/.config/zed/settings.json` | `.zed/settings.json`（MCP 可否は未確認） | なし | メジャー |
| `jetbrains-ai-assistant` | JetBrains AI Assistant | UI のみ | A（貼り付け） | UI（Global） | UI（Project） | なし | メジャー（UI のみ） |
| `junie` | JetBrains Junie | 確認済み | A | `~/.junie/mcp/mcp.json` | `.junie/mcp/mcp.json` | なし（`--mcp-location`） | メジャー |
| `kiro` | Kiro（IDE / `kiro-cli`） | 確認済み | A | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | `kiro-cli mcp add` | メジャー |
| `amazon-q` | Amazon Q Developer（IDE プラグイン） | 確認済み | A | `~/.aws/amazonq/mcp.json`（旧形式、既定で有効） | `.amazonq/mcp.json` | なし（CLI は Kiro に移行） | メジャー |
| `trae` | Trae（ByteDance） | 確認済み（実機） | A | `<userData>/User/mcp.json`（OS 別、下記） | `.trae/mcp.json` | `trae --add-mcp`（`servers` 側に書く） | メジャー |
| `roo-code` | Roo Code | 終了（2026-05-15） | A | 未確認 | `.roo/mcp.json` | なし | 対象外（旧版のみ） |
| `void` | Void | 書き込み不可 | — | 暗号化された内部保存 | — | — | 対象外 |
| `pearai` | PearAI | 確認済み（ソース。macOS 版は入手できず未インストール） | A | `<userData>/User/globalStorage/pearai.pearai-roo-cline/settings/pearai_agent_mcp_settings.json` | なし | なし | マイナー |
| `kimi-code` | Kimi Code CLI（Moonshot） | 確認済み | A | `~/.kimi-code/mcp.json`（`$KIMI_CODE_HOME`） | `.kimi-code/mcp.json` | `/mcp-config`（アプリ内コマンド） | マイナー |
| `qwen-code` | Qwen Code | 確認済み | A | `~/.qwen/settings.json` | `.qwen/settings.json` | `qwen mcp add` | メジャー |
| `opencode` | OpenCode | 確認済み（実機、v1） | E | `~/.config/opencode/opencode.jsonc`（`opencode.json` があればそちら） | `opencode.json[c]`（文書） | `opencode mcp add` | メジャー |
| `goose` | goose | 確認済み | G | `~/.config/goose/config.yaml` | なし | `goose configure`（対話式） | メジャー |
| `crush` | Crush（Charmbracelet） | 確認済み | H（旧形式は E 相当） | `~/.config/crush/crushrc` | `.crushrc` / `crushrc` | なし | マイナー |
| `amp` | Amp | 確認済み | C | `~/.config/amp/settings.json` | `.amp/settings.json` | `amp mcp add` | メジャー |
| `warp` | Warp | 確認済み | A | `~/.warp/.mcp.json` | `.warp/.mcp.json` | なし（UI） | メジャー |
| `lm-studio` | LM Studio | 確認済み | A | `~/.lmstudio/mcp.json` | なし | なし | メジャー |
| `mcphost` | MCPHost（Ollama 連携ホスト） | 確認済み（アーカイブ済み） | A' | `~/.mcphost.yml` / `~/.mcphost.json` | なし（`--config`） | なし | マイナー |
| `ollama` | Ollama 本体 | MCP クライアントではない（公式記述なし） | — | — | — | — | 対象外 |
| `muse` | Muse Code（Meta） | 確認済み（実機） | A | `~/.config/muse/settings.json`（`$XDG_CONFIG_HOME`） | `<git root>/.mcp.json` | `muse mcp add --user` / `--project` | マイナー |
| `aider` | Aider | ネイティブ MCP なし | — | — | — | — | 対象外 |
| `openhands` | OpenHands CLI | 確認済み | A | `~/.openhands/mcp.json` | なし | `openhands mcp add` | マイナー |
| `factory-droid` | Factory Droid | 確認済み | A | `~/.factory/mcp.json` | `.factory/mcp.json` | `droid mcp add` | メジャー |
| `auggie` | Augment Code Auggie CLI | 確認済み | A | `~/.augment/settings.json` | `.augment/settings.json` | `auggie mcp add` | メジャー |
| `tabnine` | Tabnine CLI | 確認済み | A | `~/.tabnine/agent/settings.json` | `.tabnine/agent/settings.json` | `tabnine mcp add` | マイナー |
| `tabnine-ide` | Tabnine（IDE エージェント） | 確認済み（公式文書） | A | `~/.tabnine/mcp_servers.json` | `.tabnine/mcp_servers.json` | なし | マイナー |
| `anythingllm` | AnythingLLM Desktop | 確認済み | A | `<storage>/plugins/anythingllm_mcp_servers.json` | なし | なし | マイナー |
| `jan` | Jan | 確認済み（実機） | A'（`active`） | `<Jan data>/mcp_config.json`（OS 別、下記） | なし | なし | マイナー |
| `boltai` | BoltAI（Mac） | 確認済み（実機） | A | `~/.boltai/mcp.json` | なし | なし | マイナー |
| `raycast` | Raycast AI | UI のみ（実機） | A（JSON 取り込み） | UI | なし | なし | マイナー |
| `cherry-studio` | Cherry Studio | UI のみ（実機） | A（JSON 取り込み） | UI（内部 DB） | なし | なし | マイナー |
| `5ire` | 5ire | 確認済み（実機） | A'（`key` と `isActive`） | `<userData>/mcp.json`（OS 別、下記） | なし | なし | マイナー |
| `msty` | Msty Studio | UI のみ（実機） | JSON 貼り付け | UI（内部 DB） | なし | なし | マイナー |
| `postman` | Postman | UI のみ（実機、リクエスト単位） | — | UI | — | — | 対象外寄り |
| `perplexity` | Perplexity（Mac） | ローカル stdio 不可（公式に明記） | — | — | — | — | 対象外 |
| `replit` | Replit Agent | リモートのみ | — | — | — | — | 対象外 |
| `sourcegraph-cody` | Sourcegraph Cody | 未確認（Enterprise 限定、機能フラグ制） | 未確認 | 未確認 | — | — | 対象外寄り |
| `plandex` | Plandex | MCP 対応を確認できず | — | — | — | — | 対象外 |
| `mistral-vibe` | Mistral Vibe CLI | 確認済み（実機） | F（`[[mcp_servers]]`） | `~/.vibe/config.toml`（`$VIBE_HOME`） | `.vibe/config.toml`（文書） | `vibe mcp add` | マイナー |
| `ibm-bob` | IBM Bob（Bob Shell / IDE） | 確認済み | A | `~/.bob/settings/mcp.json` | `.bob/mcp.json` | 未確認 | マイナー |
| `grok-cli` | Grok CLI（grok-dev、非公式） | 確認済み（実機、同梱ソース） | F' | `~/.grok/user-settings.json` | なし（`.grok/settings.json` は MCP を持たない） | なし | マイナー |
| `pi` | Pi coding agent | 確認済み（実機） | A | `~/.pi/agent/mcp.json` | `.pi/mcp.json`（信頼済みプロジェクトのみ） | `pi mcp add [--local]` | マイナー |

### 汎用形式（未確認のクライアントの登録先）

設定仕様を確認できないクライアントには、最も多くのクライアントが採用している次の形を使います（形式 A）。

```json
{
  "mcpServers": {
    "bindery": {
      "command": "/path/to/bindery",
      "args": ["serve", "--vault", "/path/to/vault"],
      "env": {}
    }
  }
}
```

`"type": "stdio"` は Cursor と Roo Code では有効です。Claude Code、Junie、Cline では不要か無視されます。付けるかどうかはクライアントごとに決めてください。

---

## クライアント別の詳細

各項目の印: [C] は公式ソースで確認済み、[未確認] は公式で確認できなかったもの。

### Claude Code — `claude-code`
- 場所 [C]: `local`（既定）と `user` スコープはどちらも `~/.claude.json`、`project` スコープは `<project>/.mcp.json`。OS による違いの記載はありません。
- `CLAUDE_CONFIG_DIR` [実機]: 設定すると `.claude.json` もそのディレクトリの中に移ります（`CLAUDE_CONFIG_DIR=/tmp/x claude mcp add …` は `/tmp/x/.claude.json` に書いた）。Bindery も同じ場所に書きます。
- 形式 [C]: `mcpServers`。stdio に `type` は不要です。`${VAR}` と `${VAR:-default}` は展開されます。
  ```json
  {"mcpServers":{"name":{"command":"npx","args":["-y","pkg"],"env":{"KEY":"value"}}}}
  ```
- CLI [C]: `claude mcp add [--transport stdio] [-e KEY=val] [-s local|project|user] <name> -- <command> [args...]`、`claude mcp add-json <name> '<json>'`
- 検知: 実行ファイル `claude`、`~/.claude/`（`CLAUDE_CONFIG_DIR`）、`~/.claude.json`
- 出典: https://code.claude.com/docs/en/mcp , https://code.claude.com/docs/en/env-vars

### Claude Desktop — `claude-desktop`
- 場所 [C]（プロジェクトスコープはなし）:
  - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
  - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
  - Linux: `~/.config/Claude/claude_desktop_config.json`
- 形式 [C]: A。編集後はアプリの再起動が必要です。UI からは Settings > Developer > Edit Config で開けます。
- 検知: 上記の `Claude` ディレクトリ。ログは `~/Library/Logs/Claude`、`%APPDATA%\Claude\logs` [C]。`Claude.app` は [未確認]。
- 出典: https://modelcontextprotocol.io/docs/develop/connect-local-servers

### OpenAI Codex（CLI / IDE 拡張 / アプリ）と ChatGPT desktop — `codex`
- 場所 [C]: ユーザー全体は `~/.codex/config.toml`（`$CODEX_HOME` があればその下。ディレクトリは事前に存在している必要あり）。プロジェクトは `.codex/config.toml`（信頼済みプロジェクトのみ）。ChatGPT desktop、CLI、IDE 拡張で共有されます。
- `/etc/codex/config.toml`（システム全体）は [未確認]。Windows の既定パスも記載がありません。
- 形式 [C]: F。必須は `command`。任意で `args`、`env`、`env_vars`、`cwd`、`enabled`、`startup_timeout_sec`（既定10）。
  ```toml
  [mcp_servers.context7]
  command = "npx"
  args = ["-y", "@upstash/context7-mcp"]
  [mcp_servers.context7.env]
  MY_ENV_VAR = "MY_ENV_VALUE"
  ```
- CLI [C]: `codex mcp add <name> --env K=V -- <command> [args]`
- 検知: 実行ファイル `codex`、`~/.codex/`
- ChatGPT のウェブ版の developer mode はリモート（SSE / streaming HTTP）のみです。デスクトップアプリが stdio サーバーを自分で起動するかは明記がなく、設定を共有するという記述からの推論です。
- 出典: https://learn.chatgpt.com/docs/extend/mcp?surface=cli （developers.openai.com/codex/mcp からリダイレクト）, https://learn.chatgpt.com/docs/config-file/environment-variables , https://developers.openai.com/api/docs/guides/developer-mode

### Google Antigravity（IDE / App / CLI `agy`）— `antigravity`
- 場所 [C]: グローバルは `~/.gemini/config/mcp_config.json`、ワークスペースは `<workspace>/.agents/mcp_config.json`（信頼されるまでブロック）。プラグインは `<plugin-root>/mcp_config.json`。OS別の違いや、場所を変える環境変数は [未確認]。
- 形式 [C]: A。transport は1つだけ指定します（stdio は `command`、HTTP は `serverUrl` か `url`）。SSE は非対応です。
- CLI [C]: `agy mcp add [-t stdio|http] [-e KEY=value] <name> <commandOrUrl> [args...]`。ほかに `remove`、`list`、`enable`、`disable`。
- 検知 [C]: 実行ファイル `agy`。スキーマのキャッシュが `~/.gemini/antigravity/`（App/IDE）と `~/.gemini/antigravity-cli/`（CLI）にできます。
- 出典: https://antigravity.google/docs/mcp , https://antigravity.google/docs/gcli-migration

### Gemini CLI — `gemini-cli`
- 状態 [C]: 2026-06-18 に個人向けの提供が終了し、Antigravity CLI に統合されました。Standard/Enterprise ライセンスでは継続して使えます。
- 場所 [C]: `~/.gemini/settings.json`、`.gemini/settings.json`
- 形式 [C]: A。`cwd`、`timeout`、`trust` も指定できます。
- CLI [C]: `gemini mcp add [-e K=V] [-s user|project] <name> <commandOrUrl> [args...]`（既定のスコープは project）
- 移行 [C]: `settings.json` の `mcpServers` は `~/.gemini/config/mcp_config.json` へ移します。`httpUrl` / `sseUrl` は `serverUrl` に変わります。
- 検知: 実行ファイル `gemini`、`~/.gemini/settings.json`。`~/.gemini/` は Antigravity だけを入れた環境にもあるので、ディレクトリだけでは判定できません。
- 出典: https://geminicli.com/docs/tools/mcp-server/ , https://developers.googleblog.com/en/an-important-update-transitioning-gemini-cli-to-antigravity-cli/

### Cursor（現 Grok Build エディタ）— `cursor`
- 場所 [C]: `~/.cursor/mcp.json`（エディタと Grok Build TUI が共通で読む。クラウドエージェントは読まない）、`.cursor/mcp.json`
- 形式 [C]: A。スキーマ表では `"type":"stdio"` が必須ですが、例示には `type` がありません。
- CLI: 旧 `cursor-agent` の MCP サブコマンドは [未確認]。
- 検知: `~/.cursor/`。`Cursor.app` と実行ファイル `cursor` は [未確認]。
- 出典: https://docs.grok.com/build/agents-window/mcp.md （cursor.com/docs/context/mcp から 308 リダイレクト）

### Grok Build CLI（xAI 公式）— `grok-build`
- 公式 [C]: `xai-org/grok-build`。`superagent-ai/grok-cli` は README に xAI と無関係と明記された非公式ツールで、`grok` という同名の実行ファイルを入れます。
- 場所 [C]: `~/.grok/config.toml`、`.grok/config.toml`（git ルートまで遡って探す）。互換機能として `~/.claude.json`、`.cursor/mcp.json`、`.mcp.json` も読みます。無効化は `[compat.claude] mcps = false` などで行います。
- 形式 [C]:
  ```toml
  [mcp_servers.filesystem]
  command = "npx"
  args = ["-y", "@modelcontextprotocol/server-filesystem", "/path"]
  env = { API_KEY = "${MY_API_KEY}" }
  ```
- CLI [C]: `grok mcp add <name> [--scope project] -- <command> [args...]`
- 検知 [C]: 実行ファイル `grok`、`~/.grok/`。非公式版と実行ファイル名が衝突するので、判定は `~/.grok/config.toml` の有無で行います。
- 非公式版の設定: `~/.grok/user-settings.json` の `mcp.servers`（配列）。詳しくは「Grok CLI コミュニティ版」を参照。
- 出典: https://docs.grok.com/build/features/mcp-servers , https://github.com/xai-org/grok-build , https://github.com/superagent-ai/grok-cli

### Devin Desktop（旧 Windsurf）/ Devin CLI — `devin`（別名 `windsurf`）
- 場所 [C]:
  - ユーザー: macOS/Linux は `~/.config/devin/mcp_config.json`（`$XDG_CONFIG_HOME/devin/` があればそちら）、Windows は `%APPDATA%\devin\mcp_config.json`
  - プロジェクト: `.devin/mcp_config.json`。ローカル上書きは `.devin/mcp_config.local.json`（gitignore 対象）
  - 旧ファイル（discovery を有効にしたときのみ読む）: `~/.codeium/windsurf/mcp_config.json`（Next 版は `windsurf-next`）
  - FAQ の表には `~/.codeium/mcp_config.json` という別のパスもあり、公式内で食い違っています。
- 形式 [C]: A。
- CLI [C]: `devin mcp add [-s user|project] <name> -- <command> [args...]`
- 検知 [C]: `Devin.app`、`Devin.exe`、`~/.local/bin/devin`、`%LOCALAPPDATA%\devin\bin\devin.exe`、`~/Library/Application Support/Devin/`（旧 `…/Windsurf/`）、`~/.codeium/`、`~/.windsurf/`、`~/.codeium/windsurf/bin/{windsurf,surf,devin-desktop}`
- クラウド版 Devin（Web）の MCP marketplace にはローカルファイルがありません（[未確認]）。
- 出典: https://docs.devin.ai/desktop/devin-desktop-faq , https://docs.devin.ai/windsurf/plugins/cascade/mcp.md , https://docs.devin.ai/cli/extensibility/mcp/configuration.md

### Visual Studio Code（GitHub Copilot）— `vscode`
- 場所 [C]（4種類）:
  1. `.vscode/mcp.json`（`servers`）
  2. ユーザープロファイルの `mcp.json`（`servers`、「MCP: Open User Configuration」で開く）
  3. ワークスペース直下の `.mcp.json`（`mcpServers`、Copilot の移植用形式）
  4. `$COPILOT_HOME/mcp-config.json`、未設定なら `~/.copilot/mcp-config.json`（`mcpServers`、Copilot CLI と共有）
- プロファイルの場所 [C]: `%APPDATA%\Code\User\profiles`、`~/Library/Application Support/Code/User/profiles`、`~/.config/Code/User/profiles`（Insiders 版は `Code - Insiders`）。既定プロファイルは `…/Code/User/mcp.json` です [実機]（VS Code 1.151.1 の `code --add-mcp` が `~/Library/Application Support/Code/User/mcp.json` に `{"servers":{…"type":"stdio"…},"inputs":[]}` を書いた）。
- 今後の変更: 新しい VS Code / Copilot は `~/.copilot/mcp-config.json` も読みます。プロファイルの `mcp.json` を 2027-02 に廃止するという話がありますが、公式の告知は確認していません。
- 形式 [C]: B。`type` と `command` が必須です。`envFile` と `inputs` は `.vscode/mcp.json` とユーザー設定でのみ使え、`.mcp.json` では使えません。
  ```json
  {"servers":{"playwright":{"type":"stdio","command":"npx","args":["-y","@playwright/mcp@latest"]}}}
  ```
- CLI [C]: `code --add-mcp '{"name":"…","type":"stdio","command":"…","args":[…]}'`（ユーザープロファイルに書き込む）
- 検知: 実行ファイル `code`、`Code/User` ディレクトリ
- 出典: https://code.visualstudio.com/docs/agents/reference/mcp-configuration , https://code.visualstudio.com/docs/configure/profiles

### GitHub Copilot CLI — `copilot-cli`
- 場所 [C]: `~/.copilot/mcp-config.json`（`$COPILOT_HOME` で移動）。プロジェクトは `.mcp.json`（作業ディレクトリからリポジトリのルートまで探す）か `.github/mcp.json`。`.vscode/mcp.json` は読みません。
- 形式 [C]: A'。
  ```json
  {"mcpServers":{"playwright":{"type":"local","command":"npx","args":["@playwright/mcp@latest"],"env":{},"tools":["*"]}}}
  ```
- CLI [C]: `copilot mcp add <name> -- <command> [args...]`（`--env`、`--tools` あり）
- 検知: 実行ファイル `copilot`、`~/.copilot/`
- 出典: https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers

### Visual Studio 2022 17.14+ / 2026 — `visual-studio`
- 場所 [C]（読み込み順）: `%USERPROFILE%\.mcp.json` → `<SOLUTIONDIR>\.vs\mcp.json` → `<SOLUTIONDIR>\.mcp.json` → `<SOLUTIONDIR>\.vscode\mcp.json` → `<SOLUTIONDIR>\.cursor\mcp.json`
- 形式: B（`servers`）[C]。公式ページの例は `url` のみで、stdio の正確な JSON は [未確認]。VS Code と同じ `"type":"stdio"` に寄せる想定です。
- 検知: `devenv.exe` [未確認]
- 出典: https://learn.microsoft.com/en-us/visualstudio/ide/mcp-servers

### Copilot for JetBrains — `copilot-jetbrains`、Copilot for Xcode / Eclipse — `copilot-xcode-eclipse`
- 形式 [C]: B。stdio は `type` なしで書きます。例: `{"servers":{"memory":{"command":"npx","args":["-y","@modelcontextprotocol/server-memory"]}}}`
- JetBrains の場所（プラグイン 1.23.0-253 の zip を調査）: macOS/Linux は `~/.config/github-copilot/intellij/mcp.json`、Windows は `%LOCALAPPDATA%\github-copilot\intellij\mcp.json`。トップレベルは `servers` で、ない場合は「No 'servers' section found in mcp.json」と出します。リポジトリ直下の `.mcp.json` と `.github/mcp.json` も読みます。IDE に入れての動作確認はしていません。Bindery は `type` を付けずに書きます。
- Xcode / Eclipse: 各プラグインの UI から開く `mcp.json`。ディスク上のパスは [未確認]（Xcode は検証機に入っておらず、Eclipse のプラグインは調べていない）なので、JSON を表示して手で貼ってもらいます。
- 出典: https://docs.github.com/en/copilot/how-tos/provide-context/use-mcp/extend-copilot-chat-with-mcp

### Cline — `cline`
- CLI 版 [C]: `~/.cline/data/settings/cline_mcp_settings.json`。`CLINE_MCP_SETTINGS_PATH` で変更でき、ベースディレクトリは `CLINE_DIR` か `--config` で変わります。
- VS Code 拡張版 [実機]: 隔離した VS Code に拡張 4.1.30 を入れ、同梱のソースを読みました。MCP 設定の場所は `CLINE_MCP_SETTINGS_PATH`、なければ `CLINE_DATA_DIR/settings/cline_mcp_settings.json`、なければ `(CLINE_DIR か ~/.cline)/data/settings/cline_mcp_settings.json` で、CLI と同じファイルです。旧来の `<VS Code user dir>/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json` と `~/Documents/Cline/MCP/cline_mcp_settings.json` は移行元として読まれます。
- Bindery は `CLINE_DIR` だけに従います。`CLINE_MCP_SETTINGS_PATH` や `CLINE_DATA_DIR` を使っている場合は、表示される JSON を手で貼ってください。
- 形式 [C]: A。自動承認のキーは `autoApprove` です。stdio には `type` を付けません。
  ```json
  {"mcpServers":{"local-server":{"command":"node","args":["/path/to/server.js"],"env":{"API_KEY":"…"},"disabled":false,"autoApprove":[]}}}
  ```
- CLI [C]: `cline mcp add <name> -- <command> <args>`（`--yes` で確認を省略）
- 検知: VS Code 拡張 ID `saoudrizwan.claude-dev` [C]、実行ファイル `cline`、`~/.cline/`
- 出典: https://docs.cline.bot/mcp/configuring-mcp-servers , https://docs.cline.bot/getting-started/config.md , https://github.com/cline/cline/blob/main/CHANGELOG.md

### Roo Code — `roo-code`（終了）
- 状態 [C]: 2026-05-15 にリポジトリがアーカイブされました。README に「The Roo Code Extension was shut down」とあり、Cline とコミュニティフォークの ZooCode を案内しています。
- 場所: プロジェクトは `.roo/mcp.json` [C]。グローバルの `mcp_settings.json` の位置は [未確認]。
- 形式 [C]: A。`type` の既定は `"stdio"`、`alwaysAllow` と `disabled` も指定できます。
- 出典: https://github.com/RooCodeInc/Roo-Code , https://roocodeinc.github.io/Roo-Code/features/mcp/using-mcp-in-roo

### Kilo Code — `kilo-code`
- 場所 [C]: グローバルは `~/.config/kilo/kilo.jsonc`（`kilo.json` または `config.json` でも可）。Bindery は `kilo.jsonc`、`kilo.json`、`config.json` の順に、すでにあるファイルを編集し、どれもなければ `kilo.jsonc` を作ります（この順は文書の記載順で、Kilo 自身の `mcp add` で確かめたものではありません）。プロジェクトは `kilo.jsonc` / `kilo.json` / `.kilo/kilo.jsonc`。v5 系の旧ファイル `mcp_settings.json` / `.kilocode/mcp.json` は初回起動時に移行されます（旧パスの詳細は [未確認]）。
- 形式 [C]: E。`timeout` の単位はミリ秒です。
  ```json
  {"mcp":{"my-local-server":{"type":"local","command":["node","/path/to/server.js"],"environment":{"API_KEY":"…"},"enabled":true}}}
  ```
- CLI [C]: `kilo mcp add`（対話式、フラグは記載なし）と `kilo mcp list`
- 検知: Marketplace の拡張 ID `kilocode.Kilo-Code` [C]、実行ファイル `kilo`、`~/.config/kilo/`
- 出典: https://kilo.ai/docs/automate/mcp/using-in-kilo-code , https://kilo.ai/docs/automate/mcp/using-in-cli

### Continue — `continue`
- 場所 [C]: `~/.continue/config.yaml`（Windows は `%USERPROFILE%\.continue\config.yaml`）。プロジェクトは `.continue/mcpServers/` ディレクトリで、単独の YAML か、Claude/Cursor/Cline 形式の JSON を置けます。
- 形式 [C]: G。単独ファイルには `name`、`version`、`schema` が必要です。
  ```yaml
  name: My MCP
  version: 0.0.1
  schema: v1
  mcpServers:
    - name: My MCP Server
      command: uvx
      args: [mcp-server-sqlite, --db-path, ./test.db]
      env:
        NODE_ENV: production
  ```
- 検知: `~/.continue/`。拡張 ID `Continue.continue` は [未確認]。
- 出典: https://docs.continue.dev/customize/deep-dives/mcp , https://docs.continue.dev/reference

### Zed — `zed`
- 場所 [C]: macOS/Linux は `~/.config/zed/settings.json`（`$XDG_CONFIG_HOME` に従う）、Windows は `%APPDATA%\Zed\settings.json`。プロジェクトの `.zed/settings.json` は存在しますが、そこに `context_servers` を書けるかは [未確認]。
- 形式 [C]: D（コメント付き JSON）。Bindery はコメントと他の設定を残したまま `context_servers.bindery` だけを書き換えます。
  ```json
  {"context_servers":{"local-mcp-server":{"command":"some-command","args":["arg-1"],"env":{}}}}
  ```
- 検知: `~/.config/zed/`。`Zed.app` と実行ファイル `zed` は [未確認]。
- 出典: https://zed.dev/docs/ai/mcp

### JetBrains AI Assistant — `jetbrains-ai-assistant`
- 場所 [C]: IDE の Settings | Tools | AI Assistant | Model Context Protocol (MCP)（Global または Project）。ファイルのパスは公式に記載がありません。
- 形式 [C]: `mcpServers` の JSON を貼り付けるか、「Import from Claude」で Claude Desktop の設定を取り込みます。
- 登録方針: ファイルに書き込めないので、UI での手順を案内します。
- 出典: https://www.jetbrains.com/help/ai-assistant/mcp.html

### Junie — `junie`
- 場所 [C]: `~/.junie/mcp/mcp.json`、`.junie/mcp/mcp.json`（どちらも `mcp/` サブディレクトリの下）。JetBrains Air では `~/.jetbrains/mcp/mcp.json` で共有されます。Windows のパスと、IDE プラグインが同じファイルを読むかは [未確認]。
- 形式 [C]: A（`type` は付けない、`timeout` の単位はミリ秒）
- CLI [C]: 登録コマンドはありません。`--mcp-location <path>` と `/mcp` があります。
- 出典: https://junie.jetbrains.com/docs/junie-cli-mcp-configuration.html

### Kiro — `kiro`
- 場所 [C]: `~/.kiro/settings/mcp.json`、`.kiro/settings/mcp.json`。優先順位は agent 設定 → ワークスペース → ユーザーで、サーバー名ごとにマージされます。
- 形式 [C]: A（`disabled`、`autoApprove`、`disabledTools` も指定可）
- CLI [C]: `kiro-cli mcp add --name <n> --command <cmd> [--args …] [--env k=v] [--scope workspace|global]`
- 検知: 実行ファイル `kiro-cli` [C]、`~/.kiro/`。`Kiro.app` は [未確認]。
- 出典: https://kiro.dev/docs/mcp/configuration/ , https://kiro.dev/docs/reference/cli-commands/

### Amazon Q Developer — `amazon-q`
- CLI は Kiro CLI に移行しました [C]。CLI の登録先は Kiro のパスに寄せます。
- IDE プラグイン [C]: GUI はエージェント形式の `~/.aws/amazonq/default.json` と `.amazonq/default.json` に書き込みます。旧形式の `~/.aws/amazonq/mcp.json` と `.amazonq/mcp.json` も、`useLegacyMcpJson` が true（既定）のあいだは読まれます。
- 形式 [C]: A（`timeout` の単位はミリ秒）
- 検知: `~/.aws/amazonq/`
- 出典: https://docs.aws.amazon.com/amazonq/latest/qdeveloper-ug/mcp-ide.html , https://kiro.dev/docs/upgrade-guides/migrating-from-q/

### Trae — `trae`
- 場所 [実機]（Trae 3.6.38 の公式 dmg）: ユーザーは `<userData>/User/mcp.json`。macOS は `~/Library/Application Support/Trae/User/mcp.json`、Linux は `~/.config/Trae/User/mcp.json`、Windows は `%APPDATA%\Trae\User\mcp.json`。プロジェクトは `.trae/mcp.json`。
- 形式 [実機]: Trae のエージェントは、このファイルとワークスペースの `.trae/mcp.json` からトップレベルの `mcpServers` を読みます（同梱ソース）。一方、VS Code から受け継いだ層は同じファイルの `servers` を読み、`trae --add-mcp` は `{"servers":{…"type":"stdio"…},"inputs":[]}` を書きました。
- 登録方針: Bindery は `mcpServers` に書き、`servers` など他のキーは残します。
- 検知: `Trae.app`、上記のディレクトリ。

### Void — `void`（対象外）
- [C]: 現行の Void Desktop は MCP 設定を Electron の `safeStorage` で暗号化して保存し、他のアプリから取り込む方式です。外部から書き込める設定ファイルはありません。旧エディタは `voideditor/void-legacy` に残っています。
- 出典: https://github.com/voideditor/void

### PearAI — `pearai`
- macOS 版を入手できませんでした（GitHub のリリースは Linux 版のみ、サイトのダウンロードはアカウントが必要）。そのためソースで確認しています。インストールしての確認はしていません。
- [C]: `trypear/pearai-app` の product.json で `nameLong` が `PearAI`、`dataFolderName` が `.pearai`。エージェント拡張 `trypear/PearAI-Roo-Code` の `GlobalFileNames.mcpSettings` が `pearai_agent_mcp_settings.json` で、拡張の globalStorage の `settings/` に置かれます。形式は `{"mcpServers":{…}}`。
- 場所: macOS は `~/Library/Application Support/PearAI/User/globalStorage/pearai.pearai-roo-cline/settings/pearai_agent_mcp_settings.json`、Linux は `~/.config/PearAI/User/globalStorage/…`、Windows は `%APPDATA%\PearAI\User\globalStorage\…`。globalStorage のフォルダ名は、VS Code の流儀どおり拡張 ID を小文字にしたものとしています。
- 出典: https://github.com/trypear/pearai-app , https://github.com/trypear/PearAI-Roo-Code

### Kimi Code CLI（Moonshot）— `kimi-code`
- 状態 [C]: 旧 `MoonshotAI/kimi-cli` は「no longer maintained」で、Kimi Code CLI へ移行しました。
- 場所 [C]: `~/.kimi-code/mcp.json`（`$KIMI_CODE_HOME` があればその下）、`.kimi-code/mcp.json`（プロジェクトの設定が同名のサーバーを上書き）。旧 `~/.kimi/mcp.json` を読み続けるかは [未確認]。
- 形式 [C]: A
- CLI [C]: アプリ内の `/mcp-config`。旧 CLI には `kimi mcp add --transport stdio <name> -- <cmd>` がありましたが、新版に残っているかは [未確認]。
- 検知 [C]: 実行ファイル `kimi`、`~/.kimi-code/`
- 出典: https://moonshotai.github.io/kimi-code/en/customization/mcp , https://github.com/MoonshotAI/kimi-cli

### Qwen Code — `qwen-code`
- 場所 [C]: `~/.qwen/settings.json`、`.qwen/settings.json`
- 形式 [C]: A（`cwd` と `timeout` も指定可）
- CLI [C]: `qwen mcp add [-s user|project] [-t stdio|sse|http] [-e KEY=val] <name> <command> [args...]`（既定のスコープは user）
- 検知: 実行ファイル `qwen`、`~/.qwen/`
- 出典: https://github.com/QwenLM/qwen-code/blob/main/docs/users/features/mcp.md

### OpenCode — `opencode`
- 実機 [実機]（OpenCode 1.19.6、npm の `opencode-ai`）: `opencode mcp add bindery --env K=V -- cmd args` はグローバルの `~/.config/opencode/opencode.jsonc` を作り（`$schema` 付き）、`{"mcp":{"bindery":{"type":"local","command":[…],"environment":{…}}}}` を書きました（V1 のフラットな形）。`~/.config/opencode/opencode.json` がすでにあれば、コメントを残したままそちらを編集します。v1 に `--global` はありません（`--global` と `mcp.servers` は V2 の文書の記述）。
- 形式 [C]: E。現行の V2 の文書では `mcp.servers.<name>` の下に置き、V1 では `mcp.<name>` の直下に置きます。Bindery は実機で確認した V1 の形で書きます。
  ```jsonc
  {"$schema":"https://opencode.ai/config.json","mcp":{"bindery":{"type":"local","command":["/path/to/bindery","--vault","/path/to/vault","serve"],"environment":{},"enabled":true}}}
  ```
- 場所: グローバルは上記。プロジェクトはルートの `opencode.json[c]`（文書。v1 の `mcp add` はここには書かない）。Bindery の `--local` は `opencode.json`（`opencode.jsonc` があればそちら）に書きます。
- 検知: 実行ファイル `opencode`、`~/.config/opencode/`
- Tabnine CLI の後継として、Tabnine の OpenCode プラグイン（`~/.tabnine/opencode/config/opencode.json`）が案内されています。Bindery はこのファイルには書きません。
- 出典: https://opencode.ai/docs/mcp-servers.md , https://opencode.ai/v1/docs/mcp-servers.md

### goose — `goose`
- 場所 [C]: macOS/Linux は `~/.config/goose/config.yaml`、Windows は `%APPDATA%\Block\goose\config\config.yaml`。プロジェクトスコープはありません。
- 形式 [C]: G。フィールド名（`type: stdio`、`name`、`enabled`、`cmd`、`args`、`envs`、`env_keys`、`timeout`）は確認済みです。下の例は確認したフィールド名から組み立てたもので、原文のまま転記したものではありません。
  ```yaml
  extensions:
    bindery:
      type: stdio
      name: bindery
      enabled: true
      cmd: /path/to/bindery
      args: [serve, --vault, /path/to/vault]
      envs: {}
      timeout: 300
  ```
- CLI: 対話式の `goose configure` があります [C]。手順の詳細は [未確認]。
- 検知 [C]: 実行ファイル `goose`。Windows のデスクトップ版は `%LOCALAPPDATA%\Programs\Goose`、Homebrew の `block-goose` / `block-goose-cli`。
- 出典: https://goose-docs.ai/docs/guides/config-files , https://goose-docs.ai/docs/getting-started/installation

### Crush — `crush`
- 場所 [C]: `./.crushrc` → `./crushrc`（git ルートまで遡る）→ グローバルの `~/.config/crush/crushrc`（`CRUSH_GLOBAL_CONFIG` で変更可）。Windows のグローバルパスは公式内で食い違っています。旧 `crush.json` / `.crush.json` は非推奨ですが、まだ読まれます。
- 形式 [C]: `crushrc` に1行で書きます: `mcp add filesystem --command node --args /path/to/server.js --env NODE_ENV production`
  旧 JSON: `{"mcp":{"filesystem":{"type":"stdio","command":"node","args":["…"],"env":{…}}}}`
- 検知: 実行ファイル `crush`
- 出典: https://crush.charm.land/integrations/mcps , https://crush.charm.land/configuration/index

### Amp — `amp`
- 場所 [C]: macOS/Linux は `~/.config/amp/settings.json[c]`、Windows は `%USERPROFILE%\.config\amp\settings.json[c]`。ワークスペースは `.amp/settings.json[c]`。
- 形式 [C]: C。`{"amp.mcpServers":{"playwright":{"command":"npx","args":["-y","@playwright/mcp@latest"]}}}`（`env` も使え、`${VAR}` が展開される）
- CLI [C]: `amp mcp add <name> -- <cmd...>`
- 検知: 実行ファイル `amp`、`~/.config/amp/`
- 出典: https://ampcode.com/docs/customize/mcp , https://ampcode.com/docs/cli/settings

### Warp — `warp`
- 場所 [C]: `~/.warp/.mcp.json`、`.warp/.mcp.json`。他ツールの設定も読みます（要約を参照）。UI は Settings > Agents > MCP servers。
- 形式 [C]: A（`working_directory` も指定可）
- 検知: `Warp.app` と `~/.warp` は [未確認]。
- 出典: https://docs.warp.dev/agent-platform/capabilities/mcp

### LM Studio — `lm-studio`
- 場所 [C]（0.3.17 以降）: macOS/Linux は `~/.lmstudio/mcp.json`、Windows は `%USERPROFILE%/.lmstudio/mcp.json`
- 形式 [C]: `mcpServers`。公式に「Cursor の `mcp.json` 表記に従う」とあります。ただし公式の例はリモート（`url`）のみで、stdio の例は載っていません。
- 検知: `~/.lmstudio/` と `LM Studio.app` は [未確認]。
- 出典: https://lmstudio.ai/docs/app/mcp , https://lmstudio.ai/blog/lmstudio-v0.3.17

### MCPHost（Ollama 連携）— `mcphost`、Ollama 本体 — `ollama`
- mcphost [C]: リポジトリはアーカイブ済みで、`mark3labs/kit` への移行が案内されています。設定は `~/.mcphost.yml` または `~/.mcphost.json`（旧名は `~/.mcp.yml` / `~/.mcp.json`）、`--config` で別の場所を指定できます。形式は `mcpServers` に `"type":"local"`、`command` 配列、`environment` を書く A' です（旧形式は A）。モデルは `-m ollama/<model>` で指定します。
- Ollama 本体: 公式ドキュメントに MCP クライアント機能の記載はありません（記載が見つからなかったのであり、公式に否定されているわけではない）。登録先にはしません。
- 出典: https://github.com/mark3labs/mcphost

### Muse Code（Meta）— `muse`
- 実機 [実機]（Muse Code 1.5.1、dev.meta.ai のインストーラーを `MUSE_INSTALL_DIR` で隔離）: `muse mcp add --user` は `~/.config/muse/settings.json`（`$XDG_CONFIG_HOME/muse/settings.json`）に `{"mcpServers":{"bindery":{"type":"stdio","command","args","env"}},"schema_version":1}` を書きました。`--project` は `<git root>/.mcp.json` に同じ形で書きます。
- `schema_version` も `type` もない手書きのファイルも読まれます（`muse mcp list --json` に出る）。Bindery は `type` を付けずに書きます。
- Windows のパスは確認していないので、Bindery は macOS と Linux だけで書き込みます。
- 検知: 実行ファイル `muse`、`~/.config/muse/`

### Aider — `aider`（対象外）
- 公式ドキュメントと変更履歴（v0.86.1 まで）に MCP の記載はありません。ネイティブ対応の PR #5694 はマージされずにクローズされています。
- 出典: https://aider.chat/HISTORY.html , https://github.com/Aider-AI/aider/pull/5694

### OpenHands — `openhands`
- CLI 版 [C]: `~/.openhands/mcp.json`（A）、`openhands mcp add <name> --transport stdio <command> -- [args...]`。CLI は「no longer actively maintained」とされています。
- 旧 `config.toml` の `[mcp]` / `stdio_servers` は V0 の形式で、現行版では使いません（検索要約からの情報）。
- デスクトップ版は `~/.openhands/settings.json` を UI で管理します。直接編集しないよう案内されています。
- 出典: https://docs.openhands.dev/openhands/usage/cli/mcp-servers , https://docs.openhands.dev/openhands/usage/settings/mcp-settings

### Factory Droid — `factory-droid`
- [C]: `~/.factory/mcp.json`、`.factory/mcp.json`（親ディレクトリも探す）。形式は A（`type` の既定は stdio）。CLI は `droid mcp add <name> <command...> --type stdio`。
- 出典: https://docs.factory.com/cli/configuration/mcp

### Augment Code（Auggie CLI）— `auggie`
- [C]: `~/.augment/settings.json`、`.augment/settings.json`、`.augment/settings.local.json`。形式は A。CLI は `auggie mcp add <name> --command … --args "…" --env K=V`。IDE 拡張版の設定は [未確認]。
- 出典: https://docs.augmentcode.com/cli/integrations

### Tabnine — `tabnine`（CLI）、`tabnine-ide`（IDE エージェント）
- CLI 版 [C]: ユーザーは `~/.tabnine/agent/settings.json`、ワークスペースは `.tabnine/agent/settings.json`。システム全体は `/Library/Application Support/TabnineCli/settings.json`（macOS）または `/etc/tabnine-cli/settings.json`（Linux）。形式は A。CLI は `tabnine mcp add`。CLI は 2026-12-31 まで保守のみで、後継は OpenCode のプラグイン（`~/.tabnine/opencode/config/opencode.json`）です。
- IDE エージェント [C]（2026-12-20 に公式の mcp-server-config.md を取得）: `~/.tabnine/mcp_servers.json` と `.tabnine/mcp_servers.json`。形式は A で、`env` の中の `$VAR` / `${VAR}` は展開されます。VS Code 拡張 3.335.0 は入れましたが、エージェント本体は実行時にダウンロードされるため、ファイルを読む動作までは確かめていません。
- 出典: https://docs.tabnine.com/main/getting-started/tabnine-cli/features/mcp-server-config

### AnythingLLM Desktop — `anythingllm`
- [C]: `<storage>/plugins/anythingllm_mcp_servers.json`。`<storage>` は macOS が `~/Library/Application Support/anythingllm-desktop/storage`、Windows が `%APPDATA%\anythingllm-desktop\storage`、Linux が `~/.config/anythingllm-desktop/storage`。形式は A（`"anythingllm":{"autoStart":false}` を追加で指定可）。
- 出典: https://docs.useanything.com/mcp-compatibility/overview , https://docs.useanything.com/installation-desktop/storage

### Jan — `jan`
- [実機]（Jan 0.8.8）: 起動すると `~/Library/Application Support/Jan/data/mcp_config.json` が作られ、`{"mcpServers":{…,"active":false},"mcpSettings":{…}}` の形でした。Linux は `~/.local/share/Jan/data`、Windows は `%APPDATA%\Jan\data`（公式文書）。
- 形式: A に `"active": true` を足したもの（`false` のサーバーは起動しない）。Bindery は `active: true` を付けて書き、`mcpSettings` などは残します。編集後はアプリの再起動が必要です。
- 出典: https://www.jan.ai/docs/agent/mcp , https://github.com/janhq/jan/blob/main/src-tauri/src/core/mcp/constants.rs

### BoltAI — `boltai`
- [実機]（BoltAI 3.2.0、無料試用）: `~/.boltai/mcp.json`、トップレベルは `mcpServers`（バイナリ内の文字列「Local MCP Servers (~/.boltai/mcp.json)」）。`~/.cursor/mcp.json` も読みます。macOS 専用です。
- 出典: https://boltai.com/docs/plugins/mcp-servers

### 5ire — `5ire`
- [実機]（5ire 0.15.4、起動と同梱ソース）: 設定は `<userData>/mcp.json`。macOS は `~/Library/Application Support/5ire/mcp.json`、Linux は `~/.config/5ire/mcp.json`、Windows は `%APPDATA%\5ire\mcp.json`。
- 形式: `{"mcpServers":{"bindery":{…,"key":"bindery","isActive":true}}}`。この形で手書きしたファイルは、アプリを再起動しても上書きされずに残りました。
- 出典: https://github.com/nanbingxyz/5ire

### UI のみのクライアント
- **Raycast** — `raycast`: 「Install MCP Server」「Manage MCP Servers」「Import MCP Servers」（`mcpServers` JSON を取り込む）。起動しても MCP の設定ファイルは作られませんでした [実機]。https://manual.raycast.com/ai/model-context-protocol
- **Cherry Studio** — `cherry-studio`: MCP サーバーは内部の SQLite に保存されます [実機]（2.2.8）。Settings → MCP → JSON から取り込み。取り込みのスキーマは `{"mcpServers":{"<name>":{"command","args","env","type"?}}}` で、余計なキーは受け付けません。https://cherryai.com.cn/docs/zh-cn/advanced-basic/extensions/mcp/
- **Msty Studio** — `msty`: Toolbox → Add New Tool → STDIO / JSON。設定は内部 DB にあり、設定ファイルはありません [実機]。https://docs.msty.ai/studio/toolbox/tools
- **Postman** — `postman`: リクエスト単位の MCP クライアントで、エージェント用の登録簿も設定ファイルもありません [実機]。https://learning.postman.com/docs/postman-ai/mcp-requests/create

### ローカル stdio 非対応・終了・対象外
- **Perplexity（Mac）**: 公式に「The Perplexity Mac app doesn't currently support adding your own local (command-based) MCP servers.」とあります。https://www.perplexity.ai/help-center/en/articles/11502712-local-and-remote-mcps-for-perplexity
- **Replit Agent**: リモート MCP のみです。https://docs.replit.com/build/connect-via-mcp
- **Sourcegraph Cody**: Free/Pro は 2025-07-23 に終了し、Enterprise のみ残っています。ローカル MCP は機能フラグで有効にしますが、設定キーは [未確認] です。https://sourcegraph.com/changelog/mcp-context-gathering
- **Plandex**: MCP 対応を確認できませんでした（否定の記述も見つけていません）。クラウド版は 2025-10 から新規受付を停止しています。

### Mistral Vibe CLI — `mistral-vibe`
- [実機]（mistral-vibe 3.2.7、`uv tool` で隔離）: `vibe mcp add bindery --transport stdio --command X --arg Y --env K=V` は `~/.vibe/config.toml` に次を書きました。`$VIBE_HOME` で `~/.vibe` を移せます。プロジェクトの `./.vibe/config.toml` は文書の記載です。
  ```toml
  [[mcp_servers]]
  name = "bindery"
  transport = "stdio"
  command = "X"
  args = ["Y"]

  [mcp_servers.env]
  K = "V"
  ```
- Bindery は `name = "bindery"` の要素（直後の `[mcp_servers.env]` を含む）だけを置き換え、他のサーバーとコメントは残します。
- 出典: https://docs.mistral.ai/vibe/code/cli/mcp-servers

### Grok CLI コミュニティ版（grok-dev）— `grok-cli`
- [実機]（npm の `grok-dev` 1.1.7、実行に bun が必要）: 同梱の `dist/utils/settings.js` で、ユーザー設定は `~/.grok/user-settings.json`、MCP サーバーは `settings.mcp.servers` の**配列**、各要素は `{id,label,enabled,transport:"stdio",command,args,env,cwd}` です。プロジェクトの `.grok/settings.json` は MCP を持ちません（モデル・サンドボックス・LSP のみ）。
- 検知: 実行ファイル名が公式 Grok Build（`grok`）と同じなので、`~/.grok/user-settings.json` の有無で判定します。公式版は `~/.grok/config.toml` で判定します。
- 出典: https://github.com/superagent-ai/grok-cli

### Pi coding agent — `pi`
- [実機]（`@earendil-works/pi-coding-agent` 1.10.0）: `pi mcp add` は `~/.pi/agent/mcp.json` に `{"mcpServers":{"bindery":{"command","args","env"}}}` を書きました。`--local` は `.pi/mcp.json` に書きます（信頼済みプロジェクトのみ）。
- 検知: 実行ファイル `pi`、`~/.pi/agent/`

### その他（候補）
- **IBM Bob** — `ibm-bob`: `~/.bob/settings/mcp.json`、`.bob/mcp.json`、`mcpServers` [C]。https://bob.ibm.com/docs/shell/configuration/mcp/mcp-bobshell
- 未調査の候補: JetBrains Air, LibreChat（`librechat.yaml`）, Open WebUI, Letta, Snowflake Cortex Code, MCPJam, Docker（`sbx mcp add`）
- modelcontextprotocol.io/clients は現在トップページへリダイレクトされます。クライアントの一覧は https://modelcontextprotocol.io/extensions/client-matrix.md にあります。

---

## 残っている未確認事項

2026-12-20 の実機確認のあとも残っているものと、その理由です。

- Visual Studio の stdio の書き方（Windows 専用で、Windows 機がない）
- Copilot for Xcode / Eclipse の `mcp.json` の場所（Xcode は検証機に入っておらず、Apple アカウントと大きなダウンロードが要る。Eclipse のプラグインは未調査）
- Copilot for JetBrains を IDE に入れての動作（プラグインの zip を読んだだけ）
- PearAI を macOS に入れての確認（macOS 版を入手できない）
- Tabnine IDE エージェントが `~/.tabnine/mcp_servers.json` を読む動作（エージェント本体が実行時にダウンロードされる）
- Kilo Code が `kilo.jsonc` / `kilo.json` / `config.json` のどれを優先して編集するか（文書の記載順で実装）
- Muse Code と Pi の Windows でのパス
- Sourcegraph Cody（Enterprise 限定の有料製品）
- JetBrains AI Assistant（有料プラグイン。文書では UI のみ）
- Devin Desktop の旧パス（`~/.codeium/mcp_config.json` と `~/.codeium/windsurf/mcp_config.json` のどちらか。Devin Desktop は未インストール。現行のパスは登録済み）
- Cursor から Grok Build への改名の一次ソース（ドキュメントのリダイレクトは確認済み）
- VS Code がプロファイルの `mcp.json` を廃止するという話（公式の告知は未確認）

アプリのバンドル名は `Trae.app`、`Jan.app`、`BoltAI.app`、`Cherry Studio.app`、`5ire.app`、`Msty.app`、`Raycast.app`、`Postman.app`、`Visual Studio Code.app`、`Claude.app` を実機で、`Zed.app`、`Warp.app`、`LM Studio.app`、`Devin.app`、`Kiro.app` を Homebrew cask の定義で確認しました。
