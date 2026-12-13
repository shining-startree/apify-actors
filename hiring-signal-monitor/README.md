# Job Board Tracker: Who's Hiring at Any Company?

**I built this because checking whether a company was hiring meant opening its careers page by hand, and every ATS lays that page out differently. Greenhouse, Lever, Ashby, Workable, Personio and Teamtailor all have a public API. So this finds the board from the company domain and reads the API instead of the page.**

Give it a domain. You get every open role with location, department, posting date and salary, and when you schedule it, each run lists the roles that opened and closed since the last one.

**Run a free 100-company check first.** Apify's $5 monthly credit covers 100 scans at $0.05 each. A company whose board cannot be read is not charged.

No browser, no proxy, no login, no API key. One company takes a second or two.

> **$0.50 per run by default - about 10 companies.** Raise **Maximum cost per run** before a bigger batch ($5 for 100 companies, $50 for 1,000); the run stops cleanly at the limit and marks `stoppedEarly`.

## Why this one instead of a job scraper

Most job scrapers make you supply the board token. This one works from what you actually have: a company domain.

| What you give it | What it does |
| --- | --- |
| `stripe.com` | Loads the site and its careers pages, finds the Greenhouse board inside, reads it |
| `https://stripe.com/careers` | Same, starting from that page |
| `https://jobs.ashbyhq.com/ramp` | Recognises the Ashby board directly |
| `{"ats": "lever", "token": "leverdemo"}` | Skips detection when you already know the board |

Detection is reported, not hidden: every company record carries `detection.foundBy` (`careers-page`, `board-url` or `probe`), a `confidence` and the `evidenceUrl` it was derived from. When a board token has to be guessed from the domain name, the guess is checked against the board's own company name (or a plausible number of open roles) before it is used.

## Supported job boards

| ATS | Source read | Typical companies |
| --- | --- | --- |
| **Greenhouse** | `boards-api.greenhouse.io` board JSON | Stripe, Figma, Datadog, Vercel, Trustpilot |
| **Lever** | `api.lever.co/v0/postings` | Lever-hosted teams, mid-market SaaS |
| **Ashby** | `api.ashbyhq.com/posting-api/job-board` (with compensation) | Ramp, Notion, Linear, Supabase, OpenAI |
| **Workable** | `apply.workable.com` account widget | Hugging Face and SMB/mid-market teams |
| **Personio** | `<company>.jobs.personio.de/xml` | DACH and EU employers |
| **Teamtailor** | `<company>.teamtailor.com/jobs.rss` | Nordic and EU employers |

Every board is read over the endpoint the ATS publishes for its own careers page, so no private API, cookies or scraping tricks are involved. Workday, iCIMS, SuccessFactors and Recruitee are **not** supported in this version.

## What you get per company

**One company record** — the hiring picture:

- `company`, `domain`, `ats`, `boardToken`, `boardUrl`, `detection` (`foundBy`, `confidence`, `evidenceUrl`)
- `openRoles`, `newRoles`, `closedRoles`, `firstRun`
- `hiringMomentum` — `strong hiring`, `steady hiring`, `quiet`, `cooling` or `no open roles`, from new vs open vs closed counts
- `departments` (roles per department), `topLocations`, `remoteRoles` / `remoteShare`
- `salaryDisclosedRoles` / `salaryDisclosedShare` — how much of the board publishes pay
- `medianDaysOpen`, `newestPostingDaysAgo`, `oldestPostingDaysAgo`
- `status` and `error` when a company could not be read (not charged)

**One record per open role** — the data:

`jobId`, `title`, `department`, `team`, `location`, `locations`, `workplaceType`, `isRemote`, `employmentType`, `salaryMin`, `salaryMax`, `salaryCurrency`, `salaryPeriod`, `salarySummary`, `postedAt`, `daysOpen`, `url`, `isNew`, `firstSeenAt`

Salary is taken from the ATS's structured pay field where it exists (Lever, Ashby) and, failing that, from the pay range written into the description. `salaryDisclosedShare` then tells you how much of a company's board is pay-transparent — useful on its own for pay-equity and pay-transparency work.

## What "new since last run" means

The Actor remembers the job ids it saw per board in a named key-value store (`hiring-signal-state`, one record per board) that persists between runs, so state survives even when a run's own storage does not.

- **First run:** no history, so a role counts as new when it was published within `newWithinDays` (default 7). The company record says `firstRun: true`.
- **Later runs:** any role that was not on the board last time is new, whatever its posting date. Roles that disappeared are counted in `closedRoles`.
- With `onlyNewSinceLastRun: true` the dataset contains only the new roles — a clean feed for a daily or hourly schedule, a Slack alert or a sheet.

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `companies` | array | — | Domains, careers-page URLs or ATS board URLs, one per line |
| `boards` | array of `{ats, token}` | — | Exact boards, skipping detection |
| `maxJobsPerCompany` | integer 1–1000 | `150` | Cap on role records per company (newest first); counts still cover the whole board |
| `onlyNewSinceLastRun` | boolean | `false` | Write only roles new since the previous run |
| `newWithinDays` | integer 1–90 | `7` | "New" window on the first run |
| `includeDescriptions` | boolean | `false` | Add up to 4,000 characters of description per role |
| `detectAts` | boolean | `true` | Allow board detection from the company's pages and domain |

```json
{
  "companies": ["stripe.com", "ramp.com", "notion.so"],
  "maxJobsPerCompany": 150,
  "onlyNewSinceLastRun": false,
  "newWithinDays": 7
}
```

## Real run

Input `["notion.so", "stripe.com", "https://career.teamtailor.com/jobs"]` (trimmed output):

```json
{
  "recordType": "company",
  "company": "Notion",
  "domain": "notion.so",
  "ats": "Ashby",
  "boardToken": "notion",
  "detection": {"ats": "Ashby", "atsKey": "ashby", "boardToken": "notion", "foundBy": "careers-page", "confidence": "high", "evidenceUrl": "https://www.notion.so/careers"},
  "openRoles": 172,
  "newRoles": 11,
  "closedRoles": 0,
  "firstRun": true,
  "hiringMomentum": "steady hiring",
  "departments": {"Sales": 70, "Outcomes Architect": 19, "Engineering": 16, "People": 16},
  "topLocations": [{"location": "San Francisco, California", "roles": 65}, {"location": "Dublin, Ireland", "roles": 33}],
  "salaryDisclosedRoles": 123,
  "salaryDisclosedShare": 0.715,
  "medianDaysOpen": 50,
  "status": "ok"
}
```

```json
{
  "recordType": "job",
  "company": "Notion",
  "ats": "Ashby",
  "jobId": "…",
  "title": "Software Engineer, Infrastructure Security",
  "department": "Engineering",
  "location": "San Francisco, California",
  "postedAt": "2026-12-07T16:28:09+00:00",
  "daysOpen": 2,
  "salaryMin": 230000,
  "salaryMax": 280000,
  "salaryCurrency": "USD",
  "salaryPeriod": "YEAR",
  "url": "https://jobs.ashbyhq.com/notion/…",
  "isNew": true
}
```

In the same run Stripe resolved through a domain probe (`foundBy: "probe"`, Greenhouse, 738 open roles, 44 published in the last week) and a Teamtailor board returned 19 roles in Stockholm and Chicago.

## Who uses it

- **B2B sales and GTM teams** — companies hiring in a department are buying in that department. Track target accounts and get the week a company opened three SDR roles, or stopped.
- **Recruiters and talent sourcing** — a multi-company feed with salary and location, normalised across six job systems, ready for a sheet or an ATS import.
- **Competitor and market research** — headcount direction per department, remote share and pay transparency across a market, one row per role.
- **Pay-transparency and HR compliance** — how often a market publishes salary ranges, and which postings still do not.
- **Data teams** — a clean, deduplicated jobs dataset without browser rendering: one API call per company.

## Pricing

Pay per event:

- **`company-scanned` — $0.05 per company** whose board was read successfully, whether it has 3 roles or 700. Cheaper than per-job pricing for anything but tiny boards.
- Apify's platform `apify-actor-start` event applies as usual.
- **A company that cannot be read is not charged** — no board found, HTTP error, timeout or unparseable answer is reported in the `company` record with `status: "error"` and costs nothing.
- Set a maximum cost per run (e.g. $0.50) to cap a run at ten companies; the Actor stops cleanly when the limit is reached and marks `stoppedEarly` in the summary.

## Price, plan by plan

| Apify plan | 1,000 items | Per item |
| --- | --- | --- |
| Free | $50.00 | $0.05 |
| Starter | $45.00 | $0.045 |
| Scale | $40.00 | $0.04 |
| Business | $35.00 | $0.035 |

The event price is $0.05 on the Free plan and steps down automatically on paid plans — the same event, the same records, nothing to configure.

**What the price means in practice.** Reading one company's board by hand — finding the ATS, paging the roles, comparing with last week — takes 10 to 20 minutes and is out of date the next morning. A scheduled run is $0.05 per company, $50 per 1,000 on Free and $35 on Business.

**You are never charged for a company that could not be read.** No board found, an HTTP error, a timeout or an unparseable answer still produces a `company` record with `status: "error"` and costs nothing — a 500-company target list charges only for the boards that answered.

**A hiring signal is worthless if you notice it a month late.** Daily runs cost five cents a company and tell you the week a department opened three roles — or stopped.

**The first 100 companies are covered by Apify's $5 monthly credit.**

## Schedule it

1. Save the input.
2. **Schedule** → daily (or every few hours for hiring-heavy markets).
3. Keep the same input — the board state lives in the named key-value store `hiring-signal-state`, so deltas survive between runs.
4. Turn on `onlyNewSinceLastRun` if you only want the changes, and connect the dataset to Slack, Sheets, Airtable or a webhook.

## Notes and limits

- Only public job boards of the six supported ATSs are read. Companies on Workday, iCIMS, SuccessFactors, Recruitee or a hand-built careers page come back as `status: "error"` and are not charged.
- Some careers pages load the job board only with JavaScript. When no board is found on the page, the Actor falls back to checking the company name against each ATS and reports the confidence.
- Salary is only available when the ATS or the description publishes it; `salaryDisclosedShare` tells you how much was found instead of guessing.
- Department names come from the ATS and differ between companies ("Engineering", "R&D", "Product & Engineering"); they are not normalised into a taxonomy.
- `hiringMomentum` is a plain rule over the counts (new vs open vs closed), not a prediction. Read it together with `openRoles`.
- Greenhouse boards are read in full (departments and offices included) even when descriptions are off; job descriptions are only written to the dataset when `includeDescriptions` is on.
- Public job data only: no candidate, contact or personal data is collected.

## One list, three more answers

Same URL, three more answers, same billing rule: you pay only for the items that were actually read.

| Actor | The question a buyer is really asking | Price |
| --- | --- | --- |
| [Shopify SEO Audit](https://apify.com/starlightseolab/shopify-ai-seo-auditor) | "Can ChatGPT read this store — and are the prices it quotes the ones they sell?" | $0.05 / store |
| [AI Crawler Check](https://apify.com/starlightseolab/ai-crawler-schema-auditor) | "Why does ChatGPT quote my competitor and never me?" — any website | $0.05 / site |
| [Link Preview API](https://apify.com/starlightseolab/link-preview-api) | "Will this link arrive as a card, or as a dead grey line?" | $0.01 / URL |

Run them on the same list: see whether the company is hiring, whether AI can read the site it sells from, and how the link renders in the mail you send. Each returns plain dataset records, so one sheet holds all of them.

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

## Output schema

`results` — the default dataset: one `company` record per input company, then one `job` record per open role.
`summary` — the default key-value store: `requested`, `companiesScanned`, `companiesOk`, `companiesFailed`, `jobsReturned`, `newJobs`, `stoppedEarly`, `generatedAt`, `actorVersion`.
