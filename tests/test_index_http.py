import io
import json
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from aireg_agent.evidence import FixtureIndex, MalformedEvidence, READ_TOOL
from aireg_agent.index_http import (
    IndexConfigurationError, IndexDenied, IndexHttp, IndexNotCurrent, IndexUnavailable, REQUEST_TIMEOUT,
)
from aireg_agent.service import RunError, local_runs
from aireg_agent.telemetry import operation

ORIGIN = "https://owned-index.vercel.app"
SECRET = "test-token-for-protected-preview"
OWNER = "local-test-" + "0" * 40
SCENARIO = {"organisation_role": "deployer", "include_timing": True, "jurisdiction": "EU"}


def payload(question="literacy", version="release-v1", generation=8):
    response = FixtureIndex().invoke(READ_TOOL, question, "EU")
    response["mode"] = "hybrid"
    response["freshness"] = {"state": "checked", "currentLawUsable": True,
                             "asOf": "2026-12-09", "reason": "source_checks_current"}
    row = response["evidence"][0]
    row.update({
        "indexVersion": version,
        "indexGeneration": generation,
        "version": "eu-act-2024",
        "url": "https://eur-lex.europa.eu/eli/reg/2024/1689/oj/eng#art_4",
    })
    return response


class Response(io.BytesIO):
    def __init__(self, body, content_type="application/json", code=200):
        super().__init__(json.dumps(body).encode())
        self.code = code
        self.headers = Message()
        self.headers["Content-Type"] = content_type

    def getcode(self):
        return self.code


class OwnedIndexTests(unittest.TestCase):
    def test_rejects_untrusted_origin_without_connecting(self):
        for origin in ["http://owned-index.vercel.app", "https://a:b@owned-index.vercel.app",
                       "https://owned-index.vercel.app/unexpected", "https://owned-index.vercel.app?q=1",
                       "https://owned-index.vercel.app#section", "https://127.0.0.1",
                       "https://owned-index.vercel.app:444", "https://owned-index.vercel.app\\@external.test"]:
            with self.subTest(origin=origin), self.assertRaises(IndexConfigurationError):
                IndexHttp(origin, SECRET)

    def test_only_fixed_get_with_scoped_auth_and_bounded_query(self):
        hits = []

        def opener(request, *, timeout):
            hits.append(request)
            parts = urlsplit(request.full_url)
            self.assertEqual(f"{parts.scheme}://{parts.netloc}", ORIGIN)
            self.assertEqual(parts.path, "/api/search")
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("X-vercel-protection-bypass"), SECRET)
            self.assertEqual(timeout, REQUEST_TIMEOUT)
            query = parse_qs(parts.query)
            self.assertEqual(query["version"], ["release-v1"])
            self.assertEqual(query["mode"], ["hybrid"])
            self.assertEqual(query["fallback"], ["lexical"])
            self.assertEqual(query["limit"], ["5"])
            self.assertEqual(query["jurisdiction"], ["EU"])
            return Response(payload())

        client = IndexHttp(ORIGIN, SECRET, open_request=opener)
        evidence = client.search(READ_TOOL, "literacy", "EU", version="release-v1")
        self.assertEqual(evidence[0]["indexVersion"], "release-v1")
        with self.assertRaises(IndexDenied):
            client.search("some.external.tool", "literacy", "EU")
        with self.assertRaises(IndexDenied):
            client.search(READ_TOOL, "https://external.test", "EU")
        self.assertEqual(len(hits), 1)

    def test_accepts_only_explicit_lexical_fallback_for_hybrid(self):
        for reason in ("query_embedding_unavailable", "historical_vectors_retired",
                       "query_vectors_unavailable"):
            with self.subTest(reason=reason):
                response = {**payload(), "mode": "lexical", "requestedMode": "hybrid", "reason": reason}
                adapter = IndexHttp(ORIGIN, SECRET, open_request=lambda *a, **kw: Response(response))
                self.assertTrue(adapter.search(READ_TOOL, "literacy", "EU"))

        for metadata in ({}, {"requestedMode": "hybrid"}, {"requestedMode": "vector",
                         "reason": "query_embedding_unavailable"},
                         {"requestedMode": "hybrid", "reason": "policy_denied"}):
            with self.subTest(metadata=metadata), self.assertRaises(MalformedEvidence):
                response = {**payload(), "mode": "lexical", **metadata}
                adapter = IndexHttp(ORIGIN, SECRET, open_request=lambda *a, **kw: Response(response))
                adapter.search(READ_TOOL, "literacy", "EU")

    def test_operator_can_pin_lexical_without_fallback(self):
        def opener(request, **kwargs):
            query = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(query["mode"], ["lexical"])
            self.assertNotIn("fallback", query)
            return Response({**payload(), "mode": "lexical"})

        adapter = IndexHttp(ORIGIN, SECRET, retrieval_mode="lexical", open_request=opener)
        self.assertTrue(adapter.search(READ_TOOL, "literacy", "EU"))
        with self.assertRaises(IndexConfigurationError):
            IndexHttp(ORIGIN, SECRET, retrieval_mode="vector")

    def test_agent_search_sends_prompt_only_in_private_hybrid_body(self):
        token = "fixture-index-service-" + "s" * 32
        prompt = "Our support team uses an assistant. What staff training should we provide?"
        bodies = []

        def opener(request, *, timeout):
            self.assertEqual(request.full_url, ORIGIN + "/api/search")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + token)
            self.assertEqual(request.get_header("Content-type"), "application/json")
            body = json.loads(request.data)
            bodies.append(body)
            return Response({**payload(), "mode": body["mode"]})

        index = IndexHttp(ORIGIN, search_token=token, open_request=opener)
        self.assertTrue(index.search(READ_TOOL, "literacy", "EU", semantic_query=prompt))
        self.assertTrue(index.search(READ_TOOL, "literacy", "EU", retrieval_mode="lexical",
                                     semantic_query=prompt))
        self.assertEqual(bodies[0]["semanticQuery"], prompt)
        self.assertNotEqual(bodies[0]["query"], prompt)
        self.assertEqual(bodies[0]["fallback"], "lexical")
        self.assertNotIn("semanticQuery", bodies[1])
        self.assertNotIn("fallback", bodies[1])
        with self.assertRaises(MalformedEvidence):
            index.search(READ_TOOL, "literacy", "EU", semantic_query="é" * 301)
        self.assertEqual(len(bodies), 2)

    def test_pending_packet_uses_fixed_get_with_scoped_credential_and_trace_session(self):
        read_credential = "scoped-review-test-credential"

        def opener(request, *, timeout):
            parts = urlsplit(request.full_url)
            self.assertEqual(f"{parts.scheme}://{parts.netloc}", ORIGIN)
            self.assertEqual(parts.path, "/api/review-packets")
            self.assertEqual(parse_qs(parts.query), {"celex": ["32021R0001(01)"], "limit": ["1"]})
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("Authorization"), f"Bearer {read_credential}")
            self.assertEqual(request.get_header("X-vercel-protection-bypass"), SECRET)
            self.assertEqual(request.get_header("X-aireg-session-id"), "review-session")
            self.assertEqual(timeout, 3)
            return Response({"contract": "index.review.v1"})

        with operation("agent.freshness.pending", "review-session"):
            result = IndexHttp(ORIGIN, SECRET, open_request=opener).review_packet(
                "32021R0001(01)", read_credential, timeout=3,
            )
        self.assertEqual(result, {"contract": "index.review.v1"})

    def test_freshness_is_required_and_historical_edition_is_bound_to_request_date(self):
        current = payload()
        checks = [
            (None, "source_freshness_unverified"),
            ({"state": "review_pending", "currentLawUsable": False}, "source_update_pending_review"),
            ({"state": "stale", "currentLawUsable": False}, "source_freshness_stale"),
            ({"state": "withdrawn", "currentLawUsable": False}, "source_withdrawn"),
            ({"state": "historical", "currentLawUsable": True}, "source_freshness_unverified"),
        ]
        for freshness, reason in checks:
            with self.subTest(reason=reason):
                current["freshness"] = {**freshness, "asOf": "2026-12-09"} if freshness else None
                adapter = IndexHttp(ORIGIN, SECRET, open_request=lambda *a, **kw: Response(current))
                with self.assertRaises(IndexNotCurrent) as blocked:
                    adapter.search(READ_TOOL, "literacy", "EU")
                self.assertEqual(blocked.exception.reason, reason)

        current["freshness"] = {"state": "historical", "currentLawUsable": True, "asOf": "2025-02-02"}
        adapter = IndexHttp(ORIGIN, SECRET, open_request=lambda *a, **kw: Response(current))
        self.assertTrue(adapter.search(READ_TOOL, "literacy", "EU", as_of="2025-02-02"))
        with self.assertRaises(IndexNotCurrent):
            adapter.search(READ_TOOL, "literacy", "EU", as_of="2025-02-03")

    def test_rejects_redirect_and_unofficial_source(self):
        bad = payload()
        bad["evidence"][0]["url"] = "https://eur-lex.europa.eu.bad.example/eli/reg/2024/1689#art_4"
        with self.assertRaises(MalformedEvidence):
            IndexHttp(ORIGIN, SECRET, open_request=lambda *_a, **_k: Response(bad)).search(
                READ_TOOL, "literacy", "EU",
            )

        def redirect(request, **_kwargs):
            raise HTTPError(request.full_url, 302, "redirect", {}, None)

        with self.assertRaises(IndexUnavailable):
            IndexHttp(ORIGIN, SECRET, open_request=redirect).search(READ_TOOL, "literacy", "EU")

    def test_pins_release_and_denies_generation_drift(self):
        versions = []

        def opener(request, **_kwargs):
            query = parse_qs(urlsplit(request.full_url).query)
            versions.append(query.get("version"))
            return Response(payload(generation=8 if len(versions) == 1 else 9))

        with TemporaryDirectory() as root:
            path = Path(root) / "checkpoints.sqlite"
            with local_runs(path, OWNER) as runs:
                with self.assertRaisesRegex(RunError, "enabled connection"):
                    runs.start(SCENARIO, 2, "allowed", evidence_source="index")
            with local_runs(path, OWNER, index=IndexHttp(ORIGIN, SECRET, open_request=opener)) as runs:
                result = runs.start(SCENARIO, 2, "allowed", evidence_source="index")

        self.assertEqual(versions, [None, ["release-v1"]])
        self.assertEqual(result["evidenceSource"], "index")
        self.assertIsNone(result["fixtureVersion"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["stopReason"], "inconsistent_evidence")
        self.assertEqual(len(result["brief"]["findings"]), 1)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_keeps_selected_mode_when_reopening_a_paused_run(self):
        modes = []

        def opener(request, **kwargs):
            query = parse_qs(urlsplit(request.full_url).query)
            modes.append(query["mode"][0])
            self.assertNotIn("fallback", query)
            return Response({**payload(), "mode": "lexical"})

        with TemporaryDirectory() as root:
            path = Path(root, "checkpoints.sqlite")
            first = IndexHttp(ORIGIN, SECRET, retrieval_mode="lexical", open_request=opener)
            with local_runs(path, OWNER, index=first) as runs:
                paused = runs.start({**SCENARIO, "organisation_role": None}, 2, "allowed",
                                    evidence_source="index")
            self.assertEqual(paused["status"], "awaiting_clarification")
            second = IndexHttp(ORIGIN, SECRET, retrieval_mode="hybrid", open_request=opener)
            with local_runs(path, OWNER, index=second) as runs:
                runs.clarify(paused["runId"], "deployer")
        self.assertEqual(modes, ["lexical", "lexical"])

    def test_denied_index_read_stops_without_fallback(self):
        calls = []

        def opener(request, **_kwargs):
            calls.append(request)
            raise HTTPError(request.full_url, 403, "provider-denial-detail", {}, None)

        with TemporaryDirectory() as root:
            path = Path(root) / "checkpoints.sqlite"
            with local_runs(path, OWNER, index=IndexHttp(ORIGIN, SECRET, open_request=opener)) as runs:
                result = runs.start(SCENARIO, 2, "allowed", evidence_source="index")

        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["stopReason"], "policy_denied")
        self.assertEqual(result["brief"]["findings"], [])
        self.assertNotIn("provider-denial-detail", json.dumps(result))
