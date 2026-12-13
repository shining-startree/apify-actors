"""Offline unit tests for the AI Crawler, llms.txt & JSON-LD Auditor.

No network: every check is fed a synthetic FetchResult or robots.txt body.
Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.main import (  # noqa: E402
    AI_CRAWLERS,
    ANSWER_CRAWLERS,
    TRAINING_CRAWLERS,
    FetchResult,
    SiteAuditor,
    analyze_json_ld,
    analyze_llms_txt,
    compare_product_truth,
    crawler_status,
    parse_robots,
    product_schema_values,
)


def fetch(body: str, status: int = 200, content_type: str = "text/plain") -> FetchResult:
    result = FetchResult(url="https://example.com/llms.txt")
    result.status = status
    result.text = body
    result.content_type = content_type
    result.bytes = len(body.encode("utf-8"))
    return result


class CrawlerCatalogueTest(unittest.TestCase):
    def test_fifteen_crawlers_nine_answer_six_training(self):
        self.assertEqual(len(AI_CRAWLERS), 15)
        self.assertEqual(len(ANSWER_CRAWLERS), 9)
        self.assertEqual(len(TRAINING_CRAWLERS), 6)
        self.assertIn("OAI-SearchBot", ANSWER_CRAWLERS)
        self.assertIn("GPTBot", TRAINING_CRAWLERS)
        self.assertIn("Claude-User", ANSWER_CRAWLERS)
        self.assertIn("Amazonbot", TRAINING_CRAWLERS)


class RobotsTest(unittest.TestCase):
    def test_training_only_block_is_not_a_blocked_answer_bot(self):
        groups, _ = parse_robots("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nDisallow: /cart\n")
        gpt = crawler_status(groups, "GPTBot")
        search = crawler_status(groups, "OAI-SearchBot")
        self.assertEqual(gpt["status"], "blocked")
        self.assertEqual(gpt["role"], "training")
        self.assertEqual(search["status"], "allowed-by-wildcard")
        self.assertFalse(search["blockedAtRoot"])

    def test_allow_beats_disallow_and_longest_match_wins(self):
        body = (
            "User-agent: ClaudeBot\n"
            "Disallow: /blog/\n"
            "Allow: /blog/public/\n"
        )
        groups, _ = parse_robots(body)
        info = crawler_status(groups, "ClaudeBot")
        self.assertEqual(info["status"], "partially-blocked")
        self.assertEqual(info["blockedPaths"], ["/blog/"])

    def test_wildcard_pattern(self):
        groups, _ = parse_robots("User-agent: Bingbot\nDisallow: /*/private/\n")
        info = crawler_status(groups, "Bingbot", paths=("/", "/private/", "/shop/private/"))
        self.assertEqual(info["blockedPaths"], ["/shop/private/"])

    def test_named_but_unrestricted_is_allowed(self):
        groups, _ = parse_robots("User-agent: PerplexityBot\nDisallow:\n")
        info = crawler_status(groups, "PerplexityBot")
        self.assertEqual(info["status"], "allowed")
        self.assertTrue(info["namedInRobotsTxt"])


class LlmsTxtTest(unittest.TestCase):
    def test_valid_file(self):
        body = "# Example\n\n> One line summary.\n\n## Pages\n- [Home](https://example.com/)\n- [About](https://example.com/about)\n"
        info = analyze_llms_txt(fetch(body), "llms.txt")
        self.assertTrue(info["exists"])
        self.assertEqual(info["verdict"], "valid")
        self.assertFalse(info["soft404"])

    def test_soft_404_html_page(self):
        info = analyze_llms_txt(fetch("<!DOCTYPE html><html><body>404</body></html>", content_type="text/html"),
                                "llms.txt")
        self.assertFalse(info["exists"])
        self.assertTrue(info["soft404"])
        self.assertEqual(info["verdict"], "soft-404")

    def test_missing_404(self):
        info = analyze_llms_txt(fetch("", status=404), "llms.txt")
        self.assertEqual(info["verdict"], "missing")
        self.assertFalse(info["soft404"])

    def test_missing_summary_block_on_llms_txt(self):
        body = "# Example\n\n## Pages\n- [Home](https://example.com/)\n- [About](https://example.com/about)\n- [Shop](https://example.com/shop)\n"
        info = analyze_llms_txt(fetch(body), "llms.txt")
        self.assertIn("no short summary block under the title", info["issues"])

    def test_llms_full_does_not_need_summary_block(self):
        body = "# Example full text\n\n" + "\n\n".join(f"Paragraph {i} with real content." for i in range(8)) + \
               "\n- [Home](https://example.com/)\n"
        info = analyze_llms_txt(fetch(body), "llms-full.txt")
        self.assertNotIn("no short summary block under the title", info["issues"])

    def test_markup_in_body(self):
        body = "# Example\n\n> Summary\n\n<div>not markdown</div>\n- [a](https://a)\n- [b](https://b)\n"
        info = analyze_llms_txt(fetch(body), "llms.txt")
        self.assertIn("contains HTML markup instead of plain markdown", info["issues"])


class ProductTruthTest(unittest.TestCase):
    @staticmethod
    def sample(**kwargs):
        base = {
            "handle": "tee",
            "pageFound": True,
            "pageUrl": "https://shop.test/products/tee",
            "schemaPrice": None,
            "schemaAvailability": "",
            "feedAvailable": True,
            "variantPrices": [20.0],
            "variantCount": 1,
        }
        base.update(kwargs)
        return base

    def test_single_variant_price_match(self):
        result = compare_product_truth([self.sample(schemaPrice=20.0, schemaAvailability="https://schema.org/InStock")])
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["verdict"], "match")
        self.assertEqual(result["mismatches"], [])

    def test_single_variant_price_mismatch(self):
        result = compare_product_truth([self.sample(schemaPrice=25.0, schemaAvailability="https://schema.org/InStock")])
        self.assertEqual(result["verdict"], "mismatch")
        self.assertEqual(result["mismatches"][0]["kind"], "price")
        self.assertEqual(result["mismatches"][0]["feed"], 20.0)

    def test_multi_variant_match_if_any_variant_matches(self):
        sample = self.sample(schemaPrice=30.0, variantPrices=[20.0, 25.0, 30.0], variantCount=3)
        result = compare_product_truth([sample])
        self.assertEqual(result["verdict"], "match")

    def test_multi_variant_no_match(self):
        sample = self.sample(schemaPrice=99.0, variantPrices=[20.0, 25.0], variantCount=2)
        result = compare_product_truth([sample])
        self.assertEqual(result["verdict"], "mismatch")
        self.assertEqual(result["mismatches"][0]["kind"], "price")

    def test_stock_mismatch_single_variant(self):
        sample = self.sample(schemaPrice=20.0, feedAvailable=True,
                             schemaAvailability="https://schema.org/OutOfStock")
        result = compare_product_truth([sample])
        kinds = [m["kind"] for m in result["mismatches"]]
        self.assertIn("stock", kinds)

    def test_stock_not_compared_for_multi_variant(self):
        sample = self.sample(schemaPrice=20.0, feedAvailable=True, variantPrices=[20.0, 25.0], variantCount=2,
                             schemaAvailability="https://schema.org/OutOfStock")
        result = compare_product_truth([sample])
        self.assertEqual(result["mismatches"], [])

    def test_no_markup_price(self):
        result = compare_product_truth([self.sample(schemaPrice=None)])
        self.assertEqual(result["verdict"], "no-markup-price")

    def test_price_parsed_from_string(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@type":"Product","name":"Tee","offers":'
            '{"@type":"Offer","price":"45.00","priceCurrency":"USD",'
            '"availability":"https://schema.org/InStock"}}</script>',
            "lxml",
        )
        values = product_schema_values(soup)
        self.assertEqual(values["price"], 45.0)
        self.assertIn("InStock", values["availability"])

    def test_product_group_aggregate_offer_is_a_product(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup",'
            '"name":"Wool Runner","offers":{"@type":"AggregateOffer","priceCurrency":"USD",'
            '"lowPrice":"120.00","highPrice":"120.00","availability":"https://schema.org/InStock"}}</script>',
            "lxml",
        )
        values = product_schema_values(soup)
        self.assertTrue(values["hasProductNode"])
        self.assertEqual(values["price"], 120.0)
        self.assertEqual(values["priceCurrency"], "USD")

    def test_product_group_is_not_an_offer_without_price(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup",'
            '"name":"Trail Tee","hasVariant":[{"@type":"Product","name":"Trail Tee S",'
            '"offers":{"@type":"Offer","price":"32.00","priceCurrency":"USD"}}]}</script>',
            "lxml",
        )
        ld = analyze_json_ld(soup)
        self.assertNotIn("offer without price", ld["productIssues"])
        self.assertNotIn("offer without priceCurrency", ld["productIssues"])


class FixListTest(unittest.TestCase):
    @staticmethod
    def record(blocked, training, firewall_blocked=None):
        return {
            "status": "ok",
            "errors": [],
            "robotsTxt": {
                "enabled": True,
                "found": True,
                "status": 200,
                "blocked": blocked,
                "partiallyBlocked": [],
                "blockedTraining": training,
                "bots": {bot: {"blockedPaths": ["/blog/"]} for bot in blocked + training},
            },
            "llmsTxt": {"enabled": True, "files": {}, "verdict": "missing"},
            "botFirewall": {"probes": [], "blocked": firewall_blocked or [], "served": [], "verdict": "not-probed"},
            "productData": {"enabled": True, "verdict": "not-shopify"},
            "sitemap": {"enabled": True, "found": True, "deadSamples": []},
            "pageSummary": {"pagesAudited": 1, "pagesWithJsonLd": 1},
        }

    def test_training_block_produces_info_not_critical(self):
        auditor = SiteAuditor(None, {})
        fixes = auditor._domain_fixes(self.record(blocked=[], training=["GPTBot", "CCBot"]))
        severities = {(f["area"], f["severity"]) for f in fixes}
        self.assertIn(("ai-crawler-access", "info"), severities)
        self.assertNotIn(("ai-crawler-access", "critical"), severities)

    def test_blocked_answer_bot_is_critical(self):
        auditor = SiteAuditor(None, {})
        fixes = auditor._domain_fixes(self.record(blocked=["PerplexityBot"], training=[]))
        self.assertIn("critical", [f["severity"] for f in fixes if f["area"] == "ai-crawler-access"])

    def test_firewall_block_is_critical(self):
        auditor = SiteAuditor(None, {})
        fixes = auditor._domain_fixes(
            self.record(blocked=[], training=[], firewall_blocked=[{"bot": "ClaudeBot", "status": 403}])
        )
        self.assertTrue(any("bot firewall" in f["issue"].lower() and f["severity"] == "critical" for f in fixes))


if __name__ == "__main__":
    unittest.main()
