"""Action connectors — mock mode only.

Each connector validates a payload and produces a *draft* artifact (an email
draft, a calendar hold, a GitHub issue draft, a Notion page draft, a file
note). Nothing here talks to a network, holds credentials, scrapes, or
sends anything. The point is to prove the pipeline end-to-end offline; a
real connector would call the provider's official API with the user's own
OAuth grant and keep exactly this validate -> draft -> approve shape.

Risk levels drive the approval gate: "low" drafts may auto-approve if the
user opts in; anything that would leave the machine in a real deployment
(email/calendar/github/notion) is "high" and always needs a human yes.
"""
from __future__ import annotations

import re

from .errors import ConnectorError
from .models import iso, new_id, utcnow

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _require(payload: dict, *fields: str) -> None:
    for name in fields:
        value = payload.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ConnectorError(f"missing required field '{name}'", retryable=False)


class Connector:
    name = "base"
    risk = "high"
    actions: tuple = ()

    def execute(self, action: str, payload: dict) -> dict:
        if action not in self.actions:
            raise ConnectorError(
                f"{self.name} connector has no action '{action}' "
                f"(has: {', '.join(self.actions)})",
                retryable=False,
            )
        if not isinstance(payload, dict):
            raise ConnectorError("payload must be an object", retryable=False)
        handler = getattr(self, f"do_{action}")
        result = handler(payload)
        return {
            "id": new_id("draft"),
            "connector": self.name,
            "action": action,
            "mode": "mock",
            "created_at": iso(utcnow()),
            **result,
        }


class EmailConnector(Connector):
    name, risk, actions = "email", "high", ("draft",)

    def do_draft(self, payload):
        _require(payload, "to", "subject", "body")
        if not _EMAIL_RE.match(str(payload["to"])):
            raise ConnectorError(f"invalid email address: {payload['to']!r}", retryable=False)
        return {"kind": "email_draft", "to": payload["to"],
                "subject": payload["subject"], "body": payload["body"],
                "note": "mock draft — not sent; real version uses the mail provider's official API"}


class CalendarConnector(Connector):
    name, risk, actions = "calendar", "high", ("hold",)

    def do_hold(self, payload):
        _require(payload, "title", "starts_at", "ends_at")
        from .models import parse_iso

        try:
            start, end = parse_iso(str(payload["starts_at"])), parse_iso(str(payload["ends_at"]))
        except ValueError as exc:
            raise ConnectorError(f"bad calendar time: {exc}", retryable=False) from exc
        if end <= start:
            raise ConnectorError("ends_at must be after starts_at", retryable=False)
        return {"kind": "calendar_hold", "title": payload["title"],
                "starts_at": iso(start), "ends_at": iso(end),
                "attendees": payload.get("attendees", []),
                "note": "mock hold — no calendar was touched"}


class GitHubConnector(Connector):
    name, risk, actions = "github", "high", ("issue_draft",)

    def do_issue_draft(self, payload):
        _require(payload, "repo", "title")
        if not re.match(r"^[\w.-]+/[\w.-]+$", str(payload["repo"])):
            raise ConnectorError("repo must look like 'owner/name'", retryable=False)
        labels = payload.get("labels", [])
        if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
            raise ConnectorError("labels must be a list of strings", retryable=False)
        return {"kind": "github_issue_draft", "repo": payload["repo"],
                "title": payload["title"], "body": payload.get("body", ""),
                "labels": labels,
                "note": "mock draft — real version uses GitHub's official API/MCP"}


class NotionConnector(Connector):
    name, risk, actions = "notion", "high", ("page_draft",)

    def do_page_draft(self, payload):
        _require(payload, "title")
        blocks = payload.get("blocks", [])
        if not isinstance(blocks, list) or not all(isinstance(b, str) for b in blocks):
            raise ConnectorError("blocks must be a list of strings", retryable=False)
        return {"kind": "notion_page_draft", "title": payload["title"],
                "blocks": blocks, "parent": payload.get("parent", "inbox"),
                "note": "mock draft — real version uses Notion's official API"}


class FileNoteConnector(Connector):
    name, risk, actions = "file_note", "low", ("note",)

    def do_note(self, payload):
        _require(payload, "title", "body")
        return {"kind": "file_note", "title": payload["title"], "body": payload["body"],
                "note": "stored in agent state only; nothing written to disk by the connector"}


def default_registry() -> dict[str, Connector]:
    connectors = [EmailConnector(), CalendarConnector(), GitHubConnector(),
                  NotionConnector(), FileNoteConnector()]
    return {c.name: c for c in connectors}
