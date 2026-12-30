"""Rule matching: when does an event fire a rule, and how do action
templates get filled in from the event payload?

Condition format (all optional, combined with AND unless noted):
  {"source": "webhook:github", "type": "issue_opened",
   "where": [{"field": "payload.priority", "op": "gte", "value": 3},
             {"field": "payload.title", "op": "contains", "value": "bug"}]}
  {"any": [ <condition>, <condition> ]}   # OR instead of AND

Templates: any string in an action payload may contain {{payload.title}}
style placeholders, resolved against the event. A missing field is an
error, not an empty string — silently sending "Hi {{name}}" is worse.
"""
from __future__ import annotations

import re

from .errors import RuleError, TemplateError
from .models import Event

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.]+)\s*\}\}")
_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "contains", "exists", "in")


def lookup(event: Event, dotted: str):
    """Resolve 'payload.a.b', 'source', 'type', 'id' against an event."""
    root = {
        "source": event.source,
        "type": event.type,
        "id": event.id,
        "occurred_at": event.occurred_at,
        "payload": event.payload,
    }
    cur = root
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise TemplateError(f"event has no field '{dotted}'")
    return cur


def _check_where(event: Event, clause: dict) -> bool:
    if not isinstance(clause, dict) or "field" not in clause:
        raise RuleError(f"where clause needs a 'field': {clause!r}")
    op = clause.get("op", "eq")
    if op not in _OPS:
        raise RuleError(f"unknown operator '{op}' (use one of {_OPS})")
    try:
        actual = lookup(event, clause["field"])
    except TemplateError:
        return op == "exists" and clause.get("value") is False
    if op == "exists":
        return clause.get("value", True) is not False
    expected = clause.get("value")
    try:
        if op == "eq":
            return actual == expected
        if op == "ne":
            return actual != expected
        if op == "gt":
            return actual > expected
        if op == "gte":
            return actual >= expected
        if op == "lt":
            return actual < expected
        if op == "lte":
            return actual <= expected
        if op == "contains":
            return expected in actual
        if op == "in":
            return actual in expected
    except TypeError as exc:
        raise RuleError(
            f"cannot compare {clause['field']}={actual!r} with {op} {expected!r}"
        ) from exc
    raise RuleError(f"unhandled operator {op}")  # pragma: no cover


def condition_matches(event: Event, condition: dict | None) -> bool:
    if not condition:
        return True
    if not isinstance(condition, dict):
        raise RuleError("rule 'when' must be an object")
    if "any" in condition:
        subs = condition["any"]
        if not isinstance(subs, list) or not subs:
            raise RuleError("'any' must be a non-empty list of conditions")
        return any(condition_matches(event, sub) for sub in subs)
    if "source" in condition and condition["source"] != event.source:
        return False
    if "type" in condition and condition["type"] != event.type:
        return False
    for clause in condition.get("where", []):
        if not _check_where(event, clause):
            return False
    return True


def render_template(value, event: Event):
    """Recursively fill {{placeholders}} in strings inside dicts/lists."""
    if isinstance(value, str):
        def _sub(match):
            resolved = lookup(event, match.group(1))
            if isinstance(resolved, (dict, list)):
                raise TemplateError(
                    f"field '{match.group(1)}' is not a scalar, can't put it in text"
                )
            return str(resolved)

        return _PLACEHOLDER.sub(_sub, value)
    if isinstance(value, dict):
        return {k: render_template(v, event) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, event) for v in value]
    return value
