"""The approval gate: proposals wait here until a human says yes/no.

Expiry matters — an approval clicked three weeks later for a stale draft
is how agents do embarrassing things, so pending proposals expire after
the configured TTL and must be re-proposed by a fresh event.
"""
from __future__ import annotations

from datetime import timedelta

from .errors import ApprovalError
from .models import Proposal, iso, parse_iso, utcnow


class ApprovalGate:
    def __init__(self, store, ttl_hours: float):
        self.store = store
        self.ttl = timedelta(hours=ttl_hours)

    def _all(self) -> dict[str, Proposal]:
        return {
            pid: Proposal.from_dict(data)
            for pid, data in self.store.state["proposals"].items()
        }

    def _save_one(self, proposal: Proposal) -> None:
        self.store.state["proposals"][proposal.id] = proposal.to_dict()

    def add(self, proposal: Proposal) -> Proposal:
        self._save_one(proposal)
        return proposal

    def get(self, proposal_id: str) -> Proposal:
        data = self.store.state["proposals"].get(proposal_id)
        if data is None:
            raise ApprovalError(f"no proposal with id {proposal_id}")
        return Proposal.from_dict(data)

    def expire_stale(self, now=None) -> list[str]:
        now = now or utcnow()
        expired = []
        for proposal in self._all().values():
            if proposal.status != "pending":
                continue
            if parse_iso(proposal.created_at) + self.ttl < now:
                proposal.status = "expired"
                proposal.decided_at = iso(now)
                proposal.decision_note = "expired waiting for approval"
                self._save_one(proposal)
                expired.append(proposal.id)
                self.store.audit("proposal_expired", proposal_id=proposal.id)
        return expired

    def list_pending(self) -> list[Proposal]:
        self.expire_stale()
        pending = [p for p in self._all().values() if p.status == "pending"]
        return sorted(pending, key=lambda p: p.created_at)

    def decide(self, proposal_id: str, approve: bool, by: str = "user", note: str = "") -> Proposal:
        self.expire_stale()
        proposal = self.get(proposal_id)
        if proposal.status != "pending":
            raise ApprovalError(
                f"proposal {proposal_id} is already {proposal.status}; can't decide again"
            )
        proposal.status = "approved" if approve else "rejected"
        proposal.decided_at = iso(utcnow())
        proposal.decided_by = by
        proposal.decision_note = note
        self._save_one(proposal)
        self.store.audit(
            "proposal_approved" if approve else "proposal_rejected",
            proposal_id=proposal.id, by=by, note=note,
            connector=proposal.step.connector, connector_action=proposal.step.action,
        )
        return proposal

    def mark(self, proposal: Proposal, status: str) -> None:
        proposal.status = status
        self._save_one(proposal)

    def approved(self) -> list[Proposal]:
        ready = [p for p in self._all().values() if p.status == "approved"]
        return sorted(ready, key=lambda p: p.created_at)
