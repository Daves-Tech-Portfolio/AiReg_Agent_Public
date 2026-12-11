import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aireg_agent.evidence import FixtureIndex, READ_TOOL
from aireg_agent.service import CHECKPOINT_TTL, RunError, local_runs

OWNER = "local-fixture-owner-" + "a" * 40
OTHER = "local-fixture-owner-" + "b" * 40


class ResearchRunTests(unittest.TestCase):
    def setUp(self):
        store = TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.path = Path(store.name) / "checkpoints.sqlite"

    def cli(self, *args, owner=OWNER, expected=0):
        result = subprocess.run(
            [sys.executable, "-m", "aireg_agent", "--db", str(self.path), *args],
            env={**{key: value for key, value in os.environ.items()
                    if not key.startswith(("OTEL_", "AIREG_AGENT_OTEL_"))},
                 "AIREG_AGENT_OWNER_TOKEN": owner},
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, expected, result.stderr.decode())
        return json.loads(result.stdout)

    def scenario(self, role="provider", timing=True, jurisdiction="EU"):
        return {"organisation_role": role, "include_timing": timing, "jurisdiction": jurisdiction}

    def test_pause_resume_through_fresh_process_and_duplicate_rejected(self):
        start = self.cli("start", "--timing")
        self.assertEqual(start["status"], "awaiting_clarification")
        self.assertEqual(start["events"], ["run_started", "questions_planned", "clarification_requested"])
        self.assertIsNone(start["brief"])
        run_id = start["runId"]
        self.assertEqual(self.cli("clarify", run_id, "provider", owner=OTHER, expected=2), {"error": "Run unavailable."})
        self.assertEqual(self.cli("status", run_id, owner=OTHER, expected=2), {"error": "Run unavailable."})
        finished = self.cli("clarify", run_id, "provider")
        self.assertEqual(finished["status"], "completed")
        self.assertIn("clarification_received", finished["events"])
        self.assertEqual([row["citations"][0]["provision"] for row in finished["brief"]["findings"]],
                         ["art_4", "art_113/a"])
        self.assertEqual(self.cli("status", run_id), finished)
        self.assertIn("not awaiting", self.cli("clarify", run_id, "provider", expected=2)["error"])
        self.assertNotIn(OWNER, json.dumps(finished))
        self.assertNotIn("owner_digest", json.dumps(finished))

    def test_tool_denial_stops_without_fallback_and_retrieval_budget_preserves_evidence(self):
        with local_runs(self.path, OWNER) as runs:
            denied = runs.start(self.scenario(), 2, "denied")
            self.assertEqual(denied["status"], "partial")
            self.assertEqual(denied["brief"]["stopReason"], "policy_denied")
            self.assertNotIn("tool_allowed", denied["events"])
            self.assertEqual(denied["brief"]["findings"], [])
            limited = runs.start(self.scenario(), 1, "allowed")
            self.assertEqual(limited["brief"]["stopReason"], "tool_budget_exhausted")
            self.assertEqual(len(limited["brief"]["findings"]), 1)
            self.assertEqual(limited["events"].count("tool_allowed"), 1)

    def test_cancel_is_terminal_and_repeatable(self):
        with local_runs(self.path, OWNER) as runs:
            start = runs.start(self.scenario(role=None), 2, "allowed")
            result = runs.cancel(start["runId"])
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(runs.cancel(start["runId"]), result)
            self.assertIn("clarification_requested", result["events"])
            self.assertNotIn("tool_allowed", result["events"])
            with self.assertRaisesRegex(RunError, "not awaiting"):
                runs.clarify(start["runId"], "provider")

    def test_budget_survives_pause_unknown_role_and_expiry(self):
        with local_runs(self.path, OWNER) as runs:
            runs.clock = lambda: 1000
            old = runs.start(self.scenario(role=None), 1, "allowed")
            result = runs.clarify(old["runId"], "unknown")
            self.assertEqual(result["brief"]["stopReason"], "tool_budget_exhausted")
            self.assertEqual(len(result["brief"]["findings"]), 1)
            self.assertTrue(result["brief"]["openIssues"])
            expired = runs.start(self.scenario(role=None), 2, "allowed")
            runs.clock = lambda: 1000 + CHECKPOINT_TTL
            with self.assertRaisesRegex(RunError, "expired"):
                runs.clarify(expired["runId"], "provider")

    def test_unsupported_jurisdiction_never_asks_for_clarification_or_uses_tool(self):
        with local_runs(self.path, OWNER) as runs:
            result = runs.start(self.scenario(role=None, jurisdiction="GB"), 2, "allowed")
            self.assertEqual(result["brief"]["stopReason"], "out_of_scope")
            self.assertIsNone(result["clarification"])
            self.assertNotIn("tool_allowed", result["events"])

    def test_malformed_evidence_stops_and_keeps_first_finding(self):
        baseline = FixtureIndex()
        first = baseline.invoke(READ_TOOL, "literacy", "EU")
        second = baseline.invoke(READ_TOOL, "application", "EU")
        second["evidence"][0]["url"] = "https://unapproved.example/sensitive"
        with patch.object(FixtureIndex, "invoke", side_effect=[first, second]) as invoke:
            with local_runs(self.path, OWNER) as runs:
                result = runs.start(self.scenario(), 2, "allowed")
            self.assertEqual(invoke.call_count, 2)
        self.assertEqual(result["brief"]["stopReason"], "evidence_unavailable")
        self.assertEqual(len(result["brief"]["findings"]), 1)
        self.assertNotIn("unapproved", json.dumps(result))

    def test_rejects_mixed_evidence_generations(self):
        fixture = FixtureIndex()
        first = fixture.invoke(READ_TOOL, "literacy", "EU")
        second = fixture.invoke(READ_TOOL, "application", "EU")
        second["evidence"][0]["indexGeneration"] = 2
        with patch.object(FixtureIndex, "invoke", side_effect=[first, second]):
            with local_runs(self.path, OWNER) as runs:
                result = runs.start(self.scenario(), 2, "allowed")
        self.assertEqual(result["brief"]["stopReason"], "inconsistent_evidence")
        self.assertEqual(len(result["brief"]["findings"]), 1)

    def test_reopen_and_advance_after_interrupted_execution(self):
        paused = self.cli("start", "--timing")
        fixture = FixtureIndex()
        first = fixture.invoke(READ_TOOL, "literacy", "EU")
        with patch.object(FixtureIndex, "invoke", side_effect=[first, RuntimeError("simulated process failure")]):
            with local_runs(self.path, OWNER) as runs:
                with self.assertRaisesRegex(RuntimeError, "simulated process failure"):
                    runs.clarify(paused["runId"], "provider")
        recovered = self.cli("advance", paused["runId"])
        self.assertEqual(recovered["status"], "completed")
        self.assertEqual(recovered["events"].count("tool_allowed"), 2)
        self.assertEqual(len(recovered["brief"]["findings"]), 2)
