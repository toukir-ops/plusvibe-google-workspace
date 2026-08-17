"""The connect pipeline: preflight → plan → connect → verify → configure."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from .client import PlusVibeClient
from .config import Settings
from .consent import ManualConsent, ConsentStrategy
from .errors import ApiError, CapacityError, ConfigError, OAuthFlowError
from .models import ConnectResult, Mailbox
from .partner import PartnerClient
from .state import RunState

log = logging.getLogger("plusvibe_gw.orchestrator")

STATUS_CONNECTED = "connected"
STATUS_PENDING = "pending_consent"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"

# PlusVibe reports an account as live under a few different spellings.
LIVE_STATUSES = {"active", "connected", "success", "enabled", "ok", "1", "true"}


@dataclass
class Preflight:
    """What we learned before touching a single mailbox."""

    workspace_id: str
    workspace_name: str = ""
    connected_now: int = 0
    max_allowed: int = -1
    already_connected: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def unlimited(self) -> bool:
        return self.max_allowed is None or self.max_allowed < 0

    def remaining_slots(self) -> int | None:
        return None if self.unlimited else max(0, self.max_allowed - self.connected_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "workspace_name": self.workspace_name,
            "connected_now": self.connected_now,
            "max_allowed": self.max_allowed,
            "remaining_slots": self.remaining_slots(),
            "already_connected": self.already_connected,
            "warnings": self.warnings,
        }


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        *,
        client: PlusVibeClient | None = None,
        partner: PartnerClient | None = None,
        consent: ConsentStrategy | None = None,
        state: RunState | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        settings.require("api_key", "workspace_id")
        self.settings = settings
        self.client = client or PlusVibeClient(settings.api_key, base_url=settings.base_url)
        self.partner = partner
        if self.partner is None and settings.has_partner_credentials():
            self.partner = PartnerClient(
                api_key=settings.api_key,
                provider_id=settings.provider_id,
                login_email=settings.login_email,
                login_password=settings.login_password,
                base_url=settings.partner_base_url,
            )
        self.consent = consent or ManualConsent()
        self.state = state or RunState(f"{settings.state_dir}/{settings.workspace_id}.json")
        self._sleep = sleep

    # -- 1. preflight -----------------------------------------------------
    def preflight(self) -> Preflight:
        """Validate credentials and read the workspace's current capacity."""
        workspace_id = self.settings.workspace_id
        result = Preflight(workspace_id=workspace_id)

        workspaces = self.client.list_workspaces()
        match = next((w for w in workspaces if str(w.get("id") or w.get("_id")) == workspace_id), None)
        if match is None:
            known = ", ".join(str(w.get("id") or w.get("_id")) for w in workspaces) or "none"
            raise ConfigError(f"API key has no access to workspace {workspace_id} (it can see: {known})")
        result.workspace_name = str(match.get("name", ""))

        existing = list(self.client.iter_email_accounts(workspace_id))
        result.already_connected = sorted(str(a.get("email", "")).lower() for a in existing if a.get("email"))
        result.connected_now = len(existing)

        if self.partner is not None:
            try:
                capacity = self.partner.check_email_account(workspace_id)
                result.connected_now = int(capacity.get("current", result.connected_now))
                result.max_allowed = int(capacity.get("max_allowed", -1))
            except ApiError as exc:
                result.warnings.append(f"capacity check unavailable: {exc}")
        else:
            result.warnings.append(
                "no partner credentials configured — subscription capacity is unknown and "
                "consent URLs cannot be minted (connect will run in manual mode)"
            )
        return result

    # -- 2. plan ----------------------------------------------------------
    def plan(self, mailboxes: Iterable[Mailbox], preflight: Preflight | None = None) -> tuple[list[Mailbox], list[ConnectResult]]:
        """Split the candidates into work to do and already-settled results."""
        pre = preflight or self.preflight()
        connected = set(pre.already_connected)
        todo: list[Mailbox] = []
        settled: list[ConnectResult] = []

        for mailbox in mailboxes:
            if mailbox.email in connected:
                settled.append(ConnectResult(mailbox.email, STATUS_SKIPPED, "already connected to this workspace"))
                # Skipped *this run*, but the mailbox is connected — recording it
                # as skipped would lose that fact for the next run.
                self.state.record(mailbox.email, status=STATUS_CONNECTED, detail="already connected to this workspace")
                continue
            if self.state.status(mailbox.email) == STATUS_CONNECTED:
                settled.append(ConnectResult(mailbox.email, STATUS_SKIPPED, "connected in an earlier run"))
                continue
            if mailbox.suspended:
                settled.append(ConnectResult(mailbox.email, STATUS_SKIPPED, "mailbox is suspended in Google Workspace"))
                continue
            todo.append(mailbox)

        remaining = pre.remaining_slots()
        if remaining is not None and len(todo) > remaining:
            overflow = todo[remaining:]
            todo = todo[:remaining]
            if not todo:
                raise CapacityError(
                    f"workspace {pre.workspace_id} is at its plan limit "
                    f"({pre.connected_now}/{pre.max_allowed} email accounts) — upgrade before connecting more"
                )
            for mailbox in overflow:
                settled.append(
                    ConnectResult(
                        mailbox.email,
                        STATUS_SKIPPED,
                        f"plan limit reached ({pre.max_allowed} accounts) — not attempted",
                    )
                )
        return todo, settled

    # -- 3. connect -------------------------------------------------------
    def connect(self, mailboxes: Sequence[Mailbox], *, verify_timeout: float = 90.0, poll_interval: float = 5.0) -> list[ConnectResult]:
        """Mint a consent URL per mailbox, run the chosen consent strategy, verify."""
        results: list[ConnectResult] = []
        for mailbox in mailboxes:
            results.append(self.connect_one(mailbox, verify_timeout=verify_timeout, poll_interval=poll_interval))
        return results

    def connect_one(self, mailbox: Mailbox, *, verify_timeout: float = 90.0, poll_interval: float = 5.0) -> ConnectResult:
        workspace_id = self.settings.workspace_id

        if self.partner is None:
            result = ConnectResult(
                mailbox.email,
                STATUS_PENDING,
                "no partner credentials — add this mailbox from Settings → Email Accounts → "
                "Connect Google in the PlusVibe app",
            )
            self.state.record(mailbox.email, status=result.status, detail=result.detail)
            return result

        # Duplicate guard: PlusVibe refuses a mailbox already living in another
        # workspace, and finding that out here costs one cheap call.
        try:
            capacity = self.partner.check_email_account(workspace_id, email=mailbox.email)
            if capacity.get("existed_in_other_ws"):
                result = ConnectResult(
                    mailbox.email, STATUS_SKIPPED, "already connected in another PlusVibe workspace", extra=capacity
                )
                self.state.record(mailbox.email, status=result.status, detail=result.detail)
                return result
        except ApiError as exc:
            log.warning("duplicate check failed for %s: %s", mailbox.email, exc)

        try:
            oauth = self.partner.google_oauth_url(
                workspace_id, settings=self.settings.defaults.as_partner_settings()
            )
        except ApiError as exc:
            result = ConnectResult(mailbox.email, STATUS_FAILED, f"could not mint consent URL: {exc}")
            self.state.record(mailbox.email, status=result.status, detail=result.detail)
            return result

        consent_url = str(oauth.get("redirect_url", ""))
        client_id = str(oauth.get("client_id", ""))
        result = ConnectResult(
            mailbox.email, STATUS_PENDING, "consent URL issued", consent_url=consent_url, client_id=client_id
        )

        try:
            completed = self.consent.complete(mailbox, consent_url)
        except OAuthFlowError as exc:
            result.status = STATUS_PENDING
            result.detail = f"consent not completed automatically: {exc}"
            self.state.record(mailbox.email, status=result.status, detail=result.detail, consent_url=consent_url)
            return result

        if completed:
            account = self.wait_for_account(mailbox.email, timeout=verify_timeout, interval=poll_interval)
            if account is not None:
                result.status = STATUS_CONNECTED
                result.account_id = str(account.get("id") or account.get("_id") or "")
                result.detail = f"connected (status={account.get('status', 'unknown')})"
            else:
                result.detail = "consent completed but the account has not appeared in the workspace yet"

        self.state.record(
            mailbox.email,
            status=result.status,
            detail=result.detail,
            account_id=result.account_id,
            consent_url=consent_url,
            client_id=client_id,
        )
        return result

    def wait_for_account(self, email: str, *, timeout: float = 90.0, interval: float = 5.0) -> dict | None:
        """Poll /account/list until the mailbox shows up (PlusVibe writes it asynchronously)."""
        deadline = time.monotonic() + timeout
        while True:
            account = self.client.find_account(self.settings.workspace_id, email)
            if account is not None:
                return account
            if time.monotonic() >= deadline:
                return None
            self._sleep(interval)

    # -- 4. configure -----------------------------------------------------
    def configure(self, emails: Sequence[str], *, tag: str | None = None) -> dict[str, Any]:
        """Apply the sending defaults (and an optional tag) to connected mailboxes."""
        workspace_id = self.settings.workspace_id
        defaults = self.settings.defaults
        accounts = [a for a in self.client.iter_email_accounts(workspace_id)
                    if str(a.get("email", "")).lower() in {e.lower() for e in emails}]
        ids = [str(a.get("id") or a.get("_id")) for a in accounts if (a.get("id") or a.get("_id"))]
        summary: dict[str, Any] = {"matched": len(ids), "requested": len(emails)}
        if not ids:
            return summary

        summary["bulk_update"] = self.client.bulk_update_accounts(
            workspace_id,
            ids,
            daily_limit=defaults.daily_limit,
            interval_limit_in_min=defaults.min_interval,
        )
        if tag:
            tag_record = self.client.ensure_tag(workspace_id, tag)
            tag_id = str(tag_record.get("id") or tag_record.get("_id") or "")
            if tag_id:
                summary["tagged"] = self.client.bulk_assign_tags(workspace_id, ids, [tag_id])
        if defaults.enable_warmup:
            warmed, failures = [], {}
            for account in accounts:
                email = str(account.get("email", ""))
                try:
                    self.client.enable_warmup(workspace_id, email)
                    warmed.append(email)
                except ApiError as exc:
                    failures[email] = str(exc)
            summary["warmup_enabled"] = warmed
            if failures:
                summary["warmup_failed"] = failures
        return summary

    # -- 5. verify --------------------------------------------------------
    def verify(self, emails: Sequence[str]) -> list[dict[str, Any]]:
        """Report the live status of each mailbox in the workspace."""
        workspace_id = self.settings.workspace_id
        by_email = {str(a.get("email", "")).lower(): a for a in self.client.iter_email_accounts(workspace_id)}
        rows: list[dict[str, Any]] = []
        for email in emails:
            account = by_email.get(email.lower())
            if account is None:
                rows.append({"email": email, "present": False, "status": "not_connected", "healthy": False})
                continue
            status = str(account.get("status", ""))
            rows.append(
                {
                    "email": email,
                    "present": True,
                    "status": status,
                    "warmup_status": str(account.get("warmup_status", "")),
                    "provider": str(account.get("provider", "")),
                    "account_id": str(account.get("id") or account.get("_id") or ""),
                    "healthy": status.strip().lower() in LIVE_STATUSES,
                }
            )
        return rows

    def check_dns(self, emails: Sequence[str]) -> Any:
        """SPF / DKIM / DMARC check for the sending domains (one call per 50)."""
        out = []
        emails = list(emails)
        for start in range(0, len(emails), 50):
            out.append(self.client.check_vitals(self.settings.workspace_id, emails[start : start + 50]))
        return out
