import tempfile
from pathlib import Path

from personal_agent_runtime.config import validate_config
from personal_agent_runtime.runtime import Runtime

BASE_RULES = [
    {
        "id": "bug-rule",
        "when": {"source": "webhook:github", "type": "issue_opened",
                 "where": [{"field": "payload.priority", "op": "gte", "value": 3}]},
        "actions": [
            {"connector": "github", "action": "issue_draft",
             "payload": {"repo": "{{payload.repo}}", "title": "{{payload.title}}"},
             "reason": "triage"},
            {"connector": "file_note", "action": "note",
             "payload": {"title": "Noted {{payload.title}}", "body": "p{{payload.priority}}"}},
        ],
    },
    {"id": "planner-rule", "when": {"source": "webhook:inbox"}, "use_planner": True},
]

BUG_EVENT = {
    "source": "webhook:github", "type": "issue_opened",
    "payload": {"title": "OLED freezes", "repo": "me/proj", "priority": 5},
}


def make_runtime(testcase, extra_config=None, **runtime_kwargs):
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    raw = {"rules": BASE_RULES, "retry_base_seconds": 0}
    raw.update(extra_config or {})
    config = validate_config(raw, base_dir=tmp.name)
    runtime_kwargs.setdefault("sleeper", lambda seconds: None)
    return Runtime(config, **runtime_kwargs), Path(tmp.name)
