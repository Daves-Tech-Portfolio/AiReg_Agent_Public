"""Historical commentary receives the evidence and question for each goal."""

import unittest
from unittest.mock import patch

from aireg_agent.navigation import SUMMARY_KEY, model_context, validate_historical_commentary
from aireg_agent.smartrouter import SmartRouter


class HistoricalReadingPromptTests(unittest.TestCase):
    def test_optional_summary_falls_back_without_discarding_safe_findings(self):
        context = {
            "historicalEvidenceOnly": True, "includeSummary": True, "reported_facts": {},
            "goals": [{"goalId": "EU", "jurisdiction": "EU", "evidence": [
                {"id": 0, "provision": "art_35", "text": "Synthetic assessment evidence."},
                {"id": 1, "provision": "art_36", "text": "Synthetic consultation evidence."},
            ]}],
        }
        findings = [{"goalId": "EU", "commentary": "Check whether the assessment covers the proposed use.",
                     "factRefs": [], "evidenceRefs": [0]}]
        paragraph = {"goalId": "EU", "text": "Consider the assessment scope for the reported activity.",
                     "evidenceRefs": [0]}
        invalid = (
            {**paragraph, "evidenceRefs": [1]},
            {**paragraph, "text": "Read Article 36 for a consultation requirement."},
            {**paragraph, "text": "Use Annex III to check the activity."},
            {**paragraph, "text": "Contact person@example.test for the assessment."},
            {**paragraph, "text": "The internal configuration is fixture data."},
            {**paragraph, "text": "This is safe to launch."},
        )
        for row in invalid:
            with self.subTest(row=row), patch.object(SmartRouter, "_complete", return_value={
                "findings": findings, "summary": {"understanding": "Research an AI tool.", "paragraphs": [row]},
            }):
                accepted = SmartRouter("fixture").comment(context)
                self.assertEqual(set(accepted), {"EU"})
        with patch.object(SmartRouter, "_complete", return_value={
            "findings": findings,
            "summary": {"understanding": "Contact person@example.test.", "paragraphs": [paragraph]},
        }):
            self.assertNotIn("understanding", SmartRouter("fixture").comment(context)[SUMMARY_KEY])

    def test_summary_accepts_300_grounded_words_and_rejects_more(self):
        context = {"historicalEvidenceOnly": True, "includeSummary": True, "reported_facts": {},
                   "goals": [{"goalId": "EU", "jurisdiction": "EU", "evidence": [{"provision": "art_35"}]}]}
        finding = {"goalId": "EU", "commentary": "Check whether the assessment covers the activity.",
                   "factRefs": [], "evidenceRefs": [0]}
        paragraph = {"goalId": "EU", "evidenceRefs": [0],
                     "text": "Check how the team assesses the risks for its customers. " * 6}
        paragraphs = [paragraph] * 5
        for added in ("", " Review."):
            with self.subTest(added=added), patch.object(SmartRouter, "_complete", return_value={
                "findings": [finding], "summary": {"understanding": "Research an AI tool.",
                    "paragraphs": [*paragraphs[:4], {**paragraph, "text": paragraph["text"] + added}]},
            }):
                accepted = SmartRouter("fixture").comment(context)
                self.assertEqual(SUMMARY_KEY in accepted, not added)

    def test_comparison_uses_scoped_questions_and_independently_validated_rows(self):
        eu = "Compare EU GDPR data retention"
        us = "US FCRA adverse-action notices"
        state = {
            "scenario": {"corpus": "expanded", "question": f"{eu} with {us}", "as_of": "2025-06-01"},
            "role": None,
            "findings": [
                {"question": region, "evidence": [{
                    "text": f"Synthetic {region} evidence.", "provision": "sec_10",
                    "sourceId": f"fixture-{region.lower()}", "sourceTitle": f"Synthetic {region}",
                    "jurisdiction": region, "edition": "Synthetic edition", "authority": "statute",
                }]}
                for region in ("EU", "US")
            ],
        }
        context = model_context(state)
        self.assertIsNone(context["question"])
        self.assertEqual([row["question"] for row in context["goals"]], [eu, us])
        partial = model_context(state, partial=True)
        self.assertTrue(all(row["question"] is None for row in partial["goals"]))

        def complete(instruction, data, max_tokens, span):
            self.assertIn('starting with "Check whether"', instruction)
            self.assertNotIn("Lead with the implication", instruction)
            self.assertEqual(data, context)
            self.assertEqual(max_tokens, 1400)
            return {"findings": [
                {"goalId": "EU", "commentary": "Check whether this notice is mandatory in the US.",
                 "factRefs": [], "evidenceRefs": [0]},
                {"goalId": "US", "commentary": "Check whether the notice distinguishes the reason for a decision.",
                 "factRefs": [], "evidenceRefs": [0]},
            ]}

        with patch.object(SmartRouter, "_complete", side_effect=complete):
            commentary = SmartRouter("fixture-key").comment(context)
        self.assertEqual(list(commentary), ["US"])

    def test_compound_goal_identity_is_separate_from_jurisdiction(self):
        part_id = "EU:2"
        state = {
            "scenario": {"corpus": "expanded", "question": "An EU GDPR question with two parts."},
            "role": None,
            "findings": [{"question": part_id, "evidence": [{
                "provision": "art_5", "text": "Synthetic retention evidence.", "sourceId": "fixture-eu",
                "sourceTitle": "Synthetic EU", "jurisdiction": "EU", "edition": "Fixture", "authority": "regulation",
            }]}],
            "research_parts": {part_id: {"id": part_id, "jurisdiction": "EU", "question": "How is retention described?"}},
        }
        context = model_context(state)
        goal = context["goals"][0]
        self.assertEqual((goal["goalId"], goal["jurisdiction"], goal["question"]),
                         (part_id, "EU", "How is retention described?"))
        row = {"goalId": part_id, "commentary": "Check whether EU retention details fit the proposed activity.",
               "factRefs": [], "evidenceRefs": [0]}
        self.assertEqual(list(validate_historical_commentary({"findings": [row]}, context)), [part_id])
        with self.assertRaises(ValueError):
            validate_historical_commentary({"findings": [
                {**row, "commentary": "Check whether the US FCRA addresses the activity."},
            ]}, context)
