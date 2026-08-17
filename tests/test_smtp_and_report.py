import json

import pytest

from plusvibe_gw import report as reporting
from plusvibe_gw.config import AccountDefaults, Settings, load_dotenv
from plusvibe_gw.models import ConnectResult, Mailbox
from plusvibe_gw.orchestrator import Preflight
from plusvibe_gw.smtp_fallback import GMAIL_IMAP, GOOGLE_RELAY_SMTP, build_account_payload, chunked
from plusvibe_gw.state import RunState


def test_smtp_payload_uses_gmail_endpoints_and_defaults():
    mailbox = Mailbox(email="ada@acme.com", password="app-pw")
    payload = build_account_payload(mailbox, AccountDefaults(daily_limit=15))

    assert payload["imap_host"], payload["imap_port"] == GMAIL_IMAP
    assert payload["smtp_username"] == "ada@acme.com"
    assert payload["daily_limit"] == 15
    # The SMTP endpoint spells the ramp-up field correctly, unlike the OAuth one.
    assert "camp_rampup_start" in payload and "camp_ramup_start" not in payload


def test_smtp_payload_can_target_the_relay():
    payload = build_account_payload(
        Mailbox(email="a@acme.com", password="pw"),
        AccountDefaults(),
        smtp_host=GOOGLE_RELAY_SMTP[0],
        smtp_port=GOOGLE_RELAY_SMTP[1],
    )
    assert (payload["smtp_host"], payload["smtp_port"]) == GOOGLE_RELAY_SMTP


def test_smtp_payload_requires_a_password():
    with pytest.raises(ValueError, match="app password"):
        build_account_payload(Mailbox(email="a@acme.com"), AccountDefaults())


def test_chunked_splits_evenly_and_remainder():
    assert [len(c) for c in chunked(list(range(120)), 50)] == [50, 50, 20]


def test_report_collects_client_ids_and_pending_urls():
    results = [
        ConnectResult("a@acme.com", "connected", "ok"),
        ConnectResult("b@acme.com", "pending_consent", "waiting", consent_url="https://g/consent", client_id="cid"),
    ]
    document = reporting.build(Preflight("w1", workspace_name="Acme", connected_now=2, max_allowed=50), results)

    assert document["summary"]["connected"] == 1
    assert document["google_admin_allowlist"]["client_ids"] == ["cid"]

    markdown = reporting.to_markdown(document)
    assert "https://g/consent" in markdown
    assert "48 slot(s) free" in markdown


def test_report_files_are_written(tmp_path):
    document = reporting.build(None, [ConnectResult("a@acme.com", "connected")])
    json_path = reporting.write_json(document, tmp_path / "r.json")
    md_path = reporting.write_markdown(document, tmp_path / "r.md")

    assert json.loads(json_path.read_text())["summary"]["connected"] == 1
    assert "a@acme.com" in md_path.read_text()


def test_state_survives_a_corrupt_file(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("{not json", encoding="utf-8")

    state = RunState(path)
    state.record("a@acme.com", status="connected")

    assert RunState(path).status("a@acme.com") == "connected"
    assert path.with_suffix(".json.corrupt").is_file()


def test_state_counts_group_by_status(tmp_path):
    state = RunState(tmp_path / "s.json")
    state.record("a@x.com", status="connected")
    state.record("b@x.com", status="connected")
    state.record("c@x.com", status="failed")
    assert state.counts() == {"connected": 2, "failed": 1}


def test_dotenv_does_not_override_real_environment(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("PLUSVIBE_API_KEY=from-file\nPLUSVIBE_WORKSPACE_ID='ws-1'\n", encoding="utf-8")
    monkeypatch.setenv("PLUSVIBE_API_KEY", "from-shell")

    load_dotenv(env_file)
    settings = Settings.from_env()

    assert settings.api_key == "from-shell"
    assert settings.workspace_id == "ws-1"


def test_config_file_overlays_defaults(tmp_path):
    config = tmp_path / "c.json"
    config.write_text(json.dumps({"workspace_id": "ws-9", "defaults": {"daily_limit": 7}}), encoding="utf-8")

    settings = Settings(api_key="k", workspace_id="ws-1").merge_file(config)

    assert settings.workspace_id == "ws-9"
    assert settings.defaults.daily_limit == 7
    assert settings.defaults.min_interval == AccountDefaults().min_interval  # untouched


def test_require_names_every_missing_field():
    with pytest.raises(Exception) as excinfo:
        Settings().require("api_key", "workspace_id")
    assert "api_key" in str(excinfo.value) and "workspace_id" in str(excinfo.value)
