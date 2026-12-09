# Shopify AI-Search, SEO & Lead Qualifier

**First 250 audits free with Apify's $5 monthly credit · Blocked/failed sites are not charged**

Audit any Shopify store for how it shows up in Google **and** in AI answer engines (ChatGPT Search, Claude, Perplexity, Google AI Overviews) — then score the store as a sales lead.

No browser, no proxies, no JavaScript rendering: pure HTTP requests, so a run costs cents and finishes in seconds per store. Give it a URL, get a scored audit: robots.txt and AI-crawler access, JSON-LD coverage, meta and alt gaps, a contactable email, and a prioritised fix list you can send to a prospect today.

## What it checks

| Area | What the audit measures |
| --- | --- |
| **Shopify detection** | `x-shopid` header, `cdn.shopify.com` assets, `Shopify.theme` globals, `/meta.json`, open `/products.json` |
| **Catalogue** | Product count (from `products.json` and the Shopify product sitemap), sampled titles/handles/prices, price min–max–median, in-stock count |
| **Structured data** | JSON-LD blocks on the homepage and sampled product pages: `Product`, `Offer` (price, currency, availability), `AggregateRating`, `BreadcrumbList`, `Organization`; per-field gaps and parse errors |
| **On-page SEO** | Title length, meta description length, H1 count, image `alt` coverage rate, canonical, `noindex` |
| **AI crawler access** | `robots.txt` rules for **GPTBot**, **ClaudeBot**, **PerplexityBot**, **OAI-SearchBot**, plus sitemap declarations |
| **Contactability** | Business email from the homepage or contact page, MX verification over DNS-over-HTTPS, social profiles (Instagram, Facebook, TikTok, Pinterest, YouTube, X, LinkedIn, Threads) |
| **Scoring** | 0–100 SEO score with a six-part breakdown, a prioritised fix list, and a lead-quality tier (A/B/C) |

## Who it is for

- **SEO / AEO agencies** building a prospect list: audit 1,000 stores, sort by lead tier, and only email the ones with a verified inbox and real headroom.
- **Freelancers** who need a concrete, data-backed first message instead of "I noticed your site could be better".
- **Shopify app makers and agencies** doing monthly client reporting: schedule the Actor monthly and compare scores over time.
- **Store owners** checking whether AI shopping assistants can actually read their catalogue.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `storeUrls` | array of strings | — (required) | Store homepages, one per line, e.g. `https://www.example-store.com` |
| `checkProductsCount` | integer 0–50 | `10` | Product pages to fetch per store. `0` = homepage only (fastest). |
| `extractContact` | boolean | `true` | Find email/socials and verify the mail domain via MX over DNS-over-HTTPS |

```json
{
  "storeUrls": ["https://www.coloradobushcraft.com/"],
  "checkProductsCount": 10,
  "extractContact": true
}
```

You only need the homepage URL. The Actor discovers `products.json`, `robots.txt`, `sitemap.xml`, product handles and the contact page itself.

## Output

One record per store. Example (real run against `https://www.coloradobushcraft.com/` with `checkProductsCount: 3`, trimmed):

```json
{
  "storeUrl": "https://coloradobushcraft.com/",
  "domain": "coloradobushcraft.com",
  "auditedAt": "2026-12-09T04:11:30+00:00",
  "status": "ok",
  "https": true,
  "responseTimeMs": 502,
  "shopify": {
    "isShopify": true,
    "confidence": "high",
    "signals": ["cdn.shopify.com asset", "shopify-section markup", "Shopify.theme JS global", "/meta.json answered", "products.json endpoint open"],
    "name": "Colorado Bushcraft",
    "currency": "USD",
    "productCountSampled": 3,
    "productCountEstimate": 69,
    "countBasis": "sitemap product URLs (1 sitemap file(s))",
    "priceMin": 35.0,
    "priceMax": 60.0,
    "priceMedian": 45.0,
    "priceBasis": "sampled 3 product(s)"
  },
  "homepage": {
    "title": "Colorado Bushcraft",
    "titleLength": 18,
    "metaDescriptionLength": 277,
    "h1Count": 1,
    "images": 68,
    "imagesMissingAlt": 33,
    "imageAltMissingRate": 48.5,
    "canonicalMatchesPage": true,
    "noindex": false
  },
  "homepageJsonLd": { "blocks": 0, "types": {}, "parseErrors": [], "hasProduct": false },
  "productPages": {
    "sampled": 3,
    "withProductSchema": 3,
    "withOffer": 3,
    "withPrice": 3,
    "withAggregateRating": 0,
    "withBreadcrumb": 0,
    "withParseErrors": 0,
    "avgTitleLength": 91,
    "missingFields": {}
  },
  "aiCrawlerAccess": {
    "robotsTxtFound": true,
    "bots": {
      "GPTBot":          { "status": "allowed-by-wildcard", "blocked": false, "namedInRobotsTxt": false },
      "ClaudeBot":       { "status": "allowed-by-wildcard", "blocked": false, "namedInRobotsTxt": false },
      "PerplexityBot":   { "status": "allowed-by-wildcard", "blocked": false, "namedInRobotsTxt": false },
      "OAI-SearchBot":   { "status": "allowed-by-wildcard", "blocked": false, "namedInRobotsTxt": false }
    },
    "blockedCount": 0,
    "blocked": []
  },
  "contact": {
    "emails": ["sales@coloradobushcraft.com"],
    "deliverableEmails": ["sales@coloradobushcraft.com"],
    "bestEmail": "sales@coloradobushcraft.com",
    "mx": { "storeDomain": { "checked": true, "hasMx": true, "records": ["0 mail.coloradobushcraft.com."] } },
    "socials": {
      "instagram": "https://www.instagram.com/coloradobushcraft/",
      "facebook": "https://www.facebook.com/coloradobushcraftstore",
      "pinterest": "https://www.pinterest.com/cobushcraft/"
    },
    "hasContactRoute": true
  },
  "seoScore": 85,
  "seoGrade": "A",
  "scoreBreakdown": {
    "aiCrawlerAccess": { "points": 20.0, "max": 20 },
    "structuredData": { "points": 18.0, "max": 25 },
    "onPageMeta": { "points": 17.0, "max": 20 },
    "imageAltText": { "points": 5.2, "max": 10 },
    "technical": { "points": 10.0, "max": 10 },
    "contactability": { "points": 15.0, "max": 15 }
  },
  "priorityFixes": [
    { "priority": 1, "severity": "medium", "area": "structured-data", "issue": "No AggregateRating in structured data",
      "why": "Star ratings are the single biggest click-through booster in shopping results.",
      "fix": "Expose real review counts and ratings as aggregateRating (only if reviews are shown on-page)." },
    { "priority": 2, "severity": "medium", "area": "structured-data", "issue": "No BreadcrumbList markup",
      "why": "Breadcrumbs give AI crawlers the category path that product recommendations depend on.",
      "fix": "Add BreadcrumbList JSON-LD to collection and product templates." },
    { "priority": 3, "severity": "medium", "area": "meta", "issue": "Homepage: Meta description is 277 chars (truncated at ~160)",
      "why": "The homepage sets the pattern for how the whole store is described to search and AI.",
      "fix": "Rewrite the title/meta description with the primary keyword and a clear reason to click." }
  ],
  "leadQuality": {
    "tier": "B",
    "score": 60,
    "reasons": ["69 products indexed", "Verified inbox: sales@coloradobushcraft.com", "SEO score 85/100"]
  }
}
```

### Field notes

- `productPages.sampled` counts pages that actually returned HTML; a page that failed is listed with its `error` and excluded from ratios.
- `aiCrawlerAccess.bots[*].status` is one of `allowed`, `allowed-by-wildcard`, `not-specified` (no rule at all — crawlable by default) or `blocked`.
- `contact.mx.byEmail` holds the MX result per address, so you can tell a real inbox from a decorative one.
- `leadQuality.tier` = **A** (real catalogue ≥ 10 products, reachable owner, score below 80 — i.e. something worth fixing), **B** (reachable store, smaller or already strong), **C** (no outreach route or not a Shopify store).
- A store that cannot be fetched (403 bot wall, DNS failure) still produces a record with `status: "error"`, `seoScore: null` and the reason, so a 1,000-store list never has silent holes — and it is not charged. `robots.txt` and AI crawler access are still reported in that case, because a 403 homepage often hides a very readable robots.txt.
- Scores are `null`, never fake zeros, when a store could not be audited.

## Pricing

This Actor uses **pay per event**: you pay only when a store has actually been audited and its record is in the dataset. **A store that comes back `status: "error"` (403 bot wall, DNS failure, timeout) is reported to you and never charged.**

| Event | Price | What it covers |
| --- | --- | --- |
| `store-audited` (primary) | **$0.02 per store** | Homepage, catalogue, robots.txt, sitemap, up to `checkProductsCount` product pages, contact + MX, full JSON record |
| `apify-actor-start` | keep at the platform default | Container start |
| `apify-default-dataset-item` | **remove** | The per-record charge is already covered by `store-audited` |

**Why $0.02:** a 1,000-store run costs the user $20 and gives an agency a fully scored, contactable prospect list — the same list sells for hundreds at lead vendors. For comparison, 1,000 store audits at list price use well under **$1 of platform usage** at 512 MB (roughly 10–15 HTTP requests and 5–20 s per store), so the margin is comfortable at $0.02.

Your payout is 80% of revenue minus platform usage. At $0.02 per store that is roughly **$0.014 net per audited store** (~$14 per 1,000 stores) for paying users. Users on Apify's free plan generate no revenue and no cost for you.

Suggested monetization setup: `store-audited` **$0.02**, minimum max-cost per run $0.20 (so a run can audit at least 10 stores), and no charge for `apify-default-dataset-item`.

## How agencies use it

1. **Prospect list in one run.** Paste 200 store URLs from a niche (e.g. Shopify stores selling waxed canvas bags), run with `checkProductsCount: 3`, then sort the dataset by `leadQuality.tier` and `seoScore`.
2. **Write the first line of the email from the data.** `priorityFixes[0].issue` plus `productPages.withAggregateRating` gives a specific, verifiable observation instead of a generic pitch.
3. **Monthly client reporting.** Schedule a monthly run on a client's store and compare `seoScore` and `productPages.withProductSchema` month over month.
4. **Before/after a fix.** Fix the schema template, re-run, and show the score change.

## What it does not do

- **No JavaScript rendering.** Marketplaces, review widgets and some theme apps inject JSON-LD client-side; those are reported as missing. That is intentional (it is what most AI crawlers see), and it keeps the run cheap.
- **Robots and sitemap are read at the domain root** (`/robots.txt`, `/sitemap.xml`), which is where crawlers look. Stores hosted on a sub-path of a shared domain are therefore judged by the host's root files.
- **No CAPTCHA solving and no login.** Password-protected or bot-walled stores come back with `status: "error"` and the HTTP status.
- **Estimates, not guarantees.** `productCountEstimate` comes from the product sitemap; prices come from the sampled products only (`priceBasis` says how many).
- Only publicly reachable pages are requested, at a polite rate (one request at a time per store, 3 stores in parallel). Honour the target site's terms when you run it against a list.

## Local development

```bash
pip install -r requirements.txt
python -m src.main input.json     # or set INPUT_JSON='{"storeUrls":["https://example.com"]}'
```

On your machine, `Actor.charge()` only logs a warning — a local test run behaves exactly like a paid run, without billing. Results land in `storage/datasets/default/`.
