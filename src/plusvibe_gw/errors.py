"""Exception hierarchy for the PlusVibe / Google Workspace automation."""

from __future__ import annotations


class PlusVibeError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(PlusVibeError):
    """Missing or contradictory configuration."""


class ApiError(PlusVibeError):
    """A PlusVibe API call failed.

    PlusVibe answers with HTTP 200 for several logical failures (bad login,
    disabled provider, ...), signalling them through a ``code`` field in the
    body, so this carries both the transport status and the payload.
    """

    def __init__(self, message: str, *, status: int | None = None, payload=None, url: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.payload = payload
        self.url = url

    def __str__(self) -> str:
        bits = [self.message]
        if self.status is not None:
            bits.append(f"status={self.status}")
        if self.url:
            bits.append(f"url={self.url}")
        return " ".join(bits)


class AuthError(ApiError):
    """API key / PlusVibe login rejected."""


class RateLimitError(ApiError):
    """Rate limit hit and retries exhausted."""


class CapacityError(PlusVibeError):
    """The workspace subscription cannot hold any more email accounts."""


class DuplicateAccountError(PlusVibeError):
    """The mailbox is already connected somewhere else in PlusVibe."""


class OAuthFlowError(PlusVibeError):
    """The Google consent flow could not be completed."""


class DiscoveryError(PlusVibeError):
    """Google Workspace mailbox discovery failed."""
