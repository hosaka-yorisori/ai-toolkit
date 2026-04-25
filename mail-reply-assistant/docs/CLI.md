# CLI 利用ガイド

> 前提: [docs/SETUP.md](SETUP.md) を完了していること（`configure` + `check-config` 済み）。

CLI は無人バッチ運用のためのインターフェースです。手動で1サイクル流すか、[docs/SCHEDULING.md](SCHEDULING.md) の手順で定期実行に組み込んで使います。

---

## 通常運用 — `run-once`

```bash
mail-reply-assistant run-once --account info@acme.example.com
```

内部で次の4段階が順に実行されます：

| ステップ | 内容 |
|---------|------|
| 1. `fetch` | INBOX から `SINCE` 直近 N 日（既定 7 日）の未処理メールを取得し、`workspace/mails/<safe_id>.md` に保存 |
| 2. `generate` | `claude -p` を起動して `workspace/replies/<safe_id>.json` に返信案を生成 |
| 3. `validate` | スキーマ・禁止表現・宛先一致・件名 Re: 規約・添付確認言及などを検証。落ちたものは `_rejected/` に隔離 |
| 4. `create-drafts` | 検証通過した案を IMAP Drafts へ APPEND し、ローカルは `_done/` に移動 |

実行後、利用者のメールアプリの「下書き」フォルダに新しい下書きが現れます。**送信は手動で行ってください**。

---

## 複数クライアント運用パターン

各クライアントを完全に独立して処理：

```bash
# 朝のバッチ
mail-reply-assistant run-once --account info@acme.example.com
mail-reply-assistant run-once --account user@beta-corp.com

# どちらか一方だけ
mail-reply-assistant fetch --account info@acme.example.com

# 状態確認
mail-reply-assistant list-pending --account info@acme.example.com
```

`--account` は省略不可。誤って別クライアントの IMAP を触らないよう設計上強制されます。

---

## サブコマンド早見表

| コマンド | 用途 |
|---------|------|
| `configure` | 初期設定（対話）— `--account <email>` 必須 |
| `check-config` | IMAP / Claude Code / フォルダ存在の検証 — `--account <email>` 必須 |
| `list-folders` | サーバ上のフォルダ一覧 — `--account <email>` 必須 |
| `fetch` | IMAP からメールを取り込み — `--account <email>` 必須 |
| `generate` | Claude Code を呼び出して返信案 JSON を生成 — `--account <email>` 必須 |
| `validate` | 返信案を検証し、危険なものを `_rejected/` に隔離 — `--account <email>` 必須 |
| `create-drafts` | 検証済み返信案を IMAP Drafts に APPEND — `--account <email>` 必須 |
| `run-once` | 上記 fetch→generate→validate→create-drafts を一括実行 — `--account <email>` 必須 |
| `list-pending` | 取得済みだが下書き化されていないメール一覧 — `--account <email>` 必須 |
| `list-accounts` | 登録済みアカウント一覧 |
| `remove-account` | アカウント削除（ローカルデータ + keyring + config エントリ） — `--account <email>` 必須 |
| `sync-policies` | ポリシーファイルをアプリ配布元から再同期 — `--account <email>` 必須 |
| `show-log` | アカウントのログ末尾を表示 — `--account <email>` 必須 |
| `forget-password` | OS 秘密情報ストアからパスワード削除（隠しコマンド） — `--account <email>` 必須 |

`mail-reply-assistant <command> --help` で各コマンドの詳細が出ます。

---

## デバッグ：個別ステップ実行

問題切り分けのため、4段階を個別に実行できます。`run-once` と同じ結果になりますが、途中で止めて中身を確認できます。

```bash
# 1. メール取り込みのみ
mail-reply-assistant fetch --account info@acme.example.com
ls ~/.mail-reply-assistant/accounts/info@acme.example.com/workspace/mails/   # Markdown が並ぶ

# 2. 返信案生成のみ（Claude Code 実行）
mail-reply-assistant generate --account info@acme.example.com
ls ~/.mail-reply-assistant/accounts/info@acme.example.com/workspace/replies/ # JSON が並ぶ

# 3. 検証のみ
mail-reply-assistant validate --account info@acme.example.com
ls ~/.mail-reply-assistant/accounts/info@acme.example.com/workspace/replies/_rejected/  # 失敗分

# 4. IMAP 反映のみ
mail-reply-assistant create-drafts --account info@acme.example.com
ls ~/.mail-reply-assistant/accounts/info@acme.example.com/workspace/replies/_done/      # 反映済み
```

各ステップは独立しており、失敗したメールは DB の `status=error` 等で次回スキップされます。

---

## ステータス確認

### `list-pending`

取得済みで下書き化が未完了のメールを表示します（fetched / generated / validated / validation_failed / error）。

```bash
mail-reply-assistant list-pending --account info@acme.example.com
```

### `show-log`

直近のログ末尾を表示。日次ローテーション、`retain_days` で保持日数管理。

```bash
mail-reply-assistant show-log --account info@acme.example.com -n 100
```

### SQLite を直接確認

```bash
sqlite3 ~/.mail-reply-assistant/accounts/info@acme.example.com/state.sqlite \
  "SELECT safe_id, status, risk_level, fetched_at FROM processed_messages ORDER BY fetched_at DESC LIMIT 20;"
```

`status` の値: `fetched` / `generated` / `validated` / `draft_created` / `draft_deleted` / `validation_failed` / `error` / `skipped`

---

## リカバリ手順

### 失敗したメールを再処理したい

DB エントリを削除してから再 fetch します。

```bash
# 該当メッセージを確認
sqlite3 ~/.mail-reply-assistant/accounts/info@acme.example.com/state.sqlite \
  "SELECT message_id, safe_id, status FROM processed_messages WHERE status IN ('error', 'validation_failed');"

# 該当エントリを削除（個別に message_id を指定する例）
sqlite3 ~/.mail-reply-assistant/accounts/<email>/state.sqlite \
  "DELETE FROM processed_messages WHERE status='validation_failed';"

# 古い workspace ファイルも削除しておく
rm -f ~/.mail-reply-assistant/accounts/<email>/workspace/mails/<safe_id>.md
rm -f ~/.mail-reply-assistant/accounts/<email>/workspace/replies/_rejected/<safe_id>.json

# 再実行
mail-reply-assistant run-once --account info@acme.example.com
```

### `_rejected/` に隔離されたものを編集して再検証

CLI には編集機能はありません。次のいずれかを使います：

- **MCP サーバ経由**: `restore_rejected` → `update_reply` → `revalidate_reply`（[docs/MCP_SETUP.md](MCP_SETUP.md)）
- **手動編集**:
  ```bash
  mv ~/.mail-reply-assistant/accounts/<email>/workspace/replies/_rejected/<id>.json \
     ~/.mail-reply-assistant/accounts/<email>/workspace/replies/<id>.json
  # JSON をエディタで編集
  vi ~/.mail-reply-assistant/accounts/<email>/workspace/replies/<id>.json
  # DB ステータスを generated に戻す
  sqlite3 ~/.mail-reply-assistant/accounts/<email>/state.sqlite \
    "UPDATE processed_messages SET status='generated' WHERE safe_id='<id>';"
  # 再検証 + IMAP 反映
  mail-reply-assistant validate --account <email>
  mail-reply-assistant create-drafts --account <email>
  ```

### 同じメールが二重で下書き化されてしまった

通常は SQLite の UNIQUE 制約で防止されますが、`config.yaml` の `email` を変更したり DB を消したりすると起こりえます。発生したらメールアプリ側で重複ドラフトを手動削除してください（IMAP の Drafts フォルダから削除）。

---

## Workspace 構造

```
~/.mail-reply-assistant/
├─ config.yaml
└─ accounts/
   └─ <email>/
      ├─ workspace/
      │  ├─ CLAUDE.md, policies/, templates/
      │  ├─ mails/<safe_id>.md
      │  └─ replies/{,_rejected/,_done/}<safe_id>.json
      ├─ state.sqlite
      ├─ logs/
      └─ .lock
```

`safe_id` 命名規則：

- 通常メール（返信用）: 元 Message-ID を `[A-Za-z0-9._-]` 以外を `_` に置換、80文字超なら SHA256 先頭16文字
- Message-ID なし: `hash-` + `sha256(From + Subject + Date + body[:1000])[:16]`
- 新規作成（compose_draft）: `composed-<12hex>`（MCP のみ）

---

## 高リスクメールの扱い

`policies/risk_rules.yaml` に列挙されたキーワード（契約 / 見積 / 請求 / 返金 / 個人情報 / セキュリティ事故 / 採用 / 退職 / 医療 など）を含むメールは、Claude Code が `should_create_draft=false` を返し、validate も `risk_level=high` を拒否します。`_rejected/` に隔離され IMAP には APPEND されません。

`config.yaml` の `agent.allow_high_risk_draft: true` で挙動を変えられますが、初期は既定 `false` のままを推奨します。

---

## トラブルシュート

### `IMAP login failed` / `IMAP error`

[docs/SETUP.md](SETUP.md#トラブルシュート共通) を参照。

### 返信案が生成されない（`generate` が無音で終わる）

```bash
cat ~/.mail-reply-assistant/accounts/<email>/logs/claude_stdout.log
cat ~/.mail-reply-assistant/accounts/<email>/logs/claude_stderr.log
```

`claude` コマンドの実行結果が記録されています。Claude Code のセッション切れ・タイムアウト・権限不足が典型的な原因。

### 同じメールが何度も処理される

`safe_id` のミスマッチや DB 破損の疑い。`mail-reply-assistant list-pending` と SQLite 直接確認で状態を見ましょう。

### IMAP に APPEND した下書きがメールアプリに表示されない

- メールアプリで Drafts フォルダを再読込
- `mail-reply-assistant list-folders` で `drafts` ロールが正しいフォルダ名についているか確認
- プロバイダによっては `INBOX.Draft` と `INBOX.Drafts` の両方があり、メールアプリは別の方を見ていることがある
