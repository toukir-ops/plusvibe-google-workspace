import json

import pytest

from plusvibe_gw import cli
from plusvibe_gw.consent import AssistedConsent, ManualConsent, PlaywrightConsent, build_strategy
from plusvibe_gw.models import Mailbox


def test_build_strategy_maps_modes():
    assert isinstance(build_strategy("manual"), ManualConsent)
    assert isinstance(build_strategy("assisted"), AssistedConsent)
    assert isinstance(build_strategy("automated", headless=True), PlaywrightConsent)
    with pytest.raises(ValueError):
        build_strategy("nope")


def test_manual_consent_never_claims_completion():
    assert ManualConsent().complete(Mailbox(email="a@x.com"), "https://g") is False


def test_assisted_consent_opens_the_url_and_honours_skip():
    opened = []
    strategy = AssistedConsent(opener=opened.append, prompt=lambda _p: "")
    assert strategy.complete(Mailbox(email="a@x.com"), "https://g") is True
    assert opened == ["https://g"]

    skipping = AssistedConsent(opener=opened.append, prompt=lambda _p: "s")
    assert skipping.complete(Mailbox(email="a@x.com"), "https://g") is False


def test_automated_consent_requires_a_password():
    with pytest.raises(Exception, match="needs a password"):
        PlaywrightConsent().complete(Mailbox(email="a@x.com"), "https://g")


def test_collect_mailboxes_merges_and_dedupes(tmp_path):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("email\nb@acme.com\na@acme.com\n", encoding="utf-8")
    args = cli.build_parser().parse_args(
        ["discover", "--from-csv", str(csv_path), "--email", "a@acme.com", "--email", "c@acme.com"]
    )

    mailboxes = cli.collect_mailboxes(args, cli.Settings())

    assert [m.email for m in mailboxes] == ["a@acme.com", "c@acme.com", "b@acme.com"]


def test_collect_mailboxes_errors_when_no_source_given():
    args = cli.build_parser().parse_args(["discover"])
    with pytest.raises(Exception, match="no mailboxes selected"):
        cli.collect_mailboxes(args, cli.Settings())


def test_discover_command_prints_json(tmp_path, capsys, monkeypatch):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("email,first_name\nada@acme.com,Ada\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda _args: cli.Settings(api_key="k", workspace_id="w"))

    assert cli.main(["discover", "--from-csv", str(csv_path), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["email"] == "ada@acme.com"
    assert "password" not in payload[0]


def test_missing_configuration_exits_with_code_two(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "load_settings", lambda _args: cli.Settings(state_dir=str(tmp_path)))
    assert cli.main(["preflight"]) == 2
    assert "missing required configuration" in capsys.readouterr().err


def test_smtp_import_dry_run_makes_no_calls(tmp_path, capsys, monkeypatch):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("email,password\nada@acme.com,app-pw\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda _args: cli.Settings(api_key="k", workspace_id="w"))

    assert cli.main(["smtp-import", "--from-csv", str(csv_path), "--dry-run", "--relay"]) == 0

    out = capsys.readouterr().out
    assert "smtp-relay.gmail.com:587" in out
    assert "ada@acme.com" in out


class _FakeOrchestrator:
    """Stands in for the real pipeline so the CLI wiring can be tested alone."""

    instances: list["_FakeOrchestrator"] = []

    def __init__(self, settings, consent=None, **kwargs):
        self.settings = settings
        self.consent = consent
        self.configured = None
        _FakeOrchestrator.instances.append(self)

    def preflight(self):
        from plusvibe_gw.orchestrator import Preflight

        return Preflight("w", workspace_name="Acme", connected_now=1, max_allowed=50)

    def plan(self, mailboxes, preflight=None):
        from plusvibe_gw.models import ConnectResult

        mailboxes = list(mailboxes)
        return mailboxes[:1], [ConnectResult(m.email, "skipped", "already connected") for m in mailboxes[1:]]

    def connect_one(self, mailbox, **kwargs):
        from plusvibe_gw.models import ConnectResult

        return ConnectResult(mailbox.email, "connected", "connected (status=active)", account_id="a1")

    def configure(self, emails, tag=None):
        self.configured = (list(emails), tag)
        return {"matched": len(emails)}


def test_connect_command_reports_and_configures(tmp_path, capsys, monkeypatch):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("email\nada@acme.com\ngrace@acme.com\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda _args: cli.Settings(api_key="k", workspace_id="w"))
    monkeypatch.setattr(cli, "Orchestrator", _FakeOrchestrator)
    _FakeOrchestrator.instances.clear()
    report_path = tmp_path / "report.json"

    exit_code = cli.main(
        ["connect", "--from-csv", str(csv_path), "--tag", "GW", "--report", str(report_path)]
    )

    assert exit_code == 0
    document = json.loads(report_path.read_text())
    assert document["summary"]["connected"] == 1
    assert document["summary"]["skipped"] == 1
    assert report_path.with_suffix(".md").is_file()
    assert _FakeOrchestrator.instances[0].configured == (["ada@acme.com"], "GW")
    assert "ada@acme.com" in capsys.readouterr().out


def test_connect_dry_run_changes_nothing(tmp_path, capsys, monkeypatch):
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("email\nada@acme.com\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda _args: cli.Settings(api_key="k", workspace_id="w"))
    monkeypatch.setattr(cli, "Orchestrator", _FakeOrchestrator)
    _FakeOrchestrator.instances.clear()

    assert cli.main(["connect", "--from-csv", str(csv_path), "--dry-run"]) == 0
    assert _FakeOrchestrator.instances[0].configured is None
    assert "[dry-run]" in capsys.readouterr().out
