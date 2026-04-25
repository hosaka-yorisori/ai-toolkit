# セットアップガイド（絶対に必要な操作）

CLI / 定期実行 / MCP のどのモードを使う場合でも、まずここを完了させる必要があります。所要時間は5〜10分程度です。

> 進む前に [README.md](../README.md) の安全モデルを確認してください。本ツールはメール本文を Anthropic の AI サービス（Claude）と通信します。社内のメール取り扱いルールに沿って利用してください。

---

## 1. 前提

- Python 3.11 以上
- [uv](https://docs.astral.sh/uv/) がインストール済み
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (`claude` コマンド) が PATH に通っていてログイン済み
- IMAP（SSL/TLS 対応）にアクセスできるメールアカウント

確認:

```bash
python3 --version       # 3.11 以上
which uv && uv --version
which claude && claude --version
```

---

## 2. インストール

### 配布利用（推奨）

```bash
uv tool install /path/to/mail-reply-assistant
uv tool update-shell    # 必要に応じてシェル再起動
which mail-reply-assistant         # PATH に通っていることを確認
which mail-reply-assistant-mcp     # 同上
```

これで `mail-reply-assistant` と `mail-reply-assistant-mcp` の両方が PATH に登録されます。アンインストールは `uv tool uninstall mail-reply-assistant`。

### 開発時

```bash
cd mail-reply-assistant
uv sync --group dev
uv run mail-reply-assistant --help
```

`uv run` 経由でしか起動できないため、以降の手順では先頭に `uv run` を付けてください。MCP サーバを使う場合は [docs/MCP_SETUP.md](MCP_SETUP.md) の「方法 A-2 / A-3」を参照。

---

## 3. 初期設定 — `configure`

```bash
mail-reply-assistant configure --account info@acme.example.com
```

対話的に以下を聞かれます：

| 入力項目 | 例 |
|---------|-----|
| Email address | `info@example.com` |
| IMAP host | `imap.example.com` |
| IMAP port | `993`（既定） |
| INBOX folder name | `INBOX`（既定） |
| Drafts folder name | `Drafts` または `INBOX.Draft` 等（プロバイダ依存） |
| IMAP password | （非表示入力） |

正しい Drafts フォルダ名がわからない場合は、いったん仮の値（`Drafts` 等）で進めて、次のセクションの `list-folders` で確認してから再度 `configure` で訂正します。

保存先：

- `config.yaml`（`~/.mail-reply-assistant/config.yaml`、`chmod 600`）：メールアドレス、IMAP ホスト/ポート、フォルダ名のみ
- **OS 秘密情報ストア（keyring）**: パスワードのみ。設定ファイルには平文保存しません

---

## 4. 接続確認 — `check-config`

```bash
mail-reply-assistant check-config --account info@acme.example.com
```

確認項目：

- ✅ `claude` コマンドが PATH に存在するか
- ✅ IMAP にログインできるか
- ✅ INBOX フォルダが存在するか
- ✅ Drafts フォルダが存在するか

このコマンドはメール本文を取得しません。すべて `✓` ならセットアップ完了です。

`✗` がある場合は次のセクションを参照。

---

## 5. フォルダ名の検証 — `list-folders`

`check-config` で「Drafts folder ... not found」と表示された場合、サーバ上の正しい名前を `list-folders` で確認します。

```bash
mail-reply-assistant list-folders --account info@acme.example.com
```

実行例：

```
          IMAP folders on imap.example.com
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┓
┃ Folder                 ┃ Role   ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━┩
│ INBOX.Deleted Messages │        │
│ INBOX.Sent Messages    │        │
│ INBOX.Drafts           │        │
│ INBOX.Trash            │        │
│ INBOX.Draft            │ drafts │
│ INBOX                  │ inbox  │
└────────────────────────┴────────┘
```

`Role` 列に `inbox` / `drafts` が付いていれば、現在の `config.yaml` と一致しています。プロバイダによっては `INBOX/Drafts`（スラッシュ区切り）、`[Gmail]/Drafts`、`下書き`（日本語名）など多様です。**メールアプリで実際に下書きが入るフォルダ名と一致させる**のがコツです。

不一致なら `mail-reply-assistant configure --account <email>` を再実行して修正。

---

## 6. アカウントを追加・確認・削除する

```bash
# 追加
mail-reply-assistant configure --account user@beta-corp.com

# 一覧
mail-reply-assistant list-accounts

# 接続確認
mail-reply-assistant check-config --account info@acme.example.com

# 削除（ローカルデータ + keyring + config エントリを完全削除、確認あり）
mail-reply-assistant remove-account --account info@acme.example.com

# ポリシー再同期（アプリ更新後など）
mail-reply-assistant sync-policies --account info@acme.example.com
```

`config.yaml` は1ファイル、内部に `accounts:` リストでアカウントが並びます。

---

## 7. 動作確認

ここまで終わったら、利用モードに応じて次のガイドへ進んでください：

- **CLI 操作で進める** → [docs/CLI.md](CLI.md)
- **定期実行を組む** → [docs/SCHEDULING.md](SCHEDULING.md)
- **対話的レビュー（MCP）を使う** → [docs/MCP_SETUP.md](MCP_SETUP.md)

---

## 接続情報とパスワードの保存先

### `~/.mail-reply-assistant/config.yaml`

`accounts:` リストに各アカウントのエントリを並べ、共有設定を `defaults:` ブロックに記述します。アカウント固有の上書き（override）が必要な項目は各エントリ内に直接書けます。

```yaml
accounts:
  - email: "info@acme.example.com"
    imap_host: "imap.acme.example.com"
    imap_port: 993
    imap_ssl: true
    inbox_folder: "INBOX"
    drafts_folder: "INBOX.Draft"
    label: "Acme"
    # 任意でこのアカウント固有の override
    agent:
      tone: "casual"
      fetch_lookback_days: 3

  - email: "user@beta-corp.com"
    imap_host: "imap.beta-corp.com"
    imap_port: 993
    imap_ssl: true
    inbox_folder: "INBOX"
    drafts_folder: "Drafts"
    label: "Beta"

defaults:
  agent:
    max_emails_per_run: 10
    fetch_lookback_days: 7
    language: "ja"
    tone: "polite_concise"
    create_draft_for_low_risk_only: true
    allow_high_risk_draft: false
    allow_attachment_reading: false
    body_max_chars: 20000
  claude:
    command: "claude"
    use_print_mode: true
    timeout_seconds: 300
  logging:
    level: "INFO"
    retain_days: 30
```

ファイル権限は `-rw-------` (chmod 600)。手動編集してから次回実行で反映されます。

### OS 秘密情報ストア（keyring）

| 項目 | 値 |
|------|---|
| service name | `mail-reply-assistant` |
| account / username | メールアドレス |

確認:

```bash
# macOS Keychain Access GUI で見る
open -a "Keychain Access"   # → 検索バーに "mail-reply-assistant"

# CLI で存在確認（パスワード本体は表示しない）
security find-generic-password -s mail-reply-assistant -a you@example.com 2>&1 | head -10
```

---

## 設定変更・再設定・アンインストール

```bash
# パスワードのみ変更
mail-reply-assistant configure --account info@acme.example.com   # 全項目を再入力（既存 config.yaml を上書き確認あり）

# パスワードだけ削除（設定ファイルは残す）
mail-reply-assistant forget-password --account info@acme.example.com

# まるごとリセット
mail-reply-assistant remove-account --account info@acme.example.com
mail-reply-assistant configure --account info@acme.example.com

# 完全アンインストール
uv tool uninstall mail-reply-assistant
rm -rf ~/.mail-reply-assistant       # ローカルデータも消す場合
```

---

## トラブルシュート（共通）

### `IMAP login failed`

- ホスト名・ポート（既定 993）・SSL 設定を確認
- 一部プロバイダ（Gmail / iCloud 等）は **アプリパスワード** が必須
- 二要素認証ありのアカウントは通常パスワードでは弾かれる

### `Drafts folder ... not found`

- `mail-reply-assistant list-folders` で実在するフォルダ名を確認
- `INBOX.Draft` / `INBOX.Drafts` / `[Gmail]/Drafts` / `下書き` などプロバイダにより異なる
- 本ツールは Drafts フォルダを**自動作成しません**（仕様）。事前にメールアプリ等で1件下書きを作成しておくと自動的に作られる場合があります

### `Claude command not found`

- `which claude` で PATH を確認
- `npm install -g @anthropic-ai/claude-code` などで Claude Code をインストール
- `claude` で1度ログインして認証を済ませておく

### 設定の確認

```bash
cat ~/.mail-reply-assistant/config.yaml
mail-reply-assistant show-log --account <email> -n 30
```
