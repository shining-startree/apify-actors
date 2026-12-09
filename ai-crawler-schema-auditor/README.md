# AI Crawler, llms.txt & JSON-LD Auditor

Is this website readable — and citable — by AI answer engines? This Actor checks the four things that decide it: whether the major AI crawlers are allowed in, whether `/llms.txt` exists and is usable, whether the JSON-LD actually describes the page, and whether the page carries the machine-readable signals (canonical, OpenGraph, title, H1) assistants rely on.

Pure HTTP: no browser, no proxies, seconds per site, cents per thousand.

## What it checks

| Check | Detail |
| --- | --- |
| **AI crawler access** | `robots.txt` allow/block status for **GPTBot**, **OAI-SearchBot**, **ChatGPT-User**, **ClaudeBot**, **PerplexityBot**, **Google-Extended**, **CCBot**, **Applebot-Extended** — with the matching rule, longest-match semantics, `Allow` beating `Disallow`, and `*` wildcards. Also reports whether the file names each bot explicitly or only covers it by wildcard. |
| **llms.txt** | `/llms.txt` and `/llms-full.txt`: presence, HTTP status, size, title line, summary block, markdown link count, `##` sections, soft-404 detection (a 200 that serves HTML), and a validity verdict. |
| **JSON-LD per page** | Every `ld+json` block: parse errors, `@graph` recursion, types and counts, plus required-field checks for Product, Offer, Article, BlogPosting, Organization, LocalBusiness, WebSite, WebPage, BreadcrumbList, FAQPage, Question, HowTo, Recipe, VideoObject, Event, SoftwareApplication, Course and Review. Product offers are checked for `price`/`priceCurrency` and flagged when `aggregateRating` is absent. |
| **Page signals** | Title length, meta description, H1 count, canonical (and whether it matches the page), `noindex`, OpenGraph image/title/description, Twitter card, word count, thin content. |
| **Verdict** | 0–100 AI-readiness score with a four-part breakdown, grade A–F, and a prioritised fix list where every fix says what to change and why it matters for AI answers. |

## Who it is for

- **SEO / GEO / AEO agencies** proving to clients that their site is or is not AI-ready, with a score they can track monthly.
- **Site owners** who just discovered ChatGPT and Perplexity are quoting competitors instead of them.
- **Developers shipping llms.txt or schema templates** who need a byte-level second opinion before a release.
- **Lead sourcing**: run it over a niche's domains, sort by score, and pitch the ones that are technically invisible to AI.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `urls` | array of strings | — (required) | Any page URLs, one per line. `example.com` is accepted without `https://`. |
| `checkLlmsTxt` | boolean | `true` | Fetch and validate `/llms.txt` and `/llms-full.txt` |
| `checkRobotsTxt` | boolean | `true` | Parse `robots.txt` for the 8 AI crawlers |
| `maxPagesPerDomain` | integer 1–5 | `1` | Pages to audit per site. Above 1, the Actor follows internal links, preferring about/product/pricing/blog/FAQ/docs pages. |

```json
{
  "urls": ["https://shining-startree.github.io/ai-schema-generator/"],
  "checkLlmsTxt": true,
  "checkRobotsTxt": true,
  "maxPagesPerDomain": 2
}
```

Both `robots.txt` and `llms.txt` are looked for at the domain root **and** in the directory of the URL you give, so sub-path sites (project pages, app subdirectories) are checked where their files actually live.

## Output

Two record types per site: one **domain** record (robots, llms.txt, score, fixes) and one **page** record per audited page (JSON-LD, meta, findings). Filter by `recordType` in the dataset view.

### Domain record (real run against `https://shining-startree.github.io/ai-schema-generator/`, trimmed)

```json
{
  "recordType": "domain",
  "url": "https://shining-startree.github.io/ai-schema-generator/",
  "domain": "github.io",
  "status": "ok",
  "https": true,
  "pagesAudited": 2,
  "pageUrls": [
    "https://shining-startree.github.io/ai-schema-generator/",
    "https://shining-startree.github.io/ai-schema-generator/meta-previewer/"
  ],
  "robotsTxt": {
    "found": true,
    "robotsUrl": "https://shining-startree.github.io/ai-schema-generator/robots.txt",
    "sitemapDeclared": ["https://shining-startree.github.io/ai-schema-generator/sitemap.xml"],
    "bots": {
      "GPTBot":        { "status": "allowed", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "OAI-SearchBot": { "status": "allowed", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "ChatGPT-User":  { "status": "allowed", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "ClaudeBot":     { "status": "allowed", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "PerplexityBot": { "status": "allowed", "namedInRobotsTxt": true,  "matchedRootRule": "/" },
      "Google-Extended": { "status": "allowed", "namedInRobotsTxt": true, "matchedRootRule": "/" },
      "CCBot":           { "status": "allowed-by-wildcard", "namedInRobotsTxt": false, "matchedRootRule": "/" },
      "Applebot-Extended": { "status": "allowed-by-wildcard", "namedInRobotsTxt": false, "matchedRootRule": "/" }
    },
    "blockedCount": 0,
    "blocked": [],
    "partiallyBlocked": []
  },
  "llmsTxt": {
    "verdict": "missing",
    "checkedUrls": ["https://shining-startree.github.io/llms.txt", "https://shining-startree.github.io/ai-schema-generator/llms.txt"],
    "files": {
      "llms.txt":      { "exists": false, "status": 404, "verdict": "missing" },
      "llms-full.txt": { "exists": false, "status": 404, "verdict": "missing" }
    }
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
  "aiReadinessScore": 85,
  "grade": "A",
  "scoreBreakdown": {
    "aiCrawlerAccess": { "ratio": 1.0, "weight": 25, "points": 25.0, "maxPoints": 25.0,
                         "note": "Share of the 8 AI crawlers with full access." },
    "llmsTxt":         { "ratio": 0.0, "weight": 15, "points": 0.0, "maxPoints": 15.0,
                         "note": "llms.txt present 60%, structurally valid 25%, llms-full.txt 15%." },
    "structuredData":  { "ratio": 1.0, "weight": 35, "points": 35.0, "maxPoints": 35.0,
                         "note": "JSON-LD coverage 35%, expected type 25%, no parse errors 15%, no missing fields 25%." },
    "pageSignals":     { "ratio": 1.0, "weight": 25, "points": 25.0, "maxPoints": 25.0,
                         "note": "Title 25%, indexable 25%, canonical 25%, OpenGraph image 25%." }
  },
  "priorityFixes": [
    {
      "priority": 1,
      "severity": "medium",
      "area": "llms-txt",
      "issue": "No /llms.txt",
      "why": "llms.txt is the emerging convention that tells AI assistants what the site is and which pages matter; without it, assistants guess from raw HTML.",
      "fix": "Publish /llms.txt: an H1 with the site name, a one-paragraph summary, and markdown links to the key pages grouped under ## sections."
    }
  ]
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

- `bots[*].status`: `allowed` (named and permitted), `allowed-by-wildcard` (only a `User-agent: *` group applies), `partially-blocked` (root is open but a sampled content path is closed), `blocked` (root closed), `not-specified` (no applicable rule — crawlable by default).
- `canonicalMatchesPage` compares the canonical against the URL that was actually crawled, after redirects.
- `expectedSchemaType` is inferred from the URL and page role (homepage → Organization, `/blog/…` → Article, `/product/…` → Product, `/faq` → FAQPage, `/pricing` → SoftwareApplication). When a page carries a different but valid entity type, the homepage is still credited and the gap is reported as a low-severity finding.
- A site that cannot be fetched (403 bot wall, DNS failure) still produces a record with `status: "error"`, `aiReadinessScore: null` and the reason — and `robots.txt`, AI crawler access and `llms.txt` are still reported, because a 403 page often hides a very readable robots.txt.
- Scores are `null`, never fake zeros, when a site could not be audited.

## Pricing

**Pay per event**: you are charged when a site has been audited and its records are in the dataset.

| Event | Price | What it covers |
| --- | --- | --- |
| `site-audited` (primary) | **$0.02 per site** | robots.txt + llms.txt checks and up to `maxPagesPerDomain` page records, all in the same charge |
| `apify-actor-start` | keep at the platform default | Container start |
| `apify-default-dataset-item` | **remove** | Already covered by `site-audited` |

**Why $0.02:** 1,000 sites cost the user $20, and a single-site audit is what an agency bills a client for. Platform usage per site is a fraction of a cent (6–10 HTTP requests, 1–3 s at 512 MB), so even at the default discount tiers the margin holds. Your payout is 80% of revenue minus usage, about **$0.014 net per site**; free-plan users cost you nothing and earn you nothing.

Suggested setup in Console: `site-audited` **$0.02**, minimum max-cost per run **$0.20** (so a run can audit at least 10 sites), `apify-default-dataset-item` removed.

## How people use it

1. **Prospect list**: paste 100 domains in a niche with `maxPagesPerDomain: 1`, sort by `aiReadinessScore` ascending, pitch the low scorers with `priorityFixes[0]`.
2. **Monthly client report**: schedule the Actor monthly per client domain with `maxPagesPerDomain: 3` and diff the scores.
3. **Launch check**: after publishing a new site, run it once — the fix list is a literal to-do list for AI visibility.
4. **Watch a competitor's robots.txt**: run it weekly on the sites that outrank you; AI-crawler policy changes show up as a status change.

## Notes and limits

- **No JavaScript rendering.** JSON-LD injected client-side is reported as missing, exactly as most AI crawlers see it.
- **No CAPTCHA solving and no login.** Sites behind aggressive bot walls return `status: "error"` with the HTTP status.
- **robots.txt is evaluated on `/` and a sampled content path (`/blog/`).** Nothing is claimed about every path on a large site.
- **llms.txt validity is structural, not content quality.** It checks title, summary, links, section count and size — a human still judges whether the summary is any good.
- Only public pages are requested, one domain at a time, three domains in parallel. Respect each site's terms when running large lists.

## Local development

```bash
pip install -r requirements.txt
python -m src.main input.json     # or set INPUT_JSON='{"urls":["https://example.com"]}'
```

Locally `Actor.charge()` only logs a warning, so a test run behaves like a paid run without billing. Records land in `storage/datasets/default/`.
