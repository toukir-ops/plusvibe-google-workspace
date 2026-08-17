"""Resumable run state.

Connecting a few hundred mailboxes takes long enough that runs get
interrupted. State is written after every mailbox so a re-run picks up where
it stopped and never re-consents an account that is already connected.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RunState:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.data: dict[str, Any] = {
            "started_at": utcnow(),
            "updated_at": utcnow(),
            "workspace_id": "",
            "mailboxes": {},
        }
        if self.path.is_file():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                self.path.replace(backup)
        self.data.setdefault("mailboxes", {})

    def get(self, email: str) -> dict[str, Any]:
        return self.data["mailboxes"].get(email.lower(), {})

    def status(self, email: str) -> str:
        return str(self.get(email).get("status", ""))

    def record(self, email: str, **fields) -> None:
        entry = self.data["mailboxes"].setdefault(email.lower(), {})
        entry.update(fields)
        entry["updated_at"] = utcnow()
        self.save()

    def counts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for entry in self.data["mailboxes"].values():
            key = str(entry.get("status", "unknown"))
            tally[key] = tally.get(key, 0) + 1
        return dict(sorted(tally.items()))

    def save(self) -> None:
        self.data["updated_at"] = utcnow()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write: a half-flushed state file would strand the next run.
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
