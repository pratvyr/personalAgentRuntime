"""Triggers turn the outside world into Events.

Three kinds, all simulated/offline in this version:
- schedule: every N minutes, or daily at HH:MM (UTC)
- file watch: polling snapshot (size + mtime + sha256), no OS hooks
- webhook-style: a JSON dict shaped like a webhook delivery, validated
  locally. There is no HTTP server and no signature/credential handling —
  a real deployment would put this behind the provider's official webhook
  verification, which needs secrets this project deliberately never touches.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .errors import EventError
from .models import Event, iso, parse_iso


def parse_webhook_event(raw, max_payload_bytes: int = 65536) -> Event:
    """Validate a webhook-style delivery dict into an Event."""
    if not isinstance(raw, dict):
        raise EventError("webhook event must be a JSON object")
    blob = json.dumps(raw, default=str).encode("utf-8")
    if len(blob) > max_payload_bytes:
        raise EventError(
            f"event is {len(blob)} bytes, over the {max_payload_bytes}-byte limit"
        )
    source = raw.get("source")
    etype = raw.get("type")
    if not isinstance(source, str) or not source.strip():
        raise EventError("event needs a non-empty 'source'")
    if not isinstance(etype, str) or not etype.strip():
        raise EventError("event needs a non-empty 'type'")
    payload = raw.get("payload", {})
    if not isinstance(payload, dict):
        raise EventError("event 'payload' must be an object")
    occurred = raw.get("occurred_at")
    if occurred is not None:
        try:
            occurred = iso(parse_iso(str(occurred)))
        except ValueError as exc:
            raise EventError(f"bad occurred_at: {exc}") from exc
    event = Event(source=source.strip(), type=etype.strip(), payload=payload)
    if raw.get("id"):
        event.id = str(raw["id"])
    if occurred:
        event.occurred_at = occurred
    return event


def schedule_due(schedule: dict, last_run_iso: str | None, now: datetime) -> bool:
    """Is this schedule due at `now` (timezone-aware)?"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    last = parse_iso(last_run_iso) if last_run_iso else None
    if "every_minutes" in schedule:
        if last is None:
            return True
        return now - last >= timedelta(minutes=float(schedule["every_minutes"]))
    daily_at = str(schedule["daily_at"])
    try:
        hour, minute = (int(part) for part in daily_at.split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError as exc:
        raise EventError(
            f"schedule {schedule.get('id')}: daily_at must be HH:MM, got {daily_at!r}"
        ) from exc
    todays_slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < todays_slot:
        return False
    return last is None or last < todays_slot


def schedule_event(schedule: dict, now: datetime) -> Event:
    return Event(
        source="schedule",
        type=str(schedule["event_type"]),
        payload={"schedule_id": schedule["id"], **(schedule.get("payload") or {})},
        occurred_at=iso(now),
    )


def file_snapshot(path: Path) -> dict | None:
    """Snapshot a file for change detection; None if it doesn't exist."""
    try:
        stat = path.stat()
    except OSError:
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest.hexdigest()}


def check_file_watch(watch: dict, previous: dict | None, base_dir: Path):
    """Return (event_or_None, new_snapshot). First sighting only records the
    baseline — otherwise every restart would fire 'changed' for every file."""
    path = Path(watch["path"])
    if not path.is_absolute():
        path = base_dir / path
    current = file_snapshot(path)
    if previous is None:
        # Baseline. {} means "watched, but file was missing" — distinct
        # from None ("never checked"), so a later creation still fires.
        return None, current if current is not None else {}
    if (current or {}) == previous:
        return None, previous
    change = "deleted" if current is None else ("created" if not previous else "modified")
    event = Event(
        source="file",
        type=str(watch.get("event_type", "file_changed")),
        payload={
            "watch_id": watch["id"],
            "path": str(watch["path"]),
            "change": change,
            "size": (current or {}).get("size"),
            "sha256": (current or {}).get("sha256"),
        },
    )
    return event, current if current is not None else {}
