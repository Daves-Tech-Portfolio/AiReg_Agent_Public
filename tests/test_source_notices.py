import unittest
from pathlib import Path

from aireg_agent.expanded import parse_evidence
from aireg_agent.source_notices import source_reuse
from test_expanded_research import DAY, position, snapshot


class SourceNoticeTests(unittest.TestCase):
    def test_consolidated_ai_act_notice_is_curated_and_web_terms_are_pinned(self):
        source_id = "eu-ai-act-02024r1689-20260727-en"
        row = position(source_id, "EU", "https://eur-lex.europa.eu/eli/reg/2024/1689/2026-07-27/eng", "regulation")
        row.update(reuseNotice="Untrusted legal-effect claim", reuseTermsUrl="https://example.invalid")
        evidence, _, _ = parse_evidence(snapshot([row]), "EU", DAY)
        notice = evidence[0]["reuseNotice"]
        self.assertIn("EUR-Lex / European Union", notice)
        self.assertIn("CC BY 4.0", notice)
        self.assertIn("no independent legal effect", notice)
        self.assertIn("original and amending Official Journal acts govern", notice)
        self.assertEqual(evidence[0]["reuseTermsUrl"], "https://creativecommons.org/licenses/by/4.0/")
        web = (Path(__file__).resolve().parents[1] / "aireg_agent/web/agent.js").read_text()
        self.assertIn(f"'{source_id}': 'https://creativecommons.org/licenses/by/4.0/'", web)
        self.assertEqual(source_reuse("eu-ai-act-32024r1689-oj-en"), {})

    def test_curated_notice_overrides_untrusted_upstream_values(self):
        row = position(
            "au-oaic-app11-guidance-2025", "AU",
            "https://www.oaic.gov.au/privacy/australian-privacy-principles", "regulator_guidance",
        )
        row.update(reuseNotice="Untrusted notice", reuseTermsUrl="https://example.invalid")
        evidence, _, _ = parse_evidence(snapshot([row]), "AU", DAY)
        self.assertIn("Office of the Australian Information Commissioner", evidence[0]["reuseNotice"])
        self.assertEqual(evidence[0]["reuseTermsUrl"], "https://creativecommons.org/licenses/by/4.0/")
