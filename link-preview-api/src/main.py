#!/usr/bin/env python3
"""Link Preview API — one URL in, one ready-to-show preview record out.

For every URL the Actor reads the page once over plain HTTP, then returns the
fields a chat app, CRM, CMS or AI agent needs to render a link: title,
description, site name, preview image verified with its real dimensions and
dominant colour, favicon set, OpenGraph / Twitter Card tags, oEmbed data,
schema.org summary, feed discovery and the redirect chain. Pages that cannot be
read are reported and never charged.

No browser, no JavaScript rendering, no third-party API, no API key.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from apify import Actor

from . import unfurl
from .unfurl import (
    HTML_ACCEPT,
    FetchError,
    content_kind,
    decode_body,
    domain_of,
    fetch,
    fetch_oembed,
    image_only_record,
    inspect_image_bytes,
    normalize_url,
    now_iso,
    parse_html,
    probe_image,
    build_preview,
    MAX_HTML_BYTES,
)

ACTOR_VERSION = "1.0.0"
EVENT_PREVIEW = "preview-generated"
DEFAULT_CONCURRENCY = 8
DEFAULT_TIMEOUT = 20.0


async def charge(event: str, *, idempotency_key: str | None = None) -> bool:
    """Charge one PPE event; False means the per-run spending limit is reached."""
    try:
        result = await Actor.charge(event_name=event, idempotency_key=idempotency_key)
        if getattr(result, "event_charge_limit_reached", False):
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - billing must never break a run
        Actor.log.warning(f"Charge for {event} failed: {exc}")
        return True


def read_input(payload: dict[str, Any] | None) -> dict[str, Any]:
    payload = payload or {}
    raw_urls = payload.get("urls") or []
    if isinstance(raw_urls, str):
        raw_urls = [line for line in raw_urls.splitlines()]

    seen: set[str] = set()
    urls: list[str] = []
    skipped: list[dict[str, str]] = []
    for raw in raw_urls:
        normalized = normalize_url(raw)
        if not normalized:
            if str(raw).strip():
                skipped.append({"input": str(raw)[:300], "reason": "not an http(s) URL"})
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)

    def clamp(value: Any, default: int, low: int, high: int) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, number))

    return {
        "urls": urls,
        "skipped": skipped,
        "maxConcurrency": clamp(payload.get("maxConcurrency"), DEFAULT_CONCURRENCY, 1, 40),
        "timeoutSecs": max(5, min(90, int(payload.get("timeoutSecs") or DEFAULT_TIMEOUT))),
        "includeImageDetails": bool(payload.get("includeImageDetails", True)),
        "includeOembed": bool(payload.get("includeOembed", True)),
        "userAgent": (payload.get("userAgent") or "").strip() or None,
    }


def non_html_record(url: str, fetched: dict[str, Any], kind: str, image: dict[str, Any] | None) -> dict[str, Any]:
    filename = fetched["finalUrl"].rstrip("/").rsplit("/", 1)[-1] or domain_of(fetched["finalUrl"])
    record = image_only_record(url, fetched, image) if kind == "image" else {
        "url": url,
        "ok": True,
        "kind": kind,
        "finalUrl": fetched["finalUrl"],
        "domain": domain_of(fetched["finalUrl"]),
        "statusCode": fetched["statusCode"],
        "contentType": fetched["headers"].get("content-type"),
        "redirects": fetched["redirects"],
        "elapsedMs": fetched["elapsedMs"],
        "fetchedAt": now_iso(),
        "truncated": fetched.get("truncated", False),
        "cardType": "document",
        "preview": {
            "title": filename,
            "description": None,
            "siteName": domain_of(fetched["finalUrl"]),
            "type": None,
            "canonicalUrl": fetched["finalUrl"],
            "language": None,
            "themeColor": None,
            "image": None,
            "icon": None,
            "iconCandidates": [],
            "manifestUrl": None,
            "sources": {"title": "filename", "description": None, "siteName": "domain", "image": None},
        },
        "twitter": {"card": None, "title": None, "description": None, "image": None, "site": None, "creator": None},
        "oembed": None,
        "structuredData": unfurl.summarize_jsonld([]),
        "feeds": [],
        "warnings": [
            {
                "code": "not-an-html-page",
                "message": f"Response is {fetched['headers'].get('content-type') or kind}, so there are no preview tags to read.",
            }
        ],
        "error": None,
    }
    return record


async def build_record(client: httpx.AsyncClient, url: str, cfg: dict[str, Any]) -> dict[str, Any]:
    timeout = cfg["timeoutSecs"]
    user_agent = cfg["userAgent"]
    try:
        fetched = await fetch(
            client,
            url,
            max_bytes=MAX_HTML_BYTES,
            accept=HTML_ACCEPT,
            timeout=timeout,
            user_agent=user_agent,
        )
    except FetchError as exc:
        return {
            "url": url,
            "ok": False,
            "kind": "error",
            "finalUrl": url,
            "domain": domain_of(url),
            "statusCode": exc.status_code,
            "contentType": None,
            "redirects": [],
            "elapsedMs": None,
            "fetchedAt": now_iso(),
            "truncated": False,
            "cardType": None,
            "preview": None,
            "twitter": None,
            "oembed": None,
            "structuredData": None,
            "feeds": [],
            "warnings": [],
            "error": {"code": exc.code, "message": exc.message, "statusCode": exc.status_code},
        }

    kind = content_kind(fetched["headers"].get("content-type", ""))
    if kind == "image":
        image = (
            inspect_image_bytes(fetched["body"], fetched["headers"].get("content-type"))
            if cfg["includeImageDetails"]
            else None
        )
        return non_html_record(url, fetched, "image", image)
    if kind != "html":
        return non_html_record(url, fetched, kind, None)

    html = decode_body(fetched["body"], fetched["headers"])
    page = parse_html(html, fetched["finalUrl"])

    image_details = None
    preview_image_url = None
    for key in ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"):
        candidate = unfurl.absolutize(page["metas"].get(key), fetched["finalUrl"])
        if candidate:
            preview_image_url = candidate
            break
    if not preview_image_url:
        preview_image_url = page.get("jsonldImage")

    if cfg["includeImageDetails"] and preview_image_url:
        image_details = await probe_image(client, preview_image_url, timeout=min(timeout, 15.0), user_agent=user_agent)

    oembed = None
    if cfg["includeOembed"] and page.get("oembed"):
        oembed = await fetch_oembed(client, page["oembed"]["url"], timeout=timeout, user_agent=user_agent)

    return build_preview(
        url=url,
        fetched=fetched,
        page=page,
        image=image_details,
        oembed=oembed,
    )


def is_chargeable(record: dict[str, Any]) -> bool:
    if not record.get("ok"):
        return False
    if record.get("kind") == "image":
        return True
    if record.get("kind") != "html":
        return False
    preview = record.get("preview") or {}
    return bool(preview.get("title") or preview.get("description") or preview.get("image"))


async def main() -> None:
    async with Actor:
        payload = await Actor.get_input() or {}
        cfg = read_input(payload)
        urls: list[str] = cfg["urls"]

        if not urls:
            await Actor.fail(status_message="No valid http(s) URLs in the input.")
            return

        Actor.log.info(
            f"{len(urls)} URL(s) | concurrency={cfg['maxConcurrency']} | timeout={cfg['timeoutSecs']}s "
            f"| image details={cfg['includeImageDetails']} | oEmbed={cfg['includeOembed']}"
        )
        if cfg["skipped"]:
            Actor.log.warning(f"Skipped {len(cfg['skipped'])} input line(s) that are not http(s) URLs.")

        semaphore = asyncio.Semaphore(cfg["maxConcurrency"])
        counts = {"done": 0, "ok": 0, "failed": 0, "charged": 0}
        stopped_early = False
        charged_urls: set[str] = set()
        started = time.perf_counter()

        async with httpx.AsyncClient(
            follow_redirects=False,
            limits=httpx.Limits(max_connections=cfg["maxConcurrency"] * 2, max_keepalive_connections=16),
            timeout=httpx.Timeout(cfg["timeoutSecs"]),
            headers={"User-Agent": cfg["userAgent"] or unfurl.BROWSER_USER_AGENT},
        ) as client:

            async def run_one(url: str) -> None:
                nonlocal stopped_early
                async with semaphore:
                    try:
                        record = await build_record(client, url, cfg)
                    except Exception as exc:  # noqa: BLE001 - one bad page must not end the run
                        Actor.log.exception(f"Preview failed for {url}")
                        record = {
                            "url": url,
                            "ok": False,
                            "kind": "error",
                            "finalUrl": url,
                            "domain": domain_of(url),
                            "statusCode": None,
                            "contentType": None,
                            "redirects": [],
                            "elapsedMs": None,
                            "fetchedAt": now_iso(),
                            "truncated": False,
                            "cardType": None,
                            "preview": None,
                            "twitter": None,
                            "oembed": None,
                            "structuredData": None,
                            "feeds": [],
                            "warnings": [],
                            "error": {"code": "internal-error", "message": f"{type(exc).__name__}: {exc}"[:200], "statusCode": None},
                        }

                    counts["done"] += 1
                    if not record.get("ok"):
                        counts["failed"] += 1
                        Actor.log.info(
                            f"[{counts['done']}/{len(urls)}] {url} -> {record['error']['code']} (no charge)"
                        )
                        await Actor.push_data(record)
                        return

                    counts["ok"] += 1
                    preview = record.get("preview") or {}
                    title = (preview.get("title") or "")[:60]
                    Actor.log.info(
                        f"[{counts['done']}/{len(urls)}] {url} -> {record.get('cardType')} | {title!r}"
                    )
                    await Actor.push_data(record)

                    if not is_chargeable(record):
                        Actor.log.info(f"No charge for {url}: the page had no preview fields.")
                        return

                    key = f"preview:{record.get('finalUrl') or url}"
                    if key in charged_urls:
                        return
                    charged_urls.add(key)
                    if await charge(EVENT_PREVIEW, idempotency_key=key):
                        counts["charged"] += 1
                    else:
                        stopped_early = True
                        Actor.log.warning("Per-run spending limit reached; stopping early.")

            await asyncio.gather(*(run_one(url) for url in urls))

        await Actor.set_value(
            "SUMMARY",
            {
                "urlsRequested": len(urls),
                "previewsGenerated": counts["ok"],
                "failed": counts["failed"],
                "charged": counts["charged"],
                "skippedInputs": cfg["skipped"],
                "stoppedEarly": stopped_early,
                "elapsedSecs": round(time.perf_counter() - started, 2),
                "generatedAt": now_iso(),
                "actorVersion": ACTOR_VERSION,
            },
        )
        message = (
            f"{counts['ok']}/{len(urls)} URL(s) previewed, {counts['failed']} unreadable (not charged)."
        )
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
