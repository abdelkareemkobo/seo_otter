"""Built-in Model Context Protocol (MCP) server for AI coding agents (`seootter mcp`).

Designed for maximum agent flexibility AND token efficiency:
- List outputs use compact `{columns, rows}` format (~55-65% fewer tokens than repeated-key JSON).
- Includes `query_search` (composable filters/group_by) and `query_sql` (read-only SQLite escape hatch).
- Strictly read-only (no external site or IndexNow mutations).
"""

from __future__ import annotations

from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from .adapters import get_source
from .adapters.web import WebSource
from .analysis.audit import audit_page, audit_site_documents
from .analysis.brief import build_page_brief
from .analysis.digest import build_anomaly_digest
from .analysis.gaps import find_content_gaps
from .analysis.geo import run_geo_check
from .analysis.links import suggest_internal_links
from .analysis.search import (
    compare_google_vs_bing,
    get_aio_drops,
    get_cannibalization,
    get_quick_wins,
    get_rising_queries,
    get_stored_totals,
    get_top_pages,
    get_top_queries,
    get_tracked_keyword_ranks,
    get_yoy_comparison,
    resolve_analysis_window,
)
from .analysis.search import query_search as run_query_search
from .config import Settings
from .db import Database
from .formatters import compact_table
from .providers.gsc import GSCProvider, previous_window
from .providers.pagespeed import fetch_pagespeed


def create_mcp_server(db_path: str | None = None) -> _MCPServer:
    mcp = _MCPServer(
        name="seootter",
        instructions=(
            "Token-efficient, local-first SEO intelligence for any website or e-commerce store. "
            "List tools return compact {columns, rows} tables to save context tokens. "
            "Use `query_search` for custom GSC filtering/grouping, or `db_schema` + `query_sql` "
            "for any custom read-only SQL join across Google, Bing, and IndexStatus."
        ),
    )

    def _db() -> Database:
        settings = Settings.load(db_path=db_path)
        db = Database(settings.db_path)
        db.ensure_schema()
        return db

    @mcp.tool()
    def list_websites() -> dict[str, Any]:
        """List registered websites and stored GSC date ranges (compact columns/rows)."""
        db = _db()
        rows = []
        for site in db.list_websites():
            prop = db.resolve_site_url(str(site.id))
            min_d, max_d, count = db.get_data_date_bounds(prop)
            rows.append([site.id, site.name, site.url, site.lang, prop, min_d, max_d, count])
        return {
            "columns": ["id", "name", "url", "lang", "gsc_property", "min_date", "max_date", "rows"],
            "rows": rows,
            "row_count": len(rows),
        }

    @mcp.tool()
    def query_search(
        site: str,
        group_by: str = "query",
        days: int = 28,
        start_date: str | None = None,
        end_date: str | None = None,
        query_contains: str | None = None,
        page_contains: str | None = None,
        country: str | None = None,
        device: str | None = None,
        min_impressions: int = 0,
        min_clicks: int = 0,
        min_pos: float | None = None,
        max_pos: float | None = None,
        sort_by: str = "impressions",
        descending: bool = True,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Flexible composable GSC query: group by query|page|country|device|date|week|month with any filters."""
        db = _db()
        prop = db.resolve_site_url(site)
        return run_query_search(
            db,
            prop,
            group_by=group_by,
            days=days,
            start_date=start_date,
            end_date=end_date,
            query_contains=query_contains,
            page_contains=page_contains,
            country=country,
            device=device,
            min_impressions=min_impressions,
            min_clicks=min_clicks,
            min_pos=min_pos,
            max_pos=max_pos,
            sort_by=sort_by,
            descending=descending,
            limit=limit,
        )

    @mcp.tool()
    def db_schema() -> dict[str, list[str]]:
        """Return compact table -> columns map for seo.db before running custom read-only SQL."""
        return _db().get_schema_summary()

    @mcp.tool()
    def query_sql(sql: str, max_rows: int = 100) -> dict[str, Any]:
        """Run a strictly read-only SELECT/WITH SQL query on seo.db (mode=ro + query_only)."""
        return _db().run_readonly_sql(sql, max_rows=max_rows)

    @mcp.tool()
    def get_visibility(site: str, days: int = 28, limit: int = 10) -> dict[str, Any]:
        """Compare current vs previous window totals, top queries, and top pages (compact tables)."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        prev_start, prev_end = previous_window(start, end)
        return {
            "site_url": prop,
            "window": [start, end],
            "prev_window": [prev_start, prev_end],
            "current": get_stored_totals(db, prop, start, end).model_dump(),
            "previous": get_stored_totals(db, prop, prev_start, prev_end).model_dump(),
            "top_queries": compact_table(
                get_top_queries(db, prop, start, end, limit=limit),
                ["query", "impressions", "clicks", "ctr", "position"],
            ),
            "top_pages": compact_table(
                get_top_pages(db, prop, start, end, limit=limit),
                ["page", "impressions", "clicks", "ctr", "position"],
            ),
        }

    @mcp.tool()
    def quick_wins(
        site: str,
        days: int = 28,
        min_impressions: int = 100,
        min_position: float = 5.0,
        max_position: float = 25.0,
        country: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Find high-impression striking-distance queries (positions 5-25) with their top page."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        wins = get_quick_wins(
            db,
            prop,
            start,
            end,
            min_impressions=min_impressions,
            min_position=min_position,
            max_position=max_position,
            country=country,
            limit=limit,
        )
        return {
            "site_url": prop,
            "window": [start, end],
            **compact_table(wins, ["query", "impressions", "clicks", "position", "ctr", "page"]),
        }

    @mcp.tool()
    def aio_ctr_drops(
        site: str,
        days: int = 28,
        by: str = "query",
        min_impressions: int = 200,
        min_ctr_drop_pct: float = 20.0,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Detect 2026 AI Overview / zero-click CTR drops where impressions & rank held steady."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        drops = get_aio_drops(
            db,
            prop,
            start,
            end,
            by=by,
            min_impressions=min_impressions,
            min_ctr_drop_pct=min_ctr_drop_pct,
            limit=limit,
        )
        return {
            "site_url": prop,
            "window": [start, end],
            "by": by,
            **compact_table(
                drops,
                [
                    "target",
                    "prev_impressions",
                    "curr_impressions",
                    "prev_ctr",
                    "curr_ctr",
                    "ctr_drop_pct",
                    "prev_position",
                    "curr_position",
                ],
            ),
        }

    @mcp.tool()
    def cannibalization(
        site: str, days: int = 28, min_impressions: int = 100, limit: int = 15
    ) -> list[dict[str, Any]]:
        """Find queries where 2+ distinct pages (fragments stripped) compete for impressions."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        items = get_cannibalization(
            db, prop, start, end, min_impressions=min_impressions, limit=limit
        )
        return [
            {
                "query": item.query,
                "impr": item.total_impressions,
                "pages": [[p.page, p.impressions, p.clicks, p.position] for p in item.pages[:4]],
            }
            for item in items
        ]

    @mcp.tool()
    def page_content_gaps(
        site: str, page_url: str, days: int = 28, min_impressions: int = 20, limit: int = 20
    ) -> dict[str, Any]:
        """Fetch a live page and find real GSC queries (EN & Arabic) missing from its visible copy."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        queries = get_top_queries(
            db, prop, start, end, page_url=page_url, sort_by="impressions", limit=150
        )
        doc = get_source("web").fetch_page(page_url)
        gaps = find_content_gaps(doc, queries, min_impressions=min_impressions, limit=limit)
        return {
            "page_url": page_url,
            "window": [start, end],
            "title": doc.title,
            "word_count": doc.word_count,
            **compact_table(
                gaps, ["query", "impressions", "position", "is_question", "missing_terms"]
            ),
        }

    @mcp.tool()
    def audit_url(url: str) -> dict[str, Any]:
        """Run a zero-config technical SEO and 2026 e-commerce JSON-LD audit on any live URL."""
        doc = get_source("web").fetch_page(url)
        audit = audit_page(doc)
        return {
            "url": audit.url,
            "status_code": audit.status_code,
            "is_ecommerce": audit.is_ecommerce_page,
            "title": audit.title,
            "title_len": audit.title_length,
            "desc_len": audit.meta_description_length,
            "canonical": audit.canonical,
            "robots": audit.meta_robots,
            "h1_count": audit.h1_count,
            "words": audit.word_count,
            "internal_links": audit.internal_links,
            "schemas": audit.schema_types,
            "issues": [[i.severity, i.code, i.message] for i in audit.issues],
        }

    @mcp.tool()
    def audit_site(
        site_url: str, limit: int = 30, concurrency: int = 8, check_links: bool = False
    ) -> dict[str, Any]:
        """Concurrently crawl sitemap URLs to spot 4xx/5xx, noindex leaks, orphans, duplicates & broken links."""
        ws = WebSource()
        urls = ws.list_urls(site_url, limit=limit)
        docs = ws.fetch_pages(urls, concurrency=concurrency)
        link_statuses: dict[str, int] | None = None
        if check_links:
            candidates: list[str] = []
            for d in docs:
                candidates.extend(d.internal_link_targets)
                candidates.extend(d.external_link_targets)
            unique_candidates = list(dict.fromkeys(candidates))[:150]
            link_statuses = ws.check_urls_status(unique_candidates, concurrency=max(concurrency, 12))
        summary = audit_site_documents(site_url, docs, link_statuses=link_statuses)
        return {
            "site_url": summary.site_url,
            "pages_audited": summary.pages_audited,
            "http_errors": summary.http_errors,
            "noindex_in_sitemap": summary.noindex_in_sitemap,
            "orphan_pages": summary.orphan_pages[:25],
            "broken_links": [
                [b.status_code, b.source_url, b.target_url, b.is_internal]
                for b in summary.broken_links[:25]
            ],
            "duplicate_titles": [d.model_dump() for d in summary.duplicate_titles],
            "duplicate_descriptions": [d.model_dump() for d in summary.duplicate_descriptions],
            "issue_counts": summary.issue_counts,
            "flagged_pages": [
                [p.url, p.status_code, [i.code for i in p.issues]]
                for p in summary.pages
                if p.issues or p.status_code >= 400
            ],
        }

    @mcp.tool()
    def page_brief(site: str, page_url: str, days: int = 28) -> dict[str, Any]:
        """1-call compact dossier: HTML/schema audit + Google/Bing metrics + gaps + ordered priorities."""
        db = _db()
        b = build_page_brief(db, site, page_url, days=days)
        return {
            "site_url": b.site_url,
            "page_url": b.page_url,
            "window": b.window,
            "google": [b.google_clicks, b.google_impressions, b.google_ctr, b.google_position],
            "prev_google": [b.prev_google_clicks, b.prev_google_impressions],
            "bing": [b.bing_clicks, b.bing_impressions],
            "html": {
                "status": b.audit.status_code,
                "title": b.audit.title,
                "title_len": b.audit.title_length,
                "desc_len": b.audit.meta_description_length,
                "words": b.audit.word_count,
                "h1s": b.audit.h1_count,
                "schemas": b.audit.schema_types,
                "issues": [[i.severity, i.code, i.message] for i in b.audit.issues],
            },
            "priorities": b.priorities,
            "top_queries": compact_table(
                b.top_queries, ["query", "impressions", "clicks", "position", "ctr"]
            ),
            "content_gaps": compact_table(
                b.content_gaps, ["query", "impressions", "position", "is_question", "missing_terms"]
            ),
        }

    @mcp.tool()
    def bing_overview(
        site: str, start_date: str | None = None, end_date: str | None = None, limit: int = 20
    ) -> dict[str, Any]:
        """Read-only overview of locally synced Bing Webmaster weekly query & page stats."""
        db = _db()
        bing_url = db.resolve_bing_site_url(site)
        ov = db.get_bing_overview(bing_url, start_date=start_date, end_date=end_date, limit=limit)
        return {
            "site_url": ov.site_url,
            "window": [ov.start_date, ov.end_date],
            "clicks": ov.total_clicks,
            "impressions": ov.total_impressions,
            "top_queries": compact_table(
                ov.top_queries, ["query", "impressions", "clicks", "ctr", "position"]
            ),
            "top_pages": compact_table(
                ov.top_pages, ["page", "impressions", "clicks", "ctr", "position"]
            ),
        }

    @mcp.tool()
    def index_report(site: str, limit: int = 20) -> dict[str, Any]:
        """Summarize stored Google Search Console URL indexing verdicts and non-indexed pages."""
        db = _db()
        prop = db.resolve_site_url(site)
        rep = db.get_index_report(prop, sample_limit=limit)
        return {
            "site_url": rep.site_url,
            "total": rep.total_urls,
            "indexed": rep.indexed_count,
            "not_indexed": rep.not_indexed_count,
            "by_state": rep.by_coverage_state,
            "samples": compact_table(
                rep.not_indexed_samples, ["page_url", "verdict", "coverage_state", "last_crawl_time"]
            ),
        }

    @mcp.tool()
    def compare_engines(site: str, days: int = 90, limit: int = 15) -> dict[str, Any]:
        """Compare Google Search Console vs Bing Webmaster (ChatGPT Search) queries side by side."""
        db = _db()
        gsc_prop = db.resolve_site_url(site)
        bing_url = db.resolve_bing_site_url(site)
        comp = compare_google_vs_bing(db, gsc_prop, bing_url, days=days, limit=limit)
        cols = [
            "query",
            "google_impressions",
            "google_position",
            "bing_impressions",
            "bing_position",
        ]
        return {
            "gsc_site_url": comp.gsc_site_url,
            "bing_site_url": comp.bing_site_url,
            "google_window": comp.google_window,
            "bing_window": comp.bing_window,
            "totals": {
                "google": [comp.google_clicks, comp.google_impressions],
                "bing": [comp.bing_clicks, comp.bing_impressions],
            },
            "bing_strong_google_weak": compact_table(comp.bing_strong_google_weak, cols),
            "google_strong_bing_weak": compact_table(comp.google_strong_bing_weak, cols),
            "shared": compact_table(comp.shared_queries, cols),
        }

    @mcp.tool()
    def discover_urls(site_url: str, limit: int = 100) -> list[str]:
        """Discover canonical page URLs from robots.txt and XML sitemaps for any website."""
        return get_source("web").list_urls(site_url, limit=limit)

    @mcp.tool()
    def geo_check(url: str) -> dict[str, Any]:
        """Audit 2026 AI Search / GEO readiness (AI bot robots.txt rules, llms.txt, entity schema)."""
        rep = run_geo_check(url)
        return {
            "url": rep.url,
            "robots_txt": rep.robots_txt_found,
            "llms_txt": rep.llms_txt_found,
            "llms_bytes": rep.llms_txt_bytes,
            "entity_same_as": rep.has_organization_same_as,
            "faq_schema": rep.has_faq_or_qa_schema,
            "snippet_restricted": rep.snippet_restricted,
            "words": rep.word_count,
            "h2s": rep.h2_count,
            "bots": [[b.bot, b.status, b.matched_rule] for b in rep.bot_access],
            "findings": [[f.severity, f.code, f.message] for f in rep.findings],
        }

    @mcp.tool()
    def anomaly_digest(
        site: str | None = None, days: int = 14, cliff_drop_pct: float = 35.0
    ) -> dict[str, Any]:
        """Scan one or all sites in seo.db for traffic cliffs, rank drops, AIO CTR drops, and stale syncs."""
        db = _db()
        rep = build_anomaly_digest(db, site=site, days=days, cliff_drop_pct=cliff_drop_pct)
        return {
            "window_days": rep.window_days,
            "sites_scanned": rep.sites_scanned,
            "columns": ["severity", "site_url", "code", "message"],
            "alerts": [[a.severity, a.site_url, a.code, a.message] for a in rep.alerts],
        }

    @mcp.tool()
    def pagespeed_check(url: str, strategy: str = "mobile") -> dict[str, Any]:
        """Measure live Lighthouse + 2026 Real-User CrUX Core Web Vitals (INP, LCP, CLS)."""
        settings = Settings.load(db_path=db_path)
        strat = "desktop" if strategy == "desktop" else "mobile"
        return fetch_pagespeed(url, strategy=strat, api_key=settings.pagespeed_api_key).model_dump(
            exclude_none=True
        )

    @mcp.tool()
    def tracked_keywords_rank(site: str, days: int = 28) -> dict[str, Any]:
        """Check current vs previous rank, clicks, and impressions for all tracked keywords."""
        db = _db()
        prop, window, statuses = get_tracked_keyword_ranks(db, site, days=days)
        return {
            "site_url": prop,
            "window": window,
            **compact_table(
                statuses,
                [
                    "keyword",
                    "curr_impressions",
                    "curr_clicks",
                    "prev_position",
                    "curr_position",
                    "position_change",
                    "top_page",
                ],
            ),
        }

    @mcp.tool()
    def rising_and_yoy(
        site: str, days: int = 28, min_impressions: int = 30, limit: int = 20
    ) -> dict[str, Any]:
        """Surface breakout rising queries and Year-over-Year (YoY) traffic comparison."""
        db = _db()
        prop = db.resolve_site_url(site)
        window, items = get_rising_queries(
            db, prop, days=days, min_impressions=min_impressions, limit=limit
        )
        yoy = get_yoy_comparison(db, prop, days=days)
        return {
            "site_url": prop,
            "window": window,
            "yoy": yoy.model_dump(exclude_none=True),
            **compact_table(
                items,
                ["query", "prev_impressions", "curr_impressions", "impression_gain", "growth_pct", "curr_position", "is_new"],
            ),
        }

    @mcp.tool()
    def internal_link_suggestions(
        site: str, site_url: str, days: int = 28, crawl_limit: int = 25, limit: int = 20
    ) -> dict[str, Any]:
        """Zero-ML internal linking opportunities grounded in real GSC striking-distance demand."""
        db = _db()
        prop = db.resolve_site_url(site)
        ws = WebSource()
        docs = ws.fetch_pages(ws.list_urls(site_url, limit=crawl_limit), concurrency=8)
        items = suggest_internal_links(db, prop, docs, days=days, limit=limit)
        return {
            "site_url": prop,
            "crawled": len(docs),
            **compact_table(
                items, ["source_url", "target_url", "anchor_query", "target_impressions", "target_position"]
            ),
        }

    @mcp.tool()
    def ai_search_performance(
        site: str, mode: str = "generative-ai", dimension: str = "page", days: int = 28, limit: int = 20
    ) -> dict[str, Any]:
        """Query 2026 GSC Generative AI (scope=generativeAi) or Multimodal (type=webMultimodal) traffic."""
        settings = Settings.load(db_path=db_path)
        db = _db()
        prop = db.resolve_site_url(site)
        provider = GSCProvider(
            settings.secrets_path,
            settings.token_path,
            service_account_path=settings.service_account_path,
        )
        return provider.fetch_ai_search_report(
            prop, mode=mode, dimension=dimension, days=days, limit=limit, interactive=False
        )

    return mcp
