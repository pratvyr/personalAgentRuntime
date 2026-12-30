import unittest

from personal_agent_runtime.connectors import default_registry
from personal_agent_runtime.errors import ConnectorError, PlannerError
from personal_agent_runtime.models import Event, PlanStep
from personal_agent_runtime.planner import MockPlanner, validate_plan


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.registry = default_registry()

    def test_all_connectors_are_mock_and_draft_only(self):
        cases = [
            ("email", "draft", {"to": "a@example.com", "subject": "s", "body": "b"}),
            ("calendar", "hold", {"title": "t", "starts_at": "2026-12-31T10:00:00Z",
                                  "ends_at": "2026-12-31T10:30:00Z"}),
            ("github", "issue_draft", {"repo": "me/proj", "title": "t"}),
            ("notion", "page_draft", {"title": "t", "blocks": ["x"]}),
            ("file_note", "note", {"title": "t", "body": "b"}),
        ]
        for name, action, payload in cases:
            out = self.registry[name].execute(action, payload)
            self.assertEqual(out["mode"], "mock", name)
            self.assertEqual(out["connector"], name)

    def test_risk_levels(self):
        self.assertEqual(self.registry["file_note"].risk, "low")
        for name in ("email", "calendar", "github", "notion"):
            self.assertEqual(self.registry[name].risk, "high")

    def test_unknown_action_not_retryable(self):
        with self.assertRaises(ConnectorError) as ctx:
            self.registry["email"].execute("send", {})
        self.assertFalse(ctx.exception.retryable)

    def test_email_validation(self):
        for payload in [{"to": "not-an-email", "subject": "s", "body": "b"},
                        {"subject": "s", "body": "b"}]:
            with self.assertRaises(ConnectorError):
                self.registry["email"].execute("draft", payload)

    def test_calendar_validation(self):
        with self.assertRaises(ConnectorError):  # ends before starts
            self.registry["calendar"].execute("hold", {
                "title": "t", "starts_at": "2026-12-31T11:00:00Z",
                "ends_at": "2026-12-31T10:00:00Z"})
        with self.assertRaises(ConnectorError):  # garbage time
            self.registry["calendar"].execute("hold", {
                "title": "t", "starts_at": "tomorrow-ish",
                "ends_at": "2026-12-31T10:00:00Z"})

    def test_github_and_notion_validation(self):
        with self.assertRaises(ConnectorError):
            self.registry["github"].execute("issue_draft", {"repo": "noslash", "title": "t"})
        with self.assertRaises(ConnectorError):
            self.registry["github"].execute("issue_draft",
                                            {"repo": "me/p", "title": "t", "labels": "bug"})
        with self.assertRaises(ConnectorError):
            self.registry["notion"].execute("page_draft", {"title": "t", "blocks": [1]})


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.planner = MockPlanner()

    def plan_for(self, title, text="", **payload):
        event = Event(source="webhook:inbox", type="request",
                      payload={"title": title, "text": text, **payload})
        return self.planner.plan(event, {})

    def test_bug_goes_to_github_draft(self):
        steps = self.plan_for("Bug in sensor code")
        self.assertEqual(steps[0].connector, "github")

    def test_meeting_and_email_and_note(self):
        steps = self.plan_for("Team meeting", "please email the summary note after")
        connectors = [s.connector for s in steps]
        self.assertIn("calendar", connectors)
        self.assertIn("email", connectors)
        self.assertIn("notion", connectors)

    def test_fallback_is_a_note_not_silence(self):
        steps = self.plan_for("Something entirely unrelated")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].connector, "file_note")

    def test_validate_plan_allowlist(self):
        steps = [PlanStep(connector="email", action="draft", payload={})]
        with self.assertRaises(PlannerError):
            validate_plan(steps, ["file_note"])
        self.assertEqual(validate_plan(steps, ["email"]), steps)

    def test_validate_plan_caps_and_shape(self):
        with self.assertRaises(PlannerError):
            validate_plan([PlanStep("email", "draft", {})] * 21, ["email"])
        with self.assertRaises(PlannerError):
            validate_plan("not a list", ["email"])
        with self.assertRaises(PlannerError):
            validate_plan([{"connector": "email", "action": "", "payload": {}}], ["email"])


if __name__ == "__main__":
    unittest.main()
