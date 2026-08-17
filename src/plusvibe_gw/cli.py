"""Command line entry point: ``plusvibe-gw <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Sequence

from . import report as reporting
from .config import Settings, load_dotenv
from .consent import MODES, MODE_MANUAL, build_strategy
from .errors import PlusVibeError
from .google_directory import dedupe, discover_from_csv, discover_from_directory
from .models import Mailbox
from .orchestrator import Orchestrator
from .smtp_fallback import GMAIL_IMAP, GMAIL_SMTP, GOOGLE_RELAY_SMTP, build_account_payload, chunked

log = logging.getLogger("plusvibe_gw")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plusvibe-gw",
        description="Connect Google Workspace mailboxes to a PlusVibe.ai workspace.",
    )
    parser.add_argument("--env-file", default=".env", help="dotenv file to load (default: .env)")
    parser.add_argument("--config", help="JSON config file overlaid on the environment")
    parser.add_argument("--workspace-id", help="override PLUSVIBE_WORKSPACE_ID")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("workspaces", help="list the workspaces the API key can reach")

    p = sub.add_parser("preflight", help="validate credentials, capacity and existing accounts")
    p.add_argument("--json", action="store_true", help="emit JSON instead of text")

    for name, help_text in (("discover", "list candidate mailboxes"), ("plan", "show what a connect run would do")):
        p = sub.add_parser(name, help=help_text)
        _add_source_args(p)
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("connect", help="connect mailboxes (mint consent URLs and follow them)")
    _add_source_args(p)
    p.add_argument("--mode", choices=MODES, default=MODE_MANUAL, help="how the Google consent step is completed")
    p.add_argument("--headless", action="store_true", help="automated mode: run the browser headless")
    p.add_argument("--browser-channel", help="automated mode: Playwright channel, e.g. chrome")
    p.add_argument("--limit", type=int, help="stop after N mailboxes (useful for a pilot run)")
    p.add_argument("--dry-run", action="store_true", help="plan only; make no changes")
    p.add_argument("--tag", help="tag to assign to every mailbox connected in this run")
    p.add_argument("--no-configure", action="store_true", help="skip the post-connect settings pass")
    p.add_argument("--verify-timeout", type=float, default=90.0, help="seconds to wait for an account to appear")
    p.add_argument("--report", help="write a JSON report here (a .md sibling is written too)")

    p = sub.add_parser("verify", help="report the live status of mailboxes in the workspace")
    _add_source_args(p)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("configure", help="apply sending defaults / warmup / tag to connected mailboxes")
    _add_source_args(p)
    p.add_argument("--tag")

    p = sub.add_parser("dns-check", help="check SPF/DKIM/DMARC for the sending domains")
    _add_source_args(p)

    p = sub.add_parser("smtp-import", help="fallback: attach mailboxes over SMTP/IMAP with app passwords")
    p.add_argument("--from-csv", required=True, help="CSV with email + password (app password) columns")
    p.add_argument("--relay", action="store_true", help="send through smtp-relay.gmail.com instead of smtp.gmail.com")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("status", help="show the saved state of the current workspace's run")
    return parser


def _add_source_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("mailbox source")
    group.add_argument("--from-csv", help="CSV file of mailboxes")
    group.add_argument("--from-directory", action="store_true", help="query the Google Workspace Directory API")
    group.add_argument("--domain", help="Workspace domain for directory discovery")
    group.add_argument("--org-unit", help="only mailboxes under this org unit path")
    group.add_argument("--query", help="Directory API user query, e.g. \"orgUnitPath=/Sales\"")
    group.add_argument("--include-suspended", action="store_true")
    group.add_argument("--email", action="append", dest="emails", help="explicit mailbox (repeatable)")


# -- helpers --------------------------------------------------------------
def load_settings(args: argparse.Namespace) -> Settings:
    load_dotenv(args.env_file)
    settings = Settings.from_env()
    if args.config:
        settings.merge_file(args.config)
    if args.workspace_id:
        settings.workspace_id = args.workspace_id
    return settings


def collect_mailboxes(args: argparse.Namespace, settings: Settings, *, required: bool = True) -> list[Mailbox]:
    mailboxes: list[Mailbox] = []
    if getattr(args, "emails", None):
        mailboxes += [Mailbox(email=e) for e in args.emails]
    if getattr(args, "from_csv", None):
        mailboxes += discover_from_csv(args.from_csv)
    if getattr(args, "from_directory", False):
        mailboxes += discover_from_directory(
            settings.google_service_account_file,
            settings.google_admin_subject,
            args.domain or settings.google_domain,
            query=args.query,
            include_suspended=args.include_suspended,
            org_unit=args.org_unit,
        )
    mailboxes = list(dedupe(mailboxes))
    if not mailboxes and required:
        raise PlusVibeError("no mailboxes selected — pass --email, --from-csv or --from-directory")
    return mailboxes


def _workspace_mailboxes(orchestrator: Orchestrator) -> list[Mailbox]:
    return [
        Mailbox(email=str(a.get("email", "")))
        for a in orchestrator.client.iter_email_accounts(orchestrator.settings.workspace_id)
        if a.get("email")
    ]


# -- commands -------------------------------------------------------------
def cmd_workspaces(args, settings) -> int:
    from .client import PlusVibeClient

    settings.require("api_key")
    workspaces = PlusVibeClient(settings.api_key, base_url=settings.base_url).list_workspaces()
    rows = [{"id": w.get("id") or w.get("_id"), "name": w.get("name", "")} for w in workspaces]
    print(reporting.print_table(rows, ["id", "name"]))
    return 0


def cmd_preflight(args, settings) -> int:
    pre = Orchestrator(settings).preflight()
    if args.json:
        print(json.dumps(pre.as_dict(), indent=2))
        return 0
    remaining = pre.remaining_slots()
    print(f"Workspace : {pre.workspace_name or '(unnamed)'} ({pre.workspace_id})")
    print(f"Connected : {pre.connected_now}")
    print(f"Capacity  : {'unlimited' if remaining is None else f'{remaining} slot(s) free of {pre.max_allowed}'}")
    for warning in pre.warnings:
        print(f"warning   : {warning}")
    return 0


def cmd_discover(args, settings) -> int:
    mailboxes = collect_mailboxes(args, settings)
    if args.json:
        print(json.dumps([m.redacted() for m in mailboxes], indent=2))
    else:
        print(reporting.print_table([m.redacted() for m in mailboxes], ["email", "first_name", "last_name", "org_unit"]))
        print(f"\n{len(mailboxes)} mailbox(es)")
    return 0


def cmd_plan(args, settings) -> int:
    orchestrator = Orchestrator(settings)
    mailboxes = collect_mailboxes(args, settings)
    pre = orchestrator.preflight()
    todo, settled = orchestrator.plan(mailboxes, pre)
    payload = {
        "preflight": pre.as_dict(),
        "to_connect": [m.email for m in todo],
        "already_settled": [s.redacted() for s in settled],
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"{len(todo)} mailbox(es) to connect, {len(settled)} skipped")
    for mailbox in todo:
        print(f"  connect  {mailbox.email}")
    for result in settled:
        print(f"  skip     {result.email}  ({result.detail})")
    return 0


def cmd_connect(args, settings) -> int:
    consent = build_strategy(
        args.mode,
        **({"headless": args.headless, "browser_channel": args.browser_channel} if args.mode == "automated" else {}),
    )
    orchestrator = Orchestrator(settings, consent=consent)
    mailboxes = collect_mailboxes(args, settings)
    pre = orchestrator.preflight()
    todo, settled = orchestrator.plan(mailboxes, pre)
    if args.limit:
        todo = todo[: args.limit]

    if args.dry_run:
        print(f"[dry-run] would connect {len(todo)} mailbox(es); {len(settled)} already settled")
        for mailbox in todo:
            print(f"  {mailbox.email}")
        return 0

    results = list(settled)
    for index, mailbox in enumerate(todo, start=1):
        print(f"[{index}/{len(todo)}] {mailbox.email}")
        result = orchestrator.connect_one(mailbox, verify_timeout=args.verify_timeout)
        print(f"    {result.status}: {result.detail}")
        if result.status == "pending_consent" and result.consent_url:
            print(f"    consent: {result.consent_url}")
        results.append(result)

    extra = {}
    connected = [r.email for r in results if r.status == "connected"]
    if connected and not args.no_configure:
        extra["configure"] = orchestrator.configure(connected, tag=args.tag)

    document = reporting.build(pre, results, extra or None)
    print()
    print(reporting.to_markdown(document))
    if args.report:
        json_path = reporting.write_json(document, args.report)
        md_path = reporting.write_markdown(document, Path(args.report).with_suffix(".md"))
        print(f"\nreport: {json_path}  {md_path}")

    return 0 if not any(r.status == "failed" for r in results) else 1


def cmd_verify(args, settings) -> int:
    orchestrator = Orchestrator(settings)
    mailboxes = collect_mailboxes(args, settings, required=False) or _workspace_mailboxes(orchestrator)
    rows = orchestrator.verify([m.email for m in mailboxes])
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(reporting.print_table(rows, ["email", "status", "warmup_status", "provider", "healthy"]))
    return 0 if all(row["healthy"] for row in rows) else 1


def cmd_configure(args, settings) -> int:
    orchestrator = Orchestrator(settings)
    mailboxes = collect_mailboxes(args, settings, required=False) or _workspace_mailboxes(orchestrator)
    print(json.dumps(orchestrator.configure([m.email for m in mailboxes], tag=args.tag), indent=2, default=str))
    return 0


def cmd_dns_check(args, settings) -> int:
    orchestrator = Orchestrator(settings)
    mailboxes = collect_mailboxes(args, settings, required=False) or _workspace_mailboxes(orchestrator)
    print(json.dumps(orchestrator.check_dns([m.email for m in mailboxes]), indent=2, default=str))
    return 0


def cmd_smtp_import(args, settings) -> int:
    from .client import PlusVibeClient

    settings.require("api_key", "workspace_id")
    mailboxes = discover_from_csv(args.from_csv)
    smtp_host, smtp_port = GOOGLE_RELAY_SMTP if args.relay else GMAIL_SMTP
    payloads = [
        build_account_payload(
            m,
            settings.defaults,
            imap_host=GMAIL_IMAP[0],
            imap_port=GMAIL_IMAP[1],
            smtp_host=smtp_host,
            smtp_port=smtp_port,
        )
        for m in mailboxes
    ]
    print(f"{len(payloads)} mailbox(es) prepared for {smtp_host}:{smtp_port}")
    if args.dry_run:
        for payload in payloads:
            print(f"  {payload['email']}")
        return 0
    client = PlusVibeClient(settings.api_key, base_url=settings.base_url)
    for batch in chunked(payloads, 50):
        response = client.bulk_add_smtp_accounts(settings.workspace_id, batch)
        print(f"  submitted {len(batch)}: {response}")
    print(
        "\nPlusVibe processes these asynchronously and emails the per-account outcome to the "
        "account owner. Run `plusvibe-gw verify` in a few minutes to see what landed."
    )
    return 0


def cmd_status(args, settings) -> int:
    settings.require("workspace_id")
    from .state import RunState

    state = RunState(f"{settings.state_dir}/{settings.workspace_id}.json")
    print(json.dumps({"counts": state.counts(), "mailboxes": state.data.get("mailboxes", {})}, indent=2))
    return 0


COMMANDS = {
    "workspaces": cmd_workspaces,
    "preflight": cmd_preflight,
    "discover": cmd_discover,
    "plan": cmd_plan,
    "connect": cmd_connect,
    "verify": cmd_verify,
    "configure": cmd_configure,
    "dns-check": cmd_dns_check,
    "smtp-import": cmd_smtp_import,
    "status": cmd_status,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = load_settings(args)
        return COMMANDS[args.command](args, settings)
    except PlusVibeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted — state saved; re-run the same command to resume", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
