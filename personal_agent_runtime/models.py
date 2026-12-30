"""Core data types. Everything is a plain dataclass so state stays JSON-able."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(text: str) -> datetime:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("timestamp must be a non-empty string")
    cleaned = text.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def stable_hash(obj) -> str:
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class Event:
    """One thing that happened: a schedule tick, a file change, a webhook-style POST."""

    source: str            # e.g. "schedule", "file", "webhook:github"
    type: str              # e.g. "daily_standup", "file_changed", "issue_opened"
    payload: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: new_id("evt"))
    occurred_at: str = field(default_factory=lambda: iso(utcnow()))

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("event must be a JSON object")
        return cls(
            source=str(data.get("source", "")),
            type=str(data.get("type", "")),
            payload=data.get("payload") or {},
            id=str(data.get("id") or new_id("evt")),
            occurred_at=str(data.get("occurred_at") or iso(utcnow())),
        )


@dataclass
class PlanStep:
    """One action a planner (or a rule) wants a connector to perform."""

    connector: str
    action: str
    payload: dict = field(default_factory=dict)
    reason: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("plan step must be a JSON object")
        return cls(
            connector=str(data.get("connector", "")),
            action=str(data.get("action", "")),
            payload=data.get("payload") or {},
            reason=str(data.get("reason", "")),
        )


@dataclass
class Proposal:
    """A plan step waiting at the approval gate. Nothing runs without approval
    unless the connector is low-risk and config explicitly allows auto-approve."""

    event_id: str
    rule_id: str
    step: PlanStep
    id: str = field(default_factory=lambda: new_id("prop"))
    status: str = "pending"   # pending|approved|rejected|executed|failed|expired
    created_at: str = field(default_factory=lambda: iso(utcnow()))
    decided_at: str | None = None
    decided_by: str | None = None
    decision_note: str = ""

    @property
    def idempotency_key(self) -> str:
        return stable_hash(
            {"event": self.event_id, "rule": self.rule_id, "step": self.step.to_dict()}
        )

    def to_dict(self):
        data = asdict(self)
        data["idempotency_key"] = self.idempotency_key
        return data

    @classmethod
    def from_dict(cls, data):
        return cls(
            event_id=data["event_id"],
            rule_id=data["rule_id"],
            step=PlanStep.from_dict(data["step"]),
            id=data["id"],
            status=data.get("status", "pending"),
            created_at=data.get("created_at") or iso(utcnow()),
            decided_at=data.get("decided_at"),
            decided_by=data.get("decided_by"),
            decision_note=data.get("decision_note", ""),
        )
