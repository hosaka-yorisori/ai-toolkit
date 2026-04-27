"""Tests for the CLI multi-account commands."""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from mail_reply_assistant.cli import app
from mail_reply_assistant.config import AccountConfig, add_or_replace_account, list_account_emails


def _seed_config(tmp_path: Path, *emails: str) -> Path:
    cfg_path = tmp_path / "config.yaml"
    for email in emails:
        add_or_replace_account(
            cfg_path,
            AccountConfig(
                email=email, imap_host="imap.example.com",
                imap_port=993, imap_ssl=True,
                inbox_folder="INBOX", drafts_folder="Drafts",
                label=email.split("@")[1].split(".")[0].title(),
            ),
        )
    return cfg_path


def test_list_accounts_empty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["list-accounts"])
    assert result.exit_code == 0
    assert "No accounts configured" in result.stdout


def test_list_accounts_shows_emails_and_labels(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@acme.example.com", "b@beta.example.com")
    runner = CliRunner()
    result = runner.invoke(app, ["list-accounts"])
    assert result.exit_code == 0
    assert "a@acme.example.com" in result.stdout
    assert "b@beta.example.com" in result.stdout
    assert "Acme" in result.stdout


def test_configure_requires_account_flag(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["configure"])
    # Typer: missing required option => exit code 2
    assert result.exit_code != 0
    assert "account" in result.output.lower()


def test_configure_rejects_invalid_account(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["configure", "--account", "a/b@x.com"])
    assert result.exit_code != 0
    assert "valid email" in result.stdout.lower() or "valid email" in result.output.lower()


def test_configure_creates_account_dir_and_workspace(
    tmp_path: Path, monkeypatch
) -> None:
    """configure populates accounts/<email>/workspace with policies copied."""
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    # Avoid touching the real keychain
    stored: dict = {}
    monkeypatch.setattr(
        "mail_reply_assistant.cli.store_password",
        lambda email, pw: stored.setdefault(email, pw),
    )
    runner = CliRunner()
    # Provide answers in order: imap_host, imap_port (default), inbox (default),
    # drafts (default), password
    result = runner.invoke(
        app,
        ["configure", "--account", "a@x.com"],
        input="imap.x.com\n\n\n\nsecretpw\n",
    )
    assert result.exit_code == 0, result.output
    base = tmp_path / "accounts" / "a@x.com"
    assert (base / "workspace").is_dir()
    assert (base / "workspace" / "CLAUDE.md").exists()
    assert (base / "workspace" / "policies").is_dir()
    assert stored == {"a@x.com": "secretpw"}


@pytest.mark.parametrize("cmd", [
    "check-config", "fetch", "generate", "validate", "create-drafts",
    "run-once", "list-pending", "show-log", "list-folders",
])
def test_commands_require_account(cmd: str, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, [cmd])
    assert result.exit_code != 0
    assert "account" in result.output.lower()


def test_unknown_account_does_not_create_empty_directory(
    tmp_path: Path, monkeypatch
) -> None:
    """Typo'd --account must not leave an empty accounts/<email>/ skeleton on disk."""
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "real@example.com")  # exists in config

    runner = CliRunner()
    # Typo'd account
    result = runner.invoke(app, ["fetch", "--account", "typo@example.com"])

    assert result.exit_code != 0
    assert "unknown account" in result.output.lower()
    # No directory should have been created for the typo
    assert not (tmp_path / "accounts" / "typo@example.com").exists()
    # And the real account's directory should also not have been touched
    assert not (tmp_path / "accounts" / "real@example.com").exists()


def test_remove_account_deletes_data_dir_and_keyring(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@x.com", "b@y.com")
    # Create some data dirs to verify deletion
    base = tmp_path / "accounts" / "a@x.com"
    (base / "workspace").mkdir(parents=True)
    (base / "workspace" / "marker").write_text("hi", encoding="utf-8")

    deleted = []
    monkeypatch.setattr(
        "mail_reply_assistant.cli.delete_password",
        lambda email: deleted.append(email),
    )
    runner = CliRunner()
    result = runner.invoke(
        app, ["remove-account", "--account", "a@x.com", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert not base.exists()
    assert deleted == ["a@x.com"]
    accs = list_account_emails(tmp_path / "config.yaml")
    assert [a.email for a in accs] == ["b@y.com"]


def test_remove_account_aborts_without_confirmation(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@x.com")
    runner = CliRunner()
    # Answer "n" to confirmation prompt
    result = runner.invoke(
        app, ["remove-account", "--account", "a@x.com"], input="n\n"
    )
    accs = list_account_emails(tmp_path / "config.yaml")
    assert [a.email for a in accs] == ["a@x.com"]


def test_sync_policies_overwrites_account_workspace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@x.com")

    base = tmp_path / "accounts" / "a@x.com" / "workspace"
    base.mkdir(parents=True)
    (base / "CLAUDE.md").write_text("STALE", encoding="utf-8")

    runner = CliRunner()
    result = runner.invoke(app, ["sync-policies", "--account", "a@x.com"])
    assert result.exit_code == 0, result.output
    # Real CLAUDE.md content from the repo should now overwrite STALE
    after = (base / "CLAUDE.md").read_text(encoding="utf-8")
    assert "STALE" not in after
    assert "Mail Reply Assistant Instructions" in after
    assert (base / "policies" / "forbidden_phrases.yaml").exists()
    assert (base / "templates" / "reply_json_schema.json").exists()


def test_legacy_layout_aborts_with_message(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    # Create legacy layout
    (tmp_path / "workspace").mkdir(parents=True)
    (tmp_path / "state.sqlite").write_bytes(b"fake")

    runner = CliRunner()
    # list-accounts is exempt; should NOT abort
    result_la = runner.invoke(app, ["list-accounts"])
    # commands that DO need a real account should abort
    result_fetch = runner.invoke(app, ["fetch", "--account", "a@x.com"])
    assert result_fetch.exit_code != 0
    assert "Legacy" in result_fetch.output or "legacy" in result_fetch.output


def test_check_config_uses_per_account_paths(tmp_path: Path, monkeypatch) -> None:
    """check-config calls load_account_config with the right email."""
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@x.com")

    captured = {}

    def fake_load(path, email):
        captured["email"] = email
        captured["path"] = path
        # Build a minimal real Config so the rest of check-config can run
        from mail_reply_assistant.config import (
            AgentConfig, ClaudeConfig, Config, LoggingConfig, MailConfig,
        )
        return Config(
            mail=MailConfig(email=email, imap_host="x", imap_port=993),
            agent=AgentConfig(),
            claude=ClaudeConfig(command="/bin/false"),  # ensures the claude check fails fast
            logging=LoggingConfig(),
        )

    monkeypatch.setattr("mail_reply_assistant.cli.load_account_config", fake_load)

    # Make `get_password` raise SecretError so we don't reach IMAP.
    from mail_reply_assistant.secrets import SecretError
    def raise_secret(email):
        raise SecretError("test")
    monkeypatch.setattr("mail_reply_assistant.cli.get_password", raise_secret)

    runner = CliRunner()
    runner.invoke(app, ["check-config", "--account", "a@x.com"])
    assert captured["email"] == "a@x.com"


def test_generate_retry_errors_resets_error_rows(
    tmp_path: Path, monkeypatch
) -> None:
    """`generate --retry-errors` flips error rows back to fetched before running."""
    monkeypatch.setenv("MAIL_REPLY_ASSISTANT_HOME", str(tmp_path))
    _seed_config(tmp_path, "a@x.com")

    from mail_reply_assistant.paths import UserPaths
    paths = UserPaths(root=tmp_path, account_email="a@x.com")
    paths.ensure()

    from mail_reply_assistant.state_store import (
        STATUS_ERROR,
        STATUS_FETCHED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<m1@x>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="m1",
        has_attachment=False,
    )
    store.update_status("<m1@x>", STATUS_ERROR)

    # Stub Claude out — generate must not actually shell out during tests.
    called = {"n": 0}
    def fake_run(config, paths_):
        called["n"] += 1
        # Simulate Claude producing a reply file so the row advances to generated.
        (paths_.replies_dir / "m1.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "mail_reply_assistant.claude_runner.run_claude", fake_run
    )

    runner = CliRunner()
    result = runner.invoke(
        app, ["generate", "--account", "a@x.com", "--retry-errors"]
    )
    assert result.exit_code == 0, result.output
    assert "reset 1 error rows to fetched" in result.output.lower() or \
        "reset 1 error rows" in result.output
    assert called["n"] == 1
    # Row was reset to fetched, then advanced past it during generate.
    row = store.get_by_safe_id("m1")
    assert row["status"] != STATUS_ERROR
    assert row["status"] != STATUS_FETCHED
