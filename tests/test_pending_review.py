from copy import deepcopy
from hashlib import sha256
from time import monotonic
import os
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from aireg_agent.http_api import app
from aireg_agent.index_http import IndexDenied
from aireg_agent.pending_review import investigate_pending

CELEX = "32026R1744"
URL = "https://eur-lex.europa.eu/eli/reg/2026/1744/oj"
DISCOVERY_URL = "https://publications.europa.eu/resource/cellar/fixture"
SECRET = "review-read-only-" + "a" * 32
PACKET = {
    "contract": "index.review.v1",
    "asOf": "2026-12-09",
    "activeVersion": {"version": "current", "checksum": "a" * 64, "sourceUrl": URL,
                      "publicationDate": "2026-12-01", "effectiveFrom": "2026-12-02"},
    "packets": [{
        "celex": CELEX, "subject": "AI regulatory lead", "relationship": "amends",
        "status": "pending_review", "checkedAt": "2026-12-09T12:00:00+00:00", "officialUrls": [DISCOVERY_URL],
        "provenance": [{"uri": DISCOVERY_URL, "sha256": "b" * 64}],
        "stagedVersion": {"version": "proposed", "checksum": "b" * 64, "sourceUrl": URL,
                          "publicationDate": "2026-12-08", "effectiveFrom": None},
        "before": [{"provision": "Article 1", "title": "Scope", "text": "Prior text.",
                    "indexVersion": "current", "sourceVersion": "source-current", "sourceUrl": URL, "publicationDate": "2026-12-01",
                    "appliesFrom": None, "truncated": False}],
        "after": [{"provision": "Article 1", "title": "Scope", "text": "Proposed text.",
                   "indexVersion": "proposed", "sourceVersion": "source-proposed", "sourceUrl": URL, "publicationDate": "2026-12-08",
                   "appliesFrom": None, "truncated": True}],
        "uncertainty": ["pending_operator_review"],
    }],
    "hasMore": False,
}


class PendingReviewTests(unittest.TestCase):
    def test_genuine_pending_packet_is_cited_and_scoped_to_one_read(self):
        adapter = Mock()
        adapter.review_packet.return_value = deepcopy(PACKET)
        result = investigate_pending(adapter, SECRET, CELEX, monotonic() + 10)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["humanReviewRequired"])
        self.assertEqual(result["suggestedAction"], "review_cited_before_and_after")
        self.assertEqual(result["packet"]["before"][0]["sourceVersion"], "source-current")
        self.assertEqual(result["packet"]["after"][0]["sourceVersion"], "source-proposed")
        self.assertEqual(result["uncertainty"], ["excerpt_truncated", "pending_operator_review"])
        adapter.review_packet.assert_called_once_with(CELEX, SECRET, timeout=8)
        self.assertNotIn(SECRET, str(result))

    def test_unattached_lead_is_cited_but_requires_staging(self):
        adapter = Mock()
        adapter.review_packet.return_value = deepcopy(PACKET)
        adapter.review_packet.return_value["packets"][0].update(stagedVersion=None, before=[], after=[])
        result = investigate_pending(adapter, SECRET, CELEX, monotonic() + 10)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["suggestedAction"], "verify_and_stage_official_text")
        self.assertEqual(result["packet"]["officialUrls"], [DISCOVERY_URL])
        self.assertEqual(result["stopReason"], "comparison_evidence_incomplete")

    def test_non_official_evidence_status_drift_and_authority_denial_fail_closed(self):
        for key, value in (("officialUrls", ["https://invalid.example/text"]), ("status", "approved"),
                           ("celex", "32026R0230")):
            with self.subTest(field=key):
                adapter = Mock()
                adapter.review_packet.return_value = deepcopy(PACKET)
                adapter.review_packet.return_value["packets"][0][key] = value
                result = investigate_pending(adapter, SECRET, CELEX, monotonic() + 10)
                self.assertEqual(result["stopReason"], "review_evidence_unavailable")
                self.assertIsNone(result["packet"])
        adapter = Mock()
        adapter.review_packet.side_effect = IndexDenied
        result = investigate_pending(adapter, SECRET, CELEX, monotonic() + 10)
        self.assertEqual(result["stopReason"], "policy_denied")
        adapter.review_packet.assert_called_once()

    def test_wrong_release_pin_is_rejected_and_exhausted_deadline_does_not_read(self):
        adapter = Mock()
        adapter.review_packet.return_value = deepcopy(PACKET)
        adapter.review_packet.return_value["packets"][0]["before"][0]["indexVersion"] = "other"
        report = investigate_pending(adapter, SECRET, CELEX, monotonic() + 10)
        self.assertIsNone(report["packet"])
        self.assertEqual(report["stopReason"], "review_evidence_unavailable")
        self.assertEqual(adapter.review_packet.call_count, 1)

        report = investigate_pending(adapter, SECRET, CELEX, monotonic() - 1)
        self.assertEqual(report["stopReason"], "review_evidence_unavailable")
        self.assertEqual(adapter.review_packet.call_count, 1)

    def test_requires_separate_operator_digest_and_uses_durable_admission(self):
        ordinary = "standard-agent-caller-" + "a" * 32
        reviewer = "freshness-agent-caller-" + "a" * 32
        digest = lambda token: sha256(token.encode()).hexdigest()
        env = {
            "AIREG_AGENT_API_ENABLED": "1", "AIREG_AGENT_ENABLE_INDEX": "1",
            "AIREG_AGENT_ENABLE_PENDING_REVIEW": "1",
            "AIREG_AGENT_AUTHORIZED_CALLERS": f"{digest(ordinary)},{digest(reviewer)}",
            "AIREG_AGENT_PENDING_REVIEW_CALLERS": digest(reviewer),
            "AIREG_AGENT_INDEX_REVIEW_READ_SECRET": SECRET,
            "AIREG_AGENT_DATABASE_URL": "mock",
            "AIREG_AGENT_INDEX_ORIGIN": "https://fixture.vercel.app",
            "AIREG_AGENT_INDEX_BYPASS_SECRET": "x" * 32,
        }
        with (patch.dict(os.environ, env, clear=True), patch("aireg_agent.http_api.IndexHttp") as factory,
              patch("aireg_agent.http_api.postgres_runs") as connect,
              patch("aireg_agent.http_api.admit") as admit, patch("aireg_agent.http_api.mutation_slot"),
              TestClient(app) as client):
            factory.return_value.review_packet.return_value = deepcopy(PACKET)
            connect.return_value.__enter__.return_value = (Mock(), Mock())
            def send(token, celex=CELEX):
                return client.post("/api/freshness-investigations/pending", json={"celex": celex},
                                   headers={"Authorization": "Bearer " + token})
            self.assertEqual(send(ordinary).status_code, 403)
            self.assertEqual(send(reviewer, "https://invalid.example").status_code, 422)
            admit.assert_not_called()
            accepted = send(reviewer)
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(accepted.json()["scope"], "pending_source")
            admit.assert_called_once()
            factory.return_value.review_packet.assert_called_once()
