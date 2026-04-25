# MCP サーバ利用ガイド

> 前提: [docs/SETUP.md](SETUP.md) を完了していること。

`mail-reply-assistant` には MCP (Model Context Protocol) サーバが同梱されており、Claude Code や Claude Desktop 上で **生成済みドラフトの対話的レビュー・編集・差し替え + 新規メールの作成**ができます。

> **重要**: MCP サーバは「**閲覧 / 編集 / IMAP 反映 / 新規作成**」のみを行います。新規受信メールの取り込みと AI 生成 (`fetch` / `generate`) は CLI (`mail-reply-assistant run-once` または cron / launchd → [docs/SCHEDULING.md](SCHEDULING.md)) 専用です。SMTP は依然として実装されておらず、自動送信は一切起こりません。

---

## セキュリティと自動承認設定

すべての MCP ツール経由の操作は通常の検証ルール（高リスク・禁止表現・宛先一致・添付確認言及・件名 Re: 規約）を通過する必要があります。リスクレベルや `should_create_draft` を強制 `true` に書き換えても、`forbidden_phrases.yaml` 等のチェックは回避できません。

| カテゴリ | ツール | 推奨 |
|---------|-------|------|
| 読み取り | `list_*` / `get_*` / `read_*` | 自動承認可 |
| ローカル編集 | `update_reply` / `revalidate_reply` / `restore_rejected` | 自動承認可（ローカルのみ） |
| **IMAP 反映** | `create_draft` / `replace_imap_draft` / `delete_imap_draft` / `compose_draft` | **都度確認推奨** |

- IMAP パスワードは OS 秘密情報ストア（keyring）から MCP サーバ自身が必要時に取得。MCP プロトコル越しに公開しません
- ログには UID やメール本文を完全な形で出さない（UID は末尾4桁マスク）

---

## インストール前提

1. [docs/SETUP.md](SETUP.md) を完了し、`mail-reply-assistant check-config --account <email>` が通る状態
2. `mail-reply-assistant-mcp` コマンドが PATH 上にあること（`uv tool install` 推奨）
3. Claude Code または Claude Desktop が利用可能

---

## Claude Code から使う

### 方法 A: `claude mcp add` コマンドで登録（推奨）

> **前提**: 先に `uv tool install <repo path>` を実行して `mail-reply-assistant-mcp` を PATH に通しておくこと。`which mail-reply-assistant-mcp` で確認できなければ「方法 A-2」または「方法 A-3」を使ってください。

```bash
uv tool install /path/to/mail-reply-assistant
uv tool update-shell  # 必要に応じてシェル再起動

claude mcp add mail-reply-assistant --scope user -- mail-reply-assistant-mcp
```

`--scope user` は全プロジェクト共通設定（`~/.claude.json`）。プロジェクト単位なら `--scope project` または `--scope local`。

#### 方法 A-2: `uv` 経由で起動（インストール不要、開発時向き）

```bash
claude mcp add mail-reply-assistant --scope user -- \
  uv --directory /path/to/mail-reply-assistant run mail-reply-assistant-mcp
```

`uv` 自体は PATH に必要です（pyenv 等を使っている場合は `which uv` で確認）。

#### 方法 A-3: `.venv` のフルパスで起動

`uv sync` 済みなら、リポジトリの `.venv/bin/` に実行ファイルがあります：

```bash
claude mcp add mail-reply-assistant --scope user -- \
  /path/to/mail-reply-assistant/.venv/bin/mail-reply-assistant-mcp
```

#### 確認・更新・削除

```bash
claude mcp list                              # 登録済みサーバ一覧
claude mcp get mail-reply-assistant          # 登録内容を表示
claude mcp remove mail-reply-assistant --scope user
```

設定変更時は **remove → add** で更新するのが確実です。

### 方法 B: 設定ファイルを直接編集

`~/.claude/settings.json` または `~/.claude/mcp_servers.json` の `mcpServers` セクションに追加：

```json
{
  "mcpServers": {
    "mail-reply-assistant": {
      "command": "mail-reply-assistant-mcp",
      "args": [],
      "env": {}
    }
  }
}
```

開発時はリポジトリパス指定で：

```json
{
  "mcpServers": {
    "mail-reply-assistant": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/mail-reply-assistant",
        "run",
        "mail-reply-assistant-mcp"
      ]
    }
  }
}
```

どちらの方法でも、Claude Code を再起動して `/mcp` コマンドを実行すると `mail-reply-assistant` が表示されます。

---

## Claude Desktop から使う

`~/Library/Application Support/Claude/claude_desktop_config.json`（macOS）：

```json
{
  "mcpServers": {
    "mail-reply-assistant": {
      "command": "mail-reply-assistant-mcp"
    }
  }
}
```

Windows: `%APPDATA%\Claude\claude_desktop_config.json`
Linux: `~/.config/Claude/claude_desktop_config.json`

設定後 Claude Desktop を完全終了して再起動。チャット入力欄の左下にツールアイコンが現れたら成功です。

---

## 公開ツール一覧（全15個）

### 読み取り（副作用なし）

| ツール | 説明 |
|--------|------|
| `list_accounts()` | 登録済みアカウント一覧（`account` 引数不要） |
| `list_mails(account, status?, limit?)` | 処理済みメール一覧（既定で全 status、最新順） |
| `get_mail(account, safe_id)` | 元メール本文と DB レコード |
| `get_reply(account, safe_id)` | 現在の返信案 JSON と状態 (active/rejected/done) |
| `get_validation_outcome(account, safe_id)` | 検証結果と隔離理由 |
| `list_folders(account)` | サーバ上の IMAP フォルダ一覧、設定との一致確認 |
| `list_imap_drafts(account, limit?)` | IMAP Drafts フォルダの実体一覧。UID から `safe_id` を自動解決 |
| `read_imap_draft(account, imap_uid)` | IMAP 上の下書き本文を直接読む |

### ローカル編集（IMAP は触らない）

| ツール | 説明 |
|--------|------|
| `update_reply(account, safe_id, body?, subject?, to?, ...)` | 返信案 JSON にパッチを当てる。DB 状態は `generated` に戻る |
| `revalidate_reply(account, safe_id)` | 編集後の再検証。OK なら `validated`、NG なら `_rejected/` に隔離 |
| `restore_rejected(account, safe_id)` | 隔離済みドラフトを再編集可能な状態に戻す |

### IMAP 反映（外部影響あり）

| ツール | 説明 |
|--------|------|
| `create_draft(account, safe_id)` | 検証済みドラフトを IMAP Drafts へ APPEND |
| `compose_draft(account, to, subject, body, ...)` | **新規メール（返信ではない）**を作成して IMAP Drafts へ APPEND |
| `replace_imap_draft(account, safe_id, body?, subject?)` | APPEND 済みドラフトを差し替え（旧版 EXPUNGE） |
| `delete_imap_draft(account, safe_id)` | IMAP 上のドラフトを削除（ローカル `_done/` JSON は残す） |

### `safe_id` の見分け方

- **返信用**: 元 Message-ID から派生した文字列（例: `64448FD0-...A3652A8E9BF1_gmail.com`）
- **新規作成**: `composed-` プレフィックス（例: `composed-e359627bc5db`）

`compose_draft` が返した `safe_id` も `replace_imap_draft` / `delete_imap_draft` の対象にできます。

---

## 推奨ワークフロー

### 朝の確認

```
あなた: 今朝処理されたメールと返信案を見せて
Claude: list_mails(account="info@acme.example.com", status=["validated", "draft_created"]) を実行
       → 5件出力
あなた: 3件目の本文を見せて
Claude: get_reply(account="info@acme.example.com", safe_id="...") を実行
       → 表示
あなた: もっと丁寧な口調にして
Claude: update_reply(account="info@acme.example.com", safe_id="...", body="...") を実行
       revalidate_reply(account="info@acme.example.com", safe_id="...") も実行
       → ✅ 検証通過
あなた: OK、IMAP に反映して
Claude: create_draft(account="info@acme.example.com", safe_id="...") を実行
       → 新 UID 取得、メールアプリで確認可能
```

### IMAP 上の下書きを直す

```
あなた: 昨日 IMAP に反映したやつ、追記したい
Claude: list_mails(account="info@acme.example.com", status=["draft_created"]) を実行
あなた: その2件目に「来週月曜の打ち合わせは延期させてください」を追記
Claude: replace_imap_draft(account="info@acme.example.com", safe_id="...", body="<元の本文>\n\n来週月曜の...")
       → 旧 UID は EXPUNGE 済み、新 UID で IMAP Drafts に表示
```

### 新規メール（返信ではない）を作る

```
あなた: bob@example.com に来週の打ち合わせの件で新規メールを下書きして
Claude: compose_draft(
          account="info@acme.example.com",
          to="bob@example.com",
          subject="来週の打ち合わせの件",
          body="お世話になっております。..."
       ) を実行
       → safe_id=composed-abc123def456 が返る、IMAP Drafts に APPEND 済み
あなた: 本文をもう少し丁寧に
Claude: replace_imap_draft(account="info@acme.example.com", safe_id="composed-abc123def456", body="...")
       → IMAP 上のドラフトが差し替わる
```

`compose_draft` は元メールが無いため「宛先=元送信者」「件名=Re:」の検証はスキップされますが、**禁止表現・空フィールド・高リスクのチェックは適用**されます。

### 複数クライアントの確認・編集

```
あなた: list_accounts で登録済みクライアント見せて
Claude: list_accounts() → [{"email":"info@acme.example.com","label":"Acme"}, ...]

あなた: Acme の今朝のドラフト見せて
Claude: list_mails(account="info@acme.example.com", status=["validated"])

あなた: 3件目をもっと丁寧にして
Claude: update_reply(account="info@acme.example.com", safe_id="...", body="...")
```

LLM が `account` を取り違えると "not found" で失敗するため、間違ったクライアントの IMAP を触ることはプロトコル的にあり得ません。

---

## 並行実行の注意

CLI（cron / launchd の `run-once`）と MCP サーバが同時に動く可能性があります。本ツールは：

- SQLite を WAL モードで開き、複数リーダーを許容
- workspace 編集時は `~/.mail-reply-assistant/accounts/<email>/.lock` で排他制御（アカウントごとに独立）
- 競合時は MCP ツールが `Workspace is locked by another process` を返す

利用者は数秒待って再実行すれば回復します。

---

## トラブルシュート

### 「No password stored for ...」

`mail-reply-assistant configure --account <email>` を再実行してください。

### Claude Code / Desktop で MCP サーバが認識されない / `Executable not found in $PATH`

このエラーは `claude mcp add` 登録時に指定したコマンドが PATH 上に見つからないことを示します。原因は次のどれか：

1. `uv tool install` していない → 方法 A-2 (`uv ... run`) または A-3 (`.venv` フルパス) に切り替え
2. `uv tool install` したが `update-shell` 後にシェル再起動していない → 新しいターミナルで `which mail-reply-assistant-mcp` を確認
3. Claude Code が古い PATH を見ている → Claude Code を再起動

そのほかの確認:

- `mail-reply-assistant-mcp --help` をターミナルで実行して動作確認
- 設定ファイルの JSON 構文エラーを確認
- アプリを完全終了して再起動

### `replace_imap_draft` が `old_uid_already_gone` を note に返した

利用者がメールアプリで該当下書きを手動削除した可能性があります。新版 APPEND は成功しているので、メールアプリで再読込してください。
