"""Built-in Model Context Protocol (MCP) server for AI coding agents (`seootter mcp`)."""

from __future__ import annotations

from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from .adapters import get_source
from .adapters.web import WebSource
from .analysis.audit import audit_page, audit_site_documents
from .analysis.gaps import find_content_gaps
from .analysis.search import (
    compare_google_vs_bing,
    get_aio_drops,
    get_cannibalization,
    get_quick_wins,
    get_stored_totals,
    get_top_pages,
    get_top_queries,
    resolve_analysis_window,
)
from .config import Settings
from .db import Database
from .providers.gsc import previous_window


def create_mcp_server(db_path: str | None = None) -> _MCPServer:
    mcp = _MCPServer(
        name="seootter",
        instructions=(
            "Local-first SEO intelligence for any website or e-commerce store. "
            "Use these read-only tools to inspect real GSC history, spot 2026 AI Overview CTR drops, "
            "find missing user queries without keyword stuffing, and audit live HTML & Product JSON-LD."
        ),
    )

    def _db() -> Database:
        settings = Settings.load(db_path=db_path)
        db = Database(settings.db_path)
        db.ensure_schema()
        return db

    @mcp.tool()
    def list_websites() -> list[dict[str, Any]]:
        """List registered websites along with their stored GSC date range and row counts."""
        db = _db()
        out = []
        for site in db.list_websites():
            prop = db.resolve_site_url(str(site.id))
            min_d, max_d, rows = db.get_data_date_bounds(prop)
            out.append(
                {
                    **site.model_dump(),
                    "gsc_property": prop,
                    "min_date": min_d,
                    "max_date": max_d,
                    "stored_rows": rows,
                }
            )
        return out

    @mcp.tool()
    def get_visibility(site: str, days: int = 28, limit: int = 10) -> dict[str, Any]:
        """Compare current vs previous window totals, top queries, and top pages for a site."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        prev_start, prev_end = previous_window(start, end)
        return {
            "site_url": prop,
            "start_date": start,
            "end_date": end,
            "prev_start_date": prev_start,
            "prev_end_date": prev_end,
            "current": get_stored_totals(db, prop, start, end).model_dump(),
            "previous": get_stored_totals(db, prop, prev_start, prev_end).model_dump(),
            "top_queries": [q.model_dump() for q in get_top_queries(db, prop, start, end, limit=limit)],
            "top_pages": [p.model_dump() for p in get_top_pages(db, prop, start, end, limit=limit)],
        }

    @mcp.tool()
    def quick_wins(
        site: str,
        days: int = 28,
        min_impressions: int = 100,
        min_position: float = 5.0,
        max_position: float = 25.0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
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
            limit=limit,
        )
        return [w.model_dump() for w in wins]

    @mcp.tool()
    def aio_ctr_drops(
        site: str,
        days: int = 28,
        by: str = "query",
        min_impressions: int = 200,
        min_ctr_drop_pct: float = 20.0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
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
        return [d.model_dump() for d in drops]

    @mcp.tool()
    def cannibalization(
        site: str, days: int = 28, min_impressions: int = 100, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Find queries where 2+ pages compete for search impressions."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        return [
            c.model_dump()
            for c in get_cannibalization(db, prop, start, end, min_impressions=min_impressions, limit=limit)
        ]

    @mcp.tool()
    def page_content_gaps(
        site: str, page_url: str, days: int = 28, min_impressions: int = 20, limit: int = 20
    ) -> dict[str, Any]:
        """Fetch a live page and find real GSC queries (EN & Arabic) missing from its visible copy."""
        db = _db()
        prop = db.resolve_site_url(site)
        start, end = resolve_analysis_window(db, prop, days=days)
        queries = get_top_queries(db, prop, start, end, page_url=page_url, sort_by="impressions", limit=150)
        doc = get_source("web").fetch_page(page_url)
        gaps = find_content_gaps(doc, queries, min_impressions=min_impressions, limit=limit)
        return {
            "page_url": page_url,
            "window": [start, end],
            "title": doc.title,
            "word_count": doc.word_count,
            "gap_count": len(gaps),
            "gaps": [g.model_dump() for g in gaps],
        }

    @mcp.tool()
    def audit_url(url: str) -> dict[str, Any]:
        """Run a zero-config technical SEO and 2026 e-commerce JSON-LD audit on any live URL."""
        doc = get_source("web").fetch_page(url)
        return audit_page(doc).model_dump()

    @mcp.tool()
    def discover_urls(site_url: str, limit: int = 100) -> list[str]:
        """Discover canonical page URLs from robots.txt and XML sitemaps for any website."""
        return get_source("web").list_urls(site_url, limit=limit)

    @mcp.tool()
    def bing_overview(
        site: str, start_date: str | None = None, end_date: str | None = None, limit: int = 20
    ) -> dict[str, Any]:
        """Read-only overview of locally synced Bing Webmaster weekly query & page stats."""
        db = _db()
        bing_url = db.resolve_bing_site_url(site)
        return db.get_bing_overview(
            bing_url, start_date=start_date, end_date=end_date, limit=limit
        ).model_dump()

    @mcp.tool()
    def audit_site(site_url: str, limit: int = 30, concurrency: int = 8) -> dict[str, Any]:
        """Concurrently crawl sitemap URLs to spot 4xx/5xx errors, noindex leaks, and duplicate titles."""
        ws = WebSource()
        urls = ws.list_urls(site_url, limit=limit)
        docs = ws.fetch_pages(urls, concurrency=concurrency)
        summary = audit_site_documents(site_url, docs)
        # Keep MCP payload compact by omitting full per-page issue arrays when summary suffices
        data = summary.model_dump()
        data["pages"] = [
            {"url": p.url, "status_code": p.status_code, "issue_codes": [i.code for i in p.issues]}
            for p in summary.pages
            if p.issues or p.status_code >= 400
        ]
        return data

    @mcp.tool()
    def index_report(site: str, limit: int = 20) -> dict[str, Any]:
        """Summarize stored Google Search Console URL indexing verdicts and non-indexed pages."""
        db = _db()
        prop = db.resolve_site_url(site)
        return db.get_index_report(prop, sample_limit=limit).model_dump()

    @mcp.tool()
    def compare_engines(site: str, days: int = 90, limit: int = 15) -> dict[str, Any]:
        """Compare Google Search Console vs Bing Webmaster (ChatGPT Search) queries side by side."""
        db = _db()
        gsc_prop = db.resolve_site_url(site)
        bing_url = db.resolve_bing_site_url(site)
        return compare_google_vs_bing(db, gsc_prop, bing_url, days=days, limit=limit).model_dump()

    return mcp
