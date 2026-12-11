import unittest

from aireg_agent.evidence import MalformedEvidence
from aireg_agent.expanded import source_url


class TestSectorSourceUrls(unittest.TestCase):
    def test_pinned_official_legal_edition_links(self):
        urls = {
            "US": "https://www.ecfr.gov/on/2026-12-09/title-12/section-1002.9",
            "AU": "https://www.legislation.gov.au/F2026L00475/asmade/text",
            "CN": "https://flk.npc.gov.cn/detail?id=2c909fdd678bf17901678bf7eba9086b",
            "JP": "https://laws.e-gov.go.jp/law/359AC0000000086/359AC0000000086_20260527_507AC0000000046#Mp-At_4",
        }
        for market, url in urls.items():
            with self.subTest(market=market):
                self.assertEqual(source_url(url, market), url)

    def test_rejects_cross_market_and_non_document_links(self):
        urls = (
            ("US", "https://www.ecfr.gov/current/"),
            ("AU", "https://www.legislation.gov.au/search"),
            ("CN", "https://flk.npc.gov.cn/detail?id=2c909fdd678bf17901678bf7eba9086b&redirect=https://invalid.example/"),
            ("JP", "https://laws.e-gov.go.jp/law/359AC0000000086/351AC0000000057_20260527_507AC0000000046"),
            ("GB", "https://www.ecfr.gov/on/2026-12-09/title-12/section-1002.9"),
        )
        for market, url in urls:
            with self.subTest(market=market), self.assertRaises(MalformedEvidence):
                source_url(url, market)
