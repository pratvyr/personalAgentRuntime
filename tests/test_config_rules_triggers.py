import unittest
from datetime import datetime, timezone
from pathlib import Path
import tempfile

from personal_agent_runtime.config import validate_config
from personal_agent_runtime.errors import ConfigError, EventError, RuleError, TemplateError
from personal_agent_runtime.models import Event
from personal_agent_runtime.rules import condition_matches, render_template
from personal_agent_runtime.triggers import (
    check_file_watch, parse_webhook_event, schedule_due,
)


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = validate_config({})
        self.assertEqual(cfg.max_retries, 2)
        self.assertFalse(cfg.auto_approve_low_risk)

    def test_unknown_key_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config({"surprise": True})

    def test_unknown_connector_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config({"allowed_connectors": ["carrier_pigeon"]})

    def test_duplicate_rule_ids_rejected(self):
        rule = {"id": "x", "actions": []}
        with self.assertRaises(ConfigError):
            validate_config({"rules": [rule, rule]})

    def test_rule_without_actions_or_planner_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config({"rules": [{"id": "x"}]})

    def test_schedule_needs_exactly_one_timing(self):
        with self.assertRaises(ConfigError):
            validate_config({"schedules": [{"id": "s", "event_type": "e",
                                            "every_minutes": 5, "daily_at": "08:00"}]})
        with self.assertRaises(ConfigError):
            validate_config({"schedules": [{"id": "s", "event_type": "e"}]})

    def test_retry_bounds(self):
        with self.assertRaises(ConfigError):
            validate_config({"max_retries": 99})


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.event = Event(source="webhook:github", type="issue_opened",
                           payload={"priority": 4, "title": "bug in parser", "tags": ["a"]})

    def test_source_and_type_match(self):
        self.assertTrue(condition_matches(self.event, {"source": "webhook:github"}))
        self.assertFalse(condition_matches(self.event, {"source": "schedule"}))

    def test_where_operators(self):
        for op, value, expected in [
            ("gte", 4, True), ("gt", 4, False), ("eq", 4, True), ("ne", 4, False),
            ("lt", 9, True), ("lte", 4, True),
        ]:
            cond = {"where": [{"field": "payload.priority", "op": op, "value": value}]}
            self.assertEqual(condition_matches(self.event, cond), expected, op)

    def test_contains_and_in_and_exists(self):
        self.assertTrue(condition_matches(self.event, {"where": [
            {"field": "payload.title", "op": "contains", "value": "bug"}]}))
        self.assertTrue(condition_matches(self.event, {"where": [
            {"field": "payload.priority", "op": "in", "value": [1, 4]}]}))
        self.assertTrue(condition_matches(self.event, {"where": [
            {"field": "payload.missing", "op": "exists", "value": False}]}))
        self.assertFalse(condition_matches(self.event, {"where": [
            {"field": "payload.missing", "op": "eq", "value": 1}]}))

    def test_any_condition(self):
        cond = {"any": [{"type": "nope"}, {"type": "issue_opened"}]}
        self.assertTrue(condition_matches(self.event, cond))

    def test_bad_operator_and_bad_compare_raise(self):
        with self.assertRaises(RuleError):
            condition_matches(self.event, {"where": [
                {"field": "payload.priority", "op": "approx", "value": 4}]})
        with self.assertRaises(RuleError):
            condition_matches(self.event, {"where": [
                {"field": "payload.title", "op": "gt", "value": 4}]})

    def test_template_rendering(self):
        out = render_template({"t": "{{payload.title}} p{{ payload.priority }}",
                               "n": ["{{source}}"]}, self.event)
        self.assertEqual(out, {"t": "bug in parser p4", "n": ["webhook:github"]})

    def test_template_missing_field_is_error(self):
        with self.assertRaises(TemplateError):
            render_template("hi {{payload.name}}", self.event)

    def test_template_non_scalar_is_error(self):
        with self.assertRaises(TemplateError):
            render_template("{{payload.tags}}", self.event)


class TriggerTests(unittest.TestCase):
    def test_webhook_validation(self):
        event = parse_webhook_event({"source": "webhook:x", "type": "t", "payload": {"a": 1}})
        self.assertEqual(event.payload, {"a": 1})
        for bad in [{}, {"source": "s"}, {"source": "s", "type": "t", "payload": [1]},
                    {"source": "s", "type": "t", "occurred_at": "not-a-date"}, "nope"]:
            with self.assertRaises(EventError):
                parse_webhook_event(bad)

    def test_webhook_size_limit(self):
        with self.assertRaises(EventError):
            parse_webhook_event({"source": "s", "type": "t",
                                 "payload": {"blob": "x" * 500}}, max_payload_bytes=256)

    def test_interval_schedule(self):
        sched = {"id": "s", "event_type": "e", "every_minutes": 60}
        now = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
        self.assertTrue(schedule_due(sched, None, now))
        self.assertFalse(schedule_due(sched, "2026-12-30T09:30:00Z", now))
        self.assertTrue(schedule_due(sched, "2026-12-30T08:59:00Z", now))

    def test_daily_schedule(self):
        sched = {"id": "s", "event_type": "e", "daily_at": "08:00"}
        before = datetime(2026, 12, 30, 7, 0, tzinfo=timezone.utc)
        after = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
        self.assertFalse(schedule_due(sched, None, before))
        self.assertTrue(schedule_due(sched, None, after))
        self.assertFalse(schedule_due(sched, "2026-12-30T08:01:00Z", after))
        self.assertTrue(schedule_due(sched, "2026-12-29T08:01:00Z", after))

    def test_bad_daily_at(self):
        with self.assertRaises(EventError):
            schedule_due({"id": "s", "daily_at": "25:99"}, None,
                         datetime(2026, 12, 30, tzinfo=timezone.utc))

    def test_file_watch_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            watch = {"id": "notes", "path": "notes.md"}
            # first sighting = baseline, no event
            event, snap = check_file_watch(watch, None, base)
            self.assertIsNone(event)
            # file appears -> created (previous snapshot was for missing file)
            (base / "notes.md").write_text("hello")
            event, snap = check_file_watch(watch, snap, base)
            self.assertIsNotNone(event)
            self.assertEqual(event.payload["change"], "created")
            # unchanged -> nothing
            event, snap = check_file_watch(watch, snap, base)
            self.assertIsNone(event)
            # modified -> event
            (base / "notes.md").write_text("hello world, changed")
            event, snap = check_file_watch(watch, snap, base)
            self.assertEqual(event.payload["change"], "modified")
            # deleted -> event
            (base / "notes.md").unlink()
            event, snap = check_file_watch(watch, snap, base)
            self.assertEqual(event.payload["change"], "deleted")


if __name__ == "__main__":
    unittest.main()
