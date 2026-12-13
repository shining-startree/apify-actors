"""Offline unit tests for the Shopify AI-Search, SEO & Lead Qualifier.

No network: every check is fed a synthetic FetchResult, robots.txt body or HTML.
Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.main import (  # noqa: E402
    AI_BOTS,
    ANSWER_BOTS,
    TRAINING_BOTS,
    FetchResult,
    StoreAuditor,
    analyze_json_ld,
    analyze_llms_file,
    bot_access,
    compare_product_truth,
    parse_robots,
    product_schema_values,
)


def fetch(body: str, status: int = 200, content_type: str = "text/plain") -> FetchResult:
    result = FetchResult(url="https://shop.test/llms.txt")
    result.status = status
    result.text = body
    result.content_type = content_type
    result.bytes = len(body.encode("utf-8"))
    return result


class CatalogueTest(unittest.TestCase):
    def test_fifteen_bots_split(self):
        self.assertEqual(len(AI_BOTS), 15)
        self.assertEqual(len(ANSWER_BOTS), 9)
        self.assertEqual(len(TRAINING_BOTS), 6)
        self.assertEqual(AI_BOTS["GPTBot"]["role"], "training")
        self.assertEqual(AI_BOTS["OAI-SearchBot"]["role"], "answer")


class RobotsTest(unittest.TestCase):
    def test_partially_blocked_when_one_path_closed(self):
        groups, _ = parse_robots("User-agent: ClaudeBot\nDisallow: /products/\n")
        info = bot_access(groups, "ClaudeBot", ("/", "/products/", "/blog/"))
        self.assertEqual(info["status"], "partially-blocked")
        self.assertTrue(info["blocked"])
        self.assertEqual(info["blockedPaths"], ["/products/"])

    def test_training_bot_block_is_reported_with_role(self):
        groups, _ = parse_robots("User-agent: GPTBot\nDisallow: /\n")
        info = bot_access(groups, "GPTBot")
        self.assertEqual(info["status"], "blocked")
        self.assertEqual(info["role"], "training")

    def test_wildcard_allow(self):
        groups, _ = parse_robots("User-agent: *\nDisallow: /cart\nAllow: /\n")
        info = bot_access(groups, "PerplexityBot")
        self.assertEqual(info["status"], "allowed-by-wildcard")
        self.assertFalse(info["blocked"])


class LlmsFileTest(unittest.TestCase):
    def test_soft_404(self):
        info = analyze_llms_file(fetch("<html><body>Not found</body></html>", content_type="text/html"),
                                 "llms.txt")
        self.assertTrue(info["soft404"])
        self.assertEqual(info["verdict"], "soft-404")

    def test_valid(self):
        body = "# Shop\n\n> Waxed canvas bags.\n\n## Shop\n- [Bags](https://shop.test/collections/bags)\n- [About](https://shop.test/pages/about)\n"
        info = analyze_llms_file(fetch(body), "llms.txt")
        self.assertEqual(info["verdict"], "valid")

    def test_markup_detected(self):
        body = "# Shop\n\n> Summary\n\n<span>html</span>\n- [a](https://a)\n- [b](https://b)\n"
        info = analyze_llms_file(fetch(body), "llms.txt")
        self.assertIn("contains HTML markup instead of plain markdown", info["issues"])


class ProductTruthTest(unittest.TestCase):
    @staticmethod
    def sample(**kwargs):
        base = {
            "handle": "bag",
            "pageFound": True,
            "pageUrl": "https://shop.test/products/bag",
            "schemaPrice": None,
            "schemaAvailability": "",
            "feedAvailable": True,
            "variantPrices": [45.0],
            "variantCount": 1,
        }
        base.update(kwargs)
        return base

    def test_match(self):
        result = compare_product_truth([self.sample(schemaPrice=45.0, schemaAvailability="https://schema.org/InStock")])
        self.assertEqual(result["verdict"], "match")

    def test_price_mismatch(self):
        result = compare_product_truth([self.sample(schemaPrice=39.0, schemaAvailability="https://schema.org/InStock")])
        self.assertEqual(result["verdict"], "mismatch")
        self.assertEqual(result["mismatches"][0]["feed"], 45.0)

    def test_variant_group_only_flagged_when_no_variant_matches(self):
        sample = self.sample(schemaPrice=45.0, variantPrices=[45.0, 60.0], variantCount=2)
        self.assertEqual(compare_product_truth([sample])["verdict"], "match")
        sample = self.sample(schemaPrice=12.0, variantPrices=[45.0, 60.0], variantCount=2)
        self.assertEqual(compare_product_truth([sample])["verdict"], "mismatch")

    def test_stock_out_of_stock_mismatch(self):
        sample = self.sample(schemaPrice=45.0, feedAvailable=False,
                             schemaAvailability="https://schema.org/InStock")
        result = compare_product_truth([sample])
        self.assertEqual(result["mismatches"][0]["kind"], "stock")

    def test_schema_values_from_html(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@graph":['
            '{"@type":"BreadcrumbList"},'
            '{"@type":"Product","name":"Bag","offers":{"@type":"Offer","price":45.0,'
            '"priceCurrency":"USD","availability":"https://schema.org/InStock"}}]}</script>',
            "lxml",
        )
        values = product_schema_values(soup)
        self.assertTrue(values["hasProductNode"])
        self.assertEqual(values["price"], 45.0)
        self.assertEqual(values["priceCurrency"], "USD")

    def test_product_group_with_aggregate_offer_is_a_product(self):
        """Shopify emits ProductGroup + AggregateOffer; it must not read as unpriced."""
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup",'
            '"name":"Wool Runner","productGroupID":"WR","offers":{"@type":"AggregateOffer",'
            '"priceCurrency":"USD","lowPrice":"120.00","highPrice":"120.00","offerCount":12,'
            '"availability":"https://schema.org/InStock"}}</script>',
            "lxml",
        )
        values = product_schema_values(soup)
        self.assertTrue(values["hasProductNode"])
        self.assertEqual(values["price"], 120.0)
        self.assertEqual(values["priceCurrency"], "USD")
        self.assertEqual(values["availability"], "https://schema.org/InStock")

    def test_product_group_price_read_from_variant(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup",'
            '"name":"Trail Tee","hasVariant":[{"@type":"Product","name":"Trail Tee S",'
            '"offers":{"@type":"Offer","price":"32.00","priceCurrency":"USD"}}]}</script>',
            "lxml",
        )
        values = product_schema_values(soup)
        self.assertEqual(values["price"], 32.0)
        self.assertEqual(values["priceCurrency"], "USD")

    def test_json_ld_report_counts_a_product_group_once(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ProductGroup",'
            '"name":"Wool Runner","image":"https://cdn.test/w.jpg","brand":{"@type":"Brand","name":"Allbirds"},'
            '"offers":{"@type":"AggregateOffer","lowPrice":"120.00","priceCurrency":"USD"},'
            '"hasVariant":[{"@type":"Product","name":"Wool Runner 8"},'
            '{"@type":"Product","name":"Wool Runner 9"}]}</script>',
            "lxml",
        )
        ld = analyze_json_ld(soup)
        self.assertTrue(ld["hasProduct"])
        self.assertEqual(ld["products"], 1)
        self.assertTrue(ld["productDetails"][0]["hasPrice"])
        self.assertEqual(ld["productDetails"][0]["missing"], [])
        self.assertTrue(ld["productDetails"][0]["isGroup"])


class ScoringTest(unittest.TestCase):
    @staticmethod
    def base_record(**kwargs):
        record = {
            "https": True,
            "shopify": {"isShopify": True, "feedAvailable": True, "productCountEstimate": 20,
                        "feedEndpoint": "https://shop.test/products.json"},
            "homepage": {"title": "Shop", "titleLength": 20, "metaDescriptionLength": 120, "h1Count": 1,
                         "images": 5, "imageAltMissingRate": 0.0},
            "homepageJsonLd": {"blocks": 2, "hasProduct": False, "hasOffer": False, "hasAggregateRating": False,
                               "hasBreadcrumbList": False, "parseErrors": []},
            "aiCrawlerAccess": {
                "robotsTxtFound": True,
                "bots": {bot: {"status": "allowed-by-wildcard", "blocked": False, "blockedPaths": []}
                         for bot in AI_BOTS},
                "blocked": [], "partiallyBlocked": [], "blockedTraining": [],
            },
            "botFirewall": {"probes": [{"bot": "OAI-SearchBot", "status": 200, "verdict": "served"}],
                            "blocked": [], "served": ["OAI-SearchBot"], "verdict": "all-served"},
            "productPages": {"sampled": 2, "withProductSchema": 2, "withPrice": 2, "withAvailability": 2,
                             "withAggregateRating": 0, "withBreadcrumb": 0, "withParseErrors": 0},
            "productDataTruth": {"applicable": True, "comparedProducts": 2, "mismatches": [], "verdict": "match"},
            "contact": {"emails": ["a@shop.test"], "deliverableEmails": ["a@shop.test"], "socials": {"x_twitter": "x"},
                        "mx": {"storeDomain": {"hasMx": True}}},
            "discoveryFiles": {"enabled": True, "files": {"llms.txt": {"exists": True, "issues": []}},
                               "verdict": "valid"},
        }
        record.update(kwargs)
        return record

    def test_clean_store_scores_high(self):
        auditor = StoreAuditor(None, None, {})
        record = self.base_record()
        score = auditor._score(record, record["homepage"])
        self.assertGreaterEqual(score["seoScore"], 85)
        self.assertEqual(score["scoreBreakdown"]["aiCrawlerAccess"]["points"], 20.0)

    def test_blocked_training_bot_costs_nothing(self):
        auditor = StoreAuditor(None, None, {})
        record = self.base_record()
        record["aiCrawlerAccess"]["blockedTraining"] = ["GPTBot", "CCBot"]
        record["aiCrawlerAccess"]["bots"]["GPTBot"] = {"status": "blocked", "blocked": True, "blockedPaths": ["/"]}
        score = auditor._score(record, record["homepage"])
        self.assertEqual(score["scoreBreakdown"]["aiCrawlerAccess"]["points"], 20.0)

    def test_blocked_answer_bot_costs_points(self):
        auditor = StoreAuditor(None, None, {})
        record = self.base_record()
        record["aiCrawlerAccess"]["blocked"] = ["PerplexityBot"]
        record["aiCrawlerAccess"]["bots"]["PerplexityBot"] = {"status": "blocked", "blocked": True,
                                                              "blockedPaths": ["/"]}
        score = auditor._score(record, record["homepage"])
        self.assertLess(score["scoreBreakdown"]["aiCrawlerAccess"]["points"], 20.0)

    def test_firewall_block_scales_ai_points(self):
        auditor = StoreAuditor(None, None, {})
        record = self.base_record()
        record["botFirewall"] = {"probes": [{"bot": "a", "status": 403, "verdict": "blocked"},
                                           {"bot": "b", "status": 200, "verdict": "served"}],
                                 "blocked": [{"bot": "a", "status": 403}], "served": ["b"], "verdict": "blocked"}
        score = auditor._score(record, record["homepage"])
        self.assertAlmostEqual(score["scoreBreakdown"]["aiCrawlerAccess"]["points"], 10.0, places=1)

    def test_feed_mismatch_reduces_structured_data(self):
        auditor = StoreAuditor(None, None, {})
        clean = auditor._score(self.base_record(), self.base_record()["homepage"])
        record = self.base_record()
        record["productDataTruth"] = {
            "applicable": True, "comparedProducts": 2,
            "mismatches": [{"handle": "bag", "kind": "price", "feed": 45.0, "schema": 39.0}],
            "verdict": "mismatch",
        }
        mixed = auditor._score(record, record["homepage"])
        self.assertLess(mixed["scoreBreakdown"]["structuredData"]["points"],
                        clean["scoreBreakdown"]["structuredData"]["points"])


class FixListTest(unittest.TestCase):
    @staticmethod
    def record(**kwargs):
        record = {
            "status": "ok",
            "errors": [],
            "aiCrawlerAccess": {"robotsTxtFound": True, "blocked": [], "partiallyBlocked": [],
                                "blockedTraining": [], "bots": {}},
            "botFirewall": {"probes": [], "blocked": [], "verdict": "all-served"},
            "homepage": {"title": "Shop", "titleLength": 20, "metaDescription": "Real description of the shop.",
                         "metaDescriptionLength": 120, "h1Count": 1, "images": 1, "imageAltMissingRate": 0.0,
                         "canonical": "https://shop.test/", "canonicalMatchesPage": True, "noindex": False},
            "homepageJsonLd": {"hasProduct": True, "hasOffer": True, "hasAggregateRating": True,
                               "hasBreadcrumbList": True, "parseErrors": []},
            "productPages": {"sampled": 1, "withProductSchema": 1, "withPrice": 1, "withAvailability": 1,
                             "withAggregateRating": 1, "withBreadcrumb": 1, "withParseErrors": 0},
            "shopify": {"isShopify": True, "productCountEstimate": 10},
            "contact": {"hasContactRoute": True, "emails": ["a@shop.test"], "socials": {},
                        "mx": {"storeDomain": {"hasMx": True}}},
            "discoveryFiles": {"enabled": True, "files": {"llms.txt": {"exists": True, "issues": []}},
                               "verdict": "valid"},
            "productDataTruth": {"applicable": True, "comparedProducts": 1, "mismatches": [], "verdict": "match",
                                 "feedAvailable": True},
        }
        record.update(kwargs)
        return record

    def test_training_block_is_info_only(self):
        auditor = StoreAuditor(None, None, {})
        record = self.record()
        record["aiCrawlerAccess"]["blockedTraining"] = ["GPTBot"]
        fixes = auditor._priority_fixes(record)
        ai_fixes = [f for f in fixes if f["area"] == "ai-search"]
        self.assertEqual([f["severity"] for f in ai_fixes], ["info"])

    def test_price_mismatch_is_a_critical_fix(self):
        auditor = StoreAuditor(None, None, {})
        record = self.record()
        record["productDataTruth"] = {
            "applicable": True, "feedAvailable": True, "comparedProducts": 1,
            "mismatches": [{"handle": "bag", "kind": "price", "feed": 45.0, "schema": 39.0,
                            "pageUrl": "https://shop.test/products/bag"}],
            "verdict": "mismatch",
        }
        fixes = auditor._priority_fixes(record)
        self.assertTrue(any(f["area"] == "product-data" and f["severity"] == "critical" for f in fixes))

    def test_soft_404_llms_is_reported(self):
        auditor = StoreAuditor(None, None, {})
        record = self.record()
        record["discoveryFiles"] = {"enabled": True,
                                    "files": {"llms.txt": {"exists": False, "soft404": True, "issues": []}},
                                    "verdict": "soft-404"}
        fixes = auditor._priority_fixes(record)
        self.assertTrue(any("soft 404" in f["issue"] for f in fixes))


if __name__ == "__main__":
    unittest.main()
