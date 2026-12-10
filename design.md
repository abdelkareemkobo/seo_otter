# SEO RAT — Design & Roadmap

## Philosophy

Context-aware SEO optimization with human in the loop. Built for developers using Astro, Quarto, FastHTML, and nbdev —
not WordPress.

---

## 🔄 In Progress

## Integerations with other systems

### Salaa

### Wordpress

### shopfiy

### odoo system

### easyorder egypt

### sllr

### On-Page Technical SEO

- [ ] Canonical tag detection
- [ ] Meta robots / noindex detection
- [ ] Hreflang tags

### Content Enhancements

- [ ] Alt text suggestions
- [ ] Broken link detection (async httpx 404 checks)

### Medium Priority

- [ ] Social meta (OpenGraph, Twitter Cards)

### Lower Priority

- [ ] Full content near-duplicate detection (MinHash already in place)
- [ ] NLP FAQ extraction (DSPy)
- [ ] Image uniqueness / compression / lazy loading checks
- [ ] robots.txt / noindex controls

### Schema

- [ ] Competitor schema analysis (browser extension — needs $5 store fee)

## 🔮 Future / Ideas

- LLM-powered per-page improvement suggestions
- BERT query intent classifier
- Agentic orchestrator (plan + execute)
- GSC seasonal/YoY trend analysis
- Bing integration (IndexNow + Bing AI trends)
- How do Ahrefs/SEMrush get domain visitor data?

---

## ✅ Shipped (Archive)

### Stores

#### Wuilt

- [x] Connect with GSC Data correctly
- [x] Does wuilt support schema.org ?
  - [x] I think it doesn't suppport

### Keyword Intelligence

- [x] smart missing queries filter
  - [x] use dspy signature
  - [x] cache the answers if they are not changed
  - [x] UI dedicated page

### PageSpeed support

- [x] support PageSpeed for performance and errors suggestion into the report
- [x] store them in a database for reports
- [x] add it into the UI
  [x] settings for api key

****

- [x] Internal linking suggestions (embedding-based)
- [x] Manual focus keyword input + automatic secondary keyword assignment (needs UI)

### Infrastructure

- [x] Auth: one-time OAuth flow, token cached
- [x] Daily GSC sync with smart gap detection
- [x] Syncthing database backup
- [x] Article path change reflection in DB
- [x] `index.ipynb` documentation

### Content Analysis

- [x] Primary keyword placement (title, H1, first paragraph, URL)
- [x] Heading hierarchy (H2/H3 structure)
- [x] Content freshness detection
- [x] Missing queries per page
- [x] Content gap analysis
- [x] Internal link count (flag < 3)
- [x] Orphan pages detection

### GSC Signals

- [x] Rising vs declining query detection
- [x] Query intent classification (rule-based)
- [x] Green keyword detection
- [x] Rank tracking by country/keyword
- [x] Date range comparison
- [x] Country breakdown

### Schema & Structured Data

- [x] Schema validation (26 Google-supported types)
- [x] FAQ extraction from GSC queries

### Index Tracking

- [x] Not-indexed pages with coverage reasons
- [x] Index status history over time

### CLI (16 commands)

- [x] `seo-otter-sync`
- [x] `seo-otter-report`
- [x] `seo-otter-audit`
- [x] `seo-otter-rank`
- [x] `seo-otter-trend`
- [x] `seo-otter-top-pages`
- [x] `seo-otter-wins`
- [x] `seo-otter-canob`
- [x] `seo-otter-index-check`
- [x] `seo-otter-index-report`
- [x] `seo-otter-index-refresh`
- [x] `seo-otter-crawl-errors`
- [x] `seo-otter-compare`
- [x] `seo-otter-country-breakdown`
- [x] `seo-otter-schema-check`
- [x] `seo-otter-faq`

### Content Mapping

- [x] Markdown files (direct, slug, limax modes)
- [x] HTML fallback via `::fetch::` sentinel
- [x] Tested: kareemai.com, awazly.com, shelid.com, emdadelgaz.com, alainclean.com, smaagarden.com

### Web App (FastHTML)

- [x] Add/manage websites UI
- [x] Data sync UI
- [x] Article CRUD
- [x] SERPWatcher
- [x] SEO Report (with caching + parallel fetch)

---
