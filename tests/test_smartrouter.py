import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError, URLError

from aireg_agent.evidence import FixtureIndex, READ_TOOL, validated_evidence
from aireg_agent.service import RunError, local_runs, model_synthesis
from aireg_agent.smartrouter import (
    ENDPOINT, MODEL, ModelBudgetLimit, ModelMonthlyLimit, ModelOutputInvalid,
    ModelRequestLimit, ModelUnavailable, SmartRouter,
)

OWNER = "local-test-" + "0" * 40


def evidence():
    response = FixtureIndex().invoke(READ_TOOL, "literacy", "EU")
    return [{"question": "literacy", "evidence": validated_evidence(response)}]


def completion(findings, *, quote=None, model=MODEL):
    quote = findings[0]["evidence"][0]["text"] if quote is None else quote
    return io.BytesIO(json.dumps({
        "model": model,
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
            "extracts": [{"questionId": "literacy", "evidenceId": 0, "quote": quote}],
        })}}],
    }).encode())


class SmartRouterControls(unittest.TestCase):
    def test_gateway_limits_are_distinguished_without_exposing_provider_details(self):
        cases = (
            (429, {"code": "monthly_budget_exceeded", "message": "internal key reference"}, ModelMonthlyLimit),
            (402, {"message": "Monthly budget reached."}, ModelMonthlyLimit),
            (403, {"code": "budget_exceeded"}, ModelBudgetLimit),
            (429, {"code": "rate_limit_exceeded"}, ModelRequestLimit),
            (402, {"message": "Payment unavailable."}, ModelUnavailable),
            (503, {"message": "Unrelated outage."}, ModelUnavailable),
        )
        for status, payload, expected in cases:
            with self.subTest(status=status, payload=payload):
                def open_request(request, *, timeout):
                    raise HTTPError(ENDPOINT, status, "Rejected", {}, io.BytesIO(json.dumps({"error": payload}).encode()))
                with self.assertRaises(expected) as caught:
                    SmartRouter("fixture-token", open_request=open_request).synthesize(evidence())
                self.assertIs(type(caught.exception), expected)
                self.assertEqual(str(caught.exception), "")

    def test_historical_prompt_fits_the_existing_model_and_validation_limits(self):
        source = {"id": 0, "provision": "art_35", "text": "Synthetic data assessment evidence."}
        context = {"historicalEvidenceOnly": True, "reported_facts": {},
                   "goals": [{"goalId": "EU", "evidence": [source]}]}
        safe = "Check how the described assessment relates to risks in the proposed use."
        responses = [safe, "Check what the organisation must do before using the system."]
        requests = []

        def opener(request, *, timeout):
            body = json.loads(request.data)
            requests.append(body)
            self.assertEqual(timeout, 12)
            self.assertEqual(body["max_tokens"], 750)
            self.assertIn("360 characters", body["messages"][0]["content"])
            self.assertIn("zero-based IDs", body["messages"][0]["content"])
            self.assertIn("must, shall, current, currently", body["messages"][0]["content"])
            self.assertEqual(json.loads(body["messages"][1]["content"]), context)
            return io.BytesIO(json.dumps({
                "model": MODEL,
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"findings": [{
                    "goalId": "EU", "commentary": responses.pop(0), "factRefs": [], "evidenceRefs": [0],
                }]})}}],
            }).encode())

        adapter = SmartRouter("fixture-test-token", open_request=opener)
        self.assertEqual(adapter.comment(context)["EU"]["commentary"], safe)
        with self.assertRaises(ModelOutputInvalid):
            adapter.comment(context)
        self.assertEqual(len(requests), 2)

    def test_one_extract_preserves_literal_evidence_and_request_limits(self):
        findings = evidence()

        def opener(request, *, timeout):
            self.assertEqual(request.full_url, ENDPOINT)
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture-test-token")
            self.assertEqual(timeout, 12)
            request_body = json.loads(request.data)
            self.assertFalse(request_body["allow_fallback"])
            self.assertEqual(request_body["model"], MODEL)
            self.assertEqual(request_body["max_tokens"], 400)
            return completion(findings)

        adapter = SmartRouter("fixture-test-token", open_request=opener)
        result = adapter.synthesize(findings)
        self.assertEqual(result["literacy"]["quote"], findings[0]["evidence"][0]["text"])

    def test_invented_quote_wrong_model_and_oversized_response_fail_closed(self):
        findings = evidence()
        for build in (
            lambda: completion(findings, quote="invented"),
            lambda: completion(findings, model="fallback"),
            lambda: io.BytesIO(b"x" * 25_000),
        ):
            adapter = SmartRouter("fixture-test-token", open_request=lambda *_a, **_k: build())
            with self.assertRaises(ModelOutputInvalid):
                adapter.synthesize(findings)

    def test_fixture_mode_default_and_explicit_live_opt_in(self):
        calls = []

        def opener(*_args, **_kwargs):
            calls.append(1)
            return completion(evidence())

        scenario = {"organisation_role": "provider", "include_timing": False, "jurisdiction": "EU"}
        model = SmartRouter("fixture-test-token", open_request=opener)
        with TemporaryDirectory() as root:
            path = Path(root) / "checkpoints.sqlite"
            with local_runs(path, OWNER, smartrouter=model) as runs:
                with self.assertRaisesRegex(RunError, "disabled"):
                    runs.start(scenario, 1, "allowed", "smartrouter_fixture")
            with local_runs(path, OWNER, smartrouter=model, synthesis_enabled=True) as runs:
                default = runs.start(scenario, 1, "allowed")
                denied = runs.start(scenario, 1, "denied", "smartrouter_fixture")
                self.assertEqual(calls, [])
                live = runs.start(scenario, 1, "allowed", "smartrouter_fixture")
                self.assertEqual(calls, [1])
                self.assertEqual(runs.status(live["runId"]), live)
        self.assertEqual(default["synthesis"], {"mode": "fixtures", "model": None})
        self.assertEqual(denied["brief"]["stopReason"], "policy_denied")
        self.assertEqual(live["synthesis"]["model"], MODEL)
        self.assertEqual(live["status"], "completed")

    def test_ambiguous_failure_is_never_retried_for_same_run(self):
        calls = []

        def opener(*_args, **_kwargs):
            calls.append(1)
            raise URLError("private transport detail")

        findings = evidence()
        adapter = SmartRouter("fixture-test-token", open_request=opener)
        with TemporaryDirectory() as root:
            path = Path(root) / "checkpoints.sqlite"
            for _ in range(2):
                with self.assertRaises(ModelUnavailable) as error:
                    model_synthesis(path, adapter)("same-run", findings)
                self.assertNotIn("private transport detail", str(error.exception))
        self.assertEqual(calls, [1])
