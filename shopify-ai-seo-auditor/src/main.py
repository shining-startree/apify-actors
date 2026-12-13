#!/usr/bin/env python3
"""Shopify AI-Search, SEO & Lead Qualifier — Apify Actor.

Pure HTTP audit (httpx + BeautifulSoup + Apify SDK). No browser, no proxy by
default, so platform cost per run stays near zero.

For every store URL it reports, in one flat record:
  * Shopify detection, sampled product count, price range
  * JSON-LD coverage (Product / Offer / AggregateRating / BreadcrumbList) and gaps
  * Product data truth: /products.json price and stock vs the product page JSON-LD
  * Meta title / description length, H1 problems, image alt coverage
  * AI crawler access for 15 crawlers via robots.txt, split into answer bots (9,
    scored) and training bots (6, never scored), plus a bot-firewall probe as
    OAI-SearchBot / PerplexityBot / ClaudeBot
  * /llms.txt and /llms-full.txt structure and soft-404 check
  * Official contact email (+ MX check over DNS-over-HTTPS) and social profiles
  * SEO score 0-100, a prioritised fix list and a lead-quality tier
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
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
EVENT_STORE_AUDITED = "store-audited"

BOT_USER_AGENT = (
    "Mozilla/5.0 (compatible; ApifyShopifyAI_SEO_Auditor/1.0; +https://apify.com)"
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

REQUEST_TIMEOUT = 30.0
MAX_HTML_BYTES = 2_500_000
MAX_CONCURRENT_STORES = 3
PRODUCT_PAGE_HARD_CAP = 50
MAX_FEED_COMPARISONS = 5

# Crawler catalogue. role="answer" means the bot fetches a page to answer a
# question right now, so blocking it costs citations and is scored. role="training"
# means corpus/model building: blocking it is a legitimate publisher choice and is
# reported, never scored as an error.
AI_BOTS: dict[str, dict[str, str]] = {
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
ANSWER_BOTS: tuple[str, ...] = tuple(b for b, m in AI_BOTS.items() if m["role"] == "answer")
TRAINING_BOTS: tuple[str, ...] = tuple(b for b, m in AI_BOTS.items() if m["role"] == "training")
FIREWALL_PROBE_BOTS = ("OAI-SearchBot", "PerplexityBot", "ClaudeBot")
BOT_PROBE_USER_AGENT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; {bot}/1.0"
# Paths sampled per bot when reading robots.txt: the store root, a product page and
# a content page. A bot blocked on one of these is "partially blocked", not blocked.
CONTENT_PATH_SAMPLES = ("/", "/products/", "/blog/")

TRACKING_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "sentry.io",
    "sentry-next.wixpress.com",
    "wixpress.com",
    "domain.com",
    "email.com",
    "yourdomain.com",
    "shopify.com",
    "myshopify.com",
}

SOCIAL_HOSTS = {
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com", "fb.com", "fb.me"),
    "tiktok": ("tiktok.com",),
    "pinterest": ("pinterest.", "pin.it"),
    "youtube": ("youtube.com", "youtu.be"),
    "x_twitter": ("twitter.com", "x.com"),
    "linkedin": ("linkedin.com",),
    "threads": ("threads.net",),
    "snapchat": ("snapchat.com",),
}

SHARE_MARKERS = ("/sharer", "sharearticle", "sharing/", "intent/tweet", "pinterest.com/pin/create")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_url(raw: str) -> str:
    """Turn user input into a clean absolute http(s) URL."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parts = urlparse(raw)
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parts.path or "/"
    if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path += "/"
    return urlunparse((parts.scheme or "https", netloc, path, "", "", ""))


def origin_of(url: str) -> str:
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc}"


def registrable_domain(host: str) -> str:
    host = (host or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    bits = host.split(".")
    if len(bits) <= 2:
        return host
    # Covers common two-level public suffixes used by shops (.co.uk, .com.au, .co.kr ...)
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


def pct(part: float, whole: float) -> float:
    if not whole:
        return 0.0
    return round(100.0 * part / whole, 1)


def json_num(value: Any) -> float | None:
    """Parse a feed or markup price ("45", "45.00", "$45.00") to a float."""
    try:
        return float(str(value).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def product_is_available(product: dict[str, Any]) -> bool:
    """Shopify exposes availability on the product and/or on each variant."""
    if product.get("available") is True:
        return True
    for variant in product.get("variants") or []:
        if isinstance(variant, dict) and variant.get("available") is True:
            return True
    return False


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
    """Thin httpx wrapper: bounded body size, no exceptions leaking, UA fallback."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self.request_count = 0
        self.egress: egress.EgressConfig | None = None

    def attach_egress(self, gate: "egress.EgressConfig | None") -> None:
        """Only get() may use the unblocker; get_as() is the firewall probe."""
        self.egress = gate

    async def get_as(self, url: str, user_agent: str, *, max_bytes: int = MAX_HTML_BYTES) -> FetchResult:
        """One request with an exact user agent and no browser fallback.

        This is the bot-firewall probe: if the site answers a browser but refuses
        OAI-SearchBot, that refusal is the finding, so it must not be retried away.
        """
        started = asyncio.get_event_loop().time()
        result = await self._get_with_ua(url, user_agent, max_bytes)
        result.elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        return result

    async def get(self, url: str, *, max_bytes: int = MAX_HTML_BYTES) -> FetchResult:
        started = asyncio.get_event_loop().time()
        result = await self._get_with_ua(url, BOT_USER_AGENT, max_bytes)
        if result.status in (401, 403, 429, 503):
            # Some stores only answer browser-like clients. One honest retry.
            retry = await self._get_with_ua(url, BROWSER_USER_AGENT, max_bytes)
            if retry.status != result.status and retry.status is not None:
                retry.error = None if retry.ok else retry.error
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
            "Accept": "text/html,application/xhtml+xml,application/json,application/xml,text/plain;q=0.9,*/*;q=0.8",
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
                encoding = response.encoding or "utf-8"
                try:
                    text = body.decode(encoding, "replace")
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
        except Exception as exc:  # noqa: BLE001 - one bad store must not stop the run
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


def _robots_pattern_to_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    escaped = re.escape(pattern).replace(r"\*", ".*")
    return re.compile("^" + escaped + ("$" if anchored else ""))


def path_status(rules: list[tuple[str, str]], path: str = "/") -> tuple[str, str | None]:
    """Return (allowed|blocked, matched_rule). Longest match wins, Allow beats Disallow."""
    best: tuple[str, str, int] | None = None
    for kind, pattern in rules:
        if not pattern:
            continue
        if _robots_pattern_to_regex(pattern).match(path):
            length = len(pattern)
            if best is None or length > best[2] or (length == best[2] and kind == "allow"):
                best = (kind, pattern, length)
    if best is None:
        return "allowed", None
    return ("blocked" if best[0] == "disallow" else "allowed"), best[1]


def bot_access(groups: list[dict[str, Any]], bot: str,
               paths: tuple[str, ...] = CONTENT_PATH_SAMPLES) -> dict[str, Any]:
    """Allow/block status for one crawler across the sampled content paths."""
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
    elif specific and rules:
        state = "allowed"          # explicitly named, sampled paths open
    elif wildcard:
        state = "allowed-by-wildcard"
    else:
        state = "not-specified"    # no rule at all -> crawlable by default
    return {
        "status": state,
        "role": AI_BOTS.get(bot, {}).get("role", "unknown"),
        "vendor": AI_BOTS.get(bot, {}).get("vendor", ""),
        "blocked": state in ("blocked", "partially-blocked"),
        "blockedPaths": blocked_paths,
        "matchedRule": root_rule,
        "namedInRobotsTxt": bool(specific),
        "rules": [f"{kind}: {pat}" for kind, pat in rules][:12],
    }


# --------------------------------------------------------------------------- #
# Discovery files: llms.txt / llms-full.txt
# --------------------------------------------------------------------------- #


def analyze_llms_file(fetch: FetchResult, name: str) -> dict[str, Any]:
    """Structure and soft-404 check for /llms.txt and /llms-full.txt.

    A host that answers every unknown path with its HTML theme produces a 200 for
    /llms.txt; that is a soft 404, not a discovery file, and it is reported as such.
    """
    info: dict[str, Any] = {
        "name": name,
        "url": fetch.url,
        "exists": False,
        "status": fetch.status,
        "sizeBytes": fetch.bytes,
        "contentType": fetch.content_type,
        "verdict": "missing",
        "soft404": False,
        "issues": [],
    }
    if fetch.error and fetch.status is None:
        info["verdict"] = "unreachable"
        info["issues"].append(fetch.error)
        return info
    if fetch.status == 404:
        return info
    if not fetch.ok:
        info["verdict"] = "unreachable"
        info["issues"].append(f"HTTP {fetch.status}")
        return info

    body = fetch.text or ""
    head = body.lstrip()[:20].lower()
    if fetch.is_html or head.startswith(("<!doctype", "<html")):
        info["verdict"] = "soft-404"
        info["soft404"] = True
        info["issues"].append("server returned an HTML page instead of a text file")
        return info

    info["exists"] = True
    lines = [line for line in body.splitlines() if line.strip()]
    heading = next((line.strip() for line in lines if line.strip().startswith("# ")), "")
    links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", body)
    sections = [line.strip() for line in lines if line.strip().startswith("## ")]
    has_summary = any(line.strip().startswith((">", "Summary", "summary")) for line in lines[:12])
    issues: list[str] = info["issues"]
    if not heading:
        issues.append("no '# Site name' title line")
    if not links:
        issues.append("no markdown links to key pages")
    if len(lines) < 5:
        issues.append("shorter than 5 non-empty lines")
    if name == "llms.txt" and not has_summary:
        issues.append("no short summary block under the title")
    if name == "llms.txt" and len(body) > 100_000:
        issues.append("over 100 KB; answer engines read far less")
    if re.search(r"</?(div|span|html|body)\b", body[:2000], re.I):
        issues.append("contains HTML markup instead of plain markdown")

    info.update({
        "title": truncate(heading, 160),
        "lines": len(lines),
        "linkCount": len(links),
        "sectionCount": len(sections),
        "hasSummaryBlock": has_summary,
        "sampleLinks": links[:5],
        "verdict": "valid" if not issues else "present with issues",
    })
    return info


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
    """Compare what the store feed says with what the product page markup says.

    The feed (/products.json) is the source of truth. A single-variant product is
    compared exactly; a product group is flagged only when the markup price matches
    no variant, so normal variant pricing is never called a mismatch. Stock is only
    compared for single-variant products, where the feed has one answer.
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
                mismatches.append({
                    "handle": sample["handle"],
                    "kind": "stock",
                    "feed": "in stock",
                    "schema": schema_availability,
                    "pageUrl": sample.get("pageUrl", ""),
                })
            elif not feed_available and in_stock_markup:
                mismatches.append({
                    "handle": sample["handle"],
                    "kind": "stock",
                    "feed": "sold out",
                    "schema": schema_availability,
                    "pageUrl": sample.get("pageUrl", ""),
                })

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


# --------------------------------------------------------------------------- #
# HTML / JSON-LD analysis
# --------------------------------------------------------------------------- #


def json_ld_blocks(soup: BeautifulSoup) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for script in soup.find_all("script"):
        script_type = (script.get("type") or "").lower()
        if "ld+json" not in script_type:
            continue
        raw = script.string or script.get_text() or ""
        raw = raw.strip()
        entry: dict[str, Any] = {"length": len(raw), "parsed": False, "error": None, "data": None}
        if raw:
            cleaned = re.sub(r"^\s*<!--|-->\s*$", "", raw).strip()
            cleaned = cleaned.replace("\n", " ").replace("\r", " ")
            try:
                entry["data"] = json.loads(cleaned)
                entry["parsed"] = True
            except json.JSONDecodeError as exc:
                entry["error"] = f"invalid JSON: {exc.msg} at char {exc.pos}"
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


def product_offers(product: dict[str, Any]) -> list[dict[str, Any]]:
    """Offers for a Product or ProductGroup node.

    Shopify emits ProductGroup with an AggregateOffer (lowPrice/highPrice) or no
    offers at all, leaving price and stock on the variants under hasVariant.
    Both shapes are read here so a variant product is never scored as "no price".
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
        for t in type_list(node):
            types[t] = types.get(t, 0) + 1

    products = [n for n in nodes if {"Product", "ProductGroup"} & set(type_list(n))]
    # Variant Products referenced from hasVariant describe the same product,
    # not extra products, so they are not counted a second time.
    variant_nodes: list[dict[str, Any]] = []
    for node in products:
        if "ProductGroup" not in type_list(node):
            continue
        variants = node.get("hasVariant")
        variants = variants if isinstance(variants, list) else ([variants] if variants else [])
        variant_nodes.extend(v for v in variants if isinstance(v, dict))
    if variant_nodes:
        products = [n for n in products if n not in variant_nodes]
    product_detail: list[dict[str, Any]] = []
    for product in products:
        offers = product.get("offers")
        offer_nodes = product_offers(product)
        price = None
        currency = None
        availability = None
        for offer in offer_nodes:
            price_value = offer_price(offer)
            if price_value is not None and price is None:
                price = price_value
                currency = offer.get("priceCurrency")
            availability = availability or offer.get("availability")
        detail = {
            "name": truncate(product.get("name"), 120),
            "isGroup": "ProductGroup" in type_list(product),
            "hasOffers": bool(offers) or bool(offer_nodes),
            "hasPrice": price is not None,
            "priceCurrency": currency,
            "hasAvailability": bool(availability),
            "hasImage": bool(product.get("image")),
            "hasBrand": bool(product.get("brand")),
            "hasAggregateRating": bool(product.get("aggregateRating")),
            "hasReview": bool(product.get("review")),
            "hasSku": bool(product.get("sku") or product.get("gtin") or product.get("gtin13")),
            "missing": [
                label
                for label, present in (
                    ("offers", bool(offers) or bool(offer_nodes)),
                    ("offers.price", price is not None),
                    ("offers.priceCurrency", bool(currency)),
                    ("image", bool(product.get("image"))),
                    ("brand", bool(product.get("brand"))),
                )
                if not present
            ],
        }
        product_detail.append(detail)

    breadcrumb = next((n for n in nodes if "BreadcrumbList" in type_list(n)), None)
    breadcrumb_ok = False
    breadcrumb_items = 0
    if breadcrumb:
        items = breadcrumb.get("itemListElement") or []
        breadcrumb_items = len(items) if isinstance(items, list) else 1
        breadcrumb_ok = breadcrumb_items >= 2 and all(
            isinstance(i, dict) and (i.get("name") or i.get("item")) for i in (items or [])
        )

    organization = next((n for n in nodes if "Organization" in type_list(n)), None)

    return {
        "blocks": len(blocks),
        "parsedBlocks": sum(1 for b in blocks if b["parsed"]),
        "parseErrors": errors[:5],
        "types": dict(sorted(types.items(), key=lambda kv: -kv[1])),
        "nodes": len(nodes),
        "products": len(products),
        "productDetails": product_detail,
        "hasProduct": bool(products),
        "hasOffer": any(d["hasOffers"] for d in product_detail),
        "hasAggregateRating": any(d["hasAggregateRating"] for d in product_detail),
        "hasBreadcrumbList": bool(breadcrumb),
        "breadcrumbValid": breadcrumb_ok,
        "breadcrumbItems": breadcrumb_items,
        "hasOrganization": bool(organization),
        "organizationHasLogo": bool(organization and organization.get("logo")) if organization else False,
        "organizationHasSameAs": bool(organization and organization.get("sameAs")) if organization else False,
    }


def meta_content(soup: BeautifulSoup, *, name: str | None = None, prop: str | None = None) -> str:
    if name:
        tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(name)}$", re.I)})
    else:
        tag = soup.find("meta", attrs={"property": re.compile(f"^{re.escape(prop or '')}$", re.I)})
    if not tag:
        return ""
    return (tag.get("content") or "").strip()


def link_href(soup: BeautifulSoup, rel: str) -> str:
    for tag in soup.find_all("link"):
        rels = tag.get("rel") or []
        if isinstance(rels, str):
            rels = [rels]
        if any(r.lower() == rel for r in rels) and tag.get("href"):
            return tag["href"].strip()
    return ""


def extract_socials(soup: BeautifulSoup, base_url: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(base_url, href)
        low = absolute.lower()
        if any(marker in low for marker in SHARE_MARKERS):
            continue
        host = urlparse(absolute).netloc.lower()
        for platform, needles in SOCIAL_HOSTS.items():
            if platform not in found and any(n in host for n in needles):
                found[platform] = absolute
    return found


def extract_emails(text: str, soup: BeautifulSoup, base_url: str) -> list[str]:
    candidates: list[str] = []

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if href.lower().startswith("mailto:"):
            value = href[7:].split("?", 1)[0]
            for part in re.split(r"[,;]", value):
                if "@" in part:
                    candidates.append(part.strip())

    for match in EMAIL_RE.findall(text or ""):
        candidates.append(match.strip().rstrip(".").rstrip("'").rstrip('"'))

    cleaned: list[str] = []
    seen: set[str] = set()
    for email in candidates:
        email = email.strip().strip("<>()[]").lower()
        if not email or email in seen:
            continue
        if email.startswith(("u003", "x2f")):
            continue
        if email.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")):
            continue
        local, _, domain = email.partition("@")
        if not local or not domain or "." not in domain:
            continue
        if domain in TRACKING_EMAIL_DOMAINS or domain.endswith(".shopify.com"):
            continue
        if re.fullmatch(r"[0-9a-f]{16,}", local):
            continue
        seen.add(email)
        cleaned.append(email)
    return cleaned[:10]


async def check_mx(client: httpx.AsyncClient, domain: str) -> dict[str, Any]:
    """MX lookup through Google's DNS-over-HTTPS so the actor needs no UDP/DNS access."""
    if not domain:
        return {"checked": False, "hasMx": None, "error": "no domain"}
    try:
        response = await client.get(
            "https://dns.google/resolve",
            params={"name": domain, "type": "MX"},
            headers={"accept": "application/json"},
            timeout=10.0,
        )
        data = response.json()
        answers = [row for row in data.get("Answer", []) if row.get("type") == 15]
        return {
            "checked": True,
            "hasMx": bool(answers),
            "status": data.get("Status"),
            "records": [truncate(a.get("data"), 120) for a in answers[:5]],
        }
    except Exception as exc:  # noqa: BLE001
        return {"checked": False, "hasMx": None, "error": truncate(exc, 160)}


# --------------------------------------------------------------------------- #
# Page analysis
# --------------------------------------------------------------------------- #


def analyze_page(html: str, page_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml")

    title = text_of(soup.title)
    description = meta_content(soup, name="description")
    robots_meta = meta_content(soup, name="robots")
    canonical = link_href(soup, "canonical")
    canonical_abs = urljoin(page_url, canonical) if canonical else ""

    h1_nodes = soup.find_all("h1")
    h1s = [text_of(h) for h in h1_nodes if text_of(h)]

    images = soup.find_all("img")
    images_missing_alt = 0
    for img in images:
        alt = (img.get("alt") or "").strip()
        if not alt:
            images_missing_alt += 1

    og = {
        "title": meta_content(soup, prop="og:title"),
        "description": meta_content(soup, prop="og:description"),
        "image": meta_content(soup, prop="og:image"),
        "type": meta_content(soup, prop="og:type"),
        "url": meta_content(soup, prop="og:url"),
    }

    return {
        "title": truncate(title, 200),
        "titleLength": len(title),
        "metaDescription": truncate(description, 300),
        "metaDescriptionLength": len(description),
        "canonical": truncate(canonical_abs, 300),
        "canonicalMatchesPage": bool(canonical_abs) and canonical_abs.rstrip("/") == page_url.rstrip("/"),
        "metaRobots": robots_meta,
        "noindex": "noindex" in robots_meta.lower(),
        "h1Count": len(h1_nodes),
        "h1": truncate(h1s[0], 200) if h1s else "",
        "images": len(images),
        "imagesMissingAlt": images_missing_alt,
        "imageAltMissingRate": pct(images_missing_alt, len(images)),
        "openGraph": og,
        "headingsSample": [text_of(h)[:120] for h in soup.find_all(["h1", "h2"])[:10]],
        "soup": soup,  # popped by caller, kept out of the output record
    }


def page_score_findings(page: dict[str, Any]) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if not page["title"]:
        findings.append({"severity": "high", "area": "meta", "issue": "Missing <title> tag"})
    elif page["titleLength"] > 60:
        findings.append(
            {"severity": "medium", "area": "meta", "issue": f"Title is {page['titleLength']} chars (limit ~60)"}
        )
    elif page["titleLength"] < 15:
        findings.append(
            {"severity": "low", "area": "meta", "issue": f"Title is only {page['titleLength']} chars"}
        )

    if not page["metaDescription"]:
        findings.append({"severity": "high", "area": "meta", "issue": "Missing meta description"})
    elif page["metaDescriptionLength"] > 160:
        findings.append(
            {
                "severity": "medium",
                "area": "meta",
                "issue": f"Meta description is {page['metaDescriptionLength']} chars (truncated at ~160)",
            }
        )

    if page["h1Count"] == 0:
        findings.append({"severity": "medium", "area": "content", "issue": "No <h1> on the page"})
    elif page["h1Count"] > 1:
        findings.append({"severity": "low", "area": "content", "issue": f"{page['h1Count']} <h1> tags"})

    if page["images"] and page["imageAltMissingRate"] >= 20:
        findings.append(
            {
                "severity": "medium",
                "area": "images",
                "issue": f"{page['imagesMissingAlt']}/{page['images']} images ({page['imageAltMissingRate']}%) missing alt text",
            }
        )

    if not page["canonical"]:
        findings.append({"severity": "low", "area": "technical", "issue": "No canonical URL"})
    elif not page["canonicalMatchesPage"]:
        findings.append({"severity": "low", "area": "technical", "issue": "Canonical points elsewhere"})

    if page["noindex"]:
        findings.append({"severity": "critical", "area": "technical", "issue": "Page is noindex"})
    return findings


# --------------------------------------------------------------------------- #
# Store audit
# --------------------------------------------------------------------------- #


class StoreAuditor:
    def __init__(self, fetcher: Fetcher, client: httpx.AsyncClient, cfg: dict[str, Any]) -> None:
        self.fetcher = fetcher
        self.client = client
        self.cfg = cfg

    async def audit(self, raw_url: str) -> dict[str, Any]:
        store_url = normalize_url(raw_url)
        domain = registrable_domain(urlparse(store_url).netloc)
        record: dict[str, Any] = {
            "storeUrl": store_url,
            "inputUrl": raw_url,
            "domain": domain,
            "auditedAt": now_iso(),
            "actorVersion": ACTOR_VERSION,
            "status": "ok",
            "errors": [],
        }
        if not store_url:
            record["status"] = "error"
            record["errors"].append("empty or invalid URL")
            return record

        home = await self.fetcher.get(store_url)
        record["homepageStatus"] = home.status
        record["finalUrl"] = home.final_url or store_url
        record["https"] = urlparse(record["finalUrl"]).scheme == "https"
        record["responseTimeMs"] = home.elapsed_ms

        if not home.ok or not home.is_html:
            record["status"] = "error"
            record["errors"].append(home.error or f"non-HTML response ({home.content_type or 'unknown'})")
            # robots.txt is still readable on most bot-walled stores, so report what we can.
            record.update(self._empty_sections(record))
            record["aiCrawlerAccess"] = await self._ai_access(origin_of(store_url))
            record["botFirewall"] = await self._bot_firewall(origin_of(store_url))
            record.update(self._unscored())
            record["priorityFixes"] = self._priority_fixes(record)
            record["leadQuality"] = {
                "tier": "C",
                "score": 25,
                "reasons": [f"Not auditable: {record['errors'][0]}"],
            }
            return record

        # Follow the store's own canonical host (www vs apex) for every later request.
        base = origin_of(record["finalUrl"])

        product_cfg_count = int(self.cfg.get("checkProductsCount", 10) or 0)
        product_sample = max(0, min(product_cfg_count, PRODUCT_PAGE_HARD_CAP))

        home_page = analyze_page(home.text, record["finalUrl"])
        soup: BeautifulSoup = home_page.pop("soup")
        home_jsonld = analyze_json_ld(soup)

        shopify = await self._shopify_profile(base, home, soup, product_sample)
        record["shopify"] = shopify

        record["homepage"] = home_page
        record["homepageJsonLd"] = home_jsonld

        record["aiCrawlerAccess"] = await self._ai_access(
            base, self._sample_paths(record["finalUrl"])
        )
        record["botFirewall"] = await self._bot_firewall(record["finalUrl"])
        if self.cfg.get("checkDiscoveryFiles", True):
            record["discoveryFiles"] = await self._discovery_files(base)
        else:
            record["discoveryFiles"] = {"enabled": False, "files": {}, "verdict": "not checked",
                                        "checkedUrls": []}

        product_pages = await self._sample_product_pages(shopify, product_sample)
        record["productPages"] = product_pages
        record["productDataTruth"] = self._product_truth(shopify, product_pages)

        if self.cfg.get("extractContact", True):
            record["contact"] = await self._contact(base, soup, record["finalUrl"])

        record["priorityFixes"] = []
        record.update(self._score(record, home_page))
        record["priorityFixes"] = self._priority_fixes(record)
        record["leadQuality"] = self._lead_quality(record)

        if record["errors"]:
            record["status"] = "partial" if record["shopify"].get("isShopify") else "ok"
        return record

    # -- Shopify ----------------------------------------------------------- #

    async def _shopify_profile(
        self,
        base: str,
        home: FetchResult,
        soup: BeautifulSoup,
        product_sample: int,
    ) -> dict[str, Any]:
        headers = home.headers
        html = home.text.lower()
        signals: list[str] = []

        if headers.get("x-shopid") or headers.get("x-shopify-stage"):
            signals.append("x-shopid/x-shopify-stage header")
        if "cdn.shopify.com" in html:
            signals.append("cdn.shopify.com asset")
        if "shopify-section" in html:
            signals.append("shopify-section markup")
        if "shopify.theme" in html or "shopify.routes" in html:
            signals.append("Shopify.theme JS global")
        if "myshopify.com" in html:
            signals.append("myshopify.com reference")
        if "__st" in headers.get("set-cookie", ""):
            signals.append("_shopify_s analytics cookie")

        shop: dict[str, Any] = {
            "isShopify": len(signals) >= 1,
            "confidence": "high" if len(signals) >= 2 else ("medium" if signals else "low"),
            "signals": signals,
            "name": "",
            "domain": "",
            "currency": "",
            "productCountSampled": 0,
            "productCountEstimate": None,
            "countBasis": None,
            "feedAvailable": False,
            "feedEndpoint": f"{base}/products.json",
            "priceMin": None,
            "priceMax": None,
            "priceMedian": None,
            "priceBasis": None,
            "availableCount": 0,
            "products": [],
        }

        meta = await self.fetcher.get(f"{base}/meta.json", max_bytes=200_000)
        if meta.ok and meta.text.strip().startswith("{"):
            try:
                data = json.loads(meta.text)
                shop["name"] = truncate(data.get("name"), 160)
                shop["domain"] = truncate(data.get("domain") or data.get("myshopify_domain"), 160)
                shop["isShopify"] = True
                shop["signals"].append("/meta.json answered")
            except (json.JSONDecodeError, ValueError):
                pass

        limit = max(1, product_sample)
        products = await self.fetcher.get(
            f"{base}/products.json?limit={min(max(limit, 1), 250)}", max_bytes=4_000_000
        )
        if products.ok:
            try:
                payload = json.loads(products.text)
                items = payload.get("products", []) if isinstance(payload, dict) else []
            except (json.JSONDecodeError, ValueError):
                items = []
                self._note(shop, "products.json returned invalid JSON")
            if items:
                shop["isShopify"] = True
                shop["feedAvailable"] = True
                if "products.json endpoint open" not in shop["signals"]:
                    shop["signals"].append("products.json endpoint open")
                shop["productCountSampled"] = len(items)
                shop["availableCount"] = sum(1 for p in items if product_is_available(p))

                prices: list[float] = []
                for product in items:
                    variants = [v for v in product.get("variants", []) if isinstance(v, dict)]
                    product_prices = []
                    for variant in variants:
                        try:
                            product_prices.append(float(variant.get("price")))
                        except (TypeError, ValueError):
                            continue
                    prices.extend(product_prices)
                    shop["products"].append(
                        {
                            "title": truncate(product.get("title"), 140),
                            "handle": product.get("handle"),
                            "url": f"{base}/products/{product.get('handle')}" if product.get("handle") else None,
                            "variants": len(variants),
                            "variantCount": len(variants),
                            "variantPrices": sorted({round(p, 2) for p in product_prices}),
                            "price": min(product_prices) if product_prices else None,
                            "available": product_is_available(product),
                            "productType": truncate(product.get("product_type"), 80),
                            "images": len(product.get("images") or []),
                            "tags": product.get("tags", [])[:8] if isinstance(product.get("tags"), list) else [],
                        }
                    )

                if prices:
                    shop["priceMin"] = round(min(prices), 2)
                    shop["priceMax"] = round(max(prices), 2)
                    shop["priceMedian"] = round(statistics.median(prices), 2)
                    shop["priceBasis"] = f"sampled {len(items)} product(s){' of ~' + str(shop['productCountEstimate']) if shop.get('productCountEstimate') else ''}"

                if len(items) < limit:
                    shop["productCountEstimate"] = len(items)
                    shop["countBasis"] = "products.json (complete page returned)"
                else:
                    shop["countBasis"] = "products.json page cap reached; sitemap used below"

        if shop["productCountEstimate"] is None:
            estimate, basis = await self._count_via_sitemap(base)
            if estimate is not None:
                shop["productCountEstimate"] = estimate
                shop["countBasis"] = basis

        if not shop["currency"]:
            cart = await self.fetcher.get(f"{base}/cart.js", max_bytes=100_000)
            if cart.ok:
                try:
                    shop["currency"] = truncate(json.loads(cart.text).get("currency"), 10)
                except (json.JSONDecodeError, ValueError, AttributeError):
                    pass

        if not shop["isShopify"]:
            shop["confidence"] = "high"  # confidently not Shopify: three independent checks failed
        return shop

    @staticmethod
    def _note(container: dict[str, Any], message: str) -> None:
        container.setdefault("notes", [])
        if message not in container["notes"]:
            container["notes"].append(message)

    async def _count_via_sitemap(self, base: str) -> tuple[int | None, str | None]:
        index = await self.fetcher.get(f"{base}/sitemap.xml", max_bytes=1_500_000)
        if not index.ok or "<" not in index.text:
            return None, None
        product_maps = re.findall(r"<loc>\s*([^<\s]*sitemap_products[^<\s]*)\s*</loc>", index.text, re.I)
        if not product_maps:
            return None, "sitemap present but no product sitemap"
        total = 0
        for map_url in product_maps[:5]:
            child = await self.fetcher.get(map_url, max_bytes=3_000_000)
            if child.ok:
                total += len(re.findall(r"<loc>\s*[^<\s]*?/products/[^<\s]*</loc>", child.text, re.I))
        if total:
            return total, f"sitemap product URLs ({len(product_maps[:5])} sitemap file(s))"
        return None, "product sitemap had no /products/ URLs"

    # -- AI crawler access -------------------------------------------------- #

    @staticmethod
    def _sample_paths(final_url: str) -> tuple[str, ...]:
        paths = ["/", urlparse(final_url).path or "/", "/products/", "/blog/"]
        return tuple(dict.fromkeys(paths))

    async def _ai_access(self, base: str,
                         paths: tuple[str, ...] = CONTENT_PATH_SAMPLES) -> dict[str, Any]:
        robots = await self.fetcher.get(f"{base}/robots.txt", max_bytes=500_000)
        result: dict[str, Any] = {
            "robotsTxtFound": robots.ok and "text" in robots.content_type.lower(),
            "robotsStatus": robots.status,
            "robotsBytes": robots.bytes,
            "sitemapDeclared": [],
            "bots": {},
            "botsChecked": len(AI_BOTS),
            "answerBotsChecked": len(ANSWER_BOTS),
            "trainingBotsChecked": len(TRAINING_BOTS),
            "sampledPaths": list(paths),
            "blockedCount": 0,
            "blocked": [],
            "partiallyBlocked": [],
            "blockedTraining": [],
            "trainingNote": "Training-crawler blocks are a publisher choice and are never scored as an error.",
        }
        if not result["robotsTxtFound"]:
            for bot, meta in AI_BOTS.items():
                result["bots"][bot] = {
                    "status": "not-specified",
                    "role": meta["role"],
                    "vendor": meta["vendor"],
                    "blocked": False,
                    "blockedPaths": [],
                    "matchedRule": None,
                    "namedInRobotsTxt": False,
                    "rules": [],
                }
            return result

        groups, sitemaps = parse_robots(robots.text)
        result["sitemapDeclared"] = sitemaps[:5]
        for bot in AI_BOTS:
            info = bot_access(groups, bot, paths)
            result["bots"][bot] = info
            if AI_BOTS[bot]["role"] == "answer":
                if info["status"] == "blocked":
                    result["blocked"].append(bot)
                elif info["status"] == "partially-blocked":
                    result["partiallyBlocked"].append(bot)
            elif info["blocked"]:
                result["blockedTraining"].append(bot)
        result["blockedCount"] = len(result["blocked"])
        return result

    async def _bot_firewall(self, url: str) -> dict[str, Any]:
        """Fetch the audited page as answer-engine crawlers: robots.txt is not the whole story."""
        result: dict[str, Any] = {"probes": [], "blocked": [], "served": [], "verdict": "not-probed"}
        if not self.cfg.get("probeBotFirewall", True):
            result["verdict"] = "disabled"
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
            entry = {"bot": bot, "status": probe.status, "verdict": state}
            result["probes"].append(entry)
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

    # -- Discovery files ---------------------------------------------------- #

    async def _discovery_files(self, base: str) -> dict[str, Any]:
        files: dict[str, Any] = {}
        checked: list[str] = []
        for name in ("llms.txt", "llms-full.txt"):
            target = f"{base}/{name}"
            checked.append(target)
            fetch = await self.fetcher.get(target, max_bytes=600_000)
            files[name] = analyze_llms_file(fetch, name)

        primary = files["llms.txt"]
        full = files["llms-full.txt"]
        if primary.get("soft404"):
            verdict = "soft-404"
        elif primary.get("exists") and primary.get("verdict") == "valid":
            verdict = "valid" if full.get("exists") else "valid (no llms-full.txt)"
        elif primary.get("exists"):
            verdict = "present with issues"
        else:
            verdict = primary.get("verdict", "missing")
        return {"enabled": True, "files": files, "verdict": verdict, "checkedUrls": checked}

    # -- Product pages ------------------------------------------------------ #

    async def _sample_product_pages(self, shop: dict[str, Any], sample_size: int) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "requested": sample_size,
            "sampled": 0,
            "pages": [],
            "withProductSchema": 0,
            "withOffer": 0,
            "withPrice": 0,
            "withAvailability": 0,
            "withAggregateRating": 0,
            "withBreadcrumb": 0,
            "withParseErrors": 0,
            "missingImageAlt": 0,
            "avgTitleLength": None,
            "avgDescriptionLength": None,
            "missingFields": {},
        }
        urls = [p for p in shop.get("products", []) if p.get("url")][:sample_size]
        if not urls:
            return summary

        title_lengths: list[int] = []
        desc_lengths: list[int] = []
        missing_counter: dict[str, int] = {}

        for target in urls:
            url = target["url"]
            page = await self.fetcher.get(url)
            if not page.ok or not page.is_html:
                summary["pages"].append({"url": url, "status": page.status, "error": page.error})
                continue
            parsed = analyze_page(page.text, page.final_url or url)
            soup = parsed.pop("soup")
            ld = analyze_json_ld(soup)
            schema = product_schema_values(soup)
            findings = page_score_findings(parsed)

            summary["sampled"] += 1
            title_lengths.append(parsed["titleLength"])
            desc_lengths.append(parsed["metaDescriptionLength"])
            if parsed["imagesMissingAlt"]:
                summary["missingImageAlt"] += 1
            if ld["hasProduct"]:
                summary["withProductSchema"] += 1
            if ld["hasOffer"]:
                summary["withOffer"] += 1
            if any(d["hasPrice"] for d in ld["productDetails"]):
                summary["withPrice"] += 1
            if schema.get("availability"):
                summary["withAvailability"] += 1
            if ld["hasAggregateRating"]:
                summary["withAggregateRating"] += 1
            if ld["hasBreadcrumbList"]:
                summary["withBreadcrumb"] += 1
            if ld["parseErrors"]:
                summary["withParseErrors"] += 1
            for detail in ld["productDetails"]:
                for field in detail["missing"]:
                    missing_counter[field] = missing_counter.get(field, 0) + 1

            summary["pages"].append(
                {
                    "url": url,
                    "status": page.status,
                    "titleLength": parsed["titleLength"],
                    "metaDescriptionLength": parsed["metaDescriptionLength"],
                    "h1Count": parsed["h1Count"],
                    "images": parsed["images"],
                    "imagesMissingAlt": parsed["imagesMissingAlt"],
                    "jsonLdTypes": list(ld["types"].keys())[:10],
                    "hasProductSchema": ld["hasProduct"],
                    "hasOffer": ld["hasOffer"],
                    "hasPrice": any(d["hasPrice"] for d in ld["productDetails"]),
                    "hasAvailability": bool(schema.get("availability")),
                    "hasAggregateRating": ld["hasAggregateRating"],
                    "schemaPrice": schema.get("price"),
                    "schemaAvailability": schema.get("availability") or None,
                    "name": target.get("title") or schema.get("name") or "",
                    "handle": target.get("handle") or urlparse(url).path.rsplit("/", 1)[-1],
                    "pageFound": True,
                    "pageUrl": page.final_url or url,
                    "feedPrice": target.get("price"),
                    "feedAvailable": target.get("available"),
                    "variantPrices": target.get("variantPrices") or [],
                    "variantCount": target.get("variantCount"),
                    "hasBreadcrumbList": ld["hasBreadcrumbList"],
                    "productSchemaMissing": ld["productDetails"][0]["missing"] if ld["productDetails"] else [],
                    "findings": [f["issue"] for f in findings][:6],
                }
            )

        if summary["sampled"]:
            summary["avgTitleLength"] = round(statistics.mean(title_lengths), 1)
            summary["avgDescriptionLength"] = round(statistics.mean(desc_lengths), 1)
        summary["missingFields"] = dict(sorted(missing_counter.items(), key=lambda kv: -kv[1]))
        return summary

    # -- Product data truth ------------------------------------------------

    def _product_truth(self, shop: dict[str, Any], product_pages: dict[str, Any]) -> dict[str, Any]:
        """Feed vs markup: does the JSON-LD say the same price and stock the store sells at?"""
        pages = [p for p in product_pages.get("pages", []) if p.get("pageFound")]
        truth: dict[str, Any] = {
            "applicable": False,
            "feedEndpoint": shop.get("feedEndpoint"),
            "feedAvailable": bool(shop.get("feedAvailable")),
            "comparedProducts": 0,
            "priceMismatches": 0,
            "stockMismatches": 0,
            "mismatches": [],
            "verdict": "not-applicable",
            "note": "",
        }
        if not shop.get("isShopify"):
            truth["note"] = ("Not a Shopify store, so there is no public product feed to hold the markup against. "
                             "The JSON-LD checks above still apply.")
            return truth
        truth["applicable"] = True
        if not shop.get("feedAvailable"):
            truth["verdict"] = "feed-unavailable"
            truth["note"] = ("/products.json did not return a product feed (closed theme, app or firewall), so the "
                             "markup price and stock could not be verified against the catalogue.")
            return truth
        if not pages:
            truth["verdict"] = "not-checked"
            truth["note"] = "No product page was sampled, so nothing could be compared; raise checkProductsCount."
            return truth

        result = compare_product_truth(pages)
        mismatches = result["mismatches"]
        truth.update({
            "comparedProducts": result["checked"],
            "priceMismatches": sum(1 for m in mismatches if m["kind"] == "price"),
            "stockMismatches": sum(1 for m in mismatches if m["kind"] == "stock"),
            "mismatches": mismatches,
            "verdict": result["verdict"],
        })
        if result["verdict"] == "match":
            truth["note"] = (f"{result['checked']} compared product(s): the JSON-LD price and stock agree with "
                             "/products.json.")
        elif result["verdict"] == "mismatch":
            truth["note"] = (f"{len(mismatches)} disagreement(s) across {result['checked']} compared product(s). The feed "
                             "is what the store actually sells at, so the markup is what search and AI answers see wrong.")
        elif result["verdict"] == "no-markup-price":
            truth["note"] = "Product pages carried no schema price, so there was nothing to compare with the feed."
        else:
            truth["note"] = "No sampled product carried both a feed price and a markup price."
        return truth

    # -- Contact ------------------------------------------------------------ #

    async def _contact(self, base: str, soup: BeautifulSoup, home_url: str) -> dict[str, Any]:
        emails = extract_emails("", soup, home_url)
        socials = extract_socials(soup, home_url)

        contact_page_url = ""
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]
            label = text_of(anchor).lower()
            if "contact" in href.lower() or "contact" in label or "문의" in label:
                absolute = urljoin(home_url, href)
                if urlparse(absolute).netloc.lower().endswith(urlparse(base).netloc.lower()):
                    contact_page_url = absolute
                    break

        contact_checked = False
        if contact_page_url and len(emails) < 2:
            page = await self.fetcher.get(contact_page_url)
            contact_checked = True
            if page.ok and page.is_html:
                contact_soup = BeautifulSoup(page.text, "lxml")
                for email in extract_emails(page.text, contact_soup, page.final_url or contact_page_url):
                    if email not in emails:
                        emails.append(email)
                for platform, link in extract_socials(contact_soup, contact_page_url).items():
                    socials.setdefault(platform, link)

        store_domain = registrable_domain(urlparse(base).netloc)
        domain_mx = await check_mx(self.client, store_domain)
        email_mx: dict[str, Any] = {}
        mx_cache: dict[str, Any] = {store_domain: domain_mx}
        for email in emails[:3]:
            email_domain = email.split("@", 1)[-1]
            if email_domain not in mx_cache:
                mx_cache[email_domain] = await check_mx(self.client, email_domain)
            email_mx[email] = mx_cache[email_domain]

        deliverable = [e for e, mx in email_mx.items() if mx.get("hasMx")]
        return {
            "emails": emails,
            "deliverableEmails": deliverable,
            "bestEmail": (deliverable or emails or [None])[0],
            "mx": {"storeDomain": domain_mx, "byEmail": email_mx},
            "socials": socials,
            "contactPageUrl": contact_page_url or None,
            "contactPageFetched": contact_checked,
            "hasContactRoute": bool(deliverable or emails or socials),
        }

    # -- Scoring ------------------------------------------------------------ #

    def _empty_sections(self, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "shopify": {"isShopify": False, "confidence": "low", "signals": [], "productCountEstimate": None},
            "homepage": {"title": "", "titleLength": 0, "metaDescription": "", "metaDescriptionLength": 0,
                         "h1Count": 0, "images": 0, "imagesMissingAlt": 0, "imageAltMissingRate": 0.0,
                         "canonical": "", "noindex": False},
            "homepageJsonLd": {"blocks": 0, "hasProduct": False, "hasOffer": False,
                               "hasAggregateRating": False, "hasBreadcrumbList": False, "types": {},
                               "parseErrors": []},
            "aiCrawlerAccess": {"robotsTxtFound": False, "botsChecked": len(AI_BOTS),
                                "answerBotsChecked": len(ANSWER_BOTS), "trainingBotsChecked": len(TRAINING_BOTS),
                                "bots": {b: {"status": "not-specified", "role": m["role"], "vendor": m["vendor"],
                                             "blocked": False, "blockedPaths": []}
                                         for b, m in AI_BOTS.items()},
                                "blockedCount": 0, "blocked": [], "partiallyBlocked": [], "blockedTraining": []},
            "botFirewall": {"probes": [], "blocked": [], "served": [], "verdict": "not-probed"},
            "discoveryFiles": {"enabled": False, "files": {}, "verdict": "not checked"},
            "productPages": {"requested": 0, "sampled": 0, "pages": [], "withProductSchema": 0,
                             "withOffer": 0, "withPrice": 0, "withAvailability": 0, "withAggregateRating": 0,
                             "withBreadcrumb": 0, "withParseErrors": 0, "missingFields": {}},
            "productDataTruth": {"applicable": False, "feedAvailable": False, "comparedProducts": 0,
                                 "priceMismatches": 0, "stockMismatches": 0, "mismatches": [],
                                 "verdict": "not-checked",
                                 "note": "The store could not be fetched, so no product page was read."},
            "contact": {"emails": [], "deliverableEmails": [], "bestEmail": None, "socials": {},
                        "hasContactRoute": False, "mx": {"storeDomain": {"hasMx": None}}},
        }

    def _score(self, record: dict[str, Any], home_page: dict[str, Any]) -> dict[str, Any]:
        shop = record.get("shopify") or {}
        home_ld = record.get("homepageJsonLd") or {}
        products = record.get("productPages") or {}
        ai = record.get("aiCrawlerAccess") or {}
        contact = record.get("contact") or {}

        sampled = products.get("sampled") or 0
        breakdown: dict[str, Any] = {}

        # 1) AI crawler access — 20 points
        bots = ai.get("bots") or {}
        per_bot = 20.0 / len(ANSWER_BOTS)
        ai_points = 0.0
        for bot in ANSWER_BOTS:
            info = bots.get(bot) or {}
            status = info.get("status")
            if status in ("allowed", "allowed-by-wildcard", "not-specified"):
                ai_points += per_bot
            elif status == "partially-blocked":
                ai_points += per_bot * 0.5   # the open pages can still be cited
            # fully blocked = 0: the crawler cannot read the store at all
        if not ai.get("robotsTxtFound"):
            ai_points = 20.0  # no robots.txt means nothing is blocked
        firewall = record.get("botFirewall") or {}
        probes = firewall.get("probes") or []
        blocked_probes = len(firewall.get("blocked") or [])
        if probes and blocked_probes:
            # robots.txt may allow the crawler while the edge refuses it; pay for it.
            ai_points *= max(0.0, 1 - blocked_probes / len(probes))
        breakdown["aiCrawlerAccess"] = {
            "points": round(min(20.0, ai_points), 1), "max": 20,
            "answerBots": len(ANSWER_BOTS), "trainingBots": len(TRAINING_BOTS),
            "blockedAnswerBots": ai.get("blocked") or [],
            "partiallyBlockedAnswerBots": ai.get("partiallyBlocked") or [],
            "blockedTrainingBots": ai.get("blockedTraining") or [],
            "firewallVerdict": firewall.get("verdict"),
            "note": "The 9 answer crawlers share 20 points (partially blocked = half, firewall-blocked scales the "
                    "total down); the 6 training crawlers are reported but never scored.",
        }

        # 2) Structured data — 25 points
        has_product_schema = home_ld.get("hasProduct") or (sampled and products.get("withProductSchema"))
        schema_points = 8 if has_product_schema else 0
        ratio_price = (products.get("withPrice") or 0) / sampled if sampled else 0
        ratio_rating = (products.get("withAggregateRating") or 0) / sampled if sampled else 0
        ratio_breadcrumb = (products.get("withBreadcrumb") or 0) / sampled if sampled else 0
        schema_points += 5 * (1 if (not sampled and home_ld.get("hasOffer")) else ratio_price)
        schema_points += 4 * (1 if (not sampled and home_ld.get("hasAggregateRating")) else ratio_rating)
        schema_points += 3 * (1 if (not sampled and home_ld.get("hasBreadcrumbList")) else ratio_breadcrumb)
        parse_errors = len(home_ld.get("parseErrors") or []) + int(products.get("withParseErrors") or 0)
        has_any_markup = bool(home_ld.get("blocks")) or bool(products.get("withProductSchema"))
        schema_points += 5 if parse_errors == 0 and has_any_markup else 0
        truth = record.get("productDataTruth") or {}
        compared = int(truth.get("comparedProducts") or 0)
        mismatches = len(truth.get("mismatches") or [])
        if compared and mismatches:
            # Wrong price or stock in the markup is a correctness problem, not a style one.
            schema_points *= 1 - min(0.3, 0.3 * mismatches / compared)
        breakdown["structuredData"] = {
            "points": round(schema_points, 1), "max": 25,
            "note": "Product schema 8, price 5, rating 4, breadcrumb 3, parse clean 5, minus up to 30% when the "
                    "markup disagrees with the store feed.",
            "feedMismatches": mismatches, "productsCompared": compared,
        }

        # 3) On-page meta — 20 points
        meta_points = 0.0
        page_ok = bool(home_page) and bool(home_page.get("title"))
        if page_ok:
            tlen = home_page.get("titleLength", 0)
            meta_points += 8 if 15 <= tlen <= 60 else 5
        dlen = home_page.get("metaDescriptionLength", 0) if home_page else 0
        if dlen:
            meta_points += 7 if 50 <= dlen <= 160 else 4
        h1 = home_page.get("h1Count", 0) if home_page else 0
        meta_points += 5 if h1 == 1 else (2 if h1 > 1 else 0)
        if not home_page:
            meta_points = 0.0
        breakdown["onPageMeta"] = {"points": round(meta_points, 1), "max": 20,
                                   "note": "Title 8, meta description 7, single H1 5."}

        # 4) Image alt coverage — 10 points
        if home_page and home_page.get("images"):
            missing_rate = home_page.get("imageAltMissingRate", 0) or 0
            alt_points = max(0.0, 10.0 * (1 - missing_rate / 100.0))
        elif home_page:
            alt_points = 10.0
        else:
            alt_points = 0.0
        breakdown["imageAltText"] = {"points": round(alt_points, 1), "max": 10,
                                     "note": "100% alt coverage = 10 points."}

        # 5) Technical — 10 points
        tech_points = 0.0
        tech_points += 3 if record.get("https") else 0
        tech_points += 4 if (home_page and home_page.get("canonical")) else 0
        tech_points += 3 if ai.get("robotsTxtFound") else 0
        breakdown["technical"] = {"points": round(tech_points, 1), "max": 10,
                                  "note": "HTTPS 3, canonical 4, robots.txt present 3."}

        # 6) Contactability — 15 points
        contact_points = 0.0
        mx = contact.get("mx") or {}
        domain_mx = (mx.get("storeDomain") or {}).get("hasMx")
        if contact.get("emails"):
            contact_points += 7
        if contact.get("deliverableEmails"):
            contact_points += 5
        elif domain_mx is False:
            contact_points += 0
        elif domain_mx is None:
            contact_points += 2
        if contact.get("socials"):
            contact_points += 3
        breakdown["contactability"] = {"points": round(contact_points, 1), "max": 15,
                                       "note": "Email 7, verified MX 5, social profile 3."}

        total = sum(v["points"] for v in breakdown.values())
        score = int(round(max(0.0, min(100.0, total))))
        grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D" if score >= 30 else "F"
        return {
            "seoScore": score,
            "seoGrade": grade,
            "scoreBreakdown": breakdown,
            "scoreMeaning": "What the store already does well for Google and AI answer engines. Higher is better; "
                            "the money is in the fixes below.",
        }

    def _unscored(self) -> dict[str, Any]:
        return {
            "seoScore": None,
            "seoGrade": "n/a",
            "scoreBreakdown": {},
            "scoreNote": "The store homepage could not be audited, so no score was produced. "
                         "robots.txt and AI crawler access are still reported.",
        }

    def _priority_fixes(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        fixes: list[dict[str, Any]] = []
        ai = record.get("aiCrawlerAccess") or {}
        home = record.get("homepage") or {}
        home_ld = record.get("homepageJsonLd") or {}
        products = record.get("productPages") or {}
        shop = record.get("shopify") or {}
        contact = record.get("contact") or {}
        sampled = products.get("sampled") or 0

        if record.get("status") == "error":
            # Nothing about the store itself could be measured; only access findings are real.
            error = (record.get("errors") or ["unknown error"])[0]
            fixes: list[dict[str, Any]] = [{
                "severity": "critical",
                "area": "access",
                "issue": f"Store could not be fetched: {error}",
                "why": "No page could be read, so nothing about the catalogue, schema or contact route could be checked.",
                "fix": "Open the store in a browser to confirm the URL and clear any bot wall, then re-audit.",
            }]
            for bot in ai.get("blocked") or []:
                fixes.append({
                    "severity": "critical",
                    "area": "ai-search",
                    "issue": f"{bot} is blocked in robots.txt",
                    "why": "AI answer engines and AI shopping assistants cannot read or cite the store at all.",
                    "fix": f"Remove the Disallow rule for {bot} (keep checkout/cart paths closed) and re-publish robots.txt.",
                })
            for index, fix in enumerate(fixes, start=1):
                fix["priority"] = index
            return fixes

        for bot in ai.get("blocked") or []:
            fixes.append(
                {
                    "severity": "critical",
                    "area": "ai-search",
                    "issue": f"{bot} is blocked in robots.txt",
                    "why": "AI answer engines and AI shopping assistants cannot read or cite the store at all.",
                    "fix": f"Remove the Disallow rule for {bot} (keep checkout/cart paths closed) and re-publish robots.txt.",
                }
            )

        if not ai.get("robotsTxtFound"):
            fixes.append(
                {
                    "severity": "low",
                    "area": "ai-search",
                    "issue": "No robots.txt",
                    "why": "Crawlers have no sitemap hint and no explicit permission for AI agents.",
                    "fix": "Publish a robots.txt that declares the sitemap and explicitly allows GPTBot, ClaudeBot, "
                           "PerplexityBot and OAI-SearchBot.",
                }
            )

        if not (home_ld.get("hasProduct") or products.get("withProductSchema")):
            fixes.append(
                {
                    "severity": "critical",
                    "area": "structured-data",
                    "issue": "No Product schema (JSON-LD) on product pages",
                    "why": "Without Product/Offer markup, Google Shopping surfaces and AI assistants cannot read "
                           "price, stock or variants, so the products are rarely cited or shown as rich results.",
                    "fix": "Emit Product JSON-LD per product: name, image, description, brand, sku, offers "
                           "(price, priceCurrency, availability, url) and aggregateRating when reviews exist.",
                }
            )
        elif sampled and products.get("withProductSchema", 0) < sampled:
            missing = sampled - int(products.get("withProductSchema", 0))
            fixes.append(
                {
                    "severity": "high",
                    "area": "structured-data",
                    "issue": f"{missing} of {sampled} sampled product pages have no Product schema",
                    "why": "Inconsistent markup means only part of the catalogue is eligible for rich results.",
                    "fix": "Move the product schema into the product template so every product page emits it.",
                }
            )

        if sampled and products.get("withPrice", 0) < sampled:
            fixes.append(
                {
                    "severity": "high",
                    "area": "structured-data",
                    "issue": "Offer price/priceCurrency missing in product markup",
                    "why": "Price is the field AI shopping answers and Google use to compare products.",
                    "fix": "Add offers.price and offers.priceCurrency (and availability) inside each Product node.",
                }
            )

        if not (sampled and products.get("withAggregateRating")) and not home_ld.get("hasAggregateRating"):
            fixes.append(
                {
                    "severity": "medium",
                    "area": "structured-data",
                    "issue": "No AggregateRating in structured data",
                    "why": "Star ratings are the single biggest click-through booster in shopping results.",
                    "fix": "Expose real review counts and ratings as aggregateRating (only if reviews are shown on-page).",
                }
            )

        if not (home_ld.get("hasBreadcrumbList") or (sampled and products.get("withBreadcrumb"))):
            fixes.append(
                {
                    "severity": "medium",
                    "area": "structured-data",
                    "issue": "No BreadcrumbList markup",
                    "why": "Breadcrumbs give AI crawlers the category path that product recommendations depend on.",
                    "fix": "Add BreadcrumbList JSON-LD to collection and product templates.",
                }
            )

        for error in (home_ld.get("parseErrors") or [])[:2]:
            fixes.append(
                {
                    "severity": "high",
                    "area": "structured-data",
                    "issue": f"Broken JSON-LD on the homepage: {error}",
                    "why": "A single invalid block can kill all structured data on the page.",
                    "fix": "Validate the JSON-LD block (trailing comma, quoting) and re-test with the Rich Results Test.",
                }
            )

        broken_pages = int(products.get("withParseErrors") or 0)
        if broken_pages:
            fixes.append(
                {
                    "severity": "high",
                    "area": "structured-data",
                    "issue": f"Invalid JSON-LD on {broken_pages} of {sampled} sampled product pages",
                    "why": "Invalid markup is ignored entirely by Google and AI crawlers, even if the page renders fine.",
                    "fix": "Validate the product JSON-LD template and re-test one product URL with the Rich Results Test.",
                }
            )

        for finding in page_score_findings(home) if home else []:
            fixes.append(
                {
                    "severity": finding["severity"],
                    "area": finding["area"],
                    "issue": f"Homepage: {finding['issue']}",
                    "why": "The homepage sets the pattern for how the whole store is described to search and AI.",
                    "fix": {
                        "meta": "Rewrite the title/meta description with the primary keyword and a clear reason to click.",
                        "content": "Use exactly one descriptive H1 and structure sections with H2s.",
                        "images": "Add descriptive alt text to every product and section image.",
                        "technical": "Set a self-referencing canonical URL and make sure the page is indexable.",
                    }.get(finding["area"], "Fix as reported and re-audit."),
                }
            )

        if shop.get("isShopify") and shop.get("productCountEstimate") in (None, 0):
            fixes.append(
                {
                    "severity": "medium",
                    "area": "indexing",
                    "issue": "Product count could not be confirmed (empty catalogue or blocked endpoints)",
                    "why": "An empty or hidden catalogue is invisible to search and AI; also a red flag for outreach.",
                    "fix": "Confirm products are published and that /products.json and the product sitemap are reachable.",
                }
            )

        if not contact.get("hasContactRoute"):
            fixes.append(
                {
                    "severity": "low",
                    "area": "trust",
                    "issue": "No reachable email or social profile found",
                    "why": "Buyers and AI assistants both look for a visible contact route when judging a store.",
                    "fix": "Add a contact page with a real email address and link the social profiles in the footer.",
                }
            )
        elif contact.get("emails") and (contact.get("mx", {}).get("storeDomain", {}) or {}).get("hasMx") is False:
            fixes.append(
                {
                    "severity": "high",
                    "area": "trust",
                    "issue": "The store domain has no MX record",
                    "why": "Mail to the published address bounces, so enquiries are silently lost.",
                    "fix": "Set up mail hosting (or a forwarding MX) for the store domain and re-test.",
                }
            )

        for bot in ai.get("partiallyBlocked") or []:
            info = (ai.get("bots") or {}).get(bot) or {}
            fixes.append(
                {
                    "severity": "high",
                    "area": "ai-search",
                    "issue": f"{bot} is blocked on some content paths",
                    "why": "robots.txt names the crawler but closes paths it needs: "
                           + ", ".join(info.get("blockedPaths") or [])
                           + ". Product and blog pages are exactly what AI answers quote.",
                    "fix": f"Narrow the Disallow rules that hit {bot} to the paths that must stay private "
                           "(cart, checkout, account) and leave the catalogue open.",
                }
            )

        firewall = record.get("botFirewall") or {}
        for probe in firewall.get("blocked") or []:
            fixes.append(
                {
                    "severity": "critical",
                    "area": "ai-search",
                    "issue": f"The bot firewall refuses {probe['bot']} with HTTP {probe['status']}",
                    "why": "robots.txt is not the whole story: the edge answered the crawler with an error, so the "
                           "store stays invisible in that assistant even though the rules allow it.",
                    "fix": "Allow the listed user agents at the CDN or bot-management layer, or serve them a "
                           "server-rendered version instead of a challenge page.",
                }
            )

        if ai.get("blockedTraining"):
            fixes.append(
                {
                    "severity": "info",
                    "area": "ai-search",
                    "issue": "Training crawlers are blocked (publisher choice, not an error)",
                    "why": "Blocked: " + ", ".join(ai.get("blockedTraining") or [])
                           + ". These bots build model training corpora; blocking them does not stop citations "
                             "and is never scored as a fault here.",
                    "fix": "No change needed unless the store wants its product data in model training data.",
                }
            )

        discovery = record.get("discoveryFiles") or {}
        if discovery.get("enabled"):
            files = discovery.get("files") or {}
            primary = files.get("llms.txt") or {}
            if primary.get("soft404"):
                fixes.append(
                    {
                        "severity": "medium",
                        "area": "discovery",
                        "issue": "The server answers /llms.txt with an HTML page (soft 404)",
                        "why": "Assistants that look for llms.txt get the theme instead of a summary, so they ignore it.",
                        "fix": "Publish a real /llms.txt text file (200, text/plain) or return 404 for it.",
                    }
                )
            elif not primary.get("exists"):
                fixes.append(
                    {
                        "severity": "medium",
                        "area": "discovery",
                        "issue": "No /llms.txt",
                        "why": "llms.txt is the convention that tells AI assistants what the store sells and which "
                               "collections matter, in one cheap request.",
                        "fix": "Publish /llms.txt: '# <Store name>', one summary paragraph, then markdown links "
                               "to the top collections and product pages under ## headings.",
                    }
                )
            elif primary.get("issues"):
                fixes.append(
                    {
                        "severity": "low",
                        "area": "discovery",
                        "issue": "llms.txt is present but malformed",
                        "why": "; ".join(primary.get("issues") or []),
                        "fix": "Start with '# <Store name>', add a short summary block, then one markdown link per "
                               "key page grouped under ## sections.",
                    }
                )
            full = files.get("llms-full.txt") or {}
            if primary.get("exists") and not full.get("exists"):
                fixes.append(
                    {
                        "severity": "low",
                        "area": "discovery",
                        "issue": "No /llms-full.txt",
                        "why": "The full variant lets an assistant read the store context in one request.",
                        "fix": "Add /llms-full.txt with the text of the key pages and link it from llms.txt.",
                    }
                )

        truth = record.get("productDataTruth") or {}
        for mismatch in (truth.get("mismatches") or [])[:3]:
            fixes.append(
                {
                    "severity": "critical",
                    "area": "product-data",
                    "issue": f"Markup disagrees with the store feed ({mismatch['kind']})",
                    "why": f"/products/{mismatch['handle']}: the feed says {mismatch['feed']}, the JSON-LD says "
                           f"{mismatch['schema']}. Search and AI answers quote the markup, so buyers see the wrong "
                           "price or stock.",
                    "fix": "Emit the price and availability of the selected variant from the product object instead "
                           "of a hard-coded or first-variant value, then re-audit.",
                }
            )
        if truth.get("feedAvailable") and not truth.get("comparedProducts") and truth.get("applicable"):
            fixes.append(
                {
                    "severity": "medium",
                    "area": "product-data",
                    "issue": "Markup price could not be compared with the store feed",
                    "why": "Sampled product pages carried no offers.price, so search and AI cannot quote a price.",
                    "fix": "Add offers.price and offers.priceCurrency inside each Product node.",
                }
            )

        if sampled and products.get("withAvailability", 0) < sampled:
            fixes.append(
                {
                    "severity": "medium",
                    "area": "structured-data",
                    "issue": f"Offer availability missing on {sampled - int(products.get('withAvailability', 0))} of {sampled} product pages",
                    "why": "Without availability, assistants cannot tell a sold-out item from a buyable one and tend "
                           "to skip the product.",
                    "fix": "Add offers.availability using schema.org values "
                           "(https://schema.org/InStock / OutOfStock / PreOrder).",
                }
            )

        order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
        fixes.sort(key=lambda f: order.get(f["severity"], 9))
        for index, fix in enumerate(fixes, start=1):
            fix["priority"] = index
        return fixes

    def _lead_quality(self, record: dict[str, Any]) -> dict[str, Any]:
        shop = record.get("shopify") or {}
        contact = record.get("contact") or {}
        score = record.get("seoScore", 0)
        estimate = shop.get("productCountEstimate")
        reachable = bool(contact.get("deliverableEmails") or contact.get("emails") or contact.get("socials"))

        reasons: list[str] = []
        tier = "C"

        if not shop.get("isShopify"):
            reasons.append("Not detected as a Shopify store")
        if estimate is not None:
            reasons.append(f"{estimate} products indexed")
        if contact.get("deliverableEmails"):
            reasons.append(f"Verified inbox: {contact['deliverableEmails'][0]}")
        elif contact.get("emails"):
            reasons.append(f"Email found but MX unconfirmed: {contact['emails'][0]}")
        elif contact.get("socials"):
            reasons.append("Only social channels found")
        else:
            reasons.append("No contact route found")
        reasons.append(f"SEO score {score}/100")

        if shop.get("isShopify") and reachable:
            if (estimate or 0) >= 10 and score < 80:
                tier = "A"
                reasons.append("Enough catalogue to pay for a fix, measurable headroom, and a direct inbox")
            elif (estimate or 0) >= 3:
                tier = "B"
                reasons.append("Small but real catalogue with a reachable owner")
            else:
                tier = "B"
                reasons.append("Reachable Shopify store; catalogue size unclear")
        elif reachable:
            tier = "B"
            reasons.append("Reachable site, Shopify status unclear")
        else:
            tier = "C"
            reasons.append("No outreach route")

        return {"tier": tier, "score": {"A": 90, "B": 60, "C": 25}[tier], "reasons": reasons}


# --------------------------------------------------------------------------- #
# Input handling & entrypoint
# --------------------------------------------------------------------------- #


async def load_input() -> dict[str, Any]:
    """Apify input, or a local file / JSON string for `python -m src.main` runs."""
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
    """Charge a PPE event; returns False when the per-run budget is exhausted.

    Locally (and whenever the Actor is not on PPE pricing) the SDK only logs a
    warning, so local test runs behave exactly like a paid run minus billing.
    """
    try:
        result = await Actor.charge(event_name=event, idempotency_key=idempotency_key)
        if getattr(result, "event_charge_limit_reached", False):
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - never fail a run because of billing
        Actor.log.warning(f"Charge for '{event}' skipped: {exc}")
        return True


async def main() -> None:
    async with Actor:
        payload = await load_input()
        raw_urls = payload.get("storeUrls") or []
        if isinstance(raw_urls, str):
            raw_urls = [line.strip() for line in raw_urls.splitlines()]
        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
        urls = list(dict.fromkeys(urls))

        if not urls:
            await Actor.fail(status_message="No storeUrls provided.")
            return

        cfg = {
            "checkProductsCount": payload.get("checkProductsCount", 10),
            "extractContact": payload.get("extractContact", True),
            "checkDiscoveryFiles": payload.get("checkDiscoveryFiles", True),
            "probeBotFirewall": payload.get("probeBotFirewall", True),
            "egress": egress.read_config(payload),
        }
        gate: egress.EgressConfig = cfg["egress"]
        if gate.unblocker:
            await egress.resolve_proxy(gate, Actor, payload)
            if gate.proxy_url:
                Actor.log.info(f"Unblocker fallback: blocked pages only, budget {gate.budget_bytes} bytes")
            else:
                Actor.log.warning(f"Unblocker fallback requested but no proxy URL: {gate.last_error}")

        Actor.log.info(f"Auditing {len(urls)} store(s); product sample={cfg['checkProductsCount']}, "
                       f"contact={cfg['extractContact']}, discovery={cfg['checkDiscoveryFiles']}, "
                       f"firewall probe={cfg['probeBotFirewall']}")

        limits = httpx.Limits(max_connections=8, max_keepalive_connections=4)
        headers = {"User-Agent": BOT_USER_AGENT}
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_STORES)
        audited = 0
        stopped_early = False

        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            limits=limits,
            headers=headers,
        ) as client:
            fetcher = Fetcher(client)
            fetcher.attach_egress(gate)
            auditor = StoreAuditor(fetcher, client, cfg)

            async def run_one(url: str) -> None:
                nonlocal audited, stopped_early
                async with semaphore:
                    if stopped_early:
                        return
                    try:
                        record = await auditor.audit(url)
                    except Exception as exc:  # noqa: BLE001
                        Actor.log.exception(f"Audit failed for {url}")
                        record = {
                            "storeUrl": normalize_url(url),
                            "inputUrl": url,
                            "auditedAt": now_iso(),
                            "status": "error",
                            "errors": [f"{type(exc).__name__}: {truncate(exc, 200)}"],
                        }
                    await Actor.push_data(record)
                    audited += 1
                    Actor.log.info(
                        f"[{audited}/{len(urls)}] {record.get('storeUrl')} -> score {record.get('seoScore', 'n/a')}"
                    )
                    keep_going = True
                    if record.get("status") != "error":
                        keep_going = await charge(EVENT_STORE_AUDITED,
                                                  idempotency_key=f"store:{record.get('storeUrl')}")
                    else:
                        # Blocked / failed / unreachable store: reported, never charged.
                        Actor.log.info(
                            f"No charge for {record.get('storeUrl')} (status: {record.get('status')})"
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
            title="Shopify AI-search audit",
            subtitle=f"{audited} of {len(urls)} store(s) audited · {summary['generatedAt']}",
            summary=summary,
            notes=[gate.line() or "",
                   "Each store is scored on what an AI crawler can read: robots.txt, llms.txt, product schema, feed agreement and the bot firewall."],
            footer="Shopify SEO Audit · Apify Actor v" + ACTOR_VERSION,
        )
        report_html = report.render_html(
            title="Shopify AI-search audit",
            subtitle=f"{audited} of {len(urls)} store(s) audited",
            summary=summary,
            notes=[gate.line() or ""],
            footer="Shopify SEO Audit · Apify Actor v" + ACTOR_VERSION,
        )
        summary.update(await report.publish(Actor, report_md, report_html))
        await Actor.set_value("SUMMARY", summary)
        await egress.aclose()
        message = f"Audited {audited}/{len(urls)} store(s)."
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
