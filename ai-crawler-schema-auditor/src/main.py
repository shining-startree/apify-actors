#!/usr/bin/env python3
"""AI Crawler, llms.txt & JSON-LD Auditor — Apify Actor.

Checks whether any website can be read and cited by AI answer engines:
robots.txt rules for 15 AI crawlers (9 answer bots scored, 6 training bots reported),
a bot-firewall probe as OAI-SearchBot / PerplexityBot / ClaudeBot, /llms.txt and
/llms-full.txt structure with soft-404 detection, per-page JSON-LD completeness,
Shopify feed-vs-markup price/stock truth, sitemap dead-link sample,
OpenGraph/canonical signals, and a 0-100 readiness score.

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

from . import egress, report

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

ACTOR_VERSION = "1.1.0"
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
MAX_FEED_COMPARISONS = 3

# role="answer": the bot fetches a page to answer a question now - blocking it costs
# citations and is scored. role="training": corpus building - blocking it is a
# legitimate publisher choice, reported but never scored as an error.
AI_CRAWLERS: dict[str, dict[str, str]] = {
    "OAI-SearchBot": {"vendor": "OpenAI", "role": "answer"},
    "ChatGPT-User": {"vendor": "OpenAI", "role": "answer"},
    "ClaudeBot": {"vendor": "Anthropic", "role": "answer"},
    "Claude-SearchBot": {"vendor": "Anthropic", "role": "answer"},
    "Claude-User": {"vendor": "Anthropic", "role": "answer"},
    "PerplexityBot": {"vendor": "Perplexity", "role": "answer"},
    "Perplexity-User": {"vendor": "Perplexity", "role": "answer"},
    "Bingbot": {"vendor": "Microsoft", "role": "answer"},
    "DuckDuckBot": {"vendor": "DuckDuckGo", "role": "answer"},
    "GPTBot": {"vendor": "OpenAI", "role": "training"},
    "Google-Extended": {"vendor": "Google", "role": "training"},
    "Applebot-Extended": {"vendor": "Apple", "role": "training"},
    "CCBot": {"vendor": "Common Crawl", "role": "training"},
    "Meta-ExternalAgent": {"vendor": "Meta", "role": "training"},
    "Amazonbot": {"vendor": "Amazon", "role": "training"},
}
ANSWER_CRAWLERS: tuple[str, ...] = tuple(b for b, m in AI_CRAWLERS.items() if m["role"] == "answer")
TRAINING_CRAWLERS: tuple[str, ...] = tuple(b for b, m in AI_CRAWLERS.items() if m["role"] == "training")
FIREWALL_PROBE_BOTS = ("OAI-SearchBot", "PerplexityBot", "ClaudeBot")
BOT_PROBE_USER_AGENT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; {bot}/1.0"
# Paths sampled per crawler when reading robots.txt.
CONTENT_PATH_SAMPLES = ("/", "/blog/", "/products/")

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


def json_num(value: Any) -> float | None:
    """Parse a feed or markup price ("45", "45.00", "$45.00") to a float."""
    try:
        return float(str(value).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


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
        self.egress: egress.EgressConfig | None = None

    def attach_egress(self, gate: "egress.EgressConfig | None") -> None:
        """The unblocker is used by get() only; get_as() is the firewall probe and
        must keep reporting a refusal instead of retrying it away."""
        self.egress = gate

    async def get_as(self, url: str, user_agent: str, *, max_bytes: int = MAX_HTML_BYTES) -> FetchResult:
        """One request with an exact user agent and no browser fallback (firewall probe)."""
        started = asyncio.get_event_loop().time()
        result = await self._get_with_ua(url, user_agent, max_bytes)
        result.elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        return result

    async def get(self, url: str, *, max_bytes: int = MAX_HTML_BYTES) -> FetchResult:
        started = asyncio.get_event_loop().time()
        result = await self._get_with_ua(url, BOT_USER_AGENT, max_bytes)
        if result.status in (401, 403, 429, 503):
            retry = await self._get_with_ua(url, BROWSER_USER_AGENT, max_bytes)
            if retry.status != result.status and retry.status is not None:
                result = retry
                result.headers["x-auditor-ua-fallback"] = "browser"
        if self.egress is not None and self.egress.enabled and egress.looks_blocked(result.status, result.text):
            alt = await egress.fetch(self.egress, url, max_bytes=min(max_bytes, self.egress.max_bytes))
            if alt is not None and not egress.looks_blocked(alt.get("status"), alt.get("text")):
                result = FetchResult(
                    url=url,
                    status=alt.get("status"),
                    final_url=alt.get("finalUrl") or url,
                    text=alt.get("text") or "",
                    content_type=alt.get("contentType") or "",
                    bytes=alt.get("bytes") or 0,
                    error=None if (alt.get("status") or 0) < 400 else f"HTTP {alt.get('status')}",
                    headers=dict(alt.get("headers") or {}),
                )
                result.headers["x-unblocker"] = "1"
                egress.note_saved(self.egress)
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


def crawler_status(groups: list[dict[str, Any]], bot: str,
                   paths: tuple[str, ...] = CONTENT_PATH_SAMPLES) -> dict[str, Any]:
    specific: list[tuple[str, str]] = []
    wildcard: list[tuple[str, str]] = []
    for group in groups:
        if bot.lower() in group["agents"]:
            specific.extend(group["rules"])
        elif "*" in group["agents"]:
            wildcard.extend(group["rules"])

    rules = specific if specific else wildcard
    decisions = {path: path_status(rules, path) for path in paths}
    blocked_paths = [path for path, (state, _) in decisions.items() if state == "blocked"]
    root_state, root_rule = decisions.get("/", ("allowed", None))
    if root_state == "blocked":
        state = "blocked"
    elif blocked_paths:
        state = "partially-blocked"
    elif specific:
        state = "allowed"
    elif wildcard:
        state = "allowed-by-wildcard"
    else:
        state = "not-specified"

    return {
        "status": state,
        "role": AI_CRAWLERS.get(bot, {}).get("role", "unknown"),
        "vendor": AI_CRAWLERS.get(bot, {}).get("vendor", ""),
        "blockedAtRoot": root_state == "blocked",
        "blockedPaths": blocked_paths,
        "matchedRootRule": root_rule,
        "namedInRobotsTxt": bool(specific),
        "rules": [f"{kind}: {pat}" for kind, pat in rules][:15],
    }


# --------------------------------------------------------------------------- #
# llms.txt
# --------------------------------------------------------------------------- #


def analyze_llms_txt(fetch: FetchResult, name: str) -> dict[str, Any]:
    """Structure and soft-404 check for /llms.txt and /llms-full.txt."""
    info: dict[str, Any] = {
        "name": name,
        "exists": False,
        "status": fetch.status,
        "verdict": "missing",
        "soft404": False,
        "sizeBytes": fetch.bytes,
        "issues": [],
    }
    if fetch.error and fetch.status is None:
        info.update({"verdict": "unreachable", "error": fetch.error})
        return info
    if fetch.status == 404:
        return info
    if not fetch.ok:
        info["verdict"] = "unreachable"
        info["error"] = fetch.error or f"HTTP {fetch.status}"
        return info

    body = fetch.text or ""
    looks_html = fetch.is_html or body.lstrip()[:15].lower().startswith(("<!doctype", "<html"))
    if looks_html:
        # Soft 404: many hosts answer 200 with the site's HTML for unknown paths.
        info.update({
            "verdict": "soft-404",
            "soft404": True,
            "issues": ["server returned an HTML page for a text file (soft 404)"],
        })
        return info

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
    if name == "llms.txt" and not has_summary:
        issues.append("no short summary block under the title")
    if name == "llms.txt" and len(body) > 100_000:
        issues.append("larger than 100 KB, which is more than answer engines typically read")
    if re.search(r"</?(div|span|html|body)\b", body[:2000], re.I):
        issues.append("contains HTML markup instead of plain markdown")

    return {
        "name": name,
        "exists": True,
        "status": fetch.status,
        "soft404": False,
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


def product_offers(product: dict[str, Any]) -> list[dict[str, Any]]:
    """Offers for a Product or ProductGroup node.

    A ProductGroup keeps price and stock on an AggregateOffer or on the variants
    under hasVariant, so both shapes are read before calling a product unpriced.
    """
    offers = product.get("offers")
    nodes = [o for o in iter_nodes(offers) if isinstance(o, dict)] if offers else []
    if isinstance(offers, dict) and not nodes:
        nodes = [offers]
    if not nodes and product.get("hasVariant"):
        variants = product["hasVariant"]
        variants = variants if isinstance(variants, list) else [variants]
        for variant in variants:
            if isinstance(variant, dict):
                nodes.extend(product_offers(variant))
    return nodes


def offer_price(offer: dict[str, Any]) -> Any:
    """AggregateOffer keeps the number in lowPrice instead of price."""
    if offer.get("price") is not None:
        return offer["price"]
    return offer.get("lowPrice")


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
        if not {"Product", "ProductGroup"} & set(type_list(node)):
            continue
        offers = node.get("offers")
        offer_nodes = product_offers(node)
        has_price = any(not is_empty(offer_price(o)) for o in offer_nodes)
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


def product_schema_values(soup: BeautifulSoup) -> dict[str, Any]:
    """First Product/ProductGroup node on a page: name, price, currency, availability."""
    found: dict[str, Any] = {
        "name": "",
        "price": None,
        "priceCurrency": "",
        "availability": "",
        "hasProductNode": False,
    }
    for block in json_ld_blocks(soup):
        if not block["parsed"]:
            continue
        for node in iter_nodes(block["data"]):
            if not isinstance(node, dict):
                continue
            if not {"Product", "ProductGroup"} & set(type_list(node)):
                continue
            found["hasProductNode"] = True
            found["name"] = truncate(node.get("name"), 160)
            for offer in product_offers(node):
                if not isinstance(offer, dict):
                    continue
                price = json_num(offer_price(offer))
                if found["price"] is None and price is not None:
                    found["price"] = price
                if not found["priceCurrency"]:
                    found["priceCurrency"] = truncate(offer.get("priceCurrency"), 12)
                if not found["availability"]:
                    found["availability"] = truncate(offer.get("availability"), 120)
            return found
    return found


def compare_product_truth(samples: list[dict[str, Any]], tolerance: float = 0.011) -> dict[str, Any]:
    """Compare the store feed with the product page markup (feed is the source of truth).

    A single-variant product is compared exactly; a product group is flagged only when
    the markup price matches no variant, so normal variant pricing is not a mismatch.
    Stock is compared only for single-variant products.
    """
    mismatches: list[dict[str, Any]] = []
    checked = 0
    for sample in samples:
        if not sample.get("pageFound"):
            continue
        schema_price = sample.get("schemaPrice")
        variant_prices = [p for p in (sample.get("variantPrices") or []) if p is not None]
        if schema_price is not None and variant_prices:
            checked += 1
            if len(variant_prices) == 1:
                matched = abs(variant_prices[0] - schema_price) <= tolerance
            else:
                matched = any(abs(price - schema_price) <= tolerance for price in variant_prices)
            if not matched:
                mismatches.append({
                    "handle": sample["handle"],
                    "kind": "price",
                    "feed": variant_prices[0] if len(variant_prices) == 1 else f"{min(variant_prices)}-{max(variant_prices)}",
                    "schema": schema_price,
                    "pageUrl": sample.get("pageUrl", ""),
                })
        feed_available = sample.get("feedAvailable")
        schema_availability = sample.get("schemaAvailability") or ""
        if (feed_available is not None and schema_availability
                and sample.get("variantCount") == 1):
            in_stock_markup = "InStock" in schema_availability
            if feed_available and not in_stock_markup:
                mismatches.append({"handle": sample["handle"], "kind": "stock", "feed": "in stock",
                                   "schema": schema_availability, "pageUrl": sample.get("pageUrl", "")})
            elif not feed_available and in_stock_markup:
                mismatches.append({"handle": sample["handle"], "kind": "stock", "feed": "sold out",
                                   "schema": schema_availability, "pageUrl": sample.get("pageUrl", "")})

    priced = [s for s in samples if s.get("pageFound") and s.get("schemaPrice") is not None]
    if not priced and samples:
        verdict = "no-markup-price"
    elif mismatches:
        verdict = "mismatch"
    elif checked:
        verdict = "match"
    else:
        verdict = "not-checked"
    return {"checked": checked, "mismatches": mismatches, "verdict": verdict}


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
        "Product": ("Product", "ProductGroup"),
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
            "firewall": bool(self.cfg.get("checkBotFirewall", True)),
            "productFeed": bool(self.cfg.get("checkProductFeed", True)),
            "sitemap": bool(self.cfg.get("checkSitemap", True)),
        }
        max_pages = max(1, min(int(self.cfg.get("maxPagesPerDomain", 1) or 1), 5))

        home = await self.fetcher.get(url)
        domain_record["homepageStatus"] = home.status
        domain_record["finalUrl"] = home.final_url or url
        # the domain is the one that answered, not the one that was typed
        redirected = registrable_domain(urlparse(domain_record["finalUrl"]).netloc)
        if redirected:
            domain_record["domain"] = redirected
        domain_record["https"] = urlparse(domain_record["finalUrl"]).scheme == "https"
        domain_record["responseTimeMs"] = home.elapsed_ms

        if not home.ok or not home.is_html:
            domain_record["status"] = "error"
            domain_record["errors"].append(home.error or f"non-HTML response ({home.content_type or 'unknown'})")
            domain_record.update(self._empty_sections(checks))
            # robots.txt and llms.txt are often still readable behind a bot wall; report them.
            domain_record["robotsTxt"] = await self._robots(url, checks["robots"])
            domain_record["llmsTxt"] = await self._llms(url, checks["llms"])
            domain_record["botFirewall"] = await self._bot_firewall(url, checks["firewall"])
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
        domain_record["botFirewall"] = await self._bot_firewall(
            domain_record["finalUrl"], checks["firewall"]
        )
        domain_record["sitemap"] = await self._sitemap(url, domain_record["robotsTxt"], checks["sitemap"])
        domain_record["productData"] = await self._product_feed(
            url, pages, checks["productFeed"]
        )

        domain_record["pageSummary"] = self._page_summary(pages)
        domain_record.update(self._score(domain_record, checks))
        domain_record["priorityFixes"] = self._domain_fixes(domain_record)

        for page in pages:
            page_findings_list = page_findings(page)
            page_record = {
                "recordType": "page",
                "domain": domain_record["domain"],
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
            "botsChecked": len(AI_CRAWLERS),
            "answerBotsChecked": len(ANSWER_CRAWLERS),
            "trainingBotsChecked": len(TRAINING_CRAWLERS),
            "sampledPaths": list(CONTENT_PATH_SAMPLES),
            "blockedCount": 0,
            "blocked": [],
            "partiallyBlocked": [],
            "blockedTraining": [],
            "trainingNote": "Training-crawler blocks are a publisher choice and are never scored as an error.",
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
            for bot, meta in AI_CRAWLERS.items():
                result["bots"][bot] = {
                    "status": "not-specified",
                    "role": meta["role"],
                    "vendor": meta["vendor"],
                    "blockedAtRoot": False,
                    "blockedPaths": [],
                    "namedInRobotsTxt": False,
                    "rules": [],
                }
            return result

        groups, sitemaps = parse_robots(body)
        result["sitemapDeclared"] = sitemaps[:5]
        for bot in AI_CRAWLERS:
            info = crawler_status(groups, bot)
            result["bots"][bot] = info
            if AI_CRAWLERS[bot]["role"] == "answer":
                if info["status"] == "blocked":
                    result["blocked"].append(bot)
                elif info["status"] == "partially-blocked":
                    result["partiallyBlocked"].append(bot)
            elif info["status"] in ("blocked", "partially-blocked"):
                result["blockedTraining"].append(bot)
        result["blockedCount"] = len(result["blocked"]) + len(result["partiallyBlocked"])
        return result

    # -- bot firewall ------------------------------------------------------- #

    async def _bot_firewall(self, url: str, enabled: bool) -> dict[str, Any]:
        """Ask the page as answer-engine crawlers: an edge wall that robots.txt never shows."""
        result: dict[str, Any] = {"enabled": enabled, "probes": [], "blocked": [], "served": [],
                                  "verdict": "not-probed"}
        if not enabled:
            return result
        for bot in FIREWALL_PROBE_BOTS:
            probe = await self.fetcher.get_as(url, BOT_PROBE_USER_AGENT.format(bot=bot))
            if probe.status is None:
                state = f"no response ({probe.error})"
            elif 200 <= probe.status < 300:
                state = "served"
            elif probe.status in (401, 403, 405, 406, 429, 451, 503):
                state = "blocked"
            else:
                state = f"HTTP {probe.status}"
            result["probes"].append({"bot": bot, "status": probe.status, "verdict": state})
            if state == "served":
                result["served"].append(bot)
            elif state == "blocked":
                result["blocked"].append({"bot": bot, "status": probe.status})
        if result["blocked"]:
            result["verdict"] = "blocked"
        elif len(result["served"]) == len(FIREWALL_PROBE_BOTS):
            result["verdict"] = "all-served"
        else:
            result["verdict"] = "no-response"
        return result

    # -- sitemap ------------------------------------------------------------ #

    async def _sitemap(self, url: str, robots: dict[str, Any], enabled: bool) -> dict[str, Any]:
        result: dict[str, Any] = {"enabled": enabled, "found": False, "url": None, "urls": 0,
                                  "sitemapFiles": 0, "lastmodCount": 0, "sampleChecked": 0,
                                  "deadSamples": []}
        if not enabled:
            return result
        origin = origin_of(url)
        declared = [u for u in (robots.get("sitemapDeclared") or []) if u.startswith("http")]
        candidates = list(dict.fromkeys([*declared, f"{origin}/sitemap.xml"]))

        root_fetch = None
        for candidate in candidates[:3]:
            fetch = await self.fetcher.get(candidate, max_bytes=1_500_000)
            if fetch.ok and "<" in (fetch.text or "")[:200]:
                root_fetch = fetch
                result.update({"found": True, "url": candidate})
                break
        if root_fetch is None:
            return result

        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", root_fetch.text)
        result["lastmodCount"] = len(re.findall(r"<lastmod>", root_fetch.text))
        page_locs = list(locs)
        if "<sitemapindex" in root_fetch.text:
            result["sitemapFiles"] = len(locs)
            collected: list[str] = []
            for child in locs[:2]:
                child_fetch = await self.fetcher.get(child, max_bytes=2_000_000)
                if child_fetch.ok:
                    collected.extend(re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", child_fetch.text))
            page_locs = collected or locs
        result["urls"] = len(page_locs)

        for candidate in page_locs[:3]:
            fetch = await self.fetcher.get(candidate, max_bytes=300_000)
            result["sampleChecked"] += 1
            if fetch.status is None or fetch.status >= 400:
                result["deadSamples"].append({"url": truncate(candidate, 200),
                                              "status": fetch.status, "error": fetch.error})
        return result

    # -- Shopify product feed truth ----------------------------------------- #

    async def _product_feed(self, url: str, pages: list[dict[str, Any]], enabled: bool) -> dict[str, Any]:
        """Shopify only: does the product page JSON-LD say the price and stock /products.json sells at?"""
        origin = origin_of(url)
        result: dict[str, Any] = {
            "enabled": enabled,
            "applicable": False,
            "feedEndpoint": f"{origin}/products.json",
            "feedAvailable": False,
            "comparedProducts": 0,
            "priceMismatches": 0,
            "stockMismatches": 0,
            "mismatches": [],
            "samples": [],
            "verdict": "not-checked",
            "note": "",
        }
        if not enabled:
            result["note"] = "Product feed comparison is turned off in the input."
            return result

        feed = await self.fetcher.get(f"{origin}/products.json?limit=250", max_bytes=4_000_000)
        if not feed.ok or "json" not in (feed.content_type or "json").lower():
            result["verdict"] = "not-shopify"
            result["note"] = ("No public product feed answered at /products.json, so this is not a Shopify catalogue "
                              "or the feed is closed. Nothing to compare; the JSON-LD checks above still apply.")
            return result
        try:
            products = json.loads(feed.text).get("products") or []
        except (json.JSONDecodeError, ValueError, AttributeError):
            result["verdict"] = "not-shopify"
            result["note"] = "/products.json answered but did not return a product list."
            return result

        result["applicable"] = True
        result["feedAvailable"] = True
        result["productsListed"] = len(products)
        feed_by_handle: dict[str, dict[str, Any]] = {}
        for product in products:
            if not isinstance(product, dict) or not product.get("handle"):
                continue
            variants = [v for v in (product.get("variants") or []) if isinstance(v, dict)]
            prices = sorted({p for p in (json_num(v.get("price")) for v in variants) if p is not None})
            feed_by_handle[product["handle"]] = {
                "title": truncate(product.get("title"), 160),
                "prices": prices,
                "available": any(v.get("available") is True for v in variants),
                "variantCount": len(variants),
            }
        if not feed_by_handle:
            result["verdict"] = "not-checked"
            result["note"] = "The feed listed no products with a handle."
            return result

        # Prefer product pages already audited, then in-stock items so the sample is
        # what a buyer and an answer engine actually land on.
        handles = [h for h in feed_by_handle if any(f"/products/{h}" in p["url"] for p in pages)]
        others = [h for h in feed_by_handle if h not in handles and feed_by_handle[h]["available"]]
        targets = (handles + others or list(feed_by_handle))[:MAX_FEED_COMPARISONS]
        if not targets:
            result["verdict"] = "not-checked"
            return result

        samples: list[dict[str, Any]] = []
        for handle in targets:
            feed_info = feed_by_handle[handle]
            page_url = f"{origin}/products/{handle}"
            fetch = await self.fetcher.get(page_url)
            sample: dict[str, Any] = {
                "handle": handle,
                "title": feed_info["title"],
                "pageUrl": page_url,
                "pageFound": False,
                "feedPrice": feed_info["prices"][0] if feed_info["prices"] else None,
                "feedAvailable": feed_info["available"],
                "variantPrices": feed_info["prices"],
                "variantCount": feed_info["variantCount"],
                "schemaPrice": None,
                "schemaAvailability": "",
                "pageStatus": fetch.status,
            }
            if fetch.ok and fetch.is_html:
                soup = BeautifulSoup(fetch.text, "lxml")
                schema = product_schema_values(soup)
                sample.update({
                    "pageFound": True,
                    "schemaPrice": schema.get("price"),
                    "schemaAvailability": schema.get("availability") or "",
                    "schemaName": schema.get("name") or "",
                })
            samples.append(sample)

        truth = compare_product_truth(samples)
        mismatches = truth["mismatches"]
        result.update({
            "comparedProducts": truth["checked"],
            "priceMismatches": sum(1 for m in mismatches if m["kind"] == "price"),
            "stockMismatches": sum(1 for m in mismatches if m["kind"] == "stock"),
            "mismatches": mismatches,
            "samples": samples,
            "verdict": truth["verdict"],
        })
        if truth["verdict"] == "match":
            result["note"] = (f"Shopify feed found ({len(feed_by_handle)} products); {truth['checked']} compared "
                              "product(s) match the markup price and stock.")
        elif truth["verdict"] == "mismatch":
            result["note"] = (f"{len(mismatches)} disagreement(s) across {truth['checked']} compared product(s): the "
                              "feed is the source of truth, so the markup is what AI answers quote wrong.")
        elif truth["verdict"] == "no-markup-price":
            result["note"] = "Sampled product pages carried no schema price, so nothing could be compared."
        else:
            result["note"] = "No sampled product carried both a feed price and a markup price."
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
        if primary.get("soft404"):
            result["verdict"] = "soft-404"
        elif primary.get("exists") and primary.get("verdict") == "valid":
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
            "robotsTxt": {"enabled": checks["robots"], "found": False, "bots": {}, "blockedCount": 0,
                           "blocked": [], "partiallyBlocked": [], "blockedTraining": []},
            "llmsTxt": {"enabled": checks["llms"], "files": {}, "verdict": "not checked"},
            "botFirewall": {"enabled": checks.get("firewall", True), "probes": [], "blocked": [], "served": [],
                            "verdict": "not-probed"},
            "sitemap": {"enabled": checks.get("sitemap", True), "found": False, "urls": 0, "deadSamples": []},
            "productData": {"enabled": checks.get("productFeed", True), "applicable": False,
                            "feedAvailable": False, "comparedProducts": 0, "priceMismatches": 0,
                            "stockMismatches": 0, "mismatches": [], "samples": [],
                            "verdict": "not-checked",
                            "note": "The page could not be fetched, so no product page was read."},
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
            for bot in ANSWER_CRAWLERS:
                info = bots.get(bot) or {}
                status = info.get("status")
                if status == "partially-blocked":
                    credit += 0.5
                elif status == "blocked":
                    credit += 0.0
                else:
                    credit += 1.0
            ratio = credit / len(ANSWER_CRAWLERS)
            firewall = record.get("botFirewall") or {}
            probes = firewall.get("probes") or []
            blocked_probes = len(firewall.get("blocked") or [])
            if probes and blocked_probes:
                # robots.txt may allow the crawler while the edge refuses it.
                ratio *= max(0.0, 1 - blocked_probes / len(probes))
            components["aiCrawlerAccess"] = {
                "ratio": round(ratio, 3),
                "weight": 25,
                "blocked": robots.get("blocked", []),
                "partiallyBlocked": robots.get("partiallyBlocked", []),
                "blockedTraining": robots.get("blockedTraining", []),
                "firewallVerdict": firewall.get("verdict"),
                "note": "Share of the 9 answer crawlers with full access (partial = half), scaled down by any "
                        "bot-firewall refusal; the 6 training crawlers are reported but never scored.",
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
        product = record.get("productData") or {}
        compared = int(product.get("comparedProducts") or 0)
        mismatches = len(product.get("mismatches") or [])
        if compared and mismatches:
            penalty = min(0.3, 0.3 * mismatches / compared)
            components["structuredData"]["ratio"] = round(min(1.0, ratio) * (1 - penalty), 3)
            components["structuredData"]["feedMismatches"] = mismatches
            components["structuredData"]["note"] += (" Multiplied down by up to 30% when the product markup "
                                                      "disagrees with the store feed.")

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
            info = (robots.get("bots") or {}).get(bot) or {}
            fixes.append({
                "severity": "high",
                "area": "ai-crawler-access",
                "issue": f"{bot} is blocked on content paths",
                "why": "Blocked paths: " + ", ".join(info.get("blockedPaths") or []) +
                       ". Articles and product pages are exactly what AI answers quote.",
                "fix": f"Narrow the {bot} Disallow rules to the paths that really must stay private.",
            })
        if robots.get("blockedTraining"):
            fixes.append({
                "severity": "info",
                "area": "ai-crawler-access",
                "issue": "Training crawlers are blocked (publisher choice, not an error)",
                "why": "Blocked: " + ", ".join(robots.get("blockedTraining") or []) +
                       ". These build model training corpora. Blocking them does not stop citations and is not "
                       "scored as a fault here.",
                "fix": "No change needed unless the site wants its content in model training data.",
            })

        firewall = record.get("botFirewall") or {}
        for probe in firewall.get("blocked") or []:
            fixes.append({
                "severity": "critical",
                "area": "ai-crawler-access",
                "issue": f"The bot firewall refuses {probe['bot']} with HTTP {probe['status']}",
                "why": "robots.txt is not the whole story: the page answered the crawler with an error, so the site "
                       "stays invisible in that assistant even though the rules allow it.",
                "fix": "Allow known crawler user agents at the bot-management layer, or serve a server-rendered "
                       "version instead of a challenge page.",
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
            if primary.get("soft404"):
                fixes.append({
                    "severity": "medium",
                    "area": "llms-txt",
                    "issue": "The server answers /llms.txt with an HTML page (soft 404)",
                    "why": "Readers that look for llms.txt get the theme instead of a summary, so they ignore it; "
                           "it also suggests every unknown path returns 200.",
                    "fix": "Publish a real /llms.txt text file (200, text/plain) or return a real 404 for it.",
                })
            elif not primary.get("exists") and primary.get("status") == 404:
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

        product = record.get("productData") or {}
        for mismatch in (product.get("mismatches") or [])[:3]:
            fixes.append({
                "severity": "critical",
                "area": "product-data",
                "issue": f"Product markup disagrees with the store feed ({mismatch['kind']})",
                "why": f"/products/{mismatch['handle']}: the feed says {mismatch['feed']}, the JSON-LD says "
                       f"{mismatch['schema']}. AI answers and shopping surfaces quote the markup, so the buyer sees "
                       "the wrong price or stock.",
                "fix": "Emit the selected variant's price and availability from the product object instead of a "
                       "cached or first-variant value, then re-run.",
            })
        if product.get("verdict") == "match" and product.get("comparedProducts"):
            fixes.append({
                "severity": "info",
                "area": "product-data",
                "issue": "Product markup matches the store feed",
                "why": f"{product['comparedProducts']} compared product(s): price and stock agree with /products.json.",
                "fix": "No change needed; re-run after theme or feed changes.",
            })

        sitemap = record.get("sitemap") or {}
        if sitemap.get("enabled") and sitemap.get("found") and sitemap.get("deadSamples"):
            fixes.append({
                "severity": "medium",
                "area": "technical",
                "issue": "Sitemap lists URLs that do not load",
                "why": "; ".join(f"{d['url']} ({d['status'] or d['error']})" for d in sitemap["deadSamples"][:3]),
                "fix": "Rebuild the sitemap from live URLs; dead entries waste crawl budget.",
            })
        if sitemap.get("enabled") and not sitemap.get("found"):
            fixes.append({
                "severity": "low",
                "area": "technical",
                "issue": "No readable sitemap.xml",
                "why": "Crawlers get no URL map; a sitemap declared in robots.txt is the cheapest discovery signal.",
                "fix": "Publish /sitemap.xml and add a Sitemap line to robots.txt.",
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
            "checkBotFirewall": bool(payload.get("checkBotFirewall", True)),
            "checkProductFeed": bool(payload.get("checkProductFeed", True)),
            "checkSitemap": bool(payload.get("checkSitemap", True)),
            "maxPagesPerDomain": int(payload.get("maxPagesPerDomain", 1) or 1),
            "egress": egress.read_config(payload),
        }
        gate: egress.EgressConfig = cfg["egress"]
        if gate.unblocker:
            await egress.resolve_proxy(gate, Actor, payload)
            if gate.proxy_url:
                Actor.log.info(f"Unblocker fallback: blocked pages only, budget {gate.budget_bytes} bytes")
            else:
                Actor.log.warning(f"Unblocker fallback requested but no proxy URL: {gate.last_error}")
        Actor.log.info(f"Auditing {len(urls)} site(s): robots={cfg['checkRobotsTxt']}, "
                       f"llms.txt={cfg['checkLlmsTxt']}, firewall={cfg['checkBotFirewall']}, "
                       f"product feed={cfg['checkProductFeed']}, sitemap={cfg['checkSitemap']}, "
                       f"pages/domain={cfg['maxPagesPerDomain']}")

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
            fetcher.attach_egress(gate)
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
                            "domain": registrable_domain(urlparse(normalize_url(url)).netloc),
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

        summary = {
            "audited": audited,
            "requested": len(urls),
            "stoppedEarly": stopped_early,
            "generatedAt": now_iso(),
            "actorVersion": ACTOR_VERSION,
        }
        summary.update(gate.summary())
        report_md = report.render_markdown(
            title="AI crawler & schema audit",
            subtitle=f"{audited} of {len(urls)} site(s) audited · {summary['generatedAt']}",
            summary=summary,
            notes=[gate.line() or "",
                   "Scores come from robots.txt, llms.txt, JSON-LD, the bot-firewall probe and a sitemap sample."],
            footer="AI Crawler Check · Apify Actor v" + ACTOR_VERSION,
        )
        report_html = report.render_html(
            title="AI crawler & schema audit",
            subtitle=f"{audited} of {len(urls)} site(s) audited",
            summary=summary,
            notes=[gate.line() or ""],
            footer="AI Crawler Check · Apify Actor v" + ACTOR_VERSION,
        )
        summary.update(await report.publish(Actor, report_md, report_html))
        await Actor.set_value("SUMMARY", summary)
        await egress.aclose()
        message = f"Audited {audited}/{len(urls)} site(s)."
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
