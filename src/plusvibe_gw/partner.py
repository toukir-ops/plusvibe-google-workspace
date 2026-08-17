"""Client for the PlusVibe Email-Infra-Provider partner API.

Base URL: https://api.plusvibe.ai/v1   (note: *not* the /api/v1 user base)

These endpoints are the only documented way to mint a Google OAuth consent URL
for adding a mailbox to a workspace programmatically. They require:

* ``provider_id`` — issued by PlusVibe to partners (support@plusvibe.ai);
* the PlusVibe **login** email + password of an account with access to the
  workspace (this is a different credential from the ``x-api-key``);
* your own browser automation to walk the returned Google consent URL —
  PlusVibe states this explicitly in the endpoint docs.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from .errors import ApiError, ConfigError
from .http import HttpTransport

DEFAULT_PARTNER_BASE_URL = "https://api.plusvibe.ai/v1"
OBJECT_ID_RE = re.compile(r"^[a-f0-9]{24}$")
FLOW_APP_USER = "app_user"


class PartnerClient:
    def __init__(
        self,
        *,
        api_key: str,
        provider_id: str,
        login_email: str,
        login_password: str,
        base_url: str = DEFAULT_PARTNER_BASE_URL,
        flow: str = FLOW_APP_USER,
        transport: HttpTransport | None = None,
        **kwargs,
    ):
        if not provider_id:
            raise ConfigError(
                "provider_id is required for the partner API. PlusVibe issues it to "
                "email-infrastructure-provider partners — email support@plusvibe.ai. "
                "Without one, run the connect flow with --mode manual."
            )
        if not OBJECT_ID_RE.match(provider_id):
            raise ConfigError(f"provider_id must be a 24-character hex id, got {provider_id!r}")
        if not (login_email and login_password):
            raise ConfigError("PlusVibe login email and password are required for the partner API")

        self.provider_id = provider_id
        self.login_email = login_email
        self.login_password = login_password
        self.flow = flow
        self.transport = transport or HttpTransport(base_url, headers={"x-api-key": api_key}, **kwargs)

    def _credentials(self) -> dict[str, str]:
        return {
            "flow": self.flow,
            "pipl_username": self.login_email,
            "pipl_password": self.login_password,
            "provider_id": self.provider_id,
        }

    # -- endpoints --------------------------------------------------------
    def list_workspaces(self) -> list[dict]:
        """POST /webhook/partner-list-workspace"""
        payload = self.transport.request("POST", "/webhook/partner-list-workspace", json=self._credentials())
        return _unwrap_list(payload, ("workspaces", "data", "result"))

    def check_email_account(self, workspace_id: str, email: str | None = None) -> dict:
        """GET /webhook/partner-check-email-account.

        Returns ``existed_in_other_ws`` (already connected elsewhere in
        PlusVibe), ``current`` (accounts connected now) and ``max_allowed``
        (subscription cap; ``-1`` means unlimited).
        """
        params = dict(self._credentials(), workspace_id=workspace_id)
        params.pop("flow", None)
        if email:
            params["email"] = email
        payload = self.transport.request("GET", "/webhook/partner-check-email-account", params=params)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping):
            raise ApiError("unexpected partner-check-email-account response", payload=payload)
        return dict(data)

    def google_oauth_url(self, workspace_id: str, *, settings: Mapping[str, Any] | None = None) -> dict:
        """POST /webhook/partner-google-oauth-url.

        Returns ``{"redirect_url": ..., "client_id": ...}``. The redirect URL is
        a normal Google consent URL: opening it, signing in as the mailbox and
        granting consent is what actually attaches the account to PlusVibe.

        ``settings`` carries the per-account sending defaults that PlusVibe
        applies to the mailbox once it connects (``daily_limit``,
        ``min_interval``, warmup and ramp-up flags).
        """
        body = dict(self._credentials(), workspace_id=workspace_id)
        if settings:
            body.update({k: v for k, v in settings.items() if v is not None})
        payload = self.transport.request("POST", "/webhook/partner-google-oauth-url", json=body)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping) or not data.get("redirect_url"):
            raise ApiError("partner-google-oauth-url returned no redirect_url", payload=payload)
        return dict(data)

    def microsoft_oauth_url(self, workspace_id: str, *, settings: Mapping[str, Any] | None = None) -> dict:
        """POST /webhook/partner-microsoft-oauth-url — same shape as Google."""
        body = dict(self._credentials(), workspace_id=workspace_id)
        if settings:
            body.update({k: v for k, v in settings.items() if v is not None})
        payload = self.transport.request("POST", "/webhook/partner-microsoft-oauth-url", json=body)
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, Mapping) or not data.get("redirect_url"):
            raise ApiError("partner-microsoft-oauth-url returned no redirect_url", payload=payload)
        return dict(data)

    def list_email_accounts(self, workspace_id: str) -> list[dict]:
        """POST /webhook/partner-list-email-accounts"""
        body = dict(self._credentials(), workspace_id=workspace_id)
        payload = self.transport.request("POST", "/webhook/partner-list-email-accounts", json=body)
        return _unwrap_list(payload, ("accounts", "data", "result"))

    def upload_regular_accounts(
        self, workspace_id: str, accounts: Iterable[Mapping[str, Any]], *, notify_email: str | None = None
    ) -> Any:
        """POST /webhook/partner-upload-regular-accounts (SMTP/IMAP, partner auth)."""
        body = dict(self._credentials(), workspace_id=workspace_id, accounts=[dict(a) for a in accounts])
        if notify_email:
            body["notification_email"] = notify_email
        return self.transport.request("POST", "/webhook/partner-upload-regular-accounts", json=body)


def _unwrap_list(payload: Any, keys: tuple[str, ...]) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, Mapping):
                for inner in keys:
                    nested = value.get(inner)
                    if isinstance(nested, list):
                        return nested
    return []
