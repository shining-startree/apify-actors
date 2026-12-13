# AI Crawler Check: Is Your Site Invisible to AI?

**I built this because a site missing from AI answers is almost never a content problem. It is one line in robots.txt, a CDN rule nobody remembers, or an llms.txt that answers 200 but is really the site's HTML - and none of them shows up anywhere as an error.**

Give it any URL. Seconds later you get a 0-100 score and grade, which of the 15 AI crawlers are allowed in (9 that answer questions now are scored, 6 training crawlers are reported and never penalised), whether an edge firewall refuses the answer bots anyway while robots.txt allows them, and every fix named with the path and the number it came from.

**Run a free 100-site check first.** Apify's $5 monthly credit covers 100 sites at $0.05 each. A site that cannot be read is never charged.

> **$0.50 per run by default - about 10 sites.** Raise **Maximum cost per run** before a bigger batch ($5 for 100 sites, $50 for 1,000); the run stops cleanly at the limit and marks `stoppedEarly`.

Pure HTTP: no browser, no proxies, seconds per site.

## What it checks

| Check | Detail |
| --- | --- |
| **AI crawler access** | `robots.txt` allow/block status for **15 crawlers**, split by role. **Answer bots (scored, 9):** `OAI-SearchBot`, `ChatGPT-User`, `ClaudeBot`, `Claude-SearchBot`, `Claude-User`, `PerplexityBot`, `Perplexity-User`, `Bingbot`, `DuckDuckBot`. **Training bots (reported, never scored, 6):** `GPTBot`, `Google-Extended`, `Applebot-Extended`, `CCBot`, `Meta-ExternalAgent`, `Amazonbot`. Longest-match semantics, `Allow` beating `Disallow`, `*` wildcards, and three sampled content paths (`/`, `/blog/`, `/products/`) so a partial block is reported as partial. |
| **Bot firewall** | Requests the page with the `OAI-SearchBot`, `PerplexityBot` and `ClaudeBot` user agents. A 403/429/503 here is invisible in robots.txt and is reported as a `critical` finding — robots.txt may allow a crawler that the edge still refuses. |
| **llms.txt** | `/llms.txt` and `/llms-full.txt`: presence, HTTP status, size, title line, summary block, markdown links, `##` sections, HTML contamination, and **soft-404 detection** (a 200 that serves the site's HTML instead of a text file). |
| **Product data truth (Shopify)** | When `/products.json` answers, the feed price and stock are compared with the product page JSON-LD on up to three products. A single-variant product is compared exactly; a product group is flagged only when the markup price matches no variant. Every mismatch is a `critical` fix. |
| **Sitemap** | Reads `sitemap.xml` (or the sitemap declared in robots.txt), counts the URLs across up to two child sitemaps, and requests a sample of three to catch dead entries. |
| **JSON-LD per page** | Every `ld+json` block: parse errors, `@graph` recursion, types and counts, plus required-field checks for Product, Offer, Article, BlogPosting, Organization, LocalBusiness, WebSite, WebPage, BreadcrumbList, FAQPage, Question, HowTo, Recipe, VideoObject, Event, SoftwareApplication, Course and Review. Product offers are checked for `price`/`priceCurrency` and flagged when `aggregateRating` is absent. |
| **Page signals** | Title length, meta description, H1 count, canonical (and whether it matches the page), `noindex`, OpenGraph image/title/description, Twitter card, word count, thin content. |
| **Verdict** | 0–100 AI-readiness score with a four-part breakdown, grade A–F, and a prioritised fix list where every fix says what to change and why it matters for AI answers. |

## Who it is for

- **SEO, GEO and AEO agencies** who have to prove to a client that the site is or is not visible to AI — with a score they can re-run next month.
- **Site owners** who just found out ChatGPT and Perplexity are quoting competitors instead of them.
- **Developers shipping `llms.txt` or schema templates** who want a second opinion before a release, not after a client notices.
- **Lead sourcing** — run it over a niche's domains, sort by score, and pitch the ones that are technically invisible to AI.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `urls` | array of strings | — (required) | Any page URLs, one per line. `example.com` is accepted without `https://`. |
| `checkLlmsTxt` | boolean | `true` | Fetch and validate `/llms.txt` and `/llms-full.txt`, including soft-404 detection |
| `checkRobotsTxt` | boolean | `true` | Parse `robots.txt` for the 15 AI crawlers (9 answer bots scored, 6 training bots reported) |
| `checkBotFirewall` | boolean | `true` | Request the page as `OAI-SearchBot`, `PerplexityBot`, `ClaudeBot` (3 requests) |
| `checkProductFeed` | boolean | `true` | For Shopify, compare `/products.json` price and stock with the product page JSON-LD (up to 3 products) |
| `checkSitemap` | boolean | `true` | Read `sitemap.xml`, count URLs and verify a sample of three loads |
| `maxPagesPerDomain` | integer 1–5 | `1` | Pages to audit per site. Above 1, the Actor follows internal links, preferring about/product/pricing/blog/FAQ/docs pages. |

```json
{
  "urls": ["https://schema.starlightweblab.com/"],
  "checkLlmsTxt": true,
  "checkRobotsTxt": true,
  "checkBotFirewall": true,
  "checkProductFeed": true,
  "checkSitemap": true,
  "maxPagesPerDomain": 2
}
```

Both `robots.txt` and `llms.txt` are looked for at the domain root **and** in the directory of the URL you give, so sub-path sites (project pages, app subdirectories) are checked where their files actually live.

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

Two record types per site: one **domain** record (robots, llms.txt, score, fixes) and one **page** record per audited page (JSON-LD, meta, findings). Filter by `recordType` in the dataset view.

### Domain record (real run against `https://schema.starlightweblab.com/`, trimmed)

```json
{
  "recordType": "domain",
  "url": "https://schema.starlightweblab.com/",
  "domain": "starlightweblab.com",
  "status": "ok",
  "https": true,
  "pagesAudited": 2,
  "pageUrls": [
    "https://schema.starlightweblab.com/",
    "https://schema.starlightweblab.com/meta-previewer/"
  ],
  "robotsTxt": {
    "found": true,
    "robotsUrl": "https://schema.starlightweblab.com/robots.txt",
    "sitemapDeclared": ["https://schema.starlightweblab.com/sitemap.xml"],
    "botsChecked": 15,
    "answerBotsChecked": 9,
    "trainingBotsChecked": 6,
    "sampledPaths": ["/", "/blog/", "/products/"],
    "bots": {
      "OAI-SearchBot":   { "status": "allowed", "role": "answer",   "vendor": "OpenAI",     "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "ClaudeBot":       { "status": "allowed", "role": "answer",   "vendor": "Anthropic",  "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "PerplexityBot":   { "status": "allowed", "role": "answer",   "vendor": "Perplexity", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "Bingbot":         { "status": "allowed-by-wildcard", "role": "answer",   "namedInRobotsTxt": false, "matchedRootRule": "/" },
      "GPTBot":          { "status": "allowed", "role": "training", "vendor": "OpenAI",     "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "CCBot":           { "status": "allowed-by-wildcard", "role": "training", "namedInRobotsTxt": false, "matchedRootRule": "/" }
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
  "llmsTxt": {
    "enabled": true,
    "verdict": "valid",
    "files": {
      "llms.txt":      { "exists": true, "status": 200, "soft404": false, "sizeBytes": 3573, "title": "# Starlight Web Lab — AI Search & JSON-LD Tools", "linkCount": 7,  "sectionCount": 5, "hasSummaryBlock": true,  "verdict": "valid" },
      "llms-full.txt": { "exists": true, "status": 200, "soft404": false, "sizeBytes": 9020, "title": "# Starlight Web Lab — full text",               "linkCount": 11, "sectionCount": 8, "hasSummaryBlock": false, "verdict": "valid" }
    }
  },
  "sitemap": {
    "found": true,
    "url": "https://schema.starlightweblab.com/sitemap.xml",
    "urls": 13,
    "sitemapFiles": 0,
    "lastmodCount": 0,
    "sampleChecked": 3,
    "deadSamples": []
  },
  "productData": {
    "applicable": false,
    "feedAvailable": false,
    "comparedProducts": 0,
    "priceMismatches": 0,
    "stockMismatches": 0,
    "mismatches": [],
    "verdict": "not-shopify",
    "note": "No public product feed answered at /products.json, so this is not a Shopify catalogue or the feed is closed. Nothing to compare; the JSON-LD checks above still apply."
  },
  "pageSummary": {
    "pagesAudited": 2,
    "pagesWithJsonLd": 2,
    "pagesWithParseErrors": 0,
    "pagesWithExpectedSchema": 2,
    "pagesWithTitle": 2,
    "pagesWithMissingFields": 0,
    "pagesNoindex": 0,
    "pagesMissingCanonical": 0,
    "pagesWithOpenGraph": 2,
    "typesSeen": { "Question": 2, "SoftwareApplication": 2, "FAQPage": 2 },
    "avgWordCount": 1627
  },
  "aiReadinessScore": 100,
  "grade": "A",
  "scoreBreakdown": {
    "aiCrawlerAccess": { "ratio": 1.0, "weight": 25, "points": 25.0, "maxPoints": 25.0,
                         "note": "Share of the 9 answer crawlers with full access (partial = half), scaled down by any bot-firewall refusal; the 6 training crawlers are reported but never scored." },
    "llmsTxt":         { "ratio": 1.0, "weight": 15, "points": 15.0, "maxPoints": 15.0, "verdict": "valid",
                         "note": "llms.txt present 60%, structurally valid 25%, llms-full.txt 15%." },
    "structuredData":  { "ratio": 1.0, "weight": 35, "points": 35.0, "maxPoints": 35.0,
                         "note": "JSON-LD coverage 35%, expected type 25%, no parse errors 15%, no missing fields 25%." },
    "pageSignals":     { "ratio": 1.0, "weight": 25, "points": 25.0, "maxPoints": 25.0,
                         "note": "Title 25%, indexable 25%, canonical 25%, OpenGraph image 25%." }
  },
  "priorityFixes": []
}
```

### Page record (same run, the store homepage of a second site)

```json
{
  "recordType": "page",
  "domain": "coloradobushcraft.com",
  "url": "https://www.coloradobushcraft.com/",
  "status": 200,
  "title": "Colorado Bushcraft",
  "titleLength": 18,
  "metaDescriptionLength": 277,
  "canonical": "https://www.coloradobushcraft.com/",
  "canonicalMatchesPage": true,
  "noindex": false,
  "h1": "Colorado Bushcraft",
  "h1Count": 1,
  "wordCount": 1872,
  "openGraph": { "title": "Colorado Bushcraft", "type": "website", "url": "https://www.coloradobushcraft.com/" },
  "twitterCard": "summary_large_image",
  "expectedSchemaType": "Organization",
  "hasExpectedSchema": false,
  "jsonLd": {
    "blocks": 0, "parsedBlocks": 0, "parseErrors": [], "nodes": 0, "types": {},
    "missingFields": [], "productIssues": [], "hasAnyMarkup": false, "coreTypesFound": []
  },
  "pageScore": 35,
  "findings": [
    { "severity": "low",  "area": "meta",            "issue": "Meta description is 277 chars" },
    { "severity": "high", "area": "structured-data", "issue": "No JSON-LD at all on this page" }
  ]
}
```

### Field notes

- `bots[*].status`: `allowed` (named and permitted), `allowed-by-wildcard` (only a `User-agent: *` group applies), `partially-blocked` (root is open but a sampled content path is closed — `blockedPaths` names it), `blocked` (root closed), `not-specified` (no applicable rule — crawlable by default).
- **Answer bots are scored, training bots are not.** `blocked` and `partiallyBlocked` list answer bots only; `blockedTraining` lists training bots, which appear as an `info` fix, never as an error or a score loss.
- `botFirewall.blocked` catches an edge wall that robots.txt cannot show. A blocked probe scales the AI-access component down, and the fix is `critical`.
- `llmsTxt.files[*].soft404` is `true` when the file answered 200 with the site's HTML — a missing file that looks present to a naive check. The domain `llmsTxt.verdict` becomes `soft-404` in that case.
- `productData` is the Shopify truth check: `verdict` is `match`, `mismatch`, `no-markup-price`, `not-checked` or `not-shopify`. A single-variant product is compared exactly; a product group is flagged only when the markup price matches no variant. Mismatches are `critical` fixes and cost up to 30% of the structured-data component.
- `sitemap.deadSamples` lists URLs in the sitemap that returned 4xx/5xx or did not answer — dead entries waste crawl budget.
- `canonicalMatchesPage` compares the canonical against the URL that was actually crawled, after redirects.
- `expectedSchemaType` is inferred from the URL and page role (homepage → Organization, `/blog/…` → Article, `/product/…` → Product, `/faq` → FAQPage, `/pricing` → SoftwareApplication). When a page carries a different but valid entity type, the homepage is still credited and the gap is reported as a low-severity finding.
- A site that cannot be fetched (403 bot wall, DNS failure) still produces a record with `status: "error"`, `aiReadinessScore: null` and the reason — and `robots.txt`, AI crawler access and `llms.txt` are still reported, because a 403 page often hides a very readable robots.txt. Those records are not charged.
- Scores are `null`, never fake zeros, when a site could not be audited.

## Pricing

**Pay per event**: you are charged when a site has been audited and its records are in the dataset. **A site that comes back `status: "error"` (403 bot wall, DNS failure, timeout) is reported to you and never charged.**

| Event | Price | What it covers |
| --- | --- | --- |
| `site-audited` (primary) | **$0.05 per site** | robots.txt + llms.txt checks and up to `maxPagesPerDomain` page records, all in the same charge |
| `apify-actor-start` | keep at the platform default | Container start |
| `apify-default-dataset-item` | **remove** | Already covered by `site-audited` |

**Why $0.05:** 1,000 sites cost the user $50, and a single-site audit is what an agency bills a client for. Platform usage per site is a fraction of a cent (10–25 HTTP requests, 1–5 s at 512 MB), so even at the default discount tiers the margin holds. Your payout is 80% of revenue minus usage, about **$0.039 net per site**; free-plan users cost you nothing and earn you nothing.

Suggested setup in Console: `site-audited` **$0.05**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.50** — about 10 sites. There is no minimum: a single-site run is charged $0.05.

## Price, plan by plan

| Apify plan | 1,000 items | Per item |
| --- | --- | --- |
| Free | $50.00 | $0.05 |
| Starter | $45.00 | $0.045 |
| Scale | $40.00 | $0.04 |
| Business | $35.00 | $0.035 |

The event price is $0.05 on the Free plan and steps down automatically on paid plans — the same event, the same records, nothing to configure.

**What the price means in practice.** Checking one site by hand — 15 crawlers in robots.txt, the bot firewall, llms.txt and llms-full.txt, every JSON-LD block, sitemap samples — takes 20 to 40 minutes. At $0.05 it is five cents, and 1,000 sites is $50 on Free or $35 on Business.

**You are never charged for a site that could not be read.** A 200-domain list where 30 sites return 403 charges 170 events, not 200, and those 30 still come back with `status: "error"` plus their robots.txt and llms.txt report, because a 403 homepage often hides a very readable robots.txt.

**The first 100 sites are covered by Apify's $5 monthly credit** — enough to score a whole competitor set before paying anything.

## Run limit: $0.50 per run by default

This Actor is published with **Maximum cost per run = $0.50**, which is about **10 audited sites** at $0.05 each (one domain record plus its page records still count as one `site-audited` charge). A first test run therefore stays in cents, and a long domain list cannot produce a surprise bill.

Auditing a bigger list? Raise the limit **before** you start:

1. Open the Actor's run options (the panel beside the input form in Console, or `maxTotalChargeUsd` when you start the run through the API).
2. Set **Maximum cost per run** to what the batch should cost: **$5 for 100 sites, $50 for 1,000 sites**.
3. Start the run.

When the limit is reached the Actor stops starting new domains, lets the domain already in flight finish, and writes `stoppedEarly: true` with `audited` and `requested` counts to the `SUMMARY` key-value record. Domains it never reached are not audited and not charged — put them in the next run with a fresh limit. Left at $0.50, a 200-domain list audits roughly the first 10 domains and stops there.

There is no minimum charge: one site costs $0.05, and a site that comes back `status: "error"` costs nothing.

## How people use it

1. **Prospect list**: paste 100 domains in a niche with `maxPagesPerDomain: 1`, sort by `aiReadinessScore` ascending, pitch the low scorers with `priorityFixes[0]`.
2. **Monthly client report**: schedule the Actor monthly per client domain with `maxPagesPerDomain: 3` and diff the scores.
3. **Launch check**: after publishing a new site, run it once — the fix list is a literal to-do list for AI visibility.
4. **Watch a competitor's robots.txt**: run it weekly on the sites that outrank you; AI-crawler policy changes show up as a status change.

## Notes and limits

- **No JavaScript rendering.** JSON-LD injected client-side is reported as missing, exactly as most AI crawlers see it.
- **No CAPTCHA solving and no login.** Sites behind aggressive bot walls return `status: "error"` with the HTTP status.
- **robots.txt is evaluated on `/`, `/blog/` and `/products/`.** Nothing is claimed about every path on a large site.
- **llms.txt validity is structural, not content quality.** It checks title, summary, links, section count, size and soft-404 — a human still judges whether the summary is any good.
- **The product feed check is Shopify-specific.** Other platforms expose no public feed without keys, so those sites get `productData.verdict: "not-shopify"` and the JSON-LD checks only.
- Only public pages are requested, one domain at a time, three domains in parallel. Respect each site's terms when running large lists.

## One list, three more answers

Same URL, three more answers, same billing rule: you pay only for the items that were actually read.

| Actor | The question a buyer is really asking | Price |
| --- | --- | --- |
| [Shopify SEO Audit](https://apify.com/starlightseolab/shopify-ai-seo-auditor) | "Can ChatGPT read my Shopify store — and are the prices it quotes the ones I sell?" | $0.05 / store |
| [Job Board Tracker](https://apify.com/starlightseolab/hiring-signal-monitor) | "Is this company hiring right now — i.e. is it about to buy?" | $0.05 / company |
| [Link Preview API](https://apify.com/starlightseolab/link-preview-api) | "Will this link arrive as a card, or as a dead grey line?" | $0.01 / URL |

Run them on the same list: check whether AI can read a site, audit it as a Shopify prospect, see whether the company behind it is hiring, then check how the link renders in the mail you send. Each returns plain dataset records, so one sheet holds all of them.

## Local development

```bash
pip install -r requirements.txt
python -m src.main input.json     # or set INPUT_JSON='{"urls":["https://example.com"]}'
```

Locally `Actor.charge()` only logs a warning, so a test run behaves like a paid run without billing. Records land in `storage/datasets/default/`.
