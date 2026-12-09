"""Fetch a URL and turn it into one link-preview record.

Pure HTTP + HTML parsing: no browser, no JavaScript, no third-party API and no
API key. Everything here is deterministic so a preview of the same page returns
the same fields on every run.

The module is import-safe without the Apify SDK, which keeps the unit tests
fast and lets the parser be reused outside an Actor run.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HTML_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
IMAGE_ACCEPT = "image/avif,image/webp,image/png,image/jpeg,image/svg+xml,image/*;q=0.8,*/*;q=0.5"

MAX_REDIRECTS = 6
MAX_HTML_BYTES = 3_000_000
MAX_IMAGE_BYTES = 2_500_000
MAX_OEMBED_BYTES = 512_000

HTML_TYPES = ("text/html", "application/xhtml+xml", "application/xml", "text/xml")
DOCUMENT_TYPES = ("application/pdf",)

# Preview image sizes that the large cards on X, Facebook and LinkedIn need.
LARGE_CARD_MIN_WIDTH = 600
LARGE_CARD_MIN_HEIGHT = 315
TITLE_SOFT_LIMIT = 70
DESCRIPTION_SOFT_LIMIT = 200

FEED_TYPES = {
    "application/rss+xml": "rss",
    "application/atom+xml": "atom",
    "application/feed+json": "json",
    "application/json": "json",
    "text/xml": "rss",
}
VIDEO_TYPES = {
    "videoobject", "video", "movie", "tvseries", "tvepisode", "clip",
    "videogameclip", "movieclip",
}
ARTICLE_TYPES = {
    "article", "newsarticle", "blogposting", "reportagenewsarticle",
    "analysisnewsarticle", "opinionnewsarticle", "techarticle", "scholarlyarticle",
}
PRODUCT_TYPES = {"product", "individualproduct", "productmodel", "offer"}
PROFILE_TYPES = {"profilepage", "person"}

JSONLD_PRIORITY = (
    "product", "article", "newsarticle", "blogposting", "videoobject",
    "webpage", "website", "organization", "person", "breadcrumblist",
)


# --------------------------------------------------------------------------- #
# URLs
# --------------------------------------------------------------------------- #

def normalize_url(raw: str) -> str | None:
    """Return an absolute http(s) URL without the fragment, or None when unusable."""
    if not isinstance(raw, str):
        return None
    value = raw.strip().strip("<>\"'")
    if not value:
        return None
    if value.startswith("//"):
        value = "https:" + value
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        return None
    if not parsed.netloc or any(ch.isspace() for ch in parsed.netloc):
        return None
    if "." not in parsed.netloc.split(":")[0] and parsed.netloc not in ("localhost",):
        return None
    return urlunparse(parsed._replace(fragment=""))


def domain_of(url: str) -> str:
    netloc = urlparse(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def absolutize(value: str | None, base: str) -> str | None:
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    if value.startswith("data:"):
        return value
    try:
        absolute = urljoin(base, value)
    except ValueError:
        return None
    if not absolute.startswith(("http://", "https://")):
        return None
    return absolute


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #

class FetchError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


async def fetch(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    accept: str,
    timeout: float,
    user_agent: str | None = None,
) -> dict[str, Any]:
    """GET a URL, following redirects by hand so the whole chain is reported.

    Raises FetchError for anything that stops the page from being read. A page
    that answers with 4xx/5xx is also a FetchError: its body is an error page,
    not a preview.
    """
    chain: list[dict[str, Any]] = []
    current = url
    started = asyncio.get_event_loop().time()
    headers = {
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
        "User-Agent": user_agent or BROWSER_USER_AGENT,
    }

    for _hop in range(MAX_REDIRECTS + 1):
        try:
            request = client.build_request("GET", current, headers=headers, timeout=timeout)
            response = await client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise FetchError("timeout", f"No answer within {timeout:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise FetchError("connection-failed", f"{type(exc).__name__}: {exc}"[:200]) from exc

        try:
            if response.is_redirect:
                location = response.headers.get("location", "")
                chain.append(
                    {
                        "url": str(response.url),
                        "statusCode": response.status_code,
                        "location": location or None,
                    }
                )
                if not location:
                    raise FetchError(
                        "redirect-without-location",
                        f"HTTP {response.status_code} without a Location header",
                        response.status_code,
                    )
                current = urljoin(str(response.url), location)
                continue

            body = bytearray()
            truncated = False
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) >= max_bytes:
                    truncated = True
                    break

            elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
            if response.status_code >= 400:
                raise FetchError(
                    f"http-{response.status_code}",
                    f"The page answered HTTP {response.status_code}",
                    response.status_code,
                )

            return {
                "statusCode": response.status_code,
                "finalUrl": str(response.url),
                "redirects": chain,
                "headers": {k.lower(): v for k, v in response.headers.items()},
                "body": bytes(body),
                "truncated": truncated,
                "elapsedMs": elapsed_ms,
            }
        finally:
            await response.aclose()

    raise FetchError(
        "too-many-redirects",
        f"Stopped after {MAX_REDIRECTS} redirects (last hop: {current})",
    )


def decode_body(body: bytes, headers: dict[str, str]) -> str:
    charset = None
    match = re.search(r"charset=[\"']?([\w.:-]+)", headers.get("content-type", ""), re.I)
    if match:
        charset = match.group(1).lower()
    if not charset:
        sniffed = re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", body[:8192], re.I)
        if sniffed:
            charset = sniffed.group(1).decode("ascii", "ignore").lower()
    for candidate in (charset, "utf-8"):
        if not candidate:
            continue
        try:
            return body.decode(candidate, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


def content_kind(content_type: str) -> str:
    value = (content_type or "").split(";")[0].strip().lower()
    if value in HTML_TYPES:
        return "html"
    if value.startswith("image/"):
        return "image"
    if value in DOCUMENT_TYPES:
        return "document"
    if value in ("application/json", "text/plain", "text/markdown"):
        return "text"
    return value or "unknown"


# --------------------------------------------------------------------------- #
# HTML parsing
# --------------------------------------------------------------------------- #

def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            got = _text(item)
            if got:
                return got
        return None
    if isinstance(value, dict):
        return _text(value.get("name") or value.get("url") or value.get("@id"))
    cleaned = re.sub(r"\s+", " ", str(value)).strip()
    return cleaned or None


def _meta_map(soup: BeautifulSoup) -> dict[str, str]:
    """First value wins for each key: pages put the primary tag first."""
    metas: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name") or tag.get("itemprop") or tag.get("http-equiv")
        content = tag.get("content")
        if not key or content is None:
            continue
        key = key.strip().lower()
        content = re.sub(r"\s+", " ", content).strip()
        if content and key not in metas:
            metas[key] = content
    return metas


def _link_values(soup: BeautifulSoup) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for tag in soup.find_all("link", href=True):
        rel = tag.get("rel") or []
        if isinstance(rel, str):
            rel = rel.split()
        links.append(
            {
                "rel": [str(r).lower() for r in rel],
                "href": tag.get("href", "").strip(),
                "type": (tag.get("type") or "").strip().lower() or None,
                "sizes": (tag.get("sizes") or "").strip() or None,
                "title": (tag.get("title") or "").strip() or None,
            }
        )
    return links


def _parse_jsonld(soup: BeautifulSoup) -> list[Any]:
    blocks: list[Any] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        raw = raw.strip()
        if not raw:
            continue
        raw = raw.replace("\u2028", " ").replace("\u2029", " ")
        try:
            blocks.append(json.loads(raw))
        except json.JSONDecodeError:
            # A broken block is common on the web; try the next one.
            continue
    return blocks


def _iter_jsonld_nodes(blocks: Iterable[Any]) -> Iterable[dict[str, Any]]:
    for block in blocks:
        stack = [block]
        while stack:
            node = stack.pop(0)
            if isinstance(node, list):
                stack[0:0] = node
                continue
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph")
            if isinstance(graph, list):
                stack[0:0] = graph
            yield node


def _types_of(node: dict[str, Any]) -> list[str]:
    raw = node.get("@type")
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(item) for item in raw if isinstance(item, str)]
    return []


def summarize_jsonld(blocks: list[Any]) -> dict[str, Any]:
    nodes = list(_iter_jsonld_nodes(blocks))
    types: list[str] = []
    for node in nodes:
        for value in _types_of(node):
            if value not in types:
                types.append(value)

    primary: dict[str, Any] | None = None
    best_rank = len(JSONLD_PRIORITY) + 1
    for node in nodes:
        ranks = [
            JSONLD_PRIORITY.index(value.lower())
            for value in _types_of(node)
            if value.lower() in JSONLD_PRIORITY
        ]
        if ranks and min(ranks) < best_rank:
            best_rank = min(ranks)
            primary = node

    summary: dict[str, Any] = {
        "types": types,
        "primaryType": (_types_of(primary) or [None])[0] if primary else None,
        "headline": None,
        "author": None,
        "publisher": None,
        "datePublished": None,
        "dateModified": None,
        "offer": None,
    }
    if not primary:
        return summary

    summary["headline"] = _text(primary.get("headline") or primary.get("name"))
    author = primary.get("author") or primary.get("creator")
    if isinstance(author, list):
        author = ", ".join(filter(None, (_text(item) for item in author)))
    summary["author"] = _text(author)
    summary["publisher"] = _text(primary.get("publisher"))
    summary["datePublished"] = _text(primary.get("datePublished") or primary.get("dateCreated"))
    summary["dateModified"] = _text(primary.get("dateModified"))

    offers = primary.get("offers")
    if isinstance(offers, list):
        offers = next((item for item in offers if isinstance(item, dict)), None)
    if isinstance(offers, dict):
        availability = _text(offers.get("availability")) or ""
        summary["offer"] = {
            "price": _text(offers.get("price") or offers.get("lowPrice")),
            "currency": _text(offers.get("priceCurrency")),
            "availability": re.split(r"[/#]", availability)[-1] or None,
        }
    return summary


def _jsonld_image(blocks: list[Any], base: str) -> str | None:
    for node in _iter_jsonld_nodes(blocks):
        if not set(t.lower() for t in _types_of(node)) & (PRODUCT_TYPES | ARTICLE_TYPES | VIDEO_TYPES):
            continue
        raw = node.get("image") or node.get("thumbnailUrl")
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if isinstance(raw, dict):
            raw = raw.get("url") or raw.get("contentUrl")
        absolute = absolutize(_text(raw), base)
        if absolute:
            return absolute
    return None


def _icon_candidates(links: list[dict[str, Any]], base: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for link in links:
        rel = link["rel"]
        if not any(r in ("icon", "shortcut", "apple-touch-icon", "apple-touch-icon-precomposed", "mask-icon") for r in rel):
            continue
        href = absolutize(link["href"], base)
        if not href:
            continue
        size = _largest_size(link.get("sizes"))
        if "apple-touch-icon" in rel or "apple-touch-icon-precomposed" in rel:
            kind_rank = 2
        elif "icon" in rel:
            kind_rank = 1
        elif "mask-icon" in rel:
            kind_rank = -1  # monochrome stencil, not a usable favicon
        else:
            kind_rank = 0
        candidates.append(
            {
                "url": href,
                "rel": rel[0] if rel else "icon",
                "sizes": link.get("sizes"),
                "type": link.get("type"),
                "pixels": size,
                "kindRank": kind_rank,
            }
        )
    # A monochrome mask-icon never wins; otherwise the biggest declared icon is
    # first, with apple-touch icons ahead of plain favicons of the same size.
    candidates.sort(
        key=lambda item: (item["kindRank"] >= 0, item["pixels"] or 0, item["kindRank"]),
        reverse=True,
    )
    for candidate in candidates:
        candidate.pop("kindRank", None)
    return candidates


def _largest_size(sizes: str | None) -> int | None:
    if not sizes:
        return None
    biggest = None
    for width, height in re.findall(r"(\d+)\s*[xX]\s*(\d+)", sizes):
        pixels = int(width) * int(height)
        if biggest is None or pixels > biggest:
            biggest = pixels
    return biggest


def parse_html(html: str, base_url: str) -> dict[str, Any]:
    """Extract every preview-relevant signal from an HTML document once."""
    soup = BeautifulSoup(html, "lxml")
    metas = _meta_map(soup)
    links = _link_values(soup)

    title_tag = _text(soup.title.get_text()) if soup.title else None
    html_tag = soup.find("html")
    language = None
    if html_tag is not None:
        language = _text(html_tag.get("lang")) or _text(html_tag.get("xml:lang"))

    canonical = None
    for link in links:
        if "canonical" in link["rel"]:
            canonical = absolutize(link["href"], base_url)
            break

    feeds: list[dict[str, Any]] = []
    oembed = None
    for link in links:
        rel = link["rel"]
        if "alternate" not in rel:
            continue
        feed_type = FEED_TYPES.get(link["type"] or "")
        href = absolutize(link["href"], base_url)
        if not href:
            continue
        if feed_type and not href.startswith("data:"):
            if all(existing["url"] != href for existing in feeds):
                feeds.append({"url": href, "type": feed_type, "title": link.get("title")})
        if link["type"] in ("application/json+oembed", "text/json+oembed") and oembed is None:
            oembed = {"url": href, "format": "json"}
        elif link["type"] == "text/xml+oembed" and oembed is None:
            oembed = {"url": href, "format": "xml"}

    manifest = None
    for link in links:
        if "manifest" in link["rel"]:
            manifest = absolutize(link["href"], base_url)
            break

    blocks = _parse_jsonld(soup)

    return {
        "metas": metas,
        "links": links,
        "titleTag": title_tag,
        "language": language,
        "canonical": canonical,
        "feeds": feeds[:10],
        "oembed": oembed,
        "manifest": manifest,
        "icons": _icon_candidates(links, base_url),
        "jsonld": blocks,
        "jsonldImage": _jsonld_image(blocks, base_url),
    }


# --------------------------------------------------------------------------- #
# Preview assembly
# --------------------------------------------------------------------------- #

def _first(*values: Any) -> tuple[Any, str | None]:
    for source, value in values:
        cleaned = _text(value)
        if cleaned:
            return cleaned, source
    return None, None


def card_type(og_type: str | None, structured: dict[str, Any], twitter_card: str | None) -> str:
    og = (og_type or "").lower()
    types = {t.lower() for t in structured.get("types", [])}
    if og.startswith("video") or types & VIDEO_TYPES or (twitter_card or "").startswith("player"):
        return "video"
    if og.startswith("music") or og.startswith("audio"):
        return "audio"
    if types & PRODUCT_TYPES or og == "product":
        return "product"
    if og.startswith("article") or og == "book" or types & ARTICLE_TYPES:
        return "article"
    if og == "profile" or types & PROFILE_TYPES:
        return "profile"
    return "website"


def build_preview(
    *,
    url: str,
    fetched: dict[str, Any],
    page: dict[str, Any],
    image: dict[str, Any] | None,
    oembed: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble the public record from the fetch result and the parsed page."""
    metas = page["metas"]
    final_url = fetched["finalUrl"]
    structured = summarize_jsonld(page["jsonld"])

    title, title_source = _first(
        ("og:title", metas.get("og:title")),
        ("twitter:title", metas.get("twitter:title")),
        ("html:title", page.get("titleTag")),
        ("schema:headline", structured.get("headline")),
    )
    description, description_source = _first(
        ("og:description", metas.get("og:description")),
        ("twitter:description", metas.get("twitter:description")),
        ("meta:description", metas.get("description")),
    )
    site_name, site_source = _first(
        ("og:site_name", metas.get("og:site_name")),
        ("meta:application-name", metas.get("application-name")),
        ("domain", domain_of(final_url)),
    )

    raw_image, image_source = _first(
        ("og:image:secure_url", metas.get("og:image:secure_url")),
        ("og:image", metas.get("og:image")),
        ("twitter:image", metas.get("twitter:image")),
        ("twitter:image:src", metas.get("twitter:image:src")),
        ("schema:image", page.get("jsonldImage")),
    )
    raw_image_alt, _ = _first(
        ("og:image:alt", metas.get("og:image:alt")),
        ("twitter:image:alt", metas.get("twitter:image:alt")),
    )
    image_url = absolutize(raw_image, final_url) if raw_image else None

    page_is_https = urlparse(final_url).scheme == "https"
    warnings: list[dict[str, str]] = []

    if not title:
        warnings.append({"code": "no-title", "message": "No title, og:title or twitter:title on the page."})
    elif len(title) > TITLE_SOFT_LIMIT:
        warnings.append(
            {
                "code": "title-over-70-chars",
                "message": f"Title is {len(title)} characters; most previews cut around {TITLE_SOFT_LIMIT}.",
            }
        )
    if not description:
        warnings.append({"code": "no-description", "message": "No og:description, twitter:description or meta description."})
    elif len(description) > DESCRIPTION_SOFT_LIMIT:
        warnings.append(
            {
                "code": "description-over-200-chars",
                "message": f"Description is {len(description)} characters; most previews cut around {DESCRIPTION_SOFT_LIMIT}.",
            }
        )
    if not image_url:
        warnings.append({"code": "no-image", "message": "No og:image, twitter:image or schema.org image."})
    else:
        if page_is_https and image_url.startswith("http://"):
            warnings.append(
                {
                    "code": "insecure-image-url",
                    "message": "Preview image is served over http:// while the page is https://; some clients will not show it.",
                }
            )
        if image and image.get("loads") is False:
            warnings.append(
                {
                    "code": "image-did-not-load",
                    "message": f"Preview image could not be downloaded ({image.get('error') or 'no image data'}).",
                }
            )
        elif image and image.get("width") and image.get("height"):
            if image["width"] < LARGE_CARD_MIN_WIDTH or image["height"] < LARGE_CARD_MIN_HEIGHT:
                warnings.append(
                    {
                        "code": "image-below-600x315",
                        "message": (
                            f"Preview image is {image['width']}x{image['height']}; large link cards on X, "
                            f"Facebook and LinkedIn want at least {LARGE_CARD_MIN_WIDTH}x{LARGE_CARD_MIN_HEIGHT}."
                        ),
                    }
                )
    if not metas.get("twitter:card"):
        warnings.append({"code": "no-twitter-card", "message": "No twitter:card meta tag."})

    twitter = {
        "card": metas.get("twitter:card"),
        "title": metas.get("twitter:title"),
        "description": metas.get("twitter:description"),
        "image": absolutize(metas.get("twitter:image") or metas.get("twitter:image:src"), final_url),
        "site": metas.get("twitter:site"),
        "creator": metas.get("twitter:creator"),
    }

    image_block = None
    if image_url:
        image_block = {
            "url": image_url,
            "alt": raw_image_alt,
            "wasRelative": bool(raw_image and not raw_image.lower().startswith(("http://", "https://", "data:"))),
            "source": image_source,
            "width": None,
            "height": None,
            "aspectRatio": None,
            "bytes": None,
            "format": None,
            "dominantColor": None,
            "loads": None,
            "contentType": None,
        }
        if image:
            for key in ("width", "height", "bytes", "format", "dominantColor", "loads", "contentType"):
                image_block[key] = image.get(key)
            if image.get("width") and image.get("height"):
                image_block["aspectRatio"] = round(image["width"] / image["height"], 3)
            if image.get("error"):
                image_block["error"] = image["error"]

    og_type = metas.get("og:type")
    record = {
        "url": url,
        "ok": True,
        "kind": "html",
        "finalUrl": final_url,
        "domain": domain_of(final_url),
        "statusCode": fetched["statusCode"],
        "contentType": fetched["headers"].get("content-type"),
        "redirects": fetched["redirects"],
        "elapsedMs": fetched["elapsedMs"],
        "fetchedAt": now_iso(),
        "truncated": fetched.get("truncated", False),
        "cardType": card_type(og_type, structured, metas.get("twitter:card")),
        "preview": {
            "title": title,
            "description": description,
            "siteName": site_name,
            "type": og_type,
            "canonicalUrl": page.get("canonical"),
            "language": metas.get("og:locale") or page.get("language"),
            "themeColor": metas.get("theme-color"),
            "image": image_block,
            "icon": (page["icons"][0] if page["icons"] else None),
            "iconCandidates": page["icons"][:8],
            "manifestUrl": page.get("manifest"),
            "sources": {
                "title": title_source,
                "description": description_source,
                "siteName": site_source,
                "image": image_source,
            },
        },
        "twitter": twitter,
        "oembed": oembed,
        "structuredData": structured,
        "feeds": page.get("feeds", []),
        "warnings": warnings,
        "error": None,
    }
    return record


def image_only_record(url: str, fetched: dict[str, Any], image: dict[str, Any] | None) -> dict[str, Any]:
    """A direct image URL still makes a usable preview: the image itself."""
    filename = urlparse(fetched["finalUrl"]).path.rsplit("/", 1)[-1] or domain_of(fetched["finalUrl"])
    block = {
        "url": fetched["finalUrl"],
        "alt": None,
        "wasRelative": False,
        "source": "direct-url",
        "width": None,
        "height": None,
        "aspectRatio": None,
        "bytes": None,
        "format": None,
        "dominantColor": None,
        "loads": None,
        "contentType": fetched["headers"].get("content-type"),
    }
    if image:
        for key in ("width", "height", "bytes", "format", "dominantColor", "contentType"):
            block[key] = image.get(key)
        block["loads"] = image.get("loads")
        if image.get("width") and image.get("height"):
            block["aspectRatio"] = round(image["width"] / image["height"], 3)
    return {
        "url": url,
        "ok": True,
        "kind": "image",
        "finalUrl": fetched["finalUrl"],
        "domain": domain_of(fetched["finalUrl"]),
        "statusCode": fetched["statusCode"],
        "contentType": fetched["headers"].get("content-type"),
        "redirects": fetched["redirects"],
        "elapsedMs": fetched["elapsedMs"],
        "fetchedAt": now_iso(),
        "truncated": fetched.get("truncated", False),
        "cardType": "image",
        "preview": {
            "title": filename,
            "description": None,
            "siteName": domain_of(fetched["finalUrl"]),
            "type": None,
            "canonicalUrl": fetched["finalUrl"],
            "language": None,
            "themeColor": None,
            "image": block,
            "icon": None,
            "iconCandidates": [],
            "manifestUrl": None,
            "sources": {"title": "filename", "description": None, "siteName": "domain", "image": "direct-url"},
        },
        "twitter": {"card": None, "title": None, "description": None, "image": None, "site": None, "creator": None},
        "oembed": None,
        "structuredData": summarize_jsonld([]),
        "feeds": [],
        "warnings": [],
        "error": None,
    }


# --------------------------------------------------------------------------- #
# Image probing
# --------------------------------------------------------------------------- #

def _dominant_color(image) -> str | None:
    try:
        thumb = image.convert("RGB").resize((48, 48))
        quantized = thumb.quantize(colors=5, method=2)
        palette = quantized.getpalette() or []
        counts = sorted(quantized.getcolors() or [], reverse=True)
        if not counts:
            return None
        index = counts[0][1]
        r, g, b = palette[index * 3: index * 3 + 3]
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:  # noqa: BLE001 - colour is a nicety, never a failure
        return None


def inspect_image_bytes(body: bytes, content_type: str | None) -> dict[str, Any]:
    """Read width, height, format, weight and an approximate dominant colour."""
    from PIL import Image, ImageFile  # imported lazily: only image probing needs it

    ImageFile.LOAD_TRUNCATED_IMAGES = True

    result: dict[str, Any] = {
        "loads": True,
        "contentType": content_type,
        "bytes": len(body),
        "width": None,
        "height": None,
        "format": None,
        "dominantColor": None,
        "error": None,
    }
    try:
        with Image.open(BytesIO(body)) as image:
            image.load()
            result["width"], result["height"] = image.size
            result["format"] = (image.format or "").lower() or None
            result["dominantColor"] = _dominant_color(image)
    except Exception as exc:  # noqa: BLE001
        if "svg" in (content_type or "").lower():
            size = re.search(rb"<svg[^>]*width=\"(\d+)[^\"]*\"[^>]*height=\"(\d+)", body[:2048], re.I)
            if size:
                result["width"], result["height"] = int(size.group(1)), int(size.group(2))
            result["format"] = "svg"
            return result
        result["loads"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"[:160]
    return result


async def probe_image(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float,
    user_agent: str | None = None,
) -> dict[str, Any]:
    try:
        fetched = await fetch(
            client,
            url,
            max_bytes=MAX_IMAGE_BYTES,
            accept=IMAGE_ACCEPT,
            timeout=timeout,
            user_agent=user_agent,
        )
    except FetchError as exc:
        return {
            "loads": False,
            "contentType": None,
            "bytes": None,
            "width": None,
            "height": None,
            "format": None,
            "dominantColor": None,
            "error": exc.message,
        }
    details = inspect_image_bytes(fetched["body"], fetched["headers"].get("content-type"))
    if details.get("width") is None and not details.get("loads"):
        details["error"] = details.get("error") or "not an image"
    return details


# --------------------------------------------------------------------------- #
# oEmbed
# --------------------------------------------------------------------------- #

OEMBED_FIELDS = (
    "type", "version", "title", "author_name", "author_url", "provider_name",
    "provider_url", "thumbnail_url", "thumbnail_width", "thumbnail_height",
    "width", "height",
)


async def fetch_oembed(
    client: httpx.AsyncClient,
    endpoint: str,
    *,
    timeout: float,
    user_agent: str | None = None,
) -> dict[str, Any] | None:
    if not endpoint or endpoint.startswith("data:"):
        return None
    try:
        fetched = await fetch(
            client,
            endpoint,
            max_bytes=MAX_OEMBED_BYTES,
            accept="application/json,text/xml;q=0.5",
            timeout=min(timeout, 10.0),
            user_agent=user_agent,
        )
    except FetchError:
        return None
    try:
        payload = json.loads(fetched["body"].decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    data = {key: payload.get(key) for key in OEMBED_FIELDS if payload.get(key) is not None}
    if not data:
        return None
    data["endpoint"] = endpoint
    return data
