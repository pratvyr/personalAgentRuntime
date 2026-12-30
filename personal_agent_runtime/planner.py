"""LLM planner interface + an offline mock planner.

The runtime only depends on the Planner protocol: given an event and a
small context, return a list of PlanSteps. In a real deployment you'd
implement this with Claude/another LLM behind its official API, asking it
for JSON steps constrained to the connector allowlist — and the runtime
would still validate every step and gate it behind approval, because a
model's output is a suggestion, not an instruction.

MockPlanner is deterministic keyword matching so the whole system runs and
tests offline with zero API keys. It is honest about being dumb.
"""
from __future__ import annotations

from typing import Protocol

from .errors import PlannerError
from .models import Event, PlanStep


class Planner(Protocol):
    def plan(self, event: Event, context: dict) -> list[PlanStep]:
        ...


def validate_plan(steps, allowed_connectors) -> list[PlanStep]:
    """Never trust planner output: shape + allowlist check before proposals."""
    if not isinstance(steps, list):
        raise PlannerError("planner must return a list of steps")
    if len(steps) > 20:
        raise PlannerError(f"planner returned {len(steps)} steps; cap is 20")
    checked = []
    for raw in steps:
        step = raw if isinstance(raw, PlanStep) else PlanStep.from_dict(raw)
        if step.connector not in allowed_connectors:
            raise PlannerError(
                f"planner proposed connector '{step.connector}', "
                f"which is not in the allowlist {sorted(allowed_connectors)}"
            )
        if not step.action:
            raise PlannerError("plan step is missing an action")
        if not isinstance(step.payload, dict):
            raise PlannerError("plan step payload must be an object")
        checked.append(step)
    return checked


class MockPlanner:
    """Keyword rules over event type + payload text. Offline, deterministic."""

    def plan(self, event: Event, context: dict) -> list[PlanStep]:
        text = " ".join(
            [event.type, str(event.payload.get("title", "")),
             str(event.payload.get("text", "")), str(event.payload.get("summary", ""))]
        ).lower()
        title = str(event.payload.get("title") or event.type.replace("_", " "))
        steps: list[PlanStep] = []

        if any(word in text for word in ("bug", "issue", "broken", "error")):
            steps.append(PlanStep(
                connector="github", action="issue_draft",
                payload={
                    "repo": event.payload.get("repo", "me/my-project"),
                    "title": f"[agent] {title}",
                    "body": str(event.payload.get("text", "Filed from an agent event.")),
                    "labels": ["agent-draft"],
                },
                reason="event looks like a bug/issue report",
            ))
        if any(word in text for word in ("meeting", "call", "standup", "sync")):
            steps.append(PlanStep(
                connector="calendar", action="hold",
                payload={
                    "title": title,
                    "starts_at": event.payload.get("starts_at", "2026-12-31T10:00:00Z"),
                    "ends_at": event.payload.get("ends_at", "2026-12-31T10:30:00Z"),
                    "attendees": event.payload.get("attendees", []),
                },
                reason="event mentions a meeting/call",
            ))
        if any(word in text for word in ("email", "mail", "reply", "follow up", "follow-up")):
            steps.append(PlanStep(
                connector="email", action="draft",
                payload={
                    "to": event.payload.get("to", "someone@example.com"),
                    "subject": f"Re: {title}",
                    "body": str(event.payload.get("text", "Draft prepared by the agent.")),
                },
                reason="event asks for an email/reply",
            ))
        if any(word in text for word in ("note", "doc", "write up", "summary", "research")):
            steps.append(PlanStep(
                connector="notion", action="page_draft",
                payload={"title": title,
                         "blocks": [str(event.payload.get("text", "Agent note."))]},
                reason="event looks like something to write up",
            ))
        if not steps:
            steps.append(PlanStep(
                connector="file_note", action="note",
                payload={"title": f"Event: {title}",
                         "body": f"No keyword matched; logged {event.source}/{event.type}."},
                reason="fallback: keep a note so nothing is silently dropped",
            ))
        return steps
