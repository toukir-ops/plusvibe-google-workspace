"""Discover the mailboxes to connect.

Two sources, both optional:

* the Google Workspace Admin SDK Directory API (a service account with
  domain-wide delegation, impersonating an admin), and
* a CSV file, for teams that would rather not hand out Directory access.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable, Iterator, Sequence

from .errors import DiscoveryError
from .models import Mailbox

DIRECTORY_SCOPES = ("https://www.googleapis.com/auth/admin.directory.user.readonly",)


def discover_from_directory(
    service_account_file: str,
    admin_subject: str,
    domain: str,
    *,
    query: str | None = None,
    include_suspended: bool = False,
    org_unit: str | None = None,
    service=None,
) -> list[Mailbox]:
    """List Workspace users via the Directory API.

    ``service`` is injectable so this is testable without Google credentials.
    """
    if service is None:
        service = _build_directory_service(service_account_file, admin_subject)

    mailboxes: list[Mailbox] = []
    page_token = None
    while True:
        request = service.users().list(
            domain=domain,
            maxResults=200,
            orderBy="email",
            pageToken=page_token,
            query=query,
            projection="basic",
        )
        response = request.execute()
        for user in response.get("users", []):
            if user.get("suspended") and not include_suspended:
                continue
            if user.get("archived"):
                continue
            unit = user.get("orgUnitPath", "")
            if org_unit and not unit.startswith(org_unit):
                continue
            name = user.get("name", {}) or {}
            mailboxes.append(
                Mailbox(
                    email=user.get("primaryEmail", ""),
                    first_name=name.get("givenName", "") or "",
                    last_name=name.get("familyName", "") or "",
                    suspended=bool(user.get("suspended")),
                    archived=bool(user.get("archived")),
                    org_unit=unit,
                )
            )
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return [m for m in mailboxes if m.email]


def _build_directory_service(service_account_file: str, admin_subject: str):
    if not service_account_file or not admin_subject:
        raise DiscoveryError(
            "Directory discovery needs GOOGLE_SERVICE_ACCOUNT_FILE and GOOGLE_ADMIN_SUBJECT "
            "(the admin the service account impersonates). Use --from-csv to skip it."
        )
    if not Path(service_account_file).is_file():
        raise DiscoveryError(f"service account file not found: {service_account_file}")
    try:
        from google.oauth2 import service_account  # type: ignore
        from googleapiclient.discovery import build  # type: ignore
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise DiscoveryError(
            "Directory discovery needs the optional Google extra: pip install 'plusvibe-gw[google]'"
        ) from exc

    credentials = service_account.Credentials.from_service_account_file(
        service_account_file, scopes=list(DIRECTORY_SCOPES), subject=admin_subject
    )
    return build("admin", "directory_v1", credentials=credentials, cache_discovery=False)


CSV_ALIASES = {
    "email": {"email", "email_address", "primary_email", "primaryemail", "mailbox", "username"},
    "first_name": {"first_name", "firstname", "given_name", "givenname", "first"},
    "last_name": {"last_name", "lastname", "family_name", "familyname", "last", "surname"},
    "password": {"password", "pass", "mailbox_password"},
    "totp_secret": {"totp_secret", "totp", "mfa_secret", "otp_secret"},
}


def discover_from_csv(path: str | Path) -> list[Mailbox]:
    """Read mailboxes from a CSV. Only an email column is mandatory."""
    p = Path(path)
    if not p.is_file():
        raise DiscoveryError(f"CSV not found: {p}")
    mailboxes: list[Mailbox] = []
    with p.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise DiscoveryError(f"CSV has no header row: {p}")
        mapping = _map_columns(reader.fieldnames)
        if "email" not in mapping:
            raise DiscoveryError(f"CSV needs an email column; found {reader.fieldnames}")
        for row_number, row in enumerate(reader, start=2):
            email = (row.get(mapping["email"]) or "").strip()
            if not email:
                continue
            if "@" not in email:
                raise DiscoveryError(f"{p}:{row_number}: {email!r} is not an email address")
            mailboxes.append(
                Mailbox(
                    email=email,
                    first_name=(row.get(mapping.get("first_name", "")) or "").strip(),
                    last_name=(row.get(mapping.get("last_name", "")) or "").strip(),
                    password=(row.get(mapping.get("password", "")) or "").strip(),
                    totp_secret=(row.get(mapping.get("totp_secret", "")) or "").strip(),
                )
            )
    return mailboxes


def _map_columns(fieldnames: Sequence[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for column in fieldnames:
        key = (column or "").strip().lower().replace(" ", "_")
        for canonical, aliases in CSV_ALIASES.items():
            if key in aliases and canonical not in mapping:
                mapping[canonical] = column
    return mapping


def dedupe(mailboxes: Iterable[Mailbox]) -> Iterator[Mailbox]:
    seen: set[str] = set()
    for mailbox in mailboxes:
        if mailbox.email in seen:
            continue
        seen.add(mailbox.email)
        yield mailbox
