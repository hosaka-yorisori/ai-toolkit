"""SQLite state store for processed messages and run logs."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

# Allowed status transitions (advisory only; enforced as documentation).
STATUS_FETCHED = "fetched"
STATUS_GENERATED = "generated"
STATUS_VALIDATED = "validated"
STATUS_DRAFT_CREATED = "draft_created"
STATUS_DRAFT_DELETED = "draft_deleted"
STATUS_SKIPPED = "skipped"
STATUS_VALIDATION_FAILED = "validation_failed"
STATUS_ERROR = "error"

ALL_STATUSES = {
    STATUS_FETCHED,
    STATUS_GENERATED,
    STATUS_VALIDATED,
    STATUS_DRAFT_CREATED,
    STATUS_DRAFT_DELETED,
    STATUS_SKIPPED,
    STATUS_VALIDATION_FAILED,
    STATUS_ERROR,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id TEXT NOT NULL UNIQUE,
  imap_uid TEXT,
  from_addr TEXT,
  subject_hash TEXT,
  fetched_at TEXT NOT NULL,
  generated_at TEXT,
  draft_created_at TEXT,
  risk_level TEXT,
  status TEXT NOT NULL,
  safe_id TEXT,
  has_attachment INTEGER DEFAULT 0,
  imap_draft_uid TEXT,
  last_edited_at TEXT
);

CREATE TABLE IF NOT EXISTS run_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  fetched_count INTEGER DEFAULT 0,
  generated_count INTEGER DEFAULT 0,
  draft_created_count INTEGER DEFAULT 0,
  error_count INTEGER DEFAULT 0
);
"""

_MIGRATIONS = [
    "ALTER TABLE processed_messages ADD COLUMN imap_draft_uid TEXT",
    "ALTER TABLE processed_messages ADD COLUMN last_edited_at TEXT",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.executescript(SCHEMA)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            # Best-effort idempotent migrations for older DBs.
            for stmt in _MIGRATIONS:
                try:
                    con.execute(stmt)
                except sqlite3.OperationalError:
                    pass  # column already exists

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self._db_path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    # --- processed_messages -------------------------------------------------

    def is_processed(self, message_id: str) -> bool:
        with self._connect() as con:
            row = con.execute(
                "SELECT 1 FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row is not None

    def insert_fetched(
        self,
        *,
        message_id: str,
        imap_uid: Optional[str],
        from_addr: str,
        subject_hash: str,
        safe_id: str,
        has_attachment: bool,
    ) -> bool:
        """Insert a fetched record. Returns True if newly inserted."""
        try:
            with self._connect() as con:
                con.execute(
                    """
                    INSERT INTO processed_messages
                        (message_id, imap_uid, from_addr, subject_hash,
                         fetched_at, status, safe_id, has_attachment)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        message_id,
                        imap_uid,
                        from_addr,
                        subject_hash,
                        _now(),
                        STATUS_FETCHED,
                        safe_id,
                        1 if has_attachment else 0,
                    ),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def update_status(
        self,
        message_id: str,
        status: str,
        *,
        risk_level: Optional[str] = None,
        imap_draft_uid: Optional[str] = None,
        bump_edited_at: bool = False,
    ) -> None:
        if status not in ALL_STATUSES:
            raise ValueError(f"Unknown status: {status}")
        timestamp_field = None
        if status == STATUS_GENERATED:
            timestamp_field = "generated_at"
        elif status == STATUS_DRAFT_CREATED:
            timestamp_field = "draft_created_at"
        with self._connect() as con:
            sets = ["status = ?"]
            params: list = [status]
            if timestamp_field:
                sets.append(f"{timestamp_field} = ?")
                params.append(_now())
            if risk_level is not None:
                sets.append("risk_level = ?")
                params.append(risk_level)
            if imap_draft_uid is not None:
                sets.append("imap_draft_uid = ?")
                params.append(imap_draft_uid)
            if bump_edited_at:
                sets.append("last_edited_at = ?")
                params.append(_now())
            params.append(message_id)
            con.execute(
                f"UPDATE processed_messages SET {', '.join(sets)} WHERE message_id = ?",
                params,
            )

    def set_imap_draft_uid(self, message_id: str, imap_draft_uid: Optional[str]) -> None:
        with self._connect() as con:
            con.execute(
                "UPDATE processed_messages SET imap_draft_uid = ? WHERE message_id = ?",
                (imap_draft_uid, message_id),
            )

    def get_by_message_id(self, message_id: str) -> Optional[sqlite3.Row]:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row

    def get_by_status(self, status: str) -> list[sqlite3.Row]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM processed_messages WHERE status = ? ORDER BY id",
                (status,),
            ).fetchall()
        return list(rows)

    def reset_errors_to_fetched(self) -> int:
        """Move every row in `error` status back to `fetched` so generate can retry.

        Returns the number of rows reset. Other status fields (risk_level,
        timestamps, imap_draft_uid) are left untouched — only `status` flips.
        """
        with self._connect() as con:
            cur = con.execute(
                "UPDATE processed_messages SET status = ? WHERE status = ?",
                (STATUS_FETCHED, STATUS_ERROR),
            )
            return cur.rowcount

    def get_by_safe_id(self, safe_id: str) -> Optional[sqlite3.Row]:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM processed_messages WHERE safe_id = ?",
                (safe_id,),
            ).fetchone()
        return row

    def list_pending(self) -> list[sqlite3.Row]:
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT * FROM processed_messages
                WHERE status IN (?, ?, ?, ?, ?)
                ORDER BY fetched_at DESC
                """,
                (
                    STATUS_FETCHED,
                    STATUS_GENERATED,
                    STATUS_VALIDATED,
                    STATUS_VALIDATION_FAILED,
                    STATUS_ERROR,
                ),
            ).fetchall()
        return list(rows)

    def list_all(self) -> list[sqlite3.Row]:
        """Every record, newest first. Used as the default for `list_mails`."""
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM processed_messages ORDER BY fetched_at DESC"
            ).fetchall()
        return list(rows)

    def find_safe_id_by_imap_draft_uid(self, imap_draft_uid: str) -> Optional[str]:
        with self._connect() as con:
            row = con.execute(
                "SELECT safe_id FROM processed_messages WHERE imap_draft_uid = ?",
                (imap_draft_uid,),
            ).fetchone()
        return row["safe_id"] if row else None

    def find_safe_id_by_original_message_id(self, message_id: str) -> Optional[str]:
        """Look up our local safe_id from the IMAP draft's In-Reply-To header.

        The draft's In-Reply-To references the *original* email's Message-ID,
        which we store in `processed_messages.message_id`.
        """
        with self._connect() as con:
            row = con.execute(
                "SELECT safe_id FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return row["safe_id"] if row else None

    # --- run_logs -----------------------------------------------------------

    def start_run(self, run_id: str) -> int:
        with self._connect() as con:
            cur = con.execute(
                "INSERT INTO run_logs (run_id, started_at) VALUES (?, ?)",
                (run_id, _now()),
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        row_id: int,
        *,
        fetched: int = 0,
        generated: int = 0,
        draft_created: int = 0,
        errors: int = 0,
    ) -> None:
        with self._connect() as con:
            con.execute(
                """
                UPDATE run_logs SET finished_at = ?,
                    fetched_count = ?, generated_count = ?,
                    draft_created_count = ?, error_count = ?
                WHERE id = ?
                """,
                (_now(), fetched, generated, draft_created, errors, row_id),
            )
