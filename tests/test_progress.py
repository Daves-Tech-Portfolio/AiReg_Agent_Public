"""Native HTTP reconnect and PostgreSQL progress acceptance tests."""
from hashlib import sha256
import json
import os
import socket
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from fastapi.testclient import TestClient
import uvicorn

from aireg_agent.evidence import FixtureIndex
from aireg_agent.http_api import app
from aireg_agent.index_http import IndexUnavailable
from aireg_agent.postgres import migrate, postgres_runs

SCENARIO = {"scenario": {"jurisdiction": "EU", "organisation_role": "provider",
                        "research_goals": ["literacy", "application"]}}


@unittest.skipUnless(os.getenv("AIREG_AGENT_TEST_DATABASE_URL"), "Agent test database not configured")
class ProgressHTTPTests(unittest.TestCase):
    def setUp(self):
        self.url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        self.owner, self.foreign = uuid4().hex * 2, uuid4().hex * 2
        self.key = uuid4().hex
        self.index = Mock(origin="https://fixture-index.vercel.app")
        self.env = {
            "AIREG_AGENT_API_ENABLED": "1",
            "AIREG_AGENT_ENABLE_INDEX": "1",
            "AIREG_AGENT_INDEX_ORIGIN": self.index.origin,
            "AIREG_AGENT_INDEX_BYPASS_SECRET": "fixture-index-bypass-credential",
            "AIREG_AGENT_AUTHORIZED_CALLERS": ",".join(
                sha256(token.encode()).hexdigest() for token in (self.owner, self.foreign)
            ),
            "AIREG_AGENT_DATABASE_URL": self.url,
        }
        migrate(self.url)

    def headers(self, token=None, key=None):
        return {"Authorization": "Bearer " + (token or self.owner), "Idempotency-Key": key or self.key}

    def test_native_http_disconnect_reconnect_active_progress_and_cancel(self):
        entered, release = Event(), Event()

        def wait_for_cancel(tool, question, jurisdiction, **_options):
            entered.set()
            self.assertTrue(release.wait(9), "Tool was not released")
            return FixtureIndex().invoke(tool, question, jurisdiction)["evidence"]

        self.index.search.side_effect = wait_for_cancel
        with (patch.dict(os.environ, self.env, clear=True),
              patch("aireg_agent.http_api.IndexHttp", return_value=self.index),
              socket.socket() as listener):
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()

            def request(path, body=None, *, token=None, key=None):
                headers = self.headers(token, key)
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode()
                message = Request(f"http://{host}:{port}{path}", data=data, headers=headers)
                try:
                    response = urlopen(message, timeout=4)
                except HTTPError as error:
                    response = error
                with response:
                    return response.status, response.headers, json.load(response)

            try:
                deadline = monotonic() + 4
                while not server.started and monotonic() < deadline:
                    sleep(0.02)
                self.assertTrue(server.started)
                prepared = request("/api/runs/prepare", SCENARIO)
                self.assertEqual(prepared[0], 202, prepared[2])
                self.assertEqual(request("/api/runs/prepare", SCENARIO)[2], prepared[2])
                self.assertEqual(request("/api/runs/prepare", {**SCENARIO, "max_tool_calls": 1})[0], 409)
                run, path = prepared[2]["runId"], prepared[2]["progressPath"]
                before = request(path)
                self.assertEqual(before[2]["status"], "prepared")
                self.assertEqual(before[2]["cursor"], 0)
                self.assertEqual(before[1]["cache-control"], "private, no-store")

                wire = json.dumps(SCENARIO).encode()
                with socket.create_connection((host, port), timeout=3) as driver:
                    driver.sendall((
                        f"POST /api/runs HTTP/1.1\r\nHost: {host}:{port}\r\n"
                        f"Authorization: Bearer {self.owner}\r\nIdempotency-Key: {self.key}\r\n"
                        f"Content-Type: application/json\r\nContent-Length: {len(wire)}\r\n\r\n"
                    ).encode() + wire)
                    self.assertTrue(entered.wait(4), "Run did not reach blocked tool")
                    # Entering the tool and making the preceding checkpoint visible
                    # to the polling connection are separate concurrent events.
                    deadline = monotonic() + 3
                    while True:
                        during = request(path)[2]
                        event_types = [row["type"] for row in during["events"]]
                        if "questions_planned" in event_types or monotonic() >= deadline:
                            break
                        sleep(0.02)
                    self.assertEqual(during["status"], "running")
                    self.assertIn("questions_planned", event_types)
                    self.assertEqual(request(path, token=self.foreign)[0], 409)
                # The request socket is now gone. A new connection reads the durable cursor.
                cursor = during["cursor"]
                reconnected = request(f"{path}?after={cursor}")[2]
                self.assertGreaterEqual(reconnected["cursor"], cursor)
                self.assertIn([row["type"] for row in reconnected["events"]], [[], ["role_resolved"]])
                cursor = reconnected["cursor"]
                stop = request(f"/api/runs/{run}/cancel-request", {"revision": 0}, key=uuid4().hex)
                self.assertEqual(stop[0], 202, stop[2])
                release.set()
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    terminal = request(f"{path}?after={cursor}")[2]
                    if terminal["status"] == "cancelled":
                        break
                    sleep(0.04)
                self.assertEqual(terminal["status"], "cancelled")
                self.assertEqual([row["type"] for row in terminal["events"]][-2:], ["tool_allowed", "run_cancelled"])
                combined = [*during["events"], *reconnected["events"], *terminal["events"]]
                self.assertEqual(combined, request(path)[2]["events"])
                self.assertEqual(len({row["eventId"] for row in combined}), len(combined))
                replay = request("/api/runs", SCENARIO)
                self.assertEqual(replay[2]["runId"], run)
                self.assertEqual(replay[2]["status"], "cancelled")
                self.index.search.assert_called_once()
            finally:
                release.set()
                server.should_exit = True
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive(), "Test HTTP server did not shut down")

    def test_progress_error_transition_and_expired_prepare(self):
        self.index.search.side_effect = IndexUnavailable
        with (patch.dict(os.environ, self.env, clear=True),
              patch("aireg_agent.http_api.IndexHttp", return_value=self.index), TestClient(app) as client):
            first = client.post("/api/runs/prepare", json=SCENARIO, headers=self.headers()).json()
            with postgres_runs(self.url, self.owner) as (db, _runs):
                db.execute("UPDATE agent_run_registry SET prepared_until=now()-interval '1 second' WHERE run_id=%s",
                           (first["runId"],))
            self.assertEqual(client.get(first["progressPath"], headers=self.headers()).status_code, 409)
            self.assertEqual(client.post("/api/runs", json=SCENARIO, headers=self.headers()).status_code, 409)
            self.index.search.assert_not_called()

            headers = self.headers(key=uuid4().hex)
            second = client.post("/api/runs/prepare", json=SCENARIO, headers=headers).json()
            result = client.post("/api/runs", json=SCENARIO, headers=headers).json()
            self.assertEqual(result["status"], "partial")
            progress = client.get(second["progressPath"], headers=headers).json()
            self.assertEqual(progress["status"], "partial")
            self.assertIn("tool_unavailable", [row["type"] for row in progress["events"]])
            self.assertEqual(progress["events"][-1]["type"], "run_finished")
