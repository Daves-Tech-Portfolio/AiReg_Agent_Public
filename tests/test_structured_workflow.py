import io
import json
import unittest

from langgraph.checkpoint.memory import InMemorySaver

from aireg_agent.evidence import FixtureIndex
from aireg_agent.index_http import IndexNotCurrent
from aireg_agent.planning import MAX_TOOL_CALLS, validate_plan, validate_scenario_details
from aireg_agent.smartrouter import MODEL, SmartRouter
from aireg_agent.workflow import GRAPH_VERSION, compile_workflow, public_view

QUESTIONS = ["role_scope", "literacy", "application"]


class ControlledIndex:
    origin = "https://owned-index.vercel.app"

    def __init__(self, never=()):
        self.calls = []
        self.never = never

    def search(self, tool, question, jurisdiction, *, version, query_variant, as_of):
        self.calls.append((tool, question, jurisdiction, version, query_variant, as_of))
        source_question = "literacy" if question == "literacy" and query_variant == "targeted" else "role_scope"
        if question == "application" and query_variant == "targeted":
            source_question = "application"
        if question in self.never:
            return []
        rows = FixtureIndex().invoke(tool, source_question, jurisdiction)["evidence"]
        return [dict(row, indexVersion="approved-index", indexGeneration=5) for row in rows]


def run_graph(index, *, planner=None, synthesize=None, model_plan=False, model_brief=False):
    run_id = "test-run"
    graph = compile_workflow(InMemorySaver(), synthesize, index, planner)
    graph.invoke({
        "graph_version": GRAPH_VERSION,
        "owner_digest": "unused-test-digest",
        "run_id": run_id,
        "planning_mode": "smartrouter" if model_plan else "deterministic",
        "synthesis_mode": "smartrouter_index" if model_brief else "fixtures",
        "extracts": {},
        "expires_at": 9999999999,
        "scenario": {
            "organisation_role": "provider",
            "jurisdiction": "EU",
            "include_timing": True,
            "facts": {"system_purpose": "Employee support", "deployment_date": "2025-03-18"},
            "research_goals": QUESTIONS,
        },
        "role": "provider",
        "access": "allowed",
        "remaining_calls": MAX_TOOL_CALLS,
        "evidence_source": "index",
        "index_origin": index.origin,
        "questions": [],
        "findings": [],
        "events": ["run_started"],
        "stop_reason": None,
        "status": "running",
    }, {"configurable": {"thread_id": run_id}, "recursion_limit": 24})
    snapshot = graph.get_state({"configurable": {"thread_id": run_id}})
    return public_view(run_id, snapshot.values, False)


class StructuredWorkflowControls(unittest.TestCase):
    def test_coverage_retry_pins_release_and_keeps_the_scenario_date(self):
        index = ControlledIndex()
        result = run_graph(index)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(index.calls), 5)
        self.assertEqual([call[4] for call in index.calls], ["primary"] * 3 + ["targeted"] * 2)
        self.assertIsNone(index.calls[0][3])
        self.assertEqual({call[3] for call in index.calls[1:]}, {"approved-index"})
        self.assertEqual({call[5] for call in index.calls}, {"2025-03-18"})
        self.assertEqual([row["coverage"] for row in result["research"]["questions"]], ["supported"] * 3)
        self.assertEqual(len(result["brief"]["checklist"]), 3)
        for action in result["brief"]["checklist"]:
            self.assertTrue(action["citationRefs"])

    def test_missing_evidence_is_reported_after_one_targeted_read(self):
        index = ControlledIndex(never={"application"})
        result = run_graph(index)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["stopReason"], "insufficient_coverage")
        self.assertEqual(len([call for call in index.calls if call[1] == "application"]), 2)
        self.assertEqual(len(result["brief"]["findings"]), 2)
        self.assertEqual(result["research"]["questions"][-1]["coverage"], "missing")
        self.assertIn("Coverage not established", result["brief"]["openIssues"][0])

    def test_model_may_order_questions_and_retry_at_most_once_per_phase(self):
        calls = []
        synthesis_calls = []

        def plan(run_id, phase, context):
            calls.append((run_id, phase, context["questionIds"]))
            return {"questionIds": list(reversed(context["questionIds"]))}

        def synthesize(run_id, findings):
            synthesis_calls.append(run_id)
            return {row["question"]: {"evidenceId": 0, "quote": row["evidence"][0]["text"]}
                    for row in findings}

        result = run_graph(ControlledIndex(), planner=plan, synthesize=synthesize,
                           model_plan=True, model_brief=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([phase for _, phase, _ in calls], ["plan", "review"])
        self.assertEqual(synthesis_calls, ["test-run"])
        self.assertEqual(result["research"]["planningCalls"], 2)
        self.assertEqual(result["synthesis"]["model"], MODEL)
        role_finding = next(row for row in result["brief"]["findings"]
                            if {c["provision"] for c in row["citations"]}.intersection({"art_3/3", "art_3/4"}))
        self.assertEqual({c["provision"] for c in role_finding["citations"]}, {"art_3/3", "art_3/4"})

    def test_planner_cannot_add_questions_or_discard_requested_coverage(self):
        for order in [["unknown"], ["literacy", "application"], ["literacy", "literacy", "application"]]:
            with self.assertRaises(ValueError):
                validate_plan({"questionIds": order}, QUESTIONS)
        result = run_graph(ControlledIndex(), planner=lambda *_: {"questionIds": ["extra_tool"]}, model_plan=True)
        self.assertEqual([row["id"] for row in result["research"]["questions"]], QUESTIONS)
        self.assertIn("planning_output_rejected", result["events"])
        self.assertEqual(result["status"], "completed")

    def test_freshness_denial_stops_before_any_paid_model_or_findings(self):
        from unittest.mock import Mock

        adapter = Mock(origin=ControlledIndex.origin)
        adapter.search.side_effect = IndexNotCurrent("source_update_pending_review")
        plan = Mock()
        synthesis = Mock()
        result = run_graph(adapter, planner=plan, synthesize=synthesis, model_plan=True, model_brief=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["brief"]["stopReason"], "source_update_pending_review")
        self.assertEqual(result["brief"]["findings"], [])
        self.assertIn("source_freshness_blocked", result["events"])
        adapter.search.assert_called_once()
        plan.assert_not_called()
        synthesis.assert_not_called()

    def test_rejects_invalid_facts_and_dates(self):
        for facts in [{"deployment_date": "2025-2-3"}, {"other": "value"}, {"system_purpose": "x" * 401}]:
            with self.assertRaises(ValueError):
                validate_scenario_details({"facts": facts})

    def test_provider_planning_does_not_transmit_freeform_facts(self):
        def opener(request, *, timeout):
            body = json.loads(request.data)
            self.assertEqual(body["max_tokens"], 120)
            self.assertNotIn("sensitive organisation text", request.data.decode())
            self.assertIn("system_purpose", request.data.decode())
            return io.BytesIO(json.dumps({
                "model": MODEL, "choices": [{
                    "finish_reason": "stop",
                    "message": {"content": json.dumps({"questionIds": ["literacy", "application"]})},
                }],
            }).encode())

        adapter = SmartRouter("fixture-test-token", open_request=opener)
        plan = adapter.plan("plan", {
            "questionIds": ["application", "literacy"],
            "facts": {"system_purpose": "sensitive organisation text"},
            "organisationRole": "provider", "coverage": {},
        })
        self.assertEqual(plan, {"questionIds": ["literacy", "application"]})
