import pytest

from plusvibe_gw.errors import DiscoveryError
from plusvibe_gw.google_directory import dedupe, discover_from_csv, discover_from_directory
from plusvibe_gw.models import Mailbox


class FakeUsers:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def list(self, **kwargs):
        self.requests.append(kwargs)
        page = self.pages[len(self.requests) - 1]
        return type("Req", (), {"execute": lambda _self: page})()


class FakeService:
    def __init__(self, pages):
        self._users = FakeUsers(pages)

    def users(self):
        return self._users


def test_directory_pages_and_filters():
    pages = [
        {
            "users": [
                {"primaryEmail": "a@acme.com", "name": {"givenName": "A", "familyName": "One"}, "orgUnitPath": "/Sales"},
                {"primaryEmail": "susp@acme.com", "suspended": True, "orgUnitPath": "/Sales"},
                {"primaryEmail": "old@acme.com", "archived": True, "orgUnitPath": "/Sales"},
                {"primaryEmail": "eng@acme.com", "orgUnitPath": "/Engineering"},
            ],
            "nextPageToken": "t2",
        },
        {"users": [{"primaryEmail": "b@acme.com", "orgUnitPath": "/Sales"}]},
    ]
    service = FakeService(pages)

    mailboxes = discover_from_directory("", "", "acme.com", org_unit="/Sales", service=service)

    assert [m.email for m in mailboxes] == ["a@acme.com", "b@acme.com"]
    assert service.users().requests[1]["pageToken"] == "t2"


def test_directory_can_include_suspended():
    pages = [{"users": [{"primaryEmail": "s@acme.com", "suspended": True}]}]
    mailboxes = discover_from_directory("", "", "acme.com", include_suspended=True, service=FakeService(pages))
    assert mailboxes[0].suspended is True


def test_directory_without_credentials_explains_the_alternative():
    with pytest.raises(DiscoveryError, match="--from-csv"):
        discover_from_directory("", "", "acme.com")


def test_csv_accepts_alias_headers(tmp_path):
    path = tmp_path / "m.csv"
    path.write_text("Email Address,First Name,Last Name,Password\nA@Acme.com,Ada,Lovelace,app-pw\n", encoding="utf-8")

    mailboxes = discover_from_csv(path)

    assert mailboxes[0].email == "a@acme.com"
    assert mailboxes[0].first_name == "Ada"
    assert mailboxes[0].password == "app-pw"


def test_csv_requires_an_email_column(tmp_path):
    path = tmp_path / "m.csv"
    path.write_text("name,role\nAda,eng\n", encoding="utf-8")
    with pytest.raises(DiscoveryError, match="email column"):
        discover_from_csv(path)


def test_csv_rejects_malformed_addresses(tmp_path):
    path = tmp_path / "m.csv"
    path.write_text("email\nnot-an-email\n", encoding="utf-8")
    with pytest.raises(DiscoveryError, match="not an email"):
        discover_from_csv(path)


def test_csv_skips_blank_rows(tmp_path):
    path = tmp_path / "m.csv"
    path.write_text("email\na@acme.com\n\n b@acme.com \n", encoding="utf-8")
    assert [m.email for m in discover_from_csv(path)] == ["a@acme.com", "b@acme.com"]


def test_names_are_derived_from_the_local_part():
    mailbox = Mailbox(email="jane.doe@acme.com")
    assert (mailbox.first_name, mailbox.last_name) == ("Jane", "Doe")
    assert Mailbox(email="sales@acme.com").last_name == ""


def test_dedupe_keeps_first_occurrence():
    mailboxes = [Mailbox(email="A@x.com", first_name="First"), Mailbox(email="a@x.com", first_name="Second")]
    assert [m.first_name for m in dedupe(mailboxes)] == ["First"]


def test_redacted_drops_credentials():
    data = Mailbox(email="a@x.com", password="pw", totp_secret="s").redacted()
    assert "password" not in data and "totp_secret" not in data
