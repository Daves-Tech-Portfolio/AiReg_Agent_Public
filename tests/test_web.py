from hashlib import sha256
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from aireg_agent.company import browser_company_advance
from aireg_agent.http_api import app
from aireg_agent.service import RunError, RunUnavailable
from aireg_agent.web import COOKIE, cookie_value


class AgentWebTests(unittest.TestCase):
    origin = "https://agent.example.test"
    scenario = {"scenario": {"jurisdiction": "EU", "question": "Which literacy measures apply?"}}

    def configurations(self):
        passes = {name: char * 44 for name, char in [("first", "x"), ("second", "y")]}
        callers = {name: char * 48 for name, char in [("first", "a"), ("second", "b")]}
        hashed = lambda secret: sha256(secret.encode()).hexdigest()
        secret = "s" * 48
        env = {
            "VERCEL": "1", "VERCEL_ENV": "production", "AIREG_AGENT_API_ENABLED": "1",
            "AIREG_AGENT_WEB_LIVE_ENABLED": "1", "AIREG_AGENT_WEB_ORIGIN": self.origin,
            "AIREG_AGENT_ENABLE_INDEX": "1", "AIREG_AGENT_INDEX_ORIGIN": "https://index.example.test",
            "AIREG_AGENT_INDEX_BYPASS_SECRET": "test-index-protection-credential",
            "AIREG_AGENT_INDEX_SEARCH_TOKEN": "test-index-search-credential-" + "x" * 16,
            "AIREG_AGENT_ENABLE_SMARTROUTER": "1", "AIREG_AGENT_SMARTROUTER_API_KEY": "fixture-model-key",
            "AIREG_AGENT_WEB_SESSION_SECRET": secret,
            "AIREG_AGENT_AUTHORIZED_CALLERS": ",".join(map(hashed, callers.values())),
            "AIREG_AGENT_WEB_TESTERS": json.dumps({name: {"pass_sha256": hashed(passes[name]),
                "caller_token": token} for name, token in callers.items()}),
        }
        return env, passes, callers

    def test_public_artifacts_are_available_with_runs_off(self):
        env, _, callers = self.configurations()
        env.pop("AIREG_AGENT_WEB_LIVE_ENABLED")
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            page = client.get("/")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Regulatory Research Agent", page.text)
            self.assertIn("Which AI rules should you check?", page.text)
            self.assertIn('href="/how-it-works"', page.text)
            self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
            guide = client.get("/how-it-works", follow_redirects=False)
            self.assertEqual(guide.status_code, 307)
            self.assertEqual(guide.headers["location"], "https://airegragsystem.vercel.app/how-it-works")
            for filename in ("agent.js", "agent.css", "replays.json", "brief-pdf.js"):
                self.assertEqual(client.get("/assets/" + filename).status_code, 200)
            self.assertEqual(client.get("/assets/exposure.mjs").status_code, 404)
            replays = client.get("/assets/replays.json").json()
            self.assertEqual({item["id"] for item in replays}, {"google-uk", "tesco-uk"})
            for report in replays:
                self.assertIn(f'data-starter="{report["id"]}"', page.text)
                self.assertIs(report["live"], False)
                self.assertEqual(report["scenario"]["jurisdiction"], "GB")
                self.assertTrue(report["brief"]["navigation"]["executiveBrief"])
                for finding in report["brief"]["navigation"]["researchSummary"]:
                    self.assertTrue(finding["sources"])
                    for source in finding["sources"]:
                        self.assertTrue(source["url"].startswith("https://www.legislation.gov.uk/"))
                        self.assertTrue(source["quote"])
            self.assertEqual(client.get("/api/demo-session").json(), {"enabled": False, "signedIn": False})
            denied = client.post("/api/runs/preview", json=self.scenario,
                headers={"Authorization": "Bearer " + callers["first"]})
            self.assertEqual(denied.status_code, 503)
            self.assertEqual(client.post("/api/freshness-investigations", json={}).status_code, 503)

    def test_signed_sessions_keep_callers_separate_and_require_same_origin(self):
        env, passes, callers = self.configurations()
        with (patch.dict(os.environ, env, clear=True),
              patch("aireg_agent.http_api.read_progress") as load,
              patch("aireg_agent.http_api.database_url", return_value="fixture"),
              TestClient(app, base_url=self.origin) as first,
              TestClient(app, base_url=self.origin) as second):
            load.return_value = {"status": "completed"}
            progress = "/api/runs/" + "0" * 32 + "/progress"
            valid = {"Origin": self.origin}
            self.assertEqual(first.get(progress).status_code, 401)
            self.assertEqual(first.post("/api/demo-session", json={"pass": passes["first"]}).status_code, 403)
            for name, client in [("first", first), ("second", second)]:
                login = client.post("/api/demo-session", json={"pass": passes[name]}, headers=valid)
                self.assertEqual(login.status_code, 200)
                self.assertIn("HttpOnly", login.headers["set-cookie"])
                self.assertIn("Secure", login.headers["set-cookie"])
                self.assertNotIn(callers[name], login.headers["set-cookie"])
                self.assertEqual(client.get(progress).status_code, 200)
                self.assertEqual(load.call_args.args[1], callers[name])
            # A stale/wrong-session run and a retryable conflict both retain the 409 contract.
            load.side_effect = RunUnavailable("Run unavailable or expired.")
            expired = first.get(progress)
            self.assertEqual(expired.status_code, 409)
            self.assertEqual(expired.headers["x-agent-run-unavailable"], "1")
            load.side_effect = RunError("Run is busy; retry the command.")
            busy = first.get(progress)
            self.assertEqual(busy.status_code, 409)
            self.assertNotIn("x-agent-run-unavailable", busy.headers)
            load.side_effect = None
            self.assertEqual(first.post("/api/runs/preview", json=self.scenario).status_code, 403)
            ready = first.post("/api/runs/preview", json=self.scenario, headers=valid)
            self.assertEqual(ready.status_code, 200)
            self.assertEqual(ready.json()["status"], "ready")
            self.assertEqual(ready.json()["scope"]["retrievalMode"], "hybrid")
            first.cookies.set(COOKIE, cookie_value("first", 1, env["AIREG_AGENT_WEB_SESSION_SECRET"].encode()),
                              domain="agent.example.test", path="/")
            self.assertEqual(first.get(progress).status_code, 401)
            self.assertTrue(second.get("/api/demo-session").json()["signedIn"])
            self.assertEqual(second.delete("/api/demo-session", headers=valid).status_code, 200)
            self.assertEqual(second.get(progress).status_code, 401)

    def test_company_advance_requires_signed_tester_and_same_origin(self):
        env, passes, callers = self.configurations()
        env["AIREG_AGENT_ENABLE_EXPANDED_CORPUS"] = "1"
        env["AIREG_AGENT_ENABLE_COMPANY_ASSESSMENT"] = "1"
        advance = "/api/runs/" + "0" * 32 + "/advance"
        valid = {"Origin": self.origin, "Idempotency-Key": "company-fixture"}
        with (patch.dict(os.environ, env, clear=True),
              patch("aireg_agent.http_api.invoke",
                    side_effect=lambda *_: {"companyOnly": browser_company_advance.get()}) as invoke,
              TestClient(app, base_url=self.origin) as client):
            self.assertEqual(client.post(advance, json={"revision": 1}, headers=valid).status_code, 401)
            self.assertTrue(client.post("/api/demo-session", json={"pass": passes["first"]},
                                        headers=valid).json()["companyAssessment"])
            self.assertEqual(client.post(advance, json={"revision": 1}).status_code, 403)
            self.assertEqual(client.post(advance, json={"revision": 1}, headers=valid).json(),
                             {"companyOnly": True})
            self.assertEqual(invoke.call_args.args[2], "Bearer " + callers["first"])

    def test_browser_research_requires_live_index_and_rejects_unknown_mode(self):
        env, _, callers = self.configurations()
        env.pop("AIREG_AGENT_ENABLE_INDEX")
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            self.assertEqual(client.get("/api/demo-session").json(), {"enabled": False, "signedIn": False})
        env["VERCEL_ENV"] = "preview"
        body = {"scenario": {**self.scenario["scenario"], "retrieval_mode": "unapproved"}}
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            self.assertEqual(client.post("/api/runs/preview", json=body,
                headers={"Authorization": "Bearer " + callers["first"]}).status_code, 422)

    def test_preview_preserves_existing_bearer_contract(self):
        env, _, callers = self.configurations()
        env["VERCEL_ENV"] = "preview"
        env.pop("AIREG_AGENT_WEB_LIVE_ENABLED")
        with patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            self.assertEqual(client.post("/api/runs/preview", json=self.scenario,
                headers={"Authorization": "Bearer " + callers["first"]}).status_code, 200)
