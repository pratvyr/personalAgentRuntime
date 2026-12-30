# Report — personal-agent-runtime (2026-12-30)

## What I built

A personal workflow automator / multi-app agent runtime in pure-stdlib
Python. Events arrive from three trigger types (schedule, file watch,
webhook-style JSON), match rules, and become action proposals — either from
the rule's own templated actions or from a planner (offline mock LLM behind
a `Planner` protocol). Proposals sit at an approval gate until a human
approves or rejects them; approved ones execute against mock connectors
(email draft, calendar hold, GitHub issue draft, Notion page draft, file
note) with idempotency keys, exponential-backoff retries, and a dead-letter
queue. State persists in one JSON file (atomic writes); every transition is
appended to a JSONL audit log. CLI covers ingest / tick / pending /
approve / reject / run / status / audit / dead-letters / outputs / demo.

Design intent: the interesting problem with agents that act across apps
isn't generating actions, it's *trusting* them. So the approval gate,
allowlist validation of planner output, proposal expiry, and audit log are
the core of the project, and connectors are draft-only mocks. A real
version would use each provider's official API with the user's own OAuth
grant — no scraping, no spam, no credential handling.

## Verification (actually run, 2026-12-30)

- `python3 -m unittest discover -s tests -t .` — **57 tests, all passing**
  (~0.1s). Covers config validation, rule operators + templates, schedule
  due-logic, file-watch create/modify/delete lifecycle, connector payload
  validation, planner allowlist/caps, approval + rejection + expiry +
  low-risk-only auto-approve, retry-then-succeed, dead-letter on exhausted
  and on non-retryable failures, backoff timing via injected sleeper,
  duplicate-event handling, state reload, audit contents, tick behaviour,
  and the full CLI flow including the demo.
- Demo run against `examples/config.example.json`: a simulated GitHub bug
  event produced 2 proposals (GitHub issue draft + file note), both waited
  at the gate, were approved, executed in 1 attempt each, and produced 2
  mock drafts. Ingesting `examples/events/inbox-request.json` routed
  through the mock planner and produced pending email + Notion drafts.
  Nothing was sent anywhere — connectors are mocks by design.
- Two bugs were caught by the tests during development and fixed: an audit
  log parameter name clash (`action` detail overwriting the audit action),
  and file-watch baseline handling (a file created after watching started
  wasn't firing). Both have regression coverage in the suite.

## Honest limitations

- Mock mode only: no real provider APIs are called, so no integration is
  proven — only the pipeline around one.
- The planner is deterministic keyword matching, not an LLM.
- No daemon/scheduler loop (`tick` is one-shot, meant for cron), polling
  file watches, UTC-only schedules.
- Single-process JSON state with no locking; CLI-only approval UI.

## Next steps I'd actually do

1. One real official-API connector (GitHub issue creation) behind the same
   draft → approve → execute path.
2. Real LLM planner behind the existing protocol, allowlist unchanged.
3. Small local web UI for reviewing the approval queue.
