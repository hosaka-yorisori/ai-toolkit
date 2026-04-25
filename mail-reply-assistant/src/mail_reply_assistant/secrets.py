"""IMAP password storage via OS secret store (keyring)."""
from __future__ import annotations

import keyring

SERVICE_NAME = "mail-reply-assistant"


class SecretError(Exception):
    pass


def store_password(email: str, password: str) -> None:
    keyring.set_password(SERVICE_NAME, email, password)


def get_password(email: str) -> str:
    pw = keyring.get_password(SERVICE_NAME, email)
    if not pw:
        raise SecretError(
            f"No password stored for {email}. Run `mail-reply-assistant configure` to set it."
        )
    return pw


def delete_password(email: str) -> None:
    try:
        keyring.delete_password(SERVICE_NAME, email)
    except keyring.errors.PasswordDeleteError:
        pass
