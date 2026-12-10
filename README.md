# seootter v2

Lean, local-first SEO intelligence CLI and MCP server for developers, AI coding agents, and e-commerce stores.

## Why seootter v2?

Most SEO tools cost $100+/month, lock your Google Search Console data behind 16-month limits, or only speak WordPress.
`seootter` keeps your search history in a local SQLite database, works with **any website out of the box** via sitemap + live HTML, and exposes clean `--json` and **MCP** tools so your AI coding agent can find real gaps without keyword stuffing.

## What's built for 2026 SEO

- **Honest GSC local history:** Atomic daily sync (`gscsyncday`), separate ungrouped property totals (`gscpropertytotal`), and impression-weighted position.
- **AI Overview / zero-click CTR drop detector (`seootter aio-drops`):** Surfaces queries and pages where impressions and rank stayed steady, yet CTR dropped.
- **English + Arabic content gap analysis (`seootter gaps`):** Compares any live page against the real GSC queries it ranks for to surface unanswered questions.
- **Zero-config live HTML & E-commerce audit (`seootter audit`):** Checks canonicals, `noindex`, headings, image alt text, and 2026 `Product` / `Offer` Merchant Listing JSON-LD (`hasMerchantReturnPolicy`, `shippingDetails`, `availability`).
- **Extensible adapter protocol:** Built-in `WebSource` works on any website (Astro, Next.js, Shopify, Wuilt, Salla, WordPress). External store writers (`openwuilt`, Shopify, etc.) plug in via Python entry points (`seootter.adapters`) without bloating core.
- **Built-in MCP server (`seootter mcp`):** Ready for Antigravity, Claude Code, Codex, and Cursor.

## Quick Start

```bash
uv tool install --editable .

# First-time setup wizard (creates ~/.config/seootter/.env, DB, and registers first site)
seootter init

# Check setup, DB, adapters, and print copy-paste MCP config
seootter doctor

# List sites and local history
seootter sites

# Incremental daily GSC sync (only fetches missing finalized days)
seootter sync example.com --days 30

# Compare current vs previous 28-day visibility
seootter visibility example.com --days 28 --json

# Spot striking-distance wins (positions 5-25)
seootter wins example.com --days 28

# Spot 2026 AI Overview / zero-click CTR drops
seootter aio-drops example.com --days 28

# Spot real unanswered queries on any live page
seootter gaps example.com https://example.com/guide --days 28

# 1-call page optimization brief (HTML/schema + Google & Bing + gaps + ordered priorities)
seootter brief example.com https://example.com/guide --days 28

# Zero-config single-URL, async site-wide (+ broken links/orphans), or 2026 AI Search / GEO audit
seootter audit https://example.com/products/item --json
seootter audit-site https://example.com --limit 50 --check-links
seootter geo-check https://example.com

# Portfolio-wide SEO anomaly digest (traffic cliffs, rank drops, AIO CTR drops, stale syncs)
seootter digest --days 14

# Core Web Vitals (Lab Lighthouse + 2026 CrUX Field INP <= 200ms)
seootter pagespeed https://example.com --strategy mobile

# 2026 GSC Generative AI (AI Overviews / AI Mode) & Multimodal (Lens / Circle to Search)
seootter ai-search example.com --mode generative-ai --days 28
seootter ai-search example.com --mode multimodal --days 28

# Rising breakout queries + Year-over-Year (YoY) comparison & zero-ML internal link suggestions
seootter rising example.com --days 28
seootter links example.com https://example.com --crawl-limit 25

# Tracked money keywords & ignored noise filters
seootter track add example.com "best running shoes"
seootter track rank example.com --days 28
seootter ignore add example.com "irrelevant query"

# GSC URL Inspection & stored index coverage report
seootter index-check example.com https://example.com/guide
seootter index-report example.com

# Composable GSC query builder & token-efficient TSV/compact output for agents
seootter query example.com --group-by query --country usa --device mobile --query-contains "price" --format tsv
seootter query example.com --group-by week --page-contains "/blog/" --days 90 --format compact

# Safe read-only SQL escape hatch across Google, Bing, and IndexStatus
seootter sql "SELECT site_url, COUNT(*) AS days FROM gscsyncday GROUP BY site_url" --format tsv

# Bing Webmaster Tools sync, stats & Google-vs-Bing comparison
seootter bing sync example.com
seootter bing stats example.com --json
seootter compare-engines example.com --days 90

# IndexNow instant URL notification (CLI-only, with dry-run & preflight key check)
seootter indexnow keygen
seootter indexnow submit https://example.com/new-post --dry-run

# Start read-only MCP server over stdio
seootter mcp
```

## Plugin Adapters (`seootter.adapters`)

External packages (such as `openwuilt` or a Shopify/Markdown plugin) can register a `SiteSource` or `SiteWriter` in their own `pyproject.toml`:

```toml
[project.entry-points."seootter.adapters"]
wuilt = "openwuilt.adapter:WuiltAdapter"
```
