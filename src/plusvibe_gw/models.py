"""Value objects shared across the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Any


@dataclass
class Mailbox:
    """One Google Workspace mailbox we intend to connect to PlusVibe."""

    email: str
    first_name: str = ""
    last_name: str = ""
    suspended: bool = False
    archived: bool = False
    org_unit: str = ""
    is_alias: bool = False
    password: str = ""  # only used by the assisted/automated browser modes
    totp_secret: str = ""

    def __post_init__(self) -> None:
        self.email = self.email.strip().lower()
        if not self.first_name and not self.last_name:
            local = self.email.split("@", 1)[0]
            parts = [p for p in local.replace(".", " ").replace("_", " ").split() if p]
            self.first_name = parts[0].capitalize() if parts else local
            self.last_name = parts[-1].capitalize() if len(parts) > 1 else ""

    @property
    def domain(self) -> str:
        return self.email.split("@", 1)[-1]

    def redacted(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("password", None)
        data.pop("totp_secret", None)
        return data


@dataclass
class ConnectResult:
    """Outcome of trying to connect one mailbox."""

    email: str
    status: str  # connected | pending_consent | skipped | failed
    detail: str = ""
    account_id: str = ""
    consent_url: str = ""
    client_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in ("connected", "skipped")

    def redacted(self) -> dict[str, Any]:
        return asdict(self)
