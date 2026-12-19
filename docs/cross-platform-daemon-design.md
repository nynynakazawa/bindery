# クロスプラットフォーム常駐同期の設計

この文書は、Bindery を macOS・Linux・Windows の3OSで同じように動かし、5分おきの定期同期を
常駐 daemon に置き換え、複数エージェントの同時編集をリースと自動マージで扱うための設計です。
暗号フォーマット、manifest、Git の使い方は [sync-design.md](sync-design.md) のままで、この文書は
それを変えません。変える場合はその節で理由を書きます。

フェーズの区切りは次のとおりです。

| フェーズ | 範囲 |
| --- | --- |
| A | この設計書、プラットフォーム抽象化（scheduler 3OS 分岐、プロセス終了、鍵保管の明示）、パス・改行正規化 |
| B | `bindery daemon`、`bindery sync --now`、エージェント Stop フック、scheduler の daemon モード |
| C | リース、`bindery notes ...`、自動マージ二段構え |
| D | クライアントレジストリ、`bindery clients ...`、クライアント別権限 |
| GUI / CI | Electron トレイ常駐（daemon 子プロセス管理）、GitHub Actions 3OS マトリクス |

後続フェーズと GUI が依存する外部契約（CLI の JSON、権限キー、環境変数、終了コード）は
[§12 契約](#12-契約後続フェーズと-gui-が依存する外部仕様) にまとめます。ここに書いた形は互換性の約束で、
変えるときはこの文書を先に直します。

## 1. 全体アーキテクチャ

```text
┌──────────── 端末 ────────────────────────────────────────────────────────┐
│                                                                           │
│  Claude Code / Codex / Antigravity / その他の MCP クライアント             │
│        │ stdio (MCP)            BINDERY_CLIENT=<id>                       │
│        ▼                                                                  │
│  bindery serve（クライアントごとに1プロセス）                               │
│        │ 権限チェック → リース取得 → Vault ロック → atomic write            │
│        ▼                                                                  │
│  Vault（平文 Markdown）◀────── 人間の直接編集（Obsidian 等）               │
│        ▲  ファイル監視                                                    │
│        │                                                                  │
│  bindery daemon（Vault ごとに1プロセス）                                   │
│        │ デバウンス → run_sync（sync_lock）                                │
│        │ git ls-remote で受信確認 / 30分フォールバック                      │
│        ▼                                                                  │
│  <state-dir>/sync/<vault-key>/repo（暗号文のみ） ── ssh/file ──▶ リモート   │
│                                                                           │
│  Electron GUI（トレイ常駐）                                                │
│     ├─ 子プロセス: bindery daemon --json（NDJSON イベントを読む）           │
│     └─ 都度起動: bindery clients/notes/sync ... --json                     │
└───────────────────────────────────────────────────────────────────────────┘
```

判断と理由:

- **振る舞いはすべて Python コアに置く。** GUI は表示と操作だけを担い、同期・権限・リースの判断を
  持ちません。CLI から使う人、GUI から使う人、エージェントのフックから使う人が同じコードを通るので、
  3OS × 3経路の組み合わせごとに挙動がずれることがありません。GUI と CLI の境界は JSON を出す
  サブコマンドに限ります。IPC ソケットやローカル HTTP サーバーは作りません。認証・ポート競合・
  ファイアウォールのダイアログという、3OS で別々に壊れる部品を増やさないためです。
- **daemon は Vault ごとに1つ。** 同じ Vault に複数の daemon が走っても `sync_lock` で直列化されるので
  壊れはしませんが、監視と fetch が重複します。daemon は起動時に `<sync-root>/daemon.lock` を
  非ブロッキングで取り、取れなければ「既に動いている」と報告して終了します（§4.6）。
- **MCP サーバーは同期しない。** サーバーはクライアントのプロセスに紐づき、セッションが終われば消えます。
  ネットワーク待ちをツール呼び出しに混ぜないため、同期は daemon（またはフックからの依頼）に任せます。
  サーバーは従来どおり state の適用世代を見て増分再索引するだけです。

## 2. プラットフォーム抽象化

### 2.1 置き場所と分岐の仕方

OS ごとの違いは `bindery/platforms.py` に集めます。対象は次の3つです。

1. **定期実行の登録先**（scheduler）: macOS は launchd の LaunchAgent、Linux は systemd user の
   service + timer、Windows はタスクスケジューラ（`schtasks`）。
2. **子プロセスのツリー終了**: git が起動した ssh まで確実に止める方法。
3. **鍵の保管先の既定**: macOS だけ Keychain、それ以外はファイル。

判断と理由:

- **`sys.platform` は呼び出し時に読む。** import 時に決めると、テストで `sys.platform` を差し替えても
  分岐が変わらず、Windows 分岐を Linux の CI で検証できません。実機のない Windows 分岐は、
  `sys.platform = "win32"` にした状態で生成されるファイル内容・パス・実行コマンドをユニットテストで
  固定して担保します。
- **プロセス操作は「その API があるか」で分岐する。** `os.killpg` と `start_new_session` は POSIX にしか
  ありません。ここを `sys.platform` で分けると、テストで win32 を装った瞬間に実際の git 実行が
  Windows 用の引数で壊れます。プロセスまわりは実 OS の能力（`hasattr(os, "killpg")`）で分け、
  方針（どの scheduler を使うか、どのファイル名を書けるか）は `sys.platform` で分けます。
- **未対応 OS は明示的に失敗する。** 以前は `darwin` 以外をすべて systemd とみなしていたため、
  Windows で `sync install --write` を実行すると `~/.config/systemd/user` に unit を書いて
  `systemctl` の起動に失敗していました（フェーズ A で修正）。FreeBSD など3OS以外は
  「対応する scheduler がない」と報告し、何も書きません。

### 2.2 scheduler の3分岐

| OS | 種別名 (`scheduler_kind`) | 書くもの | 登録コマンド |
| --- | --- | --- | --- |
| macOS | `macos` | `~/Library/LaunchAgents/com.bindery.sync.<key>.plist` | `launchctl bootout`（失敗可）→ `launchctl bootstrap gui/<uid> <plist>` |
| Linux | `systemd` | `~/.config/systemd/user/bindery-sync-<key>.service` と `.timer` | `systemctl --user daemon-reload` → `enable --now <timer>` |
| Windows | `windows` | `<state-dir>/sync/<vault-key>/scheduler-task.xml`（UTF-16） | `schtasks /Create /TN Bindery\Sync-<key> /XML <xml> /F` |

`<key>` は Vault の絶対パスから作る `vault_key`（SHA-256 先頭32桁）です。

Windows の判断と理由:

- **`/TR` ではなくタスク XML を使う。** `schtasks /TR` は実行コマンドを1つの文字列で受け取り、
  261文字を超えると拒否します。Python の絶対パス、Vault、state dir を並べると容易に超えますし、
  空白を含むパスの引用規則も `cmd.exe` とタスクスケジューラで食い違います。XML の `<Exec>` は
  `<Command>` と `<Arguments>` を分けて持てるので、長さ制限と引用の問題を避けられます。引数は
  Windows の `CreateProcess` 規則（`subprocess.list2cmdline`）で連結します。
- **XML は UTF-16（BOM 付き）で書く。** `schtasks /XML` は UTF-8 の XML を、非 ASCII を含むと
  読み違えることがあります。ユーザー名や Vault 名に日本語が入るのは普通なので、ドキュメントどおり
  UTF-16 にします。
- **ログオン中のみ実行（`InteractiveToken`）。** パスワードを保存せずに登録でき、Vault がユーザーの
  プロファイル内にあるという前提とも合います。ログオフ中に同期しないのは、5分タイマーの他 OS と
  同じ「ユーザーセッションの仕事」という扱いです。
- **`pythonw.exe` があればそれで起動する。** コンソール版の `bindery.exe` をタスクから起動すると、
  5分ごとに黒いウィンドウが一瞬開きます。同じ venv の `pythonw.exe -m bindery` は窓を出しません。
  venv の外のインタプリタに出ていかない（`import bindery` できなくなる）点は既存の macOS/Linux と
  同じ方針で、`sys.executable` を resolve しません。
- **`MultipleInstancesPolicy=IgnoreNew`。** 前回の同期が長引いているときに次を重ねて起動しません。
  重なっても `sync_lock` が守りますが、無駄なプロセスを作らないためです。
- **導入済み判定は XML ファイルの有無で行う。** `sync status` は頻繁に呼ばれ、そのたびに
  `schtasks /Query` を起動すると Windows では数百ミリ秒かかります。macOS の plist、Linux の unit と
  同じく「Bindery が書いたファイルがあるか」で判定します。登録と XML がずれた場合
  （ユーザーがタスクを手で消した等）は `sync install --write` をもう一度実行すれば `/F` で揃います。

### 2.3 子プロセスのツリー終了

git の fetch/push は ssh を子として起動し、git だけを殺すと ssh が残って接続と相手側の
`git-upload-pack` を握り続けます（既存コメントのとおり）。

- POSIX: 従来どおり `start_new_session=True` で新しいセッションに入れ、タイムアウト時に
  `os.killpg(pid, SIGKILL)`。
- Windows: `CREATE_NEW_PROCESS_GROUP` で起動し、タイムアウト時に `taskkill /PID <pid> /T /F` で
  子孫ごと終了。`taskkill` が使えない場合は `Popen.kill()` に落とします（git 本体は止まる）。
  以前は Windows で `os.killpg` が存在せず `AttributeError` で同期全体が落ちていました。

### 2.4 鍵の保管先

| OS | `--key-store auto` の保管先 | 保護 |
| --- | --- | --- |
| macOS | Keychain（service `bindery-sync`）。非対話セッションで `-25308` のときだけファイル | Keychain のアクセス制御 |
| Linux | `<state-dir>/sync/<vault-key>/master.key`（ファイル） | ディレクトリ 0700、ファイル 0600 |
| Windows | 同上（ファイル） | `chmod` は読み取り専用属性しか変えないため、**プロファイルディレクトリの ACL**（既定で本人・SYSTEM・Administrators のみ）に依存 |

判断と理由:

- **Linux の Secret Service（GNOME Keyring / KWallet）と Windows の資格情報マネージャー / DPAPI は
  今回使わない。** Secret Service は D-Bus セッションとロック解除済みのキーリングを要し、
  SSH 経由のヘッドレス機や systemd user timer からは使えないことが多く、`keyring` 依存も増えます。
  Windows の DPAPI は ctypes で依存なしに呼べますが、鍵ファイルを他機へ移す復旧手順
  （`sync key export`）との整合を設計し直す必要があるため、後続の選択肢として残します。
- **ファイル保管であることをコードとドキュメントの両方に明示する。** `sync status --json` の
  `key_store` は実際の保管先（`keychain` / `file`）を返し、`platforms.key_store_description()` が
  OS ごとの保護の説明文を返します。GUI はこれを表示します。端末のバックアップに state dir が
  含まれると鍵も含まれる点は sync-design.md のとおりです。

## 3. パス・改行の正規化

Vault は3OSのファイルシステム（APFS・ext4・NTFS）を行き来します。それぞれ「同じ名前」の定義が違い、
改行の慣習も違います。方針は **「リモートに載る形（正規形）を1つに決め、正規形にできないものは
黙って変えずに止めるか報告する」** です。

### 3.1 正規形

| 項目 | 正規形 |
| --- | --- |
| パス区切り | `/` |
| パスの Unicode | NFC |
| `.md` の改行 | LF（`\n`） |
| `.md` 以外 | バイト列そのまま |

### 3.2 改行（CRLF → LF）

- `.md` を読むときは `\r\n` を `\n` に置き換えたバイト列を内容とみなし、manifest の SHA-256・サイズ・
  暗号化する本文はすべてこの正規化後のバイト列で作ります。単独の `\r` は変えません
  （古い Mac 形式は現実に来ないうえ、本文中の意図的な文字を壊す可能性があるため）。
- 端末上のファイルが CRLF のままでも、内容が同じなら **書き換えません**。比較はすべて正規化後の
  ハッシュで行うので、CRLF のファイルは「変更なし」として扱われます。
- 同期がファイルを書くとき（リモートの変更を適用するとき）は LF で書きます。
- 理由: Windows のエディタが保存のたびに CRLF に変えると、他機の LF 版と常に「両側変更」になり、
  内容が同じでも衝突コピーが増えます。ハッシュ側で吸収すれば、ユーザーのファイルを書き換えず
  （Obsidian の mtime を動かさず）、衝突を作りません。
- 移行: 旧版が CRLF のまま送った版は、受け取った端末で一度だけ「ローカル変更」として LF 版が
  送り直され、次の周回で収束します。旧版との混在で停止はしません。
- 改行だけを変えた編集はリモートに送られません。これは意図した挙動です。

### 3.3 Unicode NFC

- ローカルで見つけたファイル名が NFC でない（macOS の HFS+ 由来や、NFD で名前を作るツールが
  作ったファイル）場合:
  1. NFC 形の名前で同じファイルに到達できる（APFS など正規化を無視するファイルシステム）なら、
     ファイルはそのままにして NFC 形のパスで扱います。
  2. NFC 形の名前が別のファイルとして存在する（ext4 で NFD と NFC の2ファイルが並ぶ）なら、
     どちらを残すか決められないので `blocked` にし、両方のパスを報告します。
  3. どちらでもなければ、Vault ロック下でファイル名を NFC 形に改名し、`normalized_paths` として
     報告します。内容は変えません。
- リモートの manifest に NFC でないパスがあれば、正規の Bindery は作らない入力なので、従来どおり
  `blocked` にします。

### 3.4 大文字小文字の衝突

- `Note.md` と `note.md` のように casefold で一致する別パスが、ローカル・base・リモートのどこかに
  同時に存在すると `blocked` にし、両方のパスを報告します（既存の挙動を維持し、メッセージを明確化）。
- 理由: macOS・Windows の既定は大文字小文字を区別しないので、片方を書くともう片方を上書きします。
  どちらを残すかは人が決めることです。
- 既知の制約: 大文字小文字だけの改名（`note.md` → `Note.md`）も base とローカルで衝突として
  止まります。改名は別名で一度同期してから戻すか、両端末で同じ改名をしてから同期してください。
  自動対応は削除と書き込みの順序を OS ごとに変える必要があり、フェーズ A では行いません。

### 3.5 Windows で書けない名前

次のいずれかを含むパスを「Windows で表現できないパス」とします。

- 文字 `< > : " | ? *`、制御文字（U+0000〜U+001F）
- 末尾が空白またはピリオドで終わるパス要素
- 予約名 `CON PRN AUX NUL COM1〜COM9 LPT1〜LPT9`（大文字小文字を問わず、拡張子付きでも。
  例 `con.md`、`Aux.txt`）

扱い:

| 端末 | 挙動 |
| --- | --- |
| macOS / Linux | 通常どおり同期し、`unportable_paths` として報告する（Windows 端末を加えると届かないため改名を促す） |
| Windows | そのパスを **書かず、削除もせず**、リモートの版をそのまま manifest に残して送り直す。`unportable_paths` として報告する |

- 理由: 1つのファイル名のせいで Windows 端末の同期全体を止めると、他の全ノートが届かなくなります。
  黙って捨てると、Windows 端末が「そのファイルは削除された」と送り返して他端末から消えます。
  境界外パスと同じく「この端末では触らないが、共有の manifest からは消さない」が最も壊さない扱いです。
- POSIX でファイル名にバックスラッシュを含むものは、Bindery の内部でパス区切りに変換されてしまい
  正しく読めないため、同期対象から外して `skipped_paths` に報告します（従来は誤ったパスで
  読み込みに失敗していました）。

## 4. daemon

### 4.1 起動と単一インスタンス

`bindery daemon [--vault ...] [--state-dir ...] [--json]` は前景で動き続けます。

- 起動時に `<sync-root>/daemon.lock` を非ブロッキングで取得します。取れなければ
  `{"event":"already_running","pid":<pid>}` を出して終了コード 3 で終わります。
- `<sync-root>/daemon.json` に pid、起動時刻、最終イベント、次回確認時刻、状態を atomic に書きます。
  `sync status --json` はこれを `daemon` キーとして返します。
- `--json` のときは標準出力に1行1イベントの JSON（NDJSON）を出します（§12.6）。
- **標準入力の EOF を停止要求として扱います**（`--json` 時、または `--exit-on-stdin-eof`）。
  Windows には SIGTERM がなく、親（GUI）が異常終了しても子が残ります。パイプは親が消えると必ず
  閉じるので、これが3OS共通で孤児を残さない唯一の手段です。POSIX では SIGTERM/SIGINT でも止まります。

### 4.2 ファイル監視とデバウンス即時同期

- 監視には **`watchfiles`** を使います（新規依存、§11）。Vault 配下の変更イベントのうち、
  同期境界（`_boundary_excluded`）の外と `*.tmp`（atomic write の途中ファイル）を捨てます。
- **デバウンス**: 最後のイベントから 2 秒静かになったら同期します。ただし最初のイベントから
  10 秒経ったら静かでなくても同期します。エージェントが連続して書いている間も 10 秒以内に
  他端末へ届き、保存のたびに fetch/push しないための折衷です。
- **自分の書き込みの抑止**: 同期の適用中に起きたイベントは、適用後の再走査が内容ハッシュで比較する
  ので、空振りの同期（コミットなし）にしかなりません。それでも fetch が1回余計に走るため、
  適用で書いたパスとハッシュを覚えておき、一致するイベントは捨てます。
- 監視が使えない（`watchfiles` が import できない、ネットワークドライブで通知が来ない、
  inotify の上限）場合は、5 秒間隔のポーリング走査（mtime とサイズ）に落ちて `watcher: "polling"` と
  報告します。

### 4.3 リモートの軽量受信確認

- 30〜60 秒ごと（45 秒 ± 15 秒のジッタ）に `git ls-remote <remote> refs/heads/main` を実行し、
  返ったコミットが state の `base_commit` と違えば同期します。
- 理由: `ls-remote` は ref の広告だけを受け取り、オブジェクトを転送しません。毎回 fetch するより
  通信量が桁違いに小さく、複数端末の確認が同時に来てもリモートの負荷になりません。ジッタは
  複数端末の確認が揃って同じ瞬間に来るのを避けるためです。
- オフライン（`_is_offline_error`）が続く場合は間隔を倍々に伸ばし、上限 5 分にします。
  スリープ復帰（単調時計と壁時計の差の急変）を検知したら直ちに確認します。
- ssh の ControlMaster による接続再利用は Windows の OpenSSH が対応していないため使いません。

### 4.4 フォールバックの定期同期

監視イベントの取りこぼし（通知キューのあふれ、スリープ中の変更、監視の再起動）に備え、
イベントの有無にかかわらず **30 分ごと** に完全な同期を実行します。同期は冪等で、変更がなければ
コミットを作りません。

### 4.5 既存の 5 分タイマーからの移行

- `sync install` に `--mode {timer,daemon}` を加えます。`daemon` は OS の scheduler に
  「ログイン時に `bindery daemon` を起動し、落ちたら再起動」を登録します。
  - macOS: plist の `RunAtLoad` + `KeepAlive`（`StartInterval` なし）
  - Linux: `Type=simple`、`Restart=on-failure` の service（timer なし、`WantedBy=default.target`）
  - Windows: ログオントリガーのタスク、`RestartOnFailure`、`ExecutionTimeLimit=PT0S`
- `--mode daemon --write` は同じ Vault の timer 登録を外してから daemon を登録します（逆も同様）。
  両方が同時に残っても `sync_lock` で直列化され壊れはしませんが、無駄なので片方にします。
- 既定はフェーズ B では `timer` のままにし、daemon が安定した後のリリースで `daemon` に切り替えます。
  既存のタイマー導入済み環境は何もしなくても動き続けます。
- GUI が daemon を子プロセスとして起動する場合、OS 側の daemon が既に動いていれば §4.1 の
  `already_running` で GUI は監視役に回ります（`daemon.json` と `sync status --json` を読む）。
  これで「GUI から使う人」と「GUI を使わず OS に常駐させる人」が同じ daemon を共有します。

### 4.6 状態の報告

daemon は各同期の結果（`run_sync` の `SyncResult`）をそのまま state に残すので、
`sync status --json` の既存の項目（`git`、`index`、`blocked_reason` 等）はそのまま使えます。
daemon 固有の項目は `daemon` キーの下に置きます: `running`、`pid`、`watcher`
（`native` / `polling`）、`last_event_at`、`next_remote_check_at`、`last_remote_check`。

## 5. `bindery sync --now` とエージェントの Stop フック

- `bindery sync --now` は「今すぐ同期してほしい」という依頼です。
  - daemon が動いていれば `<sync-root>/sync-now.request` を atomic に作って **即座に終了コード 0** で
    返ります。daemon はこのファイルを監視対象に含め、デバウンスを飛ばして同期します。
  - daemon がいなければ、その場で `run_sync` を実行します。`sync_lock` は従来のように即座に
    諦めず、最大 30 秒待ちます。
  - `--wait` を付けると daemon がいる場合も結果が出るまで待ちます（最大 `--timeout` 秒）。
- 理由: Stop フックはエージェントの応答完了ごとに走るので、ネットワーク待ちで数秒〜数十秒
  ブロックすると体感が悪化します。daemon に依頼して即座に戻るのが既定で、daemon がいないときだけ
  自分で同期します。
- フックの登録（フェーズ B、`bindery install --hooks`。実装は §13.3）:
  - Claude Code: `~/.claude/settings.json` の `hooks.Stop` に `bindery sync --now --quiet` を追加
    （実装では `bindery hook claude`。§13.3）。
  - Codex: `config.toml` の `notify`（ターン完了で起動されるプログラム）に同コマンドを追加。
    既存の `notify` がある場合は上書きせず、追加できないことを報告します。
  - Antigravity・その他: フック機構がないか不明なものは登録しません。MCP 経由の書き込みは Vault に
    落ちるので daemon の監視で拾えます。フックは遅延を縮めるための加速であり、なくても正しさは
    変わりません。
- フックのコマンドも `BINDERY_CLIENT` を付けて登録し、daemon のログでどのクライアントの依頼か
  分かるようにします（実装では `bindery hook <client>` の引数で渡し、`hook` が設定します）。

## 6. リース

### 6.1 目的と性質

同じノートを複数のエージェント（同じ端末でも別端末でも）が同時に書くと、同期時に衝突コピーが
できます。リースは「いまこのノートを書いているのは誰か」を共有し、衝突を **起きる前に** 減らす
ための **助言的なロック** です。同期そのものを止めることはありません。

- 期限は **10 分**。保持者はハートビートで延長します（2 分ごと）。
- 端末内では強く（ファイルロック下で判定）、端末間では同期の遅延分だけ弱く（最大で同期間隔程度
  遅れて見える）働きます。端末間で同時に取れてしまう競合は、§7 の自動マージが受け止めます。

### 6.2 保存場所

- 端末内のリース表: `<state-dir>/leases-<vault-key>.json`（`file_lock` で保護）。
- 端末間: 暗号化 manifest の文書に `leases` キーとして載せます（`{"<path>": {"holder", "expires_at"}}`）。
  取得時と解放時、および残り期限が 5 分を切ったときの同期でだけ更新し、ハートビートのたびには
  送りません。
- 理由: リースを Vault 内のファイルにすると、ハートビートごとにコミットが増え、更新頻度という
  メタデータがリモートに漏れ、平文の Vault を汚します。manifest に載せれば暗号化され、
  通常の同期に相乗りします。manifest の `version` は上げません。旧版は未知のキーを無視し、
  再送時に落とすだけなので、リースが伝わらないだけで壊れはしません。

### 6.3 保持者

`holder` は `"<client>@<machine>"` の文字列です。`client` は環境変数 `BINDERY_CLIENT`
（未設定なら `unknown`）、`machine` は同期の machine label です。GUI からの書き込みは `gui`
を使います。

### 6.4 取得のタイミング

- MCP の `memory_write` は **書き込みの前に** リースを取得します。他者が有効なリースを持っていれば
  書かずに `lease_held` エラー（保持者と期限つき）を返します。自分のリースなら延長します。
  取得したリースはサーバープロセスが生きている間ハートビートし、プロセス終了時に解放します。
- `memory_learn` はリースを取りません。ジャーナルへの追記は端末ごと・日ごとのファイルで、
  追記同士は §7 の 3-way マージで衝突なく合流するためです。
- `bindery notes write` も同じ規則で取得し、取れなければ終了コード 3 と
  `{"ok":false,"error":"lease_held","lease":{...}}` を返します。

### 6.5 直接編集の検知と push 保留

MCP 経由の書き込みは、リースに「最後に書いた内容の SHA-256」を記録します。同期の走査で、
**他者が有効なリースを持つパス** の現在のハッシュが、その記録とも base とも違えば、それは
リース保持者以外による直接編集（人間のエディタ、ファイル操作ツールで MCP を迂回したエージェント）
です。

- そのパスの **ローカル変更の送信だけを保留** し（既存の秘密情報保留と同じ仕組み）、ほかのパスは
  通常どおり同期します。リモートからの変更は受け取り、両側変更になれば §7 でマージします。
- 保留は `lease_deferred_paths` として報告し、リースが解放または期限切れになった次の同期で送ります。
- 理由: 保持者が書いている最中に別の版を送ると、保持者側で必ず衝突になります。手元に置いて
  リース終了後に一度だけ合流させるほうが、衝突の回数が少なく、結果も読みやすくなります。
  ファイルは書き換えないので、人間の編集が失われることはありません。

## 7. 自動マージの二段構え

両側が同じ Markdown を変更したとき、現在は内容ハッシュの大きい版を元のパスに置き、もう一方を
`.conflict-<sha12>.md` に書きます。これを次の二段で減らします。**どの段が失敗しても、現在の
「両版保持」に落ちる** のが不変条件です。

### 7.1 第一段: 決定的 3-way マージ

- base の内容（受理済み manifest の object）、ローカル、リモートの3版を `git merge-file -p` で
  マージします。git は同期の必須依存なので、新しい依存を増やしません。3OS で同じ結果になり、
  同じ入力からは常に同じ出力が出ます（どの端末がマージしても同じ版になる）。
- 一時ファイルは Vault ではなく `<sync-root>/merge/`（0700）に作り、終わったら消します。
- 衝突なくマージできれば、その結果を元のパスに書き、衝突コピーは作りません。
- base が取れない（初回同期、base の object がない）場合は第一段を飛ばします。

### 7.2 第二段: 設定した任意の CLI（`merge_command`）

- 第一段で衝突が残ったときだけ、`<state-dir>/settings.json` の `merge_command` を実行します。
  値は **argv の配列** です（例: `["claude", "-p", "Merge {local} and {remote} (base {base}) into {output}"]`）。
- 置換できるのは `{base}` `{local}` `{remote}` `{output}` `{path}`（Vault 相対パス）だけで、
  シェルは介しません。シェル文字列を受け付けないことで、ノート名や内容によるコマンド注入を
  構造的に防ぎます。同じ値は環境変数 `BINDERY_MERGE_BASE` などでも渡します。
- **同期のロックの外で実行します。** 同期中は第一段までを行い、第二段が必要な衝突はいったん
  従来どおり両版保持で確定させ、`pending_merges` に base の object を記録します。同期後に
  リゾルバが `merge_command` を走らせ、結果を検証して、Vault ロック下で
  「元パスと衝突コピーが記録時のハッシュのままなら」元パスへ書き、衝突コピーを消します。
  これは通常のローカル編集として次の同期で送られます。理由: LLM を使う CLI は数十秒〜数分かかり、
  その間 `sync_lock` を握ると他の同期と MCP の書き込みが止まるためです。
- 既定は未設定（第二段なし）です。LLM の CLI を指定すると **ノートの平文がその CLI
  （と、それがクラウドなら外部サービス）に渡ります**。設定画面とドキュメントでこれを明示します。
- タイムアウト 120 秒（`merge_timeout_seconds` で変更可）。標準入力は閉じ、作業ディレクトリは一時
  ディレクトリです。

### 7.3 結果の検証

`merge_command` の結果は次をすべて満たす場合だけ採用します。

- 終了コード 0 で、`{output}` が存在し UTF-8 として読める
- 衝突マーカー（`<<<<<<<`、`=======` 単独行、`>>>>>>>`）を含まない
- 空でない（両版とも空だった場合を除く）。サイズが両版の大きい方の 2 倍 + 4 KiB 以下
- 先頭に YAML front matter があれば、閉じの `---` があり壊れていない
- 両版のどちらにもなかった秘密情報らしき内容（`redact.contains_secret`）を新たに含まない

### 7.4 失敗時の報告と認証切れ

- 検証に失敗したら両版保持のまま `merge_failures`（パス、理由、時刻）に記録し、daemon は
  `merge_failed` イベントを出します。
- 終了コードが非ゼロで、標準エラーに認証失敗を示す語（`unauthorized`、`401`、`not logged in`、
  `login`、`authenticate`、`expired` など）があれば `merge_auth_required` を立て、daemon は
  `auth_required` イベントを出して GUI が通知します。以後は設定が変わるか 1 時間経つまで第二段を
  試みません。失敗し続けるコマンドを衝突のたびに起動しないためです。

## 8. MCP 対応エージェントの全面対応（レジストリ駆動）

- 対応クライアントの定義を、コードの分岐ではなく **レジストリ**（`bindery/clients_registry.py` の
  データ）に置きます。各項目は `id`、`label`、`group`（`major` / `other`）、検出方法
  （実行ファイル名、設定ディレクトリ）、設定ファイルの OS 別パス、書式（`mcpServers` JSON、
  VS Code の `servers` JSON、Codex の TOML など。一覧は `clients_registry.FORMATS`）、フック対応の有無を持ちます。
- 新しいクライアントへの対応は原則としてレジストリへの1項目の追加で済みます。書式の種類だけが
  コードです。
- `major` は GUI で個別に表示し個別に権限を設定するクライアント（Claude Code、Codex、
  Antigravity、Gemini CLI、Cursor、VS Code など、利用者が多いもの）。`other` は GUI で
  **「その他のAI」グループ** にまとめ、権限を1組で共有します。
- `bindery install` は各クライアントの MCP 設定に `env.BINDERY_CLIENT=<id>` を書きます。
  サーバーはこれで呼び出し元を識別します。未設定（旧版で登録した設定）の場合は、既存の
  実行ファイル名による推定にフォールバックし、それでも不明なら `other` とみなします。

## 9. クライアント別の権限

- 権限キーは `search read write learn review links reindex status` の8つで、それぞれ
  `memory_<key>` ツールに対応します。
- 既定は **すべて ON** です。設定は `<state-dir>/permissions.json` に保存し、同期しません
  （端末ごとに入っているクライアントが違い、権限はその端末の方針であるため）。
- **強制はサーバー側** で行います。各ツール呼び出しの冒頭で `BINDERY_CLIENT` の権限を確認し、
  OFF なら何もせずに `permission denied: <key> is turned off for <client> in Bindery` を返します。
  `tools/list` からも外しますが、クライアントがツール一覧をキャッシュするため、こちらは表示上の
  補助にすぎません。理由: クライアント側の設定（ツールの許可リスト等）はクライアントごとに形式が違い、
  利用者が自由に変えられるので、強制の根拠になりません。
- 設定ファイルは mtime を見て再読込するので、GUI で切り替えるとサーバーの再起動なしで次の呼び出しから
  効きます。
- `bindery notes ...` は利用者本人の操作なので権限の対象外です。

## 10. GUI（3OS）と CI

### 10.1 Electron トレイ常駐

- macOS はメニューバー（時計の横）、Windows は通知領域、Linux は AppIndicator（StatusNotifierItem）に
  常駐します。GNOME で拡張がなくトレイが出ない環境では、通常のウィンドウとして起動します。
- メインプロセスが `bindery daemon --json` を子プロセスとして起動し、NDJSON のイベントを読みます。
  子が異常終了したら 1, 2, 4 … 最大 60 秒の間隔で再起動します。終了時は標準入力を閉じ（§4.1）、
  5 秒待って残っていれば強制終了します。`already_running` を受けたら OS 側の daemon に任せ、
  `sync status --json` の定期読み取りに切り替えます。
- 一覧・権限・ノート操作は都度 `bindery clients|notes|sync ... --json` を起動して行います。
- `bindery` の場所は PATH、または設定で指定したパスから探します。

### 10.2 CI 3OS マトリクス

- GitHub Actions で `ubuntu-latest`、`macos-latest`、`windows-latest` × Python 3.11 / 3.13 を回し、
  `uv run --with pytest python -m pytest -q` を実行します。
- Windows のランナーでは `git config --global core.autocrlf false` を先に設定します（テストの
  フィクスチャを CRLF に変えられないため）。
- POSIX 専用の挙動（シンボリックリンク、`chmod`、`/bin/sh`、`killpg`）を使うテストは
  `skipif` で理由を書いて除外し、Windows 分岐は `sys.platform` を差し替えたユニットテストで
  Linux 上でも検証します。

## 11. 依存の追加

| 依存 | 使う場所 | 理由 | 検討して退けた代替 |
| --- | --- | --- | --- |
| `watchfiles` | daemon の監視（フェーズ B） | Rust の `notify` を使い、macOS FSEvents・Linux inotify・Windows ReadDirectoryChangesW を1つの API で扱える。3OS とも wheel が配布されコンパイラ不要。uvicorn 等で広く使われている | `watchdog`（OS ごとの観測者の挙動差が大きく、macOS で C 拡張のビルドが要る場合がある）、自前のポーリングのみ（数千ノートで遅延と CPU が増える。フォールバックとしては持つ） |

フェーズ A では依存を追加しません。3-way マージは既存の git、Windows のタスク登録は標準ライブラリと
`schtasks`、鍵はファイルで扱います。

## 12. 契約（後続フェーズと GUI が依存する外部仕様）

### 12.1 共通

- `--json` を付けたコマンドは標準出力に JSON を1つだけ出します（`daemon --json` は NDJSON）。
  人向けの文言は標準エラーに出します。
- 時刻は ISO 8601 の UTC、秒精度、`Z` 終端（例 `2026-12-19T09:30:00Z`）。
- パスは Vault 相対、`/` 区切り、NFC。
- 失敗時は非ゼロで終了し、`{"ok": false, "error": "<code>", "message": "<人向け>"}` を出します。

| 終了コード | 意味 |
| ---: | --- |
| 0 | 成功 |
| 1 | 一時的な失敗（通信、I/O） |
| 2 | 人の判断が要る（`blocked`、不正な入力、権限キーやクライアント ID が不明） |
| 3 | 他者が保持している（`lease_held`、`daemon` の `already_running`） |

### 12.2 環境変数

| 変数 | 意味 |
| --- | --- |
| `BINDERY_CLIENT` | 呼び出し元クライアントの ID（レジストリの `id`）。MCP サーバー、フック、CLI が読む。未設定は `unknown`、権限判定では `other` |

### 12.3 権限キー

`search`, `read`, `write`, `learn`, `review`, `links`, `reindex`, `status`

### 12.4 clients

```text
bindery clients list --json
```

```json
{"clients": [
  {"id": "claude", "label": "Claude Code", "group": "major", "detected": true,
   "permissions": {"search": true, "read": true, "write": true, "learn": true,
                   "review": true, "links": true, "reindex": true, "status": true}}
]}
```

- `group` は `"major"` または `"other"`。`other` のクライアントは同じ `permissions` を共有します。
- 追加の項目（フェーズ D 実装時に追加。読み飛ばしてよい）: 各クライアントの `registrable`
  （`bindery install <id> --write` で設定ファイルに書けるか。`false` は手で貼る）と `verified`
  （登録方法を公式情報で確認できたか）、トップレベルの `other.permissions`（「その他のAI」と、
  `BINDERY_CLIENT` が未設定・未知のクライアントに効く1組）。
- 引数なしの `bindery clients --json`（`connections` を含む旧ダッシュボード用の形）は変えません。

```text
bindery clients set <id|other> <permission> on|off --json
```

- `<id>` に `other` を指定すると「その他のAI」グループ全体を設定します。`other` グループに属する
  個別 ID を指定した場合もグループ全体に効きます（グループで1組という約束を崩さないため）。
- 成功時 `{"ok": true, "id": "<id|other>", "permission": "<key>", "value": true|false}`。
  不明な ID・キーは終了コード 2。

### 12.5 notes

```text
bindery notes list --json
```

```json
{"notes": [
  {"path": "project/decision.md", "title": "Decision", "updated_at": "2026-12-19T09:30:00Z",
   "tags": ["sync"], "passages": 4, "embedded": 4,
   "lease": null}
]}
```

- `title`: front matter の `title`、なければ最初の `#` 見出し、なければファイル名（拡張子なし）。
- `updated_at`: ファイルの mtime。`passages`: 索引の passage 数。`embedded`: そのうち埋め込み済みの数。
- `lease`: `null` または `{"holder": "<client>@<machine>", "expires_at": "<ISO8601>"}`。

```text
bindery notes show <path> --json
```

`{"path", "title", "content", "updated_at", "tags", "lease"}`。`content` はファイルの全文。

```text
bindery notes write <path> --json      # 本文は標準入力（UTF-8）
```

- 成功: `{"ok": true, "path": "<path>", "sync": {...}}`、終了コード 0。`sync` は追加の項目で、
  daemon に依頼したら `{"requested": true, "request_id"}`、その場で同期したら
  `{"requested": false, "exit_code": <int>}`、同期が未設定なら `exit_code: null`。
- リース中: 終了コード 3、`{"ok": false, "error": "lease_held", "lease": {"holder", "expires_at"}}`。
- 書き込みはリースを取得してから Vault ロック下で atomic に行い、索引を更新し、daemon に
  同期を依頼します（`sync --now` と同じ経路）。

### 12.6 daemon と sync

```text
bindery daemon [--vault P] [--state-dir P] [--json]   # 前景で常駐。GUI が子プロセスとして管理
bindery sync --now [--wait] [--timeout N] [--json]     # 即時同期（daemon がいれば依頼して即終了）
```

`daemon --json` のイベント（1行1 JSON、すべて `event` と `at` を持つ）:

| `event` | 追加の項目 |
| --- | --- |
| `started` | `pid`, `vault`, `watcher` |
| `already_running` | `pid`（終了コード 3 で終了） |
| `sync_started` | `reason`（`watch` / `remote` / `fallback` / `request` / `startup`） |
| `sync_finished` | `exit_code`, `status`（`sync status --json` と同じ形） |
| `merge_failed` | `path`, `reason` |
| `auth_required` | `command`（`merge_command` の先頭要素） |
| `stopping` | `reason` |
| `merged` | `path`, `stage`（`command`。第二段で解決した） |
| `warning` | `code`（`timer_installed` / `lease_deferred` / `sync_not_configured` / `watcher_polling` / `sync_crashed` / `merge_resolver_failed`）, `message`、`lease_deferred` は `paths` も |

`merged` と `warning` はフェーズ B・C の実装で加えたイベントです。GUI は未知の `event` を
無視してください（今後も増やすことがあります）。

`sync --now --json` の出力は `sync --json` と同じ `{"exit_code", "status"}` に、daemon へ依頼した
場合だけ `requested: true` と `request_id` を加えた形です。`--wait` がタイムアウトしたときは
`{"ok": false, "error": "timeout", ...}` で終了コード 1 です。`--quiet` は何も出さず常に 0 で終わります
（フック用、§5）。

```text
bindery hook <client> [...]     # エージェントの Stop フック用。残りの引数は無視し、常に 0 で終わる
```

### 12.7 `sync status --json` に加える項目

| キー | 型 | 意味 |
| --- | --- | --- |
| `unportable_paths` | `string[]` | Windows で表現できないパス（§3.5）。Windows では書かずに保持したもの |
| `unportable_count` | `int` | 上の件数 |
| `normalized_paths` | `string[]` | 直近の同期で NFC に改名したパス（§3.3） |
| `skipped_paths` | `string[]` | 名前のせいで同期できないファイル（POSIX でバックスラッシュを含む名前、§3.5） |
| `skipped_count` | `int` | 上の件数 |
| `key_protection` | `string` | 鍵を実際に守っているもの（§2.4） |
| `scheduler` | `string` | 既存の `installed` / `absent` に、3OS 以外の `unsupported` を追加（§2.1） |
| `daemon` | `object` | §4.6（フェーズ B） |
| `lease_deferred_paths` | `string[]` | §6.5（フェーズ C） |
| `pending_merges` | `{path, conflict_path, at}[]` | 第二段のマージ待ち（§7.2） |
| `merge_failures` | `{path, reason, at}[]` | 両版を残したもの。新しい順に最大 50 件（§7.4） |
| `merge_auth_required` | `{command, at}` または `null` | §7.4 |
| `merged_paths` | `string[]` | 直近の同期で第一段が自動マージしたパス |
| `scheduler_mode` | `"timer"` / `"daemon"` / `null` | 登録済みのジョブの種類（§4.5） |

## 13. フェーズ B・C の実装メモ（設計からの変更と補足）

実装時に決めたことと、上の節から変えたことをまとめます。外部契約に関わる変更は §12 にも反映しました。

### 13.1 モジュール

| モジュール | 内容 |
| --- | --- |
| `daemon.py` | §4 の daemon。デバウンス・受信確認・タイマー判定は I/O を持たないクラスに分け、偽の時計で試験する |
| `leases.py` | §6 のリース表、取得・延長・解放・確認 |
| `merge.py` | §7 の第一段（`git merge-file`）、第二段の実行、結果の検証、保留中のマージの解決 |
| `clients_registry.py` | §8 のレジストリ（データのみ） |
| `permissions.py` | §9 の権限、呼び出し元の識別 |
| `notes.py` | §12.5 の `notes list/show/write` |

### 13.2 daemon（§4）

- OS に登録する daemon ジョブは timer と別の名前にしました（macOS `com.bindery.daemon.<key>`、
  Linux `bindery-daemon-<key>.service`、Windows `Bindery\Daemon-<key>`、XML は
  `<sync-root>/daemon-task.xml`）。片方を入れるともう片方を外し、`sync status` の
  `scheduler_mode` でどちらが入っているか分かります。
- 再起動の間隔は 60 秒です（launchd `ThrottleInterval`、systemd `RestartSec`、タスクの
  `RestartOnFailure`）。GUI の daemon が先に動いていると OS 側の daemon は `already_running`
  （終了コード 3）で終わり、失敗扱いで再起動されますが、60 秒おきなので負荷にはなりません。
- launchd の KeepAlive は `{"SuccessfulExit": false}` です。正常に止めた daemon は再起動しません。
- OS から起動する daemon には `--json` を付けません。launchd 等の標準入力は `/dev/null` で、
  EOF を停止要求と読むと起動直後に止まるためです。
- 起動時に timer が登録されたままなら `warning`（`timer_installed`）を出します。
  同期は `sync_lock` で直列化されるので、放置しても壊れはしません。
- 監視イベントの「自分の書き込み」判定は、書いたパスとハッシュを覚える代わりに、
  「現在の内容が直近の同期で合意した版（base manifest）と同じなら捨てる」にしました。
  同期の適用で書いたファイルも、何も変えずに保存しただけのファイルも同じ規則で捨てられます。
- `--json` で標準入力を読むスレッドは、インスタンスロックを取れた後にだけ起動します。
  二重起動で即終了するプロセスが標準入力の読み取り中に終わると、Python が終了時に異常終了するためです。

### 13.3 `sync --now` と Stop フック（§5）

- フックからは `bindery sync --now --quiet` ではなく **`bindery hook <client>`** を呼びます。
  Codex の `notify` はターンの JSON を最後の引数として付け足すので、`sync` の引数解析が失敗します。
  `hook` は残りの引数を無視し、標準入力を読まず、常に終了コード 0 で終わります。
- `sync --now --quiet` も常に 0 で終わります。Claude Code の Stop フックは終了コード 2 で
  エージェントの終了を止めてしまうため、同期の失敗（`blocked` は 2）がそこに漏れないようにしています。
- フックは `bindery install --hooks [--write]` と `bindery setup --write`（手順 5/6）で自動登録します
  （実装は `bindery/hooks.py`）。どちらのファイルも利用者の設定が多いので、上書きせずにマージします。
  - Claude Code: `~/.claude/settings.json`（`CLAUDE_CONFIG_DIR` があれば `$CLAUDE_CONFIG_DIR/settings.json`。
    Claude Code 本体が `.claude.json` も `settings.json` もその配下から読むため）の `hooks.Stop` に
    `{"hooks":[{"type":"command","command":"<bindery> hook claude","timeout":30}]}` を追加します。
    他のフック・キー・Stop の既存項目は残し、JSONC の編集（`bindery/jsonc.py`）を使うのでコメントも
    残ります。既に `bindery hook claude`（テンプレートの素の形、絶対パス、`python -m bindery` の形の
    どれでも）があれば何もしません。
  - Codex: `~/.codex/config.toml` と `~/.codex-homes/*/config.toml` のそれぞれで、`notify` が無ければ
    最初のテーブル見出しの前（見出し直前のコメント行より前）に `notify = ["<bindery>", "hook", "codex"]`
    を挿入します。既に Bindery の `notify` なら変更しません。別の `notify` があれば **上書きせず**、
    その旨と「自分の notify から `bindery hook codex` を呼ぶ」よう表示してスキップします。これは
    失敗扱いにしません（フックは加速にすぎず、無くても daemon が同期するため）。
  - `<bindery>` は MCP の登録と同じ `_server_command()` の解決結果（実行中の環境の `bindery`、無ければ
    `python -m bindery`）で、PATH に無い環境でも動きます。
  - 解析できないファイル（壊れた JSON / TOML、`hooks.Stop` が配列でない等）は無変更で失敗として報告します。
    書き換え結果は読み直して、元の内容にフックだけを加えたものと一致する場合にだけ書きます。
  - `--write` が無ければ何も書かず、追加・登録済み・競合の見込みだけを表示します。
  `templates/hooks/` の断片は手作業用として残しています。

### 13.4 リース（§6）

- ローカルの表には公開しない `owner`（プロセスごとのトークン）を持たせました。同じ端末の
  Claude Code 2セッションは `holder` がどちらも `claude@<machine>` になりますが、`owner` が違うので
  互いを排除します。manifest に載るのは `holder` と `expires_at` だけです。
- MCP サーバーのハートビートは「書き込みが続いている間だけ」延長します。最後の書き込みから
  10 分経ったリースは延長せずに解放します。§6.4 の「プロセスが生きている間」だと、1回書いただけの
  ノートがセッションの間（数時間）ほかのエージェントから書けなくなるためです。
- `memory_learn` はリースを **取らず、確認だけ** します。他者が有効なリースを持っていれば
  （GUI からジャーナルを編集中など）書かずに `lease_held` を返します。追記どうしは取り合わないので、
  同時に学習する複数のエージェントが互いを拒否しません。
- 保留したパス（§6.5）は、リモートの版をそのまま manifest に載せ直します（リモートが削除していれば
  載せない）。リモート側の変更を取り消さないためです。リモートが変わっていれば、その版は
  衝突コピーとして手元に置かれます（既存の秘密情報保留と同じ扱い）。
- リースの公開（manifest の `leases`）は、自端末のリースの増減、または公開済みの期限が残り 5 分を
  切ってローカルの期限のほうが長いときだけ新しいコミットを作ります。リースが1つもなければ
  `leases` キー自体を書かないので、リースを使わない Vault の manifest は以前と同じです。

### 13.5 自動マージ（§7）

- 第一段は、両側の版のどちらかに秘密情報らしき内容があると行いません（`merge_failures` に
  「contains secret-like content」と記録し、両版を残します）。
- 削除と編集がぶつかった場合は、従来どおり編集された版が残ります。そのことを `merge_failures` に
  記録して知らせます（削除された側には残す内容がないため、「両版を残す」はこれと同じ結果です）。
- `pending_merges` は `merge_command` が設定されているときだけ記録します。
- 検証には §7.3 に加えて「どちらかの版にあった front matter が消えていないこと」を入れました。
- 第二段の後に元のパスへ書いた結果は、通常のローカル編集として daemon の監視が拾い、次の同期で送られます。
- 「意味的な矛盾」はコマンド側で判定します。同梱の `templates/merge/llm-merge.py` は、モデルが
  矛盾を報告したら終了コード 3 を返し、両版を残します。
- Codex を使う場合は `codex exec --skip-git-repo-check` を指定します。マージコマンドは一時ディレクトリで
  動くため、このフラグがないと `codex exec` は "Not inside a trusted directory" で終了コード 1 になります
  （2026-12-20 の実機確認）。`claude -p` はそのままで動きます。

### 13.6 クライアントと権限（§8・§9）

- レジストリの `id` は既存の CLI と GUI に合わせ、Claude Code は `claude`（調査表の `claude-code` ではない）です。
  codex-multi のアカウント（`codex:<name>`）は `BINDERY_CLIENT=codex` で登録し、Codex の権限に従います。
- 書式は `mcpServers`、`servers`、`copilot`、`amp`、`context_servers`、`opencode`、`toml` に、
  2026-12-20 の実機確認で `servers-notype`（Copilot for JetBrains）、`jan`（`active: true`）、
  `5ire`（`key` と `isActive`）、`grok-community`（`mcp.servers` の配列を `id` で置き換え）、
  `vibe-toml`（Mistral Vibe の `[[mcp_servers]]` のうち `name = "bindery"` の要素とその
  `[mcp_servers.env]` だけを置き換え）を加えた12種類です。どの書式でも、既存の `bindery` 項目の置き換え、
  他のキーの保持、読めないファイルの無変更、索引境界の継承は同じです。
- OpenCode と Kilo Code は、同じディレクトリの候補ファイル（`opencode.json` / `opencode.jsonc`、
  `kilo.jsonc` / `kilo.json` / `config.json`）のうち既にあるものを編集します（レジストリの `siblings`）。
  Claude Code の `.claude.json` は `CLAUDE_CONFIG_DIR` に従います。
- YAML（Continue、goose）、独自形式（Crush）、UI のみのクライアント、公式に確認できなかったものは
  `manual` とし、`bindery install <id>` で汎用の `mcpServers` JSON と手順を表示するだけで、推測した
  場所には書きません（`--write` で指定すると終了コード 2）。
- コメントや末尾カンマを含む JSON（JSONC。Zed の `settings.json`、Kilo Code の `kilo.jsonc`）にも書き込めます。
  厳密な JSON として読めるファイルは従来どおり読み込んで書き戻し、読めないファイルだけを
  `bindery/jsonc.py` でその場編集します。文書を解析して位置だけを求め、`bindery` の項目（無ければ
  コンテナごと）を差し込むので、編集範囲の外のバイト列とコメントは残ります。書き換え結果は、
  独自の解析と「コメントと末尾カンマを除いて `json.loads`」の両方で読み直し、元の文書に
  `bindery` の項目だけを加えたものと一致しなければ書きません。構文が壊れたファイルは従来どおり
  `ConfigWriteError` で無変更です。登録済みの項目の読み取り（再インストール時の索引境界の継承、
  Vault の自動検出）も JSONC を受け付けます。
- Vault の自動検出（`--vault` なしのコマンド）が読むのは、従来の5クライアントの設定だけです。
  導入当初はコメント付き JSON を読めず索引コマンドが止まるおそれがあったための制限で、JSONC に
  対応した後も、Bindery が以前から書いてきた5つ以外を Vault の出どころとして信頼しない方針は変えていません。
- 呼び出し元の推定（`BINDERY_CLIENT` 未設定時）は、親プロセスをたどって既知のエージェントの
  実行ファイルを探します（POSIX のみ。Windows では `unknown` = 「その他のAI」）。
- `permissions.json` の形は `{"version": 1, "groups": {"<id or other>": {"<key>": false}}}` です。
  `clients set` で指定した項目だけを持ち、書かれていない項目は ON です。
