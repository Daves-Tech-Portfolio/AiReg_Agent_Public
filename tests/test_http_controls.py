from hashlib import sha256
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from aireg_agent.http_api import app, authorize
from aireg_agent.postgres import RunLimited


class HttpControls(unittest.TestCase):
    def test_hosted_and_paid_modes_require_server_provisioned_caller(self):
        allowed = "a" * 40
        wrong = "b" * 40
        digest = sha256(allowed.encode()).hexdigest()
        for env in ({"VERCEL": "1"}, {"AIREG_AGENT_ENABLE_SMARTROUTER": "1"}):
            with self.assertRaises(HTTPException) as missing:
                authorize("Bearer " + allowed, env)
            self.assertEqual(missing.exception.status_code, 503)
            env["AIREG_AGENT_AUTHORIZED_CALLERS"] = digest
            self.assertEqual(authorize("Bearer " + allowed, env), allowed)
            with self.assertRaises(HTTPException) as denied:
                authorize("Bearer " + wrong, env)
            self.assertEqual(denied.exception.status_code, 403)
        self.assertEqual(authorize("Bearer " + allowed, {}), allowed)

    def test_admission_denial_includes_retry_after(self):
        with (patch.dict(os.environ, {"AIREG_AGENT_API_ENABLED": "1", "AIREG_AGENT_DATABASE_URL": "mock"},
                         clear=True),
              patch("aireg_agent.http_api.postgres_runs") as connect,
              patch("aireg_agent.http_api.execute", side_effect=RunLimited("Slow down.", 5, "busy")),
              TestClient(app) as client):
            connect.return_value.__enter__.return_value = (None, None)
            response = client.post(
                "/api/runs", json={"scenario": {"jurisdiction": "EU"}},
                headers={"Authorization": "Bearer " + "x" * 40, "Idempotency-Key": "fixture-key"},
            )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers.get("Retry-After"), "5")
        self.assertEqual(response.headers.get("X-Agent-Limit"), "busy")
