"""Connect Google Workspace mailboxes to PlusVibe.ai over the API."""

from .client import PlusVibeClient
from .config import AccountDefaults, Settings
from .errors import ApiError, AuthError, CapacityError, ConfigError, OAuthFlowError, PlusVibeError
from .models import ConnectResult, Mailbox
from .orchestrator import Orchestrator, Preflight
from .partner import PartnerClient

__version__ = "0.1.0"
__all__ = [
    "AccountDefaults",
    "ApiError",
    "AuthError",
    "CapacityError",
    "ConfigError",
    "ConnectResult",
    "Mailbox",
    "OAuthFlowError",
    "Orchestrator",
    "PlusVibeClient",
    "PlusVibeError",
    "PartnerClient",
    "Preflight",
    "Settings",
]
