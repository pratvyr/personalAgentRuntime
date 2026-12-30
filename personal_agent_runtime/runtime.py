"""The engine: event -> rules -> (planner) -> proposals -> approval -> execute.

Execution is where the safety properties live:
- only approved proposals run (or low-risk ones, if the user opted in)
- idempotency keys stop the same step executing twice
- retryable connector failures retry with exponential backoff
- exhausted/non-retryable failures land in the dead-letter queue with the
  full proposal attached, instead of vanishing
- every transition is written to the audit log
"""
from __future__ import annotations

import time
from pathlib import Path

from .approvals import ApprovalGate
from .config import Config
from .connectors import default_registry
from .errors import AgentRuntimeError, ConnectorError, RuleError
from .models import Event, PlanStep, Proposal, iso, utcnow
from .planner import MockPlanner, validate_plan
from .rules import condition_matches, render_template
from .store import StateStore
from .triggers import check_file_watch, parse_webhook_event, schedule_due, schedule_event


class Runtime:
    def __init__(self, config: Config, planner=None, registry=None, sleeper=time.sleep):
        self.config = config
        self.store = StateStore(config.state_file, config.audit_file)
        self.gate = ApprovalGate(self.store, config.approval_ttl_hours)
        self.planner = planner or MockPlanner()
        self.registry = registry or default_registry()
        self.sleeper = sleeper  # injectable so tests don't actually sleep

    # -- ingestion ---------------------------------------------------------
    def ingest(self, raw_event) -> dict:
        """Accept an Event or a webhook-style dict. Returns a summary."""
        event = (
            raw_event if isinstance(raw_event, Event)
            else parse_webhook_event(raw_event, self.config.max_payload_bytes)
        )
        state = self.store.state
        if event.id in state["seen_event_ids"]:
            self.store.audit("event_duplicate_ignored", event_id=event.id)
            return {"event_id": event.id, "duplicate": True, "proposals": []}
        state["seen_event_ids"].append(event.id)
        self.store.audit("event_ingested", event_id=event.id,
                         source=event.source, type=event.type)

        proposals, errors = [], []
        for rule in self.config.rules:
            try:
                if not condition_matches(event, rule.get("when")):
                    continue
                steps = self._steps_for_rule(rule, event)
            except AgentRuntimeError as exc:
                # One broken rule shouldn't take down the whole ingest.
                errors.append({"rule_id": rule.get("id"), "error": str(exc)})
                self.store.audit("rule_error", rule_id=rule.get("id"), error=str(exc),
                                 event_id=event.id)
                continue
            for step in steps:
                proposal = Proposal(event_id=event.id, rule_id=rule["id"], step=step)
                connector = self.registry.get(step.connector)
                auto = (
                    self.config.auto_approve_low_risk
                    and connector is not None
                    and connector.risk == "low"
                )
                if auto:
                    proposal.status = "approved"
                    proposal.decided_by = "auto-approve-low-risk"
                    proposal.decided_at = iso(utcnow())
                self.gate.add(proposal)
                proposals.append(proposal.id)
                self.store.audit(
                    "proposal_created", proposal_id=proposal.id, rule_id=rule["id"],
                    connector=step.connector, connector_action=step.action,
                    auto_approved=auto, reason=step.reason,
                )
        self.store.save()
        return {"event_id": event.id, "duplicate": False,
                "proposals": proposals, "errors": errors}

    def _steps_for_rule(self, rule: dict, event: Event) -> list[PlanStep]:
        if rule.get("use_planner"):
            raw_steps = self.planner.plan(event, {"rule_id": rule["id"]})
            steps = validate_plan(raw_steps, self.config.allowed_connectors)
            return [
                PlanStep(s.connector, s.action, render_template(s.payload, event), s.reason)
                for s in steps
            ]
        steps = []
        for raw in rule.get("actions", []):
            step = PlanStep.from_dict(raw)
            if step.connector not in self.config.allowed_connectors:
                raise RuleError(
                    f"rule {rule['id']} uses connector '{step.connector}', "
                    "which is not in allowed_connectors"
                )
            if not step.action:
                raise RuleError(f"rule {rule['id']} has an action with no 'action' name")
            step.payload = render_template(step.payload, event)
            steps.append(step)
        if not steps:
            raise RuleError(f"rule {rule['id']} matched but produced no actions")
        return steps

    # -- triggers ----------------------------------------------------------
    def tick(self, now=None) -> dict:
        """Run due schedules + file watches once. (A real deployment would
        call this from cron/systemd; this project stays a library + CLI.)"""
        now = now or utcnow()
        fired = []
        state = self.store.state
        for schedule in self.config.schedules:
            last = state["schedule_last_run"].get(schedule["id"])
            if schedule_due(schedule, last, now):
                state["schedule_last_run"][schedule["id"]] = iso(now)
                self.store.save()
                fired.append(self.ingest(schedule_event(schedule, now)))
        for watch in self.config.file_watches:
            previous = state["file_snapshots"].get(watch["id"])
            event, snapshot = check_file_watch(
                watch, previous, Path(self.config.base_dir)
            )
            state["file_snapshots"][watch["id"]] = snapshot
            self.store.save()
            if event is not None:
                fired.append(self.ingest(event))
        self.gate.expire_stale(now)
        self.store.save()
        return {"fired": fired}

    # -- execution ---------------------------------------------------------
    def execute_approved(self) -> list[dict]:
        results = [self._execute(p) for p in self.gate.approved()]
        self.store.save()
        return results

    def _execute(self, proposal: Proposal) -> dict:
        state = self.store.state
        key = proposal.idempotency_key
        if key in state["executed_keys"]:
            self.gate.mark(proposal, "executed")
            self.store.audit("execution_skipped_duplicate",
                             proposal_id=proposal.id, idempotency_key=key)
            return {"proposal_id": proposal.id, "status": "skipped_duplicate"}

        connector = self.registry.get(proposal.step.connector)
        attempts = 0
        last_error = None
        while attempts <= self.config.max_retries:
            attempts += 1
            try:
                if connector is None:
                    raise ConnectorError(
                        f"no connector registered for '{proposal.step.connector}'",
                        retryable=False,
                    )
                output = connector.execute(proposal.step.action, proposal.step.payload)
            except ConnectorError as exc:
                last_error = exc
                self.store.audit("execution_attempt_failed",
                                 proposal_id=proposal.id, attempt=attempts,
                                 error=str(exc), retryable=exc.retryable)
                if not exc.retryable or attempts > self.config.max_retries:
                    break
                backoff = self.config.retry_base_seconds * (2 ** (attempts - 1))
                if backoff:
                    self.sleeper(backoff)
                continue

            state["executed_keys"].append(key)
            state["connector_outputs"].append(
                {"proposal_id": proposal.id, "idempotency_key": key, **output}
            )
            record = {"proposal_id": proposal.id, "status": "executed",
                      "attempts": attempts, "output_id": output["id"],
                      "at": iso(utcnow())}
            state["executions"].append(record)
            self.gate.mark(proposal, "executed")
            self.store.audit("execution_succeeded", proposal_id=proposal.id,
                             attempts=attempts, output_id=output["id"],
                             connector=proposal.step.connector)
            return record

        record = {"proposal_id": proposal.id, "status": "failed",
                  "attempts": attempts, "error": str(last_error), "at": iso(utcnow())}
        state["executions"].append(record)
        state["dead_letters"].append(
            {"proposal": proposal.to_dict(), "error": str(last_error),
             "attempts": attempts, "at": iso(utcnow())}
        )
        self.gate.mark(proposal, "failed")
        self.store.audit("execution_dead_lettered", proposal_id=proposal.id,
                         attempts=attempts, error=str(last_error))
        return record

    # -- status ------------------------------------------------------------
    def status(self) -> dict:
        state = self.store.state
        by_status: dict[str, int] = {}
        for proposal in state["proposals"].values():
            by_status[proposal["status"]] = by_status.get(proposal["status"], 0) + 1
        return {
            "proposals_by_status": by_status,
            "executions": len(state["executions"]),
            "connector_outputs": len(state["connector_outputs"]),
            "dead_letters": len(state["dead_letters"]),
            "events_seen": len(state["seen_event_ids"]),
        }
