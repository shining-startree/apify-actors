#!/usr/bin/env python3
"""Hiring Signal Monitor — multi-ATS job board tracker.

Give it company domains, careers-page URLs or job-board URLs. It finds which
applicant tracking system (ATS) each company uses — Greenhouse, Lever, Ashby,
Workable, Personio or Teamtailor — reads the public job board, returns every
open role with salary, location and posting date, and reports what is new or
closed since the previous run.

Pure HTTP against public JSON/XML/RSS endpoints: no browser, no proxy, no login.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urljoin, urlparse, urlunparse

import httpx
from apify import Actor

from . import egress, report

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

ACTOR_VERSION = "1.0.0"
EVENT_COMPANY_SCANNED = "company-scanned"

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT = 30.0
MAX_BODY_BYTES = 25_000_000
MAX_CONCURRENT_COMPANIES = 4
MAX_SCAN_PAGES = 6
STATE_STORE_NAME = "hiring-signal-state"  # named store: persists across runs, unlike a run's own storage
STATE_KEY_PREFIX = "board-"
MAX_STORED_JOB_IDS = 5000

SUPPORTED_ATS = ("greenhouse", "lever", "ashby", "workable", "personio", "teamtailor")
ATS_LABELS = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workable": "Workable",
    "personio": "Personio",
    "teamtailor": "Teamtailor",
}

CAREER_LINK_WORDS = (
    "career", "careers", "jobs", "job", "join-us", "joinus", "work-with-us",
    "karriere", "emploi", "empleo", "lavora", "hiring", "open-roles", "vacancies",
)

ATS_URL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"(?:boards|job-boards|boards-api)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_\-\.]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_\-\.]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_\-\.]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?:api/v1/widget/accounts/)?([A-Za-z0-9_\-]+)", re.I)),
    ("personio", re.compile(r"([A-Za-z0-9_\-]+)\.jobs\.personio\.(?:de|com)", re.I)),
    ("teamtailor", re.compile(r"([A-Za-z0-9_\-]+)\.teamtailor\.com", re.I)),
]
IGNORE_TOKENS = {"www", "api", "embed", "assets", "static"}

SALARY_RE = re.compile(
    r"(?P<cur>[$€£₩])\s?(?P<min>\d{1,3}\s?[kK]|\d{2,3}(?:[,\.]\d{3})*)"
    r"(?:\s?(?:-|–|—|to|~)\s?(?P<cur2>[$€£₩])?\s?(?P<max>\d{1,3}\s?[kK]|\d{2,3}(?:[,\.]\d{3})*))?",
)
CURRENCY_PERIOD = {"$": "USD", "€": "EUR", "£": "GBP", "₩": "KRW"}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def now() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now().replace(microsecond=0).isoformat()


def truncate(value: Any, limit: int = 400) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_date(value: Any) -> datetime | None:
    """Parse the date formats the six ATS APIs use (ISO strings, ms epoch, RFC 822)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_date(int(text))
    cleaned = text.replace("Z", "+00:00")
    for candidate in (cleaned, cleaned.replace(" ", "T", 1)):
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def iso_or_none(value: Any) -> str | None:
    parsed = parse_date(value)
    return parsed.replace(microsecond=0).isoformat() if parsed else None


def days_since(value: Any) -> int | None:
    parsed = parse_date(value)
    if parsed is None:
        return None
    return max(0, (now() - parsed).days)


def normalize_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parts = urlparse(raw)
    if not parts.netloc:
        return ""
    return urlunparse((parts.scheme or "https", parts.netloc, parts.path or "/", "", parts.query, ""))


def domain_of(url: str) -> str:
    host = (urlparse(url).netloc or "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def registrable_label(host: str) -> str:
    host = (host or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    bits = [b for b in host.split(".") if b]
    if len(bits) < 2:
        return bits[0] if bits else ""
    two_level = {"co", "com", "net", "org", "ac", "go", "or", "ne"}
    index = -2
    if len(bits) >= 3 and bits[-2] in two_level and len(bits[-1]) == 2:
        index = -3
    return bits[index]


def slug_candidates(domain: str) -> list[str]:
    label = registrable_label(domain)
    out: list[str] = []
    for candidate in (label, label.replace("-", ""), label.replace("-", "_")):
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def name_tokens(*values: str) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        for token in re.split(r"[^a-z0-9]+", (value or "").lower()):
            if len(token) >= 3:
                tokens.add(token)
    return tokens


def clean_title(title: str) -> str:
    """'Notion – The AI workspace' -> 'Notion' used only when no site name is present."""
    text = (title or "").strip()
    if not text:
        return ""
    for separator in (" | ", " – ", " — ", " - ", ": "):
        if separator in text:
            head = text.split(separator, 1)[0].strip()
            if 1 < len(head) <= 40:
                return head
    return truncate(text, 40)


def names_agree(board_name: str, domain: str, page_title: str) -> bool:
    """A guessed board token is only trusted when the board's own name fits the site."""
    if not board_name:
        return False
    board_tokens = name_tokens(board_name)
    site_tokens = name_tokens(registrable_label(domain), page_title)
    if not board_tokens:
        return False
    if board_tokens & site_tokens:
        return True
    compact_board = re.sub(r"[^a-z0-9]", "", board_name.lower())
    compact_site = re.sub(r"[^a-z0-9]", "", registrable_label(domain).lower())
    return bool(compact_board) and (
        compact_board in compact_site or compact_site in compact_board
    )


def extract_salary(description: str, currency_hint: str | None = None) -> dict[str, Any] | None:
    """Best-effort salary range from free text; used only when the ATS has no structured pay."""
    if not description:
        return None
    match = SALARY_RE.search(description)
    if not match:
        return None

    def to_number(raw: str | None) -> float | None:
        if not raw:
            return None
        text = raw.replace(" ", "").lower()
        multiplier = 1.0
        if text.endswith("k"):
            multiplier, text = 1000.0, text[:-1]
        text = text.replace(",", "")
        if re.fullmatch(r"\d{1,3}\.\d{3}", text):
            text = text.replace(".", "")
        try:
            return float(text) * multiplier
        except ValueError:
            return None

    lo = to_number(match.group("min"))
    hi = to_number(match.group("max"))
    if lo is None and hi is None:
        return None
    if lo and lo < 1000:  # "$25" an hour, not a salary band
        return None
    symbol = match.group("cur") or currency_hint or "$"
    return {
        "min": int(lo) if lo else None,
        "max": int(hi) if hi else None,
        "currency": CURRENCY_PERIOD.get(symbol, None),
        "period": "YEAR",
        "summary": truncate(match.group(0), 60),
        "source": "description",
    }


def strip_html(html: str) -> str:
    if not html:
        return ""
    text = html
    # Some ATS feeds ship HTML as escaped text (&lt;p&gt;), so unwrap and strip twice.
    for _ in range(2):
        if "&lt;" in text and "&gt;" in text:
            text = (
                text.replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&#39;", "'").replace("&amp;", "&")
            )
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = (
        text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    return " ".join(text.split())


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #


@dataclass
class Response:
    url: str
    status: int | None = None
    text: str = ""
    content_type: str = ""
    error: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300 and self.error is None

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type.lower()


class Fetcher:
    """HTTP client with a byte cap, so a 14 MB Ashby board cannot blow up memory."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self.requests = 0
        self.egress: egress.EgressConfig | None = None

    def attach_egress(self, gate: "egress.EgressConfig | None") -> None:
        self.egress = gate

    async def get(self, url: str, *, accept: str = "*/*", max_bytes: int = MAX_BODY_BYTES) -> Response:
        self.requests += 1
        headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": accept,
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
                result = Response(
                    url=str(response.url),
                    status=response.status_code,
                    text=text,
                    content_type=response.headers.get("content-type", ""),
                    headers={k.lower(): v for k, v in response.headers.items()},
                    error=None if response.status_code < 400 else f"HTTP {response.status_code}",
                )
                if self.egress is not None and self.egress.enabled and egress.looks_blocked(result.status, result.text):
                    alt = await egress.fetch(self.egress, url, max_bytes=min(max_bytes, self.egress.max_bytes))
                    if alt is not None and not egress.looks_blocked(alt.get("status"), alt.get("text")):
                        result = Response(
                            url=alt.get("finalUrl") or str(response.url),
                            status=alt.get("status"),
                            text=alt.get("text") or "",
                            content_type=alt.get("contentType") or "",
                            headers=dict(alt.get("headers") or {}),
                            error=None if (alt.get("status") or 0) < 400 else f"HTTP {alt.get('status')}",
                        )
                        result.headers["x-unblocker"] = "1"
                        egress.note_saved(self.egress)
                return result
        except httpx.TimeoutException:
            return Response(url=url, error="timeout")
        except httpx.HTTPError as exc:
            return Response(url=url, error=f"{type(exc).__name__}: {truncate(exc, 160)}")
        except Exception as exc:  # noqa: BLE001
            return Response(url=url, error=f"{type(exc).__name__}: {truncate(exc, 160)}")


# --------------------------------------------------------------------------- #
# Board resolution (which ATS does this company use?)
# --------------------------------------------------------------------------- #


@dataclass
class Board:
    ats: str
    token: str
    method: str            # "board-url" | "careers-page" | "probe"
    confidence: str        # "high" | "medium" | "low"
    evidence_url: str
    company_name: str = ""
    domain: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ats": ATS_LABELS.get(self.ats, self.ats),
            "atsKey": self.ats,
            "boardToken": self.token,
            "foundBy": self.method,
            "confidence": self.confidence,
            "evidenceUrl": truncate(self.evidence_url, 300),
        }


def board_from_url(url: str) -> Board | None:
    for ats, pattern in ATS_URL_PATTERNS:
        match = pattern.search(url)
        if not match:
            continue
        token = match.group(1).strip("/").split("?")[0].split("#")[0]
        token = token.split("/")[0]
        if not token or token.lower() in IGNORE_TOKENS:
            continue
        return Board(ats=ats, token=token, method="board-url", confidence="high", evidence_url=url)
    return None


def boards_in_text(text: str, base_url: str) -> list[Board]:
    found: list[Board] = []
    for ats, pattern in ATS_URL_PATTERNS:
        for match in pattern.finditer(text or ""):
            token = match.group(1).strip("/").split("?")[0].split("#")[0].split("/")[0]
            if not token or token.lower() in IGNORE_TOKENS:
                continue
            board = Board(
                ats=ats,
                token=token,
                method="careers-page",
                confidence="high",
                evidence_url=base_url,
            )
            if not any(b.ats == board.ats and b.token.lower() == board.token.lower() for b in found):
                found.append(board)
    return found


class BoardResolver:
    def __init__(self, fetcher: Fetcher, probe: bool) -> None:
        self.fetcher = fetcher
        self.probe = probe

    async def resolve(self, raw_input: str) -> tuple[Board | None, list[str]]:
        notes: list[str] = []
        if not raw_input.strip():
            return None, ["empty input"]

        direct = board_from_url(raw_input)
        if direct:
            return direct, notes + [f"recognised a {ATS_LABELS[direct.ats]} board URL"]

        start = normalize_url(raw_input)
        if not start:
            return None, ["invalid URL or domain"]

        domain = domain_of(start)
        page_title = ""
        site_name = ""
        seen: set[str] = set()
        queue: list[str] = [start]

        # The careers page itself plus the usual paths, then links found on those pages.
        for path in ("/careers", "/jobs", "/careers/", "/about/careers", "/company/careers", "/join-us"):
            candidate = urlunparse(("https", urlparse(start).netloc, path, "", "", ""))
            queue.append(candidate)

        scanned = 0
        while queue and scanned < MAX_SCAN_PAGES:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            scanned += 1
            response = await self.fetcher.get(url, accept="text/html,application/xhtml+xml")
            if not response.ok or not response.is_html:
                continue
            if not page_title:
                match = re.search(r"(?is)<title[^>]*>(.*?)</title>", response.text)
                page_title = truncate(strip_html(match.group(1)), 120) if match else ""
            if not site_name:
                match = re.search(
                    r'(?is)<meta[^>]+(?:property|name)="og:site_name"[^>]+content="([^"]*)"', response.text
                )
                site_name = truncate(strip_html(match.group(1)), 80) if match else ""

            boards = boards_in_text(response.text, url)
            if boards:
                boards[0].company_name = site_name or clean_title(page_title)
                boards[0].domain = domain
                notes.append(f"board found in the careers page at {url}")
                return boards[0], notes

            if len(queue) <= MAX_SCAN_PAGES:
                for href in re.findall(r'(?:href|src)="([^"]+)"', response.text, re.I):
                    lower = href.lower()
                    if not any(word in lower for word in CAREER_LINK_WORDS):
                        continue
                    absolute = urljoin(url, href).split("#")[0]
                    if urlparse(absolute).netloc and absolute not in seen and len(queue) < 8:
                        queue.append(absolute)

        hint = site_name or clean_title(page_title)
        notes.append("no ATS link found on the company's own pages")
        if not self.probe:
            return None, notes

        for candidate in slug_candidates(domain):
            board = await self._probe_slug(candidate, domain, hint)
            if board:
                notes.append(f"board guessed from the domain name ('{candidate}') and verified")
                board.company_name = board.company_name or hint
                return board, notes
        notes.append("no public board answered for this company's name")
        return None, notes

    async def _probe_slug(self, slug: str, domain: str, hint: str) -> Board | None:
        """Ask every ATS for the domain label and keep the busiest verified board.

        A board answering for a name is not enough: another company may own the same
        token. Greenhouse, Workable, Personio and Teamtailor expose their company
        name, so it is compared with the site; Ashby and Lever do not, so their
        boards are only trusted with a plausible number of open roles.
        """
        candidates: list[tuple[bool, int, str, str, str]] = []
        for ats in SUPPORTED_ATS:
            url, checker = probe_target(ats, slug)
            response = await self.fetcher.get(url, accept="application/json,application/xml,text/xml,*/*")
            if not response.ok:
                continue
            try:
                name, job_count = checker(response.text)
            except Exception:  # noqa: BLE001 - a malformed probe answer is just a miss
                continue
            if job_count <= 0:
                continue
            if ats == "greenhouse" and not name:
                meta = await self.fetcher.get(
                    f"https://boards-api.greenhouse.io/v1/boards/{quote(slug)}", accept="application/json"
                )
                if meta.ok:
                    try:
                        name = (json.loads(meta.text) or {}).get("name") or ""
                    except Exception:  # noqa: BLE001
                        name = ""
            verified = names_agree(name, domain, hint) if name else job_count >= 3
            if not verified:
                continue
            candidates.append((bool(name), job_count, ats, name, url))

        if not candidates:
            return None
        candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
        _, _, ats, name, url = candidates[0]
        return Board(
            ats=ats,
            token=slug,
            method="probe",
            confidence="high" if name else "medium",
            evidence_url=url,
            company_name=name,
            domain=domain,
        )


def probe_target(ats: str, slug: str) -> tuple[str, Any]:
    """Return (url, parser) where parser(text) -> (company name, job count)."""
    if ats == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{quote(slug)}/jobs"

        def parse(text: str):
            data = json.loads(text)
            return "", len(data.get("jobs") or [])

        return url, parse
    if ats == "lever":
        url = f"https://api.lever.co/v0/postings/{quote(slug)}?mode=json"

        def parse(text: str):
            data = json.loads(text)
            return "", len(data) if isinstance(data, list) else 0

        return url, parse
    if ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{quote(slug)}"

        def parse(text: str):
            data = json.loads(text)
            return "", len(data.get("jobs") or [])

        return url, parse
    if ats == "workable":
        url = f"https://apply.workable.com/api/v1/widget/accounts/{quote(slug)}?details=true"

        def parse(text: str):
            data = json.loads(text)
            return data.get("name") or "", len(data.get("jobs") or [])

        return url, parse
    if ats == "personio":
        url = f"https://{quote(slug)}.jobs.personio.de/xml"

        def parse(text: str):
            root = ET.fromstring(text)
            positions = root.findall(".//position")
            name = ""
            first = positions[0].findtext("subcompany") if positions else ""
            return (first or "").strip(), len(positions)

        return url, parse
    url = f"https://{quote(slug)}.teamtailor.com/jobs.rss"

    def parse(text: str):
        root = ET.fromstring(text)
        channel = root.find("channel")
        name = (channel.findtext("title") if channel is not None else "") or ""
        items = root.findall(".//item")
        return name.strip(), len(items)

    return url, parse


# --------------------------------------------------------------------------- #
# ATS readers — every reader returns (company name, [normalized jobs])
# --------------------------------------------------------------------------- #


def _job(
    *,
    job_id: str,
    title: str,
    url: str,
    description: str = "",
    department: str = "",
    team: str = "",
    location: str = "",
    locations: list[str] | None = None,
    workplace: str = "",
    is_remote: bool | None = None,
    employment: str = "",
    posted: Any = None,
    salary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    salary = salary or {}
    if not salary.get("min") and not salary.get("max") and description:
        salary = extract_salary(description) or {}
    remote = is_remote
    if remote is None:
        haystack = f"{location} {workplace} {' '.join(locations or [])}".lower()
        remote = "remote" in haystack
    return {
        "jobId": str(job_id),
        "title": truncate(strip_html(title), 200),
        "department": truncate(department, 120),
        "team": truncate(team, 120),
        "location": truncate(location, 160),
        "locations": [truncate(loc, 160) for loc in (locations or [])][:12],
        "workplaceType": truncate(workplace, 40),
        "isRemote": bool(remote),
        "employmentType": truncate(employment, 60),
        "salaryMin": salary.get("min"),
        "salaryMax": salary.get("max"),
        "salaryCurrency": salary.get("currency"),
        "salaryPeriod": salary.get("period"),
        "salarySummary": truncate(salary.get("summary"), 80) if salary.get("summary") else "",
        "postedAt": iso_or_none(posted),
        "url": truncate(url, 500),
        "description": description,
    }


def read_greenhouse(text: str) -> tuple[str, list[dict[str, Any]]]:
    data = json.loads(text)
    jobs = []
    for item in data.get("jobs") or []:
        location = ((item.get("location") or {}).get("name") or "").strip()
        offices = [o.get("name") for o in (item.get("offices") or []) if o.get("name")]
        departments = [d.get("name") for d in (item.get("departments") or []) if d.get("name")]
        metadata = item.get("metadata") or []
        employment = ""
        if isinstance(metadata, list):
            for row in metadata:
                if str(row.get("name", "")).lower() in ("employment type", "job type"):
                    employment = row.get("value") or ""
        jobs.append(
            _job(
                job_id=item.get("id") or item.get("internal_job_id") or item.get("absolute_url", ""),
                title=item.get("title") or "",
                url=item.get("absolute_url") or "",
                description=strip_html(item.get("content") or ""),
                department=", ".join(departments),
                location=location,
                locations=list(dict.fromkeys([location, *offices])),
                employment=employment,
                posted=item.get("first_published") or item.get("updated_at"),
            )
        )
    return "", jobs


def read_lever(text: str) -> tuple[str, list[dict[str, Any]]]:
    data = json.loads(text)
    jobs = []
    for item in data if isinstance(data, list) else []:
        categories = item.get("categories") or {}
        locations = categories.get("allLocations") or ([categories.get("location")] if categories.get("location") else [])
        salary_raw = item.get("salaryRange") or {}
        salary = {}
        if salary_raw.get("min") or salary_raw.get("max"):
            interval = (salary_raw.get("interval") or "").lower()
            period = "HOUR" if "hour" in interval else "MONTH" if "month" in interval else "YEAR"
            salary = {
                "min": salary_raw.get("min"),
                "max": salary_raw.get("max"),
                "currency": salary_raw.get("currency"),
                "period": period,
                "summary": f"{salary_raw.get('min') or ''}–{salary_raw.get('max') or ''} {salary_raw.get('currency') or ''}".strip(),
            }
        jobs.append(
            _job(
                job_id=item.get("id") or item.get("hostedUrl", ""),
                title=item.get("text") or "",
                url=item.get("hostedUrl") or item.get("applyUrl") or "",
                description=item.get("descriptionPlain") or strip_html(item.get("description") or ""),
                department=categories.get("department") or "",
                team=categories.get("team") or "",
                location=categories.get("location") or "",
                locations=[loc for loc in locations if loc],
                workplace=item.get("workplaceType") or "",
                employment=categories.get("commitment") or "",
                posted=item.get("createdAt"),
                salary=salary,
            )
        )
    return "", jobs


def read_ashby(text: str) -> tuple[str, list[dict[str, Any]]]:
    data = json.loads(text)
    jobs = []
    for item in data.get("jobs") or []:
        if item.get("isListed") is False:
            continue
        salary: dict[str, Any] = {}
        compensation = item.get("compensation") or {}
        for component in compensation.get("summaryComponents") or []:
            if str(component.get("compensationType", "")).lower() != "salary":
                continue
            interval = (component.get("interval") or "").upper()
            period = "HOUR" if "HOUR" in interval else "MONTH" if "MONTH" in interval else "YEAR"
            salary = {
                "min": component.get("minValue"),
                "max": component.get("maxValue"),
                "currency": component.get("currencyCode"),
                "period": period,
                "summary": compensation.get("compensationTierSummary") or compensation.get("scrapeableCompensationSalarySummary") or "",
            }
            break
        if not salary:
            summary = compensation.get("compensationTierSummary") or ""
            if summary:
                salary = extract_salary(summary) or {}
        secondary = [loc.get("location") for loc in (item.get("secondaryLocations") or []) if loc.get("location")]
        jobs.append(
            _job(
                job_id=item.get("id") or item.get("jobUrl", ""),
                title=item.get("title") or "",
                url=item.get("jobUrl") or item.get("applyUrl") or "",
                description=item.get("descriptionPlain") or strip_html(item.get("descriptionHtml") or ""),
                department=item.get("department") or "",
                team=item.get("team") or "",
                location=item.get("location") or "",
                locations=list(dict.fromkeys([item.get("location") or "", *secondary])),
                workplace=item.get("workplaceType") or "",
                is_remote=item.get("isRemote"),
                employment=item.get("employmentType") or "",
                posted=item.get("publishedAt"),
                salary=salary,
            )
        )
    return "", jobs


def read_workable(text: str) -> tuple[str, list[dict[str, Any]]]:
    data = json.loads(text)
    jobs = []
    for item in data.get("jobs") or []:
        locations = [
            ", ".join(part for part in (loc.get("city"), loc.get("region"), loc.get("country")) if part)
            for loc in (item.get("locations") or [])
        ]
        primary = ", ".join(part for part in (item.get("city"), item.get("state"), item.get("country")) if part)
        jobs.append(
            _job(
                job_id=item.get("shortcode") or item.get("url", ""),
                title=item.get("title") or "",
                url=item.get("url") or item.get("shortlink") or "",
                description=strip_html(item.get("description") or ""),
                department=item.get("department") or item.get("function") or "",
                location=primary,
                locations=[loc for loc in locations if loc],
                is_remote=item.get("telecommuting"),
                employment=item.get("employment_type") or "",
                posted=item.get("published_on") or item.get("created_at"),
            )
        )
    return data.get("name") or "", jobs


def read_personio(text: str) -> tuple[str, list[dict[str, Any]]]:
    root = ET.fromstring(text)
    jobs = []
    company = ""
    for position in root.findall(".//position"):
        if not company:
            company = (position.findtext("subcompany") or "").strip()
        offices = [position.findtext("office") or ""]
        offices += [node.text or "" for node in position.findall("additionalOffices/office")]
        jobs.append(
            _job(
                job_id=position.findtext("id") or "",
                title=position.findtext("name") or "",
                url=position.findtext("applyUrl") or "",
                department=position.findtext("department") or "",
                location=position.findtext("office") or "",
                locations=[office for office in offices if office],
                employment=", ".join(
                    part for part in (position.findtext("employmentType"), position.findtext("schedule")) if part
                ),
                posted=position.findtext("createdAt"),
            )
        )
    return company, jobs


def read_teamtailor(text: str) -> tuple[str, list[dict[str, Any]]]:
    root = ET.fromstring(text)
    channel = root.find("channel")
    company = (channel.findtext("title") if channel is not None else "") or ""
    jobs = []
    for item in root.findall(".//item"):
        fields: dict[str, str] = {}
        for child in item:
            tag = child.tag.split("}")[-1].lower()
            if child.text and child.text.strip():
                fields.setdefault(tag, child.text.strip())
        # Teamtailor nests each place as <tt:locations><tt:location><tt:name>City</tt:name>
        locations: list[str] = []
        for node in item.iter():
            if node.tag.split("}")[-1].lower() != "location":
                continue
            for child in node:
                if child.tag.split("}")[-1].lower() == "name" and (child.text or "").strip():
                    locations.append(child.text.strip())
                    break
        primary = locations[0] if locations else ""
        if not locations:
            primary = ", ".join(
                part for part in (fields.get("city"), fields.get("country")) if part
            )
        jobs.append(
            _job(
                job_id=fields.get("guid") or fields.get("link") or fields.get("title", ""),
                title=fields.get("title") or "",
                url=fields.get("link") or "",
                description=strip_html(fields.get("description") or ""),
                department=fields.get("department") or "",
                location=primary,
                locations=list(dict.fromkeys(locations)),
                workplace=fields.get("remotestatus") or "",
                posted=fields.get("pubdate"),
            )
        )
    return company, jobs


BOARD_ENDPOINTS: dict[str, tuple[str, Any]] = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true", read_greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{token}?mode=json", read_lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true", read_ashby),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{token}?details=true", read_workable),
    "personio": ("https://{token}.jobs.personio.de/xml", read_personio),
    "teamtailor": ("https://{token}.teamtailor.com/jobs.rss", read_teamtailor),
}

BOARD_HOME = {
    "greenhouse": "https://job-boards.greenhouse.io/{token}",
    "lever": "https://jobs.lever.co/{token}",
    "ashby": "https://jobs.ashbyhq.com/{token}",
    "workable": "https://apply.workable.com/{token}/",
    "personio": "https://{token}.jobs.personio.de/",
    "teamtailor": "https://{token}.teamtailor.com/jobs",
}


async def read_board(fetcher: Fetcher, board: Board, include_descriptions: bool) -> tuple[str, list[dict[str, Any]], str]:
    template, reader = BOARD_ENDPOINTS[board.ats]
    url = template.format(token=quote(board.token), content="true" if include_descriptions else "false")
    response = await fetcher.get(url, accept="application/json,application/xml,text/xml,*/*")
    if not response.ok:
        raise RuntimeError(f"{ATS_LABELS[board.ats]} API answered {response.status or response.error}")
    company_name, jobs = reader(response.text)
    if not include_descriptions:
        for job in jobs:
            job["description"] = ""
    return (company_name or board.company_name), jobs, url


# --------------------------------------------------------------------------- #
# Delta state (what is new / closed since the previous run)
# --------------------------------------------------------------------------- #


async def load_state(key: str) -> dict[str, Any] | None:
    try:
        store = await Actor.open_key_value_store(name=STATE_STORE_NAME)
        value = await store.get_value(key)
    except Exception as exc:  # noqa: BLE001 - monitoring must work on a cold start
        Actor.log.warning(f"Could not read previous state for {key}: {exc}")
        return None
    return value if isinstance(value, dict) else None


async def save_state(key: str, job_map: dict[str, str], scanned_at: str, count: int) -> None:
    if len(job_map) > MAX_STORED_JOB_IDS:
        keep = sorted(job_map.items(), key=lambda item: item[1])[-MAX_STORED_JOB_IDS:]
        job_map = dict(keep)
    try:
        store = await Actor.open_key_value_store(name=STATE_STORE_NAME)
        await store.set_value(key, {"jobIds": job_map, "lastScan": scanned_at, "jobCount": count})
    except Exception as exc:  # noqa: BLE001
        Actor.log.warning(f"Could not save state for {key}: {exc}")


# --------------------------------------------------------------------------- #
# Company scan
# --------------------------------------------------------------------------- #


def compute_delta(
    jobs: list[dict[str, Any]],
    previous_ids: dict[str, str],
    *,
    has_previous: bool,
    new_within_days: int,
) -> tuple[set[str], dict[str, str], list[str], str]:
    """Which roles are new, when each was first seen, and which disappeared.

    With a previous run everything missing from it is new. On a cold start there is
    nothing to compare against, so only postings from the last `new_within_days`
    count as new; the rest are recorded as already seen.
    """
    scanned_at = now_iso()
    today = now()
    current_ids = {job["jobId"] for job in jobs}
    new_ids: set[str] = set()
    first_seen: dict[str, str] = {}
    for job in jobs:
        job_id = job["jobId"]
        if job_id in previous_ids:
            first_seen[job_id] = previous_ids[job_id]
            continue
        first_seen[job_id] = scanned_at
        if not has_previous:
            posted = parse_date(job.get("postedAt"))
            if not posted or (today - posted).days > new_within_days:
                continue
        new_ids.add(job_id)
    closed = [job_id for job_id in previous_ids if job_id not in current_ids]
    return new_ids, first_seen, closed, scanned_at


def momentum_label(open_roles: int, new_roles: int, closed_roles: int) -> str:
    if open_roles == 0:
        return "no open roles"
    if new_roles == 0 and closed_roles > 0 and closed_roles >= open_roles * 0.2:
        return "cooling"
    if new_roles == 0:
        return "quiet"
    if new_roles >= max(3, int(open_roles * 0.2)):
        return "strong hiring"
    return "steady hiring"


def summarise_jobs(jobs: list[dict[str, Any]], new_ids: set[str]) -> dict[str, Any]:
    departments: dict[str, int] = {}
    locations: dict[str, int] = {}
    for job in jobs:
        key = job["department"] or job["team"] or "Unspecified"
        departments[key] = departments.get(key, 0) + 1
        for loc in (job["locations"] or [job["location"]]):
            if loc:
                locations[loc] = locations.get(loc, 0) + 1
                break
    days = [d for d in (days_since(job["postedAt"]) for job in jobs) if d is not None]
    salary_known = sum(1 for job in jobs if job["salaryMin"] or job["salaryMax"])
    remote = sum(1 for job in jobs if job["isRemote"])
    return {
        "openRoles": len(jobs),
        "departments": dict(sorted(departments.items(), key=lambda kv: -kv[1])[:12]),
        "topLocations": [
            {"location": name, "roles": count}
            for name, count in sorted(locations.items(), key=lambda kv: -kv[1])[:8]
        ],
        "remoteRoles": remote,
        "remoteShare": round(remote / len(jobs), 3) if jobs else 0,
        "salaryDisclosedRoles": salary_known,
        "salaryDisclosedShare": round(salary_known / len(jobs), 3) if jobs else 0,
        "medianDaysOpen": sorted(days)[len(days) // 2] if days else None,
        "newestPostingDaysAgo": min(days) if days else None,
        "oldestPostingDaysAgo": max(days) if days else None,
        "newRoleIds": len(new_ids),
    }


class Scanner:
    def __init__(self, fetcher: Fetcher, cfg: dict[str, Any]) -> None:
        self.fetcher = fetcher
        self.cfg = cfg
        self.resolver = BoardResolver(fetcher, probe=cfg["detectAts"])

    async def scan(self, raw_input: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        scanned_at = now_iso()
        company: dict[str, Any] = {
            "recordType": "company",
            "input": raw_input,
            "company": "",
            "domain": "",
            "ats": None,
            "boardToken": None,
            "boardUrl": None,
            "detection": None,
            "status": "ok",
            "error": None,
            "openRoles": 0,
            "jobsReturned": 0,
            "newRoles": 0,
            "closedRoles": 0,
            "firstRun": True,
            "hiringMomentum": None,
            "departments": {},
            "topLocations": [],
            "remoteRoles": 0,
            "remoteShare": 0,
            "salaryDisclosedRoles": 0,
            "salaryDisclosedShare": 0,
            "medianDaysOpen": None,
            "newestPostingDaysAgo": None,
            "oldestPostingDaysAgo": None,
            "notes": [],
            "scannedAt": scanned_at,
            "actorVersion": ACTOR_VERSION,
        }
        job_records: list[dict[str, Any]] = []

        board, notes = await self.resolver.resolve(raw_input)
        company["notes"] = notes
        if board is None:
            company["status"] = "error"
            label = registrable_label(domain_of(normalize_url(raw_input)))
            company["company"] = label.replace("-", " ").title() if label else raw_input
            company["domain"] = domain_of(normalize_url(raw_input))
            company["error"] = (
                "no public job board found (no Greenhouse, Lever, Ashby, Workable, Personio or "
                "Teamtailor board answered for this company)"
            )
            return company, job_records

        company["domain"] = board.domain or (
            "" if board.method == "board-url" else domain_of(normalize_url(raw_input))
        )
        company["detection"] = board.as_dict()
        company["boardUrl"] = BOARD_HOME[board.ats].format(token=board.token)

        try:
            board_name, jobs, endpoint = await read_board(
                self.fetcher, board, include_descriptions=self.cfg["includeDescriptions"]
            )
        except Exception as exc:  # noqa: BLE001 - a broken board must not kill the run
            company["status"] = "error"
            company["error"] = truncate(str(exc), 300)
            company["ats"] = ATS_LABELS[board.ats]
            company["boardToken"] = board.token
            return company, job_records

        company["ats"] = ATS_LABELS[board.ats]
        company["boardToken"] = board.token
        company["company"] = (
            board_name
            or board.company_name
            or (registrable_label(company["domain"]).title() if company["domain"] else "")
            or board.token.replace("-", " ").title()
        )
        company["apiEndpoint"] = truncate(endpoint, 300)

        jobs.sort(key=lambda job: job["postedAt"] or "", reverse=True)
        max_jobs = self.cfg["maxJobsPerCompany"]
        state_key = f"{STATE_KEY_PREFIX}{board.ats}-{board.token.lower()}"
        previous = await load_state(state_key)
        previous_ids: dict[str, str] = (previous or {}).get("jobIds") or {}

        new_ids, first_seen, closed, scanned_at_state = compute_delta(
            jobs,
            previous_ids,
            has_previous=previous is not None,
            new_within_days=self.cfg["newWithinDays"],
        )
        summary = summarise_jobs(jobs, new_ids)
        company.update(summary)
        company["newRoles"] = len(new_ids)
        company["closedRoles"] = len(closed)
        company["firstRun"] = previous is None
        company["hiringMomentum"] = momentum_label(len(jobs), len(new_ids), len(closed))

        for job in jobs[:max_jobs]:
            if self.cfg["onlyNewSinceLastRun"] and job["jobId"] not in new_ids:
                continue
            record = {
                "recordType": "job",
                "company": company["company"],
                "companyDomain": company["domain"],
                "ats": company["ats"],
                "boardToken": board.token,
                "jobId": job["jobId"],
                "title": job["title"],
                "department": job["department"],
                "team": job["team"],
                "location": job["location"],
                "locations": job["locations"],
                "workplaceType": job["workplaceType"],
                "isRemote": job["isRemote"],
                "employmentType": job["employmentType"],
                "salaryMin": job["salaryMin"],
                "salaryMax": job["salaryMax"],
                "salaryCurrency": job["salaryCurrency"],
                "salaryPeriod": job["salaryPeriod"],
                "salarySummary": job["salarySummary"],
                "postedAt": job["postedAt"],
                "daysOpen": days_since(job["postedAt"]),
                "url": job["url"],
                "isNew": job["jobId"] in new_ids,
                "firstSeenAt": first_seen.get(job["jobId"], scanned_at),
                "scannedAt": scanned_at,
            }
            if self.cfg["includeDescriptions"] and job["description"]:
                record["description"] = truncate(job["description"], 4000)
            job_records.append(record)

        await save_state(state_key, first_seen, scanned_at_state, len(jobs))
        company["jobsReturned"] = len(job_records)
        return company, job_records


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


async def charge(event: str, *, idempotency_key: str) -> bool:
    try:
        result = await Actor.charge(event_name=event, idempotency_key=idempotency_key)
        return not getattr(result, "event_charge_limit_reached", False)
    except Exception as exc:  # noqa: BLE001 - billing must never break a scan
        Actor.log.warning(f"Charge for '{event}' skipped: {exc}")
        return True


def dedupe_targets(payload: dict[str, Any]) -> list[str]:
    targets: list[str] = []
    raw_companies = payload.get("companies") or []
    if isinstance(raw_companies, str):
        raw_companies = [line.strip() for line in raw_companies.splitlines()]
    for item in raw_companies:
        text = str(item).strip()
        if text:
            targets.append(text)

    for board in payload.get("boards") or []:
        if not isinstance(board, dict):
            continue
        ats = str(board.get("ats") or "").strip().lower()
        token = str(board.get("token") or "").strip()
        if ats in SUPPORTED_ATS and token:
            targets.append(BOARD_HOME[ats].format(token=token))

    seen: set[str] = set()
    unique: list[str] = []
    for target in targets:
        key = target.lower().rstrip("/")
        if key not in seen:
            seen.add(key)
            unique.append(target)
    return unique


async def main() -> None:
    async with Actor:
        payload = await load_input()
        targets = dedupe_targets(payload)
        if not targets:
            await Actor.fail(status_message="No companies or boards provided.")
            return

        cfg = {
            "maxJobsPerCompany": max(1, min(int(payload.get("maxJobsPerCompany", 150) or 150), 1000)),
            "includeDescriptions": bool(payload.get("includeDescriptions", False)),
            "onlyNewSinceLastRun": bool(payload.get("onlyNewSinceLastRun", False)),
            "newWithinDays": max(1, min(int(payload.get("newWithinDays", 7) or 7), 90)),
            "detectAts": bool(payload.get("detectAts", True)),
            "egress": egress.read_config(payload),
        }
        gate: egress.EgressConfig = cfg["egress"]
        if gate.unblocker:
            await egress.resolve_proxy(gate, Actor, payload)
            if gate.proxy_url:
                Actor.log.info(f"Unblocker fallback: blocked pages only, budget {gate.budget_bytes} bytes")
            else:
                Actor.log.warning(f"Unblocker fallback requested but no proxy URL: {gate.last_error}")
        Actor.log.info(
            f"Scanning {len(targets)} company target(s) | jobs/company={cfg['maxJobsPerCompany']} "
            f"| descriptions={cfg['includeDescriptions']} | onlyNew={cfg['onlyNewSinceLastRun']}"
        )

        semaphore = asyncio.Semaphore(MAX_CONCURRENT_COMPANIES)
        counts = {"scanned": 0, "ok": 0, "failed": 0, "jobs": 0, "new": 0}
        stopped_early = False

        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
            headers={"User-Agent": BROWSER_USER_AGENT},
        ) as client:
            fetcher = Fetcher(client)
            fetcher.attach_egress(gate)
            scanner = Scanner(fetcher, cfg)

            async def run_one(target: str) -> None:
                nonlocal stopped_early
                async with semaphore:
                    if stopped_early:
                        return
                    try:
                        company, jobs = await scanner.scan(target)
                    except Exception as exc:  # noqa: BLE001
                        Actor.log.exception(f"Scan failed for {target}")
                        company, jobs = (
                            {
                                "recordType": "company",
                                "input": target,
                                "company": "",
                                "status": "error",
                                "error": f"{type(exc).__name__}: {truncate(exc, 200)}",
                                "scannedAt": now_iso(),
                                "actorVersion": ACTOR_VERSION,
                            },
                            [],
                        )
                    if company.get("status") == "error":
                        company["charged"] = False
                    await Actor.push_data(company)
                    if jobs:
                        await Actor.push_data(jobs)
                    counts["scanned"] += 1
                    counts["jobs"] += len(jobs)
                    counts["new"] += sum(1 for job in jobs if job.get("isNew"))
                    if company.get("status") == "error":
                        counts["failed"] += 1
                        Actor.log.info(f"[failed] {target}: {company.get('error')} (no charge)")
                        return

                    counts["ok"] += 1
                    Actor.log.info(
                        f"[{counts['scanned']}/{len(targets)}] {company.get('company')} "
                        f"({company.get('ats')}) -> {company.get('openRoles')} open, "
                        f"{company.get('newRoles')} new, {company.get('closedRoles')} closed"
                    )
                    key = f"company:{company.get('ats')}:{company.get('boardToken')}"
                    if not await charge(EVENT_COMPANY_SCANNED, idempotency_key=key):
                        stopped_early = True
                        Actor.log.warning("Per-run spending limit reached; stopping early.")

            await asyncio.gather(*(run_one(target) for target in targets))

        summary = {
            "requested": len(targets),
            "companiesScanned": counts["scanned"],
            "companiesOk": counts["ok"],
            "companiesFailed": counts["failed"],
            "jobsReturned": counts["jobs"],
            "newJobs": counts["new"],
            "stoppedEarly": stopped_early,
            "generatedAt": now_iso(),
            "actorVersion": ACTOR_VERSION,
        }
        summary.update(gate.summary())
        report_md = report.render_markdown(
            title="Hiring signal scan",
            subtitle=f"{counts['ok']} of {len(targets)} board(s) · {summary['generatedAt']}",
            summary=summary,
            notes=[gate.line() or "",
                   "New and closed roles are computed against the previous run stored in the key-value store."],
            footer="Job Board Tracker · Apify Actor v" + ACTOR_VERSION,
        )
        report_html = report.render_html(
            title="Hiring signal scan",
            subtitle=f"{counts['ok']} of {len(targets)} board(s)",
            summary=summary,
            notes=[gate.line() or ""],
            footer="Job Board Tracker · Apify Actor v" + ACTOR_VERSION,
        )
        summary.update(await report.publish(Actor, report_md, report_html))
        await Actor.set_value("SUMMARY", summary)
        await egress.aclose()
        message = (
            f"Scanned {counts['ok']}/{len(targets)} company board(s): {counts['jobs']} job record(s), "
            f"{counts['new']} new. {counts['failed']} could not be read and were not charged."
        )
        if stopped_early:
            message += " Stopped early: per-run spending limit reached."
        Actor.log.info(message)


if __name__ == "__main__":
    asyncio.run(main())
