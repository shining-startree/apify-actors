"""Unit tests for the Link Preview API parser.

Run from the Actor folder:  python -m unittest discover -s tests -v
No network and no Apify account are needed.
"""

from __future__ import annotations

import sys
import unittest
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from src import unfurl  # noqa: E402


def fetched(url: str = "https://example.com/post", body: bytes = b"", status: int = 200, headers=None):
    return {
        "statusCode": status,
        "finalUrl": url,
        "redirects": [],
        "headers": headers or {"content-type": "text/html; charset=utf-8"},
        "body": body,
        "truncated": False,
        "elapsedMs": 42,
    }


FULL_PAGE = """<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <title>Fallback title</title>
  <meta property="og:title" content="OG title">
  <meta property="og:description" content="OG description">
  <meta property="og:site_name" content="Star Site">
  <meta property="og:type" content="article">
  <meta property="og:image" content="/img/cover.png">
  <meta property="og:image:alt" content="Cover alt">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:site" content="@star">
  <meta name="theme-color" content="#123456">
  <link rel="canonical" href="https://example.com/post">
  <link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">
  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
  <link rel="mask-icon" href="/mask.svg">
  <link rel="alternate" type="application/rss+xml" href="/feed.xml" title="Feed">
  <link rel="alternate" type="application/json+oembed" href="https://example.com/oembed?url=x">
  <link rel="manifest" href="/manifest.json">
  <script type="application/ld+json">
  {"@context":"https://schema.org","@graph":[
    {"@type":"WebSite","name":"Star Site"},
    {"@type":"NewsArticle","headline":"Schema headline","author":[{"@type":"Person","name":"Jane Doe"}],
     "publisher":{"@type":"Organization","name":"Star Media"},"datePublished":"2026-12-01T09:00:00+09:00",
     "image":{"url":"/img/schema.jpg"}}
  ]}
  </script>
  <script type="application/ld+json">{ this is not json }</script>
</head>
<body><h1>Body</h1></body>
</html>
"""


def png_bytes(width: int = 1200, height: int = 630, color=(200, 30, 30)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


class UrlTests(unittest.TestCase):
    def test_bare_domain_gets_https(self):
        self.assertEqual(unfurl.normalize_url("example.com"), "https://example.com")

    def test_fragment_is_dropped(self):
        self.assertEqual(unfurl.normalize_url("https://example.com/a#b"), "https://example.com/a")

    def test_scheme_relative(self):
        self.assertEqual(unfurl.normalize_url("//example.com/x"), "https://example.com/x")

    def test_rejects_non_http(self):
        self.assertIsNone(unfurl.normalize_url("ftp://example.com"))
        self.assertIsNone(unfurl.normalize_url("javascript:alert(1)"))
        self.assertIsNone(unfurl.normalize_url(""))
        self.assertIsNone(unfurl.normalize_url("not a url"))

    def test_wrapped_angle_brackets(self):
        self.assertEqual(unfurl.normalize_url("<https://example.com>"), "https://example.com")

    def test_domain_of_strips_www(self):
        self.assertEqual(unfurl.domain_of("https://www.Example.com/x"), "example.com")

    def test_absolutize(self):
        self.assertEqual(unfurl.absolutize("/a.png", "https://example.com/x/y"), "https://example.com/a.png")
        self.assertIsNone(unfurl.absolutize("javascript:void(0)", "https://example.com/"))


class DecodeTests(unittest.TestCase):
    def test_meta_charset_euc_kr(self):
        body = '<html><head><meta charset="euc-kr"></head><body>한글</body></html>'.encode("euc-kr")
        self.assertIn("한글", unfurl.decode_body(body, {"content-type": "text/html"}))

    def test_header_charset_wins(self):
        body = "café".encode("latin-1")
        html = b"<meta charset='utf-8'><p>" + body + b"</p>"
        text = unfurl.decode_body(html, {"content-type": "text/html; charset=iso-8859-1"})
        self.assertIn("café", text)

    def test_unknown_charset_falls_back(self):
        self.assertIn("ok", unfurl.decode_body(b"<p>ok</p>", {"content-type": "text/html; charset=nope"}))

    def test_content_kind(self):
        self.assertEqual(unfurl.content_kind("text/html; charset=utf-8"), "html")
        self.assertEqual(unfurl.content_kind("image/jpeg"), "image")
        self.assertEqual(unfurl.content_kind("application/pdf"), "document")
        self.assertEqual(unfurl.content_kind(""), "unknown")


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.page = unfurl.parse_html(FULL_PAGE, "https://example.com/post")

    def test_meta_precedence(self):
        self.assertEqual(self.page["metas"]["og:title"], "OG title")
        self.assertEqual(self.page["titleTag"], "Fallback title")

    def test_canonical_language_theme(self):
        self.assertEqual(self.page["canonical"], "https://example.com/post")
        self.assertEqual(self.page["language"], "ko")
        self.assertEqual(self.page["metas"]["theme-color"], "#123456")

    def test_icon_ranking_prefers_apple_touch(self):
        icons = self.page["icons"]
        self.assertEqual(icons[0]["rel"], "apple-touch-icon")
        self.assertEqual(icons[0]["pixels"], 180 * 180)
        self.assertNotEqual(icons[0]["url"], "https://example.com/mask.svg")

    def test_feed_and_oembed(self):
        self.assertEqual(self.page["feeds"][0]["url"], "https://example.com/feed.xml")
        self.assertEqual(self.page["feeds"][0]["type"], "rss")
        self.assertEqual(self.page["oembed"]["format"], "json")

    def test_broken_jsonld_is_skipped(self):
        self.assertEqual(len(self.page["jsonld"]), 1)

    def test_jsonld_graph_and_image(self):
        summary = unfurl.summarize_jsonld(self.page["jsonld"])
        self.assertIn("NewsArticle", summary["types"])
        self.assertEqual(summary["primaryType"], "NewsArticle")
        self.assertEqual(summary["headline"], "Schema headline")
        self.assertEqual(summary["author"], "Jane Doe")
        self.assertEqual(summary["publisher"], "Star Media")
        self.assertEqual(self.page["jsonldImage"], "https://example.com/img/schema.jpg")


class StructuredTests(unittest.TestCase):
    def test_product_offer_list(self):
        blocks = [{
            "@type": "Product",
            "name": "Desk",
            "offers": [{"@type": "Offer", "price": "199.00", "priceCurrency": "USD",
                        "availability": "https://schema.org/InStock"}],
        }]
        summary = unfurl.summarize_jsonld(blocks)
        self.assertEqual(summary["offer"], {"price": "199.00", "currency": "USD", "availability": "InStock"})

    def test_empty(self):
        summary = unfurl.summarize_jsonld([])
        self.assertIsNone(summary["primaryType"])
        self.assertEqual(summary["types"], [])

    def test_card_types(self):
        empty = unfurl.summarize_jsonld([])
        self.assertEqual(unfurl.card_type("video.other", empty, None), "video")
        self.assertEqual(unfurl.card_type("article", empty, None), "article")
        self.assertEqual(unfurl.card_type("website", empty, "player"), "video")
        self.assertEqual(unfurl.card_type("website", empty, None), "website")
        product = unfurl.summarize_jsonld([{"@type": "Product"}])
        self.assertEqual(unfurl.card_type(None, product, None), "product")
        self.assertEqual(unfurl.card_type(None, unfurl.summarize_jsonld([{"@type": "Organization"}]), None), "website")


class BuildTests(unittest.TestCase):
    def build(self, html: str, image=None, url="https://example.com/post"):
        page = unfurl.parse_html(html, url)
        return unfurl.build_preview(url=url, fetched=fetched(url), page=page, image=image, oembed=None)

    def test_full_record(self):
        record = self.build(FULL_PAGE)
        self.assertTrue(record["ok"])
        self.assertEqual(record["cardType"], "article")
        preview = record["preview"]
        self.assertEqual(preview["title"], "OG title")
        self.assertEqual(preview["description"], "OG description")
        self.assertEqual(preview["siteName"], "Star Site")
        self.assertEqual(preview["image"]["url"], "https://example.com/img/cover.png")
        self.assertEqual(preview["image"]["alt"], "Cover alt")
        self.assertEqual(preview["sources"]["title"], "og:title")
        self.assertEqual(record["twitter"]["card"], "summary_large_image")
        self.assertEqual(record["warnings"], [])

    def test_relative_image_is_resolved_and_flagged(self):
        record = self.build(FULL_PAGE, image={"width": 1200, "height": 630, "loads": True})
        self.assertTrue(record["preview"]["image"]["wasRelative"])
        self.assertEqual(record["preview"]["image"]["aspectRatio"], 1.905)

    def test_small_image_warning(self):
        record = self.build(FULL_PAGE, image={"width": 280, "height": 280, "loads": True})
        codes = [w["code"] for w in record["warnings"]]
        self.assertIn("image-below-600x315", codes)

    def test_image_did_not_load(self):
        record = self.build(FULL_PAGE, image={"width": None, "height": None, "loads": False, "error": "404"})
        self.assertIn("image-did-not-load", [w["code"] for w in record["warnings"]])

    def test_minimal_page_warnings(self):
        record = self.build("<html><head><title>Only a title</title></head><body></body></html>")
        codes = {w["code"] for w in record["warnings"]}
        self.assertEqual(
            codes,
            {"no-description", "no-image", "no-twitter-card"},
        )
        self.assertEqual(record["preview"]["title"], "Only a title")
        self.assertEqual(record["preview"]["siteName"], "example.com")

    def test_long_title_and_description(self):
        html = (
            "<html><head><meta property='og:title' content='" + "t" * 90 + "'>"
            "<meta name='description' content='" + "d" * 240 + "'></head></html>"
        )
        codes = [w["code"] for w in self.build(html)["warnings"]]
        self.assertIn("title-over-70-chars", codes)
        self.assertIn("description-over-200-chars", codes)

    def test_insecure_image_on_https(self):
        html = "<html><head><meta property='og:image' content='http://cdn.example.com/a.png'></head></html>"
        record = self.build(html)
        self.assertIn("insecure-image-url", [w["code"] for w in record["warnings"]])

    def test_no_title_at_all(self):
        record = self.build("<html><head></head><body>x</body></html>")
        self.assertIn("no-title", [w["code"] for w in record["warnings"]])


class ImageTests(unittest.TestCase):
    def test_png_dimensions_and_colour(self):
        info = unfurl.inspect_image_bytes(png_bytes(1200, 630, (200, 30, 30)), "image/png")
        self.assertTrue(info["loads"])
        self.assertEqual((info["width"], info["height"]), (1200, 630))
        self.assertEqual(info["format"], "png")
        self.assertTrue(info["dominantColor"].startswith("#"))
        self.assertGreater(info["bytes"], 0)

    def test_not_an_image(self):
        info = unfurl.inspect_image_bytes(b"<html>nope</html>", "text/html")
        self.assertFalse(info["loads"])
        self.assertTrue(info["error"])

    def test_svg_size(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="32"></svg>'
        info = unfurl.inspect_image_bytes(svg, "image/svg+xml")
        self.assertEqual((info["width"], info["height"]), (64, 32))
        self.assertEqual(info["format"], "svg")


class ChargeTests(unittest.TestCase):
    def setUp(self):
        from src.main import is_chargeable  # imports the Apify SDK only
        self.is_chargeable = is_chargeable

    def test_error_not_chargeable(self):
        self.assertFalse(self.is_chargeable({"ok": False, "kind": "error"}))

    def test_empty_html_not_chargeable(self):
        self.assertFalse(self.is_chargeable({"ok": True, "kind": "html", "preview": {"title": None, "description": None, "image": None}}))

    def test_titled_html_chargeable(self):
        self.assertTrue(self.is_chargeable({"ok": True, "kind": "html", "preview": {"title": "x", "description": None, "image": None}}))

    def test_image_chargeable(self):
        self.assertTrue(self.is_chargeable({"ok": True, "kind": "image"}))


if __name__ == "__main__":
    unittest.main()
