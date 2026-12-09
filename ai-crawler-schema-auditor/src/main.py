#!/usr/bin/env python3
"""AI Crawler, llms.txt & JSON-LD Auditor — Apify Actor.

Checks whether any website can be read and cited by AI answer engines:
robots.txt rules for 8 AI crawlers, /llms.txt and /llms-full.txt, per-page
JSON-LD completeness, OpenGraph/canonical signals, and a 0-100 readiness score.

Pure HTTP (httpx + BeautifulSoup), no browser and no proxy by default.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from apify import Actor
from bs4 import BeautifulSoup

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

ACTOR_VERSION = "1.0.0"
EVENT_SITE_AUDITED = "site-audited"

BOT_USER_AGENT = (
    "Mozilla/5.0 (compatible; ApifyAICrawlerAuditor/1.0; +https://apify.com)"
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

REQUEST_TIMEOUT = 30.0
MAX_HTML_BYTES = 2_500_000
MAX_CONCURRENT_DOMAINS = 3

AI_CRAWLERS = (
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "PerplexityBot",
    "Google-Extended",
    "CCBot",
    "Applebot-Extended",
)

SKIP_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".pdf", ".zip", ".gz",
    ".css", ".js", ".json", ".xml", ".mp4", ".webm", ".mp3", ".woff", ".woff2", ".ttf",
)
PRIORITY_LINK_WORDS = (
    "about", "company", "product", "shop", "service", "solution", "pricing", "price",
    "faq", "blog", "docs", "documentation", "guide", "feature", "contact",
)

# Required properties per schema.org type (README-worthy subset).
REQUIRED_FIELDS: dict[str, list[str]] = {
    "Product": ["name", "image", "offers"],
    "Offer": ["price", "priceCurrency"],
    "Article": ["headline", "image", "datePublished", "author"],
    "NewsArticle": ["headline", "image", "datePublished", "author"],
    "BlogPosting": ["headline", "image", "datePublished", "author"],
    "Organization": ["name", "url", "logo"],
    "LocalBusiness": ["name", "address", "telephone"],
    "WebSite": ["name", "url"],
    "WebPage": ["name", "url"],
    "BreadcrumbList": ["itemListElement"],
    "FAQPage": ["mainEntity"],
    "Question": ["name", "acceptedAnswer"],
    "HowTo": ["name", "step"],
    "Recipe": ["name", "image", "recipeIngredient", "recipeInstructions"],
    "VideoObject": ["name", "description", "thumbnailUrl", "uploadDate"],
    "Event": ["name", "startDate", "location"],
    "SoftwareApplication": ["name", "applicationCategory", "offers"],
    "Course": ["name", "description", "provider"],
    "Review": ["itemReviewed", "reviewRating", "author"],
}

# Types worth flagging when a page has structured data but misses the core type.
CORE_TYPES = ("Organization", "WebSite", "WebPage", "Article", "BlogPosting", "Product",
              "FAQPage", "BreadcrumbList", "SoftwareApplication", "LocalBusiness")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parts = urlparse(raw)
    return urlunparse((parts.scheme or "https", parts.netloc, parts.path or "/", "", "", ""))


def origin_of(url: str) -> str:
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc}"


def site_root(url: str) -> str:
    """Directory a page lives in, used to find /llms.txt beside a sub-path site."""
    parts = urlparse(url)
    path = parts.path or "/"
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return urlunparse((parts.scheme, parts.netloc, path, "", "", ""))


def registrable_domain(host: str) -> str:
    host = (host or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    bits = host.split(".")
    if len(bits) <= 2:
        return host
    two_level = {"co", "com", "net", "org", "ac", "go", "or", "ne"}
    if bits[-2] in two_level and len(bits[-1]) == 2:
        return ".".join(bits[-3:])
    return ".".join(bits[-2:])


def text_of(node) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def truncate(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------- #
# Fetch layer
# --------------------------------------------------------------------------- #


@dataclass
class FetchResult:
    url: str
    status: int | None = None
    final_url: str = ""
    text: str = ""
    content_type: str = ""
    bytes: int = 0
    elapsed_ms: int = 0
    error: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300 and self.error is None

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type.lower()


class Fetcher:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self.request_count = 0

    async def get(self, url: str, *, max_bytes: int = MAX_HTML_BYTES) -> FetchResult:
        started = asyncio.get_event_loop().time()
        result = await self._get_with_ua(url, BOT_USER_AGENT, max_bytes)
        if result.status in (401, 403, 429, 503):
            retry = await self._get_with_ua(url, BROWSER_USER_AGENT, max_bytes)
            if retry.status != result.status and retry.status is not None:
                result = retry
                result.headers["x-auditor-ua-fallback"] = "browser"
        result.elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        return result

    async def _get_with_ua(self, url: str, ua: str, max_bytes: int) -> FetchResult:
        self.request_count += 1
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            async with self._client.stream("GET", url, headers=headers) as response:
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= max_bytes:
                        break
                body = b"".join(chunks)[:max_bytes]
                try:
                    text = body.decode(response.encoding or "utf-8", "replace")
                except (LookupError, UnicodeDecodeError):
                    text = body.decode("utf-8", "replace")
                return FetchResult(
                    url=url,
                    status=response.status_code,
                    final_url=str(response.url),
                    text=text,
                    content_type=response.headers.get("content-type", ""),
                    bytes=len(body),
                    headers={k.lower(): v for k, v in response.headers.items()},
                    error=None if response.status_code < 400 else f"HTTP {response.status_code}",
                )
        except httpx.TimeoutException:
            return FetchResult(url=url, error="timeout")
        except httpx.HTTPError as exc:
            return FetchResult(url=url, error=f"{type(exc).__name__}: {truncate(exc, 160)}")
        except Exception as exc:  # noqa: BLE001
            return FetchResult(url=url, error=f"{type(exc).__name__}: {truncate(exc, 160)}")


# --------------------------------------------------------------------------- #
# robots.txt
# --------------------------------------------------------------------------- #


def parse_robots(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    groups: list[dict[str, Any]] = []
    sitemaps: list[str] = []
    current: dict[str, Any] | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if current is None or current["rules"]:
                current = {"agents": [], "rules": []}
                groups.append(current)
            current["agents"].append(value.lower())
        elif key in ("allow", "disallow") and current is not None:
            current["rules"].append((key, value))
        elif key == "sitemap" and value:
            sitemaps.append(value)
    return groups, sitemaps


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    return re.compile("^" + re.escape(pattern).replace(r"\*", ".*") + ("$" if anchored else ""))


def path_status(rules: list[tuple[str, str]], path: str = "/") -> tuple[str, str | None]:
    best: tuple[str, str, int] | None = None
    for kind, pattern in rules:
        if not pattern:
            continue
        if _pattern_regex(pattern).match(path):
            length = len(pattern)
            if best is None or length > best[2] or (length == best[2] and kind == "allow"):
                best = (kind, pattern, length)
    if best is None:
        return "allowed", None
    return ("blocked" if best[0] == "disallow" else "allowed"), best[1]


def crawler_status(groups: list[dict[str, Any]], bot: str) -> dict[str, Any]:
    specific: list[tuple[str, str]] = []
    wildcard: list[tuple[str, str]] = []
    for group in groups:
        if bot.lower() in group["agents"]:
            specific.extend(group["rules"])
        elif "*" in group["agents"]:
            wildcard.extend(group["rules"])

    rules = specific if specific else wildcard
    root = path_status(rules, "/")
    sample = path_status(rules, "/blog/")
    if root[0] == "blocked":
        state = "blocked"
    elif sample[0] == "blocked":
        state = "partially-blocked"
    elif specific:
        state = "allowed"
    elif wildcard:
        state = "allowed-by-wildcard"
    else:
        state = "not-specified"

    return {
        "status": state,
        "blockedAtRoot": root[0] == "blocked",
        "blockedPathsSample": sample[1] if sample[0] == "blocked" else None,
        "matchedRootRule": root[1],
        "namedInRobotsTxt": bool(specific),
        "rules": [f"{kind}: {pat}" for kind, pat in rules][:15],
    }


# --------------------------------------------------------------------------- #
# llms.txt
# --------------------------------------------------------------------------- #


def analyze_llms_txt(fetch: FetchResult, name: str) -> dict[str, Any]:
    if fetch.status == 404:
        return {"name": name, "exists": False, "status": 404, "verdict": "missing", "sizeBytes": 0}
    if not fetch.ok:
        return {
            "name": name,
            "exists": False,
            "status": fetch.status,
            "verdict": "unreachable" if fetch.error else "missing",
            "error": fetch.error,
            "sizeBytes": fetch.bytes,
        }

    body = fetch.text or ""
    looks_html = fetch.is_html or body.lstrip()[:15].lower().startswith(("<!doctype", "<html"))
    if looks_html:
        # Soft 404: many hosts answer 200 with the site's HTML for unknown paths.
        return {
            "name": name,
            "exists": False,
            "status": fetch.status,
            "verdict": "soft-404 (HTML served for a text file)",
            "sizeBytes": fetch.bytes,
        }

    lines = [line for line in body.splitlines() if line.strip()]
    heading = next((line.strip() for line in lines if line.strip().startswith("# ")), "")
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", body)
    sections = [line.strip() for line in lines if line.strip().startswith("## ")]
    has_summary = any(
        line.strip().lower().startswith(("> ", "summary:", "- summary")) for line in lines[:12]
    )

    issues: list[str] = []
    if not heading:
        issues.append("no H1 title line (the file should start with '# <Site name>')")
    if not links:
        issues.append("no markdown links to key pages")
    if len(lines) < 5:
        issues.append("very short (under 5 non-empty lines)")
    if len(body) > 100_000:
        issues.append("larger than 100 KB, which is more than answer engines typically read")

    return {
        "name": name,
        "exists": True,
        "status": fetch.status,
        "sizeBytes": fetch.bytes,
        "contentType": fetch.content_type,
        "lines": len(lines),
        "title": truncate(heading, 160),
        "linkCount": len(links),
        "sectionCount": len(sections),
        "hasSummaryBlock": has_summary,
        "sampleLinks": links[:5],
        "verdict": "valid" if not issues else "present with issues",
        "issues": issues,
    }


# --------------------------------------------------------------------------- #
# JSON-LD
# --------------------------------------------------------------------------- #


def json_ld_blocks(soup: BeautifulSoup) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for script in soup.find_all("script"):
        if "ld+json" not in (script.get("type") or "").lower():
            continue
        raw = (script.string or script.get_text() or "").strip()
        entry: dict[str, Any] = {"length": len(raw), "parsed": False, "error": None, "data": None}
        if raw:
            cleaned = re.sub(r"^\s*<!--|-->\s*$", "", raw).strip()
            cleaned = cleaned.replace("\n", " ").replace("\r", " ")
            try:
                entry["data"] = json.loads(cleaned)
                entry["parsed"] = True
            except json.JSONDecodeError as exc:
                entry["error"] = f"invalid JSON at char {exc.pos}: {exc.msg}"
        else:
            entry["error"] = "empty block"
        blocks.append(entry)
    return blocks


def iter_nodes(data: Any):
    if isinstance(data, list):
        for item in data:
            yield from iter_nodes(item)
    elif isinstance(data, dict):
        yield data
        for key in ("@graph", "mainEntity", "hasPart", "isPartOf", "itemListElement", "item"):
            if key in data:
                yield from iter_nodes(data[key])


def type_list(node: dict[str, Any]) -> list[str]:
    raw = node.get("@type")
    if isinstance(raw, list):
        return [str(x) for x in raw]
    return [str(raw)] if raw else []


def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, (str, list, dict)) and len(value) == 0:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def analyze_json_ld(soup: BeautifulSoup) -> dict[str, Any]:
    blocks = json_ld_blocks(soup)
    nodes: list[dict[str, Any]] = []
    errors: list[str] = []
    for block in blocks:
        if block["parsed"]:
            nodes.extend(iter_nodes(block["data"]))
        elif block["error"]:
            errors.append(block["error"])

    types: dict[str, int] = {}
    for node in nodes:
        for node_type in type_list(node):
            types[node_type] = types.get(node_type, 0) + 1

    missing: list[dict[str, str]] = []
    for node in nodes:
        for node_type in type_list(node):
            for prop in REQUIRED_FIELDS.get(node_type, []):
                if is_empty(node.get(prop)):
                    missing.append({"type": node_type, "field": prop})

    product_issues: list[str] = []
    for node in nodes:
        if "Product" not in type_list(node):
            continue
        offers = node.get("offers")
        offer_nodes = list(iter_nodes(offers)) if offers else []
        has_price = any(not is_empty(o.get("price")) for o in offer_nodes)
        has_currency = any(not is_empty(o.get("priceCurrency")) for o in offer_nodes)
        if offers and not has_price:
            product_issues.append("offer without price")
        if offers and not has_currency:
            product_issues.append("offer without priceCurrency")
        if not node.get("aggregateRating"):
            product_issues.append("no aggregateRating (no star ratings in results)")

    deduped_missing: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in missing:
        key = (entry["type"], entry["field"])
        if key not in seen:
            seen.add(key)
            deduped_missing.append(entry)

    return {
        "blocks": len(blocks),
        "parsedBlocks": sum(1 for b in blocks if b["parsed"]),
        "parseErrors": errors[:5],
        "nodes": len(nodes),
        "types": dict(sorted(types.items(), key=lambda kv: -kv[1])),
        "missingFields": deduped_missing[:15],
        "missingFieldCount": len(missing),
        "productIssues": sorted(set(product_issues))[:8],
        "hasAnyMarkup": bool(nodes),
        "coreTypesFound": [t for t in CORE_TYPES if t in types],
    }


# --------------------------------------------------------------------------- #
# Page analysis
# --------------------------------------------------------------------------- #


def meta_content(soup: BeautifulSoup, *, name: str | None = None, prop: str | None = None) -> str:
    if name:
        tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(name)}$", re.I)})
    else:
        tag = soup.find("meta", attrs={"property": re.compile(f"^{re.escape(prop or '')}$", re.I)})
    return (tag.get("content") or "").strip() if tag else ""


def link_href(soup: BeautifulSoup, rel: str) -> str:
    for tag in soup.find_all("link"):
        rels = tag.get("rel") or []
        if isinstance(rels, str):
            rels = [rels]
        if any(r.lower() == rel for r in rels) and tag.get("href"):
            return tag["href"].strip()
    return ""


def expected_schema_type(page_url: str, is_home: bool) -> str:
    path = urlparse(page_url).path.lower()
    if is_home or path in ("", "/"):
        return "Organization"
    if re.search(r"/products?/", path):
        return "Product"
    if re.search(r"/(blog|news|insights|articles?)/", path) or re.search(r"/\d{4}/\d{2}/", path):
        return "Article"
    if re.search(r"/(faq|questions|help)", path):
        return "FAQPage"
    if re.search(r"/(pricing|plans)/", path):
        return "SoftwareApplication"
    if re.search(r"/(about|company)/", path):
        return "Organization"
    return "WebPage"


def analyze_page(html: str, page_url: str, is_home: bool) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml")
    title = text_of(soup.title)
    description = meta_content(soup, name="description")
    robots_meta = meta_content(soup, name="robots")
    canonical = link_href(soup, "canonical")
    canonical_abs = urljoin(page_url, canonical) if canonical else ""

    h1_nodes = soup.find_all("h1")
    body_text = text_of(soup.body) if soup.body else ""
    words = len(body_text.split()) if body_text else 0

    og = {
        "title": meta_content(soup, prop="og:title"),
        "description": meta_content(soup, prop="og:description"),
        "image": meta_content(soup, prop="og:image"),
        "type": meta_content(soup, prop="og:type"),
        "url": meta_content(soup, prop="og:url"),
    }
    twitter_card = meta_content(soup, name="twitter:card")

    json_ld = analyze_json_ld(soup)
    expected = expected_schema_type(page_url, is_home)
    expected_options = {
        "Organization": ("Organization", "LocalBusiness", "WebSite"),
        "Article": ("Article", "NewsArticle", "BlogPosting"),
        "WebPage": ("WebPage", "AboutPage", "ContactPage", "CollectionPage", "SoftwareApplication"),
        "Product": ("Product",),
        "FAQPage": ("FAQPage",),
        "SoftwareApplication": ("SoftwareApplication", "WebApplication"),
    }.get(expected, (expected,))
    has_expected = any(t in json_ld["types"] for t in expected_options)
    if is_home and not has_expected and json_ld["types"]:
        # Site-level markup of another type (SoftwareApplication, Product) still describes the entity.
        has_expected = True

    internal_links: list[tuple[int, str]] = []
    host = urlparse(page_url).netloc.lower()
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(page_url, href).split("#", 1)[0]
        parsed = urlparse(absolute)
        if parsed.netloc.lower() != host or parsed.scheme not in ("http", "https"):
            continue
        if any(parsed.path.lower().endswith(ext) for ext in SKIP_EXTENSIONS):
            continue
        score = 0 if any(word in parsed.path.lower() for word in PRIORITY_LINK_WORDS) else 1
        internal_links.append((score, absolute))

    unique_links: list[str] = []
    seen_links: set[str] = set()
    for _, link in sorted(internal_links, key=lambda item: item[0]):
        key = link.rstrip("/")
        if key in seen_links or key == page_url.rstrip("/"):
            continue
        seen_links.add(key)
        unique_links.append(link)

    page = {
        "url": page_url,
        "status": 200,
        "title": truncate(title, 200),
        "titleLength": len(title),
        "metaDescriptionLength": len(description),
        "metaDescription": truncate(description, 300),
        "canonical": truncate(canonical_abs, 300),
        "canonicalMatchesPage": bool(canonical_abs) and canonical_abs.rstrip("/") == page_url.rstrip("/"),
        "metaRobots": robots_meta,
        "noindex": "noindex" in robots_meta.lower(),
        "h1Count": len(h1_nodes),
        "h1": truncate(text_of(h1_nodes[0]) if h1_nodes else "", 200),
        "wordCount": words,
        "openGraph": og,
        "twitterCard": twitter_card,
        "jsonLd": json_ld,
        "expectedSchemaType": expected,
        "hasExpectedSchema": has_expected,
        "isHome": is_home,
        "internalLinks": unique_links,
    }
    return page


def page_findings(page: dict[str, Any]) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    ld = page["jsonLd"]

    if page["noindex"]:
        findings.append({"severity": "critical", "area": "indexing", "issue": "Page sends meta robots noindex"})
    if not page["title"]:
        findings.append({"severity": "high", "area": "meta", "issue": "Missing <title>"})
    elif page["titleLength"] > 60:
        findings.append({"severity": "low", "area": "meta", "issue": f"Title is {page['titleLength']} chars (limit ~60)"})
    if not page["metaDescriptionLength"]:
        findings.append({"severity": "medium", "area": "meta", "issue": "Missing meta description"})
    elif page["metaDescriptionLength"] > 160:
        findings.append({"severity": "low", "area": "meta", "issue": f"Meta description is {page['metaDescriptionLength']} chars"})
    if page["h1Count"] != 1:
        findings.append({"severity": "medium", "area": "content", "issue": f"{page['h1Count']} <h1> tags (expected 1)"})
    if not page["canonical"]:
        findings.append({"severity": "low", "area": "technical", "issue": "No canonical URL"})
    elif not page["canonicalMatchesPage"]:
        findings.append({"severity": "low", "area": "technical", "issue": "Canonical points to another URL"})

    if not ld["blocks"]:
        findings.append({"severity": "high", "area": "structured-data", "issue": "No JSON-LD at all on this page"})
    else:
        if ld["parseErrors"]:
            findings.append({"severity": "high", "area": "structured-data",
                             "issue": f"Invalid JSON-LD: {ld['parseErrors'][0]}"})
        for entry in ld["missingFields"][:4]:
            findings.append({"severity": "medium", "area": "structured-data",
                             "issue": f"{entry['type']} is missing '{entry['field']}'"})
        for issue in ld["productIssues"][:2]:
            findings.append({"severity": "medium", "area": "structured-data", "issue": f"Product: {issue}"})
        if not page["hasExpectedSchema"]:
            findings.append({"severity": "medium", "area": "structured-data",
                             "issue": f"No {page['expectedSchemaType']} schema for this page type"})
        if page["isHome"] and not any(
            t in page["jsonLd"]["types"] for t in ("Organization", "LocalBusiness", "WebSite")
        ):
            findings.append({"severity": "low", "area": "structured-data",
                             "issue": "No Organization/WebSite schema on the homepage"})

    og = page["openGraph"]
    missing_og = [k for k in ("title", "description", "image") if not og.get(k)]
    if missing_og:
        findings.append({"severity": "low", "area": "social",
                         "issue": f"OpenGraph missing: {', '.join(missing_og)}"})
    if page["wordCount"] and page["wordCount"] < 200 and page["expectedSchemaType"] in ("Article", "WebPage"):
        findings.append({"severity": "low", "area": "content",
                         "issue": f"Thin content ({page['wordCount']} words)"})
    return findings


# --------------------------------------------------------------------------- #
# Domain audit
# --------------------------------------------------------------------------- #


class SiteAuditor:
    def __init__(self, fetcher: Fetcher, cfg: dict[str, Any]) -> None:
        self.fetcher = fetcher
        self.cfg = cfg

    async def audit(self, raw_url: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        url = normalize_url(raw_url)
        domain = registrable_domain(urlparse(url).netloc)
        domain_record: dict[str, Any] = {
            "recordType": "domain",
            "url": url,
            "inputUrl": raw_url,
            "domain": domain,
            "auditedAt": now_iso(),
            "actorVersion": ACTOR_VERSION,
            "status": "ok",
            "errors": [],
        }
        page_records: list[dict[str, Any]] = []

        if not url:
            domain_record["status"] = "error"
            domain_record["errors"].append("empty or invalid URL")
            return domain_record, page_records

        checks = {
            "robots": bool(self.cfg.get("checkRobotsTxt", True)),
            "llms": bool(self.cfg.get("checkLlmsTxt", True)),
        }
        max_pages = max(1, min(int(self.cfg.get("maxPagesPerDomain", 1) or 1), 5))

        home = await self.fetcher.get(url)
        domain_record["homepageStatus"] = home.status
        domain_record["finalUrl"] = home.final_url or url
        domain_record["https"] = urlparse(domain_record["finalUrl"]).scheme == "https"
        domain_record["responseTimeMs"] = home.elapsed_ms

        if not home.ok or not home.is_html:
            domain_record["status"] = "error"
            domain_record["errors"].append(home.error or f"non-HTML response ({home.content_type or 'unknown'})")
            domain_record.update(self._empty_sections(checks))
            # robots.txt and llms.txt are often still readable behind a bot wall; report them.
            domain_record["robotsTxt"] = await self._robots(url, checks["robots"])
            domain_record["llmsTxt"] = await self._llms(url, checks["llms"])
            domain_record["aiReadinessScore"] = None
            domain_record["grade"] = "n/a"
            domain_record["scoreBreakdown"] = {}
            domain_record["scoreNote"] = (
                "The page could not be fetched, so no readiness score was produced. "
                "robots.txt, AI crawler access and llms.txt are still reported."
            )
            domain_record["priorityFixes"] = self._domain_fixes(domain_record)
            return domain_record, page_records

        pages = [self._page_from(fetch=home, url=domain_record["finalUrl"], is_home=True)]

        # Additional pages: follow internally linked pages (homepage first).
        if max_pages > 1:
            candidates = pages[0]["internalLinks"]
            for candidate in candidates:
                if len(pages) >= max_pages:
                    break
                fetch = await self.fetcher.get(candidate)
                if not fetch.ok or not fetch.is_html:
                    continue
                pages.append(self._page_from(fetch=fetch, url=fetch.final_url or candidate, is_home=False))

        domain_record["pagesAudited"] = len(pages)
        domain_record["pageUrls"] = [page["url"] for page in pages]

        domain_record["robotsTxt"] = await self._robots(url, checks["robots"])
        domain_record["llmsTxt"] = await self._llms(url, checks["llms"])

        domain_record["pageSummary"] = self._page_summary(pages)
        domain_record.update(self._score(domain_record, checks))
        domain_record["priorityFixes"] = self._domain_fixes(domain_record)

        for page in pages:
            page_findings_list = page_findings(page)
            page_record = {
                "recordType": "page",
                "domain": domain,
                "url": page["url"],
                "status": page["status"],
                "auditedAt": domain_record["auditedAt"],
                "title": page["title"],
                "titleLength": page["titleLength"],
                "metaDescription": page["metaDescription"],
                "metaDescriptionLength": page["metaDescriptionLength"],
                "canonical": page["canonical"],
                "canonicalMatchesPage": page["canonicalMatchesPage"],
                "noindex": page["noindex"],
                "h1": page["h1"],
                "h1Count": page["h1Count"],
                "wordCount": page["wordCount"],
                "openGraph": page["openGraph"],
                "twitterCard": page["twitterCard"],
                "expectedSchemaType": page["expectedSchemaType"],
                "hasExpectedSchema": page["hasExpectedSchema"],
                "jsonLd": page["jsonLd"],
                "pageScore": self._page_score(page),
                "findings": page_findings_list,
            }
            page_records.append(page_record)

        if domain_record["errors"]:
            domain_record["status"] = "partial"
        return domain_record, page_records

    @staticmethod
    def _page_from(fetch: FetchResult, url: str, is_home: bool) -> dict[str, Any]:
        page = analyze_page(fetch.text, url, is_home)
        page["status"] = fetch.status
        return page

    @staticmethod
    def _page_score(page: dict[str, Any]) -> int:
        points = 0.0
        points += 25 if page["jsonLd"]["hasAnyMarkup"] else 0
        if page["jsonLd"]["blocks"] and not page["jsonLd"]["parseErrors"]:
            points += 10
        if page["hasExpectedSchema"]:
            points += 20
        points += 10 if (page["jsonLd"]["hasAnyMarkup"] and not page["jsonLd"]["missingFields"]) else 0
        points += 10 if (page["title"] and page["titleLength"] <= 60) else 0
        points += 10 if page["metaDescriptionLength"] else 0
        points += 5 if page["h1Count"] == 1 else 0
        points += 5 if page["canonicalMatchesPage"] else 0
        points += 5 if not page["noindex"] else 0
        return int(round(max(0.0, min(100.0, points))))

    # -- robots ------------------------------------------------------------- #

    async def _robots(self, url: str, enabled: bool) -> dict[str, Any]:
        roots = [origin_of(url)]
        directory = site_root(url)
        if directory.rstrip("/") != roots[0].rstrip("/"):
            roots.append(directory.rstrip("/"))

        result: dict[str, Any] = {
            "enabled": enabled,
            "found": False,
            "checkedUrls": [f"{root}/robots.txt" for root in roots],
            "robotsUrl": None,
            "status": None,
            "sitemapDeclared": [],
            "bots": {},
            "blockedCount": 0,
            "blocked": [],
            "partiallyBlocked": [],
        }
        if not enabled:
            return result

        body = ""
        for root in roots:
            fetch = await self.fetcher.get(f"{root}/robots.txt", max_bytes=500_000)
            is_text = fetch.ok and "text" in fetch.content_type.lower()
            if is_text and not fetch.text.lstrip().lower().startswith("<!doctype"):
                result.update({"found": True, "robotsUrl": f"{root}/robots.txt", "status": fetch.status})
                body = fetch.text
                break
            result["status"] = result["status"] or fetch.status

        if not result["found"]:
            for bot in AI_CRAWLERS:
                result["bots"][bot] = {
                    "status": "not-specified",
                    "blockedAtRoot": False,
                    "namedInRobotsTxt": False,
                    "rules": [],
                }
            return result

        groups, sitemaps = parse_robots(body)
        result["sitemapDeclared"] = sitemaps[:5]
        for bot in AI_CRAWLERS:
            info = crawler_status(groups, bot)
            result["bots"][bot] = info
            if info["status"] == "blocked":
                result["blockedCount"] += 1
                result["blocked"].append(bot)
            elif info["status"] == "partially-blocked":
                result["blockedCount"] += 1
                result["partiallyBlocked"].append(bot)
        return result

    # -- llms.txt ----------------------------------------------------------- #

    async def _llms(self, url: str, enabled: bool) -> dict[str, Any]:
        result: dict[str, Any] = {"enabled": enabled, "files": {}, "verdict": "not checked", "checkedUrls": []}
        if not enabled:
            return result

        roots = [origin_of(url)]
        directory = site_root(url)
        if directory.rstrip("/") != roots[0].rstrip("/"):
            roots.append(directory.rstrip("/"))

        for name in ("llms.txt", "llms-full.txt"):
            best: dict[str, Any] | None = None
            for root in roots:
                target = f"{root.rstrip('/')}/{name}"
                result["checkedUrls"].append(target)
                fetch = await self.fetcher.get(target, max_bytes=600_000)
                analysis = analyze_llms_txt(fetch, name)
                analysis["url"] = target
                if best is None or (analysis.get("exists") and not best.get("exists")):
                    best = analysis
                if analysis.get("exists"):
                    break
            result["files"][name] = best or {"name": name, "exists": False, "verdict": "missing"}

        primary = result["files"].get("llms.txt", {})
        full = result["files"].get("llms-full.txt", {})
        if primary.get("exists") and primary.get("verdict") == "valid":
            result["verdict"] = "valid" if full.get("exists") else "valid (no llms-full.txt)"
        elif primary.get("exists"):
            result["verdict"] = "present with issues"
        else:
            result["verdict"] = "missing"
        return result

    # -- aggregation -------------------------------------------------------- #

    @staticmethod
    def _page_summary(pages: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(pages)
        types: dict[str, int] = {}
        for page in pages:
            for node_type in page["jsonLd"]["types"]:
                types[node_type] = types.get(node_type, 0) + 1
        return {
            "pagesAudited": total,
            "pagesWithJsonLd": sum(1 for p in pages if p["jsonLd"]["hasAnyMarkup"]),
            "pagesWithParseErrors": sum(1 for p in pages if p["jsonLd"]["parseErrors"]),
            "pagesWithExpectedSchema": sum(1 for p in pages if p["hasExpectedSchema"]),
            "pagesWithTitle": sum(1 for p in pages if p["title"]),
            "pagesWithMissingFields": sum(1 for p in pages if p["jsonLd"]["missingFields"]),
            "pagesNoindex": sum(1 for p in pages if p["noindex"]),
            "pagesMissingCanonical": sum(1 for p in pages if not p["canonical"]),
            "pagesWithOpenGraph": sum(1 for p in pages if p["openGraph"].get("image")),
            "typesSeen": dict(sorted(types.items(), key=lambda kv: -kv[1])),
            "avgWordCount": round(sum(p["wordCount"] for p in pages) / total, 0) if total else 0,
        }

    def _empty_sections(self, checks: dict[str, bool]) -> dict[str, Any]:
        return {
            "robotsTxt": {"enabled": checks["robots"], "found": False, "bots": {}, "blockedCount": 0, "blocked": []},
            "llmsTxt": {"enabled": checks["llms"], "files": {}, "verdict": "not checked"},
            "pageSummary": {"pagesAudited": 0},
            "pagesAudited": 0,
            "pageUrls": [],
        }

    def _score(self, record: dict[str, Any], checks: dict[str, bool]) -> dict[str, Any]:
        components: dict[str, dict[str, Any]] = {}

        # 1) AI crawler access (weight 25)
        robots = record.get("robotsTxt") or {}
        if not checks["robots"]:
            components["aiCrawlerAccess"] = {"ratio": None, "weight": 0, "note": "Check disabled by input."}
        else:
            bots = robots.get("bots") or {}
            credit = 0.0
            for bot in AI_CRAWLERS:
                info = bots.get(bot) or {}
                if info.get("status") in ("blocked",):
                    credit += 0.0
                elif info.get("status") == "partially-blocked":
                    credit += 0.5
                else:
                    credit += 1.0
            ratio = credit / len(AI_CRAWLERS)
            components["aiCrawlerAccess"] = {
                "ratio": round(ratio, 3),
                "weight": 25,
                "blocked": robots.get("blocked", []),
                "partiallyBlocked": robots.get("partiallyBlocked", []),
                "note": "Share of the 8 AI crawlers with full access.",
            }

        # 2) llms.txt (weight 15)
        llms = record.get("llmsTxt") or {}
        if not checks["llms"]:
            components["llmsTxt"] = {"ratio": None, "weight": 0, "note": "Check disabled by input."}
        else:
            primary = (llms.get("files") or {}).get("llms.txt", {})
            full = (llms.get("files") or {}).get("llms-full.txt", {})
            ratio = 0.0
            if primary.get("exists"):
                ratio += 0.6
                if primary.get("verdict") == "valid":
                    ratio += 0.25
                if full.get("exists"):
                    ratio += 0.15
            components["llmsTxt"] = {
                "ratio": round(ratio, 3),
                "weight": 15,
                "verdict": llms.get("verdict"),
                "note": "llms.txt present 60%, structurally valid 25%, llms-full.txt 15%.",
            }

        # 3) Structured data (weight 35)
        summary = record.get("pageSummary") or {}
        audited = summary.get("pagesAudited") or 0
        if audited:
            coverage = (summary.get("pagesWithJsonLd", 0) / audited) * 0.35
            expected = (summary.get("pagesWithExpectedSchema", 0) / audited) * 0.25
            clean = ((audited - summary.get("pagesWithParseErrors", 0)) / audited) * 0.15
            completeness = ((audited - summary.get("pagesWithMissingFields", 0)) / audited) * 0.25
            ratio = coverage + expected + clean + completeness
        else:
            ratio = 0.0
        components["structuredData"] = {
            "ratio": round(min(1.0, ratio), 3),
            "weight": 35,
            "note": "JSON-LD coverage 35%, expected type 25%, no parse errors 15%, no missing fields 25%.",
        }

        # 4) Page signals (weight 25)
        if audited:
            signals = (
                0.25 * (summary.get("pagesWithTitle", 0) / audited)
                + 0.25 * ((audited - summary.get("pagesNoindex", 0)) / audited)
                + 0.25 * ((audited - summary.get("pagesMissingCanonical", 0)) / audited)
                + 0.25 * (summary.get("pagesWithOpenGraph", 0) / audited)
            )
        else:
            signals = 0.0
        components["pageSignals"] = {
            "ratio": round(min(1.0, signals), 3),
            "weight": 25,
            "note": "Title 25%, indexable 25%, canonical 25%, OpenGraph image 25%.",
        }

        active = {k: v for k, v in components.items() if v["weight"] > 0}
        total_weight = sum(v["weight"] for v in active.values()) or 1
        score = sum((v["ratio"] or 0) * v["weight"] for v in active.values()) / total_weight * 100
        score = int(round(max(0.0, min(100.0, score))))
        grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D" if score >= 30 else "F"

        for key, value in components.items():
            value["points"] = None if value["ratio"] is None else round(value["ratio"] * value["weight"] * 100 / total_weight, 1)
            value["maxPoints"] = round(value["weight"] * 100 / total_weight, 1)

        return {
            "aiReadinessScore": score,
            "grade": grade,
            "scoreBreakdown": components,
            "weightsApplied": {k: v["maxPoints"] for k, v in components.items()},
            "scoreMeaning": "How ready the site is to be crawled and cited by AI answer engines. 100 = fully open, "
                            "well marked up and machine readable.",
        }

    def _domain_fixes(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        fixes: list[dict[str, Any]] = []
        robots = record.get("robotsTxt") or {}
        llms = record.get("llmsTxt") or {}
        summary = record.get("pageSummary") or {}

        if record.get("status") == "error":
            error = (record.get("errors") or ["unknown error"])[0]
            fixes.append({
                "severity": "critical",
                "area": "access",
                "issue": f"Page could not be fetched: {error}",
                "why": "No HTML was returned, so JSON-LD, meta and page signals could not be checked at all.",
                "fix": "Confirm the URL in a browser, then re-run; a 403 usually means the site blocks automated clients.",
            })

        for bot in robots.get("blocked") or []:
            fixes.append({
                "severity": "critical",
                "area": "ai-crawler-access",
                "issue": f"{bot} is fully blocked by robots.txt",
                "why": "This crawler powers ChatGPT Search, Copilot or Perplexity answers; blocking it removes the site "
                       "from those answers entirely.",
                "fix": f"Allow {bot} on the content paths (keep /cart, /checkout, /account closed) and republish robots.txt.",
            })
        for bot in robots.get("partiallyBlocked") or []:
            fixes.append({
                "severity": "high",
                "area": "ai-crawler-access",
                "issue": f"{bot} is blocked on content paths",
                "why": "Articles and product pages are exactly what AI answers quote, but they are closed to this crawler.",
                "fix": f"Narrow the {bot} Disallow rules to the paths that really must stay private.",
            })
        if robots.get("enabled") and not robots.get("found") and robots.get("status") == 404:
            fixes.append({
                "severity": "low",
                "area": "ai-crawler-access",
                "issue": "No robots.txt found",
                "why": "Nothing is blocked, but there is no explicit permission or sitemap hint for AI agents.",
                "fix": "Add a robots.txt with a Sitemap line and an explicit Allow for the 8 major AI crawlers.",
            })

        files = llms.get("files") or {}
        primary = files.get("llms.txt") or {}
        if llms.get("enabled"):
            if not primary.get("exists") and primary.get("status") == 404:
                fixes.append({
                    "severity": "medium",
                    "area": "llms-txt",
                    "issue": "No /llms.txt",
                    "why": "llms.txt is the emerging convention that tells AI assistants what the site is and which pages "
                           "matter; without it, assistants guess from raw HTML.",
                    "fix": "Publish /llms.txt: an H1 with the site name, a one-paragraph summary, and markdown links to "
                           "the key pages grouped under ## sections.",
                })
            else:
                for issue in primary.get("issues") or []:
                    fixes.append({
                        "severity": "low",
                        "area": "llms-txt",
                        "issue": f"llms.txt: {issue}",
                        "why": "Malformed llms.txt files are skipped by most readers.",
                        "fix": "Start with '# <Site name>', add a short summary block, then one markdown link per key page.",
                    })
            if primary.get("exists") and not (files.get("llms-full.txt") or {}).get("exists"):
                fixes.append({
                    "severity": "low",
                    "area": "llms-txt",
                    "issue": "No llms-full.txt",
                    "why": "The full variant lets assistants read the whole site context in one request.",
                    "fix": "Add /llms-full.txt with the full text of the important pages, linked from llms.txt.",
                })

        audited = summary.get("pagesAudited") or 0
        if audited and summary.get("pagesWithJsonLd", 0) < audited:
            fixes.append({
                "severity": "high",
                "area": "structured-data",
                "issue": f"{audited - summary.get('pagesWithJsonLd', 0)} of {audited} audited pages have no JSON-LD",
                "why": "JSON-LD is how search and AI systems read entities, prices, authors and FAQs without guessing.",
                "fix": "Add a schema template per page type: Organization + WebSite on the homepage, Article on posts, "
                       "Product on product pages, FAQPage where questions are answered.",
            })
        if audited and summary.get("pagesWithExpectedSchema", 0) < audited:
            fixes.append({
                "severity": "medium",
                "area": "structured-data",
                "issue": "At least one page lacks the schema type its content calls for",
                "why": "A page without its matching type is described generically and loses rich-result and citation chances.",
                "fix": "Match each template to its type and validate with the Rich Results Test.",
            })
        if summary.get("pagesWithParseErrors"):
            fixes.append({
                "severity": "high",
                "area": "structured-data",
                "issue": f"{summary['pagesWithParseErrors']} audited page(s) have invalid JSON-LD",
                "why": "Invalid JSON is discarded as a whole, so the page looks unstructured to crawlers.",
                "fix": "Fix commas/quotes in the JSON-LD template and re-test the page.",
            })
        if summary.get("pagesNoindex"):
            fixes.append({
                "severity": "critical",
                "area": "indexing",
                "issue": f"{summary['pagesNoindex']} audited page(s) are noindex",
                "why": "A noindex page cannot be cited by search or AI at all.",
                "fix": "Remove noindex unless the page is intentionally private.",
            })
        if summary.get("pagesMissingCanonical"):
            fixes.append({
                "severity": "low",
                "area": "technical",
                "issue": f"{summary['pagesMissingCanonical']} audited page(s) have no canonical URL",
                "why": "Canonicals consolidate duplicate URLs so the cited page is the right one.",
                "fix": "Emit a self-referencing canonical on every page.",
            })

        order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        fixes.sort(key=lambda f: order.get(f["severity"], 9))
        for index, fix in enumerate(fixes, start=1):
            fix["priority"] = index
        return fixes


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #


async def load_input() -> dict[str, Any]:
    data = await Actor.get_input()
    if data:
        return data
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        with open(sys.argv[1], "r", encoding="utf-8") as handle:
            return json.load(handle)
    env_input = os.environ.get("INPUT_JSON")
    if env_input:
        return json.loads(env_input)
    return {}


async def charge(event: str, *, idempotency_key: str | None = None) -> bool:
    try:
        result = await Actor.charge(event_name=event, idempotency_key=idempotency_key)
        if getattr(result, "event_charge_limit_reached", False):
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - billing must never break an audit
        Actor.log.warning(f"Charge for '{event}' skipped: {exc}")
        return True


async def main() -> None:
    async with Actor:
        payload = await load_input()
        raw_urls = payload.get("urls") or []
        if isinstance(raw_urls, str):
            raw_urls = [line.strip() for line in raw_urls.splitlines()]
        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
        urls = list(dict.fromkeys(urls))

        if not urls:
            await Actor.fail(status_message="No urls provided.")
            return

        cfg = {
            "checkLlmsTxt": bool(payload.get("checkLlmsTxt", True)),
            "checkRobotsTxt": bool(payload.get("checkRobotsTxt", True)),
            "maxPagesPerDomain": int(payload.get("maxPagesPerDomain", 1) or 1),
        }
        Actor.log.info(f"Auditing {len(urls)} site(s): robots={cfg['checkRobotsTxt']}, "
                       f"llms.txt={cfg['checkLlmsTxt']}, pages/domain={cfg['maxPagesPerDomain']}")

        semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOMAINS)
        audited = 0
        stopped_early = False

        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            headers={"User-Agent": BOT_USER_AGENT},
        ) as client:
            fetcher = Fetcher(client)
            auditor = SiteAuditor(fetcher, cfg)

            async def run_one(url: str) -> None:
                nonlocal audited, stopped_early
                async with semaphore:
                    if stopped_early:
                        return
                    try:
                        domain_record, page_records = await auditor.audit(url)
                    except Exception as exc:  # noqa: BLE001
                        Actor.log.exception(f"Audit failed for {url}")
                        domain_record = {
                            "recordType": "domain",
                            "url": normalize_url(url),
                            "inputUrl": url,
                            "auditedAt": now_iso(),
                            "status": "error",
                            "errors": [f"{type(exc).__name__}: {truncate(exc, 200)}"],
                        }
                        page_records = []
                    await Actor.push_data(domain_record)
                    if page_records:
                        await Actor.push_data(page_records)
                    audited += 1
                    Actor.log.info(
                        f"[{audited}/{len(urls)}] {domain_record.get('url')} -> "
                        f"{domain_record.get('aiReadinessScore', 'n/a')} ({len(page_records)} page record(s))"
                    )
                    keep_going = True
                    if domain_record.get("status") != "error":
                        keep_going = await charge(EVENT_SITE_AUDITED,
                                                  idempotency_key=f"site:{domain_record.get('url')}")
                    else:
                        # Blocked / failed / unreachable site: reported, never charged.
                        Actor.log.info(
                            f"No charge for {domain_record.get('url')} "
                            f"(status: {domain_record.get('status')})"
                        )
                    if not keep_going:
                        stopped_early = True
                        Actor.log.warning("Per-run spending limit reached; stopping early.")

            await asyncio.gather(*(run_one(url) for url in urls))

        await Actor.set_value(
            "SUMMARY",
            {
                "audited": audited,
                "requested": len(urls),
                "stoppedEarly": stopped_early,
                "generatedAt": now_iso(),
                "actorVersion": ACTOR_VERSION,
            },
        )
        message = f"Audited {audited}/{len(urls)} site(s)."
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
