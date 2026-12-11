from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aireg_agent.evidence import FixtureIndex
from aireg_agent.http_api import StartRequest, start_payload
from aireg_agent.planning import goals_for_question
from aireg_agent.service import RunError, local_runs

OWNER = "scenario-control-" + "a" * 32
VERSION = "approved-edition"
BASE = {"organisation_role": "provider", "jurisdiction": "EU", "include_timing": False}


class ScopedIndex:
    origin = "https://index-fixture.example"

    def __init__(self, version=VERSION):
        self.version = version
        self.calls = []

    def search(self, tool, question, jurisdiction, **options):
        self.calls.append((question, options))
        row = FixtureIndex().invoke(tool, question, jurisdiction)["evidence"][0]
        row["indexVersion"] = self.version
        row["version"] = self.version
        row["url"] = f"https://eur-lex.europa.eu/eli/reg/2024/1689/oj#art_{row['provision'][4:].split('/')[0]}"
        return [row]


class ScenarioControls(unittest.TestCase):
    def test_new_start_fields_are_additive_and_legacy_payload_is_stable(self):
        old = start_payload(StartRequest.model_validate({"scenario": {"jurisdiction": "EU"}}))
        self.assertEqual(old["scenario"], {"jurisdiction": "EU", "organisation_role": None, "include_timing": False})
        updated = start_payload(StartRequest.model_validate({"scenario": {
            "jurisdiction": "EU", "question": "Who must take AI literacy measures?",
            "as_of": "2025-02-02", "index_version": VERSION,
            "facts": {"affected_people": "Support staff", "operation_location": "Ireland"},
        }}))
        self.assertEqual(updated["scenario"]["question"], "Who must take AI literacy measures?")
        self.assertEqual(updated["scenario"]["as_of"], "2025-02-02")
        self.assertEqual(updated["scenario"]["index_version"], VERSION)
        self.assertEqual(updated["scenario"]["facts"]["affected_people"], "Support staff")

    def test_question_and_date_route_reads_and_facts_change_the_grounded_checklist(self):
        index = ScopedIndex()
        question = "What literacy measures does Article 4 require?"
        base = {**BASE, "question": question, "as_of": "2025-02-02", "index_version": VERSION,
                "facts": {"deployment_date": "2025-03-02", "system_purpose": "Assist support requests."}}
        with TemporaryDirectory() as directory, local_runs(Path(directory) / "flow", OWNER, index=index) as runs:
            initial = runs.start(base, 2, "allowed", evidence_source="index")
            variant = runs.start({**base, "facts": {
                **base["facts"], "affected_people": "Frontline team and customers", "operation_location": "Ireland",
            }}, 2, "allowed", evidence_source="index")
        self.assertEqual(initial["status"], "completed")
        self.assertEqual(variant["status"], "completed")
        self.assertEqual(index.calls, [("literacy", {
            "version": VERSION, "as_of": "2025-02-02", "query_variant": "primary",
        })] * 2)
        self.assertEqual(variant["scenarioContext"]["question"], question)
        self.assertEqual(variant["brief"]["scope"]["requestedAsOf"], "2025-02-02")
        self.assertEqual(variant["brief"]["scope"]["resolvedIndexVersion"], VERSION)
        self.assertEqual(variant["brief"]["scenarioFacts"]["deployment_date"], "2025-03-02")
        self.assertIn("reported", variant["brief"]["openIssues"][0])
        self.assertNotEqual(initial["brief"]["checklist"], variant["brief"]["checklist"])
        citation = variant["brief"]["findings"][0]["sourceRefs"][0]
        self.assertEqual(citation["provision"], "art_4")
        self.assertEqual(citation["edition"], VERSION)
        self.assertTrue(citation["url"].endswith("#art_4"))

    def test_timing_question_selects_correct_legal_rule_without_irrelevant_role_prompt(self):
        cases = [
            ("What is the general application date?", "general_application", "art_113/default"),
            ("When does the regulation enter into force?", "entry_into_force", "art_113/entry-into-force"),
            ("When does Chapter I apply?", "application", "art_113/a"),
        ]
        index = ScopedIndex()
        with TemporaryDirectory() as directory, local_runs(Path(directory) / "flow", OWNER, index=index) as runs:
            for question, goal, provision in cases:
                with self.subTest(question=question):
                    result = runs.start({**BASE, "organisation_role": None, "question": question}, 2, "allowed",
                                        evidence_source="index")
                    self.assertEqual(result["status"], "completed")
                    self.assertIsNone(result["clarification"])
                    self.assertEqual(result["brief"]["findings"][0]["goalId"], goal)
                    self.assertEqual(result["brief"]["findings"][0]["sourceRefs"][0]["provision"], provision)
        self.assertEqual([goal for goal, _options in index.calls], [item[1] for item in cases])

    def test_free_text_and_guided_scenarios_share_citations_without_extra_questions(self):
        index = ScopedIndex()
        free_text = {**BASE, "question": "What measures does Article 4 require for AI literacy?",
                     "as_of": "2025-02-02", "index_version": VERSION}
        guided = {**free_text, "research_goals": ["literacy"], "facts": {
            "system_purpose": "Support applicants", "affected_people": "Support staff and applicants",
            "operation_location": "Ireland",
        }}
        with TemporaryDirectory() as directory, local_runs(Path(directory) / "flow", OWNER, index=index) as runs:
            runs_done = [runs.start(scenario, 2, "allowed", evidence_source="index")
                         for scenario in (free_text, guided)]
            with patch("aireg_agent.workflow.MAX_ANSWER_LEAD_CHARS", 5):
                long = runs.start(guided, 2, "allowed", evidence_source="index")
        free_result, guided_result = runs_done
        self.assertEqual(index.calls[0], index.calls[1])
        self.assertEqual(free_result["research"]["questions"], guided_result["research"]["questions"])
        for result in runs_done:
            self.assertEqual(result["status"], "completed")
            self.assertIsNone(result["clarification"])
            self.assertNotIn("clarification_requested", result["events"])
            brief = result["brief"]
            lead = brief["answerLead"]
            finding = brief["findings"][0]
            self.assertEqual(lead["text"], finding["citations"][0]["text"])
            self.assertEqual(lead["sourceRefs"], finding["sourceRefs"])
            self.assertEqual(lead["asOf"], "2025-02-02")
            self.assertEqual(lead["qualifications"], [*brief["assumptions"], *brief["openIssues"]])
        self.assertEqual(free_result["brief"]["findings"], guided_result["brief"]["findings"])
        self.assertNotEqual(free_result["brief"]["checklist"], guided_result["brief"]["checklist"])
        self.assertNotIn("answerLead", long["brief"])
        self.assertEqual(long["brief"]["findings"], guided_result["brief"]["findings"])

    def test_clarification_preserves_new_scope_and_unknown_stays_partial(self):
        index = ScopedIndex()
        scenario = {**BASE, "organisation_role": None, "question": "What must we do about AI literacy?",
                    "as_of": "2025-03-18", "index_version": VERSION}
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "flow"
            with local_runs(checkpoint, OWNER, index=index) as runs:
                paused = runs.start(scenario, 2, "allowed", evidence_source="index")
                self.assertEqual(paused["status"], "awaiting_clarification")
                self.assertEqual(paused["scenarioContext"]["question"], scenario["question"])
                self.assertEqual(index.calls, [])
            with local_runs(checkpoint, OWNER, index=index) as runs:
                ended = runs.clarify(paused["runId"], "unknown")
        self.assertEqual(ended["runId"], paused["runId"])
        self.assertEqual(ended["status"], "partial")
        self.assertEqual(ended["brief"]["stopReason"], "role_unconfirmed")
        self.assertEqual(ended["brief"]["scope"]["requestedAsOf"], "2025-03-18")
        self.assertEqual(ended["brief"]["applicability"]["roleStatus"], "unconfirmed")
        self.assertNotIn("answerLead", ended["brief"])
        self.assertEqual(index.calls[0][1]["as_of"], "2025-03-18")

    def test_unsupported_question_and_wrong_edition_fail_closed(self):
        index = ScopedIndex(version="wrong-edition")
        with TemporaryDirectory() as directory, local_runs(Path(directory) / "flow", OWNER, index=index) as runs:
            unknown = runs.start({**BASE, "question": "What penalties will I owe, and when will they apply?"},
                                 2, "allowed", evidence_source="index")
            self.assertEqual(unknown["brief"]["stopReason"], "unsupported_question")
            self.assertEqual(index.calls, [])
            mismatch = runs.start({**BASE, "question": "What is AI literacy?", "index_version": VERSION},
                                  2, "allowed", evidence_source="index")
            self.assertEqual(mismatch["brief"]["stopReason"], "inconsistent_evidence")
            self.assertEqual(mismatch["brief"]["findings"], [])
            with self.assertRaises(RunError):
                runs.start({**BASE, "question": "Date?", "as_of": "2025-02-29"}, 2, "allowed")
        self.assertEqual(goals_for_question("What does AI literacy require and when does it apply?"),
                         ["literacy", "application"])
