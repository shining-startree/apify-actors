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

from . import egress, report, unfurl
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
        "egress": egress.read_config(payload),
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


def from_unblocker(alt: dict[str, Any]) -> dict[str, Any]:
    """Turn one unblocker response into the shape the rest of the actor reads."""
    text = alt.get("text") or ""
    return {
        "finalUrl": alt.get("finalUrl") or "",
        "statusCode": alt.get("status"),
        "headers": alt.get("headers") or {},
        "body": text.encode("utf-8", "replace"),
        "redirects": [],
        "elapsedMs": None,
        "truncated": False,
        "viaUnblocker": True,
    }


def error_record(url: str, exc: FetchError) -> dict[str, Any]:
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


async def build_record(client: httpx.AsyncClient, url: str, cfg: dict[str, Any]) -> dict[str, Any]:
    timeout = cfg["timeoutSecs"]
    user_agent = cfg["userAgent"]
    gate: egress.EgressConfig | None = cfg.get("egress")
    unblocker_used = False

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
        # A refusal is exactly the case the fallback exists for: one retry, and
        # only when the input asked for it and the byte budget still allows it.
        if gate is not None and gate.enabled and egress.looks_blocked(exc.status_code, None):
            alt = await egress.fetch(gate, url, user_agent=user_agent)
            if alt is not None and not egress.looks_blocked(alt.get("status"), alt.get("text")):
                fetched = from_unblocker(alt)
                unblocker_used = True
                egress.note_saved(gate)
            else:
                return error_record(url, exc)
        else:
            return error_record(url, exc)
    else:
        if gate is not None and gate.enabled:
            try:
                body_text = decode_body(fetched["body"], fetched["headers"])
            except Exception:  # noqa: BLE001
                body_text = ""
            if egress.looks_blocked(fetched["statusCode"], body_text):
                alt = await egress.fetch(gate, url, user_agent=user_agent)
                if alt is not None and not egress.looks_blocked(alt.get("status"), alt.get("text")):
                    fetched = from_unblocker(alt)
                    unblocker_used = True
                    egress.note_saved(gate)

    kind = content_kind(fetched["headers"].get("content-type", ""))
    if kind == "image":
        image = (
            inspect_image_bytes(fetched["body"], fetched["headers"].get("content-type"))
            if cfg["includeImageDetails"]
            else None
        )
        record = non_html_record(url, fetched, "image", image)
        if unblocker_used:
            record["viaUnblocker"] = True
        return record
    if kind != "html":
        record = non_html_record(url, fetched, kind, None)
        if unblocker_used:
            record["viaUnblocker"] = True
        return record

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

    record = build_preview(
        url=url,
        fetched=fetched,
        page=page,
        image=image_details,
        oembed=oembed,
    )
    if unblocker_used:
        record["viaUnblocker"] = True
    return record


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
        gate: egress.EgressConfig = cfg["egress"]
        if gate.unblocker:
            await egress.resolve_proxy(gate, Actor, payload)
            if gate.proxy_url:
                Actor.log.info("Unblocker fallback is on: blocked pages only, budget %d bytes", gate.budget_bytes)
            else:
                Actor.log.warning("Unblocker fallback was requested but no proxy URL is available: %s", gate.last_error)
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
        report_rows: list[dict[str, Any]] = []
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
                    report_rows.append(record)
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

        summary = {
            "urlsRequested": len(urls),
            "previewsGenerated": counts["ok"],
            "failed": counts["failed"],
            "charged": counts["charged"],
            "skippedInputs": cfg["skipped"],
            "stoppedEarly": stopped_early,
            "elapsedSecs": round(time.perf_counter() - started, 2),
            "generatedAt": now_iso(),
            "actorVersion": ACTOR_VERSION,
        }
        summary.update(gate.summary())

        rows = []
        for item in report_rows[:200]:
            preview = item.get("preview") or {}
            rows.append([
                item.get("url"),
                "ok" if item.get("ok") else (item.get("error") or {}).get("code", "failed"),
                item.get("cardType"),
                preview.get("title"),
                preview.get("description"),
                (item.get("redirects") or [{}])[-1].get("statusCode") if item.get("redirects") else item.get("statusCode"),
                "unblocker" if item.get("viaUnblocker") else "direct",
            ])
        notes = [gate.line() or ""]
        if stopped_early:
            notes.append("Stopped early: the per-run spending limit was reached.")
        report_md = report.render_markdown(
            title="Link previews",
            subtitle=f"{counts['ok']} preview(s) from {len(urls)} URL(s) · {summary['generatedAt']}",
            summary=summary,
            table_headers=["URL", "Result", "Card", "Title", "Description", "HTTP", "Read via"],
            table_rows=rows,
            notes=notes,
            footer="Link Preview API · Apify Actor v" + ACTOR_VERSION,
        )
        report_html = report.render_html(
            title="Link previews",
            subtitle=f"{counts['ok']} preview(s) from {len(urls)} URL(s)",
            summary=summary,
            table_headers=["URL", "Result", "Card", "Title", "Description", "HTTP", "Read via"],
            table_rows=rows,
            notes=notes,
            footer="Link Preview API · Apify Actor v" + ACTOR_VERSION,
        )
        summary.update(await report.publish(Actor, report_md, report_html))
        await Actor.set_value("SUMMARY", summary)
        await egress.aclose()
        message = (
            f"{counts['ok']}/{len(urls)} URL(s) previewed, {counts['failed']} unreadable (not charged)."
        )
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
