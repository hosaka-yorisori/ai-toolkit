"""Tests for state_store."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant.state_store import (
    STATUS_DRAFT_CREATED,
    STATUS_ERROR,
    STATUS_FETCHED,
    STATUS_GENERATED,
    STATUS_VALIDATION_FAILED,
    StateStore,
)


def _store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "state.sqlite")


def _insert(store: StateStore, message_id: str, safe_id: str = "abc") -> bool:
    return store.insert_fetched(
        message_id=message_id,
        imap_uid="42",
        from_addr="alice@example.com",
        subject_hash="hash",
        safe_id=safe_id,
        has_attachment=False,
    )


def test_insert_and_check_processed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert not store.is_processed("<m1@x>")
    assert _insert(store, "<m1@x>") is True
    assert store.is_processed("<m1@x>") is True


def test_duplicate_insert_is_noop(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert _insert(store, "<m1@x>") is True
    # Second insert should not create a new row, returns False.
    assert _insert(store, "<m1@x>") is False


def test_status_transitions(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _insert(store, "<m1@x>", safe_id="m1")
    rows = store.get_by_status(STATUS_FETCHED)
    assert len(rows) == 1
    store.update_status("<m1@x>", STATUS_GENERATED)
    assert len(store.get_by_status(STATUS_FETCHED)) == 0
    assert len(store.get_by_status(STATUS_GENERATED)) == 1
    store.update_status("<m1@x>", STATUS_DRAFT_CREATED, risk_level="low")
    final = store.get_by_safe_id("m1")
    assert final["status"] == STATUS_DRAFT_CREATED
    assert final["risk_level"] == "low"
    assert final["draft_created_at"] is not None


def test_unknown_status_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _insert(store, "<m1@x>")
    with pytest.raises(ValueError):
        store.update_status("<m1@x>", "garbage")


def test_run_logs_record(tmp_path: Path) -> None:
    store = _store(tmp_path)
    row_id = store.start_run("run-abc")
    store.finish_run(row_id, fetched=2, generated=1, draft_created=1, errors=0)
    # Just ensure no exception and the run is recorded; pull via raw query.
    import sqlite3
    con = sqlite3.connect(tmp_path / "state.sqlite")
    rows = con.execute(
        "SELECT run_id, fetched_count, draft_created_count FROM run_logs"
    ).fetchall()
    con.close()
    assert rows == [("run-abc", 2, 1)]


def test_reset_errors_to_fetched_only_touches_error_rows(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _insert(store, "<m1@x>", safe_id="m1")
    _insert(store, "<m2@x>", safe_id="m2")
    _insert(store, "<m3@x>", safe_id="m3")
    store.update_status("<m1@x>", STATUS_ERROR)
    store.update_status("<m2@x>", STATUS_ERROR)
    store.update_status("<m3@x>", STATUS_GENERATED)

    reset = store.reset_errors_to_fetched()

    assert reset == 2
    assert store.get_by_safe_id("m1")["status"] == STATUS_FETCHED
    assert store.get_by_safe_id("m2")["status"] == STATUS_FETCHED
    # Untouched: a row that was already past `error` (e.g. `generated`) stays put.
    assert store.get_by_safe_id("m3")["status"] == STATUS_GENERATED


def test_reset_errors_to_fetched_returns_zero_when_no_errors(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _insert(store, "<m1@x>", safe_id="m1")
    assert store.reset_errors_to_fetched() == 0


def test_list_pending_excludes_draft_created(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _insert(store, "<m1@x>", safe_id="m1")
    _insert(store, "<m2@x>", safe_id="m2")
    store.update_status("<m1@x>", STATUS_DRAFT_CREATED)
    store.update_status("<m2@x>", STATUS_VALIDATION_FAILED)
    rows = store.list_pending()
    safe_ids = [r["safe_id"] for r in rows]
    assert "m1" not in safe_ids
    assert "m2" in safe_ids
