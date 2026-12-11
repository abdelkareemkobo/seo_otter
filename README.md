<p align="center">
  <a href="https://www.seootter.com/en">
    <img src="docs/assets/hero-banner.png" alt="SEO Otter: Free open source SEO tool and local MCP engine for AI agents" width="100%">
  </a>
</p>

<p>
  <a href="https://www.seootter.com/en">Website & Free Otter Check</a> ·
  <a href="https://www.seootter.com/en/tools/mcp-config-builder">MCP Config Builder</a> ·
  <a href="https://www.seootter.com/en/tools/serp-preview">SERP Preview</a> ·
  <a href="https://www.seootter.com/en/mcp-seo-server">23 MCP Tools</a> ·
  <a href="docs/building-an-adapter.md">Build an Adapter</a>
</p>

# SEO Otter

**See your site the way Google and ChatGPT see it. Free, open source, and local.**

SEO Otter (`seootter`) is a pure-Python open source SEO engine and read-only MCP server. Connect your Google Search Console and Bing Webmaster Tools once on your own machine, keep years of history in local SQLite, and let Claude, Cursor, Codex, or your own AI agent audit pages, spot 2026 AI Overview drops, and refresh content with zero monthly SaaS fees.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/approval-ui-dark.svg">
  <img src="docs/assets/approval-ui-light.svg" alt="SEO Otter approval-first workspace showing connected websites, recommended fixes awaiting approval, and organic clicks trend">
</picture>

## Features

### Local search engine + 23 read-only MCP tools

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img src="docs/assets/architecture-light.svg" alt="Local architecture diagram: Google Search Console, Bing, and Live Website flow into local SQLite MCP engine connected to Claude, Cursor, Codex, and custom agents">
</picture>

- Sync Google Search Console and Bing once onto your own computer (keeps history past Google's 16-month limit).
- Expose **23 strictly read-only MCP tools** (`seootter mcp`) returning compact `{columns, rows}` tables (~55% fewer prompt tokens than verbose JSON) plus safe read-only SQL (`?mode=ro`, `PRAGMA query_only = ON`, 3s timeout).

### 2026 AI search & bot gate

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/bot-gate-dark.svg">
  <img src="docs/assets/bot-gate-light.svg" alt="Bot gate diagram showing robots.txt and llms.txt routing all 8 search and AI crawlers">
</picture>

- Query official 2026 Google Search Console `generative-ai` (AI Overviews & AI Mode) and `multimodal` (Google Lens / Circle to Search) traffic.
- Audit all 8 major search and AI bots (`Googlebot`, `Bingbot`, `OAI-SearchBot`, `ChatGPT-User`, `PerplexityBot`, `ClaudeBot`, `Google-Extended`, `GPTBot`) per RFC 9309, detect `/llms.txt` HTML SPA traps, validate 20 Rich Results & Merchant Listing schemas, and check real-user CrUX `INP`.

### Build your own workflows & adapters

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflows-dark.svg">
  <img src="docs/assets/workflows-light.svg" alt="SEO Otter Core fanning out to Content Refresh, OpenWuilt Store Agent, Agency Watchdog, and Custom Adapters">
</picture>

- Built-in async web crawler works on any public website (WordPress, Shopify, Next.js, Astro, custom apps).
- Pluggable Python entry-point adapters (`seootter.adapters`) connect local Markdown repos (`seootter-markdown`) and e-commerce stores (`seootter-wuilt` / [OpenWuilt](https://www.seootter.com/en/openwuilt)) with safe dry-run diffs before applying changes.

## Why SEO Otter

| What matters | SEO Otter (Free MIT) | Paid SEO Suites ($99 to $500/mo) | Pasting CSVs into AI | Older OSS Crawlers |
| :--- | :--- | :--- | :--- | :--- |
| **Price & site limits** | **$0 · Unlimited sites** | $99 to $500/mo + seat caps | Manual exports every time | Free, often 1 site |
| **Google + Bing history** | **Years stored locally (SQLite)** | Locked in vendor cloud | Cut off by context window | No Search Console history |
| **AI agent ready (MCP)** | **23 read-only MCP tools (-55% tokens)** | No local MCP server | Manual CSV paste per prompt | CLI scripts only |
| **2026 AI Search & GEO** | **AI Overviews, Lens, 8 AI bots, llms.txt** | Paid add-ons or missing | Guesses without real clicks | Misses AI Overviews & bots |
| **Live site safety** | **Read-only default + diff approval** | Manual copy-paste | Risky blind rewrites | Crawl-only |
| **E-Commerce & CMS** | **Any URL + Markdown & Wuilt adapters** | Generic crawler only | No catalog connection | Usually 1 framework |

## Get started

Prefer a guided setup for Claude Desktop, Cursor, Claude Code, Codex, or Antigravity? Use the interactive [MCP Config Builder](https://www.seootter.com/en/tools/mcp-config-builder).

### 1. Install in under 2 seconds (Python 3.12+, 10 deps)

```bash
uv tool install git+https://github.com/abdelkareemkobo/seo_otter.git
```

### 2. Connect Google Search Console & Bing locally once

```bash
# Guided setup wizard (creates ~/.config/seootter/.env, SQLite DB, and registers first site)
seootter init

# Verify setup, database, adapters, and print MCP config
seootter doctor

# Incremental daily sync (fetches only missing finalized Pacific Time days)
seootter sync example.com --days 28
seootter bing sync example.com
```

### 3. Attach to Claude, Cursor, Codex, or Antigravity (MCP)

```json
{
  "mcpServers": {
    "seootter": {
      "command": "seootter",
      "args": ["mcp"]
    }
  }
}
```

Or run directly from your terminal:

```bash
# 1-call page optimization dossier (HTML/schema + Google & Bing + gaps + priorities)
seootter brief example.com https://example.com/guide --days 28

# Striking-distance page-1 wins (positions 5 to 25) & AI Overview CTR drops
seootter wins example.com --days 28
seootter aio-drops example.com --days 28

# 2026 GSC Generative AI (AI Overviews / AI Mode) & Multimodal (Google Lens)
seootter ai-search example.com --mode generative-ai --days 28
seootter ai-search example.com --mode multimodal --days 28

# Technical, site-wide, GEO (robots.txt + llms.txt), and PageSpeed CrUX INP checks
seootter audit https://example.com/products/item --json
seootter audit-site https://example.com --limit 50 --check-links
seootter geo-check https://example.com
seootter pagespeed https://example.com --strategy mobile

# English + Arabic content gaps, rising YoY queries, internal links, and Google vs Bing
seootter gaps example.com https://example.com/guide --days 28
seootter rising example.com --days 28
seootter links example.com https://example.com --crawl-limit 25
seootter compare-engines example.com --days 90

# Portfolio anomaly digest, URL inspection, IndexNow (CLI-only), and safe read-only SQL
seootter digest --days 14
seootter index-check example.com https://example.com/guide
seootter indexnow submit https://example.com/new-post --dry-run
seootter sql "SELECT query, SUM(clicks) AS c FROM searchanalytics GROUP BY 1 ORDER BY c DESC LIMIT 10" --format tsv
```

## Plugin adapters (`seootter.adapters`)

External packages register a `SiteSource` or `SiteWriter` via `pyproject.toml` without bloating core:

```toml
[project.entry-points."seootter.adapters"]
wuilt = "seootter_wuilt.adapter:WuiltAdapter"
```

Read [docs/building-an-adapter.md](docs/building-an-adapter.md) to build your own adapter in ~40 lines of Python.

## License

MIT. Built for site owners, SEO practitioners, and developers. Try the free online checker at [seootter.com](https://www.seootter.com/en).
