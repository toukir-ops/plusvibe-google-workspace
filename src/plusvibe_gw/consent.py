"""Completing the Google OAuth consent step.

PlusVibe's partner endpoint hands back a normal Google consent URL and states
that the integrator supplies its own browser automation. Three strategies are
offered here, in decreasing order of how much a human is involved:

``manual``     record the URL in the run report and let a person open it. No
               mailbox passwords ever touch this tool. This is the default.
``assisted``   open a real (headed) browser at the URL with the address
               pre-filled, then wait for a human to finish sign-in and consent.
``automated``  drive sign-in end to end with Playwright using credentials you
               supply. Only viable for mailboxes whose sign-in your
               organisation controls: no security key, no push-based 2SV, and
               either no 2SV or a TOTP secret you hold.

``automated`` is deliberately opt-in. Google's sign-in page changes often and
actively resists scripted logins, so treat it as a best-effort accelerator with
``assisted`` as the fallback, not as a guarantee.
"""

from __future__ import annotations

import logging
import time
import webbrowser
from typing import Protocol

from .errors import OAuthFlowError
from .models import Mailbox

log = logging.getLogger("plusvibe_gw.consent")

MODE_MANUAL = "manual"
MODE_ASSISTED = "assisted"
MODE_AUTOMATED = "automated"
MODES = (MODE_MANUAL, MODE_ASSISTED, MODE_AUTOMATED)


class ConsentStrategy(Protocol):
    name: str

    def complete(self, mailbox: Mailbox, consent_url: str) -> bool:
        """Return True when consent was (probably) granted in this process."""


class ManualConsent:
    """Hand the URL back to the operator; never touches a browser."""

    name = MODE_MANUAL

    def complete(self, mailbox: Mailbox, consent_url: str) -> bool:
        log.info("consent URL for %s ready for manual completion", mailbox.email)
        return False


class AssistedConsent:
    """Open the consent URL in the operator's own browser and wait."""

    name = MODE_ASSISTED

    def __init__(self, *, opener=webbrowser.open, prompt=input):
        self._open = opener
        self._prompt = prompt

    def complete(self, mailbox: Mailbox, consent_url: str) -> bool:
        self._open(consent_url)
        answer = self._prompt(
            f"  → Finish Google sign-in + consent for {mailbox.email} in the browser, "
            "then press Enter (or type 's' to skip): "
        )
        return not str(answer).strip().lower().startswith("s")


class PlaywrightConsent:
    """Drive Google sign-in with Playwright.

    Best effort by construction: every selector below is checked defensively
    and any surprise leaves the mailbox in ``pending_consent`` rather than
    failing the run, so the operator can finish it by hand.
    """

    name = MODE_AUTOMATED

    def __init__(self, *, headless: bool = False, timeout_ms: int = 45_000, slow_mo_ms: int = 120, browser_channel: str | None = None):
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.slow_mo_ms = slow_mo_ms
        self.browser_channel = browser_channel

    def complete(self, mailbox: Mailbox, consent_url: str) -> bool:
        if not mailbox.password:
            raise OAuthFlowError(
                f"automated consent for {mailbox.email} needs a password "
                "(supply one in the CSV, or use --mode assisted)"
            )
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright  # type: ignore
        except ImportError as exc:  # pragma: no cover - optional extra
            raise OAuthFlowError(
                "automated consent needs the optional browser extra: "
                "pip install 'plusvibe-gw[browser]' && playwright install chromium"
            ) from exc

        launch_kwargs = {"headless": self.headless, "slow_mo": self.slow_mo_ms}
        if self.browser_channel:
            launch_kwargs["channel"] = self.browser_channel

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**launch_kwargs)
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(self.timeout_ms)
            try:
                page.goto(consent_url, wait_until="domcontentloaded")
                self._fill(page, 'input[type="email"]', mailbox.email)
                self._click_next(page)
                self._fill(page, 'input[type="password"]', mailbox.password, wait=True)
                self._click_next(page)
                if mailbox.totp_secret:
                    self._submit_totp(page, mailbox.totp_secret)
                self._grant(page)
                return self._looks_granted(page)
            except PlaywrightTimeout as exc:
                raise OAuthFlowError(
                    f"Google sign-in stalled for {mailbox.email} (likely a 2-step verification "
                    f"or 'unusual activity' challenge) — finish it with --mode assisted: {exc}"
                ) from exc
            finally:
                context.close()
                browser.close()

    # -- page helpers -----------------------------------------------------
    def _fill(self, page, selector: str, value: str, *, wait: bool = False) -> None:
        if wait:
            page.wait_for_selector(selector, state="visible")
        page.fill(selector, value)

    def _click_next(self, page) -> None:
        for selector in ("#identifierNext", "#passwordNext", 'button:has-text("Next")'):
            try:
                if page.locator(selector).count():
                    page.click(selector)
                    page.wait_for_load_state("networkidle")
                    return
            except Exception:  # noqa: BLE001 - selector churn is expected here
                continue
        page.keyboard.press("Enter")

    def _submit_totp(self, page, secret: str) -> None:
        try:
            import pyotp  # type: ignore
        except ImportError as exc:  # pragma: no cover - optional extra
            raise OAuthFlowError(
                "a TOTP secret was supplied but pyotp is not installed: pip install 'plusvibe-gw[browser]'"
            ) from exc
        code = pyotp.TOTP(secret.replace(" ", "")).now()
        for selector in ('input[name="totpPin"]', 'input[type="tel"]', 'input[autocomplete="one-time-code"]'):
            if page.locator(selector).count():
                page.fill(selector, code)
                self._click_next(page)
                return
        raise OAuthFlowError("could not find the 2-step verification code field")

    def _grant(self, page) -> None:
        for label in ("Continue", "Allow", "Select all", "Weiter", "Zulassen"):
            try:
                button = page.get_by_role("button", name=label)
                if button.count():
                    button.first.click()
                    page.wait_for_load_state("networkidle")
            except Exception:  # noqa: BLE001
                continue

    def _looks_granted(self, page) -> bool:
        time.sleep(1.0)
        url = page.url or ""
        return "plusvibe" in url or "code=" in url or "accounts.google.com" not in url


def build_strategy(mode: str, **kwargs) -> ConsentStrategy:
    if mode == MODE_MANUAL:
        return ManualConsent()
    if mode == MODE_ASSISTED:
        return AssistedConsent()
    if mode == MODE_AUTOMATED:
        return PlaywrightConsent(**kwargs)
    raise ValueError(f"unknown consent mode {mode!r}; expected one of {', '.join(MODES)}")
