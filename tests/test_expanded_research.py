"""Offline expanded contract and graph regressions with synthetic passages."""

from copy import deepcopy
from hashlib import sha256
import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from psycopg.types.json import Jsonb

from aireg_agent.evidence import MalformedEvidence, READ_TOOL
from aireg_agent.expanded import (
    OFFICIAL_LINK_ONLY, READING_CHECKS, SINGAPORE_REUSE, parse_evidence, research_parts, resolve_jurisdictions, scope_issue,
)
from aireg_agent.http_api import app
from aireg_agent.index_http import IndexDenied, IndexHttp, IndexReleaseChanged
from aireg_agent.navigation import validate_commentary, validate_historical_commentary
from aireg_agent.postgres import execute, migrate, postgres_runs, read_progress
from aireg_agent.service import ResearchRuns
from aireg_agent.smartrouter import MODEL, ModelMonthlyLimit, SmartRouter
from aireg_agent.workflow import EXPANDED_GRAPH_VERSION, LEGACY_EXPANDED_GRAPH_VERSION, compile_workflow
from test_index_http import Response

ORIGIN = "https://test-index.vercel.app"
OWNER = "fixture-owner-" + "x" * 40
TOKEN = "fixture-index-token-" + "y" * 40
DAY = "2026-12-01"
RELEASE = "a" * 64
EU = "eu-gdpr-32016r0679-oj-en"
US = "us-fcra-15-usc-1681m-2024"
SG = "sg-pdpa-2012-2026-10-16"
IN = "in-dpdp-act-2023-enacted"
SA = "sa-pdpl-m19-m148-ar"
QUESTION = "What do the EU GDPR and United States FCRA say about the handling of data?"
FIRST_PART = "What does GDPR Article 35 say about assessment"
SECOND_PART = "What does the DSA Article 27 say about recommendations"
COMPOUND = FIRST_PART + "; " + SECOND_PART + "?"


def position(source, market, url, authority="statute", release=RELEASE, generation=8):
    return {"sourceId": source, "version": source, "indexVersion": release,
            "indexGeneration": generation, "provision": "art_5" if market == "EU" else "sec_10",
            "authority": authority, "jurisdiction": market, "edition": "Captured test edition",
            "snapshotDate": "2024-07-12", "title": source, "url": url,
            "text": "Synthetic passage for evaluating source provenance and quotation fidelity."}


def restricted_position(jurisdiction):
    source, url = {
        "IN": (IN, "https://www.meity.gov.in/static/uploads/fixture.pdf"),
        "SA": (SA, "https://dgp.sdaia.gov.sa/wps/portal/pdp/knowledgecenter"),
    }[jurisdiction]
    return {**position(source, jurisdiction, url), "text": f"Restricted synthetic passage for {jurisdiction}."}


def snapshot(rows, *, expected=None, release=RELEASE, generation=8, mode="hybrid", reason=None,
             requested_locators=None, missing_locators=None):
    return {"contract": "index.evidence.v1", "status": "ok" if rows else "no_evidence",
            "releaseId": release, "expandedGeneration": generation, "mode": mode,
            "historicalEvidenceOnly": True, "evidence": rows, "requestedInstruments": expected or [],
            "requestedLocators": requested_locators or [], "missingLocators": missing_locators or [],
            "freshness": {"state": "out_of_scope" if reason else "historical", "asOf": DAY,
                          "currentLawUsable": False, "reason": reason or "historical_edition_only"}}


def configured(open_request):
    return IndexHttp(ORIGIN, search_token=TOKEN, allow_expanded=True, open_request=open_request)


def expanded_scenario(**updates):
    return {"corpus": "expanded", "question": QUESTION, "as_of": DAY, "retrieval_mode": "hybrid",
            "organisation_role": None, "include_timing": False, **updates}


class ExpandedIndexAdapterTests(unittest.TestCase):
    def test_link_only_guard_validates_exact_identity_and_metadata(self):
        for market in ("IN", "SA"):
            old = restricted_position(market)
            link = {**{key: value for key, value in old.items() if key != "text"}, "delivery": OFFICIAL_LINK_ONLY}
            for row in (old, link, {**old, "delivery": OFFICIAL_LINK_ONLY}):
                evidence, _, _ = parse_evidence(snapshot([row]), market, DAY)
                self.assertNotIn("text", evidence[0])
                self.assertEqual(evidence[0]["delivery"], OFFICIAL_LINK_ONLY)
                self.assertEqual(evidence[0]["url"], old["url"])
            for row in ({**link, "authority": "regulation"}, {**link, "url": "https://example.org/act"},
                        {**link, "snapshotDate": "2027-01-01"}, {**link, "delivery": "excerpt"},
                        {**link, "version": "wrong"}, {**link, "sourceId": "different", "version": "different"}):
                with self.assertRaises(MalformedEvidence):
                    parse_evidence(snapshot([row]), market, DAY)
        with self.assertRaises(MalformedEvidence):
            parse_evidence(snapshot([{**restricted_position("SA"), "jurisdiction": "IN",
                                      "url": restricted_position("IN")["url"]}]), "IN", DAY)
        india = restricted_position("IN")
        with self.assertRaises(MalformedEvidence):
            parse_evidence(snapshot([{key: value for key, value in india.items() if key != "text"}]), "IN", DAY)

    def test_private_post_and_lexical_mode(self):
        calls = []
        passage = position(US, "US", "https://www.govinfo.gov/content/fixture")
        def respond(request, *, timeout):
            self.assertEqual(request.full_url, ORIGIN + "/api/search")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
            data = json.loads(request.data)
            calls.append(data)
            return Response(snapshot([passage], expected=[[US]], mode=data["mode"]))

        index = configured(respond)
        for mode in ("hybrid", "lexical"):
            rows, release, groups, actual, reason, locators = index.search_expanded(
                READ_TOOL, QUESTION, "US", as_of=DAY, retrieval_mode=mode, pin=(RELEASE, 8),
                source_id=US, authority="statute",
            )
            self.assertEqual((release, groups, actual, reason), ((RELEASE, 8), [[US]], mode, None))
            self.assertEqual(locators, {"requestedLocators": [], "missingLocators": []})
            self.assertEqual(rows[0]["text"], passage["text"])
            self.assertEqual(rows[0]["jurisdiction"], "US")
        self.assertEqual(calls[0]["semanticQuery"], QUESTION)
        self.assertEqual(calls[0]["fallback"], "lexical")
        self.assertNotIn("semanticQuery", calls[1])
        self.assertNotIn("fallback", calls[1])
        self.assertTrue(all(data["corpus"] == "expanded" and data["version"] == RELEASE
                            and data["sourceId"] == US and data["authority"] == "statute" for data in calls))

    def test_explicit_comparison_uses_verbatim_market_clauses_for_both_ranks(self):
        requests = []
        def respond(request, *, timeout):
            requests.append(json.loads(request.data))
            return Response(snapshot([]))
        query = "Compare EU GDPR impact assessments with US FCRA adverse-action notices"
        index = configured(respond)
        for market in ("EU", "US"):
            index.search_expanded(READ_TOOL, query, market, as_of=DAY, retrieval_mode="hybrid")
        self.assertEqual([item["query"] for item in requests],
                         ["Compare EU GDPR impact assessments", "US FCRA adverse-action notices"])
        self.assertTrue(all(item["semanticQuery"] == item["query"] for item in requests))
        shared = "Compare data review in the EU and US for our product."
        index.search_expanded(READ_TOOL, shared, "US", as_of=DAY, retrieval_mode="hybrid")
        self.assertEqual(requests[-1]["semanticQuery"], shared)
        self.assertEqual(requests[-1]["query"], shared)

    def test_evidence_contract_rejects_freshness_drift_and_unsafe_sources(self):
        base = position(US, "US", "https://www.govinfo.gov/content/fixture")
        for changes in ({"url": "https://example.test/fixture"}, {"url": "https://doi.org/10.1/fixture"},
                        {"jurisdiction": "EU"}, {"authority": "invented"}, {"indexGeneration": 9},
                        {"snapshotDate": "2026-12-02"}):
            with self.subTest(changes=changes), self.assertRaises(MalformedEvidence):
                parse_evidence(snapshot([{**base, **changes}]), "US", DAY)
        for altered in (
            {**snapshot([base]), "historicalEvidenceOnly": False},
            {**snapshot([base]), "freshness": {"state": "historical", "asOf": DAY, "currentLawUsable": True}},
            {**snapshot([base]), "freshness": {"state": "historical", "asOf": "2026-12-02", "currentLawUsable": False}},
        ):
            with self.assertRaises(MalformedEvidence):
                parse_evidence(altered, "US", DAY)
        # Empty selections must still confirm the same release.
        with self.assertRaises(MalformedEvidence):
            parse_evidence(snapshot([], generation=9), "US", DAY, pin=(RELEASE, 8))

    def test_singapore_reuse_is_required_and_preserved(self):
        row = position(SG, "SG", "https://sso.agc.gov.sg/Act/PDPA2012?ValidDate=20261016&ViewType=Pdf")
        with self.assertRaises(MalformedEvidence):
            parse_evidence(snapshot([row]), "SG", DAY)
        selected, *_ = parse_evidence(snapshot([{**row, **SINGAPORE_REUSE}]), "SG", DAY)
        self.assertEqual({key: selected[0][key] for key in SINGAPORE_REUSE}, SINGAPORE_REUSE)

    def test_expanded_search_requires_feature_gate_and_classifies_release_errors(self):
        def denied(*args, **kwargs):
            self.fail("Disabled or unauthorised plans must not call the Index.")
        for adapter in (IndexHttp(ORIGIN, search_token=TOKEN, open_request=denied),
                        IndexHttp(ORIGIN, "fixture-protected-preview-bypass", allow_expanded=True, open_request=denied)):
            with self.assertRaises(IndexDenied):
                adapter.search_expanded(READ_TOOL, QUESTION, "US", as_of=DAY, retrieval_mode="hybrid")

        for code, reason in ((409, "expanded_release_changed"), (503, "index_changed_during_request")):
            def reject(request, **kwargs):
                raise HTTPError(request.full_url, code, "error", {},
                                io.BytesIO(json.dumps({"error": reason}).encode()))
            with self.assertRaises(IndexReleaseChanged):
                configured(reject).search_expanded(READ_TOOL, QUESTION, "US", as_of=DAY, retrieval_mode="hybrid")

    def test_malformed_locator_metadata_cannot_cross_the_tool_boundary(self):
        for requested, missing in ((["art_5"], ["art_6"]), (["https://example.test/a"], []),
                                   (["art_4", "art_4"], [])):
            reply = snapshot([], requested_locators=requested, missing_locators=missing)
            with self.assertRaises(MalformedEvidence):
                configured(lambda *_a, **_kw: Response(reply)).search_expanded(
                    READ_TOOL, QUESTION, "EU", as_of=DAY, retrieval_mode="hybrid")


class ExpandedRunTests(unittest.TestCase):
    def run_research(self, responses, *, scenario=None, comment=None, max_reads=3):
        calls = []
        def get_response(request, **kwargs):
            value = json.loads(request.data)
            calls.append(value)
            response = responses[value["query"]] if value["query"] in responses else responses[value["jurisdiction"]]
            if isinstance(response, HTTPError):
                raise response
            return Response(response)
        index = configured(get_response)
        runs = ResearchRuns(compile_workflow(MemorySaver(), index=index, comment=comment), OWNER,
                            index_origin=index.origin, index_retrieval_mode=index.retrieval_mode)
        result = runs.start(scenario or expanded_scenario(), max_reads, "allowed",
                            "collaborative_model" if comment else "collaborative", "index")
        return result, calls

    def test_unrelated_prompt_cannot_trigger_expanded_research(self):
        outcome, reads = self.run_research({}, scenario=expanded_scenario(
            question="Suggest a film for a rainy weekend in the UK.", jurisdictions=["GB"],
        ), comment=lambda *_: self.fail("Unexpected paid commentary call"))
        self.assertEqual(outcome["brief"]["stopReason"], "research_focus_required")
        self.assertEqual(reads, [])

    def test_monthly_budget_keeps_official_links_and_exports_a_safe_event(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        scenario = expanded_scenario(question="What data protection rules should we review in the EU?", jurisdictions=["EU"])

        def comment(*_):
            raise ModelMonthlyLimit("private gateway details")

        result, reads = self.run_research({"EU": snapshot([source], expected=[[EU]])}, scenario=scenario, comment=comment)
        self.assertEqual(len(reads), 1)
        self.assertEqual(result["status"], "completed")
        self.assertIn("model_monthly_limit", result["events"])
        self.assertNotIn("private gateway details", repr(result))
        finding = result["brief"]["navigation"]["findings"][0]
        self.assertEqual(finding["commentaryMode"], "template")
        self.assertEqual(finding["sources"][0]["url"], source["url"])

    def test_research_summary_shares_the_existing_paid_call_and_resolves_official_citations(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        understood = "You want to check how a customer-facing tool handles personal data."
        paragraph = "Review how the reported tool collects data and whether those inputs fit the purpose described for the service."
        payload = {
            "findings": [{"goalId": "EU", "commentary": "Check which data the tool uses.",
                          "factRefs": ["system_purpose"], "evidenceRefs": [0]}],
            "summary": {"understanding": understood,
                        "paragraphs": [{"goalId": "EU", "text": paragraph, "evidenceRefs": [0],
                                        "lead": "Check whether each type of personal data fits the stated purpose.",
                                        "followUp": "What data does the tool collect to provide the service?"}]},
        }
        scenario = expanded_scenario(question="What data protection rules should we review in the EU?",
                                     jurisdictions=["EU"], facts={
                                         "system_purpose": "A customer-facing tool. Contact person@example.test.",
                                     })
        router = SmartRouter("synthetic-fixture-binding")
        with patch.object(router, "_complete", return_value=payload) as complete:
            result, _ = self.run_research({"EU": snapshot([source], expected=[[EU]])},
                                          scenario=scenario, comment=lambda _, context: router.comment(context))
        complete.assert_called_once()
        self.assertNotIn("person@example.test", repr(complete.call_args.args[1]))
        nav = result["brief"]["navigation"]
        self.assertEqual(nav["scenarioUnderstanding"], understood)
        self.assertEqual(nav["researchSummary"][0]["text"], paragraph)
        self.assertEqual(nav["researchSummary"][0]["lead"], payload["summary"]["paragraphs"][0]["lead"])
        self.assertEqual(nav["researchSummary"][0]["followUp"], payload["summary"]["paragraphs"][0]["followUp"])
        self.assertEqual(nav["researchSummary"][0]["sources"][0]["url"], source["url"])
        self.assertNotIn("quote", nav["researchSummary"][0]["sources"][0])
        self.assertNotIn("person@example.test", repr(nav["researchSummary"]))

    def test_bounded_multi_market_graph_and_grounded_model_commentary(self):
        rows = {
            "EU": snapshot([position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")],
                           expected=[[EU]]),
            "US": snapshot([position(US, "US", "https://www.govinfo.gov/content/fixture")], expected=[[US]]),
        }
        model_calls = []
        def comment(run_id, context):
            model_calls.append(context)
            return validate_commentary({"findings": [{
                "goalId": market, "commentary": "Consider whether the quoted provision addresses the reported activity.",
                "factRefs": [], "evidenceRefs": [0],
            } for market in ("EU", "US")]}, context)
        result, calls = self.run_research(rows, comment=comment)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([request["jurisdiction"] for request in calls], ["EU", "US"])
        self.assertNotIn("version", calls[0])
        self.assertEqual(calls[1]["version"], RELEASE)
        self.assertEqual(len(model_calls), 1)
        self.assertTrue(model_calls[0]["historicalEvidenceOnly"])
        self.assertIsNone(result["clarification"])
        brief = result["brief"]["navigation"]
        self.assertTrue(brief["historicalEvidenceOnly"])
        self.assertEqual(brief["mode"], "model")
        self.assertEqual([finding["sources"][0]["sourceId"] for finding in brief["findings"]], [EU, US])
        self.assertEqual([finding["sources"][0]["authority"] for finding in brief["findings"]], ["regulation", "statute"])
        self.assertEqual(model_calls[0]["goals"][0]["evidence"][0]["sourceId"], EU)

    def test_missing_named_instrument_and_empty_scope_remain_partial(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        rows = {"EU": snapshot([source], expected=[[EU], ["eu-ai-act-32024r1689-oj-en"]]),
                "US": snapshot([], expected=[[US]], reason="instrument_outside_scope")}
        result, calls = self.run_research(rows)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(calls), 2)
        self.assertEqual({gap["goalId"]: gap["reason"] for gap in result["brief"]["navigation"]["gaps"]},
                         {"EU": "instrument_coverage_missing", "US": "instrument_outside_scope"})

    def test_official_source_freshness_stops_are_preserved(self):
        for reason in ("source_update_pending_review", "source_withdrawn"):
            result, calls = self.run_research({"EU": snapshot([], reason=reason)},
                scenario=expanded_scenario(jurisdictions=["EU"]))
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["brief"]["findings"], [])
            self.assertEqual(result["brief"]["navigation"]["gaps"][0]["reason"], reason)
            self.assertEqual(len(calls), 1)

    def test_release_drift_clears_prior_findings(self):
        rows = {"EU": snapshot([position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng")]),
                "US": snapshot([], generation=9)}
        result, calls = self.run_research(rows)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["stopReason"], "inconsistent_evidence")
        self.assertEqual(result["brief"]["findings"], [])
        self.assertEqual(len(calls), 2)

    def test_current_claim_or_unresolved_market_makes_no_calls(self):
        for input, reason in (("What GDPR requirements apply today?", "current_law_unverified"),
                              ("What should we review for a product?", "jurisdiction_required")):
            result, calls = self.run_research({}, scenario=expanded_scenario(question=input))
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["brief"]["stopReason"], reason)
            self.assertEqual(calls, [])
        self.assertEqual(resolve_jurisdictions({"question": "They asked us to check France."}), ["EU"])

    def test_model_rejects_current_law_and_cross_market_substitution(self):
        context = {"historicalEvidenceOnly": True, "reported_facts": {},
                   "goals": [{"goalId": "US", "evidence": [{"provision": "sec_10"}]}]}
        for invalid in ("The user must do this.", "The GDPR could require this.", "This is currently in force."):
            with self.assertRaises(ValueError):
                validate_commentary({"findings": [{"goalId": "US", "commentary": invalid,
                    "factRefs": [], "evidenceRefs": [0]}]}, deepcopy(context))

    def test_historical_commentary_rejects_an_invented_sector_locator(self):
        context = {"historicalEvidenceOnly": True, "reported_facts": {},
                   "goals": [{"goalId": "GB", "evidence": [{"provision": "sec_21"}]}]}
        row = {"goalId": "GB", "factRefs": [], "evidenceRefs": [0]}
        valid = {**row, "commentary": "Read regulation 21 to check how the call is classified."}
        self.assertIn("GB", validate_historical_commentary({"findings": [valid]}, context))
        invalid = {**row, "commentary": "Regulation 21A(21) may apply to automated calls."}
        with self.assertRaises(ValueError):
            validate_historical_commentary({"findings": [invalid]}, context)

    def test_mixed_model_result_keeps_only_independently_valid_markets(self):
        responses = {
            "EU": snapshot([position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5")]),
            "US": snapshot([position(US, "US", "https://www.govinfo.gov/content/fixture")]),
        }
        accepted = "Check how the notice in the captured provision relates to this decision."
        rejected = "Current US law must control this EU assessment."
        model_calls = []

        def opener(request, *, timeout):
            model_calls.append(request)
            return Response({
                "model": MODEL,
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"findings": [
                    {"goalId": "EU", "commentary": rejected, "factRefs": [], "evidenceRefs": [0]},
                    {"goalId": "US", "commentary": accepted, "factRefs": [], "evidenceRefs": [0]},
                ]})}}],
            })

        router = SmartRouter("fixture-token", open_request=opener)
        result, _ = self.run_research(responses, comment=lambda _run, context: router.comment(context))
        nav = result["brief"]["navigation"]
        self.assertEqual(len(model_calls), 1)
        self.assertEqual(nav["mode"], "mixed")
        self.assertEqual({row["goalId"]: row["commentaryMode"] for row in nav["findings"]},
                         {"EU": "template", "US": "model"})
        self.assertEqual(nav["findings"][1]["commentary"], accepted)
        self.assertNotIn(rejected, json.dumps(result))
        self.assertIn("synthesis_verified", result["events"])
        self.assertIn("model_output_rejected", result["events"])
        self.assertEqual(nav["findings"][1]["sources"][0]["sourceId"], US)

    def test_ambiguity_and_legacy_commentary_still_fail_closed(self):
        context = {"historicalEvidenceOnly": True, "reported_facts": {},
                   "goals": [{"goalId": market, "evidence": [{"provision": "sec_10"}]} for market in ("EU", "US")]}
        accepted = {"goalId": "US", "commentary": "Check the facts against the quoted provision.",
                    "factRefs": [], "evidenceRefs": [0]}
        for bad_rows in ([accepted, accepted], [accepted, {**accepted, "goalId": "CA"}],
                         [{**accepted, "evidenceRefs": [4]}]):
            with self.assertRaises(ValueError):
                validate_historical_commentary({"findings": bad_rows}, context)
        legacy = {"reported_facts": {}, "goals": context["goals"]}
        with self.assertRaises(ValueError):
            validate_commentary({"findings": [accepted]}, legacy)

    def test_link_only_run_skips_model_and_keeps_official_citations(self):
        def no_comment(*_):
            self.fail("Link-only evidence led to commentary model call")
        old_india = restricted_position("IN")
        saudi = restricted_position("SA")
        saudi_text = saudi.pop("text")
        saudi["delivery"] = OFFICIAL_LINK_ONLY
        result, calls = self.run_research({"IN": snapshot([old_india]), "SA": snapshot([saudi])}, comment=no_comment,
            scenario=expanded_scenario(question="Compare AI data retention requirements in India and Saudi Arabia."))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(calls), 2)
        self.assertNotIn(old_india["text"], json.dumps(result))
        self.assertNotIn(saudi_text, json.dumps(result))
        self.assertIsNone(result["synthesis"]["model"])
        self.assertEqual(result["brief"]["navigation"]["mode"], "template")
        for finding, row in zip(result["brief"]["navigation"]["findings"], (old_india, saudi), strict=True):
            source = finding["sources"][0]
            self.assertEqual(source["url"], row["url"])
            self.assertEqual(source["delivery"], OFFICIAL_LINK_ONLY)
            self.assertNotIn("quote", source)
            self.assertNotIn("text", source)

    def test_mixed_model_payload_and_brief_keep_eligible_market(self):
        india = restricted_position("IN")
        us = position(US, "US", "https://www.govinfo.gov/content/fixture")
        def comment(run_id, context):
            self.assertEqual([goal["goalId"] for goal in context["goals"]], ["US"])
            self.assertNotIn(india["text"], json.dumps(context))
            self.assertIn(us["text"], json.dumps(context))
            return validate_commentary({"findings": [{"goalId": "US",
                "commentary": "Consider whether the quoted provision addresses the reported activity.",
                "factRefs": [], "evidenceRefs": [0]}]}, context)
        result, _ = self.run_research({"IN": snapshot([india]), "US": snapshot([us])}, comment=comment,
            scenario=expanded_scenario(question="Compare AI data retention requirements in India and the United States."))
        self.assertEqual(result["brief"]["navigation"]["mode"], "mixed")
        self.assertIn("synthesis_verified", result["events"])
        self.assertNotIn("model_output_rejected", result["events"])
        self.assertIn(us["text"], json.dumps(result))
        self.assertNotIn(india["text"], json.dumps(result))

    def test_known_unserved_market_and_tool_budget_do_not_expand_access(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        result, calls = self.run_research({"EU": snapshot([source])},
            scenario=expanded_scenario(question="Compare AI data requirements in the EU and Canada."))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["scenarioContext"]["unservedMarkets"], ["Canada"])
        self.assertEqual([request["jurisdiction"] for request in calls], ["EU"])
        self.assertEqual(result["brief"]["navigation"]["gaps"][0]["title"], "Canada")

        result, calls = self.run_research({"EU": snapshot([source])}, max_reads=1)
        self.assertEqual(result["brief"]["stopReason"], "tool_budget_exhausted")
        self.assertEqual(len(calls), 1)

    def test_german_hiring_checks_ai_and_privacy_and_names_the_domestic_gap(self):
        act = "eu-ai-act-02024r1689-20260727-en"
        annex = {**position(act, "EU", "https://eur-lex.europa.eu/eli/reg/2024/1689/2026-07-27/eng#anx_III"),
                 "provision": "anx_III", "authority": "regulation"}
        gdpr = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_22", "regulation")
        privacy = {**gdpr, "provision": "art_22"}
        recital = {**gdpr, "provision": "rct_71", "url": gdpr["url"].replace("art_22", "rct_71")}
        responses = {
            READING_CHECKS["recruitment"]["query"]: snapshot([annex]),
            READING_CHECKS["automated_hiring"]["query"]: snapshot([recital, privacy]),
            READING_CHECKS["works_council"]["query"]: snapshot([recital]),
        }
        for question in (
            "We use an AI tool to screen job applications in Germany. Which rules may apply?",
            "We automatically reject job applicants in Germany using AI. What does the GDPR say about decisions "
            "without meaningful human review, and which EU AI Act hiring rules should we check?",
        ):
            with self.subTest(question=question):
                result, calls = self.run_research(responses, scenario=expanded_scenario(question=question))
                self.assertEqual(len(calls), 3)
                self.assertEqual([body["version"] for body in calls[1:]], [RELEASE, RELEASE])
                self.assertEqual(result["status"], "partial")
                brief = result["brief"]["navigation"]
                self.assertIn("screening or selecting", brief["openingLead"]["lead"])
                self.assertIn("meaningfully review", brief["openingLead"]["followUp"])
                self.assertEqual([row["provision"] for finding in brief["findings"] for row in finding["sources"]],
                                 ["anx_III", "art_22"])
                self.assertIn("couldn't verify German works-council rules", brief["gaps"][0]["nextStep"])

        responses[READING_CHECKS["automated_hiring"]["query"]] = snapshot([recital])
        result, _ = self.run_research(responses, scenario=expanded_scenario(question=question))
        brief = result["brief"]["navigation"]
        self.assertEqual(brief["gaps"][0]["reason"], "locator_not_indexed")
        self.assertNotIn("followUp", brief["openingLead"])

        result, calls = self.run_research(responses, scenario=expanded_scenario(question=question), max_reads=1)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(gap["reason"] == "tool_budget_exhausted"
                            for gap in result["brief"]["navigation"]["gaps"]))

    def test_uk_finance_opens_with_activity_boundary_and_links_both_checks(self):
        fsma = {**position("uk-fsma-s19-20261210", "GB", "https://www.legislation.gov.uk/ukpga/2000/8/section/19"),
                "provision": "sec_19"}
        duaa = {**position("uk-duaa-2025-enacted", "GB", "https://www.legislation.gov.uk/ukpga/2025/18/enacted#section-80"),
                "provision": "sec_80"}
        result, calls = self.run_research({
            READING_CHECKS["finance_perimeter"]["query"]: snapshot([fsma]),
            READING_CHECKS["finance_automated_decisions"]["query"]: snapshot([duaa]),
        }, scenario=expanded_scenario(
            question="I’m building an AI app that helps people in the UK manage their spending. What regulations should I check?"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["status"], "completed")
        brief = result["brief"]["navigation"]
        self.assertIn("spending tracker", brief["openingLead"]["lead"])
        self.assertIn("regulated activity", brief["openingLead"]["lead"])
        self.assertIn("only track spending", brief["openingLead"]["followUp"])
        self.assertEqual(brief["openingLead"]["sources"][0]["url"], fsma["url"])
        self.assertIn("significant decisions", brief["findings"][1]["lead"])
        self.assertEqual(brief["findings"][1]["sources"][0]["url"], duaa["url"])

    def test_explicit_provision_and_simple_ai_literacy_stay_single_read(self):
        for question in ("What does the EU AI Act say about AI literacy?",
                         "What GDPR Article 22 rules apply to job applicants in Germany?"):
            with self.subTest(question=question):
                parts = research_parts(expanded_scenario(question=question))
                self.assertEqual(len(parts), 1)
                self.assertNotIn("readingCheck", parts[0])

    def test_top_creditworthiness_passage_supplies_a_cited_lead_without_model(self):
        source_id = "eu-ai-act-02024r1689-20260727-en"
        url = "https://eur-lex.europa.eu/eli/reg/2024/1689/2026-07-27/eng#anx_III"
        source = {**position(source_id, "EU", url, "regulation"), "provision": "anx_III",
                  "text": ("AI systems intended to evaluate the creditworthiness of natural persons or establish "
                           "their credit score, with the exception of AI systems used for detecting financial fraud.")}
        scenario = expanded_scenario(question="What rules should we check for EU AI that decides who qualifies for a loan?")
        result, _ = self.run_research({"EU": snapshot([source])}, scenario=scenario)
        lead = result["brief"]["navigation"]["openingLead"]
        self.assertIn("exception", lead["lead"])
        self.assertEqual(lead["sources"][0]["url"], url)
        unrelated = {**source, "text": "This annex also lists educational use cases."}
        result, _ = self.run_research({"EU": snapshot([unrelated])}, scenario=scenario)
        self.assertNotIn("openingLead", result["brief"]["navigation"])

    def test_open_scenario_preserves_distinct_sources_under_the_evidence_budget(self):
        first = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        second = position("eu-fixture-sector-rules", "EU", "https://eur-lex.europa.eu/eli/dir/2023/2225/oj/eng", "directive")
        text = "Synthetic coverage text. " * 140
        rows = [{**row, "text": text} for row in (first, {**first, "provision": "art_6"}, second)]
        scenario = expanded_scenario(question="Which rules should we investigate for an EU AI loan tool?")
        result, calls = self.run_research({"EU": snapshot(rows)}, scenario=scenario)
        self.assertEqual(len(calls), 1)
        citations = result["brief"]["navigation"]["findings"][0]["sources"]
        self.assertEqual([item["sourceId"] for item in citations], [EU, second["sourceId"]])

    def test_two_same_market_questions_keep_separate_evidence_and_gap(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_35", "regulation")
        rows = {FIRST_PART: snapshot([{**source, "provision": "art_35"}], expected=[[EU]], requested_locators=["art_35"]),
                SECOND_PART: snapshot([], reason="locator_not_indexed",
                                      requested_locators=["art_27"], missing_locators=["art_27"])}
        scenario = expanded_scenario(question=COMPOUND)
        result, calls = self.run_research(rows, scenario=scenario)
        self.assertEqual([body["semanticQuery"] for body in calls], [FIRST_PART, SECOND_PART])
        self.assertEqual([body["jurisdiction"] for body in calls], ["EU", "EU"])
        self.assertEqual(calls[1]["version"], RELEASE)
        self.assertEqual(result["graphVersion"], EXPANDED_GRAPH_VERSION)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([(row["id"], row["coverage"]) for row in result["research"]["questions"]],
                         [("EU:1", "supported"), ("EU:2", "partial")])
        self.assertEqual(result["brief"]["navigation"]["findings"][0]["goalId"], "EU:1")
        gap = result["brief"]["navigation"]["gaps"][0]
        self.assertEqual((gap["goalId"], gap["jurisdiction"], gap["question"]), ("EU:2", "EU", SECOND_PART))
        self.assertEqual(gap["missingLocators"], ["art_27"])
        self.assertEqual(gap["reason"], "locator_not_indexed")
        limited, calls = self.run_research(rows, scenario=scenario, max_reads=1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(limited["brief"]["navigation"]["gaps"][0]["reason"], "tool_budget_exhausted")

    def test_partial_locator_coverage_keeps_the_verified_parent(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        rows = {"EU": snapshot([source], expected=[[EU]], requested_locators=["art_5", "art_6"])}
        result, _ = self.run_research(rows, scenario=expanded_scenario(jurisdictions=["EU"]))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["navigation"]["findings"][0]["sources"][0]["provision"], "art_5")
        self.assertEqual(result["brief"]["navigation"]["gaps"][0]["missingLocators"], ["art_6"])

    def test_denied_compound_part_stops_without_exposing_sibling_findings(self):
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_35", "regulation")
        rows = {FIRST_PART: snapshot([source]), SECOND_PART: HTTPError(ORIGIN, 403, "denied", {}, None)}
        result, calls = self.run_research(rows, scenario=expanded_scenario(question=COMPOUND))
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["brief"]["stopReason"], "policy_denied")
        self.assertEqual(result["brief"]["findings"], [])
        self.assertEqual(result["brief"]["navigation"]["findings"], [])

    def test_unfamiliar_title_without_matching_evidence_creates_only_its_own_gap(self):
        absent = "Find disclosure duties under the Online Market Accountability Act"
        covered = "explain GDPR notice requirements"
        scenario = expanded_scenario(question=absent + " and " + covered)
        distractor = {**position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng"),
                      "title": "General Data Protection Regulation"}
        model_goals = []

        def comment(_run_id, context):
            model_goals.extend(goal["goalId"] for goal in context["goals"])
            return {goal["goalId"]: {"commentary": "Check the official passage.", "factRefs": [], "evidenceRefs": [0]}
                    for goal in context["goals"]}

        result, calls = self.run_research({
            absent: snapshot([distractor]),
            covered: snapshot([distractor], expected=[[EU]]),
        }, scenario=scenario, comment=comment)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([row["query"] for row in calls], [absent, covered])
        self.assertEqual(calls[1]["version"], RELEASE)
        self.assertEqual([finding["goalId"] for finding in result["brief"]["findings"]], ["EU:2"])
        self.assertEqual(model_goals, ["EU:2"])
        self.assertEqual(result["brief"]["navigation"]["gaps"][0]["reason"], "instrument_coverage_missing")

    def test_unfamiliar_title_keeps_a_matching_official_subpart_only(self):
        title = "Online Market Accountability Act"
        fixture = {**position("hypothetical-future-act", "EU", "https://eur-lex.europa.eu/eli/reg/2024/0000/oj/eng"),
                   "title": title + " (2024 edition)"}
        unrelated = {**fixture, "sourceId": "different-title", "version": "different-title", "title": title + "ing"}
        scenario = expanded_scenario(question=f"What disclosure duties does the {title} set in the EU?")
        result, _ = self.run_research({"EU": snapshot([unrelated, fixture])}, scenario=scenario)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([row["sourceId"] for row in result["brief"]["findings"][0]["citations"]],
                         ["hypothetical-future-act"])

    def test_legacy_expanded_checkpoint_still_uses_one_market_lookup(self):
        calls = []
        source = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_5", "regulation")
        def respond(request, **_):
            calls.append(json.loads(request.data))
            return Response(snapshot([source]))
        index = configured(respond)
        runs = ResearchRuns(compile_workflow(MemorySaver(), index=index), OWNER,
                            index_origin=index.origin, index_retrieval_mode=index.retrieval_mode)
        with patch("aireg_agent.service.graph_version", return_value=LEGACY_EXPANDED_GRAPH_VERSION):
            completed = runs.start(expanded_scenario(question=COMPOUND), 2, "allowed", "collaborative", "index")
        self.assertEqual(completed, runs.status(completed["runId"]))
        self.assertEqual(completed["graphVersion"], LEGACY_EXPANDED_GRAPH_VERSION)
        self.assertEqual([row["query"] for row in calls], [COMPOUND])


class CompoundPlanningTests(unittest.TestCase):
    def test_independent_clauses_split_without_mutating_source_words(self):
        result = research_parts(expanded_scenario(question=COMPOUND))
        self.assertEqual(result, [{"id": "EU:1", "jurisdiction": "EU", "question": FIRST_PART},
                                  {"id": "EU:2", "jurisdiction": "EU", "question": SECOND_PART}])
        question = "Compare the EU AI Act Article 4 with US FCRA notices"
        self.assertEqual([part["id"] for part in research_parts(expanded_scenario(question=question))], ["EU", "US"])
        question = "EU GDPR Article 35 impact assessment and DSA Article 27 recommendations"
        self.assertEqual([part["id"] for part in research_parts(expanded_scenario(question=question))], ["EU:1", "EU:2"])

    def test_shared_market_ambiguous_locator_and_context_keep_original_question(self):
        for question in (
            "What do GDPR and the AI Act cover for our scoring tool?",
            "What does Article 4 say in the EU; what does the GDPR require?",
            "We run a service in the EU; what disclosure does GDPR require?",
        ):
            self.assertEqual([part["question"] for part in research_parts(expanded_scenario(question=question))], [question])
        question = "What should we check for our service in the EU and US?"
        self.assertEqual([part["question"] for part in research_parts(expanded_scenario(question=question))], [question, question])

    def test_explicit_compound_request_over_the_tool_ceiling_needs_clarification(self):
        question = "; ".join(f"What does GDPR Article {number} say" for number in range(1, 8)) + "?"
        self.assertEqual(scope_issue(expanded_scenario(question=question)), "question_part_limit")

    def test_independent_actions_and_named_obligations_use_distinct_parts(self):
        cases = {
            "Locate disclosure duties under the EU AI Act then explain purpose limits under GDPR": (
                "Locate disclosure duties under the EU AI Act", "explain purpose limits under GDPR",
            ),
            "Find notice requirements under the FTC Act and disclosures under FCRA": (
                "Find notice requirements under the FTC Act", "disclosures under FCRA",
            ),
            "First review FTC Act notices. Separately outline FCRA disclosure requirements": (
                "First review FTC Act notices", "Separately outline FCRA disclosure requirements",
            ),
        }
        for question, expected in cases.items():
            with self.subTest(question=question):
                self.assertEqual([row["question"] for row in research_parts(expanded_scenario(question=question))],
                                 list(expected))

    def test_shared_scope_stays_with_each_scoped_clause(self):
        cases = {
            "Under GDPR, identify the restrictions on reuse and separately explain safeguards for transfers": (
                "Under GDPR, identify the restrictions on reuse", "Under GDPR, separately explain safeguards for transfers",
            ),
            "Explain a worker's right to access and the worker's right to object under the GDPR": (
                "Explain a worker's right to access under the GDPR", "the worker's right to object under the GDPR",
            ),
            "Under GDPR, explain employee access rights and employee correction rights": (
                "Under GDPR, explain employee access rights", "Under GDPR, employee correction rights",
            ),
            "For a charity, identify GDPR disclosure requirements and explain GDPR record duties": (
                "For a charity, identify GDPR disclosure requirements", "For a charity, explain GDPR record duties",
            ),
        }
        for question, expected in cases.items():
            with self.subTest(question=question):
                self.assertEqual([row["question"] for row in research_parts(expanded_scenario(question=question))],
                                 list(expected))

    def test_shared_concepts_and_conflicting_instruments_remain_unsplit(self):
        for question in (
            "How do the EU AI Act and GDPR overlap for consent?",
            "Under GDPR, explain access and correction rights",
            "Under GDPR, outline consent obligations and explain AI Act disclosure duties",
            "For customers in the EU and US, explain notice and retention requirements",
        ):
            with self.subTest(question=question):
                self.assertEqual({row["question"] for row in research_parts(expanded_scenario(question=question))},
                                 {question})

    def test_explicit_current_law_request_stops_even_with_a_historical_date(self):
        for question in (
            "Which statutory duties under GDPR are currently binding, after the amendments?",
            "Give the latest consolidated text of the AI Act in the EU.",
            "Show today's legally binding rules for the FTC Act.",
            "Describe statutory rules as they stand now in the EU.",
            "What privacy protections are in effect today in the US?",
            "Which current AI regulations apply in the EU?",
        ):
            with self.subTest(question=question):
                self.assertEqual(scope_issue(expanded_scenario(question=question)), "current_law_unverified")
        for question in (
            "We currently use software in France. What did GDPR say about consent in 2024?",
            "Which GDPR duties were in force in May 2025?",
            "Show the historical GDPR rules as amended by January 2025.",
        ):
            self.assertIsNone(scope_issue(expanded_scenario(question=question)))

    def test_absence_instruction_stays_out_of_the_retrieval_plan(self):
        question = ("Check GDPR disclosure duties and notification obligations under the Online Market Accountability Act; "
                    "if the second instrument is absent, note that gap.")
        parts = research_parts(expanded_scenario(question=question))
        self.assertEqual([part["id"] for part in parts], ["EU:1", "EU:2"])
        self.assertEqual(parts[1]["namedInstrument"], "Online Market Accountability Act")
        self.assertNotIn("absent", parts[1]["question"])


@unittest.skipUnless(os.getenv("AIREG_AGENT_TEST_DATABASE_URL"), "Agent test database not configured")
class CompoundPostgresControls(unittest.TestCase):
    def test_link_only_storage_and_legacy_cached_response(self):
        database = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(database)
        owner, key = uuid4().hex * 2, uuid4().hex
        india = restricted_position("IN")
        index = configured(lambda *_args, **_kwargs: Response(snapshot([india])))
        payload = {"scenario": expanded_scenario(question="Where is the Indian DPDP Act?"), "evidence_source": "index",
                   "synthesis_mode": "collaborative", "max_tool_calls": 2}
        with postgres_runs(database, owner, index=index) as (db, runs):
            result = execute(db, runs, "start", payload, key)
            passed = result["brief"]["findings"][0]["citations"][0]
            self.assertNotIn("text", passed)
            signal = india["text"]
            values = runs.graph.get_state(runs._config(result["runId"])).values
            self.assertNotIn(signal, json.dumps(values))
            self.assertEqual(execute(db, runs, "start", payload, key), result)
            old = deepcopy(result)
            old["synthesis"]["model"] = MODEL
            raw = old["brief"]["findings"][0]
            raw["finding"] = signal
            raw["citations"] = [india]
            nav = old["brief"]["navigation"]
            nav["mode"] = "model"
            nav["promptVersion"] = "old"
            finding = nav["findings"][0]
            finding["commentaryMode"] = "model"
            finding["commentary"] = signal
            source = finding["sources"][0]
            source.pop("delivery")
            source["quote"] = signal
            db.execute("UPDATE agent_commands SET response=%s WHERE owner_digest=%s AND idempotency_key=%s",
                       (Jsonb(old), runs.owner_digest, key))
            replay = execute(db, runs, "start", payload, key)
            self.assertEqual(replay["revision"], result["revision"])
            self.assertNotIn(signal, json.dumps(replay))
            self.assertEqual(replay["brief"]["navigation"]["findings"][0]["sources"][0]["url"], india["url"])

    def test_prepared_compound_replays_same_part_ids_without_duplicate_reads(self):
        database = os.environ["AIREG_AGENT_TEST_DATABASE_URL"]
        migrate(database)
        owner = uuid4().hex * 2
        key = uuid4().hex
        calls = []
        row = position(EU, "EU", "https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_35", "regulation")
        def respond(request, **_):
            payload = json.loads(request.data)
            calls.append(payload["query"])
            return Response(snapshot([row]) if payload["query"] == FIRST_PART else snapshot([], reason="no_eligible_sources"))
        index = configured(respond)
        payload = {"scenario": expanded_scenario(question=COMPOUND), "evidence_source": "index",
                   "synthesis_mode": "collaborative", "max_tool_calls": 2}
        with postgres_runs(database, owner, index=index) as (db, runs):
            reserved = execute(db, runs, "start", payload, key, prepare=True)
            self.assertFalse(calls)
            result = execute(db, runs, "start", payload, key)
        with postgres_runs(database, owner, index=index) as (db, runs):
            replay = execute(db, runs, "start", payload, key)
        self.assertEqual(replay, result)
        self.assertEqual(replay["runId"], reserved["runId"])
        self.assertEqual(calls, [FIRST_PART, SECOND_PART])
        self.assertEqual(read_progress(database, owner, reserved["runId"], 0)["status"], "partial")


class ExpandedPreviewTests(unittest.TestCase):
    def test_scoping_is_execution_free_and_feature_gated(self):
        credentials = {"Authorization": "Bearer " + OWNER}
        env = {"AIREG_AGENT_API_ENABLED": "1", "AIREG_AGENT_ENABLE_INDEX": "1",
               "AIREG_AGENT_ENABLE_EXPANDED_CORPUS": "1", "AIREG_AGENT_INDEX_SEARCH_TOKEN": TOKEN,
               "AIREG_AGENT_AUTHORIZED_CALLERS": sha256(OWNER.encode()).hexdigest()}
        with (patch.dict(os.environ, env, clear=True), TestClient(app) as client,
              patch("aireg_agent.http_api.postgres_runs", side_effect=AssertionError("Unexpected storage"))):
            data = {"scenario": {"corpus": "expanded", "question": QUESTION}}
            preview = client.post("/api/runs/preview", json=data, headers=credentials)
            self.assertEqual(preview.json()["status"], "clarification_required")
            self.assertEqual(preview.json()["warnings"][0]["code"], "date_required")
            data["scenario"]["as_of"] = DAY
            preview = client.post("/api/runs/preview", json=data, headers=credentials).json()
            self.assertEqual(preview["scope"]["jurisdictions"], ["EU", "US"])
            self.assertEqual([goal["id"] for goal in preview["goals"]], ["EU", "US"])
            self.assertTrue(preview["scope"]["historicalEvidenceOnly"])
            self.assertFalse(preview["evidenceChecked"])
            data["scenario"]["jurisdictions"] = ["EU", "CA"]
            self.assertEqual(client.post("/api/runs/preview", json=data, headers=credentials).status_code, 422)
            data["scenario"].pop("jurisdictions")
            os.environ.pop("AIREG_AGENT_ENABLE_EXPANDED_CORPUS")
            for route in ("/api/runs/preview", "/api/runs/prepare", "/api/runs"):
                self.assertEqual(client.post(route, json=data, headers=credentials).status_code, 503)
