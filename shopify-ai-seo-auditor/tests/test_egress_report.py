"""Tests for the partial unblocker fallback and the run report.

    python3 -m unittest discover -s tests

No network: the fallback's decisions are pure functions, and the HTTP call is
mocked at the client boundary.
"""

from __future__ import annotations

import asyncio
import json
import unittest

from src import egress, report


class BlockDetectionTests(unittest.TestCase):
    def test_refusal_statuses(self):
        for status in (401, 403, 406, 429, 503):
            self.assertTrue(egress.looks_blocked(status, ""), status)

    def test_ordinary_errors_are_not_blocked(self):
        for status in (200, 301, 404, 410, 500):
            self.assertFalse(egress.looks_blocked(status, ""), status)

    def test_challenge_page_title(self):
        self.assertTrue(egress.looks_blocked(200, "<title>Just a moment...</title>"))

    def test_cloudflare_marker(self):
        self.assertTrue(egress.looks_blocked(200, "<div class='cf-browser-verification'>"))

    def test_ordinary_page_is_not_a_challenge(self):
        self.assertFalse(egress.looks_blocked(200, "<html><title>Cedar candle</title><p>45 hours</p>"))

    def test_no_status_is_not_blocked(self):
        self.assertFalse(egress.looks_blocked(None, "Just a moment"))


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self):
        cfg = egress.read_config({})
        self.assertFalse(cfg.unblocker)
        self.assertFalse(cfg.enabled)

    def test_on_when_asked(self):
        cfg = egress.read_config({"unblockerFallback": True})
        self.assertTrue(cfg.unblocker)

    def test_enabled_needs_a_proxy(self):
        cfg = egress.read_config({"unblockerFallback": True})
        self.assertFalse(cfg.enabled)
        cfg.proxy_url = "http://u:p@proxy.example:8000"
        self.assertTrue(cfg.enabled)

    def test_budget_is_clamped(self):
        cfg = egress.read_config({"unblockerFallback": True, "unblockerBudgetBytes": 10})
        self.assertEqual(cfg.budget_bytes, 50_000)
        cfg = egress.read_config({"unblockerFallback": True, "unblockerBudgetBytes": 10**12})
        self.assertEqual(cfg.budget_bytes, 20_000_000)

    def test_explicit_proxy_url(self):
        cfg = egress.read_config({"unblockerFallback": True, "unblockerProxyUrl": "http://user:pw@host:8000"})
        self.assertEqual(cfg.proxy_url, "http://user:pw@host:8000")
        self.assertTrue(cfg.enabled)

    def test_bad_proxy_url_is_ignored(self):
        cfg = egress.read_config({"unblockerFallback": True, "unblockerProxyUrl": "ftp://nope"})
        self.assertIsNone(cfg.proxy_url)

    def test_summary_shape(self):
        cfg = egress.read_config({"unblockerFallback": True})
        cfg.proxy_url = "http://u:p@host:8000"
        cfg.attempts = 2
        cfg.saved = 1
        cfg.used_bytes = 1234
        summary = cfg.summary()
        self.assertEqual(summary["unblockerAttempts"], 2)
        self.assertEqual(summary["unblockerPagesSaved"], 1)
        self.assertEqual(summary["unblockerBytes"], 1234)
        self.assertTrue(summary["unblockerEnabled"])
        self.assertIn("2 blocked page(s)", cfg.line())


class BudgetTests(unittest.TestCase):
    def test_budget_exhausted_blocks_further_attempts(self):
        cfg = egress.read_config({"unblockerFallback": True})
        cfg.proxy_url = "http://u:p@host:8000"
        cfg.budget_bytes = 100
        cfg.used_bytes = 100
        result = asyncio.run(egress.fetch(cfg, "https://example.com/"))
        self.assertIsNone(result)
        self.assertTrue(cfg.budget_exhausted)
        self.assertFalse(cfg.enabled)

    def test_no_attempt_without_proxy(self):
        cfg = egress.read_config({"unblockerFallback": True})
        self.assertIsNone(asyncio.run(egress.fetch(cfg, "https://example.com/")))
        self.assertEqual(cfg.attempts, 0)


class MockResponse:
    def __init__(self, status=200, body=b"<html>ok</html>", headers=None, url="https://example.com/"):
        self.status_code = status
        self._body = body
        self.headers = headers or {"content-type": "text/html"}
        self.url = url
        self.encoding = "utf-8"

    async def aiter_bytes(self):
        yield self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class MockClient:
    def __init__(self, response):
        self.response = response

    def stream(self, *args, **kwargs):
        return self.response


class FetchTests(unittest.TestCase):
    def tearDown(self):
        asyncio.run(egress.aclose())

    def test_fetch_counts_bytes_and_reports_unblocker(self):
        cfg = egress.read_config({"unblockerFallback": True})
        cfg.proxy_url = "http://u:p@host:8000"
        egress.client_holder["client"] = MockClient(MockResponse(body=b"<html>real page</html>"))
        result = asyncio.run(egress.fetch(cfg, "https://example.com/"))
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["viaUnblocker"])
        self.assertEqual(cfg.attempts, 1)
        self.assertGreater(cfg.used_bytes, 0)
        self.assertIn("real page", result["text"])

    def test_fetch_caps_the_body(self):
        cfg = egress.read_config({"unblockerFallback": True, "unblockerMaxBytes": 20_000})
        cfg.proxy_url = "http://u:p@host:8000"
        egress.client_holder["client"] = MockClient(MockResponse(body=b"x" * 5000))
        result = asyncio.run(egress.fetch(cfg, "https://example.com/"))
        self.assertLessEqual(result["bytes"], 20_000)

    def test_transport_error_is_reported_not_raised(self):
        cfg = egress.read_config({"unblockerFallback": True})
        cfg.proxy_url = "http://u:p@host:8000"

        class Boom:
            def stream(self, *a, **k):
                raise egress.httpx.ConnectError("no route")

        egress.client_holder["client"] = Boom()
        result = asyncio.run(egress.fetch(cfg, "https://example.com/"))
        self.assertIsNone(result)
        self.assertIn("ConnectError", cfg.last_error or "")


class ReportTests(unittest.TestCase):
    SUMMARY = {"urlsRequested": 3, "previewsGenerated": 2, "failed": 1,
               "unblockerAttempts": 1, "unblockerPagesSaved": 1}
    ROWS = [["https://a.example/", "ok", "website", "Title A", "Desc A", 200, "direct"],
            ["https://b.example/", "blocked", None, None, None, 403, "unblocker"]]

    def test_markdown_has_title_summary_and_rows(self):
        out = report.render_markdown(title="Link previews", subtitle="2 of 3",
                                     summary=self.SUMMARY,
                                     table_headers=["URL", "Result"], table_rows=self.ROWS,
                                     notes=["Unblocker fallback: 1 blocked page(s) retried."],
                                     footer="Footer line")
        self.assertTrue(out.startswith("# Link previews"))
        self.assertIn("## Run summary", out)
        self.assertIn("| urlsRequested | 3 |", out)
        self.assertIn("https://a.example/", out)
        self.assertIn("Footer line", out)

    def test_markdown_escapes_pipes_and_newlines(self):
        out = report.render_markdown(title="t", table_headers=["A"], table_rows=[["a|b\nc"]])
        self.assertIn("a\\|b c", out)

    def test_html_is_standalone_and_escaped(self):
        out = report.render_html(title="Link previews", subtitle="2 of 3", summary=self.SUMMARY,
                                 table_headers=["URL", "Title"],
                                 table_rows=[["https://a.example/?x=<script>", "<b>bold</b>"]],
                                 notes=["note"], footer="Footer line")
        self.assertIn("<!doctype html>", out)
        self.assertIn("<style>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("<script>alert", out)
        self.assertIn("Footer line", out)

    def test_html_has_no_template_markers_left(self):
        out = report.render_html(title="t", summary={"a": 1}, table_headers=["A"], table_rows=[["1"]],
                                 notes=["n"], footer="f")
        self.assertNotIn("undefined", out)
        self.assertNotIn("None", out)

    def test_json_round_trip_of_summary_numbers(self):
        out = report.render_html(title="t", summary=self.SUMMARY)
        self.assertIn("unblockerAttempts", out)
        json.dumps(self.SUMMARY)  # values stay serialisable for the KV summary


if __name__ == "__main__":
    unittest.main()
