"""SMTP/IMAP fallback for mailboxes that cannot go through OAuth.

PlusVibe's ``/account/bulk-add-regular-accounts`` endpoint is the only
fully server-to-server way to attach a mailbox — no browser anywhere. Its docs
describe it as being for *non-Google / non-Microsoft* accounts, so for Google
Workspace it is a fallback, not the happy path, and PlusVibe may reject the
addresses. Use it when:

* the mailbox has an app password (Google Workspace with 2SV enabled), or
* the domain sends through Google's SMTP relay rather than user OAuth.

Results are asynchronous: the API only acknowledges the request and mails the
per-account outcome to the PlusVibe account owner, so the caller must poll.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .config import AccountDefaults
from .models import Mailbox

# Google Workspace endpoints for per-user mailbox access with an app password.
GMAIL_IMAP = ("imap.gmail.com", 993)
GMAIL_SMTP = ("smtp.gmail.com", 465)
# Domain-wide relay: authenticates as the domain, not the individual mailbox.
GOOGLE_RELAY_SMTP = ("smtp-relay.gmail.com", 587)


def build_account_payload(
    mailbox: Mailbox,
    defaults: AccountDefaults,
    *,
    imap_host: str = GMAIL_IMAP[0],
    imap_port: int = GMAIL_IMAP[1],
    smtp_host: str = GMAIL_SMTP[0],
    smtp_port: int = GMAIL_SMTP[1],
) -> dict[str, Any]:
    """Turn a mailbox + app password into the bulk-add payload."""
    if not mailbox.password:
        raise ValueError(f"{mailbox.email} has no app password — SMTP import needs one per mailbox")
    payload: dict[str, Any] = {
        "first_name": mailbox.first_name,
        "last_name": mailbox.last_name,
        "email": mailbox.email,
        "username": mailbox.email,
        "password": mailbox.password,
        "imap_host": imap_host,
        "imap_port": imap_port,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_username": mailbox.email,
        "smtp_password": mailbox.password,
    }
    payload.update(defaults.as_smtp_settings())
    return payload


def chunked(items: Sequence[Any], size: int = 50) -> Iterable[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]
