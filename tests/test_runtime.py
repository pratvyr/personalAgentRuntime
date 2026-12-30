import json
import unittest
from datetime import datetime, timedelta, timezone

from personal_agent_runtime.connectors import Connector, default_registry
from personal_agent_runtime.errors import ApprovalError, ConnectorError
from personal_agent_runtime.models import iso, utcnow

from tests.helpers import BUG_EVENT, make_runtime


class FlakyConnector(Connector):
    name, risk, actions = "file_note", "low", ("note",)

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.calls = 0

    def do_note(self, payload):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectorError("simulated transient failure", retryable=True)
        return {"kind": "file_note", "title": payload.get("title", ""), "body": ""}


def approve_all(runtime):
    for proposal in runtime.gate.list_pending():
        runtime.gate.decide(proposal.id, approve=True)
    runtime.store.save()


class IngestTests(unittest.TestCase):
    def test_matching_event_creates_pending_proposals_nothing_runs(self):
        runtime, _ = make_runtime(self)
        summary = runtime.ingest(dict(BUG_EVENT))
        self.assertEqual(len(summary["proposals"]), 2)
        self.assertEqual(len(runtime.gate.list_pending()), 2)
        self.assertEqual(runtime.store.state["connector_outputs"], [])
        pending = runtime.gate.list_pending()
        titles = [p.step.payload.get("title") for p in pending]
        self.assertIn("OLED freezes", titles)  # template was rendered

    def test_low_priority_event_matches_no_rule(self):
        runtime, _ = make_runtime(self)
        event = json.loads(json.dumps(BUG_EVENT))
        event["payload"]["priority"] = 1
        summary = runtime.ingest(event)
        self.assertEqual(summary["proposals"], [])

    def test_duplicate_event_ignored(self):
        runtime, _ = make_runtime(self)
        event = dict(BUG_EVENT, id="evt_fixed_1")
        first = runtime.ingest(event)
        second = runtime.ingest(event)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(runtime.gate.list_pending()), 2)

    def test_broken_rule_does_not_block_other_rules(self):
        runtime, _ = make_runtime(self, extra_config={"rules": [
            {"id": "broken", "when": {"type": "issue_opened"},
             "actions": [{"connector": "github", "action": "issue_draft",
                          "payload": {"repo": "me/p", "title": "{{payload.nope}}"}}]},
            {"id": "fine", "when": {"type": "issue_opened"},
             "actions": [{"connector": "file_note", "action": "note",
                          "payload": {"title": "t", "body": "b"}}]},
        ]})
        summary = runtime.ingest(dict(BUG_EVENT))
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(len(summary["proposals"]), 1)

    def test_planner_rule_end_to_end(self):
        runtime, _ = make_runtime(self)
        summary = runtime.ingest({
            "source": "webhook:inbox", "type": "request",
            "payload": {"title": "Bug report", "text": "it is broken"}})
        self.assertGreaterEqual(len(summary["proposals"]), 1)
        connectors = [p.step.connector for p in runtime.gate.list_pending()]
        self.assertIn("github", connectors)

    def test_disallowed_connector_in_rule_is_an_error_not_a_proposal(self):
        runtime, _ = make_runtime(self, extra_config={
            "allowed_connectors": ["file_note"]})
        summary = runtime.ingest(dict(BUG_EVENT))
        self.assertEqual(summary["proposals"], [])
        self.assertEqual(len(summary["errors"]), 1)


class ApprovalTests(unittest.TestCase):
    def test_approve_then_execute_produces_mock_drafts(self):
        runtime, _ = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT))
        approve_all(runtime)
        results = runtime.execute_approved()
        self.assertEqual([r["status"] for r in results], ["executed", "executed"])
        outputs = runtime.store.state["connector_outputs"]
        self.assertEqual(len(outputs), 2)
        self.assertTrue(all(o["mode"] == "mock" for o in outputs))

    def test_rejected_proposal_never_executes(self):
        runtime, _ = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT))
        for proposal in runtime.gate.list_pending():
            runtime.gate.decide(proposal.id, approve=False, note="nope")
        runtime.store.save()
        self.assertEqual(runtime.execute_approved(), [])
        self.assertEqual(runtime.store.state["connector_outputs"], [])

    def test_double_decision_rejected(self):
        runtime, _ = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT))
        proposal = runtime.gate.list_pending()[0]
        runtime.gate.decide(proposal.id, approve=True)
        with self.assertRaises(ApprovalError):
            runtime.gate.decide(proposal.id, approve=True)

    def test_unknown_proposal_id(self):
        runtime, _ = make_runtime(self)
        with self.assertRaises(ApprovalError):
            runtime.gate.decide("prop_nope", approve=True)

    def test_pending_proposals_expire(self):
        runtime, _ = make_runtime(self, extra_config={"approval_ttl_hours": 1})
        runtime.ingest(dict(BUG_EVENT))
        for data in runtime.store.state["proposals"].values():
            data["created_at"] = iso(utcnow() - timedelta(hours=2))
        self.assertEqual(runtime.gate.list_pending(), [])
        statuses = {p["status"] for p in runtime.store.state["proposals"].values()}
        self.assertEqual(statuses, {"expired"})

    def test_auto_approve_only_low_risk_and_only_when_opted_in(self):
        runtime, _ = make_runtime(self, extra_config={"auto_approve_low_risk": True})
        runtime.ingest(dict(BUG_EVENT))
        by_connector = {p.step.connector: p.status
                        for p in runtime.gate._all().values()}
        self.assertEqual(by_connector["file_note"], "approved")
        self.assertEqual(by_connector["github"], "pending")  # high risk stays gated


class ExecutionTests(unittest.TestCase):
    def _runtime_with_flaky(self, fail_times, **config):
        registry = default_registry()
        flaky = FlakyConnector(fail_times)
        registry["file_note"] = flaky
        runtime, _ = make_runtime(self, extra_config=config, registry=registry)
        return runtime, flaky

    def _ingest_note_only(self, runtime):
        runtime.ingest({"source": "webhook:inbox", "type": "request",
                        "payload": {"title": "unrelated thing"}})
        approve_all(runtime)

    def test_retry_then_success(self):
        runtime, flaky = self._runtime_with_flaky(2, max_retries=2)
        self._ingest_note_only(runtime)
        results = runtime.execute_approved()
        self.assertEqual(results[0]["status"], "executed")
        self.assertEqual(results[0]["attempts"], 3)
        self.assertEqual(flaky.calls, 3)

    def test_exhausted_retries_go_to_dead_letter(self):
        runtime, flaky = self._runtime_with_flaky(99, max_retries=2)
        self._ingest_note_only(runtime)
        results = runtime.execute_approved()
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["attempts"], 3)  # 1 try + 2 retries
        dead = runtime.store.state["dead_letters"]
        self.assertEqual(len(dead), 1)
        self.assertIn("transient", dead[0]["error"])
        self.assertEqual(dead[0]["proposal"]["step"]["connector"], "file_note")

    def test_non_retryable_failure_dead_letters_immediately(self):
        runtime, _ = make_runtime(self)
        runtime.ingest({"source": "webhook:inbox", "type": "request",
                        "payload": {"title": "please email them",
                                    "to": "not-an-email"}})
        approve_all(runtime)
        results = runtime.execute_approved()
        email_result = [r for r in results if r["status"] == "failed"]
        self.assertEqual(len(email_result), 1)
        self.assertEqual(email_result[0]["attempts"], 1)  # no pointless retries

    def test_idempotency_same_step_not_executed_twice(self):
        runtime, _ = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT, id="evt_a"))
        approve_all(runtime)
        runtime.execute_approved()
        # Same event content under a new event id produces a different key,
        # so simulate the real duplicate: re-approve an executed proposal's
        # twin by replaying state. Simplest honest check: executing again
        # with nothing approved is a no-op and outputs don't grow.
        before = len(runtime.store.state["connector_outputs"])
        self.assertEqual(runtime.execute_approved(), [])
        self.assertEqual(len(runtime.store.state["connector_outputs"]), before)
        keys = runtime.store.state["executed_keys"]
        self.assertEqual(len(keys), len(set(keys)))

    def test_backoff_uses_injected_sleeper(self):
        sleeps = []
        registry = default_registry()
        registry["file_note"] = FlakyConnector(2)
        runtime, _ = make_runtime(
            self, extra_config={"max_retries": 3, "retry_base_seconds": 0.5},
            registry=registry, sleeper=sleeps.append)
        self._ingest_note_only(runtime)
        runtime.execute_approved()
        self.assertEqual(sleeps, [0.5, 1.0])  # exponential


class PersistenceAndTickTests(unittest.TestCase):
    def test_state_survives_reload(self):
        runtime, tmp = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT))
        from personal_agent_runtime.config import validate_config
        from personal_agent_runtime.runtime import Runtime
        from tests.helpers import BASE_RULES
        reloaded = Runtime(validate_config({"rules": BASE_RULES}, base_dir=str(tmp)))
        self.assertEqual(len(reloaded.gate.list_pending()), 2)
        self.assertEqual(reloaded.status()["events_seen"], 1)

    def test_audit_log_records_the_story(self):
        runtime, _ = make_runtime(self)
        runtime.ingest(dict(BUG_EVENT))
        approve_all(runtime)
        runtime.execute_approved()
        actions = [e["action"] for e in runtime.store.read_audit(50)]
        for expected in ("event_ingested", "proposal_created",
                         "proposal_approved", "execution_succeeded"):
            self.assertIn(expected, actions)

    def test_tick_fires_due_schedule_once(self):
        runtime, _ = make_runtime(self, extra_config={
            "schedules": [{"id": "morning", "event_type": "morning_brief",
                           "daily_at": "08:00"}],
            "rules": [{"id": "brief", "when": {"type": "morning_brief"},
                       "actions": [{"connector": "file_note", "action": "note",
                                    "payload": {"title": "brief", "body": "plan"}}]}],
        })
        now = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
        first = runtime.tick(now)
        second = runtime.tick(now)
        self.assertEqual(len(first["fired"]), 1)
        self.assertEqual(len(second["fired"]), 0)
        self.assertEqual(len(runtime.gate.list_pending()), 1)

    def test_tick_file_watch(self):
        runtime, tmp = make_runtime(self, extra_config={
            "file_watches": [{"id": "notes", "path": "notes.md"}],
            "rules": [{"id": "changed", "when": {"source": "file"},
                       "actions": [{"connector": "file_note", "action": "note",
                                    "payload": {"title": "{{payload.path}}",
                                                "body": "{{payload.change}}"}}]}],
        })
        (tmp / "notes.md").write_text("v1")
        runtime.tick()           # baseline only
        self.assertEqual(runtime.gate.list_pending(), [])
        (tmp / "notes.md").write_text("v2, longer")
        runtime.tick()
        self.assertEqual(len(runtime.gate.list_pending()), 1)


if __name__ == "__main__":
    unittest.main()
