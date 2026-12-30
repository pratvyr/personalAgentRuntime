# personal-agent-runtime

I keep seeing "AI agents" that can chat but can't actually *do* anything in
my apps — and the ones that can do things usually want to run unsupervised,
which I don't trust. So I built the middle layer I actually wanted: a small
runtime where events come in, rules (or a planner) propose actions across
apps, **I approve them**, and only then do connectors run.

Everything here is offline and mock-mode on purpose. The connectors produce
drafts (email draft, calendar hold, GitHub issue draft, Notion page draft,
file note) instead of touching real accounts, and the "LLM planner" is a
deterministic keyword mock behind a clean interface. That way the whole
pipeline — triggers, rules, approval gate, retries, dead-letter queue,
audit log — is testable end-to-end with zero API keys and zero risk. Real
connectors would call each provider's official API with my own OAuth grant
and keep exactly this shape. No scraping, no spam, no credential handling
anywhere in this codebase.

Pure Python standard library. No dependencies.

## How it works

```
event ──► rules ──► proposals ──► approval gate ──► connectors (mock drafts)
  ▲          │            ▲              │
schedule     └── planner ─┘        approve / reject / expire
file watch   (mock LLM)                  │
webhook-style JSON              retries + backoff ──► dead-letter queue
                                audit log (JSONL) records everything
```

- **Triggers** (`triggers.py`) — schedules (every N minutes or daily at
  HH:MM UTC), file watches (polling snapshot: size + mtime + sha256), and
  webhook-style event JSON validated locally. There's no HTTP server; a real
  deployment would verify provider webhook signatures before handing events
  to this runtime.
- **Rules** (`rules.py`) — match on source/type plus `where` clauses
  (`eq ne gt gte lt lte contains in exists`, or `any` for OR). Action
  payloads support `{{payload.title}}` templates; a missing field is an
  error, not a silently broken message.
- **Planner** (`planner.py`) — a `Planner` protocol. `MockPlanner` does
  keyword matching offline. Swap in Claude/another LLM via its official API
  later; the runtime validates every proposed step against the connector
  allowlist either way, because model output is a suggestion, not an
  instruction.
- **Approval gate** (`approvals.py`) — proposals wait as `pending` until a
  human approves/rejects. Stale ones expire (default 48h) so you can't
  accidentally approve a three-week-old draft. Low-risk drafts can
  auto-approve only if you explicitly opt in; anything that would leave the
  machine in a real deployment always needs a yes.
- **Execution** (`runtime.py`) — idempotency keys stop double execution,
  retryable failures retry with exponential backoff, exhausted or
  non-retryable failures land in a dead-letter queue with the full proposal
  attached instead of vanishing.
- **State + audit** (`store.py`) — one JSON state file (atomic writes) and
  an append-only JSONL audit log. Boring on purpose: I can open both and
  read exactly what the agent did and why.

## Try it

```bash
# end-to-end demo (uses a scratch copy so state files don't pollute the repo)
mkdir -p /tmp/par-demo
cp examples/config.example.json /tmp/par-demo/config.json
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json demo

# or drive it yourself
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json ingest examples/events/inbox-request.json
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json pending
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json approve <proposal_id> --note "looks right"
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json run
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json outputs
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json tick     # schedules + file watches
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json status
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json audit
python3 -m personal_agent_runtime --config /tmp/par-demo/config.json dead-letters
```

Config lives in `examples/config.example.json` — rules, schedules, file
watches, connector allowlist, approval TTL, retry settings. Unknown keys
and bad values fail loudly at startup.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```

57 tests: config validation, rule operators/templates, trigger timing and
file-watch lifecycle, connector payload validation, planner allowlist
enforcement, approval/expiry/auto-approve rules, retry + backoff +
dead-letter behaviour, persistence across reload, audit contents, and the
full CLI flow.

## Honest limitations

- **Mock mode only.** No real email/calendar/GitHub/Notion calls happen.
  That's the design for v1, but it means this proves the pipeline, not any
  provider integration.
- **The planner is keyword matching**, not an LLM. It's there to prove the
  interface and the validation/approval path a real planner would go
  through.
- **No daemon.** `tick` runs once; you'd call it from cron/systemd. File
  watching is polling, not OS notifications.
- **Single-user, single-process.** State is one JSON file with no locking —
  fine for a personal tool, wrong for anything concurrent.
- **Schedules are UTC** and there's no missed-run catch-up beyond "due if
  the last run was before today's slot".
- Approval is CLI-only. A real version wants a proper review UI (that's
  kind of the whole point of the gate).

## Where I'd take it next

1. One real connector end-to-end via an official API (GitHub issue creation
   through its API/MCP is the natural first one), still draft-first.
2. A real LLM planner behind the same protocol, with the allowlist +
   approval gate unchanged.
3. A tiny local web UI for the approval queue.
4. Per-connector rate limits and a proper scheduler loop.

## Layout

```
personal_agent_runtime/
  config.py      config loading + validation
  models.py      Event / PlanStep / Proposal
  triggers.py    schedule, file watch, webhook-style events
  rules.py       condition matching + {{templates}}
  planner.py     Planner protocol + offline MockPlanner
  connectors.py  mock email/calendar/github/notion/file-note drafts
  approvals.py   the approval gate (pending/approve/reject/expire)
  runtime.py     the engine: ingest -> propose -> approve -> execute
  store.py       JSON state (atomic) + JSONL audit log
  cli.py         command line interface
examples/        sample config + events
tests/           unittest suite
```
