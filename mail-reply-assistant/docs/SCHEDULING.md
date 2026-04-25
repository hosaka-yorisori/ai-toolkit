# 定期実行ガイド

> 前提: [docs/SETUP.md](SETUP.md) を完了し、[docs/CLI.md](CLI.md) の `run-once` を一度手動で動かして問題なく下書きが作られることを確認していること。

定期実行は OS 側のスケジューラ（macOS launchd / Linux cron / Windows Task Scheduler）から `mail-reply-assistant run-once --account <email>` を呼び出します。アカウントごとに別エントリを作るのが推奨。`--all` フラグは意図的に未提供。

---

## 設計上の前提

- **`run-once` はアトミック**: 1メール失敗で全体停止せず、対象メールのみ `status=error` にして次回スキップ
- **二重起動は安全**: SQLite WAL モード + workspace の advisory lock (`fcntl.flock`) により、CLI 同士・CLI と MCP サーバの並行実行でデータ破損は起きません
- **ロック取得失敗時**: 後発プロセスは即座に `Workspace is locked by another process` エラーで終了。次回スケジュールに任せる前提
- **失敗時のリトライは自動では行わない**: `status=error` で確定し、`retry` コマンド未実装のため、再処理したい場合は [docs/CLI.md](CLI.md#リカバリ手順) のリカバリ手順で DB エントリを削除して再 fetch
- **Claude Code の認証**: 定期実行ユーザーが `claude login` 済みであること。launchd / cron では HOME 環境が確保されている必要あり

---

## macOS — launchd

リポジトリ同梱の `scripts/install_schedule_macos.sh` を使うのが最も簡単です。

### インストール

スクリプトは `ACCOUNT` 環境変数が必須です。アカウントごとに別の LaunchAgent エントリが作成されます。

```bash
# Acme アカウント: 既定 30分ごと
ACCOUNT=info@acme.example.com ./scripts/install_schedule_macos.sh

# Beta アカウント: 15分ごと
ACCOUNT=user@beta-corp.com INTERVAL_SECONDS=900 ./scripts/install_schedule_macos.sh
```

スクリプトが `~/Library/LaunchAgents/com.mailreplyassistant.runonce.<email>.plist` を生成し、`launchctl load` まで自動で行います。`mail-reply-assistant` のフルパスは `command -v mail-reply-assistant` で解決されます。

### 確認

```bash
launchctl list | grep mailreplyassistant
tail -F ~/.mail-reply-assistant/accounts/info@acme.example.com/logs/launchd.log
tail -F ~/.mail-reply-assistant/accounts/info@acme.example.com/logs/app.log
```

### 停止・再開・削除

```bash
PLIST=~/Library/LaunchAgents/com.mailreplyassistant.runonce.info@acme.example.com.plist

# 一時停止
launchctl unload "$PLIST"

# 再開
launchctl load "$PLIST"

# 完全削除
launchctl unload "$PLIST"
rm "$PLIST"
```

### 仕様

- `RunAtLoad: false` — ログイン直後の起動は行わない
- `StartInterval` — 既定 1800（30分）、`INTERVAL_SECONDS` 環境変数でカスタマイズ可
- `StandardOutPath` / `StandardErrorPath` — `~/.mail-reply-assistant/accounts/<email>/logs/launchd*.log`
- LaunchAgent なので**ユーザーがログインしている間のみ**動作。ログアウト・スリープ中は停止
- パスワードは Keychain にあり、ログインユーザーがアンロック中なら参照可能

---

## Linux — cron

```bash
crontab -e
```

例：アカウントごとに別エントリ、ログもアカウントごとに分離。

```cron
# Acme: 30分ごと
*/30 * * * * $HOME/.local/bin/mail-reply-assistant run-once --account info@acme.example.com >> $HOME/.mail-reply-assistant/accounts/info@acme.example.com/logs/cron.log 2>&1

# Beta: 1時間ごと（負荷分散）
0 * * * * $HOME/.local/bin/mail-reply-assistant run-once --account user@beta-corp.com >> $HOME/.mail-reply-assistant/accounts/user@beta-corp.com/logs/cron.log 2>&1
```

`mail-reply-assistant` のフルパスは `which mail-reply-assistant` で確認。`uv tool install` した場合は `~/.local/bin/`、`uv sync` のみなら `<repo>/.venv/bin/`。

### `claude` コマンドの PATH 問題

cron 環境では PATH が最小化されています。`claude` が見つからないエラーが出る場合は明示的に PATH を追加してください。

```cron
PATH=/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:$HOME/.nvm/versions/node/v20.10.0/bin
*/30 * * * * $HOME/.local/bin/mail-reply-assistant run-once --account info@acme.example.com >> $HOME/.mail-reply-assistant/accounts/info@acme.example.com/logs/cron.log 2>&1
```

---

## Linux — systemd timer

ユーザーレベル（`systemctl --user`）で動かすのが推奨。アカウントごとにサービス・タイマーを作成します。

`~/.config/systemd/user/mail-reply-assistant-acme.service`（Acme 用）:

```ini
[Unit]
Description=Mail Reply Assistant — single run (info@acme.example.com)

[Service]
Type=oneshot
ExecStart=%h/.local/bin/mail-reply-assistant run-once --account info@acme.example.com
Environment=PATH=/usr/local/bin:/usr/bin:/bin:%h/.local/bin
StandardOutput=append:%h/.mail-reply-assistant/accounts/info@acme.example.com/logs/systemd.log
StandardError=append:%h/.mail-reply-assistant/accounts/info@acme.example.com/logs/systemd.log
```

`~/.config/systemd/user/mail-reply-assistant-acme.timer`:

```ini
[Unit]
Description=Run mail-reply-assistant (Acme) every 30 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=30min
Persistent=true

[Install]
WantedBy=timers.target
```

有効化：

```bash
systemctl --user daemon-reload
systemctl --user enable --now mail-reply-assistant-acme.timer
systemctl --user list-timers | grep mail-reply-assistant
journalctl --user -u mail-reply-assistant-acme.service -f
```

追加アカウントも同じ手順でサービス名・アカウント名を変えて作成してください。ユーザーがログアウトしても動かしたい場合は `loginctl enable-linger <username>`。

---

## Windows — Task Scheduler

PowerShell で登録：

```powershell
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
  -RepetitionInterval (New-TimeSpan -Minutes 30) `
  -RepetitionDuration (New-TimeSpan -Days 365)

$action = New-ScheduledTaskAction `
  -Execute "$env:LOCALAPPDATA\uv\tools\mail-reply-assistant\Scripts\mail-reply-assistant.exe" `
  -Argument "run-once --account info@acme.example.com"

Register-ScheduledTask -TaskName "Mail Reply Assistant (Acme)" `
  -Trigger $trigger -Action $action `
  -Description "Local IMAP draft generator — info@acme.example.com"
```

実行ファイルのパスは `where.exe mail-reply-assistant` で確認。Credential Manager にパスワードがあるユーザーで実行する必要があるため、タスクは「ユーザーがログオンしているときのみ実行」を推奨。

ログ確認：

```powershell
Get-Content "$env:USERPROFILE\.mail-reply-assistant\accounts\info@acme.example.com\logs\app.log" -Tail 50 -Wait
```

---

## ログとモニタリング

### ローテーション

`~/.mail-reply-assistant/accounts/<email>/logs/app.log` は `TimedRotatingFileHandler` で日次ローテーション。`config.yaml` の `logging.retain_days`（既定 30）で古いファイルを自動削除。

### 何が記録されるか

```
2026-04-25T08:42:34+0900 INFO fetched message_id_hash=de1f747ec306 from_domain=example.com status=fetched
2026-04-25T08:42:36+0900 INFO claude_run_start cwd=$HOME/.mail-reply-assistant/accounts/info@acme.example.com/workspace timeout=300
2026-04-25T08:43:38+0900 INFO claude_run_end returncode=0
2026-04-25T08:43:38+0900 INFO validate_ok safe_id=... risk_level=low status=validated
2026-04-25T08:43:39+0900 INFO draft_created safe_id=... status=draft_created
```

**ログに出ないもの**: メール本文全文、パスワード、認証トークン、IMAP UID 全文（末尾4桁マスク）、個人情報、添付ファイル内容。

### 失敗の検知

特定の文字列で grep してアラートに繋ぐのが手軽です。

```bash
grep -E "ERROR|claude_failed|imap_failed|validation_failed" ~/.mail-reply-assistant/accounts/info@acme.example.com/logs/app.log
```

---

## CLI と MCP の並行実行

定期実行の `run-once` が走っている最中に MCP サーバから `update_reply` 等を呼ぶと、advisory lock により後発が以下のエラーで終了します：

```
Workspace is locked by another process
```

これは仕様です。MCP クライアント（Claude Code / Claude Desktop）には数秒待って再試行するよう促されます。`run-once` は通常数秒〜数分で完了するため、現実的には問題になりません。

頻繁に衝突する場合は `INTERVAL_SECONDS` を長く（例: 1800 → 3600）するか、`run-once` の負荷タイミング（`agent.max_emails_per_run` を小さく）を調整してください。

---

## 既知の制限

- **CLI ベースのみ**: Claude Code の schedule / routine 機能には依存していません（仕様）
- **失敗の自動再試行なし**: `status=error` のメールは次回以降の `run-once` でスキップされ続けます。再処理は手動（[docs/CLI.md](CLI.md#リカバリ手順)）
- **Drafts フォルダを自動作成しない**: 事前に存在しないとエラー終了
- **`--all` フラグ未提供**: 全アカウント一括実行は意図的に未実装。アカウントごとに個別エントリを作成してください
