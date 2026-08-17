"""Human- and machine-readable run reports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from .models import ConnectResult
from .orchestrator import STATUS_CONNECTED, STATUS_FAILED, STATUS_PENDING, STATUS_SKIPPED, Preflight

ADMIN_CONSOLE_STEPS = (
    "Google Admin console → Security → Access and data control → API controls → "
    "Manage Third-Party App Access → Configure new app → OAuth App Name Or Client ID → "
    "paste the client ID below → mark it Trusted for the OUs whose mailboxes you are connecting."
)


def summarize(results: Sequence[ConnectResult]) -> dict[str, int]:
    tally = {STATUS_CONNECTED: 0, STATUS_PENDING: 0, STATUS_SKIPPED: 0, STATUS_FAILED: 0}
    for result in results:
        tally[result.status] = tally.get(result.status, 0) + 1
    return tally


def build(preflight: Preflight | None, results: Sequence[ConnectResult], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    client_ids = sorted({r.client_id for r in results if r.client_id})
    report: dict[str, Any] = {
        "summary": summarize(results),
        "preflight": preflight.as_dict() if preflight else None,
        "results": [r.redacted() for r in results],
    }
    if client_ids:
        report["google_admin_allowlist"] = {"client_ids": client_ids, "steps": ADMIN_CONSOLE_STEPS}
    if extra:
        report.update(extra)
    return report


def write_json(report: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return p


def to_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = ["# PlusVibe ← Google Workspace connect run", ""]
    pre = report.get("preflight")
    if pre:
        remaining = pre.get("remaining_slots")
        lines += [
            f"**Workspace:** {pre.get('workspace_name') or '(unnamed)'} (`{pre.get('workspace_id')}`)",
            f"**Accounts connected before this run:** {pre.get('connected_now')}",
            f"**Plan capacity:** {'unlimited' if remaining is None else f'{remaining} slot(s) free'}",
            "",
        ]
        for warning in pre.get("warnings") or []:
            lines.append(f"> ⚠️ {warning}")
        if pre.get("warnings"):
            lines.append("")

    summary = report.get("summary", {})
    lines += ["## Summary", "", "| Status | Count |", "| --- | ---: |"]
    for key, value in summary.items():
        lines.append(f"| {key} | {value} |")
    lines.append("")

    results = report.get("results") or []
    if results:
        lines += ["## Mailboxes", "", "| Mailbox | Status | Detail |", "| --- | --- | --- |"]
        for row in results:
            detail = str(row.get("detail", "")).replace("|", "\\|")
            lines.append(f"| {row.get('email')} | {row.get('status')} | {detail} |")
        lines.append("")

    pending = [r for r in results if r.get("status") == STATUS_PENDING and r.get("consent_url")]
    if pending:
        lines += ["## Consent URLs still to complete", ""]
        for row in pending:
            lines.append(f"- **{row['email']}** — [open consent]({row['consent_url']})")
        lines.append("")

    allowlist = report.get("google_admin_allowlist")
    if allowlist:
        lines += ["## Google Admin allowlisting", "", allowlist["steps"], ""]
        for client_id in allowlist["client_ids"]:
            lines.append(f"- `{client_id}`")
        lines.append("")
    return "\n".join(lines)


def write_markdown(report: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_markdown(report), encoding="utf-8")
    return p


def print_table(rows: Iterable[dict[str, Any]], columns: Sequence[str]) -> str:
    rows = list(rows)
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) if rows else len(c) for c in columns}
    header = "  ".join(c.ljust(widths[c]) for c in columns)
    sep = "  ".join("-" * widths[c] for c in columns)
    body = "\n".join("  ".join(str(r.get(c, "")).ljust(widths[c]) for c in columns) for r in rows)
    return "\n".join([header, sep, body]) if rows else header
