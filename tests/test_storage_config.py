import unittest
from urllib.parse import urlsplit

import certifi
from aireg_agent.storage_config import database_url

class StorageBindingTests(unittest.TestCase):
    def test_production_requires_the_scoped_binding(self):
        env = {
            "VERCEL": "1", "VERCEL_ENV": "production",
            "AGENT_STORAGE_DATABASE_URL_UNPOOLED": "postgresql://admin:secret@ep-owner.neon.tech/database",
            "AIREG_AGENT_RUNTIME_PASSWORD": "b" * 64,
        }
        self.assertIsNone(database_url(env))
        binding = "postgresql://ep-runtime.neon.tech/agent"
        result = urlsplit(database_url({**env, "AIREG_AGENT_RUNTIME_ENDPOINT": binding}))
        self.assertEqual(result.username, "aireg_agent_production_runtime")
        self.assertEqual(result.hostname, "ep-runtime.neon.tech")
        self.assertEqual(result.path, "/agent")
        for endpoint in (env["AGENT_STORAGE_DATABASE_URL_UNPOOLED"], binding + "?sslmode=disable"):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "Invalid Agent runtime storage"):
                database_url({**env, "AIREG_AGENT_RUNTIME_ENDPOINT": endpoint})

    def test_direct_integration_binding(self):
        self.assertEqual(database_url({'AGENT_STORAGE_DATABASE_URL_UNPOOLED': 'direct', 'AGENT_STORAGE_DATABASE_URL': 'pooled'}), 'direct')
        self.assertEqual(database_url({'AIREG_AGENT_DATABASE_URL': 'explicit', 'AGENT_STORAGE_DATABASE_URL_UNPOOLED': 'direct'}), 'explicit')
        self.assertIsNone(database_url({'AGENT_STORAGE_DATABASE_URL': 'pooled'}))
        self.assertIsNone(database_url({'VERCEL': '1', 'AIREG_AGENT_DATABASE_URL': 'owner',
                                        'AGENT_STORAGE_DATABASE_URL_UNPOOLED': 'owner'}))

    def test_scoped_runtime_url_is_direct_and_discards_owner_credentials(self):
        from urllib.parse import parse_qs
        password = "c" * 64
        env = {
            "AGENT_STORAGE_DATABASE_URL_UNPOOLED": "postgresql://admin:admin-secret@ep-agent.neon.tech/agent_dev?sslmode=require",
            "AIREG_AGENT_RUNTIME_PASSWORD": password,
        }
        result = urlsplit(database_url(env))
        self.assertEqual(result.username, "aireg_agent_runtime")
        self.assertEqual(result.password, password)
        self.assertEqual(result.hostname, "ep-agent.neon.tech")
        self.assertEqual(parse_qs(result.query), {"sslmode": ["verify-full"],
                                                 "sslrootcert": [certifi.where()],
                                                 "channel_binding": ["require"]})
        self.assertEqual(result.path, "/agent_dev")
        self.assertIsNone(database_url({"AIREG_AGENT_RUNTIME_PASSWORD": password}))
        with self.assertRaisesRegex(ValueError, "Invalid Agent runtime storage"):
            database_url({**env, "AIREG_AGENT_RUNTIME_PASSWORD": "invalid"})
        with self.assertRaisesRegex(ValueError, "Invalid Agent runtime storage"):
            database_url({**env, "AGENT_STORAGE_DATABASE_URL_UNPOOLED": "postgresql://a:b@ep-agent-pooler.neon.tech/agent_dev"})
