"""Logging setup — never logs full mail bodies, passwords, or tokens."""
from __future__ import annotations

import logging
import re
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

LOGGER_NAME = "mail_reply_assistant"

_PASSWORD_PATTERN = re.compile(r"(?i)(password|pw|secret|token|api[_-]?key)[\"':= ]+\S+")


class _RedactFilter(logging.Filter):
    """Defensive: redact obvious password-like substrings from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _PASSWORD_PATTERN.sub(r"\1=***REDACTED***", record.msg)
        if record.args:
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            record.msg = _PASSWORD_PATTERN.sub(r"\1=***REDACTED***", rendered)
            record.args = ()
        return True


def setup_logging(log_file: Path, level: str = "INFO", retain_days: int = 30) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level.upper())
    logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    # If we already have handlers, only re-attach when the file path changed
    # (e.g. the long-lived MCP server is now serving a different account).
    target = str(log_file)
    existing_files = [
        getattr(h, "baseFilename", None) for h in logger.handlers
        if isinstance(h, TimedRotatingFileHandler)
    ]
    if existing_files and target in existing_files:
        return logger

    # Tear down any existing handlers so we don't write to two log files at once.
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    file_handler = TimedRotatingFileHandler(
        log_file,
        when="midnight",
        backupCount=retain_days,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(_RedactFilter())
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(_RedactFilter())
    logger.addHandler(stream_handler)

    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def domain_of(email_addr: str) -> str:
    if "@" not in email_addr:
        return ""
    return email_addr.split("@", 1)[1].lower()


def short_hash(message_id: str, length: int = 12) -> str:
    import hashlib

    return hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:length]
