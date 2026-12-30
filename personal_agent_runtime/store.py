"""Persistent state (one JSON file, atomic writes) + append-only audit log.

Deliberately boring: a single JSON file a student can open and read beats a
database they can't debug. Writes go to a temp file then os.replace(), so a
crash mid-write can't leave half a state file behind.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .errors import StateError
from .models import iso, utcnow

EMPTY_STATE = {
    "version": 1,
    "proposals": {},          # id -> proposal dict
    "executions": [],         # completed/failed execution records
    "connector_outputs": [],  # mock drafts produced by connectors
    "dead_letters": [],       # proposals that exhausted retries
    "seen_event_ids": [],     # dedupe: same event ingested twice = ignored
    "executed_keys": [],      # idempotency keys already executed
    "schedule_last_run": {},  # schedule id -> ISO timestamp
    "file_snapshots": {},     # watch id -> {size, mtime_ns, sha256}
}


class StateStore:
    def __init__(self, state_path: Path, audit_path: Path):
        self.state_path = Path(state_path)
        self.audit_path = Path(audit_path)
        self.state = self._load()

    def _load(self) -> dict:
        if not self.state_path.exists():
            return json.loads(json.dumps(EMPTY_STATE))
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"cannot read state file {self.state_path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") != 1:
            raise StateError(f"unsupported state format in {self.state_path}")
        for key, default in EMPTY_STATE.items():
            data.setdefault(key, json.loads(json.dumps(default)))
        return data

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self.state_path.parent), prefix=".state-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh, indent=2, sort_keys=True)
                fh.write("\n")
            os.replace(tmp, self.state_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def audit(self, event_name: str, **details) -> dict:
        """Append one JSON line. The audit log is the 'what did the agent do
        and why' record — every ingest, decision and execution lands here.
        (Param isn't called `action` because details often carry one.)"""
        entry = {"at": iso(utcnow()), "action": event_name, **details}
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
        return entry

    def read_audit(self, limit: int = 50) -> list[dict]:
        if not self.audit_path.exists():
            return []
        lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[-limit:]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn last line shouldn't break reading history
        return out
