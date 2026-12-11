"""The preview reports server-interpreted scope without executing a run."""
from hashlib import sha256
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from aireg_agent.http_api import app


class ScopePreviewControls(unittest.TestCase):
    def setUp(self):
        allowed = "test-preview-owner-token-" + "x" * 24
        self.headers = {"Authorization": f"Bearer {allowed}"}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {
            "VERCEL": "1", "AIREG_AGENT_API_ENABLED": "1",
            "AIREG_AGENT_AUTHORIZED_CALLERS": sha256(allowed.encode()).hexdigest(),
        }, clear=True).start()
        self.execute = patch("aireg_agent.http_api.invoke").start()
        self.index = patch("aireg_agent.http_api.IndexHttp").start()
        self.model = patch("aireg_agent.http_api.SmartRouter").start()
        self.client = self.enterContext(TestClient(app))

    def preview(self, scenario):
        return self.client.post("/api/runs/preview", json={"scenario": scenario}, headers=self.headers)

    def test_free_text_and_guided_scope_agree_without_execution(self):
        scenario = {"jurisdiction": "EU", "as_of": "2025-02-02", "facts": {
            "system_purpose": "Use the facts just as scenario context.",
            "deployment_date": "2025-03-18",
        }}
        free = self.preview(dict(scenario, question="Where should I read about AI literacy?"))
        guided = self.preview(dict(scenario, research_goals=["literacy"]))
        self.assertEqual(free.status_code, 200)
        self.assertEqual(guided.status_code, 200)
        self.assertEqual(free.json()["goals"], guided.json()["goals"])
        self.assertEqual(free.json()["scope"]["requestedAsOf"], "2025-02-02")
        self.assertTrue(free.json()["roleClarificationNeeded"])
        self.assertFalse(free.json()["evidenceChecked"])
        self.assertNotIn("runId", free.json())
        self.assertNotIn("facts", free.json())
        self.assertEqual(free.headers["Cache-Control"], "private, no-store")
        for dependency in (self.execute, self.index, self.model):
            dependency.assert_not_called()

    def test_mixed_unsupported_clause_warns_without_promoting_timing_goal(self):
        response = self.preview({
            "jurisdiction": "EU", "include_timing": True,
            "question": "Where can I read about AI literacy and Article 113(c)?",
            "research_goals": ["literacy", "application"],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([g["id"] for g in response.json()["goals"]], ["literacy"])
        self.assertEqual(response.json()["warnings"][0]["code"], "unsupported_article_113_scope")

    def test_rejects_authority_inputs_and_invalid_scenarios(self):
        for scenario in (
            {"jurisdiction": "EU", "tool_origin": "https://example.test"},
            {"jurisdiction": "EU", "as_of": "2025-02-31"},
            {"jurisdiction": "EU", "research_goals": ["literacy", "literacy"]},
        ):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.preview(scenario).status_code, 422)
        self.assertEqual(self.client.post("/api/runs/preview", json={"scenario": {"jurisdiction": "EU"}}).status_code, 401)
        self.assertEqual(self.client.post("/api/runs/preview", headers={"Authorization": "Bearer " + "z" * 40},
                                         json={"scenario": {"jurisdiction": "EU"}}).status_code, 403)
        self.assertEqual(self.preview({"jurisdiction": "UK"}).json()["status"], "unsupported")
        self.execute.assert_not_called()
