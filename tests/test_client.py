import pytest

from plusvibe_gw.client import PlusVibeClient
from plusvibe_gw.errors import ApiError

from conftest import make_transport


def client(routes):
    return PlusVibeClient("k", transport=make_transport(routes))


def test_list_workspaces_unwraps_either_shape():
    assert client({"GET /authenticate": [{"id": "1"}]}).list_workspaces() == [{"id": "1"}]
    assert client({"GET /authenticate": {"workspaces": [{"id": "2"}]}}).list_workspaces() == [{"id": "2"}]


def test_list_workspaces_rejects_garbage():
    with pytest.raises(ApiError):
        client({"GET /authenticate": "nope"}).list_workspaces()


def test_iter_email_accounts_pages_until_short_page():
    pages = [
        {"accounts": [{"email": f"u{i}@x.com"} for i in range(100)]},
        {"accounts": [{"email": "last@x.com"}]},
    ]
    calls = {"n": 0}

    def handler(_call):
        page = pages[calls["n"]]
        calls["n"] += 1
        return page

    accounts = list(client({"GET /account/list": handler}).iter_email_accounts("w1"))
    assert len(accounts) == 101
    assert calls["n"] == 2


def test_iter_email_accounts_stops_on_empty_page():
    accounts = list(client({"GET /account/list": {"accounts": []}}).iter_email_accounts("w1"))
    assert accounts == []


def test_find_account_is_case_insensitive():
    c = client({"GET /account/list": {"accounts": [{"email": "Sales@Acme.com", "id": "a1"}]}})
    assert c.find_account("w1", "sales@acme.com")["id"] == "a1"
    assert c.find_account("w1", "other@acme.com") is None


def test_bulk_update_sends_only_provided_fields():
    seen = {}

    def handler(call):
        seen.update(call.json)
        return {"code": 1}

    client({"POST /account/bulk-update": handler}).bulk_update_accounts(
        "w1", ["a1"], daily_limit=25, signature=None
    )
    assert seen == {"workspace_id": "w1", "ids": ["a1"], "daily_limit": 25}
    assert "signature" not in seen


def test_bulk_update_requires_ids():
    with pytest.raises(ValueError):
        client({}).bulk_update_accounts("w1", [])


def test_ensure_tag_reuses_existing_tag():
    created = {"n": 0}

    def create(_call):
        created["n"] += 1
        return {"id": "new"}

    c = client({"GET /tags/list": {"tags": [{"id": "t1", "name": "Google Workspace"}]}, "POST /tags/create": create})
    assert c.ensure_tag("w1", "google workspace")["id"] == "t1"
    assert created["n"] == 0


def test_ensure_tag_creates_when_missing():
    c = client({"GET /tags/list": {"tags": []}, "POST /tags/create": {"id": "t9", "name": "New"}})
    assert c.ensure_tag("w1", "New")["id"] == "t9"


def test_heavy_endpoints_cost_more_tokens():
    c = client({"GET /account/list": {"accounts": []}})
    limiter = c.transport.rate_limiter
    before = limiter._tokens
    c.list_email_accounts("w1")
    assert before - limiter._tokens == pytest.approx(2.0, abs=0.01)
