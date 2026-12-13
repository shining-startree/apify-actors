# Link Preview API: Broken Link Cards, Caught First

**I wrote this for my own projects. Every time I pasted a link and the card came out as a grey box, I had to open the page and check the og:image by hand - usually it was a 404 image, an avatar-sized one, or a tag nobody had written.**

One URL in, one ready-to-show card out: title, description, site name, and the preview image downloaded and measured (width, height, bytes, format, dominant colour, and whether it loads at all), plus favicon, OpenGraph, Twitter Card, oEmbed, a compact schema.org summary, feeds and the redirect chain.

**Run a free 500-link check first.** Apify's $5 monthly credit covers about 500 previews at $0.01 each. A page that cannot be read comes back as a record with an error code and is not charged.

Built for chat apps, CRMs, CMS imports, price and news aggregators, and AI agents that need to unfurl links at scale - without a browser, a proxy, an API key or a parser to maintain.

> **$0.20 per run by default - about 20 links.** Raise **Maximum cost per run** for a bigger batch ($5 for 500 links, $10 for 1,000); the run stops cleanly at the limit.

## Why this instead of writing your own unfurler

- **The image is checked, not just copied.** Most unfurlers hand back `og:image` and hope. This Actor downloads it (up to 2.5 MB), confirms it loads, and reports width, height, aspect ratio, bytes, format and an approximate dominant colour — so a 404 image or a 280×280 avatar is caught before it reaches your UI.
- **Every field says where it came from.** `preview.sources` tells you whether the title is `og:title`, `twitter:title`, the HTML `<title>` or schema.org, so you can debug a page instead of guessing.
- **oEmbed and schema.org in the same call.** YouTube, Vimeo and any publisher that advertises an oEmbed endpoint return author, provider and thumbnail; JSON-LD gives `types`, headline, author, publisher, dates and price/availability when the page is a product.
- **Failures are data too.** A 403, a DNS failure, a PDF or an empty page comes back as a record with an error code and is **not charged**.
- **Bulk without drama.** 8 URLs in parallel by default (up to 40), redirects followed by hand so the chain is reported, 3 MB HTML cap, per-request timeouts. No JavaScript rendering means no browser crashes and a few milliseconds of CPU per URL.

## What you get per URL

| Group | Fields |
| --- | --- |
| Basic | `url`, `finalUrl`, `domain`, `statusCode`, `contentType`, `elapsedMs`, `fetchedAt`, `redirects[]` |
| Preview | `title`, `description`, `siteName`, `type`, `canonicalUrl`, `language`, `themeColor` |
| Image | `url`, `alt`, `width`, `height`, `aspectRatio`, `bytes`, `format`, `dominantColor`, `loads`, `contentType`, `source`, `wasRelative` |
| Icon | best icon plus `iconCandidates[]` (apple-touch, favicon, sizes), `manifestUrl` |
| Social | `twitter.card`, `twitter.title`, `twitter.description`, `twitter.image`, `twitter.site`, `twitter.creator` |
| Rich | `oembed` (type, title, author, provider, thumbnail), `structuredData` (types, headline, author, publisher, dates, offer), `feeds[]` |
| Diagnostics | `cardType`, `warnings[]`, `preview.sources`, `error` |

`cardType` is one of `website`, `article`, `video`, `audio`, `product`, `profile`, `image`, `document` — enough to choose a card layout without a second call.

## Who it is for

- **Teams shipping a chat, inbox or CRM** — a link that arrives as a grey line is a link nobody opens, and nobody files a bug for it.
- **Anyone with a preview cache** — refresh 10,000 URLs without paying for the half that is dead, and catch the `og:image` that quietly 404s.
- **AI agents and MCP tools** — give the agent the real title, image and description of the link before it quotes it.
- **Developers** who would otherwise write and maintain an unfurler: parsing, charset, relative URLs, oEmbed and image verification is a day of work and a bug list forever.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `urls` | array of strings | — (required) | One URL per line. A bare domain works (`example.com` → `https://example.com`). Duplicates and `#fragment` are dropped. |
| `maxConcurrency` | integer 1–40 | `8` | URLs fetched in parallel. |
| `timeoutSecs` | integer 5–90 | `20` | Per-request timeout. Slow pages fail free. |
| `includeImageDetails` | boolean | `true` | Download the preview image to verify it and measure it. One extra request per URL. |
| `includeOembed` | boolean | `true` | Fetch the page's oEmbed endpoint when it advertises one. |
| `userAgent` | string | desktop Chrome | Send your own User-Agent. |

```json
{
  "urls": [
    "https://github.com/apify",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "example.com"
  ],
  "maxConcurrency": 8,
  "includeImageDetails": true
}
```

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

One record per URL. This is a real, unedited run against `https://github.com` (trimmed to the main fields):

```json
{
  "url": "https://github.com",
  "ok": true,
  "kind": "html",
  "finalUrl": "https://github.com",
  "domain": "github.com",
  "statusCode": 200,
  "contentType": "text/html; charset=utf-8",
  "redirects": [],
  "elapsedMs": 193,
  "fetchedAt": "2026-12-09T14:32:30+00:00",
  "cardType": "website",
  "preview": {
    "title": "GitHub · Change is constant. GitHub keeps you ahead. · GitHub",
    "description": "Join the world's most widely adopted, AI-powered developer platform where millions of developers, businesses, and the largest open source community build software that advances humanity.",
    "siteName": "GitHub",
    "type": "object",
    "canonicalUrl": "https://github.com",
    "language": "en",
    "themeColor": "#1e2327",
    "image": {
      "url": "https://images.ctfassets.net/8aevphvgewt8/76epZKB2wF998m4e4bLLXn/c505f20b00ec70b88b1be5aec42c4be4/OG_image.jpg",
      "alt": "Join the world's most widely adopted, AI-powered developer platform…",
      "wasRelative": false,
      "source": "og:image",
      "width": 1200,
      "height": 630,
      "aspectRatio": 1.905,
      "bytes": 126590,
      "format": "jpeg",
      "dominantColor": "#f1f3f2",
      "loads": true,
      "contentType": "image/jpeg"
    },
    "icon": {
      "url": "https://github.githubassets.com/favicons/favicon.png",
      "rel": "alternate",
      "sizes": null,
      "type": "image/png",
      "pixels": null
    },
    "manifestUrl": "https://github.com/manifest.json",
    "sources": {
      "title": "og:title",
      "description": "og:description",
      "siteName": "og:site_name",
      "image": "og:image"
    }
  },
  "twitter": {
    "card": "summary_large_image",
    "title": "GitHub · Change is constant. GitHub keeps you ahead. · GitHub",
    "description": "Join the world's most widely adopted, AI-powered developer platform…",
    "image": "https://images.ctfassets.net/8aevphvgewt8/76epZKB2wF998m4e4bLLXn/c505f20b00ec70b88b1be5aec42c4be4/OG_image.jpg",
    "site": "@github",
    "creator": null
  },
  "oembed": null,
  "structuredData": {
    "types": [],
    "primaryType": null,
    "headline": null,
    "author": null,
    "publisher": null,
    "datePublished": null,
    "dateModified": null,
    "offer": null
  },
  "feeds": [],
  "warnings": [],
  "error": null
}
```

A YouTube watch page in the same run returns `cardType: "video"`, `oembed.provider_name: "YouTube"`, `oembed.author_name: "Rick Astley"` and `structuredData.types: ["VideoObject"]`.

A page that cannot be read is reported, never charged:

```json
{
  "url": "https://www.coupang.com",
  "ok": false,
  "kind": "error",
  "domain": "coupang.com",
  "statusCode": 403,
  "preview": null,
  "error": { "code": "http-403", "message": "The page answered HTTP 403", "statusCode": 403 }
}
```

## Warnings

`warnings[]` is short on purpose — only things that change how the card renders:

| Code | Meaning |
| --- | --- |
| `no-title` / `no-description` / `no-image` | No tag of any kind for that field. |
| `title-over-70-chars` / `description-over-200-chars` | Longer than most cards display. |
| `image-did-not-load` | The `og:image` URL does not return an image (real example found in the wild: a Korean blog whose `og_image_large.png` is a 404). |
| `image-below-600x315` | Smaller than the large cards on X, Facebook and LinkedIn want. |
| `insecure-image-url` | `http://` image on an `https://` page; some clients drop it. |
| `no-twitter-card` | No `twitter:card` tag, so X falls back to the generic card. |
| `not-an-html-page` | The URL is a PDF or other non-HTML file; only `kind` and the content type are reported. |

## Use it as an API

Every Actor run is an HTTP API. This returns the preview records directly:

```bash
curl -s -X POST \
  "https://api.apify.com/v2/acts/starlightseolab~link-preview-api/run-sync-get-dataset-items?token=$APIFY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"urls":["https://github.com/apify","https://www.bbc.com/news"],"includeImageDetails":false}'
```

- **n8n / Make / Zapier**: run the Actor as a step and read the dataset items; `preview.title`, `preview.image.url` and `preview.icon.url` are ready to map into a message or a CMS record.
- **AI agents / MCP**: the same call gives an agent the title, description and image of any link it is about to quote.
- **Schedules**: unfurl a few hundred URLs per run on a schedule and keep the dataset as a preview cache.

## Pricing

**Pay per event: `preview-generated` — $0.01 per URL that returns preview data** ($10.00 / 1,000 on the Free plan, $9.00 / $8.00 / $7.00 per 1,000 on paid plans). Apify's **$5 monthly credit is about 500 previews**.

Not charged:

- URLs that cannot be read (timeouts, DNS failures, 4xx/5xx, bot blocks, too many redirects)
- HTML pages that carry no title, description or image at all
- PDFs and other non-HTML documents (reported as `not-an-html-page`); a direct image URL does produce a preview and is charged
- Duplicate URLs inside one run (charged once per final URL)

Platform usage is **included** — there is no separate compute or proxy bill.

## Price, plan by plan

| Apify plan | 1,000 previews | Per preview |
| --- | --- | --- |
| Free | $10.00 | $0.01 |
| Starter | $9.00 | $0.009 |
| Scale | $8.00 | $0.008 |
| Business | $7.00 | $0.007 |

The event price is $0.01 on the Free plan and steps down automatically on paid plans — the same record, nothing to configure.

**What the price means in practice.** Writing and maintaining an unfurler — HTML parsing, charset, relative URLs, oEmbed, image verification — is a day of work and a bug list forever. A preview is $0.01, $10 per 1,000 on Free and $7 on Business.

**You are never charged for a page that could not be read.** A 403, a DNS failure, a timeout, a PDF, or an HTML page with no title, description and image at all costs nothing, so a 10,000-URL cache can be refreshed without paying for the dead half.

**One broken preview in a chat message or a CRM record is a link nobody clicks.** This returns the image dimensions and a `loads` flag, so a 404 `og:image` is caught before it ships.

**The first 500 previews are covered by Apify's $5 monthly credit.**

## Limits and what this does not do

- **No JavaScript rendering.** Tags injected client-side (some SPAs, some Shopify apps) are invisible to a plain HTTP fetch. That is the trade for speed and price; a browser-based fetch is a different product.
- **No proxy.** Sites that block datacenter IPs (Cloudflare challenges, some marketplaces) come back as `http-403` and are free. That is a fact about the site, not a bug to retry.
- **Body caps**: 3 MB of HTML, 2.5 MB per image, 512 KB per oEmbed response.
- Icons are reported from the page's `<link rel="icon">` tags; the Actor does not download every candidate (the preview image is the one that is verified).
- `dominantColor` is an approximation from a downscaled thumbnail, not a brand palette.

## One list, three more answers

Same URL, three more answers, same billing rule: you pay only for the items that were actually read.

| Actor | The question a buyer is really asking | Price |
| --- | --- | --- |
| [Shopify SEO Audit](https://apify.com/starlightseolab/shopify-ai-seo-auditor) | "Can ChatGPT read this store — and are the prices it quotes the ones they sell?" | $0.05 / store |
| [AI Crawler Check](https://apify.com/starlightseolab/ai-crawler-schema-auditor) | "Why does ChatGPT quote my competitor and never me?" — any website | $0.05 / site |
| [Job Board Tracker](https://apify.com/starlightseolab/hiring-signal-monitor) | "Is this company hiring right now — i.e. is it about to buy?" | $0.05 / company |

Run them on the same list: audit a site, see whether the company behind it is hiring, then check how the link renders in the mail you send. Each returns plain dataset records, so one sheet holds all of them.

## Development

```bash
python -m unittest discover -s tests -v   # 35 parser tests, no network
python -m src.main                        # local run (reads INPUT.json from local storage)
```
