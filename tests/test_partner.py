import pytest

from plusvibe_gw.config import AccountDefaults
from plusvibe_gw.errors import ApiError, AuthError, ConfigError
from plusvibe_gw.partner import PartnerClient

from conftest import make_transport

PROVIDER = "6a4a432f257de545d3947f3f"
WS = "65099a0dd96fae8ab61120c0"


def partner(routes):
    return PartnerClient(
        api_key="k",
        provider_id=PROVIDER,
        login_email="p@example.com",
        login_password="pw",
        transport=make_transport(routes, base_url="https://api.test/v1"),
    )


def test_provider_id_is_required_and_validated():
    with pytest.raises(ConfigError, match="support@plusvibe.ai"):
        PartnerClient(api_key="k", provider_id="", login_email="a@b.c", login_password="p")
    with pytest.raises(ConfigError, match="24-character hex"):
        PartnerClient(api_key="k", provider_id="not-hex", login_email="a@b.c", login_password="p")


def test_login_credentials_are_required():
    with pytest.raises(ConfigError):
        PartnerClient(api_key="k", provider_id=PROVIDER, login_email="a@b.c", login_password="")


def test_oauth_url_sends_credentials_and_settings():
    seen = {}

    def handler(call):
        seen.update(call.json)
        return {"code": 1, "data": {"redirect_url": "https://accounts.google.com/o/oauth2/v2/auth?x=1", "client_id": "cid"}}

    result = partner({"POST /webhook/partner-google-oauth-url": handler}).google_oauth_url(
        WS, settings=AccountDefaults(daily_limit=42).as_partner_settings()
    )

    assert result["redirect_url"].startswith("https://accounts.google.com/")
    assert seen["provider_id"] == PROVIDER
    assert seen["pipl_username"] == "p@example.com"
    assert seen["flow"] == "app_user"
    assert seen["workspace_id"] == WS
    assert seen["daily_limit"] == 42
    # PlusVibe's schema really does spell it "camp_ramup_start".
    assert "camp_ramup_start" in seen


def test_oauth_url_without_redirect_is_an_error():
    with pytest.raises(ApiError, match="no redirect_url"):
        partner({"POST /webhook/partner-google-oauth-url": {"code": 1, "data": {}}}).google_oauth_url(WS)


def test_bad_login_surfaces_as_auth_error():
    routes = {"POST /webhook/partner-google-oauth-url": {"code": 0, "message": "User not found.", "data": {}}}
    with pytest.raises(AuthError):
        partner(routes).google_oauth_url(WS)


def test_check_email_account_returns_capacity_and_omits_flow():
    seen = {}

    def handler(call):
        seen.update(call.params or {})
        return {"code": 1, "message": "SUCCESS", "data": {"existed_in_other_ws": True, "current": 12, "max_allowed": 50}}

    data = partner({"GET /webhook/partner-check-email-account": handler}).check_email_account(WS, "a@b.c")

    assert data == {"existed_in_other_ws": True, "current": 12, "max_allowed": 50}
    assert seen["email"] == "a@b.c"
    assert "flow" not in seen  # the GET endpoint does not take it


def test_list_workspaces_unwraps_nested_data():
    routes = {"POST /webhook/partner-list-workspace": {"code": 1, "data": {"workspaces": [{"id": WS}]}}}
    assert partner(routes).list_workspaces() == [{"id": WS}]
