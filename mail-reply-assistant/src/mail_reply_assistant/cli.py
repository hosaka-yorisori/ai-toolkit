"""Typer CLI entry point for mail-reply-assistant."""
from __future__ import annotations

import shutil
import socket
import uuid

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import claude_runner, fetch_mail
from .config import (
    AccountConfig,
    Config,
    ConfigError,
    add_or_replace_account,
    list_account_emails,
    load_account_config,
    remove_account_from_config,
)
from .create_imap_draft import append_draft_to_imap
from .imap_client import (
    IMAPAuthError,
    IMAPCommandError,
    IMAPConnectionError,
    IMAPFolderError,
    ImapClient,
)
from .logger import get_logger, setup_logging
from .paths import UserPaths, user_paths, validate_account_email
from .reply_schema import Reply
from .secrets import SecretError, delete_password, get_password, store_password
from .state_store import (
    STATUS_DRAFT_CREATED,
    STATUS_ERROR,
    STATUS_FETCHED,
    STATUS_GENERATED,
    STATUS_VALIDATED,
    STATUS_VALIDATION_FAILED,
    StateStore,
)
from .validate_reply import load_forbidden_phrases, validate_reply_json

app = typer.Typer(
    add_completion=False,
    help="Local IMAP mail reply draft agent powered by Claude Code. Never sends mail.",
)

console = Console()


def _abort_if_legacy_layout() -> None:
    """Refuse to run if the user has the pre-multi-account directory layout."""
    paths = user_paths()
    legacy_db = paths.root / "state.sqlite"
    legacy_workspace = paths.root / "workspace"
    if legacy_db.exists() or legacy_workspace.exists():
        console.print(
            "[red]Legacy single-account layout detected at "
            f"{paths.root}[/red]\n"
            "This version requires per-account isolation. Please move/back up "
            "the old data and reconfigure:\n"
            f"  mv {paths.root} {paths.root}.legacy-backup\n"
            "  mail-reply-assistant configure --account <email>"
        )
        raise typer.Exit(1)


def _bootstrap(account: str) -> tuple[Config, UserPaths, StateStore]:
    """Load per-account config, init logger, and open the per-account state DB."""
    paths_root = user_paths()
    paths = user_paths(account_email=account)
    try:
        config = load_account_config(paths_root.config_file, account)  # validate before disk
    except ConfigError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    paths.ensure()
    setup_logging(paths.app_log, config.logging.level, config.logging.retain_days)
    store = StateStore(paths.state_db)
    return config, paths, store


# --------------------------------------------------------------------------- #
# configure                                                                   #
# --------------------------------------------------------------------------- #


@app.command()
def configure(
    account: str = typer.Option(
        ..., "--account", help="Email address of the account to configure."
    ),
) -> None:
    """Interactively register or update an account's IMAP settings + password."""
    paths_root = user_paths()
    paths_root.root.mkdir(parents=True, exist_ok=True)

    try:
        validate_account_email(account)
    except ValueError as e:
        console.print(f"[red]--account must be a valid email address: {e}[/red]")
        raise typer.Exit(1) from e

    cfg_path = paths_root.config_file
    existing = []
    if cfg_path.exists():
        existing = [a.email for a in list_account_emails(cfg_path)]
    if account in existing:
        if not Confirm.ask(
            f"Account {account} already exists in {cfg_path}. Overwrite?",
            default=False,
        ):
            console.print("[yellow]Aborted. No changes made.[/yellow]")
            raise typer.Exit(0)

    console.print(f"[bold]Configuring account: {account}[/bold]")
    imap_host = Prompt.ask("IMAP host (e.g. imap.example.com)").strip()
    imap_port = int(Prompt.ask("IMAP port", default="993").strip())
    inbox_folder = Prompt.ask("INBOX folder name", default="INBOX").strip()
    drafts_folder = Prompt.ask("Drafts folder name", default="Drafts").strip()
    password = Prompt.ask("IMAP password", password=True)
    if not password:
        console.print("[red]Password is required.[/red]")
        raise typer.Exit(1)

    add_or_replace_account(
        cfg_path,
        AccountConfig(
            email=account,
            imap_host=imap_host,
            imap_port=imap_port,
            imap_ssl=True,
            inbox_folder=inbox_folder,
            drafts_folder=drafts_folder,
        ),
    )
    store_password(account, password)

    paths = user_paths(account_email=account)
    paths.ensure()
    claude_runner.sync_workspace(paths)

    console.print(f"[green]Saved[/green] config entry to {cfg_path}")
    console.print("[green]Stored[/green] IMAP password in OS keychain.")
    console.print(
        f"Workspace ready at {paths.workspace}. "
        f"Run [bold]mail-reply-assistant check-config --account {account}[/bold] next."
    )


# --------------------------------------------------------------------------- #
# list-accounts                                                               #
# --------------------------------------------------------------------------- #


@app.command("list-accounts")
def list_accounts() -> None:
    """List all accounts registered in config.yaml."""
    paths = user_paths()
    if not paths.config_file.exists():
        console.print(
            "[yellow]No accounts configured. "
            "Run `mail-reply-assistant configure --account <email>`.[/yellow]"
        )
        raise typer.Exit(0)
    accounts = list_account_emails(paths.config_file)
    if not accounts:
        console.print(
            "[yellow]No accounts configured. "
            "Run `mail-reply-assistant configure --account <email>`.[/yellow]"
        )
        return
    table = Table(title="Configured accounts")
    table.add_column("email")
    table.add_column("label")
    table.add_column("imap_host")
    for a in accounts:
        table.add_row(a.email, a.label or "", a.imap_host)
    console.print(table)


# --------------------------------------------------------------------------- #
# remove-account                                                              #
# --------------------------------------------------------------------------- #


@app.command("remove-account")
def remove_account(
    account: str = typer.Option(..., "--account", help="Account email."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Permanently delete an account's data, keyring entry, and config entry."""
    _abort_if_legacy_layout()
    paths_root = user_paths()
    if not paths_root.config_file.exists():
        console.print("[yellow]No config.yaml; nothing to remove.[/yellow]")
        raise typer.Exit(0)
    accounts = list_account_emails(paths_root.config_file)
    if account not in [a.email for a in accounts]:
        console.print(f"[yellow]Account {account} not in config.[/yellow]")
        raise typer.Exit(0)
    if not yes and not Confirm.ask(
        f"This will delete {account} data permanently. Continue?", default=False
    ):
        console.print("[yellow]Aborted.[/yellow]")
        raise typer.Exit(0)

    base = paths_root.root / "accounts" / account
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)
    delete_password(account)
    remove_account_from_config(paths_root.config_file, account)
    console.print(f"[green]Removed[/green] account {account}")


# --------------------------------------------------------------------------- #
# check-config                                                                #
# --------------------------------------------------------------------------- #


@app.command("check-config")
def check_config(
    account: str = typer.Option(
        ..., "--account", help="Account email to check."
    ),
) -> None:
    """Verify IMAP connectivity, Drafts folder existence, and Claude Code availability.

    This command does NOT fetch any email body.
    """
    _abort_if_legacy_layout()
    paths_root = user_paths()
    paths = user_paths(account_email=account)
    try:
        config = load_account_config(paths_root.config_file, account)
    except ConfigError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    paths.ensure()
    setup_logging(paths.app_log, config.logging.level, config.logging.retain_days)
    logger = get_logger()

    issues: list[str] = []

    # Claude command
    if shutil.which(config.claude.command) is None:
        issues.append(
            f"Claude Code command not found in PATH: {config.claude.command!r}"
        )
        console.print(f"[red]✗[/red] Claude command: {config.claude.command} (not found)")
    else:
        console.print(f"[green]✓[/green] Claude command: {config.claude.command}")

    # IMAP
    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        console.print(f"[red]✗[/red] IMAP password: {e}")
        issues.append(str(e))
        password = None

    if password is not None:
        try:
            with ImapClient(
                host=config.mail.imap_host,
                port=config.mail.imap_port,
                email_addr=config.mail.email,
                password=password,
                use_ssl=config.mail.imap_ssl,
                timeout=15,
            ) as client:
                console.print(
                    f"[green]✓[/green] IMAP login: {config.mail.email}@{config.mail.imap_host}"
                )
                folders = client.list_folders()
                if config.mail.inbox_folder in folders:
                    console.print(f"[green]✓[/green] INBOX folder: {config.mail.inbox_folder}")
                else:
                    msg = (
                        f"INBOX folder {config.mail.inbox_folder!r} not found. "
                        f"Available: {folders!r}"
                    )
                    console.print(f"[red]✗[/red] {msg}")
                    issues.append(msg)
                if config.mail.drafts_folder in folders:
                    console.print(f"[green]✓[/green] Drafts folder: {config.mail.drafts_folder}")
                else:
                    msg = (
                        f"Drafts folder {config.mail.drafts_folder!r} not found "
                        f"(this tool will not auto-create it). Available: {folders!r}"
                    )
                    console.print(f"[red]✗[/red] {msg}")
                    issues.append(msg)
        except IMAPConnectionError as e:
            console.print(f"[red]✗[/red] IMAP connect: {e}")
            issues.append(str(e))
        except IMAPAuthError as e:
            console.print(f"[red]✗[/red] IMAP auth: {e}")
            issues.append(str(e))
        except (IMAPCommandError, IMAPFolderError, socket.timeout) as e:
            console.print(f"[red]✗[/red] IMAP: {e}")
            issues.append(str(e))

    if issues:
        logger.warning("check_config_failed count=%d", len(issues))
        raise typer.Exit(1)
    logger.info("check_config_ok")
    console.print("[bold green]All checks passed.[/bold green]")


# --------------------------------------------------------------------------- #
# fetch                                                                       #
# --------------------------------------------------------------------------- #


@app.command()
def fetch(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """Fetch unprocessed mails from IMAP and write Markdown into mails/."""
    _abort_if_legacy_layout()
    config, paths, store = _bootstrap(account)
    logger = get_logger()
    run_id = uuid.uuid4().hex[:12]
    row = store.start_run(run_id)
    try:
        result = fetch_mail.fetch_mails(config, paths, store)
        store.finish_run(
            row, fetched=result.fetched, errors=result.errors
        )
        console.print(
            f"[green]Fetched[/green] {result.fetched} new, "
            f"skipped {result.skipped} already-processed, errors {result.errors}"
        )
    except Exception as e:
        logger.exception("fetch_failed error_type=%s", type(e).__name__)
        store.finish_run(row, errors=1)
        console.print(f"[red]Fetch failed:[/red] {e}")
        raise typer.Exit(1) from e


# --------------------------------------------------------------------------- #
# generate                                                                    #
# --------------------------------------------------------------------------- #


@app.command()
def generate(
    account: str = typer.Option(..., "--account", help="Account email."),
    retry_errors: bool = typer.Option(
        False,
        "--retry-errors",
        help="Reset rows in `error` status back to `fetched` before generating, "
             "so previously-failed mails are retried.",
    ),
) -> None:
    """Run Claude Code to produce reply JSONs in replies/."""
    _abort_if_legacy_layout()
    config, paths, store = _bootstrap(account)
    logger = get_logger()

    if retry_errors:
        reset = store.reset_errors_to_fetched()
        logger.info("retry_errors_reset count=%d", reset)
        if reset:
            console.print(
                f"[cyan]Retry:[/cyan] reset {reset} error rows to fetched."
            )
        else:
            console.print("[cyan]Retry:[/cyan] no error rows to reset.")

    pending = store.get_by_status(STATUS_FETCHED)
    if not pending:
        console.print("[yellow]No fetched mails awaiting generation.[/yellow]")
        return

    try:
        claude_runner.run_claude(config, paths)
    except claude_runner.ClaudeRunnerError as e:
        logger.error("claude_failed error_type=%s", type(e).__name__)
        console.print(f"[red]Claude Code failed:[/red] {e}")
        raise typer.Exit(1) from e

    generated = 0
    schema_invalid = 0
    for row in pending:
        safe_id = row["safe_id"]
        reply_path = paths.replies_dir / f"{safe_id}.json"
        if not reply_path.exists():
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.warning(
                "generate_missing_output safe_id=%s status=%s",
                safe_id,
                STATUS_ERROR,
            )
            continue
        # Schema-validate immediately. If Claude Code drifted from the Reply
        # schema (extra fields, nulls, missing required), quarantine the JSON
        # right away so later steps (validate, create-drafts, MCP get_reply)
        # don't have to handle malformed payloads.
        try:
            Reply.model_validate_json(reply_path.read_text(encoding="utf-8"))
        except ValidationError as e:
            rejected = paths.replies_rejected_dir / f"{safe_id}.json"
            paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
            try:
                reply_path.replace(rejected)
            except OSError:
                pass
            store.update_status(row["message_id"], STATUS_VALIDATION_FAILED)
            logger.warning(
                "schema_invalid_at_generate safe_id=%s reason=%s",
                safe_id,
                e.errors()[0]["msg"],
            )
            schema_invalid += 1
            continue
        store.update_status(row["message_id"], STATUS_GENERATED)
        generated += 1
    if schema_invalid:
        console.print(
            f"[green]Generated[/green] {generated} reply JSONs, "
            f"[yellow]quarantined[/yellow] {schema_invalid} schema-invalid"
        )
    else:
        console.print(f"[green]Generated[/green] {generated} reply JSONs")


# --------------------------------------------------------------------------- #
# validate                                                                    #
# --------------------------------------------------------------------------- #


@app.command()
def validate(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """Validate generated reply JSONs and quarantine unsafe ones."""
    _abort_if_legacy_layout()
    config, paths, store = _bootstrap(account)
    logger = get_logger()
    forbidden = load_forbidden_phrases(paths.policies_dir / "forbidden_phrases.yaml")
    pending = store.get_by_status(STATUS_GENERATED)
    if not pending:
        console.print("[yellow]No generated replies awaiting validation.[/yellow]")
        return

    passed = 0
    rejected = 0

    for row in pending:
        safe_id = row["safe_id"]
        reply_path = paths.replies_dir / f"{safe_id}.json"
        mail_path = paths.mails_dir / f"{safe_id}.md"
        if not reply_path.exists():
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.warning("validate_missing_reply safe_id=%s", safe_id)
            continue

        outcome = validate_reply_json(
            reply_path,
            mail_path,
            forbidden,
            allow_high_risk_draft=config.agent.allow_high_risk_draft,
        )
        if outcome.ok and outcome.reply is not None:
            store.update_status(
                row["message_id"], STATUS_VALIDATED, risk_level=outcome.risk_level
            )
            passed += 1
            logger.info(
                "validate_ok safe_id=%s risk_level=%s status=%s",
                safe_id,
                outcome.risk_level,
                STATUS_VALIDATED,
            )
        else:
            quarantined = paths.replies_rejected_dir / f"{safe_id}.json"
            paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
            try:
                reply_path.replace(quarantined)
            except OSError:
                pass
            store.update_status(
                row["message_id"], STATUS_VALIDATION_FAILED, risk_level=outcome.risk_level
            )
            rejected += 1
            logger.info(
                "validate_rejected safe_id=%s risk_level=%s reasons=%s status=%s",
                safe_id,
                outcome.risk_level,
                ",".join(outcome.reasons),
                STATUS_VALIDATION_FAILED,
            )

    console.print(
        f"[green]Validated[/green] {passed} ok, [yellow]rejected[/yellow] {rejected}"
    )


# --------------------------------------------------------------------------- #
# create-drafts                                                               #
# --------------------------------------------------------------------------- #


@app.command("create-drafts")
def create_drafts(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """APPEND validated replies into the IMAP Drafts folder."""
    _abort_if_legacy_layout()
    config, paths, store = _bootstrap(account)
    logger = get_logger()

    pending = store.get_by_status(STATUS_VALIDATED)
    if not pending:
        console.print("[yellow]No validated replies awaiting draft creation.[/yellow]")
        return

    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e

    created = 0
    errors = 0
    for row in pending:
        safe_id = row["safe_id"]
        reply_path = paths.replies_dir / f"{safe_id}.json"
        mail_path = paths.mails_dir / f"{safe_id}.md"
        if not reply_path.exists():
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.warning("create_drafts_missing_reply safe_id=%s", safe_id)
            continue
        try:
            try:
                reply = Reply.model_validate_json(reply_path.read_text(encoding="utf-8"))
            except ValidationError as e:
                # Schema-invalid reply: quarantine and skip without aborting the rest.
                rejected = paths.replies_rejected_dir / f"{safe_id}.json"
                paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
                try:
                    reply_path.replace(rejected)
                except OSError:
                    pass
                store.update_status(row["message_id"], STATUS_VALIDATION_FAILED)
                logger.warning(
                    "create_drafts_schema_invalid safe_id=%s reason=%s",
                    safe_id,
                    e.errors()[0]["msg"],
                )
                errors += 1
                continue
            new_uid = append_draft_to_imap(config, reply, mail_path, password)
            done_path = paths.replies_done_dir / f"{safe_id}.json"
            paths.replies_done_dir.mkdir(parents=True, exist_ok=True)
            reply_path.replace(done_path)
            store.update_status(
                row["message_id"],
                STATUS_DRAFT_CREATED,
                imap_draft_uid=new_uid,
            )
            created += 1
            logger.info(
                "draft_created safe_id=%s status=%s",
                safe_id,
                STATUS_DRAFT_CREATED,
            )
        except (IMAPConnectionError, IMAPAuthError) as e:
            console.print(f"[red]IMAP error, aborting:[/red] {e}")
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.exception("create_drafts_imap_failed error_type=%s", type(e).__name__)
            errors += 1
            break
        except (IMAPFolderError, IMAPCommandError) as e:
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.exception("create_drafts_failed safe_id=%s error_type=%s", safe_id, type(e).__name__)
            errors += 1
        except Exception as e:
            store.update_status(row["message_id"], STATUS_ERROR)
            logger.exception("create_drafts_failed safe_id=%s error_type=%s", safe_id, type(e).__name__)
            errors += 1

    console.print(
        f"[green]Created[/green] {created} drafts, errors {errors}"
    )


# --------------------------------------------------------------------------- #
# run-once                                                                    #
# --------------------------------------------------------------------------- #


@app.command("run-once")
def run_once(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """Run fetch → generate → validate → create-drafts in sequence."""
    _abort_if_legacy_layout()
    # Each step writes its own logs and tolerates per-message errors.
    # If any step exits with a non-zero typer.Exit, propagation stops the pipeline.
    fetch(account=account)
    generate(account=account)
    validate(account=account)
    create_drafts(account=account)


# --------------------------------------------------------------------------- #
# list-pending                                                                #
# --------------------------------------------------------------------------- #


@app.command("list-pending")
def list_pending(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """List mails that have been fetched but not yet drafted (or have failed)."""
    _abort_if_legacy_layout()
    _, _, store = _bootstrap(account)
    rows = store.list_pending()
    table = Table(title="Pending / In-Flight Mails")
    table.add_column("safe_id", overflow="fold")
    table.add_column("from_addr")
    table.add_column("status")
    table.add_column("risk")
    for row in rows:
        table.add_row(
            str(row["safe_id"] or ""),
            str(row["from_addr"] or ""),
            str(row["status"] or ""),
            str(row["risk_level"] or ""),
        )
    if not rows:
        console.print("[yellow]No pending entries.[/yellow]")
    else:
        console.print(table)


# --------------------------------------------------------------------------- #
# show-log                                                                    #
# --------------------------------------------------------------------------- #


@app.command("list-folders")
def list_folders(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """List all IMAP folders/mailboxes on the configured server.

    Useful when configuring `mail.inbox_folder` / `mail.drafts_folder` because
    different providers use different names (e.g. `INBOX`, `[Gmail]/Drafts`,
    `下書き`).
    """
    _abort_if_legacy_layout()
    paths_root = user_paths()
    paths = user_paths(account_email=account)
    try:
        config = load_account_config(paths_root.config_file, account)
    except ConfigError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    paths.ensure()
    setup_logging(paths.app_log, config.logging.level, config.logging.retain_days)
    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    try:
        with ImapClient(
            host=config.mail.imap_host,
            port=config.mail.imap_port,
            email_addr=config.mail.email,
            password=password,
            use_ssl=config.mail.imap_ssl,
            timeout=15,
        ) as client:
            folders = client.list_folders()
    except (IMAPConnectionError, IMAPAuthError, IMAPCommandError) as e:
        console.print(f"[red]IMAP error:[/red] {e}")
        raise typer.Exit(1) from e

    table = Table(title=f"IMAP folders on {config.mail.imap_host}")
    table.add_column("Folder")
    table.add_column("Role")
    for f in folders:
        roles = []
        if f == config.mail.inbox_folder:
            roles.append("[green]inbox[/green]")
        if f == config.mail.drafts_folder:
            roles.append("[cyan]drafts[/cyan]")
        table.add_row(f, ", ".join(roles))
    console.print(table)


@app.command("show-log")
def show_log(
    account: str = typer.Option(..., "--account", help="Account email."),
    lines: int = typer.Option(50, "--lines", "-n", help="Number of trailing lines"),
) -> None:
    """Show the last N lines of app.log."""
    _abort_if_legacy_layout()
    paths = user_paths(account_email=account)
    if not paths.app_log.exists():
        console.print("[yellow]No log file yet.[/yellow]")
        return
    text = paths.app_log.read_text(encoding="utf-8", errors="replace")
    tail = text.splitlines()[-lines:]
    for line in tail:
        console.print(line)


# --------------------------------------------------------------------------- #
# uninstall-secret (utility, not in spec but useful for testing)              #
# --------------------------------------------------------------------------- #


@app.command("sync-policies")
def sync_policies(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """Re-copy CLAUDE.md / policies / templates from the app distribution."""
    _abort_if_legacy_layout()
    paths_root = user_paths()
    if not paths_root.config_file.exists():
        console.print("[red]No config.yaml. Run configure first.[/red]")
        raise typer.Exit(1)
    accounts = [a.email for a in list_account_emails(paths_root.config_file)]
    if account not in accounts:
        console.print(f"[red]Unknown account: {account}[/red]")
        raise typer.Exit(1)
    paths = user_paths(account_email=account)
    paths.ensure()
    claude_runner.sync_workspace(paths)
    console.print(f"[green]Synced[/green] policies into {paths.workspace}")


@app.command(hidden=True)
def forget_password(
    account: str = typer.Option(..., "--account", help="Account email."),
) -> None:
    """Delete the stored IMAP password for the given account from the OS keychain."""
    delete_password(account)
    console.print(f"[green]Deleted[/green] keychain entry for {account}")


if __name__ == "__main__":
    app()
