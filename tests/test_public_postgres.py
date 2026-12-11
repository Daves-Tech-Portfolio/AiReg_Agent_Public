from contextlib import contextmanager
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from aireg_agent.postgres import admit_public_start, execute, migrate, postgres_runs, prune_expired, RunLimited
from aireg_agent.public_access import PublicIdentity, public_context


@unittest.skipUnless(os.getenv("AIREG_AGENT_PUBLIC_TEST_DATABASE_URL"), "Disposable public admission database not configured")
class PublicPostgresTests(unittest.TestCase):
    def test_caps_replay_and_retention_are_durable_and_atomic(self):
        url = os.environ["AIREG_AGENT_PUBLIC_TEST_DATABASE_URL"]
        self.assertIn(urlsplit(url).hostname, ("localhost", "127.0.0.1"))
        self.assertEqual(urlsplit(url).path, "/agent_public_test")
        migrate(url)

        @contextmanager
        def identity(owner, network="a" * 64):
            token = public_context.set(PublicIdentity(owner, network))
            try:
                yield
            finally:
                public_context.reset(token)

        with psycopg.connect(url, autocommit=True, row_factory=dict_row) as db:
            db.execute("DELETE FROM agent_admission")
            owner = uuid4().hex * 2
            payload = {"scenario": {"organisation_role": None, "jurisdiction": "EU", "include_timing": False}, "max_tool_calls": 0}
            key = uuid4().hex
            with identity(owner), postgres_runs(url, owner) as (connection, runs):
                first = execute(connection, runs, "start", payload, key, prepare=True)
                self.assertEqual(first, execute(connection, runs, "start", payload, key, prepare=True))
                result = execute(connection, runs, "start", payload, key)
                self.assertEqual(result, execute(connection, runs, "start", payload, key))
            used = db.execute("SELECT used FROM agent_admission WHERE scope=%s ORDER BY hour DESC LIMIT 1",
                              ("public_start:" + "a" * 64,)).fetchone()["used"]
            self.assertEqual(used, 1, "Prepare, start and exact replay charge one new run")
            for _ in range(2):
                rotated = uuid4().hex * 2
                with identity(rotated), postgres_runs(url, rotated) as (connection, runs):
                    execute(connection, runs, "start", payload, uuid4().hex, prepare=True)
            rotated = uuid4().hex * 2
            with identity(rotated), postgres_runs(url, rotated) as (connection, runs):
                with self.assertRaises(RunLimited):
                    execute(connection, runs, "start", payload, uuid4().hex, prepare=True)
            self.assertEqual(db.execute("SELECT used FROM agent_admission WHERE scope='public_start:global'").fetchone()["used"], 3)
            self.assertEqual(db.execute("SELECT used FROM agent_admission WHERE scope='public_day:global'").fetchone()["used"], 3)

            db.execute("DELETE FROM agent_admission WHERE scope LIKE 'public_start:%'")
            # Different networks still share a 20-start public hourly ceiling.
            for index in range(20):
                admit_public_start(db, f"{index:064x}")
            with self.assertRaises(RunLimited):
                admit_public_start(db, "f" * 64)
            self.assertIsNone(db.execute("SELECT 1 FROM agent_admission WHERE scope=%s", ("public_start:" + "f" * 64,)).fetchone())

            db.execute("DELETE FROM agent_admission WHERE scope LIKE 'public_start:%'")
            db.execute("UPDATE agent_admission SET used=80 WHERE scope='public_day:global'")
            with self.assertRaises(RunLimited) as limited:
                admit_public_start(db, "b" * 64)
            self.assertIn("daily", str(limited.exception))
            self.assertIsNone(db.execute("SELECT 1 FROM agent_admission WHERE scope='public_start:global'").fetchone(),
                              "Daily denial rolls hourly reservations back")
            db.execute("UPDATE agent_admission SET hour=date_trunc('day',now())-interval '1 day' WHERE scope='public_day:global'")
            prune_expired(db)
            self.assertEqual(db.execute("SELECT used FROM agent_admission WHERE scope='public_day:global'").fetchone()["used"], 80,
                             "Daily counters survive ordinary two-hour pruning")
