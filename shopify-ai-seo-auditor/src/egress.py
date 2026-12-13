"""Partial unblocker fallback — a blocked page, and only a blocked page, is retried.

Why partial matters (cost, 20-page audit):
  * residential proxy  $8/GB    -> 20 pages x 300KB = 6MB = $0.048, i.e. the whole
    $0.05 sale price. Never the default.
  * Apify Unblocker    $1.5/1000 -> $0.0015 per request; 20 requests = $0.03.
  * only blocked pages (usually 0-3) -> at most $0.0045.
So this module is deliberately narrow: it fires only after a plain HTTP attempt
came back looking blocked, it sends at most `maxBytes` per page, and it stops
entirely once the per-run byte budget is used. The counters land in the run
summary so the operator can see what the fallback cost.

No API keys, no third-party service: the proxy URL comes from the run's own
Apify proxy configuration (group UNBLOCKER) or from an explicit `proxyUrls`
entry the user already configured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

# Statuses a site uses to say "not for you" rather than "this does not exist".
BLOCK_STATUSES = (401, 403, 406, 429, 503)

# Phrases that only appear on an interstitial, never on a real product page.
CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "checking your browser",
    "cf-browser-verification",
    "cf-challenge",
    "challenge-platform",
    "enable javascript and cookies to continue",
    "please verify you are a human",
    "captcha",
    "access denied",
    "temporarily blocked",
    "unusual traffic",
)

DEFAULT_MAX_BYTES = 300_000
DEFAULT_BUDGET_BYTES = 2_000_000
DEFAULT_TIMEOUT = 25.0


def looks_blocked(status: int | None, text: str | None) -> bool:
    """A blocked response: a refusal status, or an interstitial page."""
    if status is None:
        return False
    if status in BLOCK_STATUSES:
        return True
    body = (text or "")[:4000].lower()
    if not body:
        return False
    return any(marker in body for marker in CHALLENGE_MARKERS)


@dataclass
class EgressConfig:
    """What the input allows, and what has been spent so far."""

    unblocker: bool = False
    proxy_url: str | None = None
    max_bytes: int = DEFAULT_MAX_BYTES
    budget_bytes: int = DEFAULT_BUDGET_BYTES
    timeout: float = DEFAULT_TIMEOUT
    attempts: int = 0
    saved: int = 0
    used_bytes: int = 0
    budget_exhausted: bool = False
    last_error: str | None = None
    footer: list[str] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return bool(self.unblocker and self.proxy_url and not self.budget_exhausted)

    def summary(self) -> dict[str, Any]:
        return {
            "unblockerEnabled": bool(self.unblocker and self.proxy_url),
            "unblockerAttempts": self.attempts,
            "unblockerPagesSaved": self.saved,
            "unblockerBytes": self.used_bytes,
            "unblockerBudgetBytes": self.budget_bytes,
            "unblockerBudgetExhausted": self.budget_exhausted,
            "unblockerLastError": self.last_error,
        }

    def line(self) -> str | None:
        if not (self.attempts or self.unblocker):
            return None
        if not self.proxy_url:
            return "Unblocker fallback requested but no proxy URL was available; every page was read over plain HTTP."
        return (
            f"Unblocker fallback: {self.attempts} blocked page(s) retried, {self.saved} recovered, "
            f"{self.used_bytes} bytes (budget {self.budget_bytes})."
        )


def read_config(payload: dict[str, Any] | None) -> EgressConfig:
    """Read the input. Off unless asked for: no surprise proxy spend."""
    payload = payload or {}
    raw = payload.get("unblockerFallback")
    enabled = bool(raw) if raw is not None else False
    max_bytes = _clamp(payload.get("unblockerMaxBytes"), DEFAULT_MAX_BYTES, 20_000, 2_000_000)
    budget = _clamp(payload.get("unblockerBudgetBytes"), DEFAULT_BUDGET_BYTES, 50_000, 20_000_000)
    cfg = EgressConfig(unblocker=enabled, max_bytes=max_bytes, budget_bytes=budget)
    explicit = payload.get("unblockerProxyUrl")
    if isinstance(explicit, str) and explicit.startswith(("http://", "https://")):
        cfg.proxy_url = explicit
    return cfg


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


async def resolve_proxy(cfg: EgressConfig, actor: Any, payload: dict[str, Any]) -> EgressConfig:
    """Fill cfg.proxy_url from the run's Apify proxy setting, if allowed.

    The unblocker group is requested only for this fallback; a general proxy
    configuration from the input is honoured first, because that is the user's
    own choice and their own cost.
    """
    if cfg.proxy_url or not cfg.unblocker:
        return cfg
    explicit = (payload or {}).get("proxyConfiguration") or {}
    try:
        proxy_config = await actor.create_proxy_configuration(
            actor_proxy_input={
                "useApifyProxy": True,
                "apifyProxyGroups": ["UNBLOCKER"],
                **({"apifyProxyCountry": explicit["apifyProxyCountry"]} if explicit.get("apifyProxyCountry") else {}),
            }
        )
        url = await proxy_config.new_url()
        if url:
            cfg.proxy_url = url
    except Exception as exc:  # noqa: BLE001 - a missing proxy plan must not fail the run
        cfg.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
    return cfg


client_holder: dict[str, httpx.AsyncClient] = {}


def _client_for(cfg: EgressConfig) -> httpx.AsyncClient:
    client = client_holder.get("client")
    if client is None:
        client = httpx.AsyncClient(
            proxy=cfg.proxy_url,
            follow_redirects=True,
            timeout=httpx.Timeout(cfg.timeout),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            headers={"Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                     "Accept-Language": "en-US,en;q=0.9"},
        )
        client_holder["client"] = client
    return client


async def aclose() -> None:
    client = client_holder.pop("client", None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001
            pass


async def fetch(
    cfg: EgressConfig,
    url: str,
    *,
    user_agent: str | None = None,
    max_bytes: int | None = None,
) -> dict[str, Any] | None:
    """One attempt through the unblocker. None means "do not use this result"."""
    if not cfg.enabled:
        return None
    cap = min(max_bytes or cfg.max_bytes, cfg.max_bytes)
    if cfg.used_bytes >= cfg.budget_bytes:
        cfg.budget_exhausted = True
        return None
    cfg.attempts += 1
    headers = {"User-Agent": user_agent} if user_agent else {}
    try:
        client = _client_for(cfg)
        async with client.stream("GET", url, headers=headers) as response:
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= cap:
                    break
            body = b"".join(chunks)[:cap]
            cfg.used_bytes += len(body)
            if cfg.used_bytes >= cfg.budget_bytes:
                cfg.budget_exhausted = True
            encoding = response.encoding or "utf-8"
            try:
                text = body.decode(encoding, "replace")
            except (LookupError, UnicodeDecodeError):
                text = body.decode("utf-8", "replace")
            return {
                "status": response.status_code,
                "finalUrl": str(response.url),
                "text": text,
                "contentType": response.headers.get("content-type", ""),
                "bytes": len(body),
                "headers": {k.lower(): v for k, v in response.headers.items()},
                "viaUnblocker": True,
            }
    except httpx.TimeoutException:
        cfg.last_error = "unblocker timeout"
        return None
    except Exception as exc:  # noqa: BLE001
        cfg.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
        return None


def note_saved(cfg: EgressConfig) -> None:
    cfg.saved += 1


def describe(cfg: EgressConfig) -> Iterable[str]:
    line = cfg.line()
    return [line] if line else []
