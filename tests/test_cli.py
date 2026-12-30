import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from personal_agent_runtime.cli import main

CONFIG = {
    "rules": [{"id": "r", "when": {"type": "issue_opened"},
               "actions": [{"connector": "file_note", "action": "note",
                            "payload": {"title": "{{payload.title}}", "body": "b"}}]}],
    "retry_base_seconds": 0,
}


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "config.json"
        self.config.write_text(json.dumps(CONFIG))
        self.event = self.dir / "event.json"
        self.event.write_text(json.dumps({
            "source": "webhook:github", "type": "issue_opened",
            "payload": {"title": "OLED freezes"}}))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--config", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def test_full_flow_ingest_pending_approve_run_outputs(self):
        code, out, _ = self.run_cli("ingest", str(self.event))
        self.assertEqual(code, 0)
        proposal_id = json.loads(out)["proposals"][0]

        code, out, _ = self.run_cli("pending")
        self.assertEqual(len(json.loads(out)), 1)

        code, out, _ = self.run_cli("run")  # nothing approved yet
        self.assertEqual(json.loads(out), [])

        code, out, _ = self.run_cli("approve", proposal_id, "--note", "ok")
        self.assertEqual(json.loads(out)["status"], "approved")

        code, out, _ = self.run_cli("run")
        self.assertEqual(json.loads(out)[0]["status"], "executed")

        code, out, _ = self.run_cli("outputs")
        outputs = json.loads(out)
        self.assertEqual(outputs[0]["title"], "OLED freezes")
        self.assertEqual(outputs[0]["mode"], "mock")

        code, out, _ = self.run_cli("status")
        self.assertEqual(json.loads(out)["connector_outputs"], 1)

    def test_reject_flow(self):
        _, out, _ = self.run_cli("ingest", str(self.event))
        proposal_id = json.loads(out)["proposals"][0]
        code, out, _ = self.run_cli("reject", proposal_id)
        self.assertEqual(json.loads(out)["status"], "rejected")
        _, out, _ = self.run_cli("run")
        self.assertEqual(json.loads(out), [])

    def test_bad_config_and_bad_event_exit_nonzero(self):
        bad = self.dir / "bad.json"
        bad.write_text("{not json")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--config", str(bad), "status"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err.getvalue())

        bad_event = self.dir / "bad-event.json"
        bad_event.write_text(json.dumps({"nope": True}))
        code, _, err = self.run_cli("ingest", str(bad_event))
        self.assertEqual(code, 1)

    def test_demo_runs(self):
        # demo uses the example-style rules; with this config it still
        # completes (bug event matches rule r) and prints all stages.
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn("approval gate", out)
        self.assertIn("nothing was sent", out)


if __name__ == "__main__":
    unittest.main()
