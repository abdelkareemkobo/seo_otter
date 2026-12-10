"""Single, clean Typer CLI for seootter v2 (`seootter <command> --json` + `seootter mcp`)."""

from __future__ import annotations

import json
import shutil
import time
from typing import Annotated, Any, Literal

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .adapters import discover_adapters, get_source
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
    query_search,
    resolve_analysis_window,
)
from .config import Settings
from .db import Database
from .formatters import dumps_compact_json, format_tsv
from .models import DoctorReport, VisibilityReport
from .providers.bing import BingWebmasterProvider, IndexNowClient, generate_indexnow_key
from .providers.gsc import GSCProvider, date_window, previous_window
from .providers.pagespeed import fetch_pagespeed

app = typer.Typer(
    name="seootter",
    help="Lean, local-first SEO intelligence CLI and MCP server for any website or store.",
    no_args_is_help=True,
)
bing_app = typer.Typer(help="Bing Webmaster Tools sync and weekly query/page analytics.", no_args_is_help=True)
indexnow_app = typer.Typer(help="IndexNow instant URL submission (CLI-only, with dry-run & key verification).", no_args_is_help=True)
track_app = typer.Typer(help="Track target money keywords and monitor rank changes over time.", no_args_is_help=True)
ignore_app = typer.Typer(help="Ignore irrelevant queries so they stay out of wins, rising, and gap reports.", no_args_is_help=True)
app.add_typer(bing_app, name="bing")
app.add_typer(indexnow_app, name="indexnow")
app.add_typer(track_app, name="track")
app.add_typer(ignore_app, name="ignore")
console = Console()


def _emit_json(payload: Any) -> None:
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump()
    elif isinstance(payload, list):
        payload = [x.model_dump() if hasattr(x, "model_dump") else x for x in payload]
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))


def _load_db(db_path: str | None = None) -> Database:
    settings = Settings.load(db_path=db_path)
    db = Database(settings.db_path)
    db.ensure_schema()
    return db


@app.command()
def version() -> None:
    """Print seootter version."""
    typer.echo(f"seootter {__version__}")


@app.command()
def sites(
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON output")] = False,
    db: Annotated[str | None, typer.Option("--db", help="Override SQLite DB path")] = None,
) -> None:
    """List registered websites and their local GSC history coverage."""
    database = _load_db(db)
    rows = []
    for w in database.list_websites():
        prop = database.resolve_site_url(str(w.id))
        min_d, max_d, count = database.get_data_date_bounds(prop)
        rows.append(
            {
                "id": w.id,
                "name": w.name,
                "url": w.url,
                "lang": w.lang,
                "gsc_property": prop,
                "min_date": min_d,
                "max_date": max_d,
                "rows": count,
            }
        )

    if as_json:
        _emit_json(rows)
        return

    table = Table(title="Registered Websites")
    table.add_column("ID", justify="right", style="cyan")
    table.add_column("Name", style="bold")
    table.add_column("URL")
    table.add_column("Lang", justify="center")
    table.add_column("History")
    table.add_column("Rows", justify="right")
    for r in rows:
        span = f"{r['min_date']} → {r['max_date']}" if r["min_date"] else "—"
        table.add_row(str(r["id"]), r["name"], r["url"], r["lang"], span, f"{r['rows']:,}")
    console.print(table)


@app.command("add-site")
def add_site(
    url: Annotated[str, typer.Argument(help="Website URL, e.g. https://example.com")],
    name: Annotated[str, typer.Argument(help="Short site name")],
    lang: Annotated[str, typer.Option("--lang", help="Primary language code (en, ar, ...)")] = "en",
    site_type: Annotated[str, typer.Option("--type", help="Site type (web, shopify, wuilt, astro, ...)")] = "web",
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Register or update a website in the local database."""
    database = _load_db(db)
    site = database.add_website(url=url, name=name, lang=lang, site_type=site_type)
    if as_json:
        _emit_json(site)
        return
    console.print(f"Saved website [bold]{site.name}[/bold] (id={site.id}, url={site.url})")


@app.command()
def sync(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days", help="Finalized days back to sync")] = 30,
    start_date: Annotated[str | None, typer.Option("--start-date")] = None,
    end_date: Annotated[str | None, typer.Option("--end-date")] = None,
    force: Annotated[bool, typer.Option("--force", help="Refetch days even if already marked synced")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
    token: Annotated[str | None, typer.Option("--token", help="Path to OAuth token.json")] = None,
    service_account: Annotated[str | None, typer.Option("--service-account", help="Google Service Account JSON for headless CI")] = None,
) -> None:
    """Incrementally sync missing finalized GSC days into local SQLite."""
    settings = Settings.load(db_path=db, token_path=token, service_account_path=service_account)
    database = Database(settings.db_path)
    database.ensure_schema()
    prop = database.resolve_site_url(site)

    provider = GSCProvider(
        settings.secrets_path,
        settings.token_path,
        service_account_path=settings.service_account_path,
    )
    result = provider.sync_missing_days(
        database, prop, days=days, start_date=start_date, end_date=end_date, force=force
    )

    if as_json:
        _emit_json(result)
    else:
        console.print(
            f"[bold]{result.site_url}[/bold] ({result.start_date} → {result.end_date}): "
            f"synced [green]{len(result.synced_days)}[/green] days "
            f"({result.total_records:,} rows), skipped {result.skipped_days}, "
            f"failed [red]{len(result.failed_days)}[/red]."
        )
        for fail in result.failed_days:
            console.print(f"  [red]FAIL[/red] {fail['date']}: {fail['error']}")

    if result.failed_days:
        raise typer.Exit(code=1)


@app.command()
def visibility(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 28,
    start_date: Annotated[str | None, typer.Option("--start-date")] = None,
    end_date: Annotated[str | None, typer.Option("--end-date")] = None,
    live: Annotated[bool, typer.Option("--live", help="Fetch ungrouped totals live from GSC API")] = False,
    limit: Annotated[int, typer.Option("--limit")] = 10,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Compare current vs previous window clicks, impressions, CTR, and position."""
    settings = Settings.load(db_path=db)
    database = Database(settings.db_path)
    database.ensure_schema()
    prop = database.resolve_site_url(site)

    if live:
        s_date, e_date = date_window(days=days, start_date=start_date, end_date=end_date)
        p_start, p_end = previous_window(s_date, e_date)
        provider = GSCProvider(
            settings.secrets_path,
            settings.token_path,
            service_account_path=settings.service_account_path,
        )
        curr = provider.fetch_totals(prop, s_date, e_date)
        prev = provider.fetch_totals(prop, p_start, p_end)
    else:
        s_date, e_date = resolve_analysis_window(
            database, prop, days=days, start_date=start_date, end_date=end_date
        )
        p_start, p_end = previous_window(s_date, e_date)
        curr = get_stored_totals(database, prop, s_date, e_date)
        prev = get_stored_totals(database, prop, p_start, p_end)

    report = VisibilityReport(
        site_url=prop,
        start_date=s_date,
        end_date=e_date,
        prev_start_date=p_start,
        prev_end_date=p_end,
        current=curr,
        previous=prev,
        top_queries=get_top_queries(database, prop, s_date, e_date, limit=limit),
        top_pages=get_top_pages(database, prop, s_date, e_date, limit=limit),
    )

    if as_json:
        _emit_json(report)
        return

    table = Table(title=f"Visibility: {prop} ({s_date} → {e_date} vs {p_start} → {p_end})")
    table.add_column("Metric", style="bold")
    table.add_column("Previous", justify="right")
    table.add_column("Current", justify="right")
    table.add_column("Sources (Prev / Curr)", style="dim")
    src_note = curr.source if prev.source == curr.source else f"{prev.source} / {curr.source}"
    table.add_row("Clicks", f"{prev.clicks:,}", f"{curr.clicks:,}", src_note)
    table.add_row("Impressions", f"{prev.impressions:,}", f"{curr.impressions:,}", src_note)
    table.add_row("CTR", f"{prev.ctr * 100:.2f}%", f"{curr.ctr * 100:.2f}%", src_note)
    table.add_row("Avg Position", f"{prev.position:.2f}", f"{curr.position:.2f}", src_note)
    console.print(table)
    if not live:
        curr_days = len(database.get_synced_days(prop, s_date, e_date))
        prev_days = len(database.get_synced_days(prop, p_start, p_end))
        if prev_days < curr_days and prev_days < days:
            console.print(
                f"[yellow]Note:[/yellow] Previous window has {prev_days}/{days} synced days in ledger "
                f"(sync `--days {days * 2}` for an apples-to-apples comparison)."
            )


@app.command()
def wins(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 28,
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 100,
    min_pos: Annotated[float, typer.Option("--min-pos")] = 5.0,
    max_pos: Annotated[float, typer.Option("--max-pos")] = 25.0,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Find high-impression striking-distance queries (positions 5–25)."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    s_date, e_date = resolve_analysis_window(database, prop, days=days)
    items = get_quick_wins(
        database,
        prop,
        s_date,
        e_date,
        min_impressions=min_impressions,
        min_position=min_pos,
        max_position=max_pos,
        limit=limit,
    )
    if as_json:
        _emit_json({"site_url": prop, "window": [s_date, e_date], "wins": [i.model_dump() for i in items]})
        return

    table = Table(title=f"Quick Wins: {prop} ({s_date} → {e_date})")
    table.add_column("Query", style="bold")
    table.add_column("Impr", justify="right")
    table.add_column("Clicks", justify="right")
    table.add_column("Pos", justify="right")
    table.add_column("CTR", justify="right")
    table.add_column("Top Page", overflow="fold")
    for item in items:
        table.add_row(
            item.query,
            f"{item.impressions:,}",
            f"{item.clicks:,}",
            f"{item.position:.1f}",
            f"{item.ctr * 100:.1f}%",
            item.page or "",
        )
    console.print(table)


@app.command("aio-drops")
def aio_drops(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 28,
    by: Annotated[str, typer.Option("--by", help="Group by 'query' or 'page'")] = "query",
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 200,
    min_ctr_drop: Annotated[float, typer.Option("--min-ctr-drop", help="Minimum relative CTR drop %")] = 20.0,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Detect 2026 AI Overview / zero-click CTR erosion (impressions & rank steady, CTR falling)."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    s_date, e_date = resolve_analysis_window(database, prop, days=days)
    drops = get_aio_drops(
        database,
        prop,
        s_date,
        e_date,
        by=by,
        min_impressions=min_impressions,
        min_ctr_drop_pct=min_ctr_drop,
        limit=limit,
    )
    if as_json:
        _emit_json({"site_url": prop, "window": [s_date, e_date], "drops": [d.model_dump() for d in drops]})
        return

    table = Table(title=f"AI Overview / CTR Drops ({by}): {prop} ({s_date} → {e_date})")
    table.add_column(by.title(), style="bold", overflow="fold")
    table.add_column("Impr (Prev→Curr)", justify="right")
    table.add_column("CTR (Prev→Curr)", justify="right")
    table.add_column("CTR Drop", justify="right", style="red")
    table.add_column("Pos (Prev→Curr)", justify="right")
    for d in drops:
        table.add_row(
            d.target,
            f"{d.prev_impressions:,} → {d.curr_impressions:,}",
            f"{d.prev_ctr * 100:.1f}% → {d.curr_ctr * 100:.1f}%",
            f"-{d.ctr_drop_pct:.1f}%",
            f"{d.prev_position:.1f} → {d.curr_position:.1f}",
        )
    console.print(table)


@app.command()
def cannibalization(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 28,
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 100,
    limit: Annotated[int, typer.Option("--limit")] = 15,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Find queries where multiple pages on your site compete for the same impressions."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    s_date, e_date = resolve_analysis_window(database, prop, days=days)
    items = get_cannibalization(database, prop, s_date, e_date, min_impressions=min_impressions, limit=limit)
    if as_json:
        _emit_json({"site_url": prop, "window": [s_date, e_date], "items": [i.model_dump() for i in items]})
        return

    table = Table(title=f"Keyword Cannibalization: {prop} ({s_date} → {e_date})")
    table.add_column("Query", style="bold")
    table.add_column("Impr", justify="right")
    table.add_column("Pages", justify="right")
    table.add_column("Competing URLs", overflow="fold")
    for item in items:
        urls = "\n".join(f"{p.page} (pos {p.position:.1f}, {p.impressions} imp)" for p in item.pages[:3])
        table.add_row(item.query, f"{item.total_impressions:,}", str(item.page_count), urls)
    console.print(table)


@app.command()
def gaps(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    page_url: Annotated[str, typer.Argument(help="Live URL to inspect for missing GSC queries")],
    days: Annotated[int, typer.Option("--days")] = 28,
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 20,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    adapter: Annotated[str, typer.Option("--adapter", help="SiteSource adapter name")] = "web",
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Compare any live page against its real GSC queries to surface unanswered topics & questions."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    s_date, e_date = resolve_analysis_window(database, prop, days=days)
    queries = get_top_queries(database, prop, s_date, e_date, page_url=page_url, sort_by="impressions", limit=150)
    doc = get_source(adapter).fetch_page(page_url)
    found = find_content_gaps(doc, queries, min_impressions=min_impressions, limit=limit)

    if as_json:
        _emit_json(
            {
                "site_url": prop,
                "page_url": page_url,
                "window": [s_date, e_date],
                "title": doc.title,
                "word_count": doc.word_count,
                "gaps": [g.model_dump() for g in found],
            }
        )
        return

    table = Table(title=f"Content Gaps: {page_url} ({s_date} → {e_date})")
    table.add_column("Query", style="bold")
    table.add_column("Impr", justify="right")
    table.add_column("Pos", justify="right")
    table.add_column("Question?", justify="center")
    table.add_column("Missing Terms")
    for g in found:
        table.add_row(
            g.query,
            f"{g.impressions:,}",
            f"{g.position:.1f}",
            "yes" if g.is_question else "",
            ", ".join(g.missing_terms),
        )
    console.print(table)


@app.command()
def audit(
    url: Annotated[str, typer.Argument(help="Any live URL to audit (blog, docs, or e-commerce product)")],
    adapter: Annotated[str, typer.Option("--adapter")] = "web",
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Zero-config live HTML + 2026 e-commerce Product/Offer JSON-LD audit on any website."""
    doc = get_source(adapter).fetch_page(url)
    result = audit_page(doc)

    if as_json:
        _emit_json(result)
        return

    console.print(f"[bold]{result.url}[/bold] (HTTP {result.status_code}, {result.word_count} words)")
    console.print(f"Title ({result.title_length} chars): {result.title or '(missing)'}")
    console.print(f"Canonical: {result.canonical or '(missing)'} | Schemas: {', '.join(result.schema_types) or 'none'}")
    if not result.issues:
        console.print("[green]No technical or schema issues found.[/green]")
        return

    table = Table(title="Audit Findings")
    table.add_column("Severity", style="bold")
    table.add_column("Code")
    table.add_column("Message")
    colors = {"error": "red", "warning": "yellow", "info": "cyan"}
    for issue in result.issues:
        c = colors[issue.severity]
        table.add_row(f"[{c}]{issue.severity}[/{c}]", issue.code, issue.message)
    console.print(table)


@app.command()
def urls(
    site_url: Annotated[str, typer.Argument(help="Website root URL or sitemap.xml URL")],
    limit: Annotated[int, typer.Option("--limit")] = 50,
    adapter: Annotated[str, typer.Option("--adapter")] = "web",
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Discover canonical URLs on any website via robots.txt & XML sitemaps."""
    found = get_source(adapter).list_urls(site_url, limit=limit)
    if as_json:
        _emit_json({"site_url": site_url, "count": len(found), "urls": found})
        return
    for u in found:
        typer.echo(u)


@app.command()
def adapters(
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List installed SiteSource / SiteWriter plugin adapters."""
    found = {name: f"{cls.__module__}.{cls.__qualname__}" for name, cls in discover_adapters().items()}
    if as_json:
        _emit_json(found)
        return
    for name, target in sorted(found.items()):
        console.print(f"[bold]{name}[/bold] -> {target}")


@app.command()
def doctor(
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Verify local DB, Google/Bing/IndexNow setup, installed plugins, and print MCP configs."""
    settings = Settings.load(db_path=db)
    db_exists = settings.db_path.exists()
    counts = {"websites": 0, "gsc_rows": 0, "bing_query_rows": 0}
    if db_exists:
        database = Database(settings.db_path)
        database.ensure_schema()
        counts = database.get_table_counts()

    bin_path = shutil.which("seootter") or "seootter"
    mcp_configs = {
        "claude_cursor_antigravity": {
            "mcpServers": {"seootter": {"command": bin_path, "args": ["mcp"]}}
        },
        "opencode": {
            "mcp": {"seootter": {"type": "local", "command": [bin_path, "mcp"], "enabled": True}}
        },
    }
    report = DoctorReport(
        version=__version__,
        db_path=str(settings.db_path),
        db_exists=db_exists,
        websites_count=counts["websites"],
        gsc_rows=counts["gsc_rows"],
        bing_query_rows=counts["bing_query_rows"],
        google_secrets_exists=settings.secrets_path.exists(),
        google_token_exists=settings.token_path.exists(),
        google_service_account_exists=bool(
            settings.service_account_path and settings.service_account_path.exists()
        ),
        bing_api_key_set=bool(settings.bing_api_key),
        indexnow_key_set=bool(settings.indexnow_key),
        adapters={k: f"{v.__module__}.{v.__qualname__}" for k, v in discover_adapters().items()},
        mcp_configs=mcp_configs,
    )

    if as_json:
        _emit_json(report)
        return

    table = Table(title=f"seootter doctor (v{report.version})")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Detail")
    ok = "[green]OK[/green]"
    miss = "[yellow]MISSING[/yellow]"
    table.add_row("Database", ok if report.db_exists else miss, f"{report.db_path} ({report.websites_count} sites, {report.gsc_rows:,} GSC rows, {report.bing_query_rows:,} Bing rows)")
    table.add_row("Google OAuth Secrets", ok if report.google_secrets_exists else miss, str(settings.secrets_path))
    table.add_row("Google OAuth Token", ok if report.google_token_exists else miss, str(settings.token_path))
    table.add_row(
        "Google Service Account",
        ok if report.google_service_account_exists else "[dim]OPTIONAL[/dim]",
        str(settings.service_account_path or "SEEOOTTER_SERVICE_ACCOUNT (for headless CI)"),
    )
    table.add_row("Bing Webmaster Key", ok if report.bing_api_key_set else miss, "BING_WEBMASTER_API_KEY")
    table.add_row("IndexNow Key", ok if report.indexnow_key_set else miss, "INDEXNOW_API_KEY")
    table.add_row("Adapters", ok, ", ".join(sorted(report.adapters)) or "web")
    console.print(table)
    console.print("\n[bold]MCP Config (Claude Code / Antigravity / Cursor):[/bold]")
    typer.echo(json.dumps(mcp_configs["claude_cursor_antigravity"], indent=2))


@app.command("audit-site")
def audit_site_cmd(
    site_url: Annotated[str, typer.Argument(help="Website root URL or sitemap.xml URL")],
    limit: Annotated[int, typer.Option("--limit", help="Max sitemap URLs to crawl")] = 30,
    concurrency: Annotated[int, typer.Option("--concurrency", help="Concurrent HTTP requests")] = 8,
    check_links: Annotated[bool, typer.Option("--check-links", help="HEAD-check outbound links to catch 404/5xx targets")] = False,
    max_links: Annotated[int, typer.Option("--max-links", help="Max unique links to probe when --check-links is set")] = 150,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Concurrently audit a site's sitemap for 4xx/5xx, noindex leaks, orphans, duplicates & broken links."""
    ws = WebSource()
    found_urls = ws.list_urls(site_url, limit=limit)
    docs = ws.fetch_pages(found_urls, concurrency=concurrency)
    link_statuses: dict[str, int] | None = None
    if check_links:
        candidates: list[str] = []
        for d in docs:
            candidates.extend(d.internal_link_targets)
            candidates.extend(d.external_link_targets)
        unique_candidates = list(dict.fromkeys(candidates))[:max_links]
        link_statuses = ws.check_urls_status(unique_candidates, concurrency=max(concurrency, 12))
    summary = audit_site_documents(site_url, docs, link_statuses=link_statuses)

    if as_json:
        _emit_json(summary)
        return

    console.print(
        f"[bold]{summary.site_url}[/bold] — audited {summary.pages_audited} pages | "
        f"HTTP errors: [red]{len(summary.http_errors)}[/red] | "
        f"noindex in sitemap: [yellow]{len(summary.noindex_in_sitemap)}[/yellow] | "
        f"orphans: [yellow]{len(summary.orphan_pages)}[/yellow] | "
        f"broken links: [red]{len(summary.broken_links)}[/red] | "
        f"dup titles: {len(summary.duplicate_titles)}"
    )
    if summary.issue_counts:
        table = Table(title="Site-Wide Issue Counts")
        table.add_column("Issue Code", style="bold")
        table.add_column("Pages", justify="right")
        for code, cnt in summary.issue_counts.items():
            table.add_row(code, str(cnt))
        console.print(table)
    if summary.orphan_pages:
        console.print("[yellow]Orphan pages (0 inbound links from crawled pages):[/yellow]")
        for u in summary.orphan_pages[:10]:
            console.print(f"  - {u}")
    if summary.broken_links:
        b_table = Table(title="Broken Links Found")
        b_table.add_column("Status", style="red")
        b_table.add_column("Source", overflow="fold")
        b_table.add_column("Broken Target", overflow="fold")
        for bl in summary.broken_links[:15]:
            b_table.add_row(str(bl.status_code), bl.source_url, bl.target_url)
        console.print(b_table)
    if summary.noindex_in_sitemap:
        console.print("[yellow]Noindex URLs found in sitemap.xml:[/yellow]")
        for u in summary.noindex_in_sitemap[:10]:
            console.print(f"  - {u}")
    if summary.duplicate_titles:
        console.print("[yellow]Duplicate <title> tags:[/yellow]")
        for grp in summary.duplicate_titles[:5]:
            console.print(f"  - {grp.value!r} ({len(grp.urls)} pages)")


@app.command()
def brief(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    page_url: Annotated[str, typer.Argument(help="Exact live URL to build a 1-call optimization dossier for")],
    days: Annotated[int, typer.Option("--days")] = 28,
    adapter: Annotated[str, typer.Option("--adapter")] = "web",
    fmt: Annotated[str, typer.Option("--format", "-f", help="table|compact|json")] = "table",
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """1-call page dossier combining HTML/schema audit, Google+Bing metrics, content gaps & priorities."""
    database = _load_db(db)
    dossier = build_page_brief(database, site, page_url, days=days, adapter=adapter)

    if fmt == "compact":
        typer.echo(dumps_compact_json(dossier))
        return
    if fmt == "json":
        _emit_json(dossier)
        return

    console.print(
        f"[bold]{dossier.page_url}[/bold] ({dossier.window[0]} → {dossier.window[1]})\n"
        f"Google: {dossier.google_clicks:,} cl / {dossier.google_impressions:,} imp "
        f"(CTR {dossier.google_ctr * 100:.2f}%, pos {dossier.google_position:.1f}) | "
        f"Bing: {dossier.bing_clicks:,} cl / {dossier.bing_impressions:,} imp\n"
        f"HTML: HTTP {dossier.audit.status_code}, {dossier.audit.word_count} words, "
        f"title {dossier.audit.title_length} chars, schemas: {', '.join(dossier.audit.schema_types) or 'none'}"
    )
    if dossier.priorities:
        console.print("\n[bold]Top Priorities:[/bold]")
        for idx, item in enumerate(dossier.priorities, 1):
            console.print(f"  {idx}. {item}")
    if dossier.top_queries:
        q_table = Table(title="Top Queries for This Page")
        q_table.add_column("Query", style="bold")
        q_table.add_column("Impr", justify="right")
        q_table.add_column("Clicks", justify="right")
        q_table.add_column("Pos", justify="right")
        for q in dossier.top_queries[:8]:
            q_table.add_row(q.query, f"{q.impressions:,}", f"{q.clicks:,}", f"{q.position:.1f}")
        console.print(q_table)


@app.command()
def init(
    site_url: Annotated[str | None, typer.Option("--url", help="First website URL to register")] = None,
    site_name: Annotated[str | None, typer.Option("--name", help="Short website name")] = None,
    lang: Annotated[str, typer.Option("--lang")] = "en",
    service_account: Annotated[str | None, typer.Option("--service-account", help="Path to Google Service Account JSON")] = None,
    bing_api_key: Annotated[str | None, typer.Option("--bing-key", help="Bing Webmaster Tools API key")] = None,
    non_interactive: Annotated[bool, typer.Option("--non-interactive", help="Skip prompts and use flags/defaults")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Quick 60-second setup wizard: writes ~/.config/seootter/.env, creates DB, and registers a site."""
    from .config import CONFIG_DIR, DATA_DIR

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    env_file = CONFIG_DIR / ".env"

    if not non_interactive:
        if not site_url:
            site_url = typer.prompt("First website URL (leave blank to skip)", default="")
        if site_url and not site_name:
            default_name = site_url.removeprefix("https://").removeprefix("http://").split("/")[0]
            site_name = typer.prompt("Short site name", default=default_name)
        if not service_account:
            service_account = typer.prompt(
                "Google Service Account JSON path (optional, for headless CI)", default=""
            )
        if not bing_api_key:
            bing_api_key = typer.prompt("Bing Webmaster API key (optional)", default="")

    existing: dict[str, str] = {}
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                existing[k.strip()] = v.strip()

    db_target = db or existing.get("SEOOTTER_DB_URL") or existing.get("SEEOOTTER_DB_URL") or f"sqlite:///{DATA_DIR / 'seo.db'}"
    existing["SEOOTTER_DB_URL"] = db_target
    if service_account:
        existing["SEOOTTER_SERVICE_ACCOUNT"] = service_account
    if bing_api_key:
        existing["BING_WEBMASTER_API_KEY"] = bing_api_key

    env_file.write_text("\n".join(f"{k}={v}" for k, v in existing.items()) + "\n")
    env_file.chmod(0o600)

    # Create DB explicitly on fresh install before doctor() verifies it
    settings = Settings.load(db_path=db_target, allow_create_db=True)
    database = Database(settings.db_path)
    database.ensure_schema()
    if site_url:
        name = site_name or site_url.removeprefix("https://").removeprefix("http://").split("/")[0]
        saved = database.add_website(url=site_url, name=name, lang=lang)
        console.print(f"Registered site [bold]{saved.name}[/bold] (id={saved.id}, url={saved.url})")

    console.print(f"Saved config to [bold]{env_file}[/bold] (chmod 600).")
    doctor(as_json=False, db=str(settings.db_path))


@app.command("index-check")
def index_check(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    page_url: Annotated[str, typer.Argument(help="Exact page URL to inspect via GSC URL Inspection API")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
    token: Annotated[str | None, typer.Option("--token")] = None,
) -> None:
    """Inspect a live URL's Google indexing status and store history in SQLite."""
    settings = Settings.load(db_path=db, token_path=token)
    database = Database(settings.db_path)
    database.ensure_schema()
    prop = database.resolve_site_url(site)
    provider = GSCProvider(settings.secrets_path, settings.token_path)
    record = provider.inspect_url(prop, page_url)
    database.store_index_status(record)

    if as_json:
        _emit_json(record)
        return
    color = "green" if record.verdict == "PASS" else "yellow"
    console.print(
        f"[{color}]{record.verdict}[/{color}] {record.page_url} | "
        f"{record.coverage_state or '—'} | last crawl: {record.last_crawl_time or '—'}"
    )


@app.command("index-report")
def index_report(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    limit: Annotated[int, typer.Option("--limit")] = 15,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Summarize stored GSC URL indexing coverage states for a site."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    report = database.get_index_report(prop, sample_limit=limit)

    if as_json:
        _emit_json(report)
        return

    console.print(
        f"[bold]{report.site_url}[/bold] — {report.total_urls} tracked URLs: "
        f"[green]{report.indexed_count} indexed[/green], [yellow]{report.not_indexed_count} not indexed[/yellow]"
    )
    if report.by_coverage_state:
        table = Table(title="Index Coverage Breakdown")
        table.add_column("Coverage State", style="bold")
        table.add_column("URLs", justify="right")
        for state, cnt in report.by_coverage_state.items():
            table.add_row(state, str(cnt))
        console.print(table)


@app.command("compare-engines")
def compare_engines_cmd(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 90,
    limit: Annotated[int, typer.Option("--limit")] = 15,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Compare Google Search Console vs Bing Webmaster (ChatGPT Search) queries side by side."""
    database = _load_db(db)
    gsc_prop = database.resolve_site_url(site)
    bing_url = database.resolve_bing_site_url(site)
    comp = compare_google_vs_bing(database, gsc_prop, bing_url, days=days, limit=limit)

    if as_json:
        _emit_json(comp)
        return

    console.print(
        f"[bold]{comp.gsc_site_url}[/bold] — "
        f"Google ({comp.google_window[0]}→{comp.google_window[1]}): {comp.google_clicks:,} cl / {comp.google_impressions:,} imp | "
        f"Bing ({comp.bing_window[0]}→{comp.bing_window[1]}): {comp.bing_clicks:,} cl / {comp.bing_impressions:,} imp"
    )
    if comp.bing_strong_google_weak:
        table = Table(title="Strong on Bing / Weak or Missing on Google")
        table.add_column("Query", style="bold")
        table.add_column("Bing Impr", justify="right")
        table.add_column("Bing Pos", justify="right")
        table.add_column("Google Impr", justify="right")
        table.add_column("Google Pos", justify="right")
        for r in comp.bing_strong_google_weak[:10]:
            table.add_row(
                r.query,
                f"{r.bing_impressions:,}",
                f"{r.bing_position:.1f}" if r.bing_position is not None else "—",
                f"{r.google_impressions:,}",
                f"{r.google_position:.1f}" if r.google_position is not None else "—",
            )
        console.print(table)


@app.command("query")
def query_cmd(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    group_by: Annotated[str, typer.Option("--group-by", "-g", help="query|page|country|device|date|week|month")] = "query",
    days: Annotated[int, typer.Option("--days")] = 28,
    start_date: Annotated[str | None, typer.Option("--start-date")] = None,
    end_date: Annotated[str | None, typer.Option("--end-date")] = None,
    query_contains: Annotated[str | None, typer.Option("--query-contains", "-q")] = None,
    page_contains: Annotated[str | None, typer.Option("--page-contains", "-p")] = None,
    country: Annotated[str | None, typer.Option("--country", "-c")] = None,
    device: Annotated[str | None, typer.Option("--device", "-d")] = None,
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 0,
    min_clicks: Annotated[int, typer.Option("--min-clicks")] = 0,
    min_pos: Annotated[float | None, typer.Option("--min-pos")] = None,
    max_pos: Annotated[float | None, typer.Option("--max-pos")] = None,
    sort_by: Annotated[str, typer.Option("--sort-by", help="impressions|clicks|ctr|position|key")] = "impressions",
    asc: Annotated[bool, typer.Option("--asc", help="Sort ascending instead of descending")] = False,
    limit: Annotated[int, typer.Option("--limit")] = 25,
    fmt: Annotated[str, typer.Option("--format", "-f", help="table|compact|tsv|json")] = "table",
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Flexible, composable GSC query builder with token-efficient compact/TSV output."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    res = query_search(
        database,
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
        descending=not asc,
        limit=limit,
    )

    if fmt == "compact":
        typer.echo(dumps_compact_json(res))
        return
    if fmt == "json":
        _emit_json(res)
        return
    if fmt == "tsv":
        typer.echo(format_tsv(res["columns"], res["rows"]))  # type: ignore[arg-type]
        return

    table = Table(title=f"Query ({group_by}): {prop} ({res['window'][0]} → {res['window'][1]})")  # type: ignore[index]
    for col in res["columns"]:  # type: ignore[union-attr]
        table.add_column(str(col), justify="right" if col != group_by else "left", overflow="fold")
    for row in res["rows"]:  # type: ignore[union-attr]
        table.add_row(str(row[0]), f"{row[1]:,}", f"{row[2]:,}", f"{row[3] * 100:.2f}%", f"{row[4]:.2f}")
    console.print(table)


@app.command("sql")
def sql_cmd(
    query: Annotated[str, typer.Argument(help="Read-only SELECT/WITH SQL query against seo.db")],
    max_rows: Annotated[int, typer.Option("--max-rows")] = 100,
    fmt: Annotated[str, typer.Option("--format", "-f", help="table|compact|tsv|json")] = "table",
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Run a strictly read-only SQL query against local seo.db (mode=ro + query_only)."""
    database = _load_db(db)
    res = database.run_readonly_sql(query, max_rows=max_rows)
    if fmt == "compact":
        typer.echo(dumps_compact_json(res))
        return
    if fmt == "json":
        _emit_json(res)
        return
    if fmt == "tsv":
        typer.echo(format_tsv(res["columns"], res["rows"]))  # type: ignore[arg-type]
        return

    table = Table(title=f"SQL Result ({res['row_count']} rows{' — truncated' if res['truncated'] else ''})")
    for col in res["columns"]:  # type: ignore[union-attr]
        table.add_column(str(col), overflow="fold")
    for row in res["rows"]:  # type: ignore[union-attr]
        table.add_row(*("" if v is None else str(v) for v in row))
    console.print(table)


@app.command("geo-check")
def geo_check_cmd(
    url: Annotated[str, typer.Argument(help="Live URL to check for 2026 AI Search / GEO readiness")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Audit 2026 AI Search / GEO readiness (robots.txt AI bots, llms.txt, schema & extractability)."""
    report = run_geo_check(url)
    if as_json:
        _emit_json(report)
        return

    console.print(
        f"[bold]{report.url}[/bold] | robots.txt: {'yes' if report.robots_txt_found else 'no'} | "
        f"llms.txt: {'yes (' + str(report.llms_txt_bytes) + ' B)' if report.llms_txt_found else 'no'} | "
        f"words: {report.word_count} | H2s: {report.h2_count}"
    )
    bot_table = Table(title="AI Crawler Access (robots.txt)")
    bot_table.add_column("Bot", style="bold")
    bot_table.add_column("Purpose")
    bot_table.add_column("Status")
    bot_table.add_column("Rule", style="dim")
    status_colors = {"allowed": "green", "partial": "yellow", "blocked": "red"}
    for b in report.bot_access:
        c = status_colors[b.status]
        bot_table.add_row(b.bot, b.purpose, f"[{c}]{b.status}[/{c}]", b.matched_rule or "default")
    console.print(bot_table)

    if report.findings:
        f_table = Table(title="GEO Findings")
        f_table.add_column("Severity", style="bold")
        f_table.add_column("Code")
        f_table.add_column("Message")
        colors = {"error": "red", "warning": "yellow", "info": "cyan"}
        for f in report.findings:
            c = colors[f.severity]
            f_table.add_row(f"[{c}]{f.severity}[/{c}]", f.code, f.message)
        console.print(f_table)


@app.command()
def digest(
    site: Annotated[str | None, typer.Option("--site", "-s", help="Scan one site (omit to scan all registered sites)")] = None,
    days: Annotated[int, typer.Option("--days", help="Comparison window in days")] = 14,
    cliff_drop: Annotated[float, typer.Option("--cliff-drop", help="Minimum % drop to trigger a cliff alert")] = 35.0,
    fmt: Annotated[str, typer.Option("--format", "-f", help="table|compact|json")] = "table",
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Scan one or all sites in seo.db and surface only actionable SEO anomalies."""
    database = _load_db(db)
    report = build_anomaly_digest(database, site=site, days=days, cliff_drop_pct=cliff_drop)

    if fmt == "compact":
        typer.echo(dumps_compact_json(report))
        return
    if fmt == "json":
        _emit_json(report)
        return

    console.print(
        f"[bold]SEO Anomaly Digest[/bold] — scanned {report.sites_scanned} site(s) "
        f"({report.window_days}d window) | {len(report.alerts)} alert(s)"
    )
    if not report.alerts:
        console.print("[green]All clear — no critical drops, rank collapses, or stale syncs detected.[/green]")
        return

    table = Table(title="Actionable Alerts")
    table.add_column("Severity", style="bold")
    table.add_column("Site")
    table.add_column("Code")
    table.add_column("Message", overflow="fold")
    colors = {"critical": "red", "warning": "yellow", "info": "cyan"}
    for alert in report.alerts:
        c = colors[alert.severity]
        table.add_row(f"[{c}]{alert.severity}[/{c}]", alert.site_url, alert.code, alert.message)
    console.print(table)


@app.command()
def pagespeed(
    url: Annotated[str, typer.Argument(help="Live URL to measure with Google PageSpeed Insights")],
    strategy: Annotated[Literal["mobile", "desktop"], typer.Option("--strategy")] = "mobile",
    site: Annotated[str | None, typer.Option("--site", help="Optional site name/ID to save result into seo.db")] = None,
    api_key: Annotated[str | None, typer.Option("--api-key", help="Optional PS_API_KEY")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Measure Core Web Vitals (Lab Lighthouse + 2026 Real-User CrUX INP/LCP/CLS)."""
    settings = Settings.load(db_path=db, pagespeed_api_key=api_key)
    metrics = fetch_pagespeed(url, strategy=strategy, api_key=settings.pagespeed_api_key)

    if site:
        database = _load_db(db)
        w = database.resolve_website(site)
        if w:
            database.store_pagespeed_result(w.id, metrics)

    if as_json:
        _emit_json(metrics)
        return

    console.print(f"[bold]{metrics.url}[/bold] ({metrics.strategy})")
    table = Table(title="PageSpeed & 2026 Core Web Vitals")
    table.add_column("Metric", style="bold")
    table.add_column("Value", justify="right")
    table.add_column("Notes", style="dim")
    table.add_row("Performance", str(metrics.performance_score or "—"), "Lighthouse lab (0-100)")
    table.add_row("SEO", str(metrics.seo_score or "—"), "Lighthouse lab (0-100)")
    table.add_row("Accessibility", str(metrics.accessibility_score or "—"), "Lighthouse lab (0-100)")
    table.add_row("Lab LCP", f"{metrics.lcp_ms} ms" if metrics.lcp_ms is not None else "—", "Target <= 2500 ms")
    table.add_row("Lab FCP / TBT", f"{metrics.fcp_ms or '—'} ms / {metrics.tbt_ms or '—'} ms", "")
    table.add_row("Lab CLS", str(metrics.cls if metrics.cls is not None else "—"), "Target <= 0.1")
    if metrics.field_cwv_status or metrics.field_inp_ms is not None:
        table.add_row("Field CrUX CWV", str(metrics.field_cwv_status or "—"), str(metrics.field_source or ""))
        table.add_row(
            "Field INP (p75)",
            f"{metrics.field_inp_ms} ms" if metrics.field_inp_ms is not None else "—",
            "2026 responsiveness gate <= 200 ms",
        )
        table.add_row(
            "Field LCP / CLS",
            f"{metrics.field_lcp_ms or '—'} ms / {metrics.field_cls if metrics.field_cls is not None else '—'}",
            "Real Chrome users (28d p75)",
        )
    console.print(table)


@app.command("ai-search")
def ai_search_cmd(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    mode: Annotated[str, typer.Option("--mode", help="generative-ai (AI Overviews/AI Mode) or multimodal (Lens/Circle to Search)")] = "generative-ai",
    dimension: Annotated[str, typer.Option("--dimension", help="page|country|device|date")] = "page",
    days: Annotated[int, typer.Option("--days")] = 28,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    fmt: Annotated[str, typer.Option("--format", "-f", help="table|compact|tsv|json")] = "table",
    db: Annotated[str | None, typer.Option("--db")] = None,
    token: Annotated[str | None, typer.Option("--token")] = None,
    service_account: Annotated[str | None, typer.Option("--service-account")] = None,
) -> None:
    """Query 2026 GSC Generative AI (scope=generativeAi) or Multimodal (type=webMultimodal) traffic."""
    settings = Settings.load(db_path=db, token_path=token, service_account_path=service_account)
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    provider = GSCProvider(
        settings.secrets_path,
        settings.token_path,
        service_account_path=settings.service_account_path,
    )
    res = provider.fetch_ai_search_report(prop, mode=mode, dimension=dimension, days=days, limit=limit)
    if fmt == "compact":
        typer.echo(dumps_compact_json(res))
        return
    if fmt == "json":
        _emit_json(res)
        return
    if fmt == "tsv":
        typer.echo(format_tsv(res["columns"], res["rows"]))
        return

    table = Table(title=f"GSC {mode}: {prop} ({res['window'][0]} → {res['window'][1]})")
    for col in res["columns"]:
        table.add_column(str(col), justify="right" if col != dimension else "left", overflow="fold")
    for row in res["rows"]:
        table.add_row(str(row[0]), f"{row[1]:,}", f"{row[2]:,}", f"{row[3] * 100:.2f}%", f"{row[4]:.2f}")
    console.print(table)


@app.command()
def rising(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    days: Annotated[int, typer.Option("--days")] = 28,
    min_impressions: Annotated[int, typer.Option("--min-impressions")] = 30,
    yoy: Annotated[bool, typer.Option("--yoy/--no-yoy", help="Also include Year-over-Year comparison")] = True,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Surface breakout rising queries and Year-over-Year (YoY) traffic comparison."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    window, items = get_rising_queries(database, prop, days=days, min_impressions=min_impressions, limit=limit)
    yoy_comp = get_yoy_comparison(database, prop, days=days) if yoy else None

    if as_json:
        _emit_json(
            {
                "site_url": prop,
                "window": window,
                "yoy": yoy_comp.model_dump() if yoy_comp else None,
                "rising": [i.model_dump() for i in items],
            }
        )
        return

    if yoy_comp and yoy_comp.has_last_year_data:
        cl_str = f"{yoy_comp.click_change_pct:+.1f}%" if yoy_comp.click_change_pct is not None else "n/a"
        im_str = f"{yoy_comp.impression_change_pct:+.1f}%" if yoy_comp.impression_change_pct is not None else "n/a"
        console.print(
            f"[bold]YoY ({yoy_comp.current_window[0]}→{yoy_comp.current_window[1]} vs "
            f"{yoy_comp.last_year_window[0]}→{yoy_comp.last_year_window[1]}):[/bold] "
            f"Clicks {yoy_comp.last_year.clicks:,} → {yoy_comp.current.clicks:,} ({cl_str}) | "
            f"Impr {yoy_comp.last_year.impressions:,} → {yoy_comp.current.impressions:,} ({im_str})"
        )
    table = Table(title=f"Rising Breakout Queries: {prop} ({window[0]} → {window[1]})")
    table.add_column("Query", style="bold")
    table.add_column("Prev→Curr Impr", justify="right")
    table.add_column("Gain", justify="right", style="green")
    table.add_column("Clicks", justify="right")
    table.add_column("Pos", justify="right")
    for item in items:
        tag = "NEW" if item.is_new else f"+{item.growth_pct:.0f}%"
        table.add_row(
            item.query,
            f"{item.prev_impressions:,} → {item.curr_impressions:,}",
            f"+{item.impression_gain:,} ({tag})",
            f"{item.curr_clicks:,}",
            f"{item.curr_position:.1f}",
        )
    console.print(table)


@app.command()
def links(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    site_url: Annotated[str, typer.Argument(help="Website root URL or sitemap.xml URL to crawl")],
    days: Annotated[int, typer.Option("--days")] = 28,
    crawl_limit: Annotated[int, typer.Option("--crawl-limit")] = 25,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Zero-ML internal linking suggestions: find crawled pages mentioning a striking-distance target's query."""
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    ws = WebSource()
    found_urls = ws.list_urls(site_url, limit=crawl_limit)
    docs = ws.fetch_pages(found_urls, concurrency=8)
    suggestions = suggest_internal_links(database, prop, docs, days=days, limit=limit)

    if as_json:
        _emit_json({"site_url": prop, "crawled": len(docs), "suggestions": [s.model_dump() for s in suggestions]})
        return

    table = Table(title=f"Internal Link Suggestions ({len(suggestions)} found across {len(docs)} pages)")
    table.add_column("Source Page", overflow="fold")
    table.add_column("Link To Target", overflow="fold")
    table.add_column("Anchor / Query", style="bold")
    table.add_column("Target Impr", justify="right")
    table.add_column("Pos", justify="right")
    for s in suggestions:
        table.add_row(s.source_url, s.target_url, s.anchor_query, f"{s.target_impressions:,}", f"{s.target_position:.1f}")
    console.print(table)


@app.command("index-refresh")
def index_refresh(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or sc-domain: property")],
    from_sitemap: Annotated[str, typer.Option("--from-sitemap", help="Website root or sitemap.xml URL")],
    limit: Annotated[int, typer.Option("--limit", help="Max URLs to inspect via GSC URL Inspection API")] = 20,
    delay: Annotated[float, typer.Option("--delay", help="Seconds between API calls")] = 0.5,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
    token: Annotated[str | None, typer.Option("--token")] = None,
    service_account: Annotated[str | None, typer.Option("--service-account")] = None,
) -> None:
    """Batch-inspect sitemap URLs via GSC URL Inspection API and save history to SQLite."""
    settings = Settings.load(db_path=db, token_path=token, service_account_path=service_account)
    database = _load_db(db)
    prop = database.resolve_site_url(site)
    provider = GSCProvider(
        settings.secrets_path,
        settings.token_path,
        service_account_path=settings.service_account_path,
    )
    target_urls = WebSource().list_urls(from_sitemap, limit=limit)
    checked = []
    errors = []
    for idx, u in enumerate(target_urls):
        try:
            rec = provider.inspect_url(prop, u)
            database.store_index_status(rec)
            checked.append(rec.model_dump())
        except Exception as exc:  # noqa: BLE001
            errors.append({"url": u, "error": str(exc)})
        if idx + 1 < len(target_urls) and delay > 0:
            time.sleep(delay)

    if as_json:
        _emit_json({"site_url": prop, "checked": len(checked), "errors": errors, "records": checked})
        return
    passed = sum(1 for r in checked if r["verdict"] == "PASS")
    console.print(
        f"[bold]{prop}[/bold]: inspected {len(checked)} URLs "
        f"([green]{passed} indexed[/green], [yellow]{len(checked) - passed} not indexed[/yellow], "
        f"[red]{len(errors)} errors[/red])."
    )


# ── Tracked & Ignored Keywords ───────────────────────────────────────────────


@track_app.command("add")
def track_add(
    site: Annotated[str, typer.Argument(help="Site ID, name, or domain")],
    keyword: Annotated[str, typer.Argument(help="Target keyword to track")],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Pin a target money keyword to track over time."""
    database = _load_db(db)
    w = database.resolve_website(site)
    if not w:
        raise typer.BadParameter(f"Website {site!r} not found.")
    kw_id = database.add_tracked_keyword(w.id, keyword)
    console.print(f"Tracking [bold]{keyword}[/bold] on {w.name} (id={kw_id})")


@track_app.command("list")
def track_list(
    site: Annotated[str, typer.Argument(help="Site ID, name, or domain")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """List tracked keywords for a site."""
    database = _load_db(db)
    w = database.resolve_website(site)
    if not w:
        raise typer.BadParameter(f"Website {site!r} not found.")
    rows = database.list_tracked_keywords(w.id)
    if as_json:
        _emit_json(rows)
        return
    for r in rows:
        console.print(f"  [{r['id']}] {r['keyword']}")


@track_app.command("delete")
def track_delete(
    keyword_id: Annotated[int, typer.Argument(help="Tracked keyword ID")],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Delete a tracked keyword by ID."""
    database = _load_db(db)
    ok = database.delete_tracked_keyword(keyword_id)
    console.print("Deleted." if ok else f"ID {keyword_id} not found.")


@track_app.command("rank")
def track_rank(
    site: Annotated[str, typer.Argument(help="Site ID, name, or domain")],
    days: Annotated[int, typer.Option("--days")] = 28,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Show current vs previous position, clicks, and impressions for every tracked keyword."""
    database = _load_db(db)
    prop, window, statuses = get_tracked_keyword_ranks(database, site, days=days)
    if as_json:
        _emit_json({"site_url": prop, "window": window, "keywords": [s.model_dump() for s in statuses]})
        return
    table = Table(title=f"Tracked Keywords: {prop} ({window[0]} → {window[1]})")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Keyword", style="bold")
    table.add_column("Impr", justify="right")
    table.add_column("Clicks", justify="right")
    table.add_column("Pos (Prev→Curr)", justify="right")
    table.add_column("Delta", justify="right")
    for s in statuses:
        pos_str = f"{s.prev_position or '—'} → {s.curr_position or '—'}"
        delta_str = "—"
        if s.position_change is not None:
            color = "green" if s.position_change < 0 else ("red" if s.position_change > 0 else "dim")
            delta_str = f"[{color}]{s.position_change:+.1f}[/{color}]"
        table.add_row(str(s.id), s.keyword, f"{s.curr_impressions:,}", f"{s.curr_clicks:,}", pos_str, delta_str)
    console.print(table)


@ignore_app.command("add")
def ignore_add(
    site: Annotated[str, typer.Argument(help="Site ID, name, or domain")],
    keyword: Annotated[str, typer.Argument(help="Irrelevant keyword to silence from wins/rising")],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Ignore an irrelevant query so it no longer pollutes quick-wins or rising reports."""
    database = _load_db(db)
    w = database.resolve_website(site)
    if not w:
        raise typer.BadParameter(f"Website {site!r} not found.")
    ig_id = database.add_ignored_keyword(w.id, keyword, reason=reason)
    console.print(f"Ignored [bold]{keyword}[/bold] on {w.name} (id={ig_id})")


@ignore_app.command("list")
def ignore_list(
    site: Annotated[str, typer.Argument(help="Site ID, name, or domain")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """List ignored keywords for a site."""
    database = _load_db(db)
    w = database.resolve_website(site)
    if not w:
        raise typer.BadParameter(f"Website {site!r} not found.")
    rows = database.list_ignored_keywords(w.id)
    if as_json:
        _emit_json(rows)
        return
    for r in rows:
        console.print(f"  [{r['id']}] {r['keyword']} ({r['reason'] or '—'})")


@ignore_app.command("delete")
def ignore_delete(
    ignored_id: Annotated[int, typer.Argument(help="Ignored keyword ID")],
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Remove a keyword from the ignore list."""
    database = _load_db(db)
    ok = database.delete_ignored_keyword(ignored_id)
    console.print("Removed." if ok else f"ID {ignored_id} not found.")


@app.command()
def mcp(
    db: Annotated[str | None, typer.Option("--db", help="Override SQLite DB path")] = None,
) -> None:
    """Run the built-in stdio MCP server for Claude Code, Antigravity, Codex, or Cursor."""
    from .mcp_server import create_mcp_server

    server = create_mcp_server(db_path=db)
    server.run(transport="stdio")


# ── Bing Webmaster Tools subcommands ─────────────────────────────────────────


@bing_app.command("sync")
def bing_sync(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or https:// URL")],
    api_key: Annotated[str | None, typer.Option("--api-key", help="Bing Webmaster API key")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Sync Bing Webmaster weekly query & page stats into separate SQLite tables."""
    settings = Settings.load(db_path=db, bing_api_key=api_key)
    if not settings.bing_api_key:
        console.print("[red]Missing Bing Webmaster API key.[/red] Set BING_WEBMASTER_API_KEY or pass --api-key.")
        raise typer.Exit(code=1)

    database = Database(settings.db_path)
    database.ensure_schema()
    bing_url = database.resolve_bing_site_url(site)
    provider = BingWebmasterProvider(settings.bing_api_key)
    result = provider.sync(database, bing_url)

    if as_json:
        _emit_json(result)
        return
    console.print(
        f"[bold]{result.site_url}[/bold]: synced [green]{result.query_rows:,}[/green] Bing query rows "
        f"and [green]{result.page_rows:,}[/green] page rows ({result.min_date} → {result.max_date})."
    )


@bing_app.command("stats")
def bing_stats(
    site: Annotated[str, typer.Argument(help="Site ID, name, domain, or https:// URL")],
    start_date: Annotated[str | None, typer.Option("--start-date")] = None,
    end_date: Annotated[str | None, typer.Option("--end-date")] = None,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    db: Annotated[str | None, typer.Option("--db")] = None,
) -> None:
    """Show stored Bing Webmaster weekly query & page stats from local SQLite."""
    database = _load_db(db)
    bing_url = database.resolve_bing_site_url(site)
    overview = database.get_bing_overview(bing_url, start_date=start_date, end_date=end_date, limit=limit)

    if as_json:
        _emit_json(overview)
        return

    if not overview.start_date:
        console.print(f"No Bing data stored for [bold]{bing_url}[/bold]. Run `seootter bing sync {site}` first.")
        return

    console.print(
        f"[bold]{overview.site_url}[/bold] ({overview.start_date} → {overview.end_date}) — "
        f"Clicks: {overview.total_clicks:,} | Impressions: {overview.total_impressions:,}"
    )
    table = Table(title="Top Bing Queries")
    table.add_column("Query", style="bold")
    table.add_column("Impr", justify="right")
    table.add_column("Clicks", justify="right")
    table.add_column("CTR", justify="right")
    table.add_column("Avg Pos", justify="right")
    for q in overview.top_queries:
        table.add_row(q.query, f"{q.impressions:,}", f"{q.clicks:,}", f"{q.ctr * 100:.1f}%", f"{q.position:.1f}")
    console.print(table)


# ── IndexNow subcommands (CLI-only, never exposed in MCP) ────────────────────


@indexnow_app.command("keygen")
def indexnow_keygen() -> None:
    """Generate a valid 32-char IndexNow key and print hosting instructions."""
    key = generate_indexnow_key()
    console.print(f"Key: [bold green]{key}[/bold green]")
    console.print(f"1. Host a plain text file at https://yourdomain.com/{key}.txt containing only: {key}")
    console.print(f"2. Export INDEXNOW_API_KEY={key} in ~/.config/seootter/.env")


@indexnow_app.command("submit")
def indexnow_submit(
    urls_arg: Annotated[list[str] | None, typer.Argument(help="One or more URLs to notify IndexNow")] = None,
    from_sitemap: Annotated[str | None, typer.Option("--from-sitemap", help="Discover URLs from a site or sitemap.xml")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Max URLs when using --from-sitemap")] = 100,
    key: Annotated[str | None, typer.Option("--key", help="IndexNow key (or set INDEXNOW_API_KEY)")] = None,
    key_location: Annotated[str | None, typer.Option("--key-location", help="Custom URL to hosted key .txt file")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview payload without sending HTTP POST")] = False,
    verify_key: Annotated[bool, typer.Option("--verify-key/--no-verify-key", help="Verify hosted key file before submitting")] = True,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Submit updated URLs to IndexNow (Bing, Yandex, Naver, Seznam) with preflight key verification."""
    settings = Settings.load(indexnow_key=key)
    if not settings.indexnow_key:
        console.print("[red]Missing IndexNow key.[/red] Run `seootter indexnow keygen` or set INDEXNOW_API_KEY.")
        raise typer.Exit(code=1)

    target_urls: list[str] = list(urls_arg or [])
    if from_sitemap:
        target_urls.extend(get_source("web").list_urls(from_sitemap, limit=limit))

    client = IndexNowClient()
    result = client.submit(
        target_urls,
        settings.indexnow_key,
        key_location=key_location,
        dry_run=dry_run,
        verify_key=verify_key,
    )

    if as_json:
        _emit_json(result)
    else:
        status_tag = "[green]OK[/green]" if result.ok else "[red]FAILED[/red]"
        console.print(f"{status_tag} ({result.host}): {result.message}")
        console.print(f"Key file: {result.key_location}")
        if dry_run:
            for u in result.urls[:10]:
                console.print(f"  - {u}")
            if len(result.urls) > 10:
                console.print(f"  ... and {len(result.urls) - 10} more")

    if not result.ok:
        raise typer.Exit(code=1)
