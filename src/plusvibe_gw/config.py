"""Configuration: environment variables, optional .env file, CLI overrides."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError
from .client import DEFAULT_BASE_URL
from .partner import DEFAULT_PARTNER_BASE_URL


def load_dotenv(path: str | os.PathLike[str] = ".env", *, override: bool = False) -> dict[str, str]:
    """Minimal .env reader — avoids a dependency for a five-line job."""
    loaded: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return loaded
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value
        loaded[key] = value
    return loaded


@dataclass
class AccountDefaults:
    """Sending defaults applied to every mailbox this run connects."""

    daily_limit: int = 30
    min_interval: int = 5
    enable_camp_rampup: bool = True
    camp_rampup_start: int = 5
    camp_rampup_increment: int = 3
    enable_warmup: bool = True
    warmup_daily_limit: int = 20
    enable_warmup_rampup: bool = True
    warmup_rampup_start: int = 3
    warmup_rampup_increment: int = 1

    def as_partner_settings(self) -> dict[str, Any]:
        """Shape expected by the partner OAuth endpoint (yes/no strings).

        Note the endpoint spells the ramp-up start ``camp_ramup_start`` (single
        'p') — that typo is in PlusVibe's schema, so it is deliberate here.
        """
        return {
            "daily_limit": self.daily_limit,
            "min_interval": self.min_interval,
            "enable_camp_rampup": _yn(self.enable_camp_rampup),
            "camp_ramup_start": self.camp_rampup_start,
            "camp_rampup_increment": self.camp_rampup_increment,
            "enable_warmup": _yn(self.enable_warmup),
            "warmup_daily_limit": self.warmup_daily_limit,
            "enable_warmup_rampup": _yn(self.enable_warmup_rampup),
            "warmup_rampup_start": self.warmup_rampup_start,
            "warmup_rampup_increment": self.warmup_rampup_increment,
        }

    def as_smtp_settings(self) -> dict[str, Any]:
        """Shape expected by /account/bulk-add-regular-accounts."""
        settings = self.as_partner_settings()
        settings["camp_rampup_start"] = settings.pop("camp_ramup_start")
        return settings


def _yn(value: bool) -> str:
    return "yes" if value else "no"


@dataclass
class Settings:
    api_key: str = ""
    workspace_id: str = ""
    base_url: str = DEFAULT_BASE_URL
    partner_base_url: str = DEFAULT_PARTNER_BASE_URL

    provider_id: str = ""
    login_email: str = ""
    login_password: str = ""

    google_service_account_file: str = ""
    google_admin_subject: str = ""
    google_domain: str = ""

    defaults: AccountDefaults = field(default_factory=AccountDefaults)
    state_dir: str = "state"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = env if env is not None else os.environ
        return cls(
            api_key=env.get("PLUSVIBE_API_KEY", ""),
            workspace_id=env.get("PLUSVIBE_WORKSPACE_ID", ""),
            base_url=env.get("PLUSVIBE_BASE_URL", DEFAULT_BASE_URL),
            partner_base_url=env.get("PLUSVIBE_PARTNER_BASE_URL", DEFAULT_PARTNER_BASE_URL),
            provider_id=env.get("PLUSVIBE_PROVIDER_ID", ""),
            login_email=env.get("PLUSVIBE_LOGIN_EMAIL", ""),
            login_password=env.get("PLUSVIBE_LOGIN_PASSWORD", ""),
            google_service_account_file=env.get("GOOGLE_SERVICE_ACCOUNT_FILE", ""),
            google_admin_subject=env.get("GOOGLE_ADMIN_SUBJECT", ""),
            google_domain=env.get("GOOGLE_WORKSPACE_DOMAIN", ""),
            state_dir=env.get("PLUSVIBE_STATE_DIR", "state"),
        )

    def merge_file(self, path: str | os.PathLike[str]) -> "Settings":
        """Overlay a JSON config file (secrets should stay in the environment)."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        defaults = data.pop("defaults", None)
        for key, value in data.items():
            if hasattr(self, key) and value not in (None, ""):
                setattr(self, key, value)
        if isinstance(defaults, Mapping):
            self.defaults = AccountDefaults(**{**asdict(self.defaults), **defaults})
        return self

    def require(self, *names: str) -> None:
        missing = [n for n in names if not getattr(self, n, "")]
        if missing:
            raise ConfigError(
                "missing required configuration: "
                + ", ".join(missing)
                + " (set them in the environment or .env — see .env.example)"
            )

    def has_partner_credentials(self) -> bool:
        return bool(self.provider_id and self.login_email and self.login_password)
