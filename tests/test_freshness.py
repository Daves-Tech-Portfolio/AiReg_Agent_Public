from hashlib import sha256
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from aireg_agent.evidence import FixtureIndex, READ_TOOL
from aireg_agent.freshness import compare_published
from aireg_agent.http_api import app
from aireg_agent.index_http import IndexDenied

BEFORE = {"version": "fixture.before", "as_of": "2024-07-12"}
AFTER = {"version": "fixture.after", "as_of": "2025-02-02"}


class PublishedFixture:
    def __init__(self, defect=None):
        self.defect = defect
        self.calls = []

    def search(self, tool, goal, jurisdiction, *, version, query_variant, as_of):
        self.calls.append((tool, goal, jurisdiction, version, query_variant, as_of))
        if self.defect == "denied" and version == AFTER["version"]:
            raise IndexDenied
        fixture = FixtureIndex().invoke(tool, goal, jurisdiction)
        row = fixture["evidence"][0]
        row["indexVersion"] = BEFORE["version"] if self.defect == "wrong_version" else version
        row["indexGeneration"] = 7 if self.defect == "drift" and version == AFTER["version"] else 6
        if version == AFTER["version"] and self.defect != "unchanged":
            row["text"] = "After-version published change in the selected evidence."
        return [row]


class FreshnessTests(unittest.TestCase):
    def test_published_comparison_pins_both_versions_and_returns_cited_review_only(self):
        index = PublishedFixture()
        report = compare_published(index, "literacy", BEFORE, AFTER)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["scope"], "published_versions_only")
        self.assertTrue(report["humanReviewRequired"])
        self.assertTrue(report["selectedEvidenceChanged"])
        self.assertEqual(report["suggestedAction"], "review_selected_difference")
        self.assertEqual([call[0] for call in index.calls], [READ_TOOL, READ_TOOL])
        self.assertEqual([call[3] for call in index.calls], [BEFORE["version"], AFTER["version"]])
        self.assertEqual([call[5] for call in index.calls], [BEFORE["as_of"], AFTER["as_of"]])
        self.assertEqual(len(report["snapshots"]["before"]["citations"]), 1)
        self.assertEqual(len(report["snapshots"]["after"]["citations"]), 1)
        same = compare_published(PublishedFixture("unchanged"), "literacy", BEFORE, AFTER)
        self.assertIs(same["selectedEvidenceChanged"], False)

    def test_missing_generation_or_denied_read_is_partial_and_never_falls_back(self):
        for defect, reason, calls in (
            ("wrong_version", "inconsistent_evidence", 2),
            ("drift", "inconsistent_evidence", 2),
            ("denied", "policy_denied", 2),
        ):
            with self.subTest(defect=defect):
                index = PublishedFixture(defect)
                report = compare_published(index, "literacy", BEFORE, AFTER)
                self.assertEqual(report["status"], "partial")
                self.assertEqual(report["stopReason"], reason)
                self.assertIsNone(report["selectedEvidenceChanged"])
                self.assertNotIn("after", report["snapshots"])
                self.assertEqual(len(index.calls), calls)

    def test_requires_operator_allowlist_before_reading(self):
        ordinary = "fixture-ordinary-" + "b" * 40
        reviewer = "fixture-reviewer-" + "a" * 40
        def digest(token):
            return sha256(token.encode()).hexdigest()

        env = {"AIREG_AGENT_API_ENABLED": "1", "AIREG_AGENT_ENABLE_INDEX": "1",
               "AIREG_AGENT_ENABLE_FRESHNESS": "1", "VERCEL": "1",
               "AIREG_AGENT_AUTHORIZED_CALLERS": ",".join((digest(ordinary), digest(reviewer))),
               "AIREG_AGENT_FRESHNESS_CALLERS": digest(reviewer)}
        with patch.dict(os.environ, env, clear=True), patch("aireg_agent.http_api.IndexHttp") as adapter, TestClient(app) as client:
            response = client.post("/api/freshness-investigations",
                                   json={"goal": "literacy", "before": BEFORE, "after": AFTER},
                                   headers={"Authorization": f"Bearer {ordinary}"})
        self.assertEqual(response.status_code, 403)
        adapter.assert_not_called()

    def test_refuses_same_versions_and_backwards_dates(self):
        index = PublishedFixture()
        with self.assertRaisesRegex(ValueError, "distinct versions"):
            compare_published(index, "literacy", BEFORE, {**AFTER, "version": BEFORE["version"]})
        with self.assertRaisesRegex(ValueError, "increasing dates"):
            compare_published(index, "literacy", AFTER, BEFORE)
        self.assertEqual(index.calls, [])
