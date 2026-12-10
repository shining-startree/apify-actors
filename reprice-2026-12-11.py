#!/usr/bin/env python3
"""Reprice Apify Actors from $0.02 to $0.05 per event (2026-12-11).

Applies explicit, ordered string replacements so every price mention in the
READMEs stays arithmetically consistent:
  Free $0.05, Starter $0.045, Scale $0.04, Business $0.035  (~10% steps)
  1,000 items: $50 / $45 / $40 / $35
  $5 free credit covers 100 items
  default max cost per run $0.50 (10 items)
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent

SHOPIFY = [
    ("**First 250 audits free with Apify's $5 monthly credit · $20 per 1,000 after that",
     "**First 100 audits free with Apify's $5 monthly credit · $50 per 1,000 after that"),
    ("> **Run limit: $0.20 per run by default — about 10 stores.** That keeps a first test cheap. Auditing a bigger list? Raise **Maximum cost per run** in the run options before you start (e.g. $2 for 100 stores)",
     "> **Run limit: $0.50 per run by default — about 10 stores.** That keeps a first test cheap. Auditing a bigger list? Raise **Maximum cost per run** in the run options before you start (e.g. $5 for 100 stores)"),
    ("| `store-audited` (primary) | **$0.02 per store** |",
     "| `store-audited` (primary) | **$0.05 per store** |"),
    ("**Why $0.02:** a 1,000-store run costs the user $20 and gives an agency a fully scored, contactable prospect list — the same list sells for hundreds at lead vendors. For comparison, 1,000 store audits at list price use well under **$1 of platform usage** at 512 MB (roughly 15–25 HTTP requests and 5–20 s per store), so the margin is comfortable at $0.02.",
     "**Why $0.05:** a 1,000-store run costs the user $50 and gives an agency a fully scored, contactable prospect list — the same list sells for hundreds at lead vendors. For comparison, 1,000 store audits at list price use well under **$1 of platform usage** at 512 MB (roughly 15–25 HTTP requests and 5–20 s per store), so the margin is comfortable at $0.05."),
    ("Your payout is 80% of revenue minus platform usage. At $0.02 per store that is roughly **$0.014 net per audited store** (~$14 per 1,000 stores) for paying users.",
     "Your payout is 80% of revenue minus platform usage. At $0.05 per store that is roughly **$0.038 net per audited store** (~$38 per 1,000 stores) for paying users."),
    ("Suggested monetization setup: `store-audited` **$0.02**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.20** — about 10 audited stores. There is no minimum: a single-store run is charged $0.02.",
     "Suggested monetization setup: `store-audited` **$0.05**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.50** — about 10 audited stores. There is no minimum: a single-store run is charged $0.05."),
    ("| Free | $20.00 | $0.02 |\n| Starter | $18.00 | $0.018 |\n| Scale | $16.00 | $0.016 |\n| Business | $14.00 | $0.014 |",
     "| Free | $50.00 | $0.05 |\n| Starter | $45.00 | $0.045 |\n| Scale | $40.00 | $0.04 |\n| Business | $35.00 | $0.035 |"),
    ("The event price is $0.02 on the Free plan",
     "The event price is $0.05 on the Free plan"),
    ("At $0.02 it is two cents, and 1,000 stores is $20 on Free or $14 on Business.",
     "At $0.05 it is five cents, and 1,000 stores is $50 on Free or $35 on Business."),
    ("**The first 250 stores are covered by Apify's $5 monthly credit**",
     "**The first 100 stores are covered by Apify's $5 monthly credit**"),
    ("## Run limit: $0.20 per run by default",
     "## Run limit: $0.50 per run by default"),
    ("This Actor is published with **Maximum cost per run = $0.20**, which is about **10 audited stores** at $0.02 each.",
     "This Actor is published with **Maximum cost per run = $0.50**, which is about **10 audited stores** at $0.05 each."),
    ("2. Set **Maximum cost per run** to what the batch should cost: **$2 for 100 stores, $20 for 1,000 stores**.",
     "2. Set **Maximum cost per run** to what the batch should cost: **$5 for 100 stores, $50 for 1,000 stores**."),
    ("Left at $0.20, a 200-store list audits roughly the first 10 stores and stops there.",
     "Left at $0.50, a 200-store list audits roughly the first 10 stores and stops there."),
    ("There is no minimum charge: one store costs $0.02,",
     "There is no minimum charge: one store costs $0.05,"),
]

AICRAWLER = [
    ("**First 250 audits free with Apify's $5 monthly credit · $20 per 1,000 after that",
     "**First 100 audits free with Apify's $5 monthly credit · $50 per 1,000 after that"),
    ("> **Run limit: $0.20 per run by default — about 10 sites.** That keeps a first test cheap. Auditing a bigger list? Raise **Maximum cost per run** in the run options before you start (e.g. $2 for 100 sites)",
     "> **Run limit: $0.50 per run by default — about 10 sites.** That keeps a first test cheap. Auditing a bigger list? Raise **Maximum cost per run** in the run options before you start (e.g. $5 for 100 sites)"),
    ("| `site-audited` (primary) | **$0.02 per site** |",
     "| `site-audited` (primary) | **$0.05 per site** |"),
    ("**Why $0.02:** 1,000 sites cost the user $20, and a single-site audit is what an agency bills a client for. Platform usage per site is a fraction of a cent (10–25 HTTP requests, 1–5 s at 512 MB), so even at the default discount tiers the margin holds. Your payout is 80% of revenue minus usage, about **$0.014 net per site**;",
     "**Why $0.05:** 1,000 sites cost the user $50, and a single-site audit is what an agency bills a client for. Platform usage per site is a fraction of a cent (10–25 HTTP requests, 1–5 s at 512 MB), so even at the default discount tiers the margin holds. Your payout is 80% of revenue minus usage, about **$0.039 net per site**;"),
    ("Suggested setup in Console: `site-audited` **$0.02**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.20** — about 10 sites. There is no minimum: a single-site run is charged $0.02.",
     "Suggested setup in Console: `site-audited` **$0.05**, `apify-default-dataset-item` removed, and a default **Maximum cost per run of $0.50** — about 10 sites. There is no minimum: a single-site run is charged $0.05."),
    ("| Free | $20.00 | $0.02 |\n| Starter | $18.00 | $0.018 |\n| Scale | $16.00 | $0.016 |\n| Business | $14.00 | $0.014 |",
     "| Free | $50.00 | $0.05 |\n| Starter | $45.00 | $0.045 |\n| Scale | $40.00 | $0.04 |\n| Business | $35.00 | $0.035 |"),
    ("The event price is $0.02 on the Free plan",
     "The event price is $0.05 on the Free plan"),
    ("At $0.02 it is two cents, and 1,000 sites is $20 on Free or $14 on Business.",
     "At $0.05 it is five cents, and 1,000 sites is $50 on Free or $35 on Business."),
    ("**The first 250 sites are covered by Apify's $5 monthly credit**",
     "**The first 100 sites are covered by Apify's $5 monthly credit**"),
    ("## Run limit: $0.20 per run by default",
     "## Run limit: $0.50 per run by default"),
    ("This Actor is published with **Maximum cost per run = $0.20**, which is about **10 audited sites** at $0.02 each",
     "This Actor is published with **Maximum cost per run = $0.50**, which is about **10 audited sites** at $0.05 each"),
    ("2. Set **Maximum cost per run** to what the batch should cost: **$2 for 100 sites, $20 for 1,000 sites**.",
     "2. Set **Maximum cost per run** to what the batch should cost: **$5 for 100 sites, $50 for 1,000 sites**."),
    ("Left at $0.20, a 200-domain list audits roughly the first 10 domains and stops there.",
     "Left at $0.50, a 200-domain list audits roughly the first 10 domains and stops there."),
    ("There is no minimum charge: one site costs $0.02,",
     "There is no minimum charge: one site costs $0.05,"),
]

HIRING = [
    ("**First 250 company scans free with Apify's $5 monthly credit · $20 per 1,000 after that",
     "**First 100 company scans free with Apify's $5 monthly credit · $50 per 1,000 after that"),
    ("- **`company-scanned` — $0.02 per company**",
     "- **`company-scanned` — $0.05 per company**"),
    ("- Set a maximum cost per run (e.g. $0.20) to cap a run at ten companies;",
     "-  Set a maximum cost per run (e.g. $0.50) to cap a run at ten companies;"),
    ("| Free | $20.00 | $0.02 |\n| Starter | $18.00 | $0.018 |\n| Scale | $16.00 | $0.016 |\n| Business | $14.00 | $0.014 |",
     "| Free | $50.00 | $0.05 |\n| Starter | $45.00 | $0.045 |\n| Scale | $40.00 | $0.04 |\n| Business | $35.00 | $0.035 |"),
    ("The event price is $0.02 on the Free plan",
     "The event price is $0.05 on the Free plan"),
    ("A scheduled run is $0.02 per company, $20 per 1,000 on Free and $14 on Business.",
     "A scheduled run is $0.05 per company, $50 per 1,000 on Free and $35 on Business."),
    ("Daily runs cost two cents a company",
     "Daily runs cost five cents a company"),
    ("**The first 250 companies are covered by Apify's $5 monthly credit.**",
     "**The first 100 companies are covered by Apify's $5 monthly credit.**"),
]

CROSS_SELL = [
    ("| $0.02 / store |", "| $0.05 / store |"),
    ("| $0.02 / site |", "| $0.05 / site |"),
    ("| $0.02 / company |", "| $0.05 / company |"),
]

ROOT_KO = [
    ("`store-audited` **$0.02 / 스토어**", "`store-audited` **$0.05 / 스토어**"),
    ("`site-audited` **$0.02 / 사이트**", "`site-audited` **$0.05 / 사이트**"),
    ("`company-scanned` **$0.02 / 회사**", "`company-scanned` **$0.05 / 회사**"),
    ("`store-audited` = $0.02", "`store-audited` = $0.05"),
    ("`site-audited` = $0.02", "`site-audited` = $0.05"),
    ("| 실행당 최소 최대비용 | $0.20 | $0.20 |", "| 실행당 최소 최대비용 | $0.50 | $0.50 |"),
]

TARGETS = [
    ("shopify-ai-seo-auditor/README.md", SHOPIFY + CROSS_SELL),
    ("ai-crawler-schema-auditor/README.md", AICRAWLER + CROSS_SELL),
    ("hiring-signal-monitor/README.md", HIRING + CROSS_SELL),
    ("link-preview-api/README.md", CROSS_SELL),
    ("README.md", ROOT_KO),
]

failed = False
for rel, pairs in TARGETS:
    p = ROOT / rel
    text = p.read_text(encoding="utf-8")
    original = text
    for old, new in pairs:
        if old not in text:
            print(f"MISS  {rel}: {old[:90]!r}")
            failed = True
            continue
        text = text.replace(old, new)
    if text != original:
        p.write_text(text, encoding="utf-8")
        print(f"wrote {rel}")

# leftover audit
import re
for rel, _ in TARGETS:
    text = (ROOT / rel).read_text(encoding="utf-8")
    for m in re.finditer(r"\$0\.(02|018|016|014)\b|\$20\.00|\$18\.00|\$16\.00|\$14\.00|250 (audits|stores|sites|companies|previews)|\$0\.20|two cents", text):
        line = text[:m.start()].count("\n") + 1
        print(f"LEFTOVER {rel}:{line}: {m.group(0)}")

sys.exit(1 if failed else 0)
