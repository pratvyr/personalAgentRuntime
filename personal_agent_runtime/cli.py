"""Command line interface.

  python -m personal_agent_runtime --config examples/config.example.json demo
  python -m personal_agent_runtime --config config.json ingest event.json
  python -m personal_agent_runtime --config config.json tick
  python -m personal_agent_runtime --config config.json pending
  python -m personal_agent_runtime --config config.json approve <id> [--note ...]
  python -m personal_agent_runtime --config config.json reject  <id>
  python -m personal_agent_runtime --config config.json run
  python -m personal_agent_runtime --config config.json status|audit|dead-letters|outputs
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .errors import AgentRuntimeError
from .runtime import Runtime


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personal-agent-runtime",
        description="Approval-gated personal workflow automator (mock connectors, offline).",
    )
    parser.add_argument("--config", required=True, help="path to config JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="ingest a webhook-style event JSON file")
    ingest.add_argument("event_file")
    sub.add_parser("tick", help="run due schedules and file watches once")
    sub.add_parser("pending", help="list proposals waiting for approval")
    for name in ("approve", "reject"):
        cmd = sub.add_parser(name, help=f"{name} a pending proposal")
        cmd.add_argument("proposal_id")
        cmd.add_argument("--note", default="")
    sub.add_parser("run", help="execute all approved proposals (mock connectors)")
    sub.add_parser("status", help="counts by status")
    audit = sub.add_parser("audit", help="show recent audit log entries")
    audit.add_argument("--limit", type=int, default=20)
    sub.add_parser("dead-letters", help="proposals that exhausted retries")
    sub.add_parser("outputs", help="mock drafts produced so far")
    sub.add_parser("demo", help="end-to-end demo with a sample bug event")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        runtime = Runtime(load_config(args.config))
        if args.command == "ingest":
            raw = json.loads(Path(args.event_file).read_text(encoding="utf-8"))
            _print(runtime.ingest(raw))
        elif args.command == "tick":
            _print(runtime.tick())
        elif args.command == "pending":
            _print([p.to_dict() for p in runtime.gate.list_pending()])
        elif args.command in ("approve", "reject"):
            proposal = runtime.gate.decide(
                args.proposal_id, approve=args.command == "approve", note=args.note
            )
            runtime.store.save()
            _print(proposal.to_dict())
        elif args.command == "run":
            _print(runtime.execute_approved())
        elif args.command == "status":
            _print(runtime.status())
        elif args.command == "audit":
            _print(runtime.store.read_audit(args.limit))
        elif args.command == "dead-letters":
            _print(runtime.store.state["dead_letters"])
        elif args.command == "outputs":
            _print(runtime.store.state["connector_outputs"])
        elif args.command == "demo":
            return _demo(runtime)
    except (AgentRuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _demo(runtime: Runtime) -> int:
    print("== 1. Ingest a simulated webhook event (a bug report) ==")
    summary = runtime.ingest({
        "source": "webhook:github", "type": "issue_opened",
        "payload": {"title": "Sensor reading drops to zero",
                    "text": "Bug: OLED shows 0 after ~10 minutes.",
                    "repo": "me/my-project", "priority": 4},
    })
    _print(summary)
    print("\n== 2. Proposals waiting at the approval gate (nothing has run) ==")
    pending = runtime.gate.list_pending()
    _print([{"id": p.id, "connector": p.step.connector, "action": p.step.action,
             "reason": p.step.reason} for p in pending])
    print("\n== 3. Human approves each one (in real use: the approve command) ==")
    for proposal in pending:
        runtime.gate.decide(proposal.id, approve=True, by="demo", note="looks right")
        print(f"approved {proposal.id}")
    runtime.store.save()
    print("\n== 4. Execute approved proposals against mock connectors ==")
    _print(runtime.execute_approved())
    print("\n== 5. Mock drafts produced (nothing was sent anywhere) ==")
    _print(runtime.store.state["connector_outputs"])
    print("\n== 6. Status ==")
    _print(runtime.status())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
