"""Config loading + validation. Bad config should fail loudly at startup,
not halfway through executing someone's workflow."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError

KNOWN_CONNECTORS = ("email", "calendar", "github", "notion", "file_note")

DEFAULTS = {
    "state_path": "agent-state.json",
    "audit_path": "agent-audit.jsonl",
    "allowed_connectors": list(KNOWN_CONNECTORS),
    "auto_approve_low_risk": False,
    "approval_ttl_hours": 48,
    "max_retries": 2,
    "retry_base_seconds": 0.5,
    "max_payload_bytes": 65536,
    "rules": [],
    "schedules": [],
    "file_watches": [],
}


@dataclass
class Config:
    state_path: str = DEFAULTS["state_path"]
    audit_path: str = DEFAULTS["audit_path"]
    allowed_connectors: list = field(default_factory=lambda: list(KNOWN_CONNECTORS))
    auto_approve_low_risk: bool = False
    approval_ttl_hours: float = 48
    max_retries: int = 2
    retry_base_seconds: float = 0.5
    max_payload_bytes: int = 65536
    rules: list = field(default_factory=list)
    schedules: list = field(default_factory=list)
    file_watches: list = field(default_factory=list)
    base_dir: str = "."

    def resolve(self, path: str) -> Path:
        p = Path(path)
        return p if p.is_absolute() else Path(self.base_dir) / p

    @property
    def state_file(self) -> Path:
        return self.resolve(self.state_path)

    @property
    def audit_file(self) -> Path:
        return self.resolve(self.audit_path)


def _check_number(name, value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number, got {type(value).__name__}")
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}, got {value}")


def validate_config(raw: dict, base_dir: str = ".") -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ConfigError(f"unknown config keys: {sorted(unknown)}")
    merged = {**DEFAULTS, **raw}

    allowed = merged["allowed_connectors"]
    if not isinstance(allowed, list) or not allowed:
        raise ConfigError("allowed_connectors must be a non-empty list")
    bad = [c for c in allowed if c not in KNOWN_CONNECTORS]
    if bad:
        raise ConfigError(f"unknown connectors in allowed_connectors: {bad}")

    _check_number("approval_ttl_hours", merged["approval_ttl_hours"], 0.01, 24 * 30)
    _check_number("max_retries", merged["max_retries"], 0, 10)
    _check_number("retry_base_seconds", merged["retry_base_seconds"], 0, 60)
    _check_number("max_payload_bytes", merged["max_payload_bytes"], 256, 10_000_000)
    if not isinstance(merged["auto_approve_low_risk"], bool):
        raise ConfigError("auto_approve_low_risk must be true or false")

    for key in ("rules", "schedules", "file_watches"):
        if not isinstance(merged[key], list):
            raise ConfigError(f"{key} must be a list")

    seen_rule_ids = set()
    for rule in merged["rules"]:
        if not isinstance(rule, dict) or not rule.get("id"):
            raise ConfigError("every rule needs an 'id'")
        if rule["id"] in seen_rule_ids:
            raise ConfigError(f"duplicate rule id: {rule['id']}")
        seen_rule_ids.add(rule["id"])
        if "actions" not in rule and not rule.get("use_planner"):
            raise ConfigError(
                f"rule {rule['id']}: give it 'actions' or set 'use_planner': true"
            )

    for sched in merged["schedules"]:
        if not isinstance(sched, dict) or not sched.get("id") or not sched.get("event_type"):
            raise ConfigError("every schedule needs 'id' and 'event_type'")
        if ("every_minutes" in sched) == ("daily_at" in sched):
            raise ConfigError(
                f"schedule {sched['id']}: set exactly one of every_minutes / daily_at"
            )
        if "every_minutes" in sched:
            _check_number("every_minutes", sched["every_minutes"], 1, 60 * 24 * 7)

    for watch in merged["file_watches"]:
        if not isinstance(watch, dict) or not watch.get("id") or not watch.get("path"):
            raise ConfigError("every file watch needs 'id' and 'path'")

    return Config(
        state_path=str(merged["state_path"]),
        audit_path=str(merged["audit_path"]),
        allowed_connectors=list(allowed),
        auto_approve_low_risk=merged["auto_approve_low_risk"],
        approval_ttl_hours=float(merged["approval_ttl_hours"]),
        max_retries=int(merged["max_retries"]),
        retry_base_seconds=float(merged["retry_base_seconds"]),
        max_payload_bytes=int(merged["max_payload_bytes"]),
        rules=merged["rules"],
        schedules=merged["schedules"],
        file_watches=merged["file_watches"],
        base_dir=base_dir,
    )


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config is not valid JSON: {exc}") from exc
    return validate_config(raw, base_dir=str(p.resolve().parent))
