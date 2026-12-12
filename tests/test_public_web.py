import asyncio
import json
from hashlib import sha256
import os
from time import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from aireg_agent.http_api import app, authorize
from aireg_agent.public_access import public_context, trusted_network
from aireg_agent.postgres import RunLimited
from aireg_agent.web import BrowserRunAccess, PUBLIC_COOKIE, anonymous_cookie


class PublicWebTests(unittest.TestCase):
    origin = "https://agent.example.test"
    network = {"x-vercel-forwarded-for": "198.51.100.14"}
    scenario = {"scenario": {"jurisdiction": "EU", "question": "What AI literacy measures should staff check?"}}

    def config(self):
        return {"VERCEL": "1", "VERCEL_ENV": "production", "AIREG_AGENT_WEB_PUBLIC_ENABLED": "1",
                "AIREG_AGENT_API_ENABLED": "1", "AIREG_AGENT_ENABLE_INDEX": "1",
                "AIREG_AGENT_ENABLE_SMARTROUTER": "1", "AIREG_AGENT_WEB_ORIGIN": self.origin,
                "AIREG_AGENT_WEB_SESSION_SECRET": "s" * 48,
                "AIREG_AGENT_INDEX_ORIGIN": "https://index.example.test",
                "AIREG_AGENT_INDEX_SEARCH_TOKEN": "synthetic-index-token",
                "AIREG_AGENT_SMARTROUTER_API_KEY": "synthetic-model-key",
                "AIREG_AGENT_AUTHORIZED_CALLERS": sha256(b"p" * 40).hexdigest()}

    def test_public_cookie_is_server_issued_private_secure_and_no_pass_is_required(self):
        with patch.dict(os.environ, self.config(), clear=True), TestClient(app, base_url=self.origin) as client:
            session = client.get("/api/demo-session", headers=self.network)
            self.assertEqual(session.status_code, 200)
            self.assertEqual(session.json(), {"enabled": True, "signedIn": True, "publicAccess": True, "expandedCorpus": False})
            for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
                self.assertIn(flag, session.headers["set-cookie"])
            self.assertEqual(session.headers["cache-control"], "private, no-store")
            self.assertNotIn("s" * 48, session.headers["set-cookie"])
            self.assertNotIn("set-cookie", client.get("/api/demo-session", headers=self.network).headers)
            self.assertEqual(client.post("/api/runs/preview", json=self.scenario, headers=self.network).status_code, 403)
            preview = client.post("/api/runs/preview", json=self.scenario,
                                  headers={**self.network, "origin": self.origin})
            self.assertEqual(preview.status_code, 200)

    def test_untrusted_or_missing_network_fails_closed_and_proxy_headers_are_ignored(self):
        with patch.dict(os.environ, self.config(), clear=True), TestClient(app, base_url=self.origin) as client:
            for headers in ({}, {"x-forwarded-for": "198.51.100.14"},
                            {"x-vercel-forwarded-for": "198.51.100.14, 203.0.113.8"},
                            {"x-vercel-forwarded-for": "invalid"}):
                self.assertEqual(client.get("/api/demo-session", headers=headers).status_code, 503)
            self.assertEqual(client.get("/api/demo-session", headers={**self.network, "origin": "https://other.test"}).status_code, 403)
            self.assertEqual(client.get("/api/demo-session", headers={**self.network, "sec-fetch-site": "cross-site"}).status_code, 403)

    def test_public_context_cannot_be_replayed_as_bearer_or_used_for_privileged_routes(self):
        with (patch.dict(os.environ, self.config(), clear=True),
              patch("aireg_agent.http_api.database_url", return_value="fixture"),
              patch("aireg_agent.http_api.read_progress") as progress,
              TestClient(app, base_url=self.origin) as client):
            client.get("/api/demo-session", headers=self.network)
            progress.return_value = {"status": "completed"}
            response = client.get("/api/runs/" + "0" * 32 + "/progress", headers={**self.network, "authorization": "Bearer attacker"})
            self.assertEqual(response.status_code, 200)
            owner = progress.call_args.args[1]
            self.assertTrue(owner.startswith("public-"))
            with self.assertRaises(HTTPException):
                authorize("Bearer " + owner, self.config())
            client.cookies.clear()
            self.assertEqual(client.get("/api/runs/" + "0" * 32, headers={**self.network, "authorization": "Bearer " + owner}).status_code, 401)
            self.assertEqual(client.post("/api/freshness-investigations/pending", json={"celex": "32026R1744"},
                                         headers={**self.network, "origin": self.origin, "authorization": "Bearer " + owner}).status_code, 503)

    def test_public_start_forces_deterministic_collaborative_path_and_clamps_tool_budget(self):
        with (patch.dict(os.environ, self.config(), clear=True),
              patch("aireg_agent.http_api.database_url", return_value="fixture"),
              patch("aireg_agent.http_api.IndexHttp"), patch("aireg_agent.http_api.SmartRouter") as model,
              patch("aireg_agent.http_api.postgres_runs") as storage,
              patch("aireg_agent.http_api.execute") as execute,
              TestClient(app, base_url=self.origin) as client):
            storage.return_value.__enter__.return_value = (None, None)
            execute.return_value = {"status": "partial"}
            client.get("/api/demo-session", headers=self.network)
            response = client.post("/api/runs", json={**self.scenario, "max_tool_calls": 6, "use_model": True},
                                   headers={**self.network, "origin": self.origin, "idempotency-key": "public-start-key"})
            self.assertEqual(response.status_code, 200)
            payload = execute.call_args.args[3]
            self.assertEqual(payload["max_tool_calls"], 3)
            self.assertEqual(payload["planning_mode"], "deterministic")
            self.assertEqual(payload["synthesis_mode"], "collaborative_model")
            model.return_value.plan.assert_not_called()
            self.assertIsNone(public_context.get())
            execute.side_effect = RunLimited("Public research hourly limit reached.", 3600)
            limited = client.post("/api/runs", json=self.scenario,
                                  headers={**self.network, "origin": self.origin, "idempotency-key": "public-next-key"})
            self.assertEqual(limited.status_code, 429)
            self.assertEqual(limited.headers["retry-after"], "3600")

    def test_cookie_tamper_expiry_disable_and_signout(self):
        env = self.config()
        with patch.dict(os.environ, env, clear=True), TestClient(app, base_url=self.origin) as client:
            client.get("/api/demo-session", headers=self.network)
            valid = client.cookies.get(PUBLIC_COOKIE)
            for value in (valid[:-1] + ("a" if valid[-1] != "a" else "b"),
                          anonymous_cookie("a" * 64, 1, env["AIREG_AGENT_WEB_SESSION_SECRET"].encode())):
                client.cookies.clear(); client.cookies.set(PUBLIC_COOKIE, value)
                response = client.post("/api/runs/preview", json=self.scenario, headers={**self.network, "origin": self.origin})
                self.assertEqual(response.status_code, 401)
            client.cookies.clear(); client.get("/api/demo-session", headers=self.network)
            self.assertEqual(client.delete("/api/demo-session", headers=self.network).status_code, 403)
            signed_out = client.delete("/api/demo-session", headers={**self.network, "origin": self.origin})
            self.assertEqual(signed_out.status_code, 200)
            self.assertIn("Max-Age=0", signed_out.headers["set-cookie"])
            os.environ["AIREG_AGENT_WEB_PUBLIC_ENABLED"] = "0"
            self.assertEqual(client.get("/api/demo-session", headers=self.network).json(), {"enabled": False, "signedIn": False})

    def test_company_tester_and_public_sessions_coexist_in_production(self):
        env = {**self.config(), "AIREG_AGENT_ENABLE_EXPANDED_CORPUS": "1",
               "AIREG_AGENT_ENABLE_COMPANY_ASSESSMENT": "1",
               "AIREG_AGENT_WEB_LIVE_ENABLED": "1",
               "AIREG_AGENT_WEB_TESTERS": json.dumps({"review": {
                   "pass_sha256": sha256(b"t" * 40).hexdigest(), "caller_token": "p" * 40}})}
        headers = {**self.network, "origin": self.origin, "idempotency-key": "tester-advance"}
        scenario = {"scenario": {"corpus": "expanded", "company_assessment": True, "company_url": "https://example.com",
                                  "question": "Assess our company for AI regulations in Germany.", "as_of": "2026-12-12"}}
        with (patch.dict(os.environ, env, clear=True),
              patch("aireg_agent.http_api.invoke", return_value={"advanced": True}) as advance_call,
              TestClient(app, base_url=self.origin) as client):
            session = client.get("/api/demo-session", headers=headers).json()
            self.assertTrue(session["publicAccess"])
            self.assertTrue(session["testerAccess"])
            self.assertNotIn("companyAssessment", session)
            self.assertEqual(client.post("/api/runs/preview", json=scenario, headers=headers).status_code, 403)
            result = client.post("/api/demo-session", json={"pass": "t" * 40}, headers=headers)
            self.assertTrue(result.json()["companyAssessment"])
            self.assertTrue(client.get("/api/demo-session", headers=headers).json()["companyAssessment"])
            self.assertEqual(client.post("/api/runs/preview", json=scenario, headers=headers).status_code, 200)
            advance = "/api/runs/" + "0" * 32 + "/advance"
            self.assertEqual(client.post(advance, json={"revision": 1}, headers=headers).status_code, 200)
            self.assertEqual(advance_call.call_args.args[2], "Bearer " + "p" * 40)
            self.assertEqual(client.delete("/api/demo-session", headers=headers).status_code, 200)
            self.assertTrue(client.get("/api/demo-session", headers=headers).json()["publicAccess"])
            self.assertEqual(client.post("/api/runs/preview", json=scenario, headers=headers).status_code, 403)

    def test_public_landing_company_uses_selected_search_and_model(self):
        env = {**self.config(), "AIREG_AGENT_ENABLE_EXPANDED_CORPUS": "1",
               "AIREG_AGENT_ENABLE_COMPANY_ASSESSMENT": "1",
               "AIREG_AGENT_ENABLE_PUBLIC_COMPANY_ASSESSMENT": "1"}
        headers = {**self.network, "origin": self.origin, "idempotency-key": "public-company"}
        scenario = {"scenario": {"corpus": "expanded", "company_assessment": True,
                                  "company_url": "https://about.google/", "retrieval_mode": "hybrid",
                                  "question": "Assess Google. Screen the EU, UK and US for AI rules.",
                                  "as_of": "2026-12-12"}}
        with (patch.dict(os.environ, env, clear=True),
              patch("aireg_agent.http_api.database_url", return_value="fixture"),
              patch("aireg_agent.http_api.IndexHttp"), patch("aireg_agent.http_api.SmartRouter"),
              patch("aireg_agent.http_api.postgres_runs") as storage,
              patch("aireg_agent.http_api.execute") as execute,
              TestClient(app, base_url=self.origin) as client):
            storage.return_value.__enter__.return_value = (None, None)
            execute.return_value = {"status": "partial"}
            self.assertTrue(client.get("/api/demo-session", headers=headers).json()["companyAssessment"])
            preview = client.post("/api/runs/preview", json=scenario, headers=headers)
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.json()["scope"]["retrievalMode"], "hybrid")
            start = client.post("/api/runs", json={**scenario, "max_tool_calls": 6}, headers=headers)
            self.assertEqual(start.status_code, 200)
            payload = execute.call_args.args[3]
            self.assertEqual(payload["max_tool_calls"], 3)
            self.assertEqual(payload["scenario"]["retrieval_mode"], "hybrid")
            self.assertEqual(payload["synthesis_mode"], "collaborative_model")
            scenario["scenario"]["retrieval_mode"] = "lexical"
            start = client.post("/api/runs", json=scenario,
                                headers={**headers, "idempotency-key": "public-company-keyword"})
            self.assertEqual(start.status_code, 200)
            self.assertEqual(execute.call_args.args[3]["scenario"]["retrieval_mode"], "lexical")
            advance = "/api/runs/" + "0" * 32 + "/advance"
            self.assertEqual(client.post(advance, json={"revision": 1}, headers=headers).status_code, 200)
            self.assertEqual(client.post(advance, json={"revision": 1}, headers=self.network).status_code, 403)

    def test_networks_are_coarse_hmac_values_and_ipv4_mapped_addresses_cannot_rotate_them(self):
        env = self.config(); secret = env["AIREG_AGENT_WEB_SESSION_SECRET"].encode()
        def key(address):
            request = Request({"type": "http", "headers": [(b"x-vercel-forwarded-for", address.encode())]})
            return trusted_network(request, secret, env)
        self.assertEqual(key("198.51.100.14"), key("198.51.100.199"))
        self.assertEqual(key("198.51.100.14"), key("::ffff:198.51.100.14"))
        self.assertEqual(key("2001:db8:1:2::1"), key("2001:db8:1:2::abcd"))
        self.assertNotEqual(key("198.51.100.14"), key("203.0.113.14"))
        self.assertRegex(key("198.51.100.14"), r"^[a-f0-9]{64}$")

    def test_async_context_resets_even_when_the_application_raises(self):
        async def run():
            async def app_with_failure(scope, receive, send):
                self.assertIsNotNone(public_context.get())
                raise RuntimeError("fixture failure")
            env = self.config()
            cookie = anonymous_cookie("a" * 64, int(time()) + 3600, env["AIREG_AGENT_WEB_SESSION_SECRET"].encode())
            scope = {"type": "http", "method": "GET", "path": "/api/runs/" + "0" * 32,
                     "headers": [(b"cookie", f"{PUBLIC_COOKIE}={cookie}".encode()),
                                 (b"x-vercel-forwarded-for", b"198.51.100.14")]}
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(RuntimeError):
                    await BrowserRunAccess(app_with_failure)(scope, None, None)
            self.assertIsNone(public_context.get())
        asyncio.run(run())
