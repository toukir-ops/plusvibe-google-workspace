"""Shared HTTP transport: retries, rate limiting, and PlusVibe error decoding."""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Mapping

import requests

from .errors import ApiError, AuthError, RateLimitError
from .ratelimit import RateLimiter

log = logging.getLogger("plusvibe_gw.http")

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Secrets that must never reach a log line or a report file.
REDACTED_KEYS = frozenset(
    {"api_key", "x-api-key", "pipl_password", "password", "smtp_password", "access_token", "refresh_token"}
)


def redact(value: Any) -> Any:
    """Recursively blank out credential-bearing keys so payloads are loggable."""
    if isinstance(value, Mapping):
        return {k: ("***" if k.lower() in REDACTED_KEYS else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


class HttpTransport:
    """Thin wrapper over ``requests.Session`` with the behaviour every
    PlusVibe call needs: 5 rps pacing, bounded retries with jittered
    exponential backoff, and a single place that turns a response into either
    a decoded body or a typed exception.
    """

    def __init__(
        self,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
        max_retries: int = 4,
        rate_limiter: RateLimiter | None = None,
        session: requests.Session | None = None,
        sleep=time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.rate_limiter = rate_limiter or RateLimiter()
        self.session = session or requests.Session()
        self._sleep = sleep
        if headers:
            self.session.headers.update(headers)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        cost: float = 1.0,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        attempt = 0
        while True:
            self.rate_limiter.acquire(cost)
            try:
                response = self.session.request(
                    method.upper(), url, params=params, json=json, timeout=self.timeout
                )
            except requests.RequestException as exc:
                if attempt >= self.max_retries:
                    raise ApiError(f"network error calling {url}: {exc}", url=url) from exc
                self._backoff(attempt, reason=str(exc))
                attempt += 1
                continue

            if response.status_code in RETRY_STATUSES and attempt < self.max_retries:
                self._backoff(attempt, reason=f"HTTP {response.status_code}", response=response)
                attempt += 1
                continue

            return self._decode(response, url)

    def _backoff(self, attempt: int, *, reason: str, response: requests.Response | None = None) -> None:
        delay = min(16.0, 2.0**attempt) + random.uniform(0, 0.4)
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    pass
        log.warning("retrying in %.1fs after %s", delay, reason)
        self._sleep(delay)

    def _decode(self, response: requests.Response, url: str) -> Any:
        try:
            payload = response.json()
        except ValueError:
            payload = response.text

        if response.status_code == 401 or response.status_code == 403:
            raise AuthError("PlusVibe rejected the credentials", status=response.status_code, payload=payload, url=url)
        if response.status_code == 429:
            raise RateLimitError("rate limited by PlusVibe", status=response.status_code, payload=payload, url=url)
        if response.status_code >= 400:
            raise ApiError(_error_message(payload) or "request failed", status=response.status_code, payload=payload, url=url)

        # PlusVibe returns HTTP 200 with code: 0 for logical failures such as a
        # bad PlusVibe login or a disabled provider ID.
        if isinstance(payload, Mapping) and payload.get("code") == 0:
            message = _error_message(payload) or "request rejected"
            error_cls = AuthError if _looks_like_auth_failure(message) else ApiError
            raise error_cls(message, status=response.status_code, payload=payload, url=url)

        return payload


def _error_message(payload: Any) -> str | None:
    if isinstance(payload, Mapping):
        for key in ("message", "error", "detail", "msg"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
    if isinstance(payload, str) and payload:
        return payload[:300]
    return None


def _looks_like_auth_failure(message: str) -> bool:
    lowered = message.lower()
    return any(token in lowered for token in ("user not found", "password", "unauthorized", "invalid api", "api_key"))
