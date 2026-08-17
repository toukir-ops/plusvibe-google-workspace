"""Fake transports so the whole pipeline is testable without network access."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

import pytest

from plusvibe_gw.config import Settings
from plusvibe_gw.http import HttpTransport
from plusvibe_gw.ratelimit import RateLimiter


@dataclass
class Call:
    method: str
    url: str
    params: dict | None
    json: Any


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200, headers: dict | None = None):
        self._payload = payload
        self.status_code = status
        self.headers = headers or {}
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Routes requests to handlers keyed by ``"METHOD /path"``."""

    def __init__(self, routes: dict[str, Any]):
        self.routes = routes
        self.calls: list[Call] = []
        self.headers: dict[str, str] = {}

    def request(self, method, url, params=None, json=None, timeout=None):
        # Match on the longest registered path suffix of the URL.
        key = next(
            (k for k in sorted(self.routes, key=len, reverse=True)
             if url.endswith(k.split(" ", 1)[1]) and k.split(" ", 1)[0] == method.upper()),
            None,
        )
        self.calls.append(Call(method.upper(), url, params, json))
        if key is None:
            raise AssertionError(f"unexpected call {method} {url} (known: {sorted(self.routes)})")
        handler = self.routes[key]
        result = handler(self.calls[-1]) if isinstance(handler, Callable) else handler
        return result if isinstance(result, FakeResponse) else FakeResponse(result)


def make_transport(routes: dict[str, Any], base_url: str = "https://api.test/api/v1", **kwargs) -> HttpTransport:
    return HttpTransport(
        base_url,
        session=FakeSession(routes),
        rate_limiter=RateLimiter(rate=1000),
        sleep=lambda _s: None,
        **kwargs,
    )


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        api_key="test-key",
        workspace_id="65099a0dd96fae8ab61120c0",
        provider_id="6a4a432f257de545d3947f3f",
        login_email="partner@example.com",
        login_password="hunter2",
        state_dir=str(tmp_path / "state"),
    )
