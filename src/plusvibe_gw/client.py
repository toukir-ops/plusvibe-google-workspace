"""Client for the PlusVibe user API (``x-api-key`` authenticated).

Base URL: https://api.plusvibe.ai/api/v1
Auth:     x-api-key: <key>
Every endpoint takes workspace_id.
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator, Mapping, Sequence

from .errors import ApiError
from .http import HttpTransport

DEFAULT_BASE_URL = "https://api.plusvibe.ai/api/v1"

# Endpoints that scan a lot of rows; PlusVibe weights them more heavily than a
# plain read, so we spend extra tokens from the local bucket for them.
HEAVY_ENDPOINTS = {"/account/list", "/account/test/vitals", "/account/bulk-update"}


class PlusVibeClient:
    def __init__(self, api_key: str, *, base_url: str = DEFAULT_BASE_URL, transport: HttpTransport | None = None, **kwargs):
        if not api_key:
            raise ValueError("api_key is required")
        self.transport = transport or HttpTransport(base_url, headers={"x-api-key": api_key}, **kwargs)

    # -- plumbing ---------------------------------------------------------
    def _call(self, method: str, path: str, **kwargs) -> Any:
        cost = 2.0 if path in HEAVY_ENDPOINTS else 1.0
        return self.transport.request(method, path, cost=cost, **kwargs)

    # -- workspaces -------------------------------------------------------
    def list_workspaces(self) -> list[dict]:
        """GET /authenticate — validates the API key and lists workspaces."""
        payload = self._call("GET", "/authenticate")
        if isinstance(payload, list):
            return payload
        if isinstance(payload, Mapping):
            for key in ("workspaces", "data", "result"):
                value = payload.get(key)
                if isinstance(value, list):
                    return value
        raise ApiError(f"unexpected /authenticate response: {type(payload).__name__}", payload=payload)

    # -- email accounts ---------------------------------------------------
    def list_email_accounts(
        self,
        workspace_id: str,
        *,
        email: str | None = None,
        tags: str | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        params: dict[str, Any] = {"workspace_id": workspace_id, "skip": skip, "limit": limit}
        if email:
            params["email"] = email
        if tags:
            params["tags"] = tags
        payload = self._call("GET", "/account/list", params=params)
        if isinstance(payload, Mapping):
            accounts = payload.get("accounts")
            if isinstance(accounts, list):
                return accounts
        if isinstance(payload, list):
            return payload
        return []

    def iter_email_accounts(self, workspace_id: str, *, page_size: int = 100, **kwargs) -> Iterator[dict]:
        """Page through every email account in the workspace."""
        skip = 0
        while True:
            page = self.list_email_accounts(workspace_id, skip=skip, limit=page_size, **kwargs)
            if not page:
                return
            yield from page
            if len(page) < page_size:
                return
            skip += page_size

    def get_account_status(self, workspace_id: str, email: str) -> dict:
        payload = self._call("GET", "/account/status", params={"workspace_id": workspace_id, "email": email})
        return payload if isinstance(payload, dict) else {"raw": payload}

    def find_account(self, workspace_id: str, email: str) -> dict | None:
        """Return the account record for ``email``, or None when not connected."""
        for account in self.list_email_accounts(workspace_id, email=email, limit=10):
            if str(account.get("email", "")).lower() == email.lower():
                return account
        return None

    def check_vitals(self, workspace_id: str, emails: Sequence[str]) -> Any:
        """POST /account/test/vitals — SPF / DKIM / DMARC for the domains behind these addresses."""
        return self._call(
            "POST", "/account/test/vitals", json={"workspace_id": workspace_id, "accounts": list(emails)}
        )

    def bulk_update_accounts(self, workspace_id: str, ids: Sequence[str], **fields) -> Any:
        """POST /account/bulk-update — only the fields you pass are changed."""
        if not ids:
            raise ValueError("at least one account id is required")
        body = {"workspace_id": workspace_id, "ids": list(ids)}
        body.update({k: v for k, v in fields.items() if v is not None})
        return self._call("POST", "/account/bulk-update", json=body)

    def enable_warmup(self, workspace_id: str, email: str) -> Any:
        return self._call("POST", "/account/warmup/enable", json={"workspace_id": workspace_id, "email": email})

    def pause_warmup(self, workspace_id: str, email: str) -> Any:
        return self._call("POST", "/account/warmup/pause", json={"workspace_id": workspace_id, "email": email})

    def bulk_assign_tags(self, workspace_id: str, ids: Sequence[str], tag_ids: Sequence[str], action: str = "assign") -> Any:
        if action not in ("assign", "remove"):
            raise ValueError("action must be 'assign' or 'remove'")
        return self._call(
            "POST",
            "/account/bulk-assign-tags",
            json={"workspace_id": workspace_id, "ids": list(ids), "tag_ids": list(tag_ids), "action": action},
        )

    def bulk_reconnect(self, workspace_id: str, ids: Sequence[str]) -> Any:
        return self._call("POST", "/account/bulk-reconnect", json={"workspace_id": workspace_id, "ids": list(ids)})

    def bulk_add_smtp_accounts(self, workspace_id: str, accounts: Iterable[Mapping[str, Any]]) -> Any:
        """POST /account/bulk-add-regular-accounts.

        A 200 here only means the request was *accepted*: PlusVibe mails the
        per-account results to the account owner. Callers should poll
        :meth:`find_account` to learn what actually landed.
        """
        return self._call(
            "POST",
            "/account/bulk-add-regular-accounts",
            json={"workspace_id": workspace_id, "accounts": [dict(a) for a in accounts]},
        )

    def delete_account(self, workspace_id: str, email: str) -> Any:
        return self._call("DELETE", "/account/delete", json={"workspace_id": workspace_id, "email": email})

    # -- tags -------------------------------------------------------------
    def list_tags(self, workspace_id: str) -> list[dict]:
        payload = self._call("GET", "/tags/list", params={"workspace_id": workspace_id})
        if isinstance(payload, Mapping):
            for key in ("tags", "data", "result"):
                value = payload.get(key)
                if isinstance(value, list):
                    return value
        return payload if isinstance(payload, list) else []

    def create_tag(self, workspace_id: str, name: str, *, color: str | None = None, description: str | None = None) -> dict:
        body: dict[str, Any] = {"workspace_id": workspace_id, "name": name}
        if color:
            body["color"] = color
        if description:
            body["description"] = description
        payload = self._call("POST", "/tags/create", json=body)
        return payload if isinstance(payload, dict) else {"raw": payload}

    def ensure_tag(self, workspace_id: str, name: str, **kwargs) -> dict:
        """Return the tag named ``name``, creating it only if absent."""
        for tag in self.list_tags(workspace_id):
            if str(tag.get("name", "")).lower() == name.lower():
                return tag
        return self.create_tag(workspace_id, name, **kwargs)
