# Shopify SEO Audit: Can ChatGPT Read Your Store?

**I built this because the same five checks decide it every time: robots.txt, the bot wall, the product markup, llms.txt, and the price in the store's own feed. Doing them by hand is about 20 minutes a store. Here it is one run, and every finding names the page, the bot or the number behind it.**

Paste one Shopify URL. You get a 0-100 score, what AI assistants can and cannot read on each product page, and a fix list in the order worth doing. It also returns a contactable email, so if you audit stores for a living, one run gives you a prospect and the first line of the email.

**Run a free 100-store check first.** Apify's $5 monthly credit covers 100 stores at $0.05 each, so a whole niche can be audited before you pay anything extra. If a store blocks the crawler, the run is $0 - you are charged only when a store actually came back with a report.

> **$0.50 per run by default - about 10 stores.** Raise **Maximum cost per run** before a bigger batch ($5 for 100 stores, $50 for 1,000); the run stops cleanly at the limit and marks `stoppedEarly`.

No browser, no proxies, no JavaScript rendering: 5 to 20 seconds per store.

## What it checks

| Area | What the audit measures |
| --- | --- |
| **Shopify detection** | `x-shopid` header, `cdn.shopify.com` assets, `Shopify.theme` globals, `/meta.json`, open `/products.json` |
| **Catalogue** | Product count (from `products.json` and the Shopify product sitemap), sampled titles/handles/prices, price min–max–median, in-stock count |
| **Product data truth** | Reads `/products.json` and each product page, then compares the **feed price and stock with the JSON-LD**. A mismatch is reported only when the markup price matches no variant, so normal variant pricing is never flagged; stock is compared for single-variant products, where the feed has one answer |
| **Structured data** | JSON-LD blocks on the homepage and sampled product pages: `Product`, `Offer` (price, currency, availability), `AggregateRating`, `BreadcrumbList`, `Organization`; per-field gaps and parse errors |
| **AI crawler access** | `robots.txt` rules for **15 crawlers**, split by role: 9 **answer bots** (`OAI-SearchBot`, `ChatGPT-User`, `ClaudeBot`, `Claude-SearchBot`, `Claude-User`, `PerplexityBot`, `Perplexity-User`, `Bingbot`, `DuckDuckBot`) and 6 **training bots** (`GPTBot`, `Google-Extended`, `Applebot-Extended`, `CCBot`, `Meta-ExternalAgent`, `Amazonbot`). Sampled paths (`/`, the audited path, `/products/`, `/blog/`) decide full vs partial blocks; **blocking a training bot is reported and never scored as an error** |
| **Bot firewall** | Fetches the store as `OAI-SearchBot`, `PerplexityBot` and `ClaudeBot` and reports a 403/429/503 wall that robots.txt never shows |
| **Discovery files** | `/llms.txt` and `/llms-full.txt`: present, **soft-404** (a 200 that serves the theme's HTML), title line, summary block, markdown links, sections, size and markup contamination |
| **On-page SEO** | Title length, meta description length, H1 count, image `alt` coverage rate, canonical, `noindex` |
| **Contactability** | Business email from the homepage or contact page, MX verification over DNS-over-HTTPS, social profiles (Instagram, Facebook, TikTok, Pinterest, YouTube, X, LinkedIn, Threads) |
| **Scoring** | 0–100 SEO score with a six-part breakdown (feed mismatches cost up to 30% of the structured-data component), a prioritised fix list, and a lead-quality tier (A/B/C) |

## Who it is for

- **Agencies and freelancers selling SEO to Shopify stores** — stop opening with "I noticed your site could be better". Open with "your runner page tells ChatGPT a price you stopped selling".
- **Store owners** who asked ChatGPT or Perplexity about their own niche and did not see themselves in the answer.
- **Shopify app makers and agencies doing client reporting** — schedule a monthly run and show the score move instead of describing it.
- **Anyone building a prospect list** — audit 1,000 stores, sort by lead tier, and email only the ones with a verified inbox and real headroom.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `storeUrls` | array of strings | — (required) | Store homepages, one per line, e.g. `https://www.example-store.com` |
| `checkProductsCount` | integer 0–50 | `10` | Product pages to fetch per store. `0` = homepage only (fastest). |
| `extractContact` | boolean | `true` | Find email/socials and verify the mail domain via MX over DNS-over-HTTPS |
| `checkDiscoveryFiles` | boolean | `true` | Fetch `/llms.txt` and `/llms-full.txt`, check structure and soft-404 (2 requests) |
| `probeBotFirewall` | boolean | `true` | Request the homepage as `OAI-SearchBot`, `PerplexityBot`, `ClaudeBot` (3 requests) |

```json
{
  "storeUrls": ["https://www.coloradobushcraft.com/"],
  "checkProductsCount": 10,
  "extractContact": true,
  "checkDiscoveryFiles": true,
  "probeBotFirewall": true
}
```

You only need the homepage URL. The Actor discovers `products.json`, `robots.txt`, `sitemap.xml`, product handles and the contact page itself.

## Blocked pages and the run report (v1.2)

Two options and two files were added in v1.2.

**`unblockerFallback`** (off by default). When a page answers 401/403/429/503 or a
challenge interstitial, that page alone is retried once through Apify's Unblocker proxy.
At most `unblockerMaxBytes` (default 300 KB) is read per page, and the fallback stops
once `unblockerBudgetBytes` (default 2 MB) has been spent — so a 20-page run costs about
three tenths of a cent instead of the forty-eight a residential proxy would cost for every
page. Pass `unblockerProxyUrl` to use your own unblocking proxy instead. The run summary
reports `unblockerAttempts`, `unblockerPagesSaved`, `unblockerBytes` and
`unblockerBudgetExhausted`, and every record read through the fallback carries
`viaUnblocker: true`.

**`REPORT_MD` and `REPORT_HTML`.** At the end of the run both are written to the
key-value store: a Markdown summary and a self-contained printable HTML page with the
run summary, the results table and a note on what the fallback did. Open them from the
run page in the console or fetch them from the API — no extra step and no third-party
service.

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
    "withAvailability": 3,
    "withAggregateRating": 0,
    "withBreadcrumb": 0,
    "withParseErrors": 0,
    "avgTitleLength": 91,
    "missingFields": {}
  },
  "productDataTruth": {
    "applicable": true,
    "feedEndpoint": "https://www.coloradobushcraft.com/products.json",
    "feedAvailable": true,
    "comparedProducts": 3,
    "priceMismatches": 0,
    "stockMismatches": 0,
    "mismatches": [],
    "verdict": "match",
    "note": "3 compared product(s): the JSON-LD price and stock agree with /products.json."
  },
  "aiCrawlerAccess": {
    "robotsTxtFound": true,
    "botsChecked": 15,
    "answerBotsChecked": 9,
    "trainingBotsChecked": 6,
    "sampledPaths": ["/", "/", "/products/", "/blog/"],
    "bots": {
      "OAI-SearchBot":    { "status": "allowed-by-wildcard", "role": "answer",   "vendor": "OpenAI",     "blocked": false, "namedInRobotsTxt": false },
      "ClaudeBot":        { "status": "allowed-by-wildcard", "role": "answer",   "vendor": "Anthropic",  "blocked": false, "namedInRobotsTxt": false },
      "PerplexityBot":    { "status": "allowed-by-wildcard", "role": "answer",   "vendor": "Perplexity", "blocked": false, "namedInRobotsTxt": false },
      "GPTBot":           { "status": "allowed-by-wildcard", "role": "training", "vendor": "OpenAI",     "blocked": false, "namedInRobotsTxt": false },
      "Google-Extended":  { "status": "allowed-by-wildcard", "role": "training", "vendor": "Google",     "blocked": false, "namedInRobotsTxt": false }
    },
    "blockedCount": 0,
    "blocked": [],
    "partiallyBlocked": [],
    "blockedTraining": [],
    "trainingNote": "Training-crawler blocks are a publisher choice and are never scored as an error."
  },
  "botFirewall": {
    "probes": [
      { "bot": "OAI-SearchBot", "status": 200, "verdict": "served" },
      { "bot": "PerplexityBot", "status": 200, "verdict": "served" },
      { "bot": "ClaudeBot",     "status": 200, "verdict": "served" }
    ],
    "blocked": [],
    "served": ["OAI-SearchBot", "PerplexityBot", "ClaudeBot"],
    "verdict": "all-served"
  },
  "discoveryFiles": {
    "enabled": true,
    "verdict": "present with issues",
    "files": {
      "llms.txt": {
        "exists": true, "status": 200, "soft404": false, "sizeBytes": 5876,
        "title": "# Agent Instructions — Colorado Bushcraft",
        "lines": 48, "linkCount": 8, "sectionCount": 6, "hasSummaryBlock": false,
        "verdict": "present with issues",
        "issues": ["no short summary block under the title"]
      },
      "llms-full.txt": { "exists": true, "status": 200, "soft404": false, "verdict": "valid" }
    }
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
      "fix": "Rewrite the title/meta description with the primary keyword and a clear reason to click." },
    { "priority": 4, "severity": "medium", "area": "images", "issue": "Homepage: 33/68 images (48.5%) missing alt text",
      "why": "The homepage sets the pattern for how the whole store is described to search and AI.",
      "fix": "Add descriptive alt text to every product and section image." },
    { "priority": 5, "severity": "low", "area": "discovery", "issue": "llms.txt is present but malformed",
      "why": "no short summary block under the title",
      "fix": "Start with '# <Store name>', add a short summary block, then one markdown link per key page grouped under ## sections." }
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
- `aiCrawlerAccess.bots[*].status` is one of `allowed` (named and permitted), `allowed-by-wildcard` (only a `User-agent: *` group applies), `partially-blocked` (open at `/` but a sampled content path is closed), `blocked` (root closed) or `not-specified` (no rule at all — crawlable by default). `blockedPaths` names the sampled paths that are refused.
- **Answer bots are scored, training bots are not.** `blocked` and `partiallyBlocked` list answer bots only (they cost citations). `blockedTraining` lists training bots: blocking them is a legitimate publisher choice and appears only as an `info` fix, never as an error or a score loss.
- `botFirewall.blocked` proves an edge wall robots.txt does not show: robots.txt may allow `ClaudeBot` while the page answers it with 403. A blocked probe scales the AI-access points down, and the fix is `critical`.
- `productDataTruth` compares the store's own feed with the markup. `verdict` is `match`, `mismatch`, `no-markup-price` (pages carried no `offers.price`), `feed-unavailable` (`/products.json` closed), `not-checked` or `not-applicable` (not Shopify). A single-variant product is compared exactly; a product group is flagged only when the markup price matches **no** variant, so normal variant pricing is never a "mismatch". Stock is compared only for single-variant products. Every mismatch is a `critical` fix and costs up to 30% of the structured-data points.
- `discoveryFiles.files[*].soft404` is `true` when `/llms.txt` answered 200 with the theme's HTML — a missing file that looks present to a naive check.
- `contact.mx.byEmail` holds the MX result per address, so you can tell a real inbox from a decorative one.
- `leadQuality.tier` = **A** (real catalogue ≥ 10 products, reachable owner, score below 80 — i.e. something worth fixing), **B** (reachable store, smaller or already strong), **C** (no outreach route or not a Shopify store).
- A store that cannot be fetched (403 bot wall, DNS failure) still produces a record with `status: "error"`, `seoScore: null` and the reason, so a 1,000-store list never has silent holes — and it is not charged. `robots.txt` and AI crawler access are still reported in that case, because a 403 homepage often hides a very readable robots.txt.
- Scores are `null`, never fake zeros, when a store could not be audited.

## Pricing

This Actor uses **pay per event**: you pay only when a store has actually been audited and its record is in the dataset. **A store that comes back `status: "error"` (403 bot wall, DNS failure, timeout) is reported to you and never charged.**

| Event | Price | What it covers |
| --- | --- | --- |
| `store-audited` (primary) | **$0.05 per store** | Homepage, catalogue, robots.txt, sitemap, up to `checkProductsCount` product pages, contact + MX, full JSON record |
| `apify-actor-start` | keep at the platform default | Container start |
| `apify-default-dataset-item` | **remove** | The per-record charge is already covered by `store-audited` |

**Why $0.05:** a 1,000-store run costs the user $50 and gives an agency a fully scored, contactable prospect list — the same list sells for hundreds at lead vendors. For comparison, 1,000 store audits at list price use well under **$1 of platform usage** at 512 MB (roughly 15–25 HTTP requests and 5–20 s per store), so the margin is comfortable at $0.05.

Your payout is 80% of revenue minus platform usage. At $0.05 per store that is roughly **$0.038 net per audited store** (~$38 per 1,000 stores) for paying users. Users on Apify's free plan generate no revenue and no cost for you.

Suggested monetization setup: `store-audited` **$0.05**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.50** — about 10 audited stores. There is no minimum: a single-store run is charged $0.05.

## Price, plan by plan

| Apify plan | 1,000 items | Per item |
| --- | --- | --- |
| Free | $50.00 | $0.05 |
| Starter | $45.00 | $0.045 |
| Scale | $40.00 | $0.04 |
| Business | $35.00 | $0.035 |

The event price is $0.05 on the Free plan and steps down automatically on paid plans — the same event, the same records, nothing to configure.

**What the price means in practice.** A manual pass over one store — robots.txt, 15 crawlers, JSON-LD on ten product pages, feed-versus-markup, llms.txt, meta, alt text, contact route — is 20 to 40 minutes of careful work. At $0.05 it is five cents, and 1,000 stores is $50 on Free or $35 on Business.

**You are never charged for a store that could not be read.** A 200-URL list where 30 stores sit behind a bot wall charges 170 events, not 200, and the 30 still come back as records with `status: "error"` and their robots.txt report — so the list has no silent holes and the bill has no ghosts.

**The first 100 stores are covered by Apify's $5 monthly credit** — a whole niche audited before you pay anything.

## Run limit: $0.50 per run by default

This Actor is published with **Maximum cost per run = $0.50**, which is about **10 audited stores** at $0.05 each. A first test run therefore stays in cents, and a long URL list cannot produce a surprise bill.

Auditing a bigger list? Raise the limit **before** you start:

1. Open the Actor's run options (the panel beside the input form in Console, or `maxTotalChargeUsd` when you start the run through the API).
2. Set **Maximum cost per run** to what the batch should cost: **$5 for 100 stores, $50 for 1,000 stores**.
3. Start the run.

When the limit is reached the Actor stops starting new audits, lets the audit already in flight finish, and writes `stoppedEarly: true` with `audited` and `requested` counts to the `SUMMARY` key-value record. Stores it never reached are not audited and not charged — put them in the next run with a fresh limit. Left at $0.50, a 200-store list audits roughly the first 10 stores and stops there.

There is no minimum charge: one store costs $0.05, and a store that comes back `status: "error"` costs nothing.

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

## One list, three more answers

Same URL, three more answers, same billing rule: you pay only for the items that were actually read.

| Actor | The question a buyer is really asking | Price |
| --- | --- | --- |
| [AI Crawler Check](https://apify.com/starlightseolab/ai-crawler-schema-auditor) | "Why does ChatGPT quote my competitor and never me?" — any website, not just Shopify | $0.05 / site |
| [Job Board Tracker](https://apify.com/starlightseolab/hiring-signal-monitor) | "Is this company hiring right now — i.e. is it about to buy?" | $0.05 / company |
| [Link Preview API](https://apify.com/starlightseolab/link-preview-api) | "Will this link arrive as a card, or as a dead grey line?" | $0.01 / URL |

Run them on the same list and the outputs line up: audit a store, check whether the company behind it is hiring, then see how the link renders in the mail you send. Each returns plain dataset records, so one sheet holds all three.

## Local development

```bash
pip install -r requirements.txt
python -m src.main input.json     # or set INPUT_JSON='{"storeUrls":["https://example.com"]}'
```

On your machine, `Actor.charge()` only logs a warning — a local test run behaves exactly like a paid run, without billing. Results land in `storage/datasets/default/`.
