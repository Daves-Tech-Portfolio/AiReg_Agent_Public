"""Optional integration controls for an isolated Agent Postgres database."""
import os
from time import time
import unittest
from uuid import uuid4

from aireg_agent.postgres import execute, migrate, postgres_runs, read_progress, scheduled_cleanup
from aireg_agent.public_access import browser_expiry
from aireg_agent.service import RunError


@unittest.skipUnless(os.getenv("AIREG_AGENT_TEST_DATABASE_URL"), "Agent test database not configured")
class PostgresControls(unittest.TestCase):
    def test_restart_ownership_revision_and_duplicate(self):
        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        key = uuid4().hex
        with postgres_runs(url, owner) as (db, runs):
            payload = {"scenario": {"organisation_role": None, "jurisdiction": "EU", "include_timing": True}}
            first = execute(db, runs, "start", payload, key)
            self.assertEqual(first, execute(db, runs, "start", payload, key))
            with self.assertRaises(RunError):
                execute(db, runs, "start", dict(payload, max_tool_calls=0), key)
        with postgres_runs(url, uuid4().hex * 2) as (db, runs):
            with self.assertRaises(RunError):
                execute(db, runs, "status", {"run_id": first["runId"]})
        with postgres_runs(url, owner) as (db, runs):
            payload = {"run_id": first["runId"], "revision": 0, "role": "provider"}
            finished = execute(db, runs, "clarify", payload, key + "-resume")
            self.assertEqual(finished["status"], "completed")
            self.assertEqual(finished, execute(db, runs, "clarify", payload, key + "-resume"))
            with self.assertRaisesRegex(RunError, "revision"):
                execute(db, runs, "cancel", payload, key + "-stale")

    def test_start_and_clarify_recover_if_checkpoint_precedes_command_response(self):
        from unittest.mock import patch

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        key = uuid4().hex
        payload = {"scenario": {"organisation_role": None, "jurisdiction": "EU", "include_timing": True}}
        with postgres_runs(url, owner) as (db, runs):
            start = runs.start
            record = {}

            def interrupted_start(*args, **kwargs):
                record.update(start(*args, **kwargs))
                raise RuntimeError("aborted after checkpoint")

            with patch.object(runs, "start", side_effect=interrupted_start):
                with self.assertRaisesRegex(RuntimeError, "after checkpoint"):
                    execute(db, runs, "start", payload, key)
            run_id = record["runId"]
            pending = execute(db, runs, "status", {"run_id": run_id})
            self.assertEqual(pending["recovery"], "replay_pending_command")

        with postgres_runs(url, owner) as (db, runs):
            replay = execute(db, runs, "start", payload, key)
            self.assertEqual(replay["runId"], run_id)
            self.assertEqual(replay["status"], "awaiting_clarification")
            self.assertEqual(replay["revision"], 0)
            scenario = {"run_id": run_id, "revision": 0, "role": "provider"}
            clarify = runs.clarify

            def interrupted_clarify(*args, **kwargs):
                clarify(*args, **kwargs)
                raise RuntimeError("aborted after checkpoint")

            with patch.object(runs, "clarify", side_effect=interrupted_clarify):
                with self.assertRaisesRegex(RuntimeError, "after checkpoint"):
                    execute(db, runs, "clarify", scenario, key + "-clarify")
            with self.assertRaisesRegex(RunError, "Replay that command"):
                execute(db, runs, "cancel", {"run_id": run_id, "revision": 0}, key + "-cancel")

        with postgres_runs(url, owner) as (db, runs):
            recovered = execute(db, runs, "clarify", scenario, key + "-clarify")
            self.assertEqual(recovered["revision"], 1)
            self.assertEqual(recovered["status"], "completed")
            self.assertEqual(recovered["events"].count("tool_allowed"), 2)
            self.assertEqual(execute(db, runs, "clarify", scenario, key + "-clarify"), recovered)
            used = db.execute(
                "SELECT used FROM agent_admission WHERE scope=%s ORDER BY hour DESC LIMIT 1",
                (f"start:{runs.owner_digest}",),
            ).fetchone()
            self.assertEqual(used["used"], 1)

    def test_expired_run_clears_private_command_response_and_checkpoints(self):
        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        key = uuid4().hex
        payload = {"scenario": {"organisation_role": "provider", "jurisdiction": "EU", "include_timing": False}}
        with postgres_runs(url, owner) as (db, runs):
            first = execute(db, runs, "start", payload, key)
            run_id = first["runId"]
            db.execute("UPDATE agent_run_registry SET expires_at=now() - interval '1 second' WHERE run_id=%s", (run_id,))
            with self.assertRaisesRegex(RunError, "expired"):
                execute(db, runs, "start", payload, key)
            with self.assertRaisesRegex(RunError, "expired"):
                execute(db, runs, "status", {"run_id": run_id})
            command = db.execute("SELECT response FROM agent_commands WHERE run_id=%s", (run_id,)).fetchone()
            self.assertIsNone(command["response"])
            self.assertIsNone(db.execute("SELECT 1 FROM checkpoints WHERE thread_id=%s", (run_id,)).fetchone())

    def test_scheduled_cleanup_expires_legacy_data_and_preserves_a_fresh_run(self):
        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        payload = {"scenario": {"organisation_role": "provider", "jurisdiction": "EU", "include_timing": False}}
        expires = int(time()) + 600
        token = browser_expiry.set(expires)
        try:
            with postgres_runs(url, owner) as (db, runs):
                old = execute(db, runs, "start", payload, uuid4().hex)["runId"]
                key = uuid4().hex
                fresh = execute(db, runs, "start", payload, key, prepare=True)["runId"]
                execute(db, runs, "start", payload, key)
                expiry = db.execute("SELECT expires_at FROM agent_run_registry WHERE run_id=%s", (fresh,)).fetchone()
                self.assertEqual(int(expiry["expires_at"].timestamp()), expires)
                db.execute("UPDATE agent_run_registry SET expires_at=now() + interval '23 hours' WHERE run_id=%s", (old,))
                db.execute("UPDATE agent_commands SET created_at=now() - interval '61 minutes' WHERE run_id=%s", (old,))
                db.execute("INSERT INTO agent_model_attempts(run_id,phase,result) VALUES(%s,'test','{}')", (old,))
                with self.assertRaisesRegex(RunError, "expired"):
                    read_progress(url, owner, old, 0)
                scheduled_cleanup(url)
                for table, column in (("agent_run_registry", "run_id"), ("checkpoints", "thread_id"),
                                      ("checkpoint_writes", "thread_id"), ("checkpoint_blobs", "thread_id"),
                                      ("agent_model_attempts", "run_id"), ("agent_commands", "run_id")):
                    self.assertIsNone(db.execute(f"SELECT 1 FROM {table} WHERE {column}=%s", (old,)).fetchone())
                self.assertIsNotNone(db.execute("SELECT 1 FROM checkpoints WHERE thread_id=%s", (fresh,)).fetchone())
        finally:
            browser_expiry.reset(token)

    def test_open_run_capacity_replays_and_releases_terminal_slots(self):
        from unittest.mock import patch
        from aireg_agent.postgres import RunLimited

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        payload = {"scenario": {"organisation_role": None, "jurisdiction": "EU", "include_timing": False}}
        with postgres_runs(url, owner) as (db, runs), patch("aireg_agent.postgres.MAX_OWNER_ACTIVE_RUNS", 1):
            key = uuid4().hex
            first = execute(db, runs, "start", payload, key)
            self.assertEqual(execute(db, runs, "start", payload, key), first)
            with self.assertRaises(RunLimited) as blocked:
                execute(db, runs, "start", payload, key + "-new")
            self.assertEqual(blocked.exception.retry_after, 60)
            execute(db, runs, "cancel", {"run_id": first["runId"], "revision": 0}, key + "-cancel")
            self.assertNotEqual(execute(db, runs, "start", payload, key + "-new")["runId"], first["runId"])

    def test_global_and_caller_admission_and_model_replay(self):
        from time import monotonic
        from unittest.mock import patch
        from aireg_agent.postgres import RunLimited, admit, admitted_model
        from aireg_agent.smartrouter import ModelUnavailable

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        operation = "test-" + uuid4().hex
        with postgres_runs(url, owner) as (db, runs):
            admit(db, runs.owner_digest, operation, 2, 1)
            with self.assertRaises(RunLimited):
                admit(db, runs.owner_digest, operation, 2, 1)
            admit(db, uuid4().hex, operation, 2, 1)
            with self.assertRaises(RunLimited):
                admit(db, uuid4().hex, operation, 2, 1)
            called = []
            run_id = uuid4().hex
            model = admitted_model(db, runs.owner_digest, monotonic() + 45, "test", lambda: called.append(1) or {})
            with patch("aireg_agent.postgres.MAX_OWNER_MODEL_CALLS_PER_HOUR", 1):
                self.assertEqual(model(run_id), {})
                self.assertEqual(model(run_id), {})
                with self.assertRaises(ModelUnavailable):
                    model(uuid4().hex)
            self.assertEqual(called, [1])

    def test_public_model_admission_survives_cookie_rotation(self):
        from time import monotonic
        from unittest.mock import patch
        from aireg_agent.postgres import admitted_model
        from aireg_agent.public_access import PublicIdentity, public_context
        from aireg_agent.smartrouter import ModelRequestLimit

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        network = uuid4().hex
        with (postgres_runs(url, uuid4().hex * 2) as (db, _),
              patch("aireg_agent.postgres.MAX_OWNER_MODEL_CALLS_PER_HOUR", 1)):
            for first_request in (True, False):
                owner = uuid4().hex
                token = public_context.set(PublicIdentity(owner, network))
                try:
                    model = admitted_model(db, owner, monotonic() + 45, "test", dict)
                    if first_request:
                        self.assertEqual(model(uuid4().hex), {})
                    else:
                        with self.assertRaises(ModelRequestLimit):
                            model(uuid4().hex)
                finally:
                    public_context.reset(token)

    def test_remaining_deadline_stops_external_calls_before_admission(self):
        from time import monotonic
        from aireg_agent.index_http import IndexUnavailable
        from aireg_agent.postgres import TimedIndex, admitted_model
        from aireg_agent.smartrouter import ModelUnavailable
        from unittest.mock import Mock

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        index = Mock(origin="https://index.example")
        model = Mock()
        indexed = TimedIndex(index, monotonic() + 1)
        with self.assertRaises(IndexUnavailable):
            indexed.search("index.search", "literacy", "EU")
        index.search.assert_not_called()
        with postgres_runs(url, owner) as (db, runs):
            admitted = admitted_model(db, runs.owner_digest, monotonic() + 1, "test", model)
            with self.assertRaises(ModelUnavailable):
                admitted(uuid4().hex)
        model.assert_not_called()

    def test_http_paid_graph_uses_dedicated_checkpoint_session_and_replays_model_results(self):
        import io
        import json
        from hashlib import sha256
        from unittest.mock import patch

        from fastapi.testclient import TestClient
        from langgraph.checkpoint.postgres import PostgresSaver

        from aireg_agent import postgres
        from aireg_agent.http_api import app
        from aireg_agent.smartrouter import MODEL, SmartRouter

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        owner = uuid4().hex * 2
        phases = []

        def model_response(request, *, timeout):
            payload = json.loads(request.data)
            data = json.loads(payload["messages"][1]["content"])
            if data.get("phase") == "plan":
                phases.append("plan")
                content = {"questionIds": data["questionIds"]}
            else:
                phases.append("synthesis")
                content = {"extracts": [
                    {"questionId": question, "evidenceId": 0, "quote": rows[0]["text"]}
                    for question, rows in data.items()
                ]}
            return io.BytesIO(json.dumps({
                "model": MODEL,
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}],
            }).encode())

        adapter = SmartRouter("offline-model-fixture", open_request=model_response)
        env = {
            "AIREG_AGENT_API_ENABLED": "1",
            "AIREG_AGENT_ENABLE_SMARTROUTER": "1",
            "AIREG_AGENT_SMARTROUTER_API_KEY": "offline-model-fixture",
            "AIREG_AGENT_AUTHORIZED_CALLERS": sha256(owner.encode()).hexdigest(),
            "AIREG_AGENT_DATABASE_URL": url,
        }
        payload = {"scenario": {"organisation_role": "provider", "jurisdiction": "EU",
                                "research_goals": ["literacy"]}, "max_tool_calls": 2, "use_model": True}
        headers = {"Authorization": f"Bearer {owner}", "Idempotency-Key": uuid4().hex}
        with (patch.dict(os.environ, env, clear=True),
              patch("aireg_agent.http_api.SmartRouter", return_value=adapter),
              patch.object(postgres, "PostgresSaver", wraps=PostgresSaver) as checkpointer,
              patch.object(postgres, "admitted_model", wraps=postgres.admitted_model) as admission,
              TestClient(app) as client):
            start = client.post("/api/runs", json=payload, headers=headers)
            replay = client.post("/api/runs", json=payload, headers=headers)

        self.assertEqual(start.status_code, 200, start.text)
        result = start.json()
        self.assertEqual(result["status"], "completed")
        self.assertIn("planning_verified", result["events"])
        self.assertIn("fixture_synthesis_verified", result["events"])
        self.assertEqual(replay.json(), result)
        self.assertEqual(phases, ["plan", "synthesis"])
        checkpoint_sessions = {call.args[0] for call in checkpointer.call_args_list}
        control_sessions = {call.args[0] for call in admission.call_args_list}
        self.assertEqual(len(checkpoint_sessions), 2)
        self.assertEqual(len(control_sessions), 2)
        self.assertTrue(checkpoint_sessions.isdisjoint(control_sessions))
        with postgres_runs(url, owner) as (db, runs):
            rows = db.execute("SELECT phase, result FROM agent_model_attempts WHERE run_id=%s ORDER BY phase",
                              (result["runId"],)).fetchall()
            self.assertEqual([row["phase"] for row in rows], ["plan", "synthesis"])
            self.assertTrue(all(row["result"] for row in rows))
            used = db.execute(
                "SELECT used FROM agent_admission WHERE scope=%s ORDER BY hour DESC LIMIT 1",
                (f"model:{runs.owner_digest}",),
            ).fetchone()
            self.assertEqual(used["used"], 2)

    def test_active_cancellation_is_durable_and_stops_at_next_tool_or_model_boundary(self):
        from concurrent.futures import ThreadPoolExecutor
        from hashlib import sha256
        from threading import Event
        from unittest.mock import Mock, patch

        from fastapi.testclient import TestClient

        from aireg_agent.evidence import FixtureIndex
        from aireg_agent.http_api import app

        url = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(url)
        for delayed_phase in ("tool", "model"):
            with self.subTest(delayed_phase=delayed_phase):
                owner, foreign = uuid4().hex * 2, uuid4().hex * 2
                entered, release = Event(), Event()

                def wait():
                    entered.set()
                    self.assertTrue(release.wait(9), "Active command was not released")

                def search(tool, question, jurisdiction, **_options):
                    if delayed_phase == "tool":
                        wait()
                    return FixtureIndex().invoke(tool, question, jurisdiction)["evidence"]

                def plan(phase, context):
                    if delayed_phase == "model":
                        wait()
                    return {"questionIds": context["questionIds"]}

                index = Mock(origin="https://fixture-index.vercel.app")
                index.search.side_effect = search
                model = Mock()
                model.plan.side_effect = plan
                env = {
                    "AIREG_AGENT_API_ENABLED": "1",
                    "AIREG_AGENT_ENABLE_INDEX": "1",
                    "AIREG_AGENT_INDEX_ORIGIN": index.origin,
                    "AIREG_AGENT_INDEX_BYPASS_SECRET": "fixture-index-bypass-credential",
                    "AIREG_AGENT_ENABLE_SMARTROUTER": "1",
                    "AIREG_AGENT_SMARTROUTER_API_KEY": "offline-model-fixture",
                    "AIREG_AGENT_AUTHORIZED_CALLERS": ",".join(
                        sha256(token.encode()).hexdigest() for token in (owner, foreign)
                    ),
                    "AIREG_AGENT_DATABASE_URL": url,
                }

                def headers(token, key):
                    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key}

                with (patch.dict(os.environ, env, clear=True),
                      patch("aireg_agent.http_api.IndexHttp", return_value=index),
                      patch("aireg_agent.http_api.SmartRouter", return_value=model),
                      TestClient(app) as client, TestClient(app) as operator, ThreadPoolExecutor(1) as executor):
                    start = client.post(
                        "/api/runs", json={"scenario": {"jurisdiction": "EU",
                            "research_goals": ["literacy", "application", "role_scope"]},
                            "max_tool_calls": 3, "use_model": True},
                        headers=headers(owner, uuid4().hex),
                    )
                    self.assertEqual(start.status_code, 200, start.text)
                    run = start.json()
                    self.assertEqual(run["status"], "awaiting_clarification")
                    path = f"/api/runs/{run['runId']}"
                    request_path = f"{path}/cancel-request"
                    key = uuid4().hex
                    cancellation = {"revision": 0}

                    def send(token=owner, revision=0, command_key=key):
                        return operator.post(request_path, json={"revision": revision},
                                             headers=headers(token, command_key))

                    pending = executor.submit(
                        client.post, f"{path}/clarify", json={"revision": 0, "role": "provider"},
                        headers=headers(owner, uuid4().hex),
                    )
                    try:
                        self.assertTrue(entered.wait(5), "Graph did not reach delayed stage")
                        self.assertEqual(send(foreign).status_code, 409)
                        self.assertEqual(send(revision=1).status_code, 409)
                        accepted = send()
                        self.assertEqual(accepted.status_code, 202, accepted.text)
                        self.assertEqual(accepted.json(), {"contract": "agent.cancel.v1",
                            "runId": run["runId"], **cancellation, "status": "cancellation_requested"})
                        self.assertEqual(send().json(), accepted.json())
                        self.assertEqual(send(command_key=uuid4().hex).status_code, 409)
                        self.assertFalse(pending.done())
                    finally:
                        release.set()
                    finished = pending.result(timeout=5)
                    self.assertEqual(finished.status_code, 200, finished.text)
                    body = finished.json()
                    self.assertEqual(body["status"], "cancelled")
                    self.assertEqual(body["revision"], 1)
                    self.assertEqual(body["events"].count("run_cancelled"), 1)
                    self.assertEqual(body["brief"]["stopReason"], "operator_cancelled")
                    self.assertEqual(send().json(), accepted.json())
                    self.assertEqual(send(revision=1, command_key=uuid4().hex).json()["status"],
                                     "already_finished")
                    index.search.assert_called_once()
                    self.assertEqual(model.plan.call_count, int(delayed_phase == "model"))
                    model.synthesize.assert_not_called()
