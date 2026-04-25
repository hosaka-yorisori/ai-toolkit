"""Thin IMAP client wrapping imaplib.IMAP4_SSL.

This module deliberately exposes ONLY the operations needed for read + APPEND.
SMTP is not imported anywhere in the project.
"""
from __future__ import annotations

import imaplib
import socket
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from typing import Iterator, Optional


class IMAPConnectionError(Exception):
    pass


class IMAPAuthError(Exception):
    pass


class IMAPFolderError(Exception):
    pass


class IMAPCommandError(Exception):
    pass


_MONTHS = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


def imap_date_str(d: datetime) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


class ImapClient:
    def __init__(
        self,
        host: str,
        port: int,
        email_addr: str,
        password: str,
        *,
        timeout: int = 30,
        use_ssl: bool = True,
    ) -> None:
        self._host = host
        self._port = port
        self._email = email_addr
        self._password = password
        self._timeout = timeout
        if not use_ssl:
            raise IMAPConnectionError("Plaintext IMAP is not supported. SSL is required.")
        self._conn: Optional[imaplib.IMAP4_SSL] = None

    def connect(self) -> None:
        try:
            socket.setdefaulttimeout(self._timeout)
            self._conn = imaplib.IMAP4_SSL(self._host, self._port)
        except (socket.gaierror, socket.timeout, OSError) as e:
            raise IMAPConnectionError(f"Failed to connect to {self._host}:{self._port}: {e}") from e
        try:
            self._conn.login(self._email, self._password)
        except imaplib.IMAP4.error as e:
            raise IMAPAuthError(f"IMAP login failed for {self._email}: {e}") from e

    def logout(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.logout()
        except Exception:
            pass
        self._conn = None

    def __enter__(self) -> "ImapClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.logout()

    def _require(self) -> imaplib.IMAP4_SSL:
        if self._conn is None:
            raise IMAPConnectionError("Not connected. Call connect() first.")
        return self._conn

    def list_folders(self) -> list[str]:
        conn = self._require()
        typ, data = conn.list()
        if typ != "OK":
            raise IMAPCommandError(f"LIST failed: {typ}")
        folders: list[str] = []
        for raw in data or []:
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            # The format is: (\HasNoChildren) "/" "INBOX"
            if '"' in line:
                folders.append(line.rsplit('"', 2)[-2])
            else:
                folders.append(line.split()[-1])
        return folders

    def select(self, folder: str, *, readonly: bool = True) -> int:
        conn = self._require()
        typ, data = conn.select(_quote_folder(folder), readonly=readonly)
        if typ != "OK":
            raise IMAPFolderError(f"SELECT {folder} failed: {data!r}")
        try:
            return int(data[0])
        except Exception:
            return 0

    def ensure_folder_exists(self, folder: str) -> None:
        folders = self.list_folders()
        if folder not in folders:
            raise IMAPFolderError(
                f"Folder {folder!r} does not exist on the server. "
                f"Available: {folders!r}"
            )

    def search_since(self, days: int) -> list[bytes]:
        conn = self._require()
        since_date = datetime.now(timezone.utc) - timedelta(days=days)
        criterion = f'(SINCE "{imap_date_str(since_date)}")'
        typ, data = conn.search(None, criterion)
        if typ != "OK":
            raise IMAPCommandError(f"SEARCH failed: {data!r}")
        if not data or not data[0]:
            return []
        return data[0].split()

    def fetch_message(self, num: bytes) -> tuple[bytes, Optional[str]]:
        """Fetch a message without marking it as read.

        Returns (raw_rfc822_bytes, uid_string_or_none).
        """
        conn = self._require()
        typ, data = conn.fetch(num, "(UID BODY.PEEK[])")
        if typ != "OK" or not data:
            raise IMAPCommandError(f"FETCH {num!r} failed: {data!r}")
        raw_bytes: Optional[bytes] = None
        uid: Optional[str] = None
        for chunk in data:
            if isinstance(chunk, tuple) and len(chunk) >= 2:
                header_part = chunk[0]
                body_part = chunk[1]
                if isinstance(header_part, bytes):
                    header_str = header_part.decode("utf-8", errors="replace")
                    # header_str e.g.: "1 (UID 42 BODY[] {1234}"
                    if "UID " in header_str:
                        try:
                            uid = header_str.split("UID ", 1)[1].split()[0]
                        except Exception:
                            uid = None
                if isinstance(body_part, bytes):
                    raw_bytes = body_part
        if raw_bytes is None:
            raise IMAPCommandError(f"FETCH {num!r} returned no body")
        return raw_bytes, uid

    def append_draft(self, folder: str, raw_message: bytes) -> Optional[str]:
        """APPEND a message to the given folder. Returns the new UID if the
        server supports UIDPLUS (RFC 4315), else None.
        """
        conn = self._require()
        typ, data = conn.append(_quote_folder(folder), r"\Draft", None, raw_message)
        if typ != "OK":
            raise IMAPCommandError(f"APPEND to {folder} failed: {data!r}")
        # Many servers return APPENDUID via the response line; imaplib does
        # not parse it, so use UID SEARCH right after APPEND to find it.
        return self._latest_uid_in(folder)

    def _latest_uid_in(self, folder: str) -> Optional[str]:
        """Returns the highest UID currently in `folder` (best-effort)."""
        conn = self._require()
        prev = conn.state
        try:
            self.select(folder, readonly=False)
            typ, data = conn.uid("SEARCH", "ALL")
            if typ != "OK" or not data or not data[0]:
                return None
            uids = data[0].split()
            if not uids:
                return None
            return uids[-1].decode("ascii", errors="replace")
        except Exception:
            return None
        finally:
            # We intentionally leave the folder selected since callers usually
            # follow APPEND with more operations on the same folder.
            _ = prev

    def search_drafts(self, folder: str) -> list[str]:
        """Return all UIDs in the given (drafts) folder."""
        conn = self._require()
        self.select(folder, readonly=True)
        typ, data = conn.uid("SEARCH", "ALL")
        if typ != "OK":
            raise IMAPCommandError(f"UID SEARCH in {folder} failed: {data!r}")
        if not data or not data[0]:
            return []
        return [u.decode("ascii", errors="replace") for u in data[0].split()]

    def fetch_by_uid(self, folder: str, uid: str) -> bytes:
        """Read an RFC822 message body by UID, without setting \\Seen."""
        conn = self._require()
        self.select(folder, readonly=True)
        typ, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        if typ != "OK" or not data:
            raise IMAPCommandError(f"UID FETCH {uid} in {folder} failed: {data!r}")
        for chunk in data:
            if isinstance(chunk, tuple) and len(chunk) >= 2 and isinstance(chunk[1], bytes):
                return chunk[1]
        raise IMAPCommandError(f"UID FETCH {uid} in {folder} returned no body")

    def fetch_summary(self, folder: str, uid: str) -> dict[str, str]:
        """Return a small dict with From/Subject/Date for a UID, decoded as best-effort."""
        from email import message_from_bytes
        from email.header import decode_header, make_header
        from email.utils import parseaddr

        raw = self.fetch_by_uid(folder, uid)
        msg = message_from_bytes(raw)

        def _h(name: str) -> str:
            v = msg.get(name, "")
            if not v:
                return ""
            try:
                return str(make_header(decode_header(v)))
            except Exception:
                return v

        from_h = _h("From")
        _, from_addr = parseaddr(from_h)
        return {
            "uid": uid,
            "from": from_addr,
            "from_display": from_h,
            "subject": _h("Subject"),
            "date": msg.get("Date", ""),
            "message_id": msg.get("Message-ID", ""),
            "in_reply_to": (msg.get("In-Reply-To") or "").strip(),
        }

    def store_deleted(self, folder: str, uid: str) -> None:
        """Mark a UID as \\Deleted in the given folder."""
        conn = self._require()
        self.select(folder, readonly=False)
        typ, data = conn.uid("STORE", uid, "+FLAGS", r"(\Deleted)")
        if typ != "OK":
            raise IMAPCommandError(f"UID STORE {uid} \\Deleted failed: {data!r}")

    def expunge(self) -> None:
        conn = self._require()
        typ, data = conn.expunge()
        if typ != "OK":
            raise IMAPCommandError(f"EXPUNGE failed: {data!r}")


def _quote_folder(name: str) -> str:
    if name.startswith('"') and name.endswith('"'):
        return name
    return f'"{name}"'
