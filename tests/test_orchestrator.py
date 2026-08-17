import pytest

from plusvibe_gw.client import PlusVibeClient
from plusvibe_gw.errors import CapacityError, ConfigError, OAuthFlowError
from plusvibe_gw.models import Mailbox
from plusvibe_gw.orchestrator import (
    STATUS_CONNECTED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    Orchestrator,
)
from plusvibe_gw.partner import PartnerClient

from conftest import make_transport

WS = "65099a0dd96fae8ab61120c0"
CONSENT = "https://accounts.google.com/o/oauth2/v2/auth?state=abc"


class RecordingConsent:
    """Consent stub whose outcome the test dictates."""

    name = "test"

    def __init__(self, outcome=True):
        self.outcome = outcome
        self.seen: list[str] = []

    def complete(self, mailbox, consent_url):
        self.seen.append(mailbox.email)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def build(settings, *, accounts=None, capacity=None, consent=None, oauth=None, extra_routes=None):
    accounts = accounts if accounts is not None else []
    capacity = capacity or {"existed_in_other_ws": False, "current": len(accounts), "max_allowed": 50}

    account_pages = {"n": 0}

    def list_accounts(call):
        params = call.params or {}
        rows = accounts
        if params.get("email"):
            rows = [a for a in accounts if a["email"].lower() == params["email"].lower()]
        if int(params.get("skip", 0)) > 0:
            rows = []
        account_pages["n"] += 1
        return {"accounts": rows}

    user_routes = {
        "GET /authenticate": {"workspaces": [{"id": WS, "name": "Acme"}]},
        "GET /account/list": list_accounts,
        "POST /account/bulk-update": {"code": 1},
        "POST /account/warmup/enable": {"code": 1},
        "GET /tags/list": {"tags": [{"id": "t1", "name": "Google Workspace"}]},
        "POST /account/bulk-assign-tags": {"code": 1},
        "POST /account/test/vitals": {"code": 1, "data": []},
    }
    user_routes.update(extra_routes or {})

    partner_routes = {
        "GET /webhook/partner-check-email-account": {"code": 1, "data": capacity},
        "POST /webhook/partner-google-oauth-url": oauth
        or {"code": 1, "data": {"redirect_url": CONSENT, "client_id": "cid.apps.googleusercontent.com"}},
    }

    return Orchestrator(
        settings,
        client=PlusVibeClient("k", transport=make_transport(user_routes)),
        partner=PartnerClient(
            api_key="k",
            provider_id=settings.provider_id,
            login_email=settings.login_email,
            login_password=settings.login_password,
            transport=make_transport(partner_routes, base_url="https://api.test/v1"),
        ),
        consent=consent or RecordingConsent(),
        sleep=lambda _s: None,
    )


# -- preflight ------------------------------------------------------------
def test_preflight_reads_capacity_and_existing_accounts(settings):
    orchestrator = build(settings, accounts=[{"email": "a@acme.com", "id": "1"}],
                         capacity={"existed_in_other_ws": None, "current": 12, "max_allowed": 50})

    pre = orchestrator.preflight()

    assert pre.workspace_name == "Acme"
    assert pre.already_connected == ["a@acme.com"]
    assert pre.connected_now == 12
    assert pre.remaining_slots() == 38


def test_preflight_rejects_a_workspace_the_key_cannot_see(settings):
    settings.workspace_id = "ffffffffffffffffffffffff"
    with pytest.raises(ConfigError, match="no access"):
        build(settings).preflight()


def test_unlimited_plan_reports_no_ceiling(settings):
    pre = build(settings, capacity={"current": 4, "max_allowed": -1}).preflight()
    assert pre.unlimited and pre.remaining_slots() is None


def test_preflight_without_partner_warns(settings):
    settings.provider_id = ""
    orchestrator = Orchestrator(
        settings,
        client=PlusVibeClient("k", transport=make_transport({
            "GET /authenticate": {"workspaces": [{"id": WS}]},
            "GET /account/list": {"accounts": []},
        })),
        sleep=lambda _s: None,
    )
    assert any("partner credentials" in w for w in orchestrator.preflight().warnings)


# -- plan -----------------------------------------------------------------
def test_plan_skips_connected_and_suspended(settings):
    orchestrator = build(settings, accounts=[{"email": "a@acme.com", "id": "1"}])
    mailboxes = [Mailbox(email="a@acme.com"), Mailbox(email="b@acme.com"), Mailbox(email="c@acme.com", suspended=True)]

    todo, settled = orchestrator.plan(mailboxes)

    assert [m.email for m in todo] == ["b@acme.com"]
    reasons = {r.email: r.detail for r in settled}
    assert "already connected" in reasons["a@acme.com"]
    assert "suspended" in reasons["c@acme.com"]


def test_plan_truncates_at_the_plan_limit(settings):
    orchestrator = build(settings, capacity={"current": 48, "max_allowed": 50})
    mailboxes = [Mailbox(email=f"u{i}@acme.com") for i in range(5)]

    todo, settled = orchestrator.plan(mailboxes)

    assert len(todo) == 2
    assert all(r.status == STATUS_SKIPPED and "plan limit" in r.detail for r in settled)


def test_plan_raises_when_no_slots_remain(settings):
    orchestrator = build(settings, capacity={"current": 50, "max_allowed": 50})
    with pytest.raises(CapacityError, match="plan limit"):
        orchestrator.plan([Mailbox(email="u@acme.com")])


def test_plan_resumes_from_saved_state(settings):
    orchestrator = build(settings)
    orchestrator.state.record("done@acme.com", status=STATUS_CONNECTED)

    todo, settled = orchestrator.plan([Mailbox(email="done@acme.com"), Mailbox(email="new@acme.com")])

    assert [m.email for m in todo] == ["new@acme.com"]
    assert settled[0].detail == "connected in an earlier run"


# -- connect --------------------------------------------------------------
def test_connect_marks_connected_once_the_account_appears(settings):
    accounts: list[dict] = []
    consent = RecordingConsent(outcome=True)

    class AppearingConsent(RecordingConsent):
        def complete(self, mailbox, consent_url):
            accounts.append({"email": mailbox.email, "id": "acc1", "status": "active"})
            return super().complete(mailbox, consent_url)

    orchestrator = build(settings, accounts=accounts, consent=AppearingConsent())
    result = orchestrator.connect_one(Mailbox(email="new@acme.com"))

    assert result.status == STATUS_CONNECTED
    assert result.account_id == "acc1"
    assert orchestrator.state.status("new@acme.com") == STATUS_CONNECTED


def test_connect_stays_pending_when_the_account_never_appears(settings):
    orchestrator = build(settings, accounts=[], consent=RecordingConsent(outcome=True))
    result = orchestrator.connect_one(Mailbox(email="new@acme.com"), verify_timeout=0)

    assert result.status == STATUS_PENDING
    assert "has not appeared" in result.detail


def test_manual_consent_returns_the_url_for_a_human(settings):
    orchestrator = build(settings, consent=RecordingConsent(outcome=False))
    result = orchestrator.connect_one(Mailbox(email="new@acme.com"))

    assert result.status == STATUS_PENDING
    assert result.consent_url == CONSENT
    assert result.client_id.endswith("apps.googleusercontent.com")


def test_connect_skips_a_mailbox_owned_by_another_workspace(settings):
    orchestrator = build(settings, capacity={"existed_in_other_ws": True, "current": 1, "max_allowed": 50})
    result = orchestrator.connect_one(Mailbox(email="taken@acme.com"))

    assert result.status == STATUS_SKIPPED
    assert "another PlusVibe workspace" in result.detail


def test_connect_reports_a_failed_oauth_mint(settings):
    orchestrator = build(settings, oauth={"code": 0, "message": "provider disabled"})
    result = orchestrator.connect_one(Mailbox(email="new@acme.com"))

    assert result.status == STATUS_FAILED
    assert "provider disabled" in result.detail


def test_browser_failure_leaves_the_mailbox_recoverable(settings):
    consent = RecordingConsent(outcome=OAuthFlowError("2-step verification challenge"))
    orchestrator = build(settings, consent=consent)

    result = orchestrator.connect_one(Mailbox(email="new@acme.com"))

    assert result.status == STATUS_PENDING
    assert "2-step verification" in result.detail
    assert orchestrator.state.get("new@acme.com")["consent_url"] == CONSENT


def test_connect_without_partner_credentials_points_at_the_app(settings):
    settings.provider_id = ""
    orchestrator = Orchestrator(
        settings,
        client=PlusVibeClient("k", transport=make_transport({"GET /authenticate": {"workspaces": [{"id": WS}]}})),
        sleep=lambda _s: None,
    )
    result = orchestrator.connect_one(Mailbox(email="new@acme.com"))

    assert result.status == STATUS_PENDING
    assert "PlusVibe app" in result.detail


# -- configure / verify ---------------------------------------------------
def test_configure_applies_limits_tag_and_warmup(settings):
    accounts = [{"email": "a@acme.com", "id": "a1"}, {"email": "b@acme.com", "id": "b1"}]
    updates = {}

    def bulk_update(call):
        updates.update(call.json)
        return {"code": 1}

    orchestrator = build(settings, accounts=accounts, extra_routes={"POST /account/bulk-update": bulk_update})
    summary = orchestrator.configure(["a@acme.com", "b@acme.com"], tag="Google Workspace")

    assert updates["ids"] == ["a1", "b1"]
    assert updates["daily_limit"] == settings.defaults.daily_limit
    assert updates["interval_limit_in_min"] == settings.defaults.min_interval
    assert summary["matched"] == 2
    assert sorted(summary["warmup_enabled"]) == ["a@acme.com", "b@acme.com"]
    assert "tagged" in summary


def test_configure_is_a_noop_when_nothing_matches(settings):
    summary = build(settings, accounts=[]).configure(["ghost@acme.com"])
    assert summary == {"matched": 0, "requested": 1}


def test_verify_flags_missing_and_unhealthy_accounts(settings):
    accounts = [
        {"email": "ok@acme.com", "id": "1", "status": "active", "warmup_status": "active"},
        {"email": "bad@acme.com", "id": "2", "status": "error"},
    ]
    rows = build(settings, accounts=accounts).verify(["ok@acme.com", "bad@acme.com", "missing@acme.com"])

    by_email = {r["email"]: r for r in rows}
    assert by_email["ok@acme.com"]["healthy"] is True
    assert by_email["bad@acme.com"]["healthy"] is False
    assert by_email["missing@acme.com"]["status"] == "not_connected"


def test_dns_check_batches_by_fifty(settings):
    batches = []

    def vitals(call):
        batches.append(len(call.json["accounts"]))
        return {"code": 1}

    orchestrator = build(settings, extra_routes={"POST /account/test/vitals": vitals})
    orchestrator.check_dns([f"u{i}@acme.com" for i in range(120)])

    assert batches == [50, 50, 20]


def test_plan_records_already_connected_mailboxes_as_connected(settings):
    """Skipping a mailbox this run must not erase that it is connected."""
    orchestrator = build(settings, accounts=[{"email": "a@acme.com", "id": "1"}])

    todo, settled = orchestrator.plan([Mailbox(email="a@acme.com")])

    assert todo == [] and settled[0].status == STATUS_SKIPPED
    assert orchestrator.state.status("a@acme.com") == STATUS_CONNECTED
