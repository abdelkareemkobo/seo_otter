from fasthtml.common import *
from fhdaisy import *
from fhdaisy.core import daisy_hdrs
from seootter.sqlite_db import get_session
from seootter.models import Website, GSCAnalytics, add_or_update_website, TrackedKeyword, add_tracked_keyword, delete_tracked_keyword, get_tracked_keywords, get_url_mapping, sync_url_mapping, WuiltStore, WuiltProduct, WuiltPage, add_or_update_wuilt_store, delete_wuilt_store, get_wuilt_products, get_wuilt_pages, print_wuilt_stores, print_wuilt_products, print_wuilt_pages, IgnoredKeyword, PageSpeedResult
from seootter.wuilt.sync import sync_wuilt_products, sync_wuilt_pages, sync_wuilt_store, get_wuilt_gsc_data
from seootter.wuilt.client import WuiltClient
from seootter.wuilt.optimizer import batch_optimize_products, optimize_and_push, optimize_product
from seootter.gsc.queries import get_top_pages, get_top_queries, get_wins, get_country_breakdown, get_trends, get_page_analytics
from seootter.gsc.sync import get_missing_dates, store_single_date
from seootter.gsc_client import GSCAuth, get_date_range, get_verified_sites
from seootter.insights.trends import detect_query_trends
from seootter.insights.intent import classify_page_intents
from seootter.content.analysis import find_cannibalized
from seootter.index_tracking import get_index_status, get_not_indexed_by_reason, store_index_status, fetch_sitemap_urls, get_index_history
from seootter.schema_extractor import extract_faq_queries
from seootter.schema_validator import validate_page
from seootter.article import get_articles_by_website, Article
from seootter.report.generator import generate_seo_report
from seootter.article import Article, insert_article
from seootter.dspy_infer import infer_article_seo, get_article_content, predict_schemas, configure_lm
from seootter.pagespeed import store_pagespeed, preprocess_psi_json
from seootter.backlink_sim import suggest_backlinks
from seootter.insights.keywords import detect_unrelated_queries
from seootter.gsc.queries import filter_ignored_queries
from seootter.models import migrate_wuiltstore_schema
migrate_wuiltstore_schema()
import importlib.util
import json, re
import pycountry
from dotenv import load_dotenv
from sqlmodel import select, func
from pathlib import Path
from urllib.parse import urlparse
import httpx
from threading import Thread
from concurrent.futures import ThreadPoolExecutor
import time
from datetime import datetime
import csv, io

CONFIG_DIR = Path.home() / ".config" / "seootter"
SETTINGS_ENV_PATH = CONFIG_DIR / ".env"
REPORT_CACHE_DIR = CONFIG_DIR / "report_cache"

_sync_progress = {}
_index_check_progress = {}
_report_cache: dict[int, dict] = {}  # website_id → report_data, cleared on refresh
_report_progress: dict[int, dict] = {}  # website_id → {status, pct, msg}
_article_content_cache: dict[int, dict] = {}  # article_id → {"content": str, "ts": float}


def _report_cache_path(website_id: int) -> Path:
    return REPORT_CACHE_DIR / f"{website_id}.json"

def _load_cached_report(website_id: int) -> dict | None:
    data = _report_cache.get(website_id)
    if data is not None:
        return data
    path = _report_cache_path(website_id)
    if path.exists():
        try:
            data = json.loads(path.read_text())
            _report_cache[website_id] = data
            return data
        except (json.JSONDecodeError, OSError):
            return None
    return None

def _save_cached_report(website_id: int, data: dict):
    _report_cache[website_id] = data
    REPORT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _report_cache_path(website_id)
    path.write_text(json.dumps(data, default=str, ensure_ascii=False))


# ── Export helpers ────────────────────────────────────────────────
def _export_response(data: str, filename: str, fmt: str):
    ct = "text/csv" if fmt == "csv" else "text/plain"
    return Response(data, media_type=ct,
                    headers={"Content-Disposition": f"attachment; filename={filename}.{fmt}"})

def to_csv(headers: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()

def to_markdown(headers: list[str], rows: list[list]) -> str:
    sep = "|" + "|".join("---" for _ in headers) + "|"
    lines = ["|" + "|".join(headers) + "|", sep]
    for r in rows:
        lines.append("|" + "|".join(str(c) for c in r) + "|")
    return "\n".join(lines) + "\n"


def _report_stats(report_data: dict) -> FT:
    summary = report_data.get("summary", {})
    return Div(cls="grid grid-cols-2 md:grid-cols-5 gap-3 mb-6")(
        Div(cls="stat-card")(
            Div("Pages", cls="label"),
            Div(f"{report_data.get('pages_analyzed', 0)} / {report_data.get('total_pages', 0)}", cls="value"),
            Div("analyzed", cls="delta"),
        ),
        Div(cls="stat-card stat-card-accent-warning")(
            Div("Pages with Issues", cls="label"),
            Div(str(summary.get("pages_with_issues", 0)), cls="value"),
            Div(f"{summary.get('total_issues', 0)} total issues", cls="delta neg"),
        ),
        Div(cls="stat-card stat-card-accent-error")(
            Div("Duplicate Titles", cls="label"),
            Div(str(summary.get("duplicate_titles_count", 0)), cls="value"),
        ),
        Div(cls="stat-card stat-card-accent-error")(
            Div("Duplicate Descriptions", cls="label"),
            Div(str(summary.get("duplicate_descriptions_count", 0)), cls="value"),
        ),
        Div(cls="stat-card stat-card-accent-info")(
            Div("Missing Queries", cls="label"),
            Div(str(sum(
                len(v.get("data", {}).get("missing_queries", []))
                for v in report_data.get("issues", {}).values()
            )), cls="value"),
        ),
    )

def _report_issues_table(report_data: dict) -> FT:
    rows = []
    for url, data in sorted(
        report_data.get("issues", {}).items(),
        key=lambda x: len(x[1]["issues"]),
        reverse=True
    )[:50]:
        issues_list = data.get("issues", [])
        detail_id = f"rpt-{url[:40]}"
        cells = []
        for issue in issues_list:
            icon = "check-circle" if issue.startswith("✅") or issue.startswith("📈") else "x-circle"
            cls = "text-success" if issue.startswith("✅") or issue.startswith("📈") else "text-error"
            cells.append(Div(cls=f"flex items-start gap-1.5 text-xs {cls}")(
                icn(icon, "w-3.5 h-3.5 mt-0.5 shrink-0"),
                Span(issue),
            ))

        missing = data.get("data", {}).get("missing_queries", [])
        if missing:
            cells.append(Div(cls="mt-2")(
                Span(icn("search", "w-3 h-3"), f" {len(missing)} missing queries", cls="text-xs font-medium text-warning cursor-pointer",
                     onclick=f"document.getElementById('{detail_id}').classList.toggle('hidden')"),
                Div(id=detail_id, cls="hidden mt-1 space-y-0.5")(
                    *[Div(cls="text-[11px] text-base-content/50 flex gap-2")(
                        Span(q.get("query", "?"), cls="font-mono truncate flex-1"),
                        Span(f"clicks:{q.get('total_clicks', 0)}", cls="shrink-0"),
                        Span(f"impr:{q.get('total_impressions', 0)}", cls="shrink-0"),
                        Span(f"pos:{q.get('avg_position', 0):.1f}", cls="shrink-0"),
                    ) for q in missing[:20]],
                    Span("..." if len(missing) > 20 else "", cls="text-[11px] text-base-content/30"),
                ),
            ))

        rows.append(Tr(
            Td(A(url, href=url, target="_blank", cls="link link-primary text-sm"), cls="align-top"),
            Td(Div(*cells), cls="py-2"),
        ))

    return Div(cls="overflow-x-auto")(
        Table(cls="table table-zebra")(
            Thead(Tr(Th("Page"), Th("Issues & Opportunities"))),
            Tbody(*rows),
        ),
    )


THEMES = ["dim", "light", "dark", "coffee", "night", "winter"]

THEME_SCRIPT = Script("""
function setTheme(t) {
    document.documentElement.setAttribute('data-theme', t);
    localStorage.setItem('theme', t);
    document.querySelectorAll('.theme-btn').forEach(b => {
        b.classList.toggle('active', b.getAttribute('data-theme') === t);
    });
}
document.addEventListener('DOMContentLoaded', function() {
    var saved = localStorage.getItem('theme') || 'dim';
    setTheme(saved);
});
""")

MODERN_STYLE = Style("""
/* ── App shell ────────────────────────────────────────── */
.drawer-content .container { animation: fadeIn 0.25s ease-out; }
@keyframes fadeIn { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: translateY(0); } }

/* ── HTMX loading ─────────────────────────────────────── */
.htmx-indicator { opacity: 0; transition: opacity 200ms ease-in; }
.htmx-request .htmx-indicator { opacity: 1; }
.htmx-request.htmx-indicator { opacity: 1; }

/* ── Navbar ──────────────────────────────────────────── */
.navbar { backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px); background: oklch(var(--b1) / 0.85) !important; }

/* ── Sidebar ─────────────────────────────────────────── */
.sidebar-nav a { display: flex; align-items: center; gap: 0.625rem; padding: 0.5rem 0.75rem; border-radius: 0.5rem; font-size: 0.875rem; font-weight: 500; color: oklch(var(--bc) / 0.7); transition: all 0.15s ease; text-decoration: none; position: relative; }
.sidebar-nav a:hover { background: oklch(var(--b3) / 0.5); color: oklch(var(--bc)); }
.sidebar-nav a.active { background: oklch(var(--p) / 0.1); color: oklch(var(--p)); }
.sidebar-nav a.active::before { content: ""; position: absolute; left: 0; top: 50%; transform: translateY(-50%); width: 3px; height: 1.25rem; background: oklch(var(--p)); border-radius: 0 2px 2px 0; }
.sidebar-nav .nav-icon { font-size: 1.125rem; width: 1.5rem; text-align: center; flex-shrink: 0; }
.sidebar-nav .nav-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sidebar-nav .nav-section { font-size: 0.6875rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.06em; color: oklch(var(--bc) / 0.35); padding: 0.5rem 0.75rem 0.25rem; }

/* ── Page header ─────────────────────────────────────── */
.page-header { margin-bottom: 1.5rem; }
.page-header h1 { font-size: 1.5rem; font-weight: 700; line-height: 1.25; margin: 0; letter-spacing: -0.02em; }
.page-header .subtitle { color: oklch(var(--bc) / 0.5); font-size: 0.875rem; margin-top: 0.125rem; }
.page-header .actions { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; }
.page-header-row { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0.75rem; }
.page-header-row .grow { flex: 1; min-width: 0; }

/* ── Stat card ───────────────────────────────────────── */
.stat-card {
  background: oklch(var(--b1));
  border-radius: 0.75rem;
  padding: 1rem 1.25rem;
  box-shadow: 0 1px 2px oklch(0 0 0 / 0.04);
  transition: all 0.15s ease;
  border-top: 3px solid oklch(var(--b2));
}
.stat-card:hover { box-shadow: 0 4px 16px oklch(0 0 0 / 0.08); border-top-color: oklch(var(--p)); }
.stat-card .label { font-size: 0.75rem; color: oklch(var(--bc) / 0.5); font-weight: 500; text-transform: uppercase; letter-spacing: 0.04em; }
.stat-card .value { font-size: 1.375rem; font-weight: 700; margin-top: 0.25rem; line-height: 1; }
.stat-card .delta { font-size: 0.75rem; margin-top: 0.25rem; font-weight: 500; }
.stat-card .delta.pos { color: oklch(var(--su)); }
.stat-card .delta.neg { color: oklch(var(--er)); }
.stat-card-accent-primary { border-top-color: oklch(var(--p)); }
.stat-card-accent-success { border-top-color: oklch(var(--su)); }
.stat-card-accent-warning { border-top-color: oklch(var(--wa)); }
.stat-card-accent-info { border-top-color: oklch(var(--in)); }
.stat-card-accent-error { border-top-color: oklch(var(--er)); }

/* ── Empty state ─────────────────────────────────────── */
.empty-state { text-align: center; padding: 3rem 1.5rem; background: oklch(var(--b2) / 0.5); border-radius: 0.75rem; }
.empty-state .icon { font-size: 2.5rem; margin-bottom: 0.75rem; opacity: 0.4; }
.empty-state h3 { font-size: 1.125rem; font-weight: 600; margin-bottom: 0.375rem; }
.empty-state p { color: oklch(var(--bc) / 0.5); font-size: 0.875rem; max-width: 28rem; margin: 0 auto 1rem; }

/* ── Badge soft ──────────────────────────────────────── */
.badge-soft-success { background: oklch(var(--su) / 0.12); color: oklch(var(--su)); }
.badge-soft-warning { background: oklch(var(--wa) / 0.12); color: oklch(var(--wa)); }
.badge-soft-info { background: oklch(var(--in) / 0.12); color: oklch(var(--in)); }
.badge-soft-error { background: oklch(var(--er) / 0.12); color: oklch(var(--er)); }
.badge-soft { background: oklch(var(--b2)); color: oklch(var(--bc) / 0.65); }

/* ── Section card ────────────────────────────────────── */
.section { background: oklch(var(--b1)); border-radius: 0.75rem; padding: 1.25rem 1.5rem; box-shadow: 0 1px 2px oklch(0 0 0 / 0.04); }
.section-title { display: flex; align-items: center; gap: 0.5rem; font-size: 0.9375rem; font-weight: 600; margin: 0 0 0.75rem 0; }
.section-subtitle { color: oklch(var(--bc) / 0.5); font-size: 0.8125rem; margin-top: -0.375rem; margin-bottom: 0.75rem; }

/* ── Hint box ────────────────────────────────────────── */
.hint { display: flex; gap: 0.5rem; align-items: flex-start; background: oklch(var(--in) / 0.05); border-radius: 0.5rem; padding: 0.75rem 1rem; font-size: 0.8125rem; color: oklch(var(--bc) / 0.75); }
.hint .hint-icon { font-size: 1rem; line-height: 1.4; }

/* ── Site card ───────────────────────────────────────── */
.site-card { background: oklch(var(--b1)); border-radius: 0.75rem; padding: 1.25rem; box-shadow: 0 1px 2px oklch(0 0 0 / 0.04); transition: all 0.2s ease; cursor: pointer; text-decoration: none; display: block; }
.site-card:hover { box-shadow: 0 4px 16px oklch(0 0 0 / 0.08); transform: translateY(-2px); }

/* ── Nav tool card ────────────────────────────────────── */
.nav-tool-card { background: oklch(var(--b1)); border-radius: 0.75rem; padding: 1rem; box-shadow: 0 1px 2px oklch(0 0 0 / 0.04); transition: all 0.2s ease; cursor: pointer; text-decoration: none; display: block; }
.nav-tool-card:hover { box-shadow: 0 4px 16px oklch(0 0 0 / 0.08); transform: translateY(-2px); }

/* ── Alert cards ─────────────────────────────────────── */
.alert-card { border-radius: 0.75rem; padding: 1rem; background: oklch(var(--b1)); box-shadow: 0 1px 2px oklch(0 0 0 / 0.04); }
.alert-card.alert-error { border-left: 3px solid oklch(var(--er)); }
.alert-card.alert-warning { border-left: 3px solid oklch(var(--wa)); }
.alert-card.alert-info { border-left: 3px solid oklch(var(--in)); }
.alert-card.alert-success { border-left: 3px solid oklch(var(--su)); }

/* ── Data table ──────────────────────────────────────── */
.table thead th { font-size: 0.6875rem; text-transform: uppercase; letter-spacing: 0.05em; color: oklch(var(--bc) / 0.45); font-weight: 600; padding: 0.75rem 0.75rem 0.5rem; }
.table tbody td { vertical-align: middle; padding: 0.625rem 0.75rem; }
.table-hover tbody tr { transition: background-color 0.1s ease; }
.table-zebra tbody tr:nth-child(even) { background-color: oklch(var(--b2) / 0.3); }

/* ── Dropdown menus ──────────────────────────────────── */
.dropdown-content { box-shadow: 0 8px 32px oklch(0 0 0 / 0.15); }

/* ── Buttons ─────────────────────────────────────────── */
a, button, .btn { transition: all 0.15s ease; }

/* ── Dialog / Modal ──────────────────────────────────── */
.modal-box { box-shadow: 0 16px 48px oklch(0 0 0 / 0.2); }

/* ── Radial progress text ────────────────────────────── */
.radial-progress span { font-weight: 700; }

/* ── Theme dropdown ──────────────────────────────────── */
.theme-btn.active::before { content: "✓ "; }

/* ── Skeleton ─────────────────────────────────────────── */
.skeleton { background: linear-gradient(90deg, oklch(var(--b2)) 0%, oklch(var(--b3)) 50%, oklch(var(--b2)) 100%); background-size: 200% 100%; animation: shimmer 1.5s infinite; border-radius: 0.375rem; }
@keyframes shimmer { 0% { background-position: -200% 0; } 100% { background-position: 200% 0; } }

/* ── Scrollbars ──────────────────────────────────────── */
::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: oklch(var(--b3)); border-radius: 4px; }
::-webkit-scrollbar-thumb:hover { background: oklch(var(--bc) / 0.2); }

/* ── Focus ───────────────────────────────────────────── */
*:focus-visible { outline: 2px solid oklch(var(--p)); outline-offset: 2px; border-radius: 0.25rem; }

/* ── Code ────────────────────────────────────────────── */
code, kbd { font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace; font-size: 0.875em; }

/* ── Page transition ─────────────────────────────────── */
.page-fade { animation: pageFade 0.25s ease-out; }
@keyframes pageFade { from { opacity: 0; } to { opacity: 1; } }
""")

THEME_STYLE = Style("""
[data-theme="dim"] {
color-scheme: dark;
--color-base-100: oklch(30.857% 0.023 264.149);
--color-base-200: oklch(28.036% 0.019 264.182);
--color-base-300: oklch(26.346% 0.018 262.177);
--color-base-content: oklch(82.901% 0.031 222.959);
--color-primary: oklch(86.133% 0.141 139.549);
--color-primary-content: oklch(17.226% 0.028 139.549);
--color-secondary: oklch(73.375% 0.165 35.353);
--color-secondary-content: oklch(14.675% 0.033 35.353);
--color-accent: oklch(74.229% 0.133 311.379);
--color-accent-content: oklch(14.845% 0.026 311.379);
--color-neutral: oklch(24.731% 0.02 264.094);
--color-neutral-content: oklch(82.901% 0.031 222.959);
--color-info: oklch(86.078% 0.142 206.182);
--color-info-content: oklch(17.215% 0.028 206.182);
--color-success: oklch(86.171% 0.142 166.534);
--color-success-content: oklch(17.234% 0.028 166.534);
--color-warning: oklch(86.163% 0.142 94.818);
--color-warning-content: oklch(17.232% 0.028 94.818);
--color-error: oklch(82.418% 0.099 33.756);
--color-error-content: oklch(16.483% 0.019 33.756);
--radius-selector: 1rem;
--radius-field: 0.5rem;
--radius-box: 1rem;
--size-selector: 0.25rem;
--size-field: 0.25rem;
--border: 1px;
--depth: 0;
--noise: 0;
}
[data-theme="coffee"] {
color-scheme: dark;
--color-base-100: oklch(24% 0.023 329.708);
--color-base-200: oklch(21% 0.021 329.708);
--color-base-300: oklch(16% 0.019 329.708);
--color-base-content: oklch(72.354% 0.092 79.129);
--color-primary: oklch(71.996% 0.123 62.756);
--color-primary-content: oklch(14.399% 0.024 62.756);
--color-secondary: oklch(34.465% 0.029 199.194);
--color-secondary-content: oklch(86.893% 0.005 199.194);
--color-accent: oklch(42.621% 0.074 224.389);
--color-accent-content: oklch(88.524% 0.014 224.389);
--color-neutral: oklch(16.51% 0.015 326.261);
--color-neutral-content: oklch(83.302% 0.003 326.261);
--color-info: oklch(79.49% 0.063 184.558);
--color-info-content: oklch(15.898% 0.012 184.558);
--color-success: oklch(74.722% 0.072 131.116);
--color-success-content: oklch(14.944% 0.014 131.116);
--color-warning: oklch(88.15% 0.14 87.722);
--color-warning-content: oklch(17.63% 0.028 87.722);
--color-error: oklch(77.318% 0.128 31.871);
--color-error-content: oklch(15.463% 0.025 31.871);
--radius-selector: 1rem;
--radius-field: 0.5rem;
--radius-box: 1rem;
--size-selector: 0.25rem;
--size-field: 0.25rem;
--border: 1px;
--depth: 0;
--noise: 0;
}
[data-theme="night"] {
color-scheme: dark;
--color-base-100: oklch(20.768% 0.039 265.754);
--color-base-200: oklch(19.314% 0.037 265.754);
--color-base-300: oklch(17.86% 0.034 265.754);
--color-base-content: oklch(84.153% 0.007 265.754);
--color-primary: oklch(75.351% 0.138 232.661);
--color-primary-content: oklch(15.07% 0.027 232.661);
--color-secondary: oklch(68.011% 0.158 276.934);
--color-secondary-content: oklch(13.602% 0.031 276.934);
--color-accent: oklch(72.36% 0.176 350.048);
--color-accent-content: oklch(14.472% 0.035 350.048);
--color-neutral: oklch(27.949% 0.036 260.03);
--color-neutral-content: oklch(85.589% 0.007 260.03);
--color-info: oklch(68.455% 0.148 237.251);
--color-info-content: oklch(0% 0 0);
--color-success: oklch(78.452% 0.132 181.911);
--color-success-content: oklch(15.69% 0.026 181.911);
--color-warning: oklch(83.242% 0.139 82.95);
--color-warning-content: oklch(16.648% 0.027 82.95);
--color-error: oklch(71.785% 0.17 13.118);
--color-error-content: oklch(14.357% 0.034 13.118);
--radius-selector: 1rem;
--radius-field: 0.5rem;
--radius-box: 1rem;
--size-selector: 0.25rem;
--size-field: 0.25rem;
--border: 1px;
--depth: 0;
--noise: 0;
}
[data-theme="winter"] {
color-scheme: light;
--color-base-100: oklch(100% 0 0);
--color-base-200: oklch(97.466% 0.011 259.822);
--color-base-300: oklch(93.268% 0.016 262.751);
--color-base-content: oklch(41.886% 0.053 255.824);
--color-primary: oklch(56.86% 0.255 257.57);
--color-primary-content: oklch(91.372% 0.051 257.57);
--color-secondary: oklch(42.551% 0.161 282.339);
--color-secondary-content: oklch(88.51% 0.032 282.339);
--color-accent: oklch(59.939% 0.191 335.171);
--color-accent-content: oklch(11.988% 0.038 335.171);
--color-neutral: oklch(19.616% 0.063 257.651);
--color-neutral-content: oklch(83.923% 0.012 257.651);
--color-info: oklch(88.127% 0.085 214.515);
--color-info-content: oklch(17.625% 0.017 214.515);
--color-success: oklch(80.494% 0.077 197.823);
--color-success-content: oklch(16.098% 0.015 197.823);
--color-warning: oklch(89.172% 0.045 71.47);
--color-warning-content: oklch(17.834% 0.009 71.47);
--color-error: oklch(73.092% 0.11 20.076);
--color-error-content: oklch(14.618% 0.022 20.076);
--radius-selector: 1rem;
--radius-field: 0.5rem;
--radius-box: 1rem;
--size-selector: 0.25rem;
--size-field: 0.25rem;
--border: 1px;
--depth: 0;
--noise: 0;
}
""")

page_hdrs = daisy_hdrs + (THEME_SCRIPT, MODERN_STYLE, THEME_STYLE,
    Script(src="https://unpkg.com/lucide@latest"),
    Script("document.addEventListener('DOMContentLoaded',()=>{if(window.lucide)lucide.createIcons()});document.addEventListener('htmx:afterSwap',()=>{if(window.lucide)lucide.createIcons()});"),
)


# ── UI helper components ──────────────────────────────────────────────
def page_header(title, subtitle: str = "", back: str = "", actions: list | None = None):
    """Consistent page header with optional breadcrumb back link and action buttons."""
    children = []
    if back:
        children.append(A(icn("arrow-left", "w-4 h-4"), Span(f" {back}"), href=back, cls="text-sm text-base-content/60 hover:text-primary mb-2 inline-flex items-center gap-1 no-underline"))
    title_el = H1(*title, cls="text-2xl font-bold") if isinstance(title, (list, tuple)) else H1(title, cls="text-2xl font-bold")
    children.append(Div(cls="page-header-row")(
        Div(cls="grow")(
            title_el,
            P(subtitle, cls="subtitle") if subtitle else "",
        ),
        Div(cls="page-header actions")(*actions) if actions else "",
    ))
    return Div(cls="page-header page-fade")(*children)


def stat_card(label: str, value, delta: str = "", delta_positive: bool = True, icon=None, href: str = "", accent: str = "", **kw):
    """SEMrush-style stat card with label, value, optional delta, icon, and colored top border accent."""
    extra_cls = kw.pop("cls", "")
    inner = Div(
        Div(cls="flex items-center gap-3")(
            Span(icon, cls="text-lg") if icon and isinstance(icon, str) else icon or "",
            Div(cls="min-w-0 flex-1")(
                Span(label, cls="label"),
                Div(str(value), cls="value"),
                Span(delta, cls=f"delta {'pos' if delta_positive else 'neg'}") if delta else "",
            ),
        ),
    )
    cls_suffix = f" stat-card-accent-{accent}" if accent else ""
    full_cls = f"stat-card no-underline{cls_suffix} {extra_cls}".strip() if href else f"stat-card{cls_suffix} {extra_cls}".strip()
    if href:
        return A(inner, href=href, cls=full_cls, **kw)
    return Div(cls=full_cls, **kw)(inner)


def empty_state(icon, title: str, description: str, cta_text: str = "", cta_href: str = ""):
    """Friendly empty state with icon, title, description, and optional CTA button."""
    return Div(cls="empty-state")(
        Div(icon, cls="icon") if isinstance(icon, str) else Div(icon, cls="icon"),
        H3(title),
        P(description),
        A(cta_text, href=cta_href, cls="btn btn-primary btn-sm") if cta_text and cta_href else "",
    )


def hint_box(text, icon=None):
    """A subtle info/hint callout for helpful context."""
    icon_el = Span(icon, cls="hint-icon") if isinstance(icon, str) else icon or icn("lightbulb")
    if isinstance(text, str):
        return Div(cls="hint")(
            icon_el,
            Span(text),
        )
    return Div(cls="hint")(
        icon_el,
        Div(*text) if isinstance(text, list) else text,
    )


def icn(name: str, cls: str = "w-5 h-5"):
    """Lucide icon component."""
    return I(cls=cls, **{"data-lucide": name})


def section(title: str, subtitle: str = "", *children):
    """A content section with title and optional subtitle."""
    return Div(cls="section mb-6")(
        H2(title, cls="section-title") if title else "",
        P(subtitle, cls="section-subtitle") if subtitle else "",
        *children,
    )


def status_badge(status: str, size: str = "sm"):
    """Colored status badge for published/draft/active/etc."""
    s = status.upper()
    color_map = {
        "PUBLISHED": "badge-soft-success", "ACTIVE": "badge-soft-success", "PUBLISH": "badge-soft-success",
        "DRAFT": "badge-soft-warning", "PENDING": "badge-soft-warning", "ARCHIVED": "badge-soft-info",
        "ERROR": "badge-soft-error", "FAILED": "badge-soft-error",
    }
    color = color_map.get(s, "badge-soft")
    return Span(status, cls=f"badge {color} badge-{size}")


def loading_indicator(text: str = "Loading..."):
    """Standard HTMX loading indicator."""
    return Span(cls="htmx-indicator inline-flex items-center gap-2 text-sm text-base-content/60")(
        Span(cls="loading loading-spinner loading-xs"),
        Span(text),
    )


def toast(message: str, kind: str = "info"):
    """A small dismissable toast notification (rendered inline)."""
    icon_map = {"success": "check-circle", "error": "x-circle", "warning": "alert-triangle", "info": "info"}
    color_map = {"success": "alert-success", "error": "alert-error", "warning": "alert-warning", "info": "alert-info"}
    return Div(cls=f"alert {color_map.get(kind, 'alert-info')} mb-4")(
        icn(icon_map.get(kind, "info"), "w-5 h-5 shrink-0"),
        Span(message),
    )


def _sidebar(req=None):
    with get_session() as session:
        site_count = len(session.exec(select(Website)).all())
        store_count = len(session.exec(select(WuiltStore)).all())

    path = req.url.path if req else "/"

    def nav_item(href: str, icon: str, label: str, badge: str = ""):
        is_active = path.rstrip("/") == href.rstrip("/") or (href != "/" and path.startswith(href))
        active_cls = " active" if is_active else ""
        badge_el = Span(badge, cls="badge badge-soft badge-sm shrink-0") if badge else ""
        return A(
            icn(icon, cls="nav-icon w-5 h-5"),
            Span(label, cls="nav-label"),
            badge_el,
            href=href,
            cls=active_cls,
        )

    return Aside(cls="w-64 min-h-full bg-base-200 flex flex-col z-10")(
        Div(cls="px-5 pt-5 pb-3")(
            A(href="/", cls="flex items-center gap-2.5 no-underline group")(
                Div(cls="w-8 h-8 rounded-lg bg-primary/10 flex items-center justify-center text-lg group-hover:bg-primary/20 transition-colors")(icn("binoculars", "w-5 h-5 text-primary")),
                Div()(
                    Div("SEO Otter", cls="font-bold text-sm leading-tight"),
                    Div("SEO made simple", cls="text-[10px] text-base-content/40"),
                ),
            ),
        ),
        Nav(cls="sidebar-nav px-3 flex flex-col gap-0.5 grow")(
            Div(cls="nav-section")("Workspace"),
            nav_item("/", "layout-dashboard", "Dashboard", str(site_count) if site_count else ""),
            Div(cls="nav-section mt-4")("E-commerce"),
            nav_item("/wuILT", "store", "Wuilt Stores", str(store_count) if store_count else ""),
            Div(cls="nav-section mt-4")("System"),
            nav_item("/settings", "settings", "Settings"),
        ),
        Div(cls="p-3 text-[10px] text-base-content/25 text-center")(
            P("SEO Otter v0.0.1"),
        ),
    )


def _navbar():
    theme_icons = {"dim": "moon", "light": "sun", "dark": "moon", "coffee": "coffee", "night": "moon-star", "winter": "snowflake"}
    return Div(cls="navbar bg-base-100 px-4 h-14 min-h-14 border-b border-base-200/50")(
        Div(cls="navbar-start gap-2")(
            Label(for_="drawer-toggle", cls="btn btn-ghost btn-square btn-sm lg:hidden")(icn("menu", "w-5 h-5")),
        ),
        Div(cls="navbar-end gap-2")(
            Details(cls="dropdown dropdown-end")(
                Summary(cls="btn btn-ghost btn-sm gap-1.5 rounded-lg")(
                    icn("palette", "w-4 h-4"),
                    Span("Theme", cls="text-xs hidden sm:inline text-base-content/60"),
                ),
                Ul(cls="dropdown-content menu bg-base-100 rounded-xl z-[1] p-1.5 min-w-36")(
                    Li(P("Color theme", cls="text-[11px] text-base-content/40 px-3 py-1.5 font-medium")),
                    *[Li(Button(
                        Span(icn(theme_icons.get(t, "circle"), "w-4 h-4"), f" {t.title()}"),
                        cls="theme-btn w-full text-xs justify-start rounded-lg px-3 py-1.5 hover:bg-base-200 transition-colors", data_theme=t,
                        onclick=f"setTheme('{t}')",
                    )) for t in THEMES],
                ),
            ),
        ),
    )


def _body_wrap(content, req):
    return Div(cls="min-h-screen bg-base-200 text-base-content antialiased")(
        Div(cls="drawer lg:drawer-open")(
            Input(type="checkbox", id="drawer-toggle", cls="drawer-toggle"),
            Div(cls="drawer-content flex flex-col min-h-screen")(
                _navbar(),
                Div(id="page-content", cls="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6")(
                    *content,
                ),
                Footer(cls="footer footer-center bg-transparent p-4 text-xs text-base-content/30")(
                    Span("SEO Otter — GSC Intelligence"),
                ),
            ),
            Div(cls="drawer-side z-30")(
                Label(for_="drawer-toggle", cls="drawer-overlay"),
                _sidebar(req=req),
            ),
        ),
        Dialog(id="ignore-modal", cls="modal")(
            Div(cls="modal-box max-w-lg")(
                Div(cls="flex justify-end")(
                    Form(method="dialog")(Button(icn("x", "w-4 h-4"), cls="btn btn-sm btn-circle btn-ghost")),
                ),
                Div(id="ignore-modal-content")(
                    Div(id="detect-spinner", cls="htmx-indicator text-center py-8")(
                        Span(cls="loading loading-spinner loading-lg text-primary"),
                        P("Analyzing queries with AI...", cls="text-sm text-base-content/50 mt-2"),
                    ),
                ),
            ),
            Form(method="dialog", cls="modal-backdrop")(Button("close")),
            Script("var m=document.getElementById('ignore-modal');document.body.addEventListener('htmx:beforeRequest',e=>{if(e.detail.requestConfig.path.includes('detect_ignored'))m.showModal()});m.addEventListener('htmx:afterSettle',e=>{if(e.detail.target.id==='ignore-modal-content')m.showModal()})"),
        ),
    )


app, rt = fast_app(
    hdrs=page_hdrs,
    body_wrap=_body_wrap,
    pico=False,
)


def _run_sync(id: int, site_url: str, days: int):
    with get_session() as session:
        secrets = CONFIG_DIR / "client_secrets.json"
        auth = GSCAuth(secrets_file=str(secrets))
        try:
            auth.get_credentials()
        except ValueError:
            _sync_progress[id] = {"status": "error", "msg": "GSC not authenticated"}
            return
        start_date, end_date = get_date_range("last_days", days=days)
        dates = get_missing_dates(session, site_url, start_date, end_date)
        total = len(dates)
        if total == 0:
            _sync_progress[id] = {"status": "done", "days": 0, "records": 0}
            return
        _sync_progress[id] = {"status": "running", "total": total, "done": 0, "records": 0}
        for date in dates:
            count = store_single_date(session, auth, site_url, date)
            _sync_progress[id].update(done=_sync_progress[id]["done"] + 1, records=_sync_progress[id]["records"] + count)
            time.sleep(1)
        p = _sync_progress[id]
        _sync_progress[id] = {"status": "done", "days": p["done"], "records": p["records"]}


def _run_index_check(id: int, site_url: str, sitemap_url: str):
    try:
        urls = fetch_sitemap_urls(sitemap_url)
    except Exception as e:
        _index_check_progress[id] = {"status": "error", "msg": str(e)}
        return
    total = len(urls)
    if total == 0:
        _index_check_progress[id] = {"status": "done", "total": 0, "successful": 0, "failed": 0}
        return
    _index_check_progress[id] = {"status": "running", "total": total, "done": 0, "successful": 0, "failed": 0}
    secrets = CONFIG_DIR / "client_secrets.json"
    auth = GSCAuth(secrets_file=str(secrets))
    try:
        auth.get_credentials()
    except ValueError:
        _index_check_progress[id] = {"status": "error", "msg": "GSC not authenticated"}
        return
    with get_session() as session:
        for i, url in enumerate(urls, 1):
            try:
                store_index_status(session, auth, site_url, url)
                _index_check_progress[id]["successful"] += 1
            except Exception:
                _index_check_progress[id]["failed"] += 1
            _index_check_progress[id]["done"] = i
            time.sleep(1)
    p = _index_check_progress[id]
    _index_check_progress[id] = {"status": "done", "total": total, "successful": p["successful"], "failed": p["failed"]}


def render_nav_cards(id: int):
    items = [
        (report, "SEO Report", "Full site audit", icn("clipboard-list", "w-5 h-5"), True),
        (keywords, "Keywords", "Search queries & trends", icn("key", "w-5 h-5"), True),
        (top_pages, "Top Pages", "Pages ranked by metrics", icn("file-text", "w-5 h-5"), True),
        (wins, "Wins", "Opportunities to capture", icn("trophy", "w-5 h-5"), True),
        (index_status, "Index Status", "Coverage & errors", icn("search", "w-5 h-5"), True),
        (canb, "Cannibalization", "Duplicate content", icn("link", "w-5 h-5"), False),
        (schema_check, "Schema Check", "Structured data", icn("check-circle", "w-5 h-5"), False),
        (faq, "FAQ", "Schema questions", icn("help-circle", "w-5 h-5"), False),
        (serpwatcher, "SERPWatcher", "Tracked keywords", icn("bar-chart-3", "w-5 h-5"), False),
        (countries, "Countries", "Geo breakdown", icn("globe", "w-5 h-5"), False),
        (articles, "Articles", "SEO inference & metadata", icn("edit", "w-5 h-5"), False),
        (pagespeed, "PageSpeed", "Performance scores", icn("zap", "w-5 h-5"), False),
        (backlinks_suggest, "Backlinks", "Semantic backlink suggestions", icn("link-2", "w-5 h-5"), False),
    ]
    return Div(cls="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-3")(
        *[A(
            Div(cls="flex flex-col gap-1.5")(
                Div(cls="flex items-center justify-between")(
                    icon,
                    icn("arrow-right", "w-3 h-3 text-base-content/15 group-hover:text-primary transition-colors"),
                ),
                Div(label, cls="font-medium text-sm"),
                P(desc, cls="text-[11px] text-base-content/45 leading-snug"),
            ),
            href=route.to(id=id),
            cls="nav-tool-card group",
        ) for route, label, desc, icon, _primary in items]
    )


SITE_TYPE_ICONS = {"quarto": "📘", "astro": "🚀", "hugo": "⚡", "wordpress": "🔵", "other": "🌐"}

FAVICON_CACHE = Path.home() / ".config" / "seootter" / "favicons"

def _favicon_url(domain: str, size: int = 32) -> str:
    return f"https://www.google.com/s2/favicons?domain={domain}&sz={size}&default=emoji"

def render_site_card(w):
    domain = w.url.replace("https://", "").replace("http://", "").rstrip("/")
    fallback_emoji = SITE_TYPE_ICONS.get(w.site_type or "other", "🌐")
    site_type = (w.site_type or "other").title()
    return A(
        Div(cls="flex flex-col gap-3")(
            Div(cls="flex items-start justify-between")(
                Div(cls="flex items-center gap-3 min-w-0")(
                    Div(cls="w-10 h-10 rounded-xl bg-base-200 flex items-center justify-center shrink-0 overflow-hidden")(
                        Img(src=_favicon_url(domain), alt="", cls="w-5 h-5",
                            loading="lazy", style="display:block",
                            onerror=f"this.style.display='none';this.nextElementSibling.style.display='block'"),
                        Span(fallback_emoji, cls="text-base", style="display:none"),
                    ),
                    Div(cls="min-w-0")(
                        H3(w.name or domain, cls="font-semibold text-sm truncate"),
                        P(domain, cls="text-[12px] text-base-content/45 truncate"),
                    ),
                ),
                Span(cls=f"badge badge-soft badge-sm shrink-0 text-[11px]")(site_type),
            ),
            P(w.desc, cls="text-[13px] text-base-content/55 leading-snug line-clamp-2") if w.desc else "",
            Div(cls="flex items-center gap-2 text-[11px] text-base-content/35")(
                Span(w.lang.upper()),
                Span("·"),
                Span(f"ID {w.id}"),
            ),
        ),
        href=site.to(id=w.id),
        cls="site-card",
    )


def render_add_form():
    return Div(cls="bg-base-100 rounded-xl p-5 shadow-sm")(
        Div(cls="flex items-center gap-3 mb-4")(
            icn("plus-circle", "w-6 h-6 text-primary"),
            Div()(
                H3("Add a new website", cls="font-semibold text-sm"),
                P("Track GSC data and SEO performance", cls="text-xs text-base-content/50"),
            ),
        ),
        Form(
            Div(cls="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4")(
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("URL *"),
                    Input(name="url", placeholder="https://example.com", required=True, cls="input w-full"),
                    P("Full URL of your site", cls="text-[11px] text-base-content/45 mt-0.5")),
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("Name *"),
                    Input(name="name", placeholder="My Site", required=True, cls="input w-full"),
                    P("A friendly name", cls="text-[11px] text-base-content/45 mt-0.5")),
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("Site Type *"),
                    Select(
                        Option("Quarto", value="quarto", selected=True),
                        Option("Astro", value="astro"),
                        Option("Hugo", value="hugo"),
                        Option("WordPress", value="wordpress"),
                        name="site_type", required=True, cls="select w-full"),
                    P("Content mapping mode", cls="text-[11px] text-base-content/45 mt-0.5")),
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("Description"),
                    Input(name="desc", placeholder="Optional description", cls="input w-full")),
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("Language"),
                    Select(
                        Option("English (en)", value="en", selected=True),
                        Option("Arabic (ar)", value="ar"),
                        Option("French (fr)", value="fr"),
                        Option("Spanish (es)", value="es"),
                        Option("German (de)", value="de"),
                        name="lang", cls="select w-full"),
                    P("Two-letter code", cls="text-[11px] text-base-content/45 mt-0.5")),
                Fieldset(FieldsetLegend(cls="text-[11px] font-medium")("Content Directory"),
                    Input(name="content_dir", placeholder="/path/to/content", cls="input w-full"),
                    P("For SEO reports", cls="text-[11px] text-base-content/45 mt-0.5")),
            ),
            Div(cls="mt-5 flex items-center justify-end gap-2")(
                Btn("Clear", cls="-ghost btn-sm", type="reset"),
                Btn("Add Website", cls="-primary btn-sm", type="submit"),
            ),
            action=add_website.to(), method="post",
        ),
    )


@rt
def index():
    with get_session() as session:
        websites = session.exec(select(Website)).all()
        stores = session.exec(select(WuiltStore)).all()
        total = len(websites)
        total_stores = len(stores)

        last_sync_date = None
        if websites:
            from sqlmodel import func as _func
            for w in websites:
                domain = w.url.replace("https://", "").replace("http://", "").rstrip("/")
                site_url = f"sc-domain:{domain}"
                d = session.exec(select(_func.max(GSCAnalytics.date)).where(GSCAnalytics.site_url == site_url)).first()
                if d:
                    if isinstance(d, str):
                        from datetime import datetime as _dt
                        try:
                            d = _dt.strptime(d, "%Y-%m-%d").date()
                        except (ValueError, TypeError):
                            d = None
                    if d and (last_sync_date is None or d > last_sync_date):
                        last_sync_date = d

        last_sync_str = last_sync_date.strftime("%b %d, %Y") if hasattr(last_sync_date, 'strftime') else "Never"

        return Titled("SEO Otter Dashboard",
            Div(cls="page-header page-fade")(
                Div(cls="flex items-center justify-between")(
                    Div()(
                        H1("Dashboard", cls="text-2xl font-bold"),
                        P("Monitor your sites' Google Search performance", cls="subtitle"),
                    ),
                ),
            ),
            Div(cls="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-8")(
                stat_card("Websites", total, icon=icn("globe")),
                stat_card("Wuilt Stores", total_stores, icon=icn("store")),
                stat_card("Latest data", last_sync_str, icon=icn("calendar")),
            ),
            Div(cls="flex items-center justify-between mb-4")(
                H2("Your Websites", cls="text-base font-semibold"),
                Span(f"{total} site{'s' if total != 1 else ''}", cls="badge badge-soft badge-sm"),
            ) if websites else "",
            Div(cls="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4")(
                *map(render_site_card, websites),
            ) if websites else Div(cls="mb-8")(
                empty_state(
                    icn("rocket"), "Welcome to SEO Otter",
                    "Add your first website below to start syncing Google Search Console data and unlock SEO insights. You can also manage Wuilt e-commerce stores from the sidebar.",
                ),
            ),
            Div(cls="mt-8")(
                hint_box([
                    Span(Strong("Tip: "), "Use the sidebar to navigate between your websites, Wuilt stores, and settings. Each site dashboard has tools for keywords, wins, content analysis, and more.", cls=""),
                ], icon=icn("lightbulb")),
            ) if websites else "",
            Div(cls="mt-8")(
                H2("Add a New Website", cls="text-base font-semibold mb-4"),
                render_add_form(),
            ) if not websites else Div(cls="mt-6")(
                render_add_form(),
            ),
        )


@rt
def add_website(url: str, name: str, site_type: str, desc: str = "", lang: str = "en", content_dir: str = ""):
    with get_session() as session:
        add_or_update_website(session, url=url, name=name, site_type=site_type, desc=desc, lang=lang, content_dir=content_dir)
    return RedirectResponse("/", status_code=303)


@rt
def delete_website(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if website:
            session.delete(website)
            session.commit()
    return RedirectResponse("/", status_code=303)


@rt("/site/{id}")
def site_redirect(id: int):
    return RedirectResponse(site.to(id=id), status_code=301)


def render_sync_progress(id: int):
    prog = _sync_progress.get(id)
    if not prog:
        return P("No sync in progress", cls="text-sm")
    if prog["status"] == "running":
        pct = int(prog["done"] / prog["total"] * 100)
        return Div(
            Progress(cls="-primary w-full", value=str(pct), max="100"),
            Span(f"Synced {prog['done']}/{prog['total']} dates ({pct}%)", cls="text-sm"),
            hx_get=sync_progress.to(id=id),
            hx_trigger="every 2s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "done":
        return Div(
            Progress(cls="-success w-full", value="100", max="100"),
            Span(f"Synced {prog['days']} days, {prog['records']} records. ", cls="text-sm text-success"),
            Link("Refresh", href=site.to(id=id), cls="-primary ml-2"),
        )
    if prog["status"] == "error":
        return Alert(Span(prog["msg"]), cls="-error")


@rt
def sync_start(id: int, days: int = 90):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
    _sync_progress[id] = {"status": "running"}
    Thread(target=_run_sync, args=(id, site_url, days), daemon=True).start()
    return Div(
        Progress(cls="-primary w-full", value="0", max="100"),
        Span("Starting sync...", cls="text-sm"),
        hx_get=sync_progress.to(id=id),
        hx_trigger="every 2s",
        hx_target="this",
        hx_swap="outerHTML",
    )


@rt
def sync_progress(id: int):
    return render_sync_progress(id)


# ── SEMrush-style site dashboard helpers ──────────────────────────
def _site_metrics_previous(session, site_url, days=30):
    from seootter.keyword_ranking import get_previous_period
    from seootter.gsc_client import fetch_property_totals
    start, end = get_date_range("last_days", days=days)
    prev_start, prev_end = get_previous_period(start, end)
    totals = fetch_property_totals(GSCAuth(), site_url, prev_start, prev_end)
    return {**totals, "avg_position": round(totals["avg_position"], 1),
            "avg_ctr": round(totals["avg_ctr"] * 100, 2)}

def _rising_declining_keywords(session, site_url, days=30, limit=5):
    trends = detect_query_trends(session, site_url, days=days, limit=100)
    return {
        "rising": [t for t in trends if t["trend"] == "rising"][:limit],
        "declining": [t for t in trends if t["trend"] == "declining"][:limit],
    }

def _render_trend_item(t, direction, site_id, days=30):
    is_rising = direction == "rising"
    arrow = "▲" if is_rising else "▼"
    color = "text-success" if is_rising else "text-error"
    change = t.get("position_change", 0)
    change_str = f"{abs(change):.1f}" if change else "0"
    detail_id = f"td-{abs(hash(t['query'])) % 1000000}"
    return Div(cls="border-b border-base-200 last:border-b-0")(
        Div(cls="flex items-center justify-between py-2 px-3 rounded-lg hover:bg-base-200 transition-colors")(
            Div(cls="flex items-center gap-2 min-w-0")(
                Span(f"{arrow}", cls=f"{color} text-xs"),
                Span(t["query"], cls="truncate text-sm font-medium link link-hover cursor-pointer",
                     hx_get=keyword_pages.to(id=site_id, query=t["query"], days=days),
                     hx_target=f"#{detail_id}",
                     hx_swap="innerHTML",
                     hx_indicator=f"#{detail_id}-spinner"),
            ),
            Span(cls=f"text-xs {color} shrink-0")(
                Span(f"{change_str} pos"),
                Span(f" · {t.get('recent_impressions', 0):,} impr"),
            ),
        ),
        Div(id=detail_id, cls=""),
        Div(id=f"{detail_id}-spinner", cls="htmx-indicator text-xs text-base-content/40 px-3 pb-2 inline-flex items-center gap-1")(
            Span(cls="loading loading-spinner loading-xs"),
            "Loading pages...",
        ),
    )

def _health_score(report_data, website_id, not_indexed_count=0, cannib_count=0):
    total_pages = report_data.get("total_pages", 0)
    if not total_pages:
        return empty_state(icn("activity"), "No health data", "Run a report to see your site health score.", cta_text="Run Report", cta_href=report.to(id=website_id))
    n = max(total_pages, 1)
    summary = report_data.get("summary", {})
    pages_with_issues = summary.get("pages_with_issues", 0)
    dup_titles = summary.get("duplicate_titles_count", 0)
    dup_descs = summary.get("duplicate_descriptions_count", 0)
    score = 100
    issue_pct = pages_with_issues / n
    score -= min(int(issue_pct * 25), 25)
    score -= min(int(dup_titles / n * 15), 15)
    score -= min(int(dup_descs / n * 15), 15)
    score -= min(int(not_indexed_count / n * 20), 20)
    score -= min(cannib_count * 3, 15)
    score = max(0, min(100, int(score)))
    if score >= 80:
        badge_text = "Good"; badge_cls = "badge-success"
    elif score >= 50:
        badge_text = "Fair"; badge_cls = "badge-warning"
    else:
        badge_text = "Needs Work"; badge_cls = "badge-error"
    return Div(cls="section flex flex-col items-center gap-3 py-6")(
        Div(cls="radial-progress text-primary", style=f"--value:{score};--size:8rem;--thickness:6px;",
            role="progressbar", aria_valuenow=score)(
            Span(f"{score}", cls="text-3xl font-bold"),
        ),
        Span(badge_text, cls=f"badge {badge_cls} badge-lg"),
        P(f"{pages_with_issues}/{total_pages} pages have issues", cls="text-sm text-base-content/60 text-center"),
        A("View full report →", href=report.to(id=website_id), cls="link link-primary text-sm"),
    )

def _critical_alerts(report_data, website_id, not_indexed_count, cannib_count):
    summary = report_data.get("summary", {})
    total_issues = summary.get("total_issues", 0)
    pages_with_issues = summary.get("pages_with_issues", 0)
    dup_titles = summary.get("duplicate_titles_count", 0)
    dup_descs = summary.get("duplicate_descriptions_count", 0)
    missing_desc_count = 0
    for pr in report_data.get("page_reports", []):
        if pr.get("description_check", {}).get("status") == "missing":
            missing_desc_count += 1
    alerts = []
    if total_issues:
        alerts.append(("alert-error", "alert-triangle", f"{total_issues} issues across {pages_with_issues} pages", report.to(id=website_id)))
    if not_indexed_count:
        alerts.append(("alert-error", "search", f"{not_indexed_count} pages not indexed", index_status.to(id=website_id)))
    if cannib_count:
        alerts.append(("alert-warning", "link", f"Cannibalization detected on {cannib_count} keyword groups", canb.to(id=website_id)))
    if missing_desc_count:
        alerts.append(("alert-warning", "edit", f"{missing_desc_count} pages missing meta descriptions", report.to(id=website_id)))
    if dup_titles:
        alerts.append(("alert-warning", "file-text", f"{dup_titles} duplicate title tags", report.to(id=website_id)))
    if dup_descs:
        alerts.append(("alert-info", "file", f"{dup_descs} duplicate meta descriptions", report.to(id=website_id)))
    if not alerts:
        return Div(cls="section")(
            Div(cls="flex items-center gap-2 justify-center py-4")(
                icn("check-circle", "w-5 h-5 text-success"),
                Span("No critical issues detected", cls="text-success font-medium"),
            ),
        )
    return Div(cls="flex flex-col gap-2")(
        *[Div(cls=f"alert-card {cls} flex items-center gap-3")(
            icn(icon, "w-5 h-5"),
            Span(text, cls="text-sm flex-1"),
            A("Fix →", href=href, cls="link link-hover text-sm font-medium shrink-0"),
        ) for cls, icon, text, href in alerts],
    )


@rt
def site(id: int, days: int = 30):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))

        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"

        metrics = get_site_metrics(session, site_url, days=days)
        prev_metrics = _site_metrics_previous(session, site_url, days=days)

        trends = _rising_declining_keywords(session, site_url, days=days)
        rising = trends.get("rising", [])
        declining = trends.get("declining", [])

        report_data = _load_cached_report(id)

        not_indexed_count = 0
        cannib_count = 0
        if report_data:
            try:
                all_status = get_index_status(session, site_url)
                not_indexed_count = len([p for p in all_status if p.verdict != "PASS"])
            except Exception:
                pass
            try:
                start, end = get_date_range("last_days", days=days)
                cannib = find_cannibalized(session, id, site_url, start, end)
                cannib_count = len(cannib.get("exact_matches", [])) + len(cannib.get("gsc_matches", []))
            except Exception:
                pass

        delete_modal_id = f"delete-modal-{id}"

        def _delta(current, previous, is_position=False):
            if previous == 0:
                return "", True
            diff = current - previous
            if is_position:
                return f"{'+' if diff > 0 else ''}{diff:.1f}", diff <= 0
            return f"{'+' if diff > 0 else ''}{diff:,.0f}", diff >= 0

        clicks_delta, clicks_pos = _delta(metrics["clicks"], prev_metrics["clicks"])
        impr_delta, impr_pos = _delta(metrics["impressions"], prev_metrics["impressions"])
        pos_delta, pos_pos = _delta(metrics["avg_position"], prev_metrics["avg_position"], is_position=True)
        ctr_diff = metrics["avg_ctr"] - prev_metrics["avg_ctr"]
        ctr_delta = f"{'+' if ctr_diff >= 0 else ''}{ctr_diff:.2f}pp" if prev_metrics["avg_ctr"] else ""
        ctr_pos = ctr_diff >= 0

        return Title(website.name), Main(cls="container")(
            Div(cls="page-header page-fade")(
                Div(cls="page-header-row")(
                    Div(cls="flex items-center gap-3 grow min-w-0")(
                        Img(src=_favicon_url(domain, 48), alt="", cls="w-12 h-12 rounded-lg bg-base-200 p-1 hidden sm:block",
                            loading="lazy",
                            onerror=f"this.style.display='none'"),
                        Div(cls="min-w-0")(
                            H1(website.name, cls="text-2xl font-bold truncate"),
                            P(website.url, cls="text-sm text-base-content/50 truncate"),
                        ),
                    ),
                    Div(cls="page-header actions flex-wrap")(
                        Div(cls="join")(
                            *[A(dl, href=site.to(id=id, days=d), cls="join-item btn btn-xs" + (" btn-primary" if d == days else "")) for d, dl in [(7, "7d"), (30, "30d"), (90, "90d")]],
                        ),
                        Button(icn("trash-2", "w-4 h-4"), " Delete", cls="btn btn-soft btn-error btn-sm",
                               onclick=f"document.getElementById('{delete_modal_id}').showModal()"),
                        Div(id="sync-btn-area")(
                            Btn(icn("refresh-cw", "w-4 h-4"), " Sync Data",
                                cls="btn-outline btn-primary btn-sm",
                                hx_post=sync_start.to(id=id),
                                hx_target="#sync-btn-area",
                                hx_swap="outerHTML",
                            ),
                        ),
                    ),
                ),
            ),
            Dialog(id=delete_modal_id, cls="modal")(
                Div(cls="modal-box")(
                    Div(cls="flex items-center gap-3 mb-3")(
                        icn("alert-triangle", "w-6 h-6 text-warning"),
                        H3("Delete this website?", cls="font-bold text-lg"),
                    ),
                    P(f"This will permanently delete ", Span(website.name, cls="font-semibold"), " and all of its associated data including GSC analytics, tracked keywords, and SEO reports. This action cannot be undone.", cls="text-base-content/60 mb-6"),
                    Div(cls="modal-action")(
                        Form(method="dialog")(Button("Cancel", cls="btn btn-ghost")),
                        Form(method="post", action=delete_website.to(), cls="inline")(
                            Input(type="hidden", name="id", value=str(id)),
                            Button("Yes, delete forever", cls="btn btn-error", type="submit"),
                        ),
                    ),
                ),
                Form(method="dialog", cls="modal-backdrop")(Button("close")),
            ),
            Div(cls="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-6")(
                Div(cls="lg:col-span-1")(
                    _health_score(report_data, id, not_indexed_count, cannib_count) if report_data else empty_state(icn("activity"), "No health data", "Run a report to see your site health score.", cta_text="Run Report", cta_href=report.to(id=id)),
                ),
                Div(cls="lg:col-span-2")(
                    _critical_alerts(report_data, id, not_indexed_count, cannib_count) if report_data else empty_state(icn("bell"), "No alerts", "Run a report to detect critical issues.", cta_text="Run Report", cta_href=report.to(id=id)),
                ),
            ),
            Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6")(
                stat_card("Total Clicks", f"{metrics['clicks']:,}", delta=clicks_delta, delta_positive=clicks_pos, icon=icn("mouse-pointer-click")),
                stat_card("Impressions", f"{metrics['impressions']:,}", delta=impr_delta, delta_positive=impr_pos, icon=icn("eye")),
                stat_card("Avg Position", f"{metrics['avg_position']:.1f}", delta=pos_delta, delta_positive=pos_pos, icon=icn("target")),
                stat_card("CTR", f"{metrics['avg_ctr']:.2f}%", delta=ctr_delta, delta_positive=ctr_pos, icon=icn("trending-up")),
            ),
            Div(cls="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-6")(
                Div(cls="section")(
                    H2(icn("trending-up", "w-5 h-5 inline"), " Rising Keywords", cls="section-title mb-3"),
                    P("Queries with improving position and growing impressions", cls="section-subtitle"),
                    Div(cls="space-y-1")(
                        *[_render_trend_item(t, "rising", id, days) for t in rising],
                    ) if rising else P("Not enough data yet.", cls="text-sm text-base-content/50 italic py-4"),
                ),
                Div(cls="section")(
                    H2(icn("trending-down", "w-5 h-5 inline"), " Declining Keywords", cls="section-title mb-3"),
                    P("Queries losing impressions or position", cls="section-subtitle"),
                    Div(cls="space-y-1")(
                        *[_render_trend_item(t, "declining", id, days) for t in declining],
                    ) if declining else P("Not enough data yet.", cls="text-sm text-base-content/50 italic py-4"),
                ),
            ),
            Div(cls="section mb-6")(
                Div(cls="flex items-center justify-between mb-4")(
                    Div()(
                        H2("Site Tools", cls="section-title"),
                        P("Explore SEO insights for this website", cls="section-subtitle"),
                    ),
                ),
                render_nav_cards(id),
            ),
        ),


def get_site_metrics(session, site_url, days=30):
    start, end = get_date_range("last_days", days=days)
    from seootter.gsc_client import fetch_property_totals
    totals = fetch_property_totals(GSCAuth(), site_url, start, end)
    return {**totals, "avg_position": round(totals["avg_position"], 1),
            "avg_ctr": round(totals["avg_ctr"] * 100, 2)}


METRIC_ICONS = {
    "clicks": "mouse-pointer-click",
    "impressions": "eye",
    "avg_position": "target",
    "avg_ctr": "trending-up",
}

def render_metrics(metrics, session=None, site_url=None):
    items = [
        ("clicks", f"{metrics['clicks']:,}", "Clicks (30d)", icn("mouse-pointer-click")),
        ("impressions", f"{metrics['impressions']:,}", "Impressions (30d)", icn("eye")),
        ("avg_position", f"{metrics['avg_position']:.1f}", "Avg Position", icn("target")),
        ("avg_ctr", f"{metrics['avg_ctr']:.1f}%", "Avg CTR", icn("trending-up")),
    ]
    has_data = metrics['clicks'] > 0 or metrics['impressions'] > 0
    return Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4")(
        *[stat_card(label, value, icon=icon) for key, value, label, icon in items],
    ) if has_data else Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4")(
        *[stat_card(label, value, icon=icon) for key, value, label, icon in items],
    )


def render_top_pages_table(rows):
    if not rows:
        return P("No page data available.", cls="text-sm text-base-content/50 italic")
    return Div(cls="overflow-x-auto")(
        Table(cls="table table-zebra table-hover")(
            Thead(Tr(
                Th("#", cls="w-8"),
                Th("Page"),
                Th("Clicks", cls="text-right"),
                Th("Impr", cls="text-right"),
                Th("Pos", cls="text-right"),
                Th("CTR", cls="text-right"),
            )),
            Tbody(*[
                Tr(
                    Td(Span(str(i + 1), cls="text-base-content/40 text-xs"), cls="font-mono"),
                    Td(
                        A(r["page"], href=r["page"], target="_blank", cls="link link-hover text-sm truncate inline-block max-w-md",
                          title=r["page"]),
                    ),
                    Td(f"{r['total_clicks']:,}", cls="text-right font-medium"),
                    Td(f"{r['total_impressions']:,}", cls="text-right text-base-content/70"),
                    Td(Span(f"{r['avg_position']:.1f}", cls="badge badge-ghost badge-sm"), cls="text-right"),
                    Td(Span(f"{r['avg_ctr'] * 100:.1f}%", cls=("text-success" if r['avg_ctr'] * 100 >= 5 else "text-base-content/70")), cls="text-right"),
                ) for i, r in enumerate(rows[:10])
            ]),
        ),
    )


SORT_OPTIONS = [
    ("clicks", "Most Clicks"),
    ("impressions", "Most Impressions"),
    ("ctr", "Best CTR"),
    ("position", "Best Position"),
]

DAYS_OPTIONS = [(7, "7 days"), (30, "30 days"), (90, "90 days"), (365, "1 year")]


def render_top_pages_filters(id: int, current_sort: str, current_days: int, current_country: str, countries: list[tuple[str, str]]):
    return Div(cls="flex flex-wrap items-center gap-2 mb-4")(
        Span("Sort:", cls="text-sm font-medium"),
        Div(cls="join")(
            *[A(label, href=top_pages.to(id=id, sort=key, days=current_days, country=current_country),
                cls="join-item btn btn-xs" + (" btn-primary" if key == current_sort else ""))
              for key, label in SORT_OPTIONS]
        ),
        Span("Period:", cls="text-sm font-medium ml-2"),
        Div(cls="join")(
            *[A(label, href=top_pages.to(id=id, sort=current_sort, days=d, country=current_country),
                cls="join-item btn btn-xs" + (" btn-primary" if d == current_days else ""))
              for d, label in DAYS_OPTIONS]
        ),
        Span("Country:", cls="text-sm font-medium ml-2"),
        Form(
            Input(name="id", value=str(id), type="hidden"),
            Input(name="sort", value=current_sort, type="hidden"),
            Input(name="days", value=str(current_days), type="hidden"),
            Select(
                *[Option(label, value=v, selected=(v == current_country)) for v, label in countries],
                name="country", cls="select select-sm w-44",
                onchange="this.form.submit()",
            ),
            action=top_pages.to(), method="get",
        ),
    )


def render_top_pages_full(rows):
    if not rows:
        return P("No top pages data")
    return Table(
        Thead(Tr(Th("#"), Th("Page"), Th("Clicks"), Th("Impr"), Th("Pos"), Th("CTR"))),
        Tbody(*[
            Tr(
                Td(str(i + 1)),
                Td(r["page"][:60] + "..." if len(r["page"]) > 60 else r["page"]),
                Td(f"{r['total_clicks']:,}"),
                Td(f"{r['total_impressions']:,}"),
                Td(f"{r['avg_position']:.1f}"),
                Td(f"{r['avg_ctr'] * 100:.1f}%"),
            ) for i, r in enumerate(rows[:50])
        ]),
        cls="-zebra",
    )


@rt
def top_pages(id: int, sort: str = "clicks", days: int = 30, country: str = "", export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        rows = get_top_pages(session, site_url, start, end, limit=200, country=country or None)

        key = {"clicks": "total_clicks", "impressions": "total_impressions",
               "ctr": "avg_ctr", "position": "avg_position"}.get(sort, "total_clicks")
        reverse = sort != "position"
        rows.sort(key=lambda r: r[key], reverse=reverse)

        if export:
            h = ["Page", "Clicks", "Impressions", "Position", "CTR"]
            d = [[r["page"], r["total_clicks"], r["total_impressions"],
                   round(r["avg_position"], 1), f"{r['avg_ctr']*100:.1f}%"] for r in rows[:50]]
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "top_pages", export)

        q = (
            select(GSCAnalytics.country, func.sum(GSCAnalytics.impressions).label("total"))
            .where(GSCAnalytics.site_url == site_url, GSCAnalytics.country != None)
            .group_by(GSCAnalytics.country)
            .order_by(func.sum(GSCAnalytics.impressions).desc())
            .limit(15)
        )
        countries = [("", "All Countries")]
        for r in session.exec(q):
            try:
                name = pycountry.countries.get(alpha_3=r.country.upper()).name
            except:
                name = r.country.upper()
            countries.append((r.country, name))

        # ── Stats ──
        total_pages = len(rows)
        total_clicks = sum(r["total_clicks"] for r in rows)
        total_impressions = sum(r["total_impressions"] for r in rows)
        avg_ctr = (total_clicks / total_impressions * 100) if total_impressions else 0

        # ── Article / keyword lookup ──
        articles = get_articles_by_website(session, id)
        url_to_article = {}
        for a in articles:
            if a.url:
                url_to_article[a.url.rstrip("/")] = a

        pages_no_keyword = [
            r for r in rows
            if r["page"].rstrip("/") not in url_to_article
            or not url_to_article[r["page"].rstrip("/")].focus_keyword
        ]
        low_ctr_pages = [r for r in rows if r["avg_ctr"] * 100 < 2]

    label = dict(SORT_OPTIONS).get(sort, "Top Pages")
    days_label = dict(DAYS_OPTIONS).get(days, f"{days} days")
    country_name = dict(countries).get(country, "All Countries")
    return Title(f"{label} - {website.name}"), Main(cls="container page-fade")(
        Div(cls="page-header")(
            Div(cls="page-header-row")(
                Div(cls="grow min-w-0")(
                    H1(label, cls="text-2xl font-bold truncate"),
                    P(f"{website.url} — {days_label}, {country_name}", cls="text-sm text-base-content/60"),
                ),
                Span(cls="grow"),
                Div(cls="dropdown dropdown-end")(
                    Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                    Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                        Li(A("CSV", href=top_pages.to(id=id, sort=sort, days=days, country=country, export="csv"))),
                        Li(A("Markdown", href=top_pages.to(id=id, sort=sort, days=days, country=country, export="md"))),
                    ),
                ),
            ),
        ),
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-6 inline-block"),
        Div(cls="stat-cards-grid mb-8")(
            stat_card("Pages tracked", f"{total_pages:,}", icon=icn("file-text"), accent="primary"),
            stat_card("Detail clicks", f"{total_clicks:,}", icon=icn("mouse-pointer-click"), accent="success"),
            stat_card("Detail impressions", f"{total_impressions:,}", icon=icn("eye"), accent="info"),
            stat_card("Weighted detail CTR", f"{avg_ctr:.1f}%",
                      delta="Query-detail cohort, not property totals", delta_positive=True,
                      icon=icn("trending-up"), accent="warning"),
            stat_card("No focus keyword", f"{len(pages_no_keyword)}/{total_pages}",
                      icon=icn("key"), accent="error"),
            stat_card("Low CTR", f"{len(low_ctr_pages)}/{total_pages}",
                      icon=icn("trending-down"), accent="error"),
        ),
        Div(cls="section mb-8")(
            Div(cls="flex items-center gap-2 mb-3")(
                icn("alert-triangle", "w-5 h-5"),
                H2("Pages Needing Attention", cls="section-title m-0"),
            ),
            P("Pages without a focus keyword, or with CTR below 2%", cls="section-subtitle"),
            Div(cls="grid grid-cols-1 md:grid-cols-2 gap-4")(
                Div(cls="stat-card")(
                    Div(cls="flex items-center justify-between mb-2")(
                        H3(icn("key", "w-4 h-4 inline"), " No Focus Keyword", cls="text-sm font-semibold m-0"),
                        Span(f"{len(pages_no_keyword)}", cls="badge badge-error badge-sm"),
                    ),
                    P("Set focus keywords to track content optimization per page", cls="text-xs text-base-content/60"),
                    Div(cls="mt-2 space-y-1")(
                        *[Div(cls="flex justify-between items-center text-xs py-0.5")(
                            A(r["page"].rsplit("/", 1)[-1][:35] or r["page"][:35],
                              href=article_detail.to(id=id, keyword="", url=r["page"]),
                              cls="link link-hover truncate"),
                            Span(f"{r['total_clicks']} clk", cls="text-base-content/40 shrink-0 ml-2"),
                        ) for r in pages_no_keyword[:8]]
                        + ([P(f"...and {len(pages_no_keyword)-8} more", cls="text-[10px] text-base-content/40")] if len(pages_no_keyword) > 8 else [])
                    ),
                ),
                Div(cls="stat-card")(
                    Div(cls="flex items-center justify-between mb-2")(
                        H3(icn("trending-down", "w-4 h-4 inline"), " Low CTR (< 2%)", cls="text-sm font-semibold m-0"),
                        Span(f"{len(low_ctr_pages)}", cls="badge badge-warning badge-sm"),
                    ),
                    P("Pages with high impressions but low click-through rate", cls="text-xs text-base-content/60"),
                    Div(cls="mt-2 space-y-1")(
                        *[Div(cls="flex justify-between items-center text-xs py-0.5")(
                            A(r["page"].rsplit("/", 1)[-1][:35] or r["page"][:35],
                              href=article_detail.to(id=id, keyword="", url=r["page"]),
                              cls="link link-hover truncate"),
                            Span(f"{r['avg_ctr']*100:.1f}%", cls=f"text-{'error' if r['avg_ctr']*100 < 1 else 'warning'} shrink-0 ml-2"),
                        ) for r in low_ctr_pages[:8]]
                        + ([P(f"...and {len(low_ctr_pages)-8} more", cls="text-[10px] text-base-content/40")] if len(low_ctr_pages) > 8 else [])
                    ),
                ),
            ),
            Div(cls="mt-4 text-xs text-base-content/40")(
                P(icn("lightbulb", "w-4 h-4 inline"), " Pages without a focus keyword appear under 'No Focus Keyword'. "
                  "Click a page to set one via the article detail view.", cls="m-0"),
            ) if pages_no_keyword else "",
        ),
        render_top_pages_filters(id, sort, days, country, countries),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra table-hover")(
                Thead(Tr(
                    Th("#", cls="w-8"),
                    Th("Page"),
                    Th("Clicks", cls="text-right"),
                    Th("Impr", cls="text-right"),
                    Th("Pos", cls="text-right"),
                    Th("CTR", cls="text-right"),
                    Th("Keyword", cls="text-center"),
                    Th("", cls="w-16"),
                )),
                Tbody(*[
                    (lambda r, article=url_to_article.get(r["page"].rstrip("/")):
                        Tr(
                            Td(Span(str(i + 1), cls="text-base-content/40 text-xs"), cls="font-mono"),
                            Td(
                                A(r["page"], href=r["page"], target="_blank", cls="link link-hover text-sm truncate inline-block max-w-xs",
                                  title=r["page"]),
                            ),
                            Td(f"{r['total_clicks']:,}", cls="text-right font-medium"),
                            Td(f"{r['total_impressions']:,}", cls="text-right text-base-content/70"),
                            Td(Span(f"{r['avg_position']:.1f}", cls="badge badge-ghost badge-sm"), cls="text-right"),
                            Td(Span(f"{r['avg_ctr'] * 100:.1f}%",
                                    cls=("text-success" if r['avg_ctr'] * 100 >= 5 else "text-base-content/70")), cls="text-right"),
                            Td(
                                Span(article.focus_keyword if article and article.focus_keyword else "—",
                                     cls=f"text-xs{' text-base-content/40' if not (article and article.focus_keyword) else ''}"),
                                cls="text-center max-w-20 truncate",
                            ),
                            Td(
                                A("▶", href=article_detail.to(
                                    id=id,
                                    keyword=article.focus_keyword if article and article.focus_keyword else "",
                                    url=r["page"],
                                ), cls="btn btn-ghost btn-xs", title="Analyze page"),
                            ),
                        )
                    )(r) for i, r in enumerate(rows[:50])
                ]),
            ),
        ),
    ),


INTENTS = ["", "informational", "navigational", "transactional", "commercial", "comparison"]
INTENT_LABELS = {"": "All", "informational": "Info", "navigational": "Nav", "transactional": "Trans",
                 "commercial": "Comm", "comparison": "Comp"}
INTENT_COLORS = {"informational": "badge-info", "navigational": "badge-accent",
                 "transactional": "badge-success", "commercial": "badge-warning", "comparison": "badge-primary"}
TREND_ICONS = {"rising": icn("trending-up", "w-4 h-4"), "declining": icn("trending-down", "w-4 h-4"), "stable": "→"}
TREND_COLORS = {"rising": "text-success", "declining": "text-error", "stable": "text-base-content/60"}


def render_keywords_filters(id: int, current_intent: str, green_only: bool, issues_only: bool,
                            current_days: int, current_country: str, countries: list[tuple[str, str]],
                            current_page_url: str = "", pages: list[dict] = None):
    def _hx(kwargs: dict) -> dict:
        return dict(
            hx_get=keywords_rows.to(id=id, **kwargs),
            hx_target="#keywords-section", hx_swap="outerHTML",
        )
    return Div(cls="flex flex-wrap items-center gap-2 mb-4")(
        Span("Intent:", cls="text-sm font-medium"),
        Div(cls="join")(
            *[A(INTENT_LABELS[k],
                **_hx(dict(intent=k, green_only=green_only, issues_only=issues_only, days=current_days, country=current_country, page_url=current_page_url)),
                cls="join-item btn btn-xs" + (" btn-primary" if k == current_intent else ""))
              for k in INTENTS]
        ),
        A(icn("circle", "w-4 h-4"), " Green",
          **_hx(dict(intent=current_intent, green_only=not green_only, issues_only=issues_only, days=current_days, country=current_country, page_url=current_page_url)),
          cls="btn btn-xs" + (" btn-success" if green_only else " btn-outline")),
        A(icn("alert-triangle", "w-4 h-4"), " Issues",
          **_hx(dict(intent=current_intent, green_only=green_only, issues_only=not issues_only, days=current_days, country=current_country, page_url=current_page_url)),
          cls="btn btn-xs" + (" btn-warning" if issues_only else " btn-outline")),
        Span("Period:", cls="text-sm font-medium ml-2"),
        Div(cls="join")(
            *[A(label,
                **_hx(dict(intent=current_intent, green_only=green_only, issues_only=issues_only, days=d, country=current_country, page_url=current_page_url)),
                cls="join-item btn btn-xs" + (" btn-primary" if d == current_days else ""))
              for d, label in DAYS_OPTIONS]
        ),
        Span("Country:", cls="text-sm font-medium ml-2"),
        Select(*[Option(label, value=v, selected=(v == current_country)) for v, label in countries],
               name="country", cls="select select-sm w-44",
               **_hx(dict(intent=current_intent, green_only=green_only, issues_only=issues_only, days=current_days, country="", page_url=current_page_url)),
               hx_vals=f"js:{{country: this.value}}"),
        Span("Page:", cls="text-sm font-medium ml-2"),
        Select(
            Option("All Pages", value="", selected=(not current_page_url)),
            *[
                Option(p["page"].rsplit("/", 1)[-1] or p["page"], value=p["page"],
                       selected=(p["page"] == current_page_url),
                       title=p["page"])
                for p in (pages or [])
                if p.get("page")
            ],
            name="page_url", cls="select select-sm w-52",
            **_hx(dict(intent=current_intent, green_only=green_only, issues_only=issues_only, days=current_days, country=current_country, page_url="")),
            hx_vals="js:{page_url: this.value}",
        ),
    )


def render_keyword_row(r: dict, ignored_set: set = None):
    trend = r.get("trend", "stable")
    intent = r.get("intent", "informational")
    q = r["query"]
    is_ignored = ignored_set and q.lower() in ignored_set
    ignore_btn = (
        Button(icn("eye-off", "w-4 h-4"), cls="btn btn-xs btn-ghost text-error",
               title="Unignore",
               hx_post=unignore_keyword.to(id=r["_ignored_ids"][q.lower()]),
               hx_target="closest tr", hx_swap="delete")
        if is_ignored else
        Button(icn("eye", "w-4 h-4"), cls="btn btn-xs btn-ghost text-base-content/40 hover:text-error",
               title="Ignore this keyword",
               hx_post=ignore_keyword.to(website_id=r["_site_id"], keyword=q),
               hx_target="closest tr", hx_swap="delete")
    )
    return Tr(
        Td(A(q, href=f"https://www.google.com/search?q={q}", target="_blank", cls="link link-primary font-medium") if not is_ignored else Span(q, cls="line-through text-base-content/40")),
        Td(f"{r['total_clicks']:,}"),
        Td(f"{r['total_impressions']:,}"),
        Td(f"{r['avg_position']:.1f}"),
        Td(Span(TREND_ICONS.get(trend, "→"), cls=TREND_COLORS.get(trend, ""))),
        Td(Span(INTENT_LABELS.get(intent, intent), cls=f"badge {INTENT_COLORS.get(intent, 'badge-ghost')} badge-sm")),
        Td(icn("circle", "w-4 h-4") if r.get("green") else "—"),
        Td(icn("alert-triangle", "w-4 h-4") if r.get("cannibal") else "—"),
        Td(ignore_btn),
        hx_get=keyword_pages.to(id=r["_site_id"], query=q, days=r["_days"], country=r["_country"]),
        hx_target="#keyword-detail",
        hx_swap="innerHTML",
        cls="cursor-pointer hover:bg-base-200" + (" opacity-50" if is_ignored else ""),
    )


def render_keywords_table(rows: list[dict], ignored_set: set = None):
    if not rows:
        return Div(id="keywords-rows")(P("No matching keywords.", cls="text-sm text-base-content/60"))
    return Div(id="keywords-rows")(
        Div(cls="overflow-x-auto")(
            Table(
                Thead(Tr(Th("Keyword"), Th("Clicks"), Th("Impr"), Th("Pos"), Th("Trend"), Th("Intent"), Th(icn("circle", "w-4 h-4")), Th(icn("alert-triangle", "w-4 h-4")), Th(""))),
                Tbody(*[render_keyword_row(r, ignored_set) for r in rows]),
                cls="-zebra",
            ),
        ),
    )


# ── Keyword Ranking helpers ──────────────────────────────────────
def _build_actions(session, website_id, site_url, start, end, days, article_list):
    """Build prioritized action queue from GSC wins, cannibalization, and content gaps."""
    actions = []
    wins_data = get_wins(session, site_url, start, end, min_impressions=50, min_position=5.0, limit=50)
    for w in wins_data:
        pos = w.get("avg_position", 100)
        if 5 <= pos <= 20 and w.get("total_impressions", 0) >= 100:
            priority = int(w["total_impressions"] * (25 - pos))
            page_url = None
            try:
                top = session.exec(
                    select(GSCAnalytics.page)
                    .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == w["query"],
                           GSCAnalytics.date.between(start, end))
                    .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
                ).first()
                page_url = top if top else None
            except Exception:
                pass
            actions.append({
                "type": "optimize", "keyword": w["query"],
                "impressions": w["total_impressions"], "position": pos,
                "description": f"Ranks #{int(pos)} with {w['total_impressions']:,} impressions — improve on-page optimization to crack top 10",
                "priority_score": priority, "page_url": page_url, "_website_id": website_id,
            })

    cannib = find_cannibalized(session, website_id, site_url, start, end)
    for g in cannib.get("exact_matches", []):
        actions.append({
            "type": "fix", "keyword": g["keyword"],
            "description": f"Keyword '{g['keyword']}' targeted by {len(g['pages'])} articles — consolidate to one canonical page",
            "priority_score": len(g["pages"]) * 20000, "_website_id": website_id,
        })
    for g in cannib.get("gsc_matches", []):
        actions.append({
            "type": "fix", "keyword": g["query"],
            "description": f"{len(g['pages'])} pages competing for '{g['query']}' in search results",
            "priority_score": len(g["pages"]) * 15000, "_website_id": website_id,
        })

    article_kws = set()
    for a in article_list:
        if a.focus_keyword:
            article_kws.add(a.focus_keyword.lower())
            if a.secondary_keywords:
                article_kws.update(sk.lower() for sk in a.secondary_keywords)

    top_qs = get_top_queries(session, site_url, start, end, limit=100)
    for q in top_qs:
        q_lower = q["query"].lower()
        if q_lower in article_kws or q["total_impressions"] < 300:
            continue
        covered = any(
            a.focus_keyword and (a.focus_keyword.lower() in q_lower or q_lower in a.focus_keyword.lower())
            for a in article_list
        )
        if not covered:
            page_url = None
            try:
                top = session.exec(
                    select(GSCAnalytics.page)
                    .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == q["query"],
                           GSCAnalytics.date.between(start, end))
                    .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
                ).first()
                page_url = top if top else None
            except Exception:
                pass
            actions.append({
                "type": "add", "keyword": q["query"],
                "impressions": q["total_impressions"], "position": q["avg_position"],
                "description": f"{q['total_impressions']:,} impressions but no article targets this query — create targeted content",
                "priority_score": q["total_impressions"] * 3, "page_url": page_url, "_website_id": website_id,
            })

    actions.sort(key=lambda a: a["priority_score"], reverse=True)
    return actions[:10]


def _action_queue(actions, days):
    type_cfg = {
        "add": {"icon": icn("pencil", "w-4 h-4"), "label": "Add", "cls": "badge-primary"},
        "optimize": {"icon": icn("trending-up", "w-4 h-4"), "label": "Optimize", "cls": "badge-success"},
        "fix": {"icon": icn("crosshair", "w-4 h-4"), "label": "Fix", "cls": "badge-warning"},
    }
    if not actions:
        return Div(cls="text-center py-6 text-base-content/50")(
            P("No actionable items. Sync more GSC data and run a report."),
        )

    items = []
    for i, a in enumerate(actions):
        tc = type_cfg.get(a["type"], {"icon": icn("clipboard-list", "w-4 h-4"), "label": "Action", "cls": "badge-ghost"})
        if a["type"] == "fix":
            link = canb.to(id=a["_website_id"], days=days)
            link_text = "View cannibalization report →"
        elif a.get("page_url"):
            link = article_detail.to(id=a["_website_id"], keyword=a["keyword"], url=a["page_url"])
            link_text = "Take Action →"
        else:
            link = wins.to(id=a["_website_id"], days=days)
            link_text = "View in keyword table →"
        items.append(
            Div(cls="card bg-base-100 shadow-sm hover:shadow-md transition-shadow rounded-xl")(
                Div(cls="card-body p-4")(
                    Div(cls="flex items-start justify-between gap-2")(
                        Div(cls="flex items-center gap-2 min-w-0")(
                            Span(f"#{i+1}", cls="text-xs text-base-content/30 font-mono shrink-0"),
                            Span(tc['icon'], Span(tc['label'], cls="ml-1"), cls=f"badge {tc['cls']} badge-sm shrink-0"),
                            Span(a["keyword"], cls="font-semibold text-sm truncate"),
                        ),
                        Kbd(cls="kbd kbd-xs text-base-content/40")(f"{a['priority_score']:,}"),
                    ),
                    P(a["description"], cls="text-xs text-base-content/60 mt-1 ml-8"),
                    Div(cls="ml-8 mt-1")(
                        A(link_text, href=link, cls="link link-primary text-xs font-medium"),
                    ) if link else "",
                ),
            )
        )
    return Div(cls="space-y-2")(*items)


def _focus_keyword_validation(session, website_id, site_url, start, end, articles):
    """Render compact validation rows for articles with/without focus keywords."""
    kw_list = [a.focus_keyword for a in articles if a.focus_keyword]
    rank_map = {}
    if kw_list:
        try:
            rank_rows = session.exec(
                select(GSCAnalytics.query, (func.sum(GSCAnalytics.position * GSCAnalytics.impressions) / func.nullif(func.sum(GSCAnalytics.impressions), 0)).label("pos"))
                .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query.in_(kw_list),
                       GSCAnalytics.date.between(start, end))
                .group_by(GSCAnalytics.query)
            ).all()
            rank_map = {r.query: round(r.pos, 1) for r in rank_rows}
        except Exception:
            pass

    wk_rows = []
    need_fetch = []

    for a in articles:
        if a.focus_keyword:
            need_fetch.append(a)

    def fetch_article_text(article):
        now = time.time()
        cached = _article_content_cache.get(article.id)
        if cached and (now - cached["ts"]) < 300:
            return article, cached["content"]
        content = None
        if article.file_path and article.file_path != "::fetch::":
            try:
                with open(article.file_path) as f:
                    content = f.read()
            except Exception:
                pass
        if not content and article.url:
            try:
                resp = httpx.get(article.url, timeout=10, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200:
                    content = resp.text
            except Exception:
                pass
        _article_content_cache[article.id] = {"content": content, "ts": time.time()}
        return article, content

    if need_fetch:
        with ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(fetch_article_text, need_fetch))

    for a in articles:
        if not a.focus_keyword:
            continue
        kw = a.focus_keyword
        kw_lower = kw.lower()
        if a.url and any(ord(c) > 127 for c in kw):
            in_url = None
        else:
            in_url = kw_lower in a.url.lower() if a.url else None
        in_title = None
        in_h1 = None
        in_first = None
        secondary = {}
        rank = rank_map.get(kw)
        cached = _article_content_cache.get(a.id)
        content = cached["content"] if cached else None

        try:
            article_title = ""
            if content:
                is_html = content.strip().startswith('<')
                if not is_html:
                    cl = content.lower()
                    lines = content.split('\n')
                    article_title = (lines[0] if lines else "").strip().lstrip("# ")
                    in_title = kw_lower in (lines[0] if lines else "").lower()
                    headings = [l for l in lines if l.strip().startswith('#') and len(l.strip()) > 1]
                    in_h1 = any(kw_lower in l.lower() for l in headings[:5]) if headings else False
                    paras = [l for l in lines if l.strip() and not l.strip().startswith('#')
                             and not l.strip().startswith('---')]
                    in_first = kw_lower in (paras[0][:500].lower() if paras else "")
                    if a.secondary_keywords:
                        for sk in a.secondary_keywords:
                            secondary[sk] = sk.lower() in cl
                else:
                    clean = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', content,
                                   flags=re.IGNORECASE|re.DOTALL)
                    m = re.search(r'<title[^>]*>(.*?)</title>', content, re.IGNORECASE|re.DOTALL)
                    article_title = m.group(1).strip() if m else ""
                    in_title = kw_lower in (m.group(1).lower() if m else "")
                    m = re.search(r'<h1[^>]*>(.*?)</h1>', content, re.IGNORECASE|re.DOTALL)
                    in_h1 = kw_lower in (m.group(1).lower() if m else "")
                    text = re.sub(r'<[^>]+>', ' ', clean)
                    text = re.sub(r'\s+', ' ', text).strip()
                    in_first = kw_lower in text[:1500].lower()
                    if a.secondary_keywords:
                        for sk in a.secondary_keywords:
                            secondary[sk] = sk.lower() in clean.lower()
        except Exception:
            pass

        wk_rows.append({
            "article": a, "article_title": article_title, "kw": kw, "rank": rank,
            "url": (icn("check-circle", "w-4 h-4") if in_url else icn("x-circle", "w-4 h-4")) if in_url is not None else "—",
            "title": (icn("check-circle", "w-4 h-4") if in_title else icn("x-circle", "w-4 h-4")) if in_title is not None else "—",
            "h1": (icn("check-circle", "w-4 h-4") if in_h1 else icn("x-circle", "w-4 h-4")) if in_h1 is not None else "—",
            "first": (icn("check-circle", "w-4 h-4") if in_first else icn("x-circle", "w-4 h-4")) if in_first is not None else "—",
            "secondary": secondary,
        })

    UTILITY_PATHS = {"/", "/about", "/blog", "/contact", "/services", "/faq", "/privacy", "/terms", "/products"}
    missing_rows = []
    for a in articles:
        if a.focus_keyword:
            continue
        if a.url:
            path = urlparse(a.url).path.rstrip("/") or "/"
            if path in UTILITY_PATHS:
                continue
        suggestion = None
        try:
            match_str = a.url or a.file_path.rsplit("/", 1)[-1]
            top_q = session.exec(
                select(GSCAnalytics.query, func.sum(GSCAnalytics.clicks).label("c"))
                .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query.isnot(None),
                       GSCAnalytics.page.contains(match_str),
                       GSCAnalytics.date.between(start, end))
                .group_by(GSCAnalytics.query).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
            ).first()
            if top_q:
                suggestion = top_q.query
        except Exception:
            pass
        if suggestion:
            missing_rows.append({"article": a, "suggestion": suggestion})

    parts = []
    if wk_rows:
        parts.append(H3(f"Validated Keywords ({len(wk_rows)})", cls="font-semibold text-sm mb-2"))
        parts.append(
            Div(cls="overflow-x-auto")(
                Table(cls="table table-sm table-zebra")(
                    Thead(Tr(
                        Th("Article"), Th("Keyword", cls="text-center"),
                        Th("URL", cls="text-center w-12"), Th("Title", cls="text-center w-12"),
                        Th("H1", cls="text-center w-12"), Th("1st ¶", cls="text-center w-12"),
                        Th("GSC #", cls="text-center"), Th("Secondary KWs"),
                    )),
                    Tbody(*[
                        Tr(
                            Td(Div(cls="flex items-center gap-1.5 min-w-0")(
                                Span(urlparse(r["article"].url or "").path[:40] or (r["article"].file_path or "").rsplit("/", 1)[-1][:40] or "—",
                                     cls="text-xs font-medium truncate",
                                     title=r["article"].url or r["article"].file_path or ""),
                                A(icn("search", "w-3 h-3"), href=article_detail.to(id=website_id, keyword=r["kw"], url=r["article"].url or "", article_id=r["article"].id),
                                  cls="link link-hover text-primary/60 hover:text-primary shrink-0",
                                  title="View analysis"),
                                A("↗", href=r["article"].url or "#", target="_blank",
                                  cls="link link-hover text-xs text-base-content/30 shrink-0",
                                  title=r["article"].url or ""),
                            )),
                            Td(r["kw"], cls="text-xs font-medium text-center max-w-24 truncate"),
                            Td(Span(r["url"], cls="text-sm"), cls="text-center"),
                            Td(Span(r["title"], cls="text-sm"), cls="text-center"),
                            Td(Span(r["h1"], cls="text-sm"), cls="text-center"),
                            Td(Span(r["first"], cls="text-sm"), cls="text-center"),
                            Td(Span(f"#{r['rank']}" if r["rank"] else "—", cls="text-xs tabular-nums"), cls="text-center"),
                            Td(Div(cls="flex flex-wrap gap-1")(
                                *[
                                    Span(k[:20], cls=f"badge {'badge-success' if v else 'badge-ghost'} badge-sm")
                                    for k, v in list(r["secondary"].items())[:3]
                                ]
                                + ([Span(f"+{len(r['secondary'])-3}", cls="badge badge-ghost badge-sm")]
                                   if len(r["secondary"]) > 3 else [])
                            ) if r["secondary"] else Span("—", cls="text-xs")),
                            cls=("bg-error/10" if r["title"] is None and r["h1"] is None else ""),
                        ) for r in wk_rows
                    ]),
                ),
            ),
        )

    if missing_rows:
        parts.append(H3(f"Missing Focus Keywords ({len(missing_rows)})", cls="font-semibold text-sm mb-2 mt-4"))
        parts.append(
            Div(cls="overflow-x-auto")(
                Table(cls="table table-zebra table-xs")(
                    Thead(Tr(Th("Article"), Th("Suggested Keyword"), Th("Action"))),
                    Tbody(*[
                        Tr(
                            Td(Div(cls="min-w-0")(
                                Span(r["article"].url.rsplit("/", 1)[-1] or r["article"].file_path.rsplit("/", 1)[-1],
                                     cls="text-xs font-medium block truncate"),
                                A(r["article"].url or r["article"].file_path, href=r["article"].url or "#",
                                  target="_blank", cls="link link-hover text-[10px] text-base-content/40 block truncate"),
                            )),
                            Td(r["suggestion"], cls="text-xs font-medium"),
                            Td(
                                Form(
                                    Input(type="hidden", name="article_id", value=str(r["article"].id)),
                                    Input(type="hidden", name="keyword", value=r["suggestion"]),
                                    Btn("Set as focus →", cls="btn btn-primary btn-xs", type="submit"),
                                    hx_post=set_focus_keyword.to(),
                                    hx_target=f"#fk-row-{r['article'].id}",
                                    hx_swap="outerHTML",
                                ),
                                id=f"fk-row-{r['article'].id}",
                            ),
                        ) for r in missing_rows
                    ]),
                ),
            ),
        )

    if not parts:
        return P("No articles found. Sync content first.", cls="text-sm text-base-content/60")

    return Div(cls="space-y-3")(*parts)


@rt
def set_focus_keyword(article_id: int, keyword: str):
    with get_session() as session:
        article = session.get(Article, article_id)
        if article:
            article.focus_keyword = keyword
            session.add(article)
            session.commit()
    return Span(icn("check-circle", "w-4 h-4"), f" Set to '{keyword}'", cls="text-xs text-success")


# ── Article detail view for action queue CTAs ────────────────────

@rt
def article_detail(id: int, keyword: str, url: str = "", article_id: int = 0):
    """Per-URL analysis view: keyword presence, GSC performance, top queries, and actions."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=30)

        article = session.get(Article, article_id) if article_id else None
        article_label = ""
        secondary_kws = []
        if article:
            article_label = article.focus_keyword or article.url or ""
            if article.secondary_keywords:
                secondary_kws = article.secondary_keywords if isinstance(article.secondary_keywords, list) else json.loads(article.secondary_keywords)

        # Check if keyword is already ignored
        ign_stmt = select(IgnoredKeyword).where(
            IgnoredKeyword.website_id == id, IgnoredKeyword.keyword == keyword
        )
        if url:
            ign_stmt = ign_stmt.where((IgnoredKeyword.url == url) | (IgnoredKeyword.url.is_(None)))
        else:
            ign_stmt = ign_stmt.where(IgnoredKeyword.url.is_(None))
        ignored_row = session.exec(ign_stmt).first()
        is_ignored = ignored_row is not None

        # GSC rank for this keyword + page
        page_analytics = {}
        top_queries = []
        page_path = urlparse(url).path if url else ""
        if page_path:
            try:
                pa = get_page_analytics(session, site_url, page_path, start, end)
                page_analytics = pa
                top_queries = pa.get("top_queries", [])
            except Exception:
                pass

        # Keyword presence in live page
        title_ok = h1_ok = body_ok = None
        if url:
            try:
                resp = httpx.get(url, timeout=15, follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200:
                    html = resp.text
                    clean = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', html, flags=re.IGNORECASE|re.DOTALL)
                    kl = keyword.lower()
                    m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE|re.DOTALL)
                    title_ok = kl in (m.group(1).lower() if m else "")
                    m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.IGNORECASE|re.DOTALL)
                    h1_ok = kl in (m.group(1).lower() if m else "")
                    text = re.sub(r'<[^>]+>', ' ', clean)
                    text = re.sub(r'\s+', ' ', text).strip()
                    body_ok = kl in text.lower()
            except Exception:
                pass

        # Build suggestion text
        missing = []
        if not title_ok: missing.append("meta title")
        if not h1_ok: missing.append("H1")
        if not body_ok: missing.append("body content")
        if not missing:
            suggestion = "Keyword is present in key areas — maintain density and context"
        elif len(missing) == 1:
            suggestion = f"Add '{keyword}' to your {missing[0]} for better relevance"
        else:
            suggestion = f"Add '{keyword}' to your {' & '.join(missing[:-1])} & {missing[-1]}"
        if not title_ok:
            suggestion += " — meta title carries the most SEO weight"
        elif not h1_ok:
            suggestion += " — H1 is the second strongest signal"

    pos = page_analytics.get("avg_position", 0)
    impr = page_analytics.get("total_impressions", 0)

    ignore_btn = (
        Button(icn("eye-off", "w-4 h-4"), " Ignored",
               cls="btn btn-soft btn-error btn-sm",
               hx_post=unignore_keyword.to(id=ignored_row.id),
               hx_target="this", hx_swap="outerHTML")
        if is_ignored else
        Button(icn("eye", "w-4 h-4"), " Ignore",
               cls="btn btn-outline btn-sm",
               hx_post=ignore_keyword.to(website_id=id, keyword=keyword, url=url),
               hx_target="this", hx_swap="outerHTML")
    )

    detect_btn = Button(icn("sparkles", "w-4 h-4"), " Detect unrelated queries",
                        cls="btn btn-outline btn-sm",
                        hx_get=detect_ignored.to(website_id=id, page_url=url),
                        hx_target="#ignore-modal-content",
                        hx_swap="innerHTML",
                        hx_indicator="#detect-spinner") if url else ""

    return Title(f"Article Detail - {website.name}"), Main(cls="container page-fade")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Keywords", href=keywords.to(id=id), cls="link link-primary mb-4 inline-block"),
        Div(cls="page-header mb-6")(
            Div(cls="page-header-row")(
                Div(cls="grow min-w-0")(
                    H1(keyword, cls="text-2xl font-bold truncate"),
                    P(article_label or url or "No URL available", cls="text-sm text-base-content/50 truncate") if url or article_label else "",
                ),
                Div(cls="flex items-center gap-2 flex-wrap")(
                    ignore_btn,
                    A("Open page →", href=url, target="_blank", cls="btn btn-outline btn-sm") if url else "",
                ),
            ),
        ),
        Div(cls="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-8")(
            Div(cls="section")(
                H3("Keyword Presence", cls="section-title"),
                Div(cls="space-y-2 mt-2")(
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("Meta Title", cls="text-sm"), Span(icn("check-circle", "w-5 h-5") if title_ok else (icn("x-circle", "w-5 h-5") if title_ok is False else "—")),
                    ),
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("H1", cls="text-sm"), Span(icn("check-circle", "w-5 h-5") if h1_ok else (icn("x-circle", "w-5 h-5") if h1_ok is False else "—")),
                    ),
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("Body", cls="text-sm"), Span(icn("check-circle", "w-5 h-5") if body_ok else (icn("x-circle", "w-5 h-5") if body_ok is False else "—")),
                    ),
                ),
            ),
            Div(cls="section")(
                H3("GSC Performance", cls="section-title"),
                Div(cls="space-y-2 mt-2")(
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("Avg Position", cls="text-sm"), Span(f"#{pos:.1f}" if pos else "—", cls="font-semibold"),
                    ),
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("Impressions (30d)", cls="text-sm"), Span(f"{impr:,}" if impr else "—", cls="font-semibold"),
                    ),
                    Div(cls="flex items-center justify-between py-1 border-b border-base-200")(
                        Span("Clicks", cls="text-sm"), Span(f"{page_analytics.get('total_clicks', 0):,}" if page_analytics.get('total_clicks') else "—", cls="font-semibold"),
                    ),
                ),
                Div(cls="mt-3 pt-3 border-t border-base-200")(
                    detect_btn,
                ),
            ),
            Div(cls="section")(
                H3("Suggested Action", cls="section-title"),
                P(suggestion, cls="text-sm mt-2"),
                A("View in keyword table →", href=keywords.to(id=id), cls="link link-primary text-sm mt-4 inline-block"),
            ),
        ),
        Div(cls="mt-6")(
            H3("Top GSC Queries for this Page", cls="font-semibold text-sm mb-2"),
            Div(cls="overflow-x-auto")(
                Table(cls="table table-sm table-zebra")(
                    Thead(Tr(Th("Query"), Th("Action"))),
                    Tbody(*[
                        Tr(
                            Td(q, cls="text-xs"),
                            Td(
                                Button(icn("eye", "w-3 h-3"), " Ignore",
                                       cls="btn btn-outline btn-xs",
                                       hx_post=ignore_keyword.to(website_id=id, keyword=q, url=url),
                                       hx_target="closest tr", hx_swap="delete"),
                                cls="text-center"
                            ),
                        ) for q in top_queries
                    ]) if top_queries else Tbody(Tr(Td("No GSC queries found for this page", colspan="2", cls="text-xs text-base-content/50 text-center py-4")))
                ),
            ),
        ) if top_queries else "",
        Div(cls="mt-4")(
            H3("Secondary Keywords", cls="font-semibold text-sm mb-2"),
            Div(cls="flex flex-wrap gap-1")(
                *[Span(sk, cls="badge badge-ghost badge-sm") for sk in secondary_kws]
            ) if secondary_kws else P("No secondary keywords", cls="text-xs text-base-content/50"),
        ) if article else "",
    )


# ── Drill-down detail views for keywords page stats ──────────────

@rt
def missing_content_detail(id: int, days: int = 30, country: str = ""):
    """Table of high-impression queries not covered by any article's focus/ secondary keyword."""
    from urllib.parse import urlparse
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)

        top_qs = get_top_queries(session, site_url, start, end, country=country or None, limit=500)
        articles = get_articles_by_website(session, id)
        url_map_list = get_url_mapping(session, id)
        url_to_article = {a.url: a for a in articles if a.url}
        article_kws = {a.focus_keyword.lower() for a in articles if a.focus_keyword}
        for a in articles:
            if a.secondary_keywords:
                article_kws.update(sk.lower() for sk in a.secondary_keywords)
        page_to_article = {}
        for m in url_map_list:
            if m.url in url_to_article:
                page_to_article[m.url] = url_to_article[m.url]

        rows_data = []
        for q in top_qs[:50]:
            q_lower = q["query"].lower()
            if q_lower in article_kws or q["total_impressions"] < 200:
                continue
            top_page = session.exec(
                select(GSCAnalytics.page, func.sum(GSCAnalytics.clicks).label("c"))
                .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == q["query"],
                       GSCAnalytics.date.between(start, end))
                .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
            ).first()
            page_url = top_page.page if top_page else ""
            article = None
            for m in url_map_list:
                if m.url and page_url.startswith(m.url.strip("/")):
                    article = url_to_article.get(m.url)
                    if article:
                        break
            if not article:
                for a in articles:
                    if a.url and a.url.strip("/") == page_url.strip("/"):
                        article = a
                        break

            title_ok = h1_ok = body_ok = None
            if article and article.url:
                try:
                    resp = httpx.get(article.url, timeout=10, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"})
                    if resp.status_code == 200:
                        html = resp.text
                        clean = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', html, flags=re.IGNORECASE|re.DOTALL)
                        m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE|re.DOTALL)
                        title_ok = q_lower in (m.group(1).lower() if m else "")
                        m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.IGNORECASE|re.DOTALL)
                        h1_ok = q_lower in (m.group(1).lower() if m else "")
                        text = re.sub(r'<[^>]+>', ' ', clean)
                        text = re.sub(r'\s+', ' ', text).strip()
                        body_ok = q_lower in text.lower()
                except Exception:
                    pass

            rows_data.append({
                "query": q["query"], "impressions": q["total_impressions"],
                "position": round(q.get("avg_position", 0), 1),
                "page_url": page_url,
                "article": article,
                "title_ok": title_ok, "h1_ok": h1_ok, "body_ok": body_ok,
            })

    if not rows_data:
        return Div(cls="text-center py-6 text-base-content/50")(
            P("All top queries are covered by existing articles."),
            P("Sync more GSC data or check back later.", cls="text-xs"),
        )

    return Div(cls="overflow-x-auto")(
        Table(cls="table table-zebra table-xs")(
            Thead(Tr(Th("Keyword"), Th("Impr"), Th("Pos"), Th("Top Page"), Th("Title"), Th("H1"), Th("Body"), Th(""))),
            Tbody(*[
                Tr(
                    Td(Span(r["query"], cls="text-xs font-medium")),
                    Td(f"{r['impressions']:,}", cls="text-xs"),
                    Td(f"#{r['position']}" if r["position"] else "—", cls="text-xs"),
                    Td(
                        A(r["page_url"].rsplit("/", 1)[-1][:30], href=r["page_url"],
                          target="_blank", cls="link link-hover text-xs truncate max-w-32 block")
                        if r["page_url"] else Span("—", cls="text-xs"),
                    ),
                    Td(Span(icn("check-circle", "w-4 h-4") if r["title_ok"] else (icn("x-circle", "w-4 h-4") if r["title_ok"] is False else "—"))),
                    Td(Span(icn("check-circle", "w-4 h-4") if r["h1_ok"] else (icn("x-circle", "w-4 h-4") if r["h1_ok"] is False else "—"))),
                    Td(Span(icn("check-circle", "w-4 h-4") if r["body_ok"] else (icn("x-circle", "w-4 h-4") if r["body_ok"] is False else "—"))),
                    Td(Div(cls="flex gap-1")(
                        A("View Article →", href=r["article"].url if r["article"] else "#",
                          target="_blank", cls="link link-primary text-xs") if r["article"] else Span("—", cls="text-xs text-base-content/40"),
                        Btn("✕ Dismiss", cls="btn btn-ghost btn-xs text-base-content/40",
                            hx_delete=dismiss_covered.to(query=r["query"], id=id),
                            hx_target="closest tr", hx_swap="outerHTML",
                            hx_confirm="Already covered?"),
                    )),
                ) for r in rows_data
            ]),
        ),
    )


_dismissed_queries: dict[int, set[str]] = {}


@rt
def dismiss_covered(id: int, query: str):
    qs = _dismissed_queries.setdefault(id, set())
    qs.add(query.lower())
    return ""


@rt
def quick_wins_detail(id: int, days: int = 30):
    """Table of ranking opportunities with action suggestions."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        articles = get_articles_by_website(session, id)
        url_map_list = get_url_mapping(session, id)
        url_to_article = {a.url: a for a in articles if a.url}

        wins_data = get_wins(session, site_url, start, end, min_impressions=50, min_position=5.0, limit=50)

        rows_data = []
        for w in wins_data:
            pos = w.get("avg_position", 100)
            if not (5 <= pos <= 20 and w.get("total_impressions", 0) >= 100):
                continue
            top_page = session.exec(
                select(GSCAnalytics.page, func.sum(GSCAnalytics.clicks).label("c"))
                .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == w["query"],
                       GSCAnalytics.date.between(start, end))
                .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
            ).first()
            page_url = top_page.page if top_page else ""
            article = None
            for m in url_map_list:
                if m.url and page_url.startswith(m.url.strip("/")):
                    article = url_to_article.get(m.url)
                    if article:
                        break
            if not article:
                for a in articles:
                    if a.url and a.url.strip("/") == page_url.strip("/"):
                        article = a
                        break

            title_ok = h1_ok = body_ok = None
            if article and article.url:
                try:
                    resp = httpx.get(article.url, timeout=10, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"})
                    if resp.status_code == 200:
                        html = resp.text
                        clean = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', html, flags=re.IGNORECASE|re.DOTALL)
                        ql = w["query"].lower()
                        m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE|re.DOTALL)
                        title_ok = ql in (m.group(1).lower() if m else "")
                        m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.IGNORECASE|re.DOTALL)
                        h1_ok = ql in (m.group(1).lower() if m else "")
                        text = re.sub(r'<[^>]+>', ' ', clean)
                        text = re.sub(r'\s+', ' ', text).strip()
                        body_ok = ql in text.lower()
                except Exception:
                    pass

            missing = []
            if not title_ok: missing.append("meta title")
            if not h1_ok: missing.append("H1")
            if not body_ok: missing.append("first 1500 chars")
            if not missing:
                suggestion = "Keyword present — optimize density and context"
            elif len(missing) == 1:
                suggestion = f"Add to {missing[0]}"
            else:
                suggestion = f"Add to {' & '.join(missing[:-1])} & {missing[-1]}"

            rows_data.append({
                "query": w["query"], "impressions": w["total_impressions"],
                "position": pos,
                "page_url": page_url, "article": article,
                "title_ok": title_ok, "h1_ok": h1_ok, "body_ok": body_ok,
                "suggestion": suggestion,
            })

    if not rows_data:
        return Div(cls="text-center py-6 text-base-content/50")(
            P("No ranking opportunities right now."),
            P("Sync more GSC data or lower the impression threshold.", cls="text-xs"),
        )

    return Div(cls="overflow-x-auto")(
        Table(cls="table table-zebra table-xs")(
            Thead(Tr(Th("Keyword"), Th("Pos"), Th("Impr"), Th("Action Suggestion"), Th("Article"), Th(""))),
            Tbody(*[
                Tr(
                    Td(Span(r["query"], cls="text-xs font-medium")),
                    Td(Span(f"#{int(r['position'])}", cls="text-xs font-medium" + (" text-warning" if 11 <= r['position'] <= 20 else " text-success"))),
                    Td(f"{r['impressions']:,}", cls="text-xs"),
                    Td(Span(r["suggestion"], cls="text-xs")),
                    Td(
                        A(r["article"].url.rsplit("/", 1)[-1][:30] if r["article"] and r["article"].url else "—",
                          href=r["article"].url if r["article"] else "#",
                          target="_blank", cls="link link-hover text-xs")
                        if r["article"] else Span("—", cls="text-xs text-base-content/40"),
                    ),
                    Td(
                        A("View Article →", href=r["article"].url, target="_blank",
                          cls="link link-primary text-xs") if r["article"] and r["article"].url else ""
                    ),
                ) for r in rows_data
            ]),
        ),
    )


@rt
def cannibalization_detail(id: int, days: int = 30):
    """Cards per keyword group showing competing pages with canonical picker."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        cannib = find_cannibalized(session, id, site_url, start, end)
        groups = cannib.get("exact_matches", []) + cannib.get("gsc_matches", [])

    if not groups:
        return Div(cls="text-center py-6 text-base-content/50")(
            P("No cannibalization issues found."),
        )

    items = []
    for g in groups:
        kw = g.get("keyword") or g.get("query", "")
        pages = g.get("pages", [])
        if not pages:
            continue
        total_imp = g.get("total_impressions", 0)
        items.append(
            Div(cls="card bg-base-100 shadow-sm mb-3 rounded-xl")(
                Div(cls="card-body p-4")(
                    Div(cls="flex items-start justify-between gap-2")(
                        Div(cls="flex items-center gap-2 min-w-0")(
                            icn("crosshair", "w-4 h-4"),
                            Span(kw, cls="font-semibold text-sm truncate"),
                            Span(f"{total_imp:,} impr", cls="text-xs text-base-content/40"),
                        ),
                        Span(f"{len(pages)} pages", cls="badge badge-warning badge-sm"),
                    ),
                    Ul(cls="mt-2 space-y-1")(
                        *[Li(cls="flex items-center justify-between gap-2 py-1 border-b border-base-200 last:border-b-0")(
                            Div(cls="flex items-center gap-2 min-w-0")(
                                Span(f"{i+1}.", cls="text-xs text-base-content/30 font-mono"),
                                A(p.rsplit("/", 1)[-1] or p, href=p, target="_blank",
                                  cls="link link-hover text-xs truncate"),
                            ),
                            Btn("Use as canonical →", cls="btn btn-soft btn-primary btn-xs shrink-0",
                                hx_post=set_canonical_hint.to(keyword=kw, page_url=p, id=id),
                                hx_target="closest li", hx_swap="outerHTML",
                                hx_swap_oob="true"),
                        ) for i, p in enumerate(pages)],
                    ),
                    Div(cls="mt-2")(
                        A("View full cannibalization report →", href=canb.to(id=id, days=days),
                          cls="link link-primary text-xs"),
                    ),
                ),
            )
        )
    return Div(*items)


@rt
def set_canonical_hint(id: int, keyword: str, page_url: str):
    return Span(icn("check-circle", "w-4 h-4"), " Picked", cls="text-xs text-success font-medium")


@rt
def keywords(id: int, intent: str = "", green_only: bool = False, issues_only: bool = False,
             days: int = 30, country: str = "", page_url: str = "", export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)

        top_pages = get_top_pages(session, site_url, start, end, country=country or None, limit=50, sort_by="impressions")

        rows = get_top_queries(session, site_url, start, end, country=country or None,
                               page_path=page_url or None, limit=500)
        trends = detect_query_trends(session, site_url, days=days, limit=500)
        intent_list = classify_page_intents(session, site_url, start, end, country=country or None, limit=500)
        cannib = find_cannibalized(session, id, site_url, start, end)
        cannib_queries = {c["query"] for c in cannib.get("gsc_matches", [])}

        articles = get_articles_by_website(session, id)

        trend_map = {t["query"]: t for t in trends}
        intent_map = {i["query"]: i["intent"] for i in intent_list}

        cannib_total = len(cannib.get("exact_matches", [])) + len(cannib.get("gsc_matches", []))
        wins_data = get_wins(session, site_url, start, end, min_impressions=50, min_position=5.0, limit=50)
        quick_wins = sum(1 for w in wins_data if 5 <= w.get("avg_position", 100) <= 20 and w.get("total_impressions", 0) >= 100)

        article_kws = {a.focus_keyword.lower() for a in articles if a.focus_keyword}
        for a in articles:
            if a.secondary_keywords:
                article_kws.update(sk.lower() for sk in a.secondary_keywords)
        top_qs = get_top_queries(session, site_url, start, end, limit=500)
        missing_from_content = sum(
            1 for q in top_qs if q["query"].lower() not in article_kws and q["total_impressions"] >= 200
        )

        actions = _build_actions(session, id, site_url, start, end, days, articles)

        ignored_kws = session.exec(
            select(IgnoredKeyword).where(
                IgnoredKeyword.website_id == id, IgnoredKeyword.url.is_(None)
            )
        ).all()
        ignored_set = {k.keyword.lower() for k in ignored_kws}
        ignored_ids = {k.keyword.lower(): k.id for k in ignored_kws if k.id}

        table_rows = []
        for r in rows:
            tr = trend_map.get(r["query"], {})
            is_rising = tr.get("trend") == "rising"
            is_green = is_rising and tr.get("recent_impressions", 0) > 500 and tr.get("recent_position", 100) > 8
            row = dict(r, trend=tr.get("trend", "stable"), intent=intent_map.get(r["query"], "informational"),
                       green=is_green, cannibal=r["query"] in cannib_queries,
                       _site_id=id, _days=days, _country=country,
                       _ignored_ids=ignored_ids)
            table_rows.append(row)

        if intent:
            table_rows = [r for r in table_rows if r["intent"] == intent]
        if green_only:
            table_rows = [r for r in table_rows if r["green"]]
        if issues_only:
            table_rows = [r for r in table_rows if r["green"] or r["cannibal"]]

        if export:
            h = ["Keyword", "Clicks", "Impressions", "Position", "CTR", "Trend", "Intent"]
            d = [[r["query"], r.get("total_clicks", r.get("clicks", 0)),
                   r.get("total_impressions", r.get("impressions", 0)),
                   round(r.get("avg_position", r.get("position", 0)), 1),
                   f"{r.get('avg_ctr', r.get('ctr', 0))*100:.1f}%",
                   r["trend"], r["intent"]] for r in table_rows]
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "keywords", export)

        q = (select(GSCAnalytics.country, func.sum(GSCAnalytics.impressions).label("total"))
             .where(GSCAnalytics.site_url == site_url, GSCAnalytics.country != None)
             .group_by(GSCAnalytics.country).order_by(func.sum(GSCAnalytics.impressions).desc()).limit(15))
        countries = [("", "All Countries")]
        for rc in session.exec(q):
            try:
                name = pycountry.countries.get(alpha_3=rc.country.upper()).name
            except:
                name = rc.country.upper()
            countries.append((rc.country, name))

    return Title(f"Keywords - {website.name}"), Main(cls="container page-fade")(
        Div(cls="page-header")(
            Div(cls="page-header-row")(
                Div(cls="flex items-center gap-3 grow min-w-0")(
                    A(icn("arrow-left", "w-4 h-4"), " Dashboard", href=site.to(id=id), cls="link link-hover text-sm shrink-0"),
                    Div(cls="w-px h-6 bg-base-300 shrink-0"),
                    H1("Keyword Analysis", cls="text-2xl font-bold"),
                ),
                Div(cls="page-header actions flex-wrap")(
                    Span(f"{dict(DAYS_OPTIONS).get(days, f'{days} days')} · {dict(countries).get(country, 'All Countries')}",
                          cls="text-sm text-base-content/50 self-center"),
                    Div(cls="dropdown dropdown-end")(
                        Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                        Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                            Li(A("CSV", href=keywords.to(id=id, intent=intent, green_only=green_only, issues_only=issues_only, days=days, country=country, page_url=page_url, export="csv"))),
                            Li(A("Markdown", href=keywords.to(id=id, intent=intent, green_only=green_only, issues_only=issues_only, days=days, country=country, page_url=page_url, export="md"))),
                        ),
                    ),
                ),
            ),
        ),
        # 1. Stat cards
        Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-4")(
            stat_card("Missing from content", f"{missing_from_content:,}", icon=icn("pencil"), accent="warning",
                      hx_get=missing_content_detail.to(id=id, days=days),
                      hx_target="#kw-detail-area", hx_swap="innerHTML",
                      cls="cursor-pointer"),
            stat_card("Quick wins", str(quick_wins), icon=icn("trending-up"), accent="success",
                      hx_get=quick_wins_detail.to(id=id, days=days),
                      hx_target="#kw-detail-area", hx_swap="innerHTML",
                      cls="cursor-pointer"),
            stat_card("Cannibalization issues", str(cannib_total), icon=icn("crosshair"), accent="error",
                      hx_get=cannibalization_detail.to(id=id, days=days),
                      hx_target="#kw-detail-area", hx_swap="innerHTML",
                      cls="cursor-pointer"),
            stat_card("Total tracked keywords", f"{len(rows):,}", icon=icn("clipboard-list"), accent="primary"),
        ),
        Div(id="kw-detail-area", cls="mb-8"),
        # 2. Action queue
        Div(cls="section mb-8")(
            Div(cls="flex items-center gap-2 mb-1")(
                icn("target", "w-5 h-5"),
                H2("Top Actions", cls="section-title m-0"),
            ),
            P("Prioritized by impact (impressions × opportunity)", cls="section-subtitle"),
            _action_queue(actions, days),
        ),
        # 3. Focus keyword validation
        Div(cls="section mb-8")(
            Div(cls="flex items-center gap-2 mb-1")(
                icn("key", "w-5 h-5"),
                H2("Focus Keyword Validation", cls="section-title m-0"),
            ),
            P("Keyword presence in article content and GSC rank tracking", cls="section-subtitle"),
            Div(id="fk-validation-area",
                hx_get=focus_keyword_validation.to(id=id, days=days, country=country),
                hx_trigger="load", hx_swap="innerHTML"),
        ),
        # 4. Full table
        Div(cls="section", id="keywords-section")(
            Div(cls="flex items-center gap-2 mb-1")(
                icn("bar-chart-3", "w-5 h-5"),
                H2("All Tracked Keywords", cls="section-title m-0"),
            ),
            P("GSC query data with filters", cls="section-subtitle"),
            render_keywords_filters(id, intent, green_only, issues_only, days, country, countries,
                                    current_page_url=page_url, pages=top_pages),
            render_keywords_table(table_rows, ignored_set),
            Div(id="keyword-detail", cls="mt-4"),
        ),
        # 5. Ignored keywords management
        Div(cls="section mb-8")(
            Div(cls="flex items-center gap-2 mb-1")(
                icn("eye-off", "w-5 h-5"),
                H2("Ignored Keywords", cls="section-title m-0"),
            ),
            P("Keywords marked as noise will be hidden from keyword analysis.", cls="section-subtitle"),
            Div(id="ignored-list-area", cls="mb-2 flex items-center gap-2")(
                Button(icn("list", "w-4 h-4"), " Show ignored keywords",
                       id="show-ignored-btn",
                       hx_get=ignored_keywords_list.to(id=id, page_url=page_url),
                       hx_target="#ignored-list-area",
                       hx_swap="innerHTML",
                       cls="btn btn-outline btn-xs"),
                 Div(id="detect-btn-area")(
                     Button(icn("sparkles", "w-4 h-4"), " Detect unrelated (select a page first)",
                            cls="btn btn-outline btn-xs", disabled=True)
                     if not page_url else
                     Button(icn("sparkles", "w-4 h-4"), " Detect unrelated",
                            cls="btn btn-outline btn-xs",
                            hx_get=detect_ignored.to(website_id=id, page_url=page_url),
                            hx_target="#ignore-modal-content",
                            hx_swap="innerHTML",
                            hx_indicator="#detect-spinner"),
                ),
            ),
        ),
    ),


@rt
def keywords_rows(id: int, intent: str = "", green_only: bool = False, issues_only: bool = False,
                  days: int = 30, country: str = "", page_url: str = ""):
    """HTMX fragment: just the table rows for filter refreshes."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)

        top_pages = get_top_pages(session, site_url, start, end, country=country or None, limit=50, sort_by="impressions")

        rows = get_top_queries(session, site_url, start, end, country=country or None,
                               page_path=page_url or None, limit=500)
        trends = detect_query_trends(session, site_url, days=days, limit=500)
        intents = classify_page_intents(session, site_url, start, end, country=country or None, limit=500)
        cannib = find_cannibalized(session, id, site_url, start, end)
        cannib_queries = {c["query"] for c in cannib.get("gsc_matches", [])}

        trend_map = {t["query"]: t for t in trends}
        intent_map = {i["query"]: i["intent"] for i in intents}

        table_rows = []
        for r in rows:
            tr = trend_map.get(r["query"], {})
            is_rising = tr.get("trend") == "rising"
            is_green = is_rising and tr.get("recent_impressions", 0) > 500 and tr.get("recent_position", 100) > 8
            row = dict(r, trend=tr.get("trend", "stable"), intent=intent_map.get(r["query"], "informational"),
                       green=is_green, cannibal=r["query"] in cannib_queries,
                       _site_id=id, _days=days, _country=country)
            table_rows.append(row)

        if intent:
            table_rows = [r for r in table_rows if r["intent"] == intent]
        if green_only:
            table_rows = [r for r in table_rows if r["green"]]
        if issues_only:
            table_rows = [r for r in table_rows if r["green"] or r["cannibal"]]

        ignored_kws = session.exec(
            select(IgnoredKeyword).where(
                IgnoredKeyword.website_id == id, IgnoredKeyword.url.is_(None)
            )
        ).all()
        ignored_set = {k.keyword.lower() for k in ignored_kws}
        ignored_ids = {k.keyword.lower(): k.id for k in ignored_kws if k.id}

        for r in table_rows:
            r["_ignored_ids"] = ignored_ids

    countries = [("", "All Countries")]
    try:
        q = (select(GSCAnalytics.country, func.sum(GSCAnalytics.impressions).label("total"))
             .where(GSCAnalytics.site_url == site_url, GSCAnalytics.country != None)
             .group_by(GSCAnalytics.country).order_by(func.sum(GSCAnalytics.impressions).desc()).limit(15))
        for rc in session.exec(q):
            try:
                name = pycountry.countries.get(alpha_3=rc.country.upper()).name
            except Exception:
                name = rc.country.upper()
            countries.append((rc.country, name))
    except Exception:
        pass

    return (
        Div(cls="section", id="keywords-section")(
            Div(cls="flex items-center gap-2 mb-1")(
                icn("bar-chart-3", "w-5 h-5"),
                H2("All Tracked Keywords", cls="section-title m-0"),
            ),
            P("GSC query data with filters", cls="section-subtitle"),
            render_keywords_filters(id, intent, green_only, issues_only, days, country, countries,
                                    current_page_url=page_url, pages=top_pages),
            render_keywords_table(table_rows, ignored_set),
            Div(id="keyword-detail", cls="mt-4"),
        ),
        # OOB updates when page_url changes
        Button(icn("list", "w-4 h-4"), " Show ignored keywords",
               id="show-ignored-btn", hx_swap_oob="true",
               hx_get=ignored_keywords_list.to(id=id, page_url=page_url),
               hx_target="#ignored-list-area",
               hx_swap="innerHTML",
               cls="btn btn-outline btn-xs"),
         Div(id="detect-btn-area", hx_swap_oob="true")(
             Button(icn("sparkles", "w-4 h-4"), " Detect unrelated (select a page first)",
                    cls="btn btn-outline btn-xs", disabled=True)
             if not page_url else
             Button(icn("sparkles", "w-4 h-4"), " Detect unrelated",
                    cls="btn btn-outline btn-xs",
                    hx_get=detect_ignored.to(website_id=id, page_url=page_url),
                    hx_target="#ignore-modal-content",
                    hx_swap="innerHTML",
                    hx_indicator="#detect-spinner"),
        ),
    )


@rt
def focus_keyword_validation(id: int, days: int = 30, country: str = ""):
    """HTMX lazy-load: focus keyword validation table."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        articles = get_articles_by_website(session, id)
        return _focus_keyword_validation(session, id, site_url, start, end, articles)


@rt
def keyword_pages(id: int, query: str, days: int = 30, country: str = ""):
    """HTMX fragment: pages ranking for a keyword."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        pages = session.exec(
            select(GSCAnalytics.page, func.sum(GSCAnalytics.clicks).label("clicks"),
                   func.sum(GSCAnalytics.impressions).label("impressions"),
                   (func.sum(GSCAnalytics.position * GSCAnalytics.impressions) / func.nullif(func.sum(GSCAnalytics.impressions), 0)).label("position"))
            .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == query,
                   GSCAnalytics.date.between(start, end))
            .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(10)
        ).all()
    return Div(
        H3(f"Pages for: {query}", cls="text-lg font-semibold mb-2"),
        Table(
            Thead(Tr(Th("Page"), Th("Clicks"), Th("Impr"), Th("Pos"))),
            Tbody(*[Tr(Td(p.page[:80] + "..." if len(p.page) > 80 else p.page),
                       Td(f"{p.clicks:,}"), Td(f"{p.impressions:,}"), Td(f"{p.position:.1f}"))
                    for p in pages]) if pages else Tr(Td("No data", colspan="4")),
            cls="-zebra",
        ) if pages else P("No ranking pages found.", cls="text-sm text-base-content/60"),
        cls="bg-base-100 shadow-sm rounded-lg p-4",
    )


def render_wins_filters(id: int, current_intent: str, current_days: int, current_country: str, countries: list[tuple[str, str]]):
    return Div(cls="flex flex-wrap items-center gap-2 mb-4")(
        Span("Intent:", cls="text-sm font-medium"),
        Div(cls="join")(
            *[A(INTENT_LABELS[k], href=wins.to(id=id, intent=k, days=current_days, country=current_country),
                cls="join-item btn btn-xs" + (" btn-primary" if k == current_intent else ""))
              for k in INTENTS]
        ),
        Span("Period:", cls="text-sm font-medium ml-2"),
        Div(cls="join")(
            *[A(label, href=wins.to(id=id, intent=current_intent, days=d, country=current_country),
                cls="join-item btn btn-xs" + (" btn-primary" if d == current_days else ""))
              for d, label in DAYS_OPTIONS]
        ),
        Span("Country:", cls="text-sm font-medium ml-2"),
        Form(
            Input(name="id", value=str(id), type="hidden"),
            Input(name="intent", value=current_intent, type="hidden"),
            Input(name="days", value=str(current_days), type="hidden"),
            Select(*[Option(label, value=v, selected=(v == current_country)) for v, label in countries],
                   name="country", cls="select select-sm w-44", onchange="this.form.submit()"),
            action=wins.to(), method="get",
        ),
    )


def render_wins_opportunity_card(r: dict, id: int, site_url: str, start: str, end: str,
                                 url_mappings: list, sess) -> FT:
    """Build one opportunity card with keyword presence check and action."""
    kw = r["query"]
    pos = r["avg_position"]
    progress_pct = max(0, min(100, (20 - pos) / (20 - 10) * 100)) if pos < 20 else 0
    progress_cls = "progress-success" if progress_pct >= 80 else ("progress-warning" if progress_pct >= 40 else "progress-error")
    est_clicks_pos5 = max(0, int(r["total_impressions"] * 0.05 - r["total_clicks"]))

    page_url = None
    try:
        top = sess.exec(
            select(GSCAnalytics.page)
            .where(GSCAnalytics.site_url == site_url, GSCAnalytics.query == kw,
                   GSCAnalytics.date.between(start, end))
            .group_by(GSCAnalytics.page).order_by(func.sum(GSCAnalytics.clicks).desc()).limit(1)
        ).first()
        page_url = top if top else None
    except Exception:
        pass

    mapped_path = ""
    if page_url:
        for m in url_mappings:
            if m.url and page_url.startswith(m.url.rstrip("/")):
                mapped_path = m.file_path.rsplit("/", 1)[-1] if m.file_path else ""
                break

    presence = {"title": None, "h1": None, "body": None}
    if page_url:
        try:
            resp = httpx.get(page_url, timeout=15, follow_redirects=True,
                             headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                html_text = resp.text
                clean = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', html_text, flags=re.IGNORECASE|re.DOTALL)
                kl = kw.lower()
                m = re.search(r'<title[^>]*>(.*?)</title>', html_text, re.IGNORECASE|re.DOTALL)
                presence["title"] = kl in (m.group(1).lower() if m else "")
                m = re.search(r'<h1[^>]*>(.*?)</h1>', html_text, re.IGNORECASE|re.DOTALL)
                presence["h1"] = kl in (m.group(1).lower() if m else "")
                text = re.sub(r'<[^>]+>', ' ', clean)
                text = re.sub(r'\s+', ' ', text).strip()
                presence["body"] = kl in text[:2000].lower()
        except Exception:
            pass

    action_parts = []
    if presence["title"] is False:
        action_parts.append("Add to meta title — biggest CTR impact")
    if presence["h1"] is False:
        action_parts.append("Add to H1 heading")
    if presence["body"] is False:
        action_parts.append("Add keyword naturally to first paragraph")
    if not action_parts:
        action_parts.append("Build 2–3 internal links pointing to this page")
    action_text = action_parts[0]

    check_failed = presence["title"] is None
    trend_icon = TREND_ICONS.get(r.get("trend", "stable"), "→")
    intent_badge = INTENT_LABELS.get(r.get("intent", "informational"), "")

    return Div(cls="section opportunity-card")(
        Div(cls="flex items-start justify-between gap-4")(
            Div(cls="grow min-w-0")(
                Div(cls="flex items-center gap-2 mb-1")(
                    Span(trend_icon, cls=TREND_COLORS.get(r.get("trend", ""), "")),
                    Span(kw, cls="text-sm font-semibold truncate"),
                    Span(intent_badge, cls=f"badge {INTENT_COLORS.get(r.get('intent', ''), 'badge-ghost')} badge-sm shrink-0"),
                ),
                Div(cls="flex items-center gap-4 text-xs text-base-content/50")(
                    Span(f"#{pos:.1f}"),
                    Span(f"{r['total_impressions']:,} imp"),
                    Span(f"{r['avg_ctr']*100:.1f}% CTR"),
                    Span(f"+{est_clicks_pos5:,} clk @ pos 5", cls="text-success font-medium") if est_clicks_pos5 else "",
                ),
            ),
            A("Take Action →", href=article_detail.to(id=id, keyword=kw, url=page_url or ""),
              cls="btn btn-primary btn-sm shrink-0"),
        ),
        Div(cls="mt-2")(
            Progress(cls=f"progress {progress_cls} h-2", value=str(int(progress_pct)), max="100"),
            Div(cls="flex justify-between text-[10px] text-base-content/40 mt-0.5")(
                Span("Top 10" if progress_pct >= 100 else f"{(20-int(pos)):.0f} spots to top 10" if pos < 20 else "20+ spots to top 10"),
                Span(f"#{pos:.1f}"),
            ),
        ),
        Div(cls="flex items-center gap-3 mt-2 text-xs")(
            A(page_url or "#", href=page_url or "#", target="_blank",
              cls="link link-hover truncate text-base-content/50",
              title=page_url or "") if page_url else Span("No URL data", cls="text-base-content/30"),
            Span(mapped_path, cls="text-base-content/30 truncate") if mapped_path else "",
        ),
        Div(cls="mt-1.5 text-xs")(
            icn("alert-triangle", "w-4 h-4 text-warning") if check_failed else Span(""),
            A(action_text if not check_failed else "Open page to check manually →",
              href=page_url or "#", target="_blank",
              cls="link link-hover" + (" text-warning" if check_failed else " text-base-content/60")),
        ),
    )


@rt
def wins(id: int, intent: str = "", days: int = 30, country: str = "", rows_only: bool = False, export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return (P("Website not found") if rows_only
                    else Titled("Website not found", P("Website not found")))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)

        rows = get_wins(session, site_url, start, end, country=country or None, limit=200)
        trends = detect_query_trends(session, site_url, days=days, limit=500)
        intents = classify_page_intents(session, site_url, start, end, country=country or None, limit=500)
        trend_map = {t["query"]: t for t in trends}
        intent_map = {i["query"]: i["intent"] for i in intents}
        for r in rows:
            r["trend"] = trend_map.get(r["query"], {}).get("trend", "stable")
            r["intent"] = intent_map.get(r["query"], "informational")

        if intent:
            rows = [r for r in rows if r["intent"] == intent]

        if export:
            h = ["Keyword", "Clicks", "Impressions", "Position", "CTR", "Trend", "Intent"]
            d = [[r["query"], r["total_clicks"], r["total_impressions"],
                   round(r["avg_position"], 1), f"{r['avg_ctr']*100:.1f}%",
                   r["trend"], r["intent"]] for r in rows]
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "wins", export)

        if rows_only:
            return render_wins_rows(rows)

        # Stats
        total_opps = len(rows)
        avg_pos = (sum((r["avg_position"] or 0) * r["total_impressions"] for r in rows) / sum(r["total_impressions"] for r in rows)) if sum(r["total_impressions"] for r in rows) else 0
        est_clicks_total = sum(max(0, int(r["total_impressions"] * 0.05 - r["total_clicks"])) for r in rows)

        # URL mappings
        url_mappings = get_url_mapping(session, id)

        q = (select(GSCAnalytics.country, func.sum(GSCAnalytics.impressions).label("total"))
             .where(GSCAnalytics.site_url == site_url, GSCAnalytics.country != None)
             .group_by(GSCAnalytics.country).order_by(func.sum(GSCAnalytics.impressions).desc()).limit(15))
        countries = [("", "All Countries")]
        for rc in session.exec(q):
            try:
                name = pycountry.countries.get(alpha_3=rc.country.upper()).name
            except:
                name = rc.country.upper()
            countries.append((rc.country, name))

    return Title(f"Wins - {website.name}"), Main(cls="container page-fade")(
        Div(cls="page-header")(
            Div(cls="page-header-row")(
                Div(cls="grow min-w-0")(
                    H1("Opportunity Action Center", cls="text-2xl font-bold truncate"),
                    P(f"High-impression, low-ranking keyword opportunities for {website.url}",
                      cls="text-sm text-base-content/60"),
                ),
                Span(cls="grow"),
                Div(cls="dropdown dropdown-end")(
                    Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                    Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                        Li(A("CSV", href=wins.to(id=id, intent=intent, days=days, country=country, export="csv"))),
                        Li(A("Markdown", href=wins.to(id=id, intent=intent, days=days, country=country, export="md"))),
                    ),
                ),
            ),
        ),
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-6 inline-block"),
        Div(cls="stat-cards-grid mb-8")(
            stat_card("Total Opportunities", f"{total_opps:,}", icon=icn("target"), accent="primary"),
            stat_card("Avg Position", f"{avg_pos:.1f}",
                      delta=f"Target: 10.0" if avg_pos > 10 else "In top 10!",
                      delta_positive=avg_pos <= 10, icon=icn("map-pin"), accent="warning"),
            stat_card("Est. Clicks at Pos 5", f"+{est_clicks_total:,}",
                      delta=f"Across {total_opps} keywords", icon=icn("mouse-pointer-click"), accent="success"),
        ),
        render_wins_filters(id, intent, days, country, countries),
        Div(cls="space-y-3")(
            *[render_wins_opportunity_card(r, id, site_url, start, end, url_mappings, session) for r in rows]
        ),
    ),


COVERAGE_FIXES = {
    "Crawled - currently not indexed": ("Improve content quality or add internal links to this page",
                                        "Ensure the page offers unique value, add 2-3 contextual internal links from related pages."),
    "Excluded by noindex tag": ("Remove noindex from the page meta tags",
                                "Remove <meta name=\"robots\" content=\"noindex\"> or the X-Robots-Tag HTTP header."),
    "Duplicate without canonical": ("Add a canonical tag pointing to the preferred URL",
                                    "Add <link rel=\"canonical\" href=\"...\"> to tell Google which version to index."),
    "Soft 404": ("Return proper content or redirect to a relevant page",
                 "The page returns a success status but suggests \"not found\" to Google. Serve real content or a proper 301."),
    "Page with redirect": ("Update internal links to point directly to the final URL",
                           "Replace redirect chains with direct links to the canonical destination."),
    "Not found (404)": ("Restore the page or set up a 301 redirect",
                        "If the page is gone, set up a 301 redirect to the closest relevant page."),
    "Blocked by robots.txt": ("Update robots.txt to allow crawling",
                              "Remove the page URL pattern from the Disallow directives in robots.txt."),
    "Submitted URL not selected": ("Improve content quality and internal linking",
                                   "Google found the URL but chose not to index it. Review content depth and site structure."),
    "Alternate page (not canonical)": ("Set a canonical tag or remove the alternate page",
                                       "Either make this page canonical or remove it if it duplicates another page."),
    "Discovered - currently not indexed": ("Add internal links and improve content",
                                           "Google found the URL but hasn't crawled it yet. Add links from indexed pages."),
    "URL is unknown to Google": ("Submit the URL via GSC or add links from indexed pages",
                                 "The page hasn't been discovered yet. Submit it in GSC or link from an indexed page."),
}
COVERAGE_DEFAULT = ("Review the page manually in Google Search Console",
                    "Check the URL in GSC's URL Inspection tool for specific guidance.")


def render_index_stats_cards(total, indexed, not_indexed):
    unknown = total - indexed - not_indexed
    pct_nix = not_indexed / total * 100 if total else 0
    cards = [
        stat_card("Total Pages Checked", f"{total:,}", icon=icn("file-text"), accent="info"),
        stat_card("Indexed", f"{indexed:,}", icon=icn("check-circle"), accent="success"),
        stat_card("Not Indexed", f"{not_indexed:,}",
                  delta=f"{pct_nix:.0f}% of total" if not_indexed else "",
                  delta_positive=pct_nix <= 10,
                  icon=icn("x-circle"), accent="error" if pct_nix > 10 else "info"),
    ]
    if unknown:
        cards.append(stat_card("Unknown", f"{unknown:,}", icon=icn("alert-triangle"), accent="warning"))
    return Div(cls="stat-cards-grid mb-8")(*cards)


def render_index_history_sparkline(session, site_url):
    try:
        from sqlalchemy import case as _case
        rows = session.exec(
            select(func.date(IndexStatus.checked_at).label("d"),
                   func.sum(_case((IndexStatus.verdict == "PASS", 1), else_=0)).label("idx"))
            .where(IndexStatus.site_url == site_url)
            .group_by(func.date(IndexStatus.checked_at))
            .order_by(func.date(IndexStatus.checked_at))
        ).all()
    except Exception:
        rows = []
    if len(rows) < 2:
        return None
    vals = [int(r.idx) for r in rows]
    mx = max(vals) if vals else 1
    return Div(cls="section mb-6")(
        Div(cls="flex items-center gap-2 mb-2")(
            icn("trending-up", "w-5 h-5"),
            H3("Indexed Pages Over Time", cls="section-title m-0"),
        ),
        Div(cls="flex items-end gap-[2px] h-10")(
            *[Div(style=f"height: {v/mx*100:.0f}%; width: {(800/len(vals)):.0f}px",
                  cls="bg-success/60 rounded-t hover:bg-success transition-colors shrink-0",
                  title=f"{r.d}: {int(r.idx)} indexed") for r, v in zip(rows, vals)]
        ),
        Div(cls="flex justify-between text-[10px] text-base-content/40 mt-0.5")(
            Span(rows[0].d), Span(rows[-1].d),
        ),
    )


def render_index_reason_group(id: int, reason, pages):
    count = len(pages)
    group_id = f"idx-group-{hash(reason) % 10000}"
    fix, explanation = COVERAGE_FIXES.get(reason, COVERAGE_DEFAULT)
    show_urls = pages[:5]
    remaining = count - len(show_urls)
    return Div(cls="card bg-base-100 shadow-sm rounded-xl", id=f"reason-{group_id}")(
        Div(cls="card-body")(
            Div(cls="flex items-start justify-between gap-3")(
                Div(cls="grow min-w-0")(
                    H3(cls="card-title text-sm")(icn("alert-triangle", "w-4 h-4"), Span(f" {reason}"), Span(f"({count})", cls="text-base-content/40 font-normal text-xs")),
                    P(explanation, cls="text-xs text-base-content/60 mt-1"),
                ),
                Form(
                    Input(name="id", value=str(id), type="hidden"),
                    Input(name="reason", value=reason, type="hidden"),
                    Btn("Re-check", cls="btn btn-outline btn-xs", type="submit"),
                    hx_post=index_refresh.to(),
                    hx_target=f"#reason-{group_id}",
                    hx_swap="outerHTML",
                    hx_confirm=f"Re-check {count} pages in '{reason}' group?",
                ),
            ),
            Div(cls="mt-2 text-xs")(
                Span("Fix: ", cls="font-semibold"), Span(fix),
            ),
            Div(cls="mt-3 space-y-1", id=f"urls-{group_id}")(
                *[Div(cls="flex items-center gap-2")(
                    icn("link", "w-3 h-3 shrink-0"),
                    A(p.page_url.rsplit("/", 1)[-1][:40] or p.page_url[:40],
                      href=p.page_url, target="_blank",
                      cls="link link-hover truncate text-xs",
                      title=p.page_url),
                    Span(p.verdict, cls="badge badge-error badge-xs shrink-0"),
                ) for p in show_urls]
                + ([A(f"+{remaining} more URLs in this group",
                      cls="text-[10px] link link-hover text-base-content/40 ml-5",
                      hx_get=index_group_urls.to(id=id, reason=reason),
                      hx_target=f"#urls-{group_id}",
                      hx_swap="innerHTML",
                      hx_trigger="click",
                  )] if remaining > 0 else [])
            ),
            Div(cls="mt-2",
                id=f"history-{group_id}"),
        ),
    )


def render_indexed_table(pages):
    if not pages:
        return P("No indexed pages to show.", cls="text-sm text-base-content/50 italic")
    return Div(cls="overflow-x-auto")(
        Div(cls="flex items-center gap-2 mb-2")(
            icn("check-circle", "w-5 h-5"),
            H3(f"Indexed Pages ({len(pages)})", cls="section-title m-0"),
        ),
        Table(cls="table table-sm table-zebra")(
            Thead(Tr(Th("Page URL"), Th("Last Crawl"), Th("Indexing State"))),
            Tbody(*[
                Tr(
                    Td(A(p.page_url.rsplit("/", 1)[-1][:50] or p.page_url[:50],
                         href=p.page_url, target="_blank",
                         cls="link link-hover text-xs truncate inline-block max-w-xs",
                         title=p.page_url)),
                    Td(p.last_crawl_time[:10] if p.last_crawl_time else "—", cls="text-xs"),
                    Td(Span(p.indexing_state or "—", cls="badge badge-ghost badge-xs")),
                ) for p in pages
            ]),
        ),
    )


def render_index_check_progress(id: int):
    prog = _index_check_progress.get(id)
    if not prog:
        return P("No check in progress", cls="text-sm")
    if prog["status"] == "fetching":
        return Div(
            Progress(cls="-primary w-full", value="0", max="100"),
            Span("Fetching sitemap...", cls="text-sm"),
            hx_get=index_check_progress.to(id=id),
            hx_trigger="every 2s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "running":
        pct = int(prog["done"] / prog["total"] * 100) if prog["total"] else 0
        return Div(
            Progress(cls="-primary w-full", value=str(pct), max="100"),
            Span(f"Checked {prog['done']}/{prog['total']} pages ({pct}%) — {prog['successful']} ok, {prog['failed']} failed", cls="text-sm"),
            hx_get=index_check_progress.to(id=id),
            hx_trigger="every 2s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "done":
        return Div(
            Progress(cls="-success w-full", value="100", max="100"),
            Span(f"Done: {prog['successful']} pages checked, {prog['failed']} failed. ", cls="text-sm text-success"),
            Link("Refresh", href=index_status.to(id=id), cls="-primary ml-2"),
        )
    if prog["status"] == "error":
        return Alert(Span(prog["msg"]), cls="-error")


@rt
def index_check_start(id: int, sitemap_url: str):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
    _index_check_progress[id] = {"status": "fetching"}
    Thread(target=_run_index_check, args=(id, site_url, sitemap_url), daemon=True).start()
    return Div(
        Progress(cls="-primary w-full", value="0", max="100"),
        Span("Checking sitemap...", cls="text-sm"),
        hx_get=index_check_progress.to(id=id),
        hx_trigger="every 2s",
        hx_target="this",
        hx_swap="outerHTML",
    )


@rt
def index_check_progress(id: int):
    return render_index_check_progress(id)


@rt
def index_page_history(id: int, page_url: str):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        history = get_index_history(session, page_url)
    if not history:
        return P("No history for this page.", cls="text-sm text-base-content/60")
    return Div(cls="bg-base-200 rounded-lg p-4")(
        H3(f"History: {page_url[:80]}{'...' if len(page_url) > 80 else ''}", cls="text-sm font-semibold mb-2"),
        Div(cls="overflow-x-auto")(
            Table(
                Thead(Tr(Th("Checked At"), Th("Verdict"), Th("Coverage State"), Th("Last Crawl"), Th("Indexing"), Th("Robots"))),
                Tbody(*[
                    Tr(
                        Td(h.checked_at.strftime("%Y-%m-%d %H:%M") if h.checked_at else "—"),
                        Td(Span(h.verdict, cls="badge badge-sm " + ("badge-success" if h.verdict == "PASS" else "badge-error"))),
                        Td(h.coverage_state or "—"),
                        Td(h.last_crawl_time[:10] if h.last_crawl_time else "—"),
                        Td(h.indexing_state or "—"),
                        Td(h.robots_txt_state or "—"),
                    ) for h in history
                ]),
                cls="-zebra text-xs",
            ),
        ),
    )


@rt
def index_status(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"

        all_pages = get_index_status(session, site_url)
        indexed = [p for p in all_pages if p.verdict == "PASS"]
        not_indexed = [p for p in all_pages if p.verdict != "PASS"]
        grouped = get_not_indexed_by_reason(session, site_url)
        sparkline = render_index_history_sparkline(session, site_url)

    return Title(f"Index Status - {website.name}"), Main(cls="container page-fade")(
        Div(cls="page-header")(
            Div(cls="page-header-row")(
                Div(cls="grow min-w-0")(
                    H1("Index Health Center", cls="text-2xl font-bold truncate"),
                    P(f"{website.url}", cls="text-sm text-base-content/60"),
                ),
            ),
        ),
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-6 inline-block"),
        sparkline or "",
        render_index_stats_cards(len(all_pages), len(indexed), len(not_indexed)),
        Div(cls="section mb-6")(
            Div(cls="flex items-start justify-between gap-4 mb-3")(
                Div(cls="grow")(
                    Div(cls="flex items-center gap-2")(
                        icn("search", "w-5 h-5"),
                        H2("Check Indexing", cls="section-title m-0"),
                    ),
                    P("Fetch all pages from a sitemap and re-check their indexing status via GSC.",
                      cls="section-subtitle"),
                ),
                Form(
                    Input(name="id", value=str(id), type="hidden"),
                    Div(cls="flex gap-2")(
                        Input(name="sitemap_url", placeholder="https://example.com/sitemap.xml", required=True,
                              cls="input input-bordered input-sm flex-1 w-72"),
                        Btn("Start Check", cls="btn btn-primary btn-sm", type="submit"),
                    ),
                    hx_post=index_check_start.to(),
                    hx_target="#index-check-area",
                    hx_swap="innerHTML",
                ),
            ),
            Div(id="index-check-area", cls="mt-2"),
        ),
        H2(icn("alert-triangle", "w-5 h-5 inline"), " Not Indexed — Needs Action", cls="text-lg font-semibold mb-3") if grouped else "",
        Div(cls="space-y-4 mb-8")(
            *[render_index_reason_group(id, reason, pages) for reason, pages in grouped.items()]
        ) if grouped else (
            empty_state(icn("check-circle"), "All Pages Indexed", "No indexing issues found for this site.", "") if all_pages
            else empty_state(icn("search"), "No Data Yet", "Run an index check from the section above.", "")
        ),
        Div(cls="mb-6")(
            Div(cls="flex items-center gap-2 mb-3")(
                icn("clipboard-list", "w-5 h-5"),
                H2("Page History Lookup", cls="section-title m-0"),
            ),
            P("Look up full index check history for a specific page URL.", cls="section-subtitle"),
            Form(
                Input(name="id", value=str(id), type="hidden"),
                Div(cls="flex gap-2")(
                    Input(name="page_url", placeholder="https://example.com/page", required=True,
                          cls="input input-bordered input-sm flex-1 w-72"),
                    Btn("View History", cls="btn btn-primary btn-sm", type="submit"),
                ),
                hx_post=index_page_history.to(),
                hx_target="#page-history-area",
                hx_swap="innerHTML",
            ),
            Div(id="page-history-area", cls="mt-2"),
        ),
        render_indexed_table(indexed) if indexed else "",
    ),


@rt
def index_group_urls(id: int, reason: str):
    """Return all page URLs for a coverage reason group (HTMX target)."""
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        all_pages = get_not_indexed_by_reason(session, site_url).get(reason, [])
    return Div(cls="space-y-1")(
        *[Div(cls="flex items-center gap-2")(
            icn("link", "w-3 h-3 shrink-0"),
            A(p.page_url.rsplit("/", 1)[-1][:40] or p.page_url[:40],
              href=p.page_url, target="_blank",
              cls="link link-hover truncate text-xs",
              title=p.page_url),
            Span(p.verdict, cls="badge badge-error badge-xs shrink-0"),
        ) for p in all_pages]
    )


@rt
def index_refresh(id: int, reason: str):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        pages = [p for p in get_not_indexed_by_reason(session, site_url).get(reason, [])
                 if not getattr(p, 'refreshed', False)]
        secrets = CONFIG_DIR / "client_secrets.json"
        auth = GSCAuth(secrets_file=str(secrets))
        try:
            auth.get_credentials()
        except ValueError:
            return Alert(Span("GSC not authenticated — run a sync first."), cls="alert-error")
        refreshed = 0
        failed = 0
        for p in pages[:50]:
            try:
                store_index_status(session, auth, site_url, p.page_url)
                p.refreshed = True
                refreshed += 1
            except Exception:
                failed += 1
        # Re-fetch grouped data
        all_pages = get_index_status(session, site_url)
        not_indexed = [p for p in all_pages if p.verdict != "PASS"]
        grouped = get_not_indexed_by_reason(session, site_url)
        new_pages = grouped.get(reason, [])
    return Div(
        Div(cls="alert alert-success mb-3 text-sm")(Span(f"Re-checked {refreshed} pages ({failed} failed)")),
        render_index_reason_group(id, reason, new_pages),
    )


COUNTRY_SORT_OPTIONS = [
    ("clicks", "Most Clicks"),
    ("impressions", "Most Impressions"),
    ("ctr", "Best CTR"),
    ("position", "Best Position"),
]


def _country_name(code):
    try:
        return pycountry.countries.get(alpha_3=code.upper()).name
    except AttributeError:
        return code.upper()


def _is_underperforming(r, site_avg_ctr):
    return (r["impressions"] > 1000 and r["avg_ctr"] and site_avg_ctr and
            r["avg_ctr"] < site_avg_ctr * 0.5)


def _render_ctr_vs_site(ctr, site_avg_ctr, impressions):
    if not ctr or not site_avg_ctr:
        return Span("—", cls="text-base-content/40")
    ratio = ctr / site_avg_ctr
    if ratio < 0.5 and impressions > 1000:
        return Span(f"{ratio:.1f}x", cls="text-error font-semibold")
    elif ratio > 1.5:
        return Span(f"{ratio:.1f}x", cls="text-success font-semibold")
    return Span(f"{ratio:.1f}x", cls="text-base-content/60")


def render_country_stats(rows, site_avg_ctr):
    total_clicks = sum(r["clicks"] for r in rows)
    total_impressions = sum(r["impressions"] for r in rows)
    underperforming = sum(1 for r in rows if _is_underperforming(r, site_avg_ctr))
    return Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6")(
        stat_card("Countries", len(rows), icon=icn("globe")),
        stat_card("Total Clicks", f"{total_clicks:,}", icon=icn("mouse-pointer-click")),
        stat_card("Total Impressions", f"{total_impressions:,}", icon=icn("eye")),
        stat_card("Underperforming", underperforming, icon=icn("alert-triangle"), accent="error"),
    )


def render_country_filters(id, current_sort, current_days, current_page_url):
    return Div(cls="flex flex-wrap items-center gap-2 mb-4")(
        Span("Sort:", cls="text-sm font-medium"),
        Div(cls="join")(
            *[A(label, href=countries.to(id=id, sort=key, days=current_days, page_url=current_page_url),
                cls="join-item btn btn-xs" + (" btn-primary" if key == current_sort else ""))
              for key, label in COUNTRY_SORT_OPTIONS]
        ),
        Span("Period:", cls="text-sm font-medium ml-2"),
        Div(cls="join")(
            *[A(label, href=countries.to(id=id, sort=current_sort, days=d, page_url=current_page_url),
                cls="join-item btn btn-xs" + (" btn-primary" if d == current_days else ""))
              for d, label in DAYS_OPTIONS]
        ),
        Span("Page:", cls="text-sm font-medium ml-2"),
        Form(
            Input(name="id", value=str(id), type="hidden"),
            Input(name="sort", value=current_sort, type="hidden"),
            Input(name="days", value=str(current_days), type="hidden"),
            Input(name="page_url", value=current_page_url,
                  placeholder="https://...", cls="input input-bordered input-xs w-44"),
            action=countries.to(), method="get",
        ),
    )


def render_country_table(rows, site_avg_ctr):
    if not rows:
        return P("No country data for this period.", cls="text-sm text-base-content/60")
    total_clicks = sum(r["clicks"] for r in rows)
    return Div(cls="overflow-x-auto")(
        Table(
            Thead(Tr(Th("#"), Th("Country"), Th("Clicks"), Th("Share"), Th("Impr"), Th("Pos"), Th("CTR"), Th("vs Site Avg"))),
            Tbody(*[
                Tr(
                    Td(str(i + 1)),
                    Td(_country_name(r["country"])),
                    Td(f"{r['clicks']:,}"),
                    Td(f"{(r['clicks'] / total_clicks * 100):.1f}%" if total_clicks else "0%"),
                    Td(f"{r['impressions']:,}"),
                    Td(f"{r['avg_position']:.1f}" if r["avg_position"] else "—"),
                    Td(f"{r['avg_ctr'] * 100:.1f}%" if r["avg_ctr"] else "—"),
                    Td(_render_ctr_vs_site(r["avg_ctr"], site_avg_ctr, r["impressions"])),
                    cls="hover:bg-base-200" + (" bg-warning/10" if _is_underperforming(r, site_avg_ctr) else ""),
                ) for i, r in enumerate(rows)
            ]),
            cls="-zebra",
        ),
    )


@rt
def countries(id: int, sort: str = "clicks", days: int = 30, page_url: str = "", export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        rows = get_country_breakdown(session, site_url, start, end,
                                     page_url=page_url or None, limit=50)

        key = {"clicks": "clicks", "impressions": "impressions",
               "ctr": "avg_ctr", "position": "avg_position"}.get(sort, "clicks")
        reverse = sort != "position"
        rows.sort(key=lambda r: r[key] or 0, reverse=reverse)

        total_clicks = sum(r["clicks"] for r in rows)
        total_impressions = sum(r["impressions"] for r in rows)
        site_avg_ctr = (total_clicks / total_impressions) if total_impressions else None

        if export:
            h = ["Country", "Clicks", "Share", "Impressions", "Position", "CTR"]
            d = []
            for r in rows:
                try:
                    cname = pycountry.countries.get(alpha_3=r["country"].upper()).name
                except:
                    cname = r["country"].upper()
                share = f"{r['clicks']/total_clicks*100:.1f}%" if total_clicks else "0%"
                ctr = f"{r['avg_ctr']*100:.1f}%" if r.get("avg_ctr") is not None else ""
                d.append([cname, r["clicks"], share, r["impressions"],
                          round(r["avg_position"], 1), ctr])
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "countries", export)

    return Title(f"Country Breakdown - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4"),
        Div(cls="flex items-center gap-2 mb-4")(
            H1("Country Breakdown", cls="text-2xl font-bold mb-1"),
            Span(cls="grow"),
            Div(cls="dropdown dropdown-end ml-auto")(
                Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                    Li(A("CSV", href=countries.to(id=id, sort=sort, days=days, page_url=page_url, export="csv"))),
                    Li(A("Markdown", href=countries.to(id=id, sort=sort, days=days, page_url=page_url, export="md"))),
                ),
            ),
        ),
        P(f"{website.url} — {dict(DAYS_OPTIONS).get(days, f'{days} days')}", cls="text-base-content/60 mb-4"),
        render_country_filters(id, sort, days, page_url),
        render_country_stats(rows, site_avg_ctr),
        render_country_table(rows, site_avg_ctr),
    ),


def _enrich_page_metrics(session, site_url, query, pages, start, end):
    if not pages:
        return {}
    result = session.exec(
        select(
            GSCAnalytics.page,
            func.sum(GSCAnalytics.clicks).label("clicks"),
            func.sum(GSCAnalytics.impressions).label("impressions"),
            (func.sum(GSCAnalytics.position * GSCAnalytics.impressions) / func.nullif(func.sum(GSCAnalytics.impressions), 0)).label("avg_position"),
        ).where(
            GSCAnalytics.site_url == site_url,
            GSCAnalytics.query == query,
            GSCAnalytics.date.between(start, end),
            GSCAnalytics.page.in_(pages),
        ).group_by(GSCAnalytics.page)
    ).all()
    return {r.page: {"clicks": r.clicks or 0, "impressions": r.impressions or 0,
                     "avg_position": round(r.avg_position, 1) if r.avg_position else None}
            for r in result}


def render_cannibal_group(group, metrics_map, source_label):
    kw = group.get("keyword") or group.get("query", "")
    pages = group.get("pages", [])
    return Div(cls="mb-4 p-4 bg-base-100 shadow-sm rounded-lg")(
        Div(cls="flex items-center justify-between mb-2")(
            H3(kw, cls="font-semibold text-base"),
            Span(f"{len(pages)} pages · {source_label}", cls="text-xs text-base-content/40"),
        ),
        Div(cls="overflow-x-auto")(
            Table(
                Thead(Tr(Th("Page"), Th("Clicks"), Th("Impr"), Th("Pos"))),
                Tbody(*[
                    Tr(
                        Td(A(p[:70] + ("..." if len(p) > 70 else ""),
                             href=p, target="_blank", cls="link link-primary text-sm")),
                        Td(f"{metrics_map.get(p, {}).get('clicks', 0):,}"),
                        Td(f"{metrics_map.get(p, {}).get('impressions', 0):,}"),
                        Td(str(metrics_map.get(p, {}).get("avg_position") or "—")),
                    ) for p in pages
                ]),
                cls="-zebra text-sm",
            ),
        ),
    )


@rt
def canb(id: int, days: int = 30, export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        cannib = find_cannibalized(session, id, site_url, start, end)
        exact = cannib.get("exact_matches", [])
        gsc = cannib.get("gsc_matches", [])

        for group in exact:
            group["metrics"] = _enrich_page_metrics(session, site_url, group["keyword"],
                                                    group["pages"], start, end)
        for group in gsc:
            group["metrics"] = _enrich_page_metrics(session, site_url, group["query"],
                                                    group["pages"], start, end)

        if export:
            h = ["Source", "Keyword", "Page", "Clicks", "Impressions", "Position"]
            d = []
            for g in exact:
                kw = g.get("keyword", "")
                for p in g.get("pages", []):
                    m = g["metrics"].get(p, {})
                    d.append(["exact", kw, p, m.get("clicks", 0), m.get("impressions", 0),
                              m.get("avg_position", "—")])
            for g in gsc:
                kw = g.get("query", "")
                for p in g.get("pages", []):
                    m = g["metrics"].get(p, {})
                    d.append(["gsc", kw, p, m.get("clicks", 0), m.get("impressions", 0),
                              m.get("avg_position", "—")])
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "cannibalization", export)

    total = len(exact) + len(gsc)
    return Title(f"Cannibalization - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4"),
        Div(cls="flex items-center gap-2 mb-4")(
            H1("Cannibalization", cls="text-2xl font-bold mb-1"),
            Span(cls="grow"),
            Div(cls="dropdown dropdown-end ml-auto")(
                Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                    Li(A("CSV", href=canb.to(id=id, days=days, export="csv"))),
                    Li(A("Markdown", href=canb.to(id=id, days=days, export="md"))),
                ),
            ),
        ),
        P(f"{website.url} — {dict(DAYS_OPTIONS).get(days, f'{days} days')}", cls="text-base-content/60 mb-4"),
        Div(cls="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6")(
            stat_card("Total Groups", total, icon=icn("crosshair")),
            stat_card("Exact Keyword Matches", len(exact), icon=icn("target"), accent="warning"),
            stat_card("GSC Ranking Overlap", len(gsc), icon=icn("refresh-cw"), accent="info"),
        ) if total else P("No cannibalization detected.", cls="text-sm text-success"),
        Div(cls="space-y-4")(
            *[render_cannibal_group(g, g["metrics"], "focus keyword")
              for g in exact],
            *[render_cannibal_group(g, g["metrics"], "GSC overlap")
              for g in gsc],
        ) if total else "",
    ),


FAQ_SORT_OPTIONS = [
    ("impressions", "Most Impressions"),
    ("clicks", "Most Clicks"),
    ("position", "Best Position"),
]


def render_faq_filters(id, current_sort, current_days, current_page_url):
    return Div(cls="flex flex-wrap items-center gap-2 mb-4")(
        Span("Sort:", cls="text-sm font-medium"),
        Div(cls="join")(
            *[A(label, href=faq.to(id=id, sort=key, days=current_days, page_url=current_page_url),
                cls="join-item btn btn-xs" + (" btn-primary" if key == current_sort else ""))
              for key, label in FAQ_SORT_OPTIONS]
        ),
        Span("Period:", cls="text-sm font-medium ml-2"),
        Div(cls="join")(
            *[A(label, href=faq.to(id=id, sort=current_sort, days=d, page_url=current_page_url),
                cls="join-item btn btn-xs" + (" btn-primary" if d == current_days else ""))
              for d, label in DAYS_OPTIONS]
        ),
        Span("Page:", cls="text-sm font-medium ml-2"),
        Form(
            Input(name="id", value=str(id), type="hidden"),
            Input(name="sort", value=current_sort, type="hidden"),
            Input(name="days", value=str(current_days), type="hidden"),
            Input(name="page_url", value=current_page_url,
                  placeholder="https://...", cls="input input-bordered input-xs w-44"),
            action=faq.to(), method="get",
        ),
    )


def render_faq_table(rows):
    if not rows:
        return P("No FAQ-type queries found for this period.", cls="text-sm text-base-content/60")
    return Div(cls="overflow-x-auto")(
        Table(
            Thead(Tr(Th("#"), Th("Question"), Th("Impr"), Th("Clicks"), Th("Pos"))),
            Tbody(*[
                Tr(
                    Td(str(i + 1)),
                    Td(r["query"], cls="font-medium"),
                    Td(f"{r['total_impressions']:,}"),
                    Td(f"{r['total_clicks']:,}"),
                    Td(f"{r['avg_position']:.1f}"),
                ) for i, r in enumerate(rows)
            ]),
            cls="-zebra",
        ),
    )


@rt
def faq(id: int, sort: str = "impressions", days: int = 30, page_url: str = "", export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=days)
        rows = get_top_queries(session, site_url, start, end,
                               page_path=page_url or None, limit=200,
                               sort_by="impressions")
        faqs = extract_faq_queries(rows)
        faq_set = set(faqs)
        faq_rows = [r for r in rows if r["query"] in faq_set]

        key = {"impressions": "total_impressions", "clicks": "total_clicks",
               "position": "avg_position"}.get(sort, "total_impressions")
        reverse = sort != "position"
        faq_rows.sort(key=lambda r: r[key] or 0, reverse=reverse)

        if export:
            h = ["Question", "Impressions", "Clicks", "Position"]
            d = [[r["query"], r["total_impressions"], r["total_clicks"],
                   round(r["avg_position"], 1)] for r in faq_rows]
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "faq", export)

    total_imp = sum(r["total_impressions"] for r in faq_rows)
    total_clicks = sum(r["total_clicks"] for r in faq_rows)
    days_label = dict(DAYS_OPTIONS).get(days, f"{days} days")
    page_label = f" — {page_url}" if page_url else ""
    return Title(f"FAQ Opportunities - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4"),
        Div(cls="flex items-center gap-2 mb-4")(
            H1("FAQ Schema Opportunities", cls="text-2xl font-bold mb-1"),
            Span(cls="grow"),
            Div(cls="dropdown dropdown-end ml-auto")(
                Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                    Li(A("CSV", href=faq.to(id=id, sort=sort, days=days, page_url=page_url, export="csv"))),
                    Li(A("Markdown", href=faq.to(id=id, sort=sort, days=days, page_url=page_url, export="md"))),
                ),
            ),
        ),
        P(f"Questions people search for that could become FAQ schema on your pages — {days_label}{page_label}",
          cls="text-base-content/60 mb-4"),
        Div(cls="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6")(
            stat_card("FAQ Queries", len(faq_rows), icon=icn("help-circle")),
            stat_card("Total Impressions", f"{total_imp:,}", icon=icn("eye"), accent="info"),
            stat_card("Total Clicks", f"{total_clicks:,}", icon=icn("mouse-pointer-click"), accent="success"),
        ),
        render_faq_filters(id, sort, days, page_url),
        render_faq_table(faq_rows),
    ),


def _render_mover_row(m):
    change = m.get("change", 0)
    is_improvement = change < 0
    icon = "▲" if is_improvement else "▼"
    color = "text-success" if is_improvement else "text-error"
    return Div(cls="flex items-center justify-between text-sm")(
        Span(m["query"], cls="truncate max-w-[200px]"),
        Span(f"{icon} {abs(change):.1f} pos", cls=f"{color} font-medium"),
    )


def _compute_dominance_index(keywords_data):
    if not keywords_data:
        return 0, "No data"
    impressions = sum(d.get("impressions", 0) for d in keywords_data if d.get("avg_position") is not None)
    if not impressions:
        return 0, "No position data"
    avg_pos = sum(d["avg_position"] * d.get("impressions", 0) for d in keywords_data if d.get("avg_position") is not None) / impressions
    score = max(0, round(100 - (avg_pos - 1) * 100 / 19))
    label = "Excellent" if score >= 80 else "Good" if score >= 60 else "Fair" if score >= 40 else "Needs Work"
    return score, label


def _render_position_history(history):
    if not history:
        return P("No position data yet.", cls="text-xs text-base-content/40")
    recent = history[-30:]
    positions = [h.get("avg_position") for h in recent if h.get("avg_position")]
    min_pos = min(positions) if positions else 1
    max_pos = max(positions) if positions else 20
    pos_range = max(max_pos - min_pos, 5)
    return Div(
        Div(cls="flex gap-0.5 items-end h-7", style="position: relative;")(
            *[_render_position_bar(h.get("avg_position"), h.get("date", ""), min_pos, pos_range)
              for h in recent]
        ),
        Div(cls="flex justify-between text-[10px] text-base-content/30 mt-0.5")(
            Span(recent[0]["date"][5:] if recent else ""),
            Span(f"pos {min_pos:.0f}–{max_pos:.0f}"),
            Span(recent[-1]["date"][5:] if recent else ""),
        ),
    )


def _render_position_bar(pos, date, min_pos=1, pos_range=10):
    if not pos:
        return Div(cls="w-3 h-1 bg-base-300 rounded", data_tip="no data")
    rel = (pos - min_pos) / pos_range if pos_range else 0
    height = max(3, min(28, int(28 - rel * 24)))
    color = "bg-success" if pos <= 3 else "bg-warning" if pos <= 10 else "bg-error"
    return Div(cls=f"tooltip w-3 {color} rounded-sm", style=f"height: {height}px",
               data_tip=f"{date}: #{pos:.1f}")


@rt
def serpwatcher_add_keyword(id: int, keyword: str):
    with get_session() as session:
        add_tracked_keyword(session, id, keyword)
    return Div(
        Span(f"Added '{keyword}'", cls="text-sm text-success"),
        hx_get=serpwatcher_keywords_list.to(id=id),
        hx_target="#serpwatcher-keywords",
        hx_swap="innerHTML",
        hx_trigger="load",
    )


@rt
def serpwatcher_delete_keyword(id: int, keyword_id: int):
    with get_session() as session:
        delete_tracked_keyword(session, keyword_id)
    return Div(
        hx_get=serpwatcher_keywords_list.to(id=id),
        hx_target="#serpwatcher-keywords",
        hx_swap="innerHTML",
        hx_trigger="load",
    )


@rt
def serpwatcher_keywords_list(id: int, days: int = 30):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        keywords = get_tracked_keywords(session, id)
        if not keywords:
            return P("No keywords being tracked. Add one above.", cls="text-sm text-base-content/60")

        start, end = get_date_range("last_days", days=days)
        kw_set = {k.keyword.lower() for k in keywords}
        trends = get_trends(session, site_url, start, end, dimension="query")
        from collections import defaultdict
        by_kw = defaultdict(list)
        for r in trends:
            if r["query"] and r["query"].lower() in kw_set:
                by_kw[r["query"]].append({"date": r["date"], "avg_position": round(r["avg_position"], 1) if r["avg_position"] else None,
                                           "clicks": r["clicks"] or 0, "impressions": r["impressions"] or 0})

    cards = []
    for kw in keywords:
        hist = by_kw.get(kw.keyword, [])
        hist.sort(key=lambda h: h["date"])
        latest = hist[-1] if hist else {}
        first = hist[0] if hist else {}
        cur_pos = latest.get("avg_position")
        avg_pos = round(sum((h["avg_position"] or 0) * h["impressions"] for h in hist) / sum(h["impressions"] for h in hist), 1) if sum(h["impressions"] for h in hist) else None
        total_clicks = sum(h["clicks"] for h in hist)
        total_impressions = sum(h["impressions"] for h in hist)

        trend_icon = Span("—", cls="text-base-content/30 text-xs")
        trend_text = ""
        if cur_pos and first.get("avg_position") and cur_pos != first["avg_position"]:
            diff = cur_pos - first["avg_position"]
            direction = "up" if diff < 0 else "down"
            cls = "text-success" if diff < 0 else "text-error"
            icon = "▲" if diff < 0 else "▼"
            trend_icon = Span(f"{icon} {abs(diff):.1f}", cls=f"{cls} text-xs font-semibold")
            trend_text = f"{'better' if diff < 0 else 'worse'}"

        cards.append(Div(cls="card bg-base-100 shadow-sm mb-3 rounded-xl")(
            Div(cls="card-body p-4")(
                Div(cls="flex items-center justify-between")(
                    Div(cls="flex items-center gap-3")(
                        H3(kw.keyword, cls="card-title text-base font-semibold"),
                        Span(f"now #{cur_pos:.1f}" if cur_pos else "no rank", cls="badge badge-sm " + ("badge-success" if cur_pos and cur_pos <= 3 else "badge-warning" if cur_pos and cur_pos <= 10 else "badge-error" if cur_pos else "badge-ghost")),
                        trend_icon,
                    ),
                    Btn("✕", cls="btn btn-ghost btn-xs text-error",
                        hx_post=serpwatcher_delete_keyword.to(id=id, keyword_id=kw.id),
                        hx_target="#serpwatcher-keywords",
                        hx_swap="innerHTML",
                    ),
                ),
                Div(cls="flex gap-4 text-xs text-base-content/60 mt-1")(
                    Span(f"avg {avg_pos}" if avg_pos else ""),
                    Span(f"{total_clicks:,} clicks"),
                    Span(f"{total_impressions:,} impressions"),
                    Span(f"{days}d range"),
                ),
                Div(cls="mt-2"),
                _render_position_history(hist),
            ),
        ))

    return Div(*cards)


@rt
def serpwatcher(id: int, days: int = 30):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        keywords = get_tracked_keywords(session, id)

        all_data = []
        if keywords:
            start, end = get_date_range("last_days", days=days)
            kw_set = {k.keyword.lower() for k in keywords}
            trends = get_trends(session, site_url, start, end, dimension="query")
            query_positions = {}
            for r in trends:
                if r["query"] and r["query"].lower() in kw_set and r["avg_position"]:
                    if r["query"] not in query_positions:
                        query_positions[r["query"]] = []
                    query_positions[r["query"]].append(r)
            for q, observations in query_positions.items():
                impressions = sum(r["impressions"] for r in observations)
                all_data.append({"query": q, "impressions": impressions,
                                 "avg_position": round(sum(r["avg_position"] * r["impressions"] for r in observations) / impressions, 1) if impressions else None})

    dominance_score, dominance_label = _compute_dominance_index(all_data)
    days_label = dict(DAYS_OPTIONS).get(days, f"{days} days")

    top3 = sum(1 for d in all_data if d["avg_position"] and d["avg_position"] <= 3)
    top10 = sum(1 for d in all_data if d["avg_position"] and d["avg_position"] <= 10)
    losing = sum(1 for d in all_data if d["avg_position"] and d["avg_position"] > 20)

    movers = []
    if keywords:
        start, end = get_date_range("last_days", days=days)
        kw_set = {k.keyword.lower() for k in keywords}
        trends2 = get_trends(session, site_url, start, end, dimension="query")
        kw_trend = {}
        for r in trends2:
            if r["query"] and r["query"].lower() in kw_set and r["avg_position"]:
                kw_trend.setdefault(r["query"], []).append(r["avg_position"])
        for q, pos_list in kw_trend.items():
            pos_list.sort()
            if len(pos_list) >= 2:
                movers.append({"query": q, "first": pos_list[0], "last": pos_list[-1],
                               "change": pos_list[-1] - pos_list[0]})
        movers.sort(key=lambda x: abs(x["change"]), reverse=True)

    return Title(f"SERPWatcher - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4"),
        H1("SERPWatcher", cls="text-2xl font-bold mb-1"),
        P(f"Track keyword positions over time — {days_label}", cls="text-base-content/60 mb-4"),
        Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6")(
            stat_card("Tracked Keywords", len(keywords), icon=icn("bar-chart-3")),
            stat_card("Dominance Index", f"{dominance_score}", delta=dominance_label, delta_positive=dominance_score >= 60, icon=icn("trophy")),
            stat_card("Rank Distribution", f"{top3} top 3 · {top10 - top3} top 10", icon=icn("clipboard-list"),
                      delta=f" {losing} >20", delta_positive=losing <= 5),
            Div(cls="stat-card")(
                Div(cls="flex items-center gap-3")(
                    icn("calendar", "w-6 h-6"),
                    Div(cls="min-w-0 flex-1")(
                        Span("Period", cls="label"),
                        Div(days_label, cls="value text-lg"),
                        Div(cls="join mt-2")(
                            *[A(dl, href=serpwatcher.to(id=id, days=d),
                                cls="join-item btn btn-xs" + (" btn-primary" if d == days else ""))
                              for d, dl in [(7, "7d"), (30, "30d"), (90, "90d")]]
                        ),
                    ),
                ),
            ),
        ),
        Div(cls="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6")(
            Div(cls="p-4 bg-base-100 shadow-sm rounded-lg")(
                H2("Add Keyword", cls="text-lg font-semibold mb-1"),
                P("Track any keyword to monitor its position trend in GSC.", cls="text-xs text-base-content/50 mb-2"),
                Form(
                    Input(name="id", value=str(id), type="hidden"),
                    Div(cls="flex gap-2")(
                        Input(name="keyword", placeholder="e.g. seo tools", required=True,
                              cls="input input-bordered flex-1"),
                        Btn("Track", cls="-primary", type="submit"),
                    ),
                    hx_post=serpwatcher_add_keyword.to(),
                    hx_target="#serpwatcher-add-result",
                    hx_swap="innerHTML",
                ),
                Div(id="serpwatcher-add-result"),
            ),
            Div(cls="p-4 bg-base-100 shadow-sm rounded-lg")(
                H2("Top Movers", cls="text-lg font-semibold mb-1"),
                P("Biggest position changes in this period.", cls="text-xs text-base-content/50 mb-2"),
                Div(cls="space-y-1 max-h-32 overflow-y-auto")(
                    *[_render_mover_row(m) for m in movers[:8]] if movers else [P("Not enough data yet.", cls="text-xs text-base-content/40")],
                ) if movers else P("Track keywords to see movers.", cls="text-xs text-base-content/40"),
            ),
        ),
        Div(id="serpwatcher-keywords")(
            Div(
                Span("Loading...", cls="text-sm text-base-content/60"),
                hx_get=serpwatcher_keywords_list.to(id=id, days=days),
                hx_trigger="load",
                hx_swap="innerHTML",
            ),
        ),
    ),


def _schema_status_badge(s):
    if s.get("error"):
        return Span("Fetch Failed", cls="badge badge-error badge-sm")
    if not s["summary"]["total_schemas"]:
        return Span("No Schema", cls="badge badge-ghost badge-sm")
    valid = s["summary"]["valid_count"]
    total = s["summary"]["total_schemas"]
    cls = "badge-success" if valid == total else "badge-warning" if valid > 0 else "badge-error"
    return Span(f"{valid}/{total} valid", cls=f"badge {cls} badge-sm")


@rt
def schema_check(id: int, tab: str = "pages"):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Website not found", P("Website not found"))
    tab_pages = "tab tab-active" if tab == "pages" else "tab"
    tab_url = "tab tab-active" if tab == "url" else "tab"
    return Title(f"Schema Check - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4 block"),
        H1("Schema Checker", cls="text-2xl font-bold mb-1"),
        P("Validate structured data against Google Rich Results spec.", cls="text-base-content/60 mb-4"),
        Div(cls="tabs tabs-bordered mb-6")(
            A("Site Pages", href=schema_check.to(id=id, tab="pages"), cls=tab_pages),
            A("Live URL", href=schema_check.to(id=id, tab="url"), cls=tab_url),
        ),
        Div(id="schema-content")(
            _render_schema_tab(id, tab),
        ),
    ),


def _render_schema_tab(id: int, tab: str):
    if tab == "url":
        return Div(
            Form(
                Input(name="id", value=str(id), type="hidden"),
                Div(cls="flex gap-2")(
                    Input(name="url", placeholder="https://example.com/page", required=True,
                          cls="input input-bordered flex-1"),
                    Btn("Validate", cls="-primary", type="submit"),
                ),
                hx_post=schema_check_url.to(),
                hx_target="#schema-result",
                hx_swap="innerHTML",
                hx_indicator="#schema-spinner",
            ),
            Div("Fetching and validating...",
                id="schema-spinner", cls="htmx-indicator mt-2 text-sm text-base-content/40"),
            Div(id="schema-result", cls="mt-4"),
        )
    with get_session() as session:
        from seootter.models import URLMapping, get_url_mapping
        articles = get_articles_by_website(session, id)
        mapping = get_url_mapping(session, id)
    seen = set()
    pages = []
    for a in articles:
        if a.url and a.url not in seen:
            seen.add(a.url)
            pages.append({"url": a.url, "label": a.url.rsplit("/", 1)[-1] or a.url, "id": f"art-{a.id}"})
    for m in mapping:
        if m.url not in seen:
            seen.add(m.url)
            pages.append({"url": m.url, "label": m.url.rsplit("/", 1)[-1] or m.url, "id": f"map-{m.id}"})
    if not pages:
        return P("No pages found. Run `seo-otter-report` via CLI first to sync URL mapping, or add articles.",
                 cls="text-sm text-base-content/60")
    return Div(
        Div(cls="flex items-center justify-between mb-4")(
            Span(f"{len(pages)} pages", cls="text-sm text-base-content/60"),
            Div(cls="flex gap-2")(
                Btn("Predict All", cls="btn btn-primary btn-sm",
                    hx_post=schema_predict_all.to(id=id),
                    hx_target="#schema-all-results",
                    hx_swap="innerHTML",
                    hx_indicator="#predict-all-spinner"),
                Btn("Validate All", cls="btn btn-outline btn-sm",
                    hx_post=schema_check_validate_all.to(id=id),
                    hx_target="#schema-all-results",
                    hx_swap="innerHTML",
                    hx_indicator="#validate-all-spinner"),
            ),
        ),
        Div(cls="space-y-3")(
            *[Div(cls="card card-compact bg-base-100 shadow-sm rounded-xl")(
                Div(cls="card-body")(
                    Div(cls="flex items-center justify-between gap-2")(
                        A(p["url"], href=p["url"], target="_blank",
                          cls="link link-primary text-sm truncate"),
                        Div(cls="flex gap-1 shrink-0")(
                            Btn("Validate", cls="btn btn-outline btn-xs",
                                hx_post=schema_check_page.to(id=id, page_url=p["url"]),
                                hx_target=f"#schema-result-{p['id']}",
                                hx_swap="innerHTML"),
                            Btn("Predict", cls="btn btn-outline btn-xs",
                                hx_post=schema_predict.to(id=id, page_url=p["url"]),
                                hx_target=f"#schema-result-{p['id']}",
                                hx_swap="innerHTML"),
                        ),
                    ),
                    Div(id=f"schema-result-{p['id']}"),
                ),
            ) for p in pages],
        ),
        Div(id="predict-all-spinner", cls="htmx-indicator text-sm text-base-content/40 inline-flex items-center gap-1 mt-3")(
            Span(cls="loading loading-spinner loading-xs"),
            "Predicting schemas for all pages...",
        ),
        Div(id="validate-all-spinner", cls="htmx-indicator text-sm text-base-content/40 inline-flex items-center gap-1 mt-3")(
            Span(cls="loading loading-spinner loading-xs"),
            "Validating all pages...",
        ),
        Div(id="schema-all-results", cls="mt-4"),
    )


@rt
def schema_check_page(id: int, page_url: str):
    try:
        result = validate_page(page_url)
        return _render_schema_result(result)
    except Exception as e:
        return Div(cls="alert alert-error text-sm")(
            Span(f"Error: {e}"),
        )


@rt
def schema_predict(id: int, page_url: str):
    try:
        from trafilatura import fetch_url, extract
        html = fetch_url(page_url)
        if not html:
            return Div(cls="alert alert-warning text-sm mt-2")(
                Span("Could not fetch page content"),
            )
        content = extract(html, output_format="markdown", favor_recall=True,
                          include_tables=True, include_links=False, include_images=False)
        if not content:
            return Div(cls="alert alert-warning text-sm mt-2")(
                Span("Could not extract content from page"),
            )
        result = predict_schemas(content)
    except Exception as e:
        return Div(cls="alert alert-error text-sm mt-2")(
            Span(f"Prediction failed: {e}"),
        )
    items = result.get("suggestions", [])
    reasoning = result.get("reasoning", "")
    return Div(cls="border-t border-base-200 pt-3 mt-3 space-y-2")(
        Div(cls="flex flex-wrap gap-x-4 gap-y-1")(
            *[Div(cls="flex items-center gap-2")(
                Span(item["type"], cls="text-xs font-medium w-20"),
                Progress(cls="-primary h-2", value=str(item["score"]), max="100"),
                Span(f"{item['score']}%", cls="text-xs text-base-content/60 w-8"),
            ) for item in items],
        ),
        P(reasoning, cls="text-xs text-base-content/50 mt-1") if reasoning else "",
    )


@rt
def schema_check_validate_all(id: int):
    try:
        with get_session() as session:
            from seootter.models import get_url_mapping
            articles = get_articles_by_website(session, id)
            mapping = get_url_mapping(session, id)
        seen = set()
        urls = []
        for a in articles:
            if a.url and a.url not in seen:
                seen.add(a.url)
                urls.append(a.url)
        for m in mapping:
            if m.url not in seen:
                seen.add(m.url)
                urls.append(m.url)
        cards = []
        for url in urls:
            result = validate_page(url)
            cards.append(Div(cls="card card-compact bg-base-100 shadow-sm rounded-xl")(
                Div(cls="card-body")(
                    A(url, href=url, target="_blank", cls="link link-primary text-sm font-semibold mb-2"),
                    _render_schema_result(result),
                ),
            ))
        if not cards:
            return P("No pages found.", cls="text-sm text-base-content/60")
        return Div(cls="space-y-3")(*cards)
    except Exception as e:
        return Div(cls="alert alert-error text-sm")(
            Span(f"Error: {e}"),
        )


@rt
def schema_predict_all(id: int):
    try:
        with get_session() as session:
            from seootter.models import get_url_mapping
            articles = get_articles_by_website(session, id)
            mapping = get_url_mapping(session, id)
        seen = set()
        urls = []
        for a in articles:
            if a.url and a.url not in seen:
                seen.add(a.url)
                urls.append(a.url)
        for m in mapping:
            if m.url not in seen:
                seen.add(m.url)
                urls.append(m.url)
        cards = []
        for url in urls:
            try:
                from trafilatura import fetch_url, extract
                html = fetch_url(url)
                content = extract(html, output_format="markdown", favor_recall=True,
                                  include_tables=True, include_links=False, include_images=False) if html else ""
                if not content:
                    pred = {"suggestions": [], "reasoning": "Could not fetch or extract content"}
                else:
                    pred = predict_schemas(content)
            except Exception as e:
                pred = {"suggestions": [], "reasoning": str(e)}
            suggestions = pred.get("suggestions", [])
            cards.append(Div(cls="card card-compact bg-base-100 shadow-sm rounded-xl")(
                Div(cls="card-body")(
                    A(url, href=url, target="_blank", cls="link link-primary text-sm font-semibold mb-2"),
                    Div(cls="space-y-1")(
                        Div(cls="flex flex-wrap gap-x-4 gap-y-1")(
                            *[Div(cls="flex items-center gap-2")(
                                Span(item["type"], cls="text-xs font-medium w-20"),
                                Progress(cls="-primary h-2", value=str(item["score"]), max="100"),
                                Span(f"{item['score']}%", cls="text-xs text-base-content/60 w-8"),
                            ) for item in suggestions],
                        ),
                        P(pred.get("reasoning", ""), cls="text-xs text-base-content/50 mt-1") if pred.get("reasoning") else "",
                    ) if suggestions else P(pred.get("reasoning", ""), cls="text-xs text-warning"),
                ),
            ))
        if not cards:
            return P("No pages found.", cls="text-sm text-base-content/60")
        return Div(cls="space-y-3")(*cards)
    except Exception as e:
        return Div(cls="alert alert-error text-sm")(
            Span(f"Error: {e}"),
        )


@rt
def schema_check_url(id: int, url: str):
    try:
        result = validate_page(url)
        return _render_schema_result(result)
    except Exception as e:
        return Div(cls="alert alert-error text-sm")(
            Span(f"Error: {e}"),
        )


def _render_schema_result(result: dict):
    if result.get("error"):
        return Div(cls="alert alert-error text-sm mt-2")(
            Span(f"Failed to fetch URL (HTTP {result['fetch_status']}): {result['error']}"),
        )
    summary = result.get("summary", {})
    total = summary.get("total_schemas", 0)
    valid = summary.get("valid_count", 0)
    return Div(cls="border-t border-base-200 pt-3 mt-3 space-y-2")(
        Div(cls="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm")(
            _schema_status_badge(result),
            Span(f"{total} schema(s) found", cls="font-medium"),
            Span(f"Types: {', '.join(summary.get('types_found', [])) or 'none'}", cls="text-base-content/60"),
            Span(cls="badge badge-xs " + ("badge-success" if summary.get('has_google_supported') else "badge-ghost"))(
                "Google supported" if summary.get('has_google_supported') else "Not supported"
            ),
        ),
        *[_render_schema_block(s) for s in result.get("schemas_found", [])],
    )


def _render_schema_block(s: dict):
    status_icon = Span("✓", cls="text-success font-bold") if s["is_valid"] else Span("✗", cls="text-error font-bold")
    items = []
    if s["fields_missing_required"]:
        items.append(Div(cls="text-sm text-error")(
            Span("Missing required: "),
            Span(", ".join(s["fields_missing_required"]), cls="font-mono"),
        ))
    if s["fields_missing_recommended"]:
        items.append(Div(cls="text-sm text-warning")(
            Span("Missing recommended: "),
            Span(", ".join(s["fields_missing_recommended"]), cls="font-mono"),
        ))
    for w in s["warnings"]:
        items.append(Div(w, cls="text-sm text-warning"))
    return Div(cls="collapse collapse-arrow border border-base-300 rounded-lg")(
        Input(type="checkbox", cls="peer"),
        Div(cls="collapse-title text-sm font-medium flex items-center gap-2 min-h-0 py-2")(
            status_icon,
            Span(f"{s['type']} ({s['format']})"),
            Span(cls="badge badge-xs " + ("badge-success" if s["google_supported"] else "badge-ghost"))(
                "Google supported" if s["google_supported"] else "Not supported"
            ),
        ),
        Div(cls="collapse-content")(
            *items,
            Pre(cls="mt-2 p-3 bg-base-200 rounded text-xs overflow-x-auto max-h-48 overflow-y-auto")(
                json.dumps(s["raw"], indent=2, ensure_ascii=False),
            ) if s.get("raw") else "",
        ),
    )




def load_or_setup_mapper(session, website):
    "Try to load mapper, return ('ok', mapping) or ('missing', None) or ('error', domain, message)."
    domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
    mapper_path = Path.home() / ".config" / "seootter" / "mappers" / domain / "mapper.py"
    if not mapper_path.exists():
        return ("missing", domain, mapper_path)
    try:
        spec = importlib.util.spec_from_file_location("mapper", mapper_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        mapping = module.get_url_file_mapping()
        sync_url_mapping(session, website.id, mapping)
        for url, file_path in mapping.items():
            existing = session.exec(select(Article).where(
                Article.website_id == website.id, Article.url == url
            )).first()
            if not existing:
                insert_article(session, Article(website_id=website.id, file_path=file_path, url=url))
        return ("ok", domain, mapping)
    except Exception as e:
        return ("error", domain, str(e))


@rt
def report(id: int, refresh: bool = False, export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
        domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
        if refresh:
            from seootter.models import URLMapping
            for m in session.exec(select(URLMapping).where(URLMapping.website_id == id)):
                session.delete(m)
            session.commit()
            _report_cache.pop(id, None)
            REPORT_CACHE_DIR.joinpath(f"{id}.json").unlink(missing_ok=True)
        status, domain_or_result, result = load_or_setup_mapper(session, website)
        if status == "missing":
            return _report_mapper_setup(id, domain_or_result, result, website)
        if status == "error":
            return Titled("Mapper Error",
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4 block"),
                H1("Mapper Failed", cls="text-2xl font-bold mb-2"),
                P(f"Failed to load mapper for {website.url}:", cls="text-base-content/60 mb-2"),
                Div(cls="mockup-code mb-4")(
                    *[Div(cls="px-4")(Span(line, cls="text-error")) for line in result.split("\n")],
                ),
                P("Check your mapper file or internet connection and try again.",
                  cls="text-base-content/60"))

        cached = _load_cached_report(id)
        if cached is not None:
            if export:
                return _report_export_response(cached, export)
            return _report_page(website, domain, cached)

        if export:
            return Div(P("Report not yet generated. Please load the report first.", cls="text-warning"))

        # Loading shell – HTMX fetches content in background
        return Title(f"SEO Report - {website.name}"), Main(cls="container")(
            Div(cls="flex items-center gap-2 mb-4")(
                A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary"),
                Span(cls="grow"),
                A("Edit Mapper", href=edit_mapper.to(id=id), cls="btn btn-outline btn-sm"),
                A("Refresh from Sitemap", href=report.to(id=id, refresh=True),
                  cls="btn btn-outline btn-sm"),
            ),
            H1("SEO Report", cls="text-2xl font-bold mb-1"),
            P(f"{website.url}", cls="text-base-content/60 mb-4"),
            Div(id="report-content", hx_get=f"/report_content?id={id}", hx_trigger="load")(
                Div(cls="flex items-center gap-3 justify-center py-12")(
                    Span(cls="loading loading-spinner loading-lg"),
                    Span("Generating report...", cls="text-base-content/60"),
                ),
            ),
        ),


@rt
def report_content(id: int, refresh: bool = False, export: str = ""):
    if refresh:
        _report_cache.pop(id, None)
        REPORT_CACHE_DIR.joinpath(f"{id}.json").unlink(missing_ok=True)

    if not refresh:
        cached = _load_cached_report(id)
        if cached is not None:
            if export:
                return _report_export_response(cached, export)
            return _report_content_fragment(cached)

    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found")
        is_quarto = website.site_type == "quarto"
        domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
        status, domain_or_result, result = load_or_setup_mapper(session, website)
        if status != "ok":
            return Div(
                P("Mapper not configured.", cls="text-warning"),
                A("Set up mapper", href=report.to(id=id), cls="link link-primary"),
            )
    _report_progress[id] = {"status": "running", "pct": 0, "msg": "Starting..."}
    Thread(target=_run_report, args=(id, is_quarto), daemon=True).start()
    return Div(
        Progress(value="0", max="100", cls="w-full"),
        Span("Starting...", cls="text-sm ml-2"),
        hx_get=report_progress.to(id=id),
        hx_trigger="every 1s",
        hx_target="this",
        hx_swap="outerHTML",
    )


def _run_report(id: int, is_quarto: bool):
    def cb(current: int, total: int, msg: str):
        pct = int(current / total * 100) if total else 0
        _report_progress[id] = {"status": "running", "pct": pct, "msg": msg}
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            _report_progress[id] = {"status": "error", "pct": 0, "msg": "Website not found"}
            return
        domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
        report_data = generate_seo_report(
            session=session,
            website_id=id,
            domain=domain,
            is_quarto=is_quarto,
            title_is_h1=is_quarto,
            progress_callback=cb,
        )
        _save_cached_report(id, report_data)
        _report_progress[id] = {"status": "done", "pct": 100, "msg": "Done"}


@rt
def report_progress(id: int):
    prog = _report_progress.get(id)
    if not prog:
        return P("No report in progress", cls="text-sm")
    if prog["status"] == "running":
        return Div(
            Progress(value=str(prog["pct"]), max="100", cls="w-full"),
            Span(f"{prog['pct']}% — {prog['msg']}", cls="text-sm ml-2"),
            hx_get=report_progress.to(id=id),
            hx_trigger="every 1s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "done":
        return Div(
            hx_get=report_content.to(id=id),
            hx_trigger="load",
            hx_target="this",
            hx_swap="outerHTML",
        )(
            Div(cls="flex items-center gap-3 justify-center py-12")(
                Span(cls="loading loading-spinner loading-lg"),
                Span("Loading report...", cls="text-base-content/60"),
            ),
        )
    if prog["status"] == "error":
        return Alert(Span(prog.get("msg", "Unknown error")), cls="alert-error")


def _report_export_response(report_data: dict, fmt: str) -> Response:
    issues = report_data.get("issues", {})
    h = ["Page", "Issues"]
    d = [[url, ", ".join(data["issues"])] for url, data in sorted(
        issues.items(), key=lambda x: len(x[1]["issues"]), reverse=True)[:50]]
    return _export_response(to_csv(h, d) if fmt == "csv" else to_markdown(h, d), "seo_report", fmt)


def _report_page(website: Website, domain: str, report_data: dict) -> FT:
    return Title(f"SEO Report - {website.name}"), Main(cls="container")(
        Div(cls="flex items-center gap-2 mb-4")(
                A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=website.id), cls="link link-primary"),
            Span(cls="grow"),
            Div(cls="dropdown dropdown-end")(
                Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                    Li(A("CSV", href=report.to(id=website.id, export="csv"))),
                    Li(A("Markdown", href=report.to(id=website.id, export="md"))),
                ),
            ),
            Button("Regenerate", cls="btn btn-outline btn-sm",
                   hx_get=f"/report_content?id={website.id}&refresh=1", hx_target="#report-content",
                   hx_swap="innerHTML"),
            A("Edit Mapper", href=edit_mapper.to(id=website.id), cls="btn btn-outline btn-sm"),
            A("Refresh from Sitemap", href=report.to(id=website.id, refresh=True),
              cls="btn btn-outline btn-sm"),
        ),
        H1("SEO Report", cls="text-2xl font-bold mb-1"),
        P(f"{website.url}", cls="text-base-content/60 mb-4"),
        Div(id="report-content")(
            _report_stats(report_data),
            _report_issues_table(report_data),
        ),
    ),


def _report_content_fragment(report_data: dict) -> FT:
    return Div(
        _report_stats(report_data),
        _report_issues_table(report_data),
    )


def _report_mapper_setup(id: int, domain_or_result: str, result, website: Website) -> FT:
    mapper_path = result
    domain = domain_or_result
    local_mode = "direct" if website.site_type in ("quarto", "nbdev") else "slug" if website.site_type == "astro" else "slug"

    local_code = """from seootter.content_mapper import map_all_urls_to_files
from seootter.index_tracking import fetch_sitemap_urls


def get_url_file_mapping() -> dict[str, str]:
    urls = fetch_sitemap_urls("https://{0}/sitemap.xml")
    return map_all_urls_to_files(
        base_path="/path/to/your/content",
        site_url="https://{0}",
        urls=urls,
        mode="{1}",
    )""".format(domain, local_mode)

    fetch_code = """from seootter.index_tracking import fetch_sitemap_urls


def get_url_file_mapping() -> dict[str, str]:
    urls = fetch_sitemap_urls("https://{0}/sitemap.xml")
    return {{url: "::fetch::" for url in urls}}""".format(domain)

    return Title(f"Setup Mapper - {website.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary mb-4 block"),
        H1("Mapper Setup", cls="text-2xl font-bold mb-2"),
        P(f"To generate an SEO report for {website.url}, you need a mapper file.",
          cls="text-base-content/60 mb-1"),
        P(Span("The file will be saved to:", cls="font-semibold"), cls="mb-4"),
        Div(cls="mockup-code mb-6 text-sm")(
            *[Div(cls="px-4")(
                Span(f"~/.config/seootter/mappers/{domain}/mapper.py", cls="text-primary")
            )],
        ),
        Form(method="POST", action="/save_mapper")(
            Input(type="hidden", name="id", value=str(id)),
            Input(type="hidden", name="domain", value=domain),
            Div(cls="tabs tabs-bordered mb-4")(
                Input(type="radio", name="mode_cls", cls="tab", aria_label="Local Files",
                      value="local", checked=True,
                      onchange="document.getElementById('tc').value=lc"),
                Input(type="radio", name="mode_cls", cls="tab", aria_label="CMS / Remote",
                      value="fetch",
                      onchange="document.getElementById('tc').value=fc"),
            ),
            Textarea(local_code,
                     id="tc", name="code",
                     cls="textarea textarea-bordered font-mono text-xs w-full mb-4",
                     rows=20, style="min-height:400px"),
            Input(type="hidden", id="lc", value=local_code),
            Input(type="hidden", id="fc", value=fetch_code),
            Input(type="hidden", name="mode", id="hf-mode", value="fetch"),
            Button("Save & Generate Report",
                   type="submit", cls="btn btn-primary"),
        ),
        Script("""
const lc = document.getElementById('lc').value;
const fc = document.getElementById('fc').value;
document.querySelectorAll('input[name="mode_cls"]').forEach(r => {
    r.addEventListener('change', function() {
        document.getElementById('tc').value = this.value === 'local' ? lc : fc;
        document.getElementById('hf-mode').value = this.value;
    });
});
"""),
    )


@rt
def edit_mapper(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
        domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
        local_mode = "direct" if website.site_type in ("quarto", "nbdev") else "slug"
        name = website.name
        url = website.url
        mapper_path = Path.home() / ".config" / "seootter" / "mappers" / domain / "mapper.py"
        existing_code = mapper_path.read_text() if mapper_path.exists() else ""
    return Title(f"Edit Mapper - {name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Report", href=report.to(id=id), cls="link link-primary mb-4 block"),
        H1("Edit Mapper", cls="text-2xl font-bold mb-2"),
        P(f"Edit the URL-to-file mapping for {url}.", cls="text-base-content/60 mb-4"),
        Form(method="POST", action="/save_mapper")(
            Input(type="hidden", name="id", value=str(id)),
            Input(type="hidden", name="domain", value=domain),
            Textarea(existing_code, name="code",
                     cls="textarea textarea-bordered font-mono text-xs w-full mb-4",
                     rows=20, style="min-height:400px"),
            Input(type="hidden", name="mode", value="local"),
            Div(cls="flex gap-2")(
                Button("Save & Regenerate Report", type="submit", cls="btn btn-primary"),
                A("Reset Setup", href=delete_mapper.to(id=id), cls="btn btn-ghost",
                  onclick="return confirm('Reset mapper setup? This will delete the current mapper file and let you re-choose.')"),
            ),
        ),
    )


@rt
def save_mapper(id: int, domain: str, code: str, mode: str = "local"):
    mapper_dir = Path.home() / ".config" / "seootter" / "mappers" / domain
    mapper_dir.mkdir(parents=True, exist_ok=True)
    mapper_path = mapper_dir / "mapper.py"
    mapper_path.write_text(code)
    _report_cache.pop(id, None)
    REPORT_CACHE_DIR.joinpath(f"{id}.json").unlink(missing_ok=True)
    with get_session() as session:
        from seootter.models import URLMapping
        for m in session.exec(select(URLMapping).where(URLMapping.website_id == id)):
            session.delete(m)
        session.commit()
    return RedirectResponse(f"/report?id={id}", status_code=303)


@rt
def delete_mapper(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if website:
            domain = website.url.removeprefix("https://").removeprefix("http://").rstrip("/")
            mapper_path = Path.home() / ".config" / "seootter" / "mappers" / domain / "mapper.py"
            if mapper_path.exists():
                mapper_path.unlink()
    _report_cache.pop(id, None)
    REPORT_CACHE_DIR.joinpath(f"{id}.json").unlink(missing_ok=True)
    return RedirectResponse(f"/report?id={id}", status_code=303)


@rt
def articles(id: int, export: str = ""):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
        articles_list = get_articles_by_website(session, id)

        if export:
            h = ["URL", "Focus Keyword", "Target Goal"]
            d = [[a.url or a.file_path, a.focus_keyword or "", a.target_goal or ""] for a in articles_list]
            return _export_response(to_csv(h, d) if export == "csv" else to_markdown(h, d), "articles", export)

    return Title(f"Articles - {website.name}"), Main(cls="container")(
        Div(cls="flex items-center gap-2 mb-4")(
            A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary"),
            Span(cls="grow"),
            Div(cls="dropdown dropdown-end ml-auto")(
                Label("Export ▾", cls="btn btn-outline btn-sm", tabindex="0"),
                Ul(cls="dropdown-content menu bg-base-100 rounded-box shadow z-10 w-32")(
                    Li(A("CSV", href=articles.to(id=id, export="csv"))),
                    Li(A("Markdown", href=articles.to(id=id, export="md"))),
                ),
            ),
        ),
        H1("Article SEO Metadata", cls="text-2xl font-bold mb-1"),
        P(f"{website.url} — {len(articles_list)} articles", cls="text-base-content/60 mb-4"),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra")(
                Thead(Tr(Th("File / URL"), Th("Focus Keyword"), Th("Target Goal"), Th("Actions"))),
                Tbody(*[
                    Tr(
                        Td(A(a.url or a.file_path, href=a.url or "#", target="_blank",
                             cls="link link-primary text-sm truncate max-w-[300px] block")),
                        Td(a.focus_keyword or "—", cls="text-sm"),
                        Td(a.target_goal or "—", cls="text-sm max-w-[200px] truncate"),
                        Td(Div(cls="flex gap-1")(
                            Btn("Infer", cls="btn btn-outline btn-xs",
                                hx_post=article_infer.to(article_id=a.id),
                                hx_target=f"#infer-result-{a.id}",
                                hx_swap="innerHTML"),
                        )),
                        id=f"article-row-{a.id}",
                    ) for a in articles_list
                ]),
            ),
        ),
        *[Div(id=f"infer-result-{a.id}", cls="mb-4") for a in articles_list],
    ),


@rt
def article_infer(article_id: int):
    with get_session() as session:
        article = session.get(Article, article_id)
        if not article:
            return P("Article not found", cls="text-error")
        try:
            content = get_article_content(article)
        except Exception as e:
            return P(f"Failed to load content: {e}", cls="text-error")
        if not content:
            return Div(cls="alert alert-error text-sm")(
                Span(f"Could not load content (file_path={article.file_path}, url={article.url})"),
            )
        try:
            result = infer_article_seo(content)
        except Exception as e:
            return Div(cls="alert alert-error text-sm")(Span(f"Inference failed: {e}"))
    kw = ", ".join(result.get("secondary_keywords", []))
    return Div(cls="border border-primary rounded-lg p-4 mb-4 bg-base-200", id=f"infer-form-{article_id}")(
        H3("Inferred SEO Metadata", cls="text-sm font-semibold mb-3"),
        Form(
            Input(type="hidden", name="article_id", value=str(article_id)),
            Div(cls="grid grid-cols-1 gap-3")(
                Fieldset(FieldsetLegend("Focus Keyword"),
                    Input(name="focus_keyword", value=result.get("focus_keyword", ""),
                          cls="input input-bordered input-sm w-full")),
                Fieldset(FieldsetLegend("Secondary Keywords (comma-separated)"),
                    Input(name="secondary_keywords", value=kw,
                          cls="input input-bordered input-sm w-full")),
                Fieldset(FieldsetLegend("Target Goal"),
                    Textarea(result.get("target_goal", ""), name="target_goal",
                             cls="textarea textarea-bordered textarea-sm w-full", rows=2)),
            ),
            Div(cls="mt-3 flex justify-end")(
                Btn("Save", cls="btn btn-primary btn-sm", type="submit"),
            ),
            hx_post=article_save.to(),
            hx_target=f"#article-row-{article_id}",
            hx_swap="outerHTML",
        ),
    )


@rt
def article_save(article_id: int, focus_keyword: str = "", secondary_keywords: str = "", target_goal: str = ""):
    with get_session() as session:
        article = session.get(Article, article_id)
        if not article:
            return P("Article not found", cls="text-error")
        kw_list = [k.strip() for k in secondary_keywords.split(",") if k.strip()]
        article.focus_keyword = focus_keyword or None
        article.secondary_keywords = kw_list or None
        article.target_goal = target_goal or None
        article.last_optimized = datetime.now()
        session.add(article)
        session.commit()
        session.refresh(article)

    return Tr(
        Td(A(article.url or article.file_path, href=article.url or "#", target="_blank",
             cls="link link-primary text-sm truncate max-w-[300px] block")),
        Td(article.focus_keyword or "—", cls="text-sm"),
        Td(article.target_goal or "—", cls="text-sm max-w-[200px] truncate"),
        Td(Div(cls="flex gap-1")(
            Btn("Infer", cls="btn btn-outline btn-xs",
                hx_post=article_infer.to(article_id=article.id),
                hx_target=f"#infer-result-{article.id}",
                hx_swap="innerHTML"),
        )),
        id=f"article-row-{article.id}",
    )


_pagespeed_progress: dict[int, dict] = {}


def _score_color(s: int | None) -> str:
    if s is None: return "text-base-content/30"
    if s >= 90: return "text-success"
    if s >= 50: return "text-warning"
    return "text-error"


def _score_badge(s: int | None) -> str:
    if s is None: return "badge-ghost"
    if s >= 90: return "badge-success"
    if s >= 50: return "badge-warning"
    return "badge-error"


def _score_label(s: int | None) -> str:
    if s is None: return "No data"
    if s >= 90: return "Excellent"
    if s >= 70: return "Good"
    if s >= 50: return "Needs Work"
    return "Poor"


def _score_ring(s: int | None, size: str = "w-14 h-14") -> Div:
    pct = s if s is not None else 0
    c = _score_color(s)
    cls_ = f"radial-progress {c} {size}"
    return Div(f"{pct}", cls=cls_, style=f"--value:{pct};--size:3.5rem;--thickness:4px;")


def _format_ms(ms: int | None) -> str:
    if ms is None: return "—"
    if ms < 1000: return f"{ms}ms"
    return f"{ms/1000:.1f}s"


def _render_strategy_panel(result, aid: int, strategy: str, copy_id: str):
    """Render score cards, metrics, and audit details for a single PageSpeed strategy result."""
    score = result.performance_score if result else None

    if result:
        rows = [
            Div(cls="text-center p-3 rounded-xl bg-base-100/80")(Span("Perf", cls="text-[10px] text-base-content/40 block"), Span(f"{score}" if score is not None else "—", cls=f"text-lg font-bold {_score_color(score)}")),
            Div(cls="text-center p-3 rounded-xl bg-base-100/80")(Span("Access", cls="text-[10px] text-base-content/40 block"), Span(f"{result.accessibility_score}" if result.accessibility_score is not None else "—", cls="text-lg font-bold")),
            Div(cls="text-center p-3 rounded-xl bg-base-100/80")(Span("Best Pr.", cls="text-[10px] text-base-content/40 block"), Span(f"{result.best_practices_score}" if result.best_practices_score is not None else "—", cls="text-lg font-bold")),
            Div(cls="text-center p-3 rounded-xl bg-base-100/80")(Span("SEO", cls="text-[10px] text-base-content/40 block"), Span(f"{result.seo_score}" if result.seo_score is not None else "—", cls="text-lg font-bold")),
        ]
        metrics_rows = [
            Div(cls="text-center")(Span("FCP", cls="text-[10px] text-base-content/40 block"), Span(_format_ms(result.fcp_ms), cls="text-sm font-mono font-bold")),
            Div(cls="text-center")(Span("LCP", cls="text-[10px] text-base-content/40 block"), Span(_format_ms(result.lcp_ms), cls="text-sm font-mono font-bold")),
            Div(cls="text-center")(Span("TBT", cls="text-[10px] text-base-content/40 block"), Span(_format_ms(result.tbt_ms), cls="text-sm font-mono font-bold")),
            Div(cls="text-center")(Span("CLS", cls="text-[10px] text-base-content/40 block"), Span(f"{result.cumulative_layout_shift:.3f}" if result.cumulative_layout_shift is not None else "—", cls="text-sm font-mono font-bold")),
        ]
    else:
        rows = [Div(cls="text-center p-3 rounded-xl bg-base-100/80")(Span(c, cls="text-[10px] text-base-content/40 block"), Span("—", cls="text-lg font-bold")) for c in ("Perf", "Access", "Best Pr.", "SEO")]
        metrics_rows = [Div(cls="text-center")(Span(m, cls="text-[10px] text-base-content/40 block"), Span("—", cls="text-sm font-mono font-bold")) for m in ("FCP", "LCP", "TBT", "CLS")]

    audits_section = ""
    preprocessed_json = "{}"
    if result and result.raw_data:
        try:
            pp = preprocess_psi_json(result.raw_data)
            import json as _json
            preprocessed_json = _json.dumps(pp, indent=2, ensure_ascii=False, default=str)
            failing = pp.get("failing_audits", [])
            warnings = pp.get("passing_with_warnings", [])

            def _format_bytes(b):
                if b is None: return ""
                if b > 1048576: return f"{b/1048576:.1f}MB"
                if b > 1024: return f"{b//1024}KB"
                return f"{b}B"

            def _item_row(item):
                parts = []
                if "url" in item:
                    u = item["url"]
                    parts.append(("URL", u[:120] + ("…" if len(u) > 120 else ""), "text-base-content/60 truncate max-w-[400px] block"))
                if "selector" in item:
                    s = item["selector"]
                    parts.append(("Selector", s[:80] + ("…" if len(s) > 80 else ""), "font-mono text-[10px]"))
                if "wastedBytes" in item and item["wastedBytes"]:
                    parts.append(("Size", _format_bytes(item["wastedBytes"]), "font-mono text-right"))
                if "wastedMs" in item and item["wastedMs"]:
                    parts.append(("Time", f"{item['wastedMs']}ms", "font-mono text-right"))
                if "reason" in item:
                    r = item["reason"]
                    parts.append(("Reason", r[:100] + ("…" if len(r) > 100 else ""), "text-[10px] text-base-content/50"))
                if "totalBytes" in item and item["totalBytes"]:
                    parts.append(("Total", _format_bytes(item["totalBytes"]), "font-mono text-right"))
                if "cacheLifetimeMs" in item:
                    cl = item["cacheLifetimeMs"]
                    if cl is not None:
                        cl_str = f"{cl/86400000:.0f}d" if cl > 86400000 else f"{cl}ms"
                        parts.append(("Cache", cl_str, "font-mono"))
                if "score" in item and item["score"] is not None:
                    parts.append(("Score", f"{item['score']*100:.0f}%", "font-mono text-right"))

                cells = [Td(Span(v, cls=c or ""), cls="max-w-0") for _, v, c in parts]
                if not cells:
                    return ""
                return Tr(*cells, cls="border-b border-base-200 last:border-0 hover:bg-base-200/40 text-[11px]")

            def _audit_detail(a):
                items = a.get("items", [])
                ms = a.get("metric_savings", {})
                desc = a.get("description", "")
                score_class = "badge-error" if a["score"] is not None and a["score"] < 0.5 else "badge-warning"
                return Div(cls="border border-base-200 rounded-lg overflow-hidden")(
                    Div(cls="flex items-start gap-2 p-3 bg-base-100/40")(
                        icn("circle", cls=f"w-2 h-2 shrink-0 mt-1 {'text-error' if a['score'] is not None and a['score'] < 0.5 else 'text-warning'}"),
                        Div(cls="grow min-w-0")(
                            Div(cls="flex items-center flex-wrap gap-1.5")(
                                Span(a["title"], cls="text-sm font-semibold"),
                                Span(f"{a['score']*100:.0f}%" if a["score"] is not None else "", cls=f"badge {score_class} badge-sm"),
                                Span(a.get("display", ""), cls="text-xs font-mono text-base-content/50"),
                            ),
                            P(desc, cls="text-xs text-base-content/60 mt-1 leading-relaxed") if desc else "",
                            Div(cls="flex flex-wrap gap-1 mt-1.5")(
                                *[Span(f"{mk}: {'−' if mv > 0 else ''}{mv*1000:.0f}ms" if mk in ('LCP','FCP','TBT') and mv < 1 else f"{mk}: {'−' if mv > 0 else ''}{mv:.0f}ms" if mk in ('LCP','FCP','TBT') else f"{mk}: {mv:.3f}" if mk == 'CLS' else f"{mk}: {'' if mv < 0 else '+'}{mv:.0f}ms",
                                        cls="text-[10px] font-mono px-1.5 py-0.5 bg-primary/5 text-primary rounded")
                                   for mk, mv in sorted(ms.items())] if ms else "",
                            ),
                        ),
                    ),
                    Div(cls="overflow-x-auto")(
                        Table(cls="table table-xs w-full")(
                            Tbody(*[_item_row(item) for item in items]) if items else Tbody(Tr(Td("No specific items", cls="text-[10px] text-base-content/30 italic p-3"))),
                        ),
                    ),
                )

            failing_audits = len(failing)
            warning_audits = len(warnings)
            total_issues = failing_audits + warning_audits
            if failing or warnings:
                top_savings = {}
                for a in failing:
                    for mk, mv in (a.get("metric_savings") or {}).items():
                        if isinstance(mv, (int, float)):
                            top_savings[mk] = top_savings.get(mk, 0) + mv
                savings_summary = ""
                if top_savings:
                    parts = []
                    for mk in ("LCP", "FCP", "TBT", "CLS"):
                        if mk in top_savings:
                            v = top_savings[mk]
                            if mk == "CLS":
                                parts.append(f"{mk}: −{v:.3f}")
                            else:
                                parts.append(f"{mk}: −{v*1000:.0f}ms" if v < 1 else f"{mk}: −{v:.0f}ms")
                    if parts:
                        savings_summary = Div(cls="flex flex-wrap gap-1 mt-1")(
                            Span("Estimated savings:", cls="text-[10px] font-semibold text-success"),
                            *[Span(p, cls="text-[10px] font-mono text-success") for p in parts],
                        )

                def _warning_card(w):
                    return Div(cls="border border-base-200 rounded-lg p-3 opacity-70")(
                        Div(cls="flex items-center gap-2")(
                            icn("circle", cls="w-2 h-2 text-success"),
                            Span(w["title"], cls="text-sm font-medium"),
                            Span(f"✓ {w.get('display', '')}", cls="text-xs font-mono text-base-content/50"),
                        ),
                        P(w.get("description", ""), cls="text-xs text-base-content/60 mt-1") if w.get("description") else "",
                    )

                audits_section = Div(cls="mt-3")(
                    Div(cls="flex items-center justify-between mb-2")(
                        Div(cls="flex items-center gap-2")(
                            Span(f"📊 {total_issues} issues", cls="text-xs font-semibold"),
                            Span(f"{failing_audits} failing, {warning_audits} with warnings" if warning_audits else f"{failing_audits} failing",
                                 cls="text-[10px] text-base-content/40"),
                            savings_summary,
                        ),
                        Button(icn("copy", "w-3 h-3"), " Copy insights",
                               cls="btn btn-ghost btn-xs text-primary",
                               id=f"psi-copy-{copy_id}",
                               onclick=f"var d=document.getElementById('psi-json-{copy_id}').textContent;navigator.clipboard.writeText(d).then(function(){{var b=document.getElementById('psi-copy-{copy_id}');b.innerText='Copied!';setTimeout(function(){{b.innerText='Copy insights';}},1500);}});"),
                    ),
                    Details(cls="mb-1")(
                        Summary(cls="text-xs text-base-content/50 cursor-pointer hover:text-base-content transition-colors")("Show full audit report ▼"),
                        Div(cls="mt-2 space-y-2")(
                            *[_audit_detail(a) for a in failing],
                            *[_warning_card(w) for w in warnings],
                            Details(cls="mt-2")(
                                Summary(cls="text-xs font-semibold cursor-pointer hover:text-primary transition-colors")("Raw JSON for AI agent ▼"),
                                Pre(NotStr(_json.dumps(pp, indent=2, ensure_ascii=False, default=str)),
                                    cls="text-[10px] font-mono bg-base-200 p-3 rounded-lg overflow-x-auto max-h-96 mt-1"),
                            ),
                        ),
                    ),
                )
        except Exception:
            audits_section = ""
            preprocessed_json = "{}"

    last_tested = Span(f"Last tested: {result.created_at.strftime('%Y-%m-%d %H:%M')}", cls="text-[10px] text-base-content/30") if result else Span("Not tested yet", cls="text-[10px] text-base-content/30")
    hidden_json = Pre(preprocessed_json, id=f"psi-json-{copy_id}", cls="hidden")

    return Div(cls="space-y-2")(
        hidden_json,
        Div(cls="grid grid-cols-4 gap-2")(*rows),
        Div(cls="grid grid-cols-4 gap-2")(*metrics_rows),
        audits_section,
        last_tested,
    )


def _render_article_psi(article, mobile_result, desktop_result, website_id: int):
    aid = article.id if article else hash((mobile_result or desktop_result).url) % 10000
    url_str = article.url if article else ((mobile_result or desktop_result).url if (mobile_result or desktop_result) else "")
    kw = article.focus_keyword if article else ""

    has_mobile = bool(mobile_result)
    has_desktop = bool(desktop_result)
    has_any = has_mobile or has_desktop

    tab_name = f"psi_tab_{aid}"

    mobile_panel = _render_strategy_panel(mobile_result, aid, "mobile", f"{aid}-mobile")
    desktop_panel = _render_strategy_panel(desktop_result, aid, "desktop", f"{aid}-desktop")

    return Div(cls="bg-base-100/60 border border-base-200 rounded-xl p-4 hover:border-primary/20 transition-all")(
        Div(cls="flex items-start justify-between gap-3")(
            Div(cls="grow min-w-0")(
                A(url_str, href=url_str or "#", target="_blank",
                  cls="link link-hover text-sm font-semibold truncate block", title=url_str),
                P(kw or "—", cls="text-xs text-base-content/50 truncate"),
            ),
            Div(cls="flex items-center gap-2 shrink-0")(
                Span(icn("smartphone", "w-3 h-3"), f" {mobile_result.performance_score if mobile_result else '—'}",
                     cls=f"badge {_score_badge(mobile_result.performance_score) if mobile_result else 'badge-ghost'} badge-xs hidden sm:inline") if has_mobile else "",
                Span(icn("monitor", "w-3 h-3"), f" {desktop_result.performance_score if desktop_result else '—'}",
                     cls=f"badge {_score_badge(desktop_result.performance_score) if desktop_result else 'badge-ghost'} badge-xs hidden sm:inline") if has_desktop else "",
                Button(icn("zap", "w-3 h-3"), " Test",
                       cls="btn btn-outline btn-xs",
                       hx_post=pagespeed_run_single.to(website_id=website_id, url=url_str),
                       hx_target=f"#psi-result-{aid}",
                       hx_swap="outerHTML",
                       hx_indicator=f"#psi-spinner-{aid}"),
                Span(id=f"psi-spinner-{aid}", cls="htmx-indicator loading loading-spinner loading-xs text-primary"),
            ),
        ),
        Div(role="tablist", cls="tabs tabs-bordered mt-3")(
            Input(type="radio", name=tab_name, cls="tab", aria_label="📱 Mobile", checked=True),
            Div(cls="tab-content p-0 pt-2")(mobile_panel),
            Input(type="radio", name=tab_name, cls="tab", aria_label="💻 Desktop"),
            Div(cls="tab-content p-0 pt-2")(desktop_panel) if has_any else Div(cls="tab-content p-0 pt-2 text-xs text-base-content/40")("No results yet — click Test to run PageSpeed Insights"),
        ),
        id=f"psi-result-{aid}",
    )


@rt
def pagespeed(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        articles = get_articles_by_website(session, id)
        api_key = os.getenv("PS_API_KEY", "")

        article_cards = []
        for a in articles:
            def latest_for(s):
                return session.exec(
                    select(PageSpeedResult).where(
                        PageSpeedResult.website_id == id,
                        PageSpeedResult.url == a.url,
                        PageSpeedResult.strategy == s,
                    ).order_by(PageSpeedResult.created_at.desc()).limit(1)
                ).first()
            mobile = latest_for("mobile")
            desktop = latest_for("desktop")
            article_cards.append(_render_article_psi(a, mobile, desktop, id))

        no_key = not api_key
        running = _pagespeed_progress.get(id, {}).get("status") == "running"

    return Title(f"PageSpeed - {website.name}"), Main(cls="container page-fade")(
        Div(cls="flex items-center gap-2 mb-4")(
            A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary"),
        ),
        Div(cls="flex items-center justify-between mb-6")(
            Div(
                H1(icn("zap", "w-5 h-5"), " PageSpeed Insights", cls="text-2xl font-bold"),
                P(f"{website.name} — {len(articles)} articles", cls="text-sm text-base-content/60"),
            ),
            Div(cls="flex items-center gap-2")(
                Span(icn("alert-triangle", "w-3 h-3"), " API key not configured",
                      cls="text-xs text-warning") if no_key else "",
                Button(icn("play", "w-4 h-4"), " Run All Tests",
                       cls="btn btn-primary btn-sm",
                       hx_post=pagespeed_run_batch.to(id=id),
                       hx_target="#pagespeed-results",
                       hx_swap="innerHTML",
                       hx_indicator="#batch-spinner",
                       disabled=no_key or running),
                Span(id="batch-spinner", cls="htmx-indicator loading loading-spinner loading-sm text-primary"),
            ),
        ),
        Div(id="pagespeed-results", cls="space-y-3")(
            *article_cards,
        ),
    )


@rt
def pagespeed_run_single(website_id: int, url: str):
    api_key = os.getenv("PS_API_KEY", "")
    if not api_key:
        return P(icn("alert-triangle", "w-3 h-3"), " PS_API_KEY not set in Settings", cls="text-warning text-sm")
    if not url:
        return P("No URL to test", cls="text-warning text-sm")
    with get_session() as session:
        website = session.get(Website, website_id)
        if not website:
            return P("Website not found", cls="text-error")
        errors = []
        for strategy in ("mobile", "desktop"):
            try:
                store_pagespeed(session, website_id, url, api_key, strategy=strategy)
            except Exception as e:
                errors.append(f"{strategy}: {e}")
        if len(errors) == 2:
            return Div(cls="alert alert-error text-sm")(Span(f"PageSpeed test failed: {'; '.join(errors)}"))
        article = session.exec(
            select(Article).where(Article.website_id == website_id, Article.url == url).limit(1)
        ).first()
        def latest_for(s):
            return session.exec(
                select(PageSpeedResult).where(
                    PageSpeedResult.website_id == website_id,
                    PageSpeedResult.url == url,
                    PageSpeedResult.strategy == s,
                ).order_by(PageSpeedResult.created_at.desc()).limit(1)
            ).first()
        mobile = latest_for("mobile")
        desktop = latest_for("desktop")
    return _render_article_psi(article, mobile, desktop, website_id)


_PSI_SESSION = {}


def _run_batch_pagespeed(id: int, urls: list[tuple[int, str]], api_key: str):
    with get_session() as session:
        total_ops = len(urls) * 2
        done = 0
        for i, (aid, url) in enumerate(urls):
            for strategy in ("mobile", "desktop"):
                try:
                    store_pagespeed(session, id, url, api_key, strategy=strategy)
                    done += 1
                    _pagespeed_progress[id]["done"] = done
                except Exception:
                    _pagespeed_progress[id]["failed"] = _pagespeed_progress[id].get("failed", 0) + 1
                    done += 1
                    _pagespeed_progress[id]["done"] = done
    _pagespeed_progress[id]["status"] = "done"


@rt
def pagespeed_run_batch(id: int):
    api_key = os.getenv("PS_API_KEY", "")
    if not api_key:
        return P(icn("alert-triangle", "w-3 h-3"), " PS_API_KEY not set in Settings", cls="text-warning text-sm")
    with get_session() as session:
        articles = get_articles_by_website(session, id)
        urls = [(a.id, a.url) for a in articles if a.url]
    if not urls:
        return P("No articles with URLs found.", cls="text-sm text-base-content/60")
    _pagespeed_progress[id] = {"status": "running", "total": len(urls) * 2, "done": 0, "failed": 0}
    Thread(target=_run_batch_pagespeed, args=(id, urls, api_key), daemon=True).start()
    return Div(
        Div(cls="flex items-center gap-2")(
            Span(cls="loading loading-spinner loading-sm text-primary"),
            Span("Running PageSpeed tests...", cls="text-sm font-medium"),
        ),
        Progress(cls="progress progress-primary w-full mt-2", value="0", max="100"),
        Div(cls="text-xs text-base-content/50", id="batch-progress-msg")(f"0/{len(urls)} done"),
        hx_get=pagespeed_batch_progress.to(id=id),
        hx_trigger="every 2s",
        hx_target="this",
        hx_swap="outerHTML",
    )


@rt
def pagespeed_batch_progress(id: int):
    prog = _pagespeed_progress.get(id)
    if not prog:
        return P("No batch in progress", cls="text-sm text-base-content/60")
    if prog["status"] == "running":
        pct = int(prog["done"] / prog["total"] * 100) if prog["total"] else 0
        return Div(
            Div(cls="flex items-center gap-2")(
                Span(cls="loading loading-spinner loading-sm text-primary"),
                Span(f"Testing {prog['done']}/{prog['total']}...", cls="text-sm font-medium"),
            ),
            Progress(cls="progress progress-primary w-full mt-2", value=str(pct), max="100"),
            Div(cls="text-xs text-base-content/50")(
                f"{prog['done']} done, {prog.get('failed', 0)} failed"
            ),
            hx_get=pagespeed_batch_progress.to(id=id),
            hx_trigger="every 2s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "done":
        return Div(
            Div(cls="flex items-center gap-2 text-success")(
                icn("check-circle", "w-4 h-4"),
                Span(f"All {prog['total']} tests complete", cls="text-sm font-medium"),
            ),
            Progress(cls="progress progress-success w-full mt-2", value="100", max="100"),
            Div(cls="text-xs text-base-content/50")(
                f"{prog['done']} done, {prog.get('failed', 0)} failed. "
            ),
            Link("Refresh", href=pagespeed.to(id=id), cls="link link-primary text-xs ml-1"),
        )
    return P("Unknown state", cls="text-sm text-warning")


_backlinks_progress: dict[int, dict] = {}


def _run_backlinks_suggest(site_url: str, domain: str, id: int):
    try:
        sitemap_url = site_url.rstrip("/") + "/sitemap.xml"
        results = suggest_backlinks(sitemap_url, domain, top_k=4, threshold=0.4)
        _backlinks_progress[id] = {"status": "done", "results": results, "domain": domain}
    except Exception as e:
        _backlinks_progress[id] = {"status": "error", "error": str(e), "domain": domain}


@rt
def backlinks_suggest(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return Titled("Not found", P("Website not found"))
    domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
    prog = _backlinks_progress.get(id, {})
    running = prog.get("status") == "running"
    done = prog.get("status") == "done"
    error = prog.get("status") == "error"

    return Title(f"Backlinks - {website.name}"), Main(cls="container page-fade")(
        Div(cls="flex items-center gap-2 mb-4")(
            A(icn("arrow-left", "w-4 h-4"), " Back to Dashboard", href=site.to(id=id), cls="link link-primary"),
        ),
        Div(cls="flex items-center justify-between mb-6")(
            Div(
                H1(icn("link-2", "w-5 h-5"), " Semantic Backlinks", cls="text-2xl font-bold"),
                P(f"{website.name} — suggests internal backlinks based on content similarity", cls="text-sm text-base-content/60"),
            ),
            Div(cls="flex items-center gap-2")(
                Button(icn("refresh-cw", "w-4 h-4"), " Run Analysis",
                       cls="btn btn-primary btn-sm",
                       hx_post=backlinks_run.to(id=id),
                       hx_target="#backlinks-results",
                       hx_swap="innerHTML",
                       hx_indicator="#backlinks-spinner",
                       disabled=running or error),
                Span(id="backlinks-spinner", cls="htmx-indicator loading loading-spinner loading-sm text-primary"),
            ),
        ),
        Div(id="backlinks-results", cls="space-y-3")(
            P("Click \"Run Analysis\" to discover internal backlink opportunities based on semantic similarity.",
              cls="text-sm text-base-content/40") if not done and not error else "",
            Div(cls="alert alert-error")(
                Span(icn("alert-triangle", "w-4 h-4")),
                Span(prog.get("error", "Unknown error")),
            ) if error else "",
            _render_backlinks_results(prog.get("results", {}), prog.get("domain", domain)) if done else "",
        ),
    )


def _render_backlinks_results(results: dict, domain: str):
    if not results:
        return P("No suggestions found.", cls="text-sm text-base-content/40")
    cards = []
    for source_url, suggestions in results.items():
        if not suggestions:
            continue
        source_path = source_url.replace(f"https://{domain}", "").replace(f"http://{domain}", "").rstrip("/")
        sugg_items = []
        for s in suggestions:
            sim_pct = int(s["similarity"] * 100)
            sim_color = "text-success" if sim_pct >= 70 else ("text-warning" if sim_pct >= 50 else "text-base-content/40")
            sugg_items.append(
                Div(cls="flex items-center justify-between gap-2 p-2 rounded-lg hover:bg-base-200/40 border border-base-200")(
                    Div(cls="grow min-w-0")(
                        A(s["title"], href=s["url"], target="_blank",
                          cls="link link-hover text-sm font-semibold truncate block"),
                        P(s["url"].replace(f"https://{domain}", "").replace(f"http://{domain}", ""),
                          cls="text-[10px] text-base-content/40 truncate font-mono"),
                    ),
                    Span(f"{sim_pct}%", cls=f"text-xs font-mono font-bold {sim_color}"),
                )
            )
        cards.append(
            Div(cls="border border-base-200 rounded-xl p-4")(
                Div(cls="flex items-center gap-2 mb-3")(
                    icn("file-text", "w-4 h-4 text-primary"),
                    A(source_path, href=source_url, target="_blank", cls="link link-hover text-sm font-semibold"),
                    Span(f"{len(suggestions)} suggestions", cls="badge badge-soft badge-sm"),
                ),
                Div(cls="space-y-2")(*sugg_items),
            )
        )
    if not cards:
        return P("No suggestions found — all pages already link to semantically related content.",
                 cls="text-sm text-base-content/40")
    return Div(cls="space-y-4")(*cards)


@rt
def backlinks_run(id: int):
    with get_session() as session:
        website = session.get(Website, id)
        if not website:
            return P("Website not found", cls="text-sm text-error")
    domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
    site_url = website.url.rstrip("/")
    _backlinks_progress[id] = {"status": "running"}
    Thread(target=_run_backlinks_suggest, args=(site_url, domain, id), daemon=True).start()
    return Div(
        Div(cls="flex items-center gap-2")(
            Span(cls="loading loading-spinner loading-sm text-primary"),
            Span("Analyzing pages (fetching sitemap, computing embeddings)...", cls="text-sm font-medium"),
        ),
        Progress(cls="progress progress-primary w-full mt-2"),
        hx_get=backlinks_progress.to(id=id),
        hx_trigger="every 3s",
        hx_target="this",
        hx_swap="outerHTML",
    )


@rt
def backlinks_progress(id: int):
    prog = _backlinks_progress.get(id)
    if not prog:
        return P("No analysis in progress", cls="text-sm text-base-content/60")
    if prog["status"] == "running":
        return Div(
            Div(cls="flex items-center gap-2")(
                Span(cls="loading loading-spinner loading-sm text-primary"),
                Span("Analyzing pages...", cls="text-sm font-medium"),
            ),
            Progress(cls="progress progress-primary w-full mt-2"),
            hx_get=backlinks_progress.to(id=id),
            hx_trigger="every 3s",
            hx_target="this",
            hx_swap="outerHTML",
        )
    if prog["status"] == "done":
        return Div(
            _render_backlinks_results(prog.get("results", {}), prog.get("domain", "")),
        )
    if prog["status"] == "error":
        return Div(
            Div(cls="alert alert-error")(
                Span(icn("alert-triangle", "w-4 h-4")),
                Span(prog.get("error", "Unknown error")),
            ),
        )
    return P("Unknown state", cls="text-sm text-warning")


_SETTINGS_KEYS = ["LLM_MODEL", "LLM_API_KEY", "LLM_API_BASE", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SEEOOTTER_DB_URL", "PS_API_KEY"]


def _read_settings_env() -> dict[str, str]:
    vals = {k: "" for k in _SETTINGS_KEYS}
    if not SETTINGS_ENV_PATH.exists():
        return vals
    for line in SETTINGS_ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, val = line.partition("=")
            key = key.strip()
            if key in vals:
                vals[key] = val.strip().strip("\"'")
    return vals


def _write_settings_env(data: dict[str, str]):
    SETTINGS_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SETTINGS_ENV_PATH.exists():
        lines = SETTINGS_ENV_PATH.read_text().splitlines()
        written = set()
        new_lines = []
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                new_lines.append(line)
                continue
            if "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key in data:
                    new_lines.append(f"{key}={data[key]}")
                    written.add(key)
                else:
                    new_lines.append(line)
        for k, v in data.items():
            if k not in written:
                new_lines.append(f"{k}={v}")
        SETTINGS_ENV_PATH.write_text("\n".join(new_lines) + "\n")
    else:
        SETTINGS_ENV_PATH.write_text("\n".join(f"{k}={v}" for k, v in data.items()) + "\n")


@rt
def settings(msg: str = ""):
    vals = _read_settings_env()
    # fall back to current process env for values not yet saved
    for k in _SETTINGS_KEYS:
        if not vals[k]:
            vals[k] = os.getenv(k, "")
    return Title("Settings"), Main(cls="container")(
        H1(icn("settings", "w-6 h-6"), " System Settings", cls="text-2xl font-bold mb-1"),
        P("Global configuration for API credentials and LLM provider.", cls="text-base-content/60 mb-6"),
        Div(id="settings-msg", cls="alert alert-success mb-4")(
            Span(msg),
        ) if msg else "",
        Form(method="POST", action="/settings_save", cls="max-w-xl")(
            Fieldset(
                FieldsetLegend(icn("bot", "w-4 h-4"), " LLM Configuration"),
                P("Used by DSPy for SEO optimization. Supports any LiteLLM-compatible provider.", cls="text-sm text-base-content/60 mb-3"),
                Div(cls="grid grid-cols-1 md:grid-cols-2 gap-3 mb-3")(
                    Div(
                        Label("LLM Model", cls="text-sm font-medium"),
                        Input(name="LLM_MODEL", value=vals.get("LLM_MODEL", "groq/llama-3.3-70b-versatile"),
                              placeholder="groq/llama-3.3-70b-versatile",
                              cls="input input-bordered w-full font-mono text-sm"),
                        P("LiteLLM model name. Examples:", cls="text-xs text-base-content/60 mt-1"),
                        Ul(cls="text-xs text-base-content/40 list-disc list-inside")(
                            Li("groq/llama-3.3-70b-versatile"),
                            Li("openai/gpt-4o"),
                            Li("ollama/llama3"),
                            Li("anthropic/claude-sonnet-4-20250514"),
                            Li("deepseek/deepseek-chat"),
                        ),
                    ),
                    Div(
                        Label("API Key", cls="text-sm font-medium"),
                        Input(name="LLM_API_KEY", value=vals.get("LLM_API_KEY", ""),
                              type="password", placeholder="sk-...", cls="input input-bordered w-full"),
                        P("API key for your LLM provider.", cls="text-xs text-base-content/60 mt-1"),
                    ),
                ),
                Div(cls="mb-3")(
                    Label("API Base URL (optional)", cls="text-sm font-medium"),
                    Input(name="LLM_API_BASE", value=vals.get("LLM_API_BASE", ""),
                          placeholder="https://api.groq.com/openai/v1",
                          cls="input input-bordered w-full font-mono text-sm"),
                    P("Custom endpoint. For Ollama use ", cls="text-xs text-base-content/60 mt-1 inline"),
                    Code("http://localhost:11434/v1", cls="text-xs"),
                    P(", for llamacpp use your server URL.", cls="text-xs text-base-content/60 inline"),
                ),
                Div(cls="flex items-center gap-2")(
                    Btn("Test LLM", cls="btn btn-outline btn-sm",
                        hx_post=settings_test_llm.to(),
                        hx_include="[name='LLM_MODEL'],[name='LLM_API_KEY'],[name='LLM_API_BASE']",
                        hx_target="#llm-test-result",
                        hx_swap="innerHTML"),
                    Span(id="llm-test-result", cls="text-sm"),
                ),
                cls="bg-base-100 shadow-sm rounded-lg p-4 mb-4",
            ),
            Fieldset(
                FieldsetLegend(icn("globe", "w-4 h-4"), " Google OAuth (GSC API)"),
                P("Credentials for Google Search Console API access.", cls="text-sm text-base-content/60 mb-3"),
                Div(cls="grid grid-cols-1 md:grid-cols-2 gap-3 mb-2")(
                    Div(
                        Label("Client ID", cls="text-sm font-medium"),
                        Input(name="GOOGLE_CLIENT_ID", value=vals.get("GOOGLE_CLIENT_ID", ""),
                              type="text", cls="input input-bordered w-full"),
                    ),
                    Div(
                        Label("Client Secret", cls="text-sm font-medium"),
                        Input(name="GOOGLE_CLIENT_SECRET", value=vals.get("GOOGLE_CLIENT_SECRET", ""),
                              type="password", cls="input input-bordered w-full"),
                    ),
                ),
                Div(cls="flex items-center gap-2")(
                    Btn("Test GSC", cls="btn btn-outline btn-sm",
                        hx_post=settings_test_gsc.to(),
                        hx_include="[name='GOOGLE_CLIENT_ID'],[name='GOOGLE_CLIENT_SECRET']",
                        hx_target="#gsc-test-result",
                        hx_swap="innerHTML"),
                    Span(id="gsc-test-result", cls="text-sm"),
                ),
                cls="bg-base-100 shadow-sm rounded-lg p-4 mb-4",
            ),
            Fieldset(
                FieldsetLegend(icn("zap", "w-4 h-4"), " PageSpeed Insights API"),
                P("Google API key with PageSpeed Insights enabled.", cls="text-sm text-base-content/60 mb-3"),
                Div(cls="flex gap-3 items-end")(
                    Div(cls="grow")(
                        Label("PS_API_KEY", cls="text-sm font-medium"),
                        Input(name="PS_API_KEY", value=vals.get("PS_API_KEY", ""),
                              type="password", placeholder="AIza...", cls="input input-bordered w-full"),
                    ),
                ),
                cls="bg-base-100 shadow-sm rounded-lg p-4 mb-4",
            ),
            Fieldset(
                FieldsetLegend(icn("database", "w-4 h-4"), " Database"),
                Label("SEEOOTTER_DB_URL", cls="text-sm font-medium"),
                P("SQLite database path.", cls="text-xs text-base-content/60 mb-2"),
                Input(name="SEEOOTTER_DB_URL", value=vals.get("SEEOOTTER_DB_URL", ""),
                      type="text", placeholder="sqlite:///nbs/data/seo.db", cls="input input-bordered w-full"),
                cls="bg-base-100 shadow-sm rounded-lg p-4 mb-4",
            ),
            Div(cls="flex justify-end")(
                Btn("Save Settings", cls="btn btn-primary", type="submit"),
            ),
        ),
    )


@rt
def settings_save(LLM_MODEL: str = "", LLM_API_KEY: str = "", LLM_API_BASE: str = "",
                  GOOGLE_CLIENT_ID: str = "", GOOGLE_CLIENT_SECRET: str = "",
                  SEEOOTTER_DB_URL: str = "", PS_API_KEY: str = ""):
    # keep existing env values as fallback when form fields are empty
    LLM_MODEL = LLM_MODEL or os.getenv("LLM_MODEL", "groq/llama-3.3-70b-versatile")
    LLM_API_KEY = LLM_API_KEY or os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY", "")
    LLM_API_BASE = LLM_API_BASE or os.getenv("LLM_API_BASE", "")
    GOOGLE_CLIENT_ID = GOOGLE_CLIENT_ID or os.getenv("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = GOOGLE_CLIENT_SECRET or os.getenv("GOOGLE_CLIENT_SECRET", "")
    SEEOOTTER_DB_URL = SEEOOTTER_DB_URL or os.getenv("SEEOOTTER_DB_URL", "")
    PS_API_KEY = PS_API_KEY or os.getenv("PS_API_KEY", "")
    data = {
        "LLM_MODEL": LLM_MODEL,
        "LLM_API_KEY": LLM_API_KEY,
        "LLM_API_BASE": LLM_API_BASE,
        "GOOGLE_CLIENT_ID": GOOGLE_CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": GOOGLE_CLIENT_SECRET,
        "SEEOOTTER_DB_URL": SEEOOTTER_DB_URL,
        "PS_API_KEY": PS_API_KEY,
    }
    _write_settings_env(data)
    if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
        _write_gsc_secrets(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET)
    load_dotenv(SETTINGS_ENV_PATH, override=True)
    return RedirectResponse("/settings?msg=Settings+saved+successfully", status_code=303)


def _write_gsc_secrets(client_id: str, client_secret: str):
    """Write GOOGLE_CLIENT_ID/SECRET to ~/.config/seootter/client_secrets.json for GSCAuth."""
    import json
    secrets = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": ["http://localhost"],
        }
    }
    path = CONFIG_DIR / "client_secrets.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(secrets, indent=2))


@rt
def settings_test_llm(LLM_MODEL: str = "", LLM_API_KEY: str = "", LLM_API_BASE: str = ""):
    try:
        import dspy
        kwargs = dict(model=LLM_MODEL, api_key=LLM_API_KEY)
        if LLM_API_BASE:
            kwargs["api_base"] = LLM_API_BASE
        lm = dspy.LM(**kwargs)
        dspy.configure(lm=lm)
        response = lm("Reply with exactly: LLM is working!")
        text = response[0] if isinstance(response, list) else str(response)
        return Div(cls="text-success text-sm")(
            Span(f"✓ {text[:200]}"),
        )
    except Exception as e:
        return Div(cls="text-error text-sm")(
            Span(f"✗ {e}"),
        )


@rt
def settings_test_gsc(GOOGLE_CLIENT_ID: str = "", GOOGLE_CLIENT_SECRET: str = ""):
    secrets = CONFIG_DIR / "client_secrets.json"
    if not secrets.exists():
        if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
            return Div(cls="text-warning text-sm")(
                Span("No client_secrets.json found. Enter credentials and Save first."),
            )
        _write_gsc_secrets(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET)
    try:
        auth = GSCAuth(secrets_file=str(secrets))
        creds = auth.get_credentials()
        sites = get_verified_sites(auth)
        if sites:
            return Div(cls="text-success text-sm")(
                Span("✓ Authenticated. Verified sites:"),
                Ul(*[Li(f"{s['site_url']} — {s['permission_level']}") for s in sites],
                   cls="mt-1 text-xs"),
            )
        return Div(cls="text-warning text-sm")(
            Span("✓ Authenticated but no verified sites found."),
        )
    except ValueError as e:
        return Div(cls="text-warning text-sm")(
            Span(f"✗ {e}"),
        )
    except Exception as e:
        return Div(cls="text-error text-sm")(
            Span(f"✗ {e}"),
        )


# ── Wuilt Store Management ────────────────────────────────────────

@rt("/wuILT/add")
def get():
    return Title("Add Wuilt Store"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " All Stores", href="/wuILT", cls="text-sm text-base-content/60 hover:text-primary mb-3 inline-flex items-center gap-1"),
        Div(cls="page-header page-fade")(
            H1(icn("store", "w-6 h-6 inline"), " Add Wuilt Store", cls="text-2xl font-bold"),
            P("Connect a Wuilt e-commerce store to sync products and optimize SEO", cls="subtitle"),
        ),
        Div(cls="max-w-2xl")(
            hint_box("You'll find your Store ID and API Key in your Wuilt dashboard under Settings → API. The store domain should match the domain in Google Search Console.", icon=icn("lightbulb")),
            Div(cls="section mt-4")(
                Form(method="post", action="/wuILT/add")(
                    Div(cls="grid grid-cols-1 md:grid-cols-2 gap-4")(
                        Fieldset(FieldsetLegend(cls="text-xs font-medium")("Store Name *"),
                            Input(name="name", placeholder="My Store", required=True, cls="input w-full"),
                            P("A friendly display name", cls="text-xs text-base-content/50 mt-1")),
                        Fieldset(FieldsetLegend(cls="text-xs font-medium")("Store ID *"),
                            Input(name="store_id", placeholder="Store_...", required=True, cls="input w-full font-mono"),
                            P("From Wuilt → Settings → API", cls="text-xs text-base-content/50 mt-1")),
                        Fieldset(FieldsetLegend(cls="text-xs font-medium")("API Key *"),
                            Input(name="api_key", type="password", required=True, cls="input w-full"),
                            P("Stored securely, never displayed again", cls="text-xs text-base-content/50 mt-1")),
                        Fieldset(FieldsetLegend(cls="text-xs font-medium")("Locale"),
                            Select(
                                Option("Arabic (ar)", value="ar", selected=True),
                                Option("English (en)", value="en"),
                                name="locale", cls="select w-full"),
                            P("Default locale for product URLs", cls="text-xs text-base-content/50 mt-1")),
                        Fieldset(FieldsetLegend(cls="text-xs font-medium")("Store Domain"),
                            Input(name="store_domain", placeholder="example.com", cls="input w-full"),
                            P("Used to correlate with GSC data", cls="text-xs text-base-content/50 mt-1"),
                            cls="md:col-span-2"),
                    ),
                    Div(cls="mt-6 flex items-center justify-between gap-2 pt-4 border-t border-base-200")(
                        P("After adding, you can sync products and pages from the store dashboard.", cls="text-xs text-base-content/50"),
                        Div(cls="flex gap-2")(
                            A("Cancel", href="/wuILT", cls="btn btn-ghost"),
                            Btn("Add Store →", cls="btn btn-primary", type="submit"),
                        ),
                    ),
                ),
            ),
        ),
    )


@rt("/wuILT/add")
def post(name: str, store_id: str, api_key: str, locale: str = "ar", store_domain: str = ""):
    with get_session() as session:
        add_or_update_wuilt_store(session, store_id=store_id, name=name, api_key=api_key, locale=locale, store_domain=store_domain)
        session.commit()
    return RedirectResponse("/wuILT", status_code=303)


@rt("/wuILT")
def wuilt_list():
    with get_session() as session:
        stores = session.exec(select(WuiltStore)).all()
        total = len(stores)
        return Title("Wuilt Stores"), Main(cls="container")(
            page_header(
                [icn("store", "w-6 h-6 inline"), " Wuilt Stores"],
                f"{total} store{'s' if total != 1 else ''} connected" if stores else "Connect your Wuilt e-commerce stores to optimize product SEO",
                actions=[A("+ Add Store", href="/wuILT/add", cls="btn btn-primary btn-sm")],
            ),
            Div(cls="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4")(
                *[A(
                    Div(cls="card-body p-5")(
                        Div(cls="flex items-start justify-between mb-3")(
                            Div(cls="flex items-center gap-3 min-w-0")(
                                Div(cls="w-10 h-10 rounded-lg bg-primary/10 flex items-center justify-center shrink-0")(icn("store", "w-5 h-5")),
                                Div(cls="min-w-0")(
                                    H3(s.name, cls="card-title text-base truncate"),
                                    P(s.store_id, cls="text-xs text-base-content/50 font-mono truncate"),
                                ),
                            ),
                            Span(s.locale.upper(), cls="badge badge-soft badge-sm shrink-0"),
                        ),
                        Div(cls="flex items-center justify-between text-xs text-base-content/50 pt-3 border-t border-base-200")(
                            Div(cls="flex items-center gap-1 truncate")(
                                icn("globe", "w-4 h-4"),
                                Span(s.store_domain or "No domain", cls="truncate"),
                            ),
                            icn("arrow-right", "w-4 h-4 text-base-content/30 group-hover:text-primary"),
                        ),
                    ),
                    href=f"/wuILT/{s.id}",
                    cls="card bg-base-100 shadow-sm hover:bg-base-200 hover:shadow-lg hover:-translate-y-1 transition-all duration-200 no-underline group rounded-xl",
                ) for s in stores]
            ) if stores else empty_state(
                icn("store"),
                "No Wuilt stores yet",
                "Connect your first Wuilt e-commerce store to sync products, optimize SEO, and track Google Search Console performance for your storefront.",
                cta_text="Add Your First Store",
                cta_href="/wuILT/add",
            ),
            Div(cls="mt-6")(
                hint_box("Stores connect via Wuilt's GraphQL API. You'll need your Store ID and API key from your Wuilt dashboard.", icon=icn("lightbulb")),
            ) if not stores else "",
        )


@rt("/wuILT/{store_pk:int}")
def wuilt_store(store_pk: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
        products = get_wuilt_products(session, store_pk)
        pages = get_wuilt_pages(session, store_pk)
        website, site_url, base_url = _resolve_store_site(store, session)
        store_metrics = get_site_metrics(session, site_url, days=30) if site_url else None
    store_delete_modal_id = f"store-delete-modal-{store_pk}"
    try:
        store_seo = sync_wuilt_store(api_key=store.api_key, store_id=store.store_id, locale=store.locale)
    except Exception:
        store_seo = None
    try:
        client = WuiltClient(api_key=store.api_key, store_id=store.store_id, locale=store.locale)
        collections = client.get_collections()
    except Exception:
        collections = []
    return Title(store.name), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " All Stores", href="/wuILT", cls="text-sm text-base-content/60 hover:text-primary mb-3 inline-flex items-center gap-1"),
        Div(cls="page-header page-fade")(
            Div(cls="page-header-row")(
                Div(cls="flex items-center gap-3 grow min-w-0")(
                    Div(cls="w-12 h-12 rounded-lg bg-primary/10 flex items-center justify-center shrink-0")(icn("store", "w-6 h-6")),
                    Div(cls="min-w-0")(
                        H1(store.name, cls="text-2xl font-bold truncate"),
                        P(Span("Store ID: ", cls="text-base-content/50"), Span(store.store_id, cls="font-mono text-xs"), cls="text-sm truncate"),
                    ),
                ),
                Div(cls="page-header actions")(
                    Button(icn("trash-2", "w-4 h-4"), " Delete", cls="btn btn-soft btn-error btn-sm",
                           onclick=f"document.getElementById('{store_delete_modal_id}').showModal()"),
                    A(icn("package", "w-4 h-4"), " Sync Products", href=f"/wuILT/{store_pk}/sync", cls="btn btn-outline btn-primary btn-sm"),
                    A(icn("file-text", "w-4 h-4"), " Sync Pages", href=f"/wuILT/{store_pk}/sync-pages", cls="btn btn-outline btn-secondary btn-sm"),
                    Div(cls="flex items-center gap-2")(
                        A(icn("zap", "w-4 h-4"), " Optimize All", cls="btn btn-primary btn-sm",
                          hx_get=f"/wuILT/{store_pk}/optimize",
                          hx_target="#page-content",
                          hx_push_url="true",
                          hx_indicator="#optimize-spinner",
                          hx_disabled_elt="this"),
                        Span(id="optimize-spinner", cls="htmx-indicator inline-flex items-center gap-1 text-xs text-base-content/50")(
                            Span(cls="loading loading-spinner loading-xs"),
                            " Processing 52 products with DSPy...",
                        ),
                    ) if site_url else "",
                ),
            ),
        ),
        Dialog(id=store_delete_modal_id, cls="modal")(
            Div(cls="modal-box")(
                Div(cls="flex items-center gap-3 mb-3")(
                    icn("alert-triangle", "w-6 h-6"),
                    H3("Delete this store?", cls="font-bold text-lg"),
                ),
                P("This will permanently delete ", Span(store.name, cls="font-semibold"), " and all of its products, pages, and SEO data. This action cannot be undone.", cls="text-base-content/60 mb-6"),
                Div(cls="modal-action")(
                    Form(method="dialog")(Button("Cancel", cls="btn btn-ghost")),
                    Form(method="post", action=f"/wuILT/{store_pk}/delete", cls="inline")(
                        Button("Yes, delete forever", cls="btn btn-error", type="submit"),
                    ),
                ),
            ),
            Form(method="dialog", cls="modal-backdrop")(Button("close")),
        ),
        Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6")(
            stat_card("Products", len(products), icon=icn("package"), href=f"#products"),
            stat_card("Collections", len(collections), icon=icn("book-open"), href=f"#collections"),
            stat_card("Pages", len(pages), icon=icn("file-text"), href=f"#pages"),
            stat_card("Locale", store.locale.upper(), icon=icn("globe")),
        ),
        Div(cls="section mb-6")(
            Div(cls="flex items-center justify-between mb-4")(
                Div()(
                    H2(icn("home", "w-5 h-5 inline"), " Homepage SEO", cls="section-title"),
                    P("How your store appears in search engine results", cls="section-subtitle"),
                ),
                A(icn("bar-chart-3", "w-4 h-4"), " GSC Data", icn("arrow-right", "w-3 h-3 inline"), href=f"/wuILT/{store_pk}/homepage-gsc", cls="btn btn-ghost btn-sm") if base_url else "",
            ),
            Div(cls="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4")(
                Div()(
                    Span("SEO Title", cls="label"),
                    P(store_seo["seo_title"] or "—", cls="font-medium mt-1") if store_seo else P("Could not load from API", cls="text-sm text-error mt-1"),
                ),
                Div()(
                    Span("SEO Description", cls="label"),
                    P(store_seo["seo_description"] or "—", cls="text-base-content/70 mt-1 line-clamp-3") if store_seo else P("Could not load from API", cls="text-sm text-error mt-1"),
                ),
            ),
            Div(cls="flex flex-wrap gap-2 pt-3 border-t border-base-200")(
                A(icn("pencil", "w-4 h-4"), " Edit SEO", href=f"/wuILT/{store_pk}/edit", cls="btn btn-sm btn-outline"),
                A(icn("globe", "w-4 h-4"), " View Store", href=f"https://{store.store_domain}" if store.store_domain else "#",
                  target="_blank", cls="btn btn-sm btn-ghost" + ("" if store.store_domain else " btn-disabled")),
            ) if store_seo else "",
        ),
        Div(cls="mb-6")(
            hint_box([
                Span(Strong(icn("link", "w-4 h-4"), " GSC: "), cls=""),
                A(website.name or website.url, href=site.to(id=website.id), cls="link link-primary font-medium") if website and store.website_id
                else Span("No GSC connection — ", cls="text-base-content/70"),
                A("set a domain or link a Website", href=f"/wuILT/{store_pk}/edit", cls="link link-primary") if not store.website_id and not store.store_domain else "",
            ], icon=icn("info")),
        ) if not (store.website_id and (website or store.store_domain)) else "",
        Div(cls="section mb-6")(
            Div(cls="flex items-center justify-between mb-4")(
                Div()(
                    H2(icn("bar-chart-3", "w-5 h-5 inline"), " GSC Performance (30d)", cls="section-title"),
                    P("Google Search Console metrics for this store's domain", cls="section-subtitle"),
                ),
            ),
            Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4")(
                stat_card("Clicks", f"{store_metrics['clicks']:,}" if store_metrics else "—", icon=icn("mouse-pointer-click")),
                stat_card("Impressions", f"{store_metrics['impressions']:,}" if store_metrics else "—", icon=icn("eye")),
                stat_card("Avg Position", f"{store_metrics['avg_position']}" if store_metrics else "—", icon=icn("map-pin")),
                stat_card("Avg CTR", f"{store_metrics['avg_ctr']}%" if store_metrics else "—", icon=icn("trending-up")),
            ) if store_metrics else Div(cls="text-center py-6 text-base-content/50")(
                icn("bar-chart-3", "w-8 h-8 block mb-2 opacity-50 mx-auto"),
                P("No GSC data synced yet", cls="font-medium"),
                P("Sync GSC data from the linked Website dashboard first.", cls="text-sm mt-1"),
            ),
        ) if site_url else "",
        Div(cls="section mb-6", id="products")(
            Div(cls="flex items-center justify-between mb-4")(
                Div()(
                    H2(icn("package", "w-5 h-5 inline"), f" Products ({len(products)})", cls="section-title"),
                    P("Your synced product catalog", cls="section-subtitle"),
                ),
                A("Sync →", href=f"/wuILT/{store_pk}/sync", cls="btn btn-ghost btn-sm"),
            ),
            Div(cls="overflow-x-auto")(
                Table(cls="table table-zebra table-hover")(
                    Thead(Tr(
                        Th("Title"),
                        Th("Handle"),
                        Th("Price", cls="text-right"),
                        Th("Opt.", cls="text-center"),
                        Th("GSC", cls="text-center"),
                        Th("Schema", cls="text-center"),
                        Th("Synced", cls="text-right"),
                    )),
                    Tbody(*[
                        Tr(
                            Td(A(p.title, href=f"/wuILT/{store_pk}/product-gsc/{p.id}" if base_url else "#",
                                cls="link link-hover font-medium text-sm"),
                               cls="max-w-64"),
                            Td(Span(p.handle, cls="text-xs text-base-content/50 font-mono"), cls="max-w-40"),
                            Td(Span(f"{p.price:.2f}" if p.price is not None else "—", cls="font-mono text-sm"),
                               cls="text-right"),
                            Td(
                                A(icn("sparkles", "w-4 h-4"), href="#", cls="btn btn-xs btn-ghost" + (" text-primary" if not p.last_optimized_at else ""),
                                  hx_get=f"/wuILT/{store_pk}/product-optimize/{p.id}",
                                  hx_target="#wuilt-modal-content",
                                  hx_swap="innerHTML",
                                  title="Optimize with DSPy" + (f" (last: {p.last_optimized_at.strftime('%Y-%m-%d')})" if p.last_optimized_at else "")),
                                cls="text-center",
                            ),
                            Td(
                                A(icn("bar-chart-3", "w-4 h-4"), href=f"/wuILT/{store_pk}/product-gsc/{p.id}", cls="btn btn-xs btn-ghost",
                                  title="View GSC analytics for this product") if base_url
                                else Span("—", cls="text-base-content/30", title="Set store_domain or link a Website to enable GSC"),
                                cls="text-center",
                            ),
                            Td(
                                A(icn("search", "w-4 h-4"), href="#", cls="btn btn-xs btn-ghost",
                                  hx_get=f"/wuILT/{store_pk}/product-schema/{p.id}",
                                  hx_target="#wuilt-modal-content",
                                  hx_swap="innerHTML",
                                  title="Validate schema & predict schemas"),
                                cls="text-center",
                            ),
                            Td(p.synced_at.strftime("%b %d") if p.synced_at else "—", cls="text-right text-xs text-base-content/50"),
                        ) for p in products
                    ]) if products else Tr(Td(empty_state(icn("package"), "No products yet", "Sync your store to import products from Wuilt.", cta_text="Sync Products", cta_href=f"/wuILT/{store_pk}/sync"), colspan="7")),
                ),
            ),
        ),
        H2(f"Collections ({len(collections)})", cls="text-lg font-semibold mb-3"),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra")(
                Thead(Tr(Th("Title"), Th("Handle"), Th("SEO Title"), Th("GSC"))),
                Tbody(*[
                    Tr(
                        Td(c["title"], cls="font-medium"),
                        Td(c["handle"], cls="text-sm text-base-content/60"),
                        Td((c.get("seo") or {}).get("title") or "—", cls="text-sm"),
                        Td(
                            A(icn("bar-chart-3", "w-4 h-4"), href=f"/wuILT/{store_pk}/collection-gsc/{c['handle']}", cls="btn btn-xs btn-ghost",
                              title="View GSC analytics for this collection") if base_url
                            else Span("—", cls="text-base-content/30"),
                        ),
                    ) for c in collections
                ]) if collections else Tr(Td("No collections synced yet.", colspan="4")),
            ),
        ),
        H2(f"Pages ({len(pages)})", cls="text-lg font-semibold mb-3"),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra")(
                Thead(Tr(Th("Name"), Th("Handle"), Th("Type"), Th("Status"), Th("SEO Title"), Th("GSC"))),
                Tbody(*[
                    Tr(
                        Td(p.name),
                        Td(p.handle, cls="text-sm text-base-content/60"),
                        Td(p.page_type, cls="text-sm"),
                        Td(Span(p.status, cls="badge badge-soft badge-sm " + ("badge-success" if p.status == "PUBLISHED" else "badge-ghost"))),
                        Td(p.seo_title or "—", cls="text-sm"),
                        Td(
                            A(icn("bar-chart-3", "w-4 h-4"), href=f"/wuILT/{store_pk}/page-gsc/{p.id}", cls="btn btn-xs btn-ghost",
                              title="View GSC analytics for this page") if base_url
                            else Span("—", cls="text-base-content/30", title="Set store_domain or link a Website to enable GSC"),
                        ),
                    ) for p in pages
                ]) if pages else Tr(Td("No pages synced yet.", colspan="6")),
            ),
        ),
        Dialog(id="wuilt-modal", cls="modal")(
            Div(cls="modal-box max-w-3xl")(
                Div(cls="flex justify-end")(
                    Form(method="dialog")(Button(icn("x", "w-4 h-4"), cls="btn btn-sm btn-circle btn-ghost")),
                ),
                Div(id="wuilt-modal-content"),
            ),
            Form(method="dialog", cls="modal-backdrop")(Button("close")),
        ),
    )


def _store_base_url(store) -> str:
    """Build clean base URL from store_domain, stripping any locale path to avoid duplication."""
    raw = store.store_domain or ""
    raw = raw.replace("https://", "").replace("http://", "").rstrip("/")
    for loc in ("/ar", "/en"):
        if raw.endswith(loc):
            raw = raw[: -len(loc)]
            break
    return f"https://{raw}"


def _resolve_store_site(store, session):
    """Resolve site_url, base_url, and website from a store record."""
    website = None
    site_url = None
    base_url = None
    if store.website_id:
        website = session.get(Website, store.website_id)
    if not website and store.store_domain:
        raw = store.store_domain.replace("https://", "").replace("http://", "").rstrip("/")
        for loc in ("/ar", "/en"):
            if raw.endswith(loc):
                raw = raw[: -len(loc)]
                break
        website = session.exec(select(Website).where(Website.url.contains(raw))).first()
    if website:
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        base_url = website.url.rstrip("/")
    elif store.store_domain:
        base_url = _store_base_url(store)
        raw_domain = base_url.replace("https://", "")
        site_url = f"sc-domain:{raw_domain}"
    return website, site_url, base_url


def _render_gsc_analysis_modal(session, site_url, page_url, title, page_type=""):
    """Render full GSC analysis for any page URL (analytics, queries, trends, wins, green keywords, FAQ)."""
    start, end = get_date_range("last_days", days=30)
    analytics = get_page_analytics(session, site_url, page_url, start, end)
    queries = get_top_queries(session, site_url, start, end, page_path=page_url, limit=20)
    trends = detect_query_trends(session, site_url, page_path=page_url, days=30, limit=50)
    wins = get_wins(session, site_url, start, end, page_url=page_url)

    trend_map = {t["query"]: t for t in trends}
    rising = [t for t in trends if t["trend"] == "rising"][:5]
    declining = [t for t in trends if t["trend"] == "declining"][:5]
    green = [t for t in trends if t["trend"] == "rising" and t["prev_impressions"] <= 5][:5]
    faq_queries = extract_faq_queries(queries)
    wins_page = [w for w in wins if w["avg_position"] >= 10][:5]

    has_data = analytics['total_clicks'] > 0 or analytics['total_impressions'] > 0 or queries

    if not has_data:
        return empty_state(
            icn("bar-chart-3"),
            "No GSC data yet",
            "This page hasn't accumulated enough Google Search Console data. Either this page is new, hasn't been indexed yet, or you need to sync GSC data from the linked Website dashboard.",
        )

    return Div(cls="space-y-6")(
        Div(cls="section")(
            Div(cls="flex items-center justify-between mb-4")(
                Div()(
                    H2(icn("trending-up", "w-5 h-5 inline"), " Performance (30d)", cls="section-title"),
                    P("Aggregate metrics from Google Search Console", cls="section-subtitle"),
                ),
            ),
            Div(cls="grid grid-cols-2 lg:grid-cols-4 gap-4")(
                stat_card("Clicks", f"{analytics['total_clicks']:,}", icon=icn("mouse-pointer-click")),
                stat_card("Impressions", f"{analytics['total_impressions']:,}", icon=icn("eye")),
                stat_card("Avg Position", f"{analytics['avg_position']:.1f}", icon=icn("map-pin")),
                stat_card("Avg CTR", f"{analytics['avg_ctr']*100:.1f}%" if analytics['avg_ctr'] else "0%", icon=icn("trending-up")),
            ),
        ),
        Div(cls="section")(
            H2(icn("search", "w-5 h-5 inline"), " Query Analysis", cls="section-title mb-1"),
            P("Trends, opportunities, and patterns from search queries", cls="section-subtitle mb-4"),
            Div(cls="grid grid-cols-1 md:grid-cols-2 gap-4")(
                Div(cls="p-4 rounded-lg border border-success/20 bg-success/5")(
                    Div(cls="flex items-center justify-between mb-2")(
                        Span(icn("trending-up", "w-4 h-4"), " Rising", cls="font-semibold text-sm text-success"),
                        Span(f"{len(rising)}", cls="badge badge-soft-success badge-sm"),
                    ),
                    Ul(*[Li(Span(t["query"], cls="font-medium text-sm"), Br(), Span(f"pos {t['recent_position']:.1f} · Δ{t['position_change']:+.1f}", cls="text-xs text-base-content/50")) for t in rising],
                       cls="space-y-1.5") if rising else P("No rising queries yet", cls="text-sm text-base-content/50 italic"),
                ),
                Div(cls="p-4 rounded-lg border border-warning/20 bg-warning/5")(
                    Div(cls="flex items-center justify-between mb-2")(
                        Span(icn("trending-down", "w-4 h-4"), " Declining", cls="font-semibold text-sm text-warning"),
                        Span(f"{len(declining)}", cls="badge badge-soft-warning badge-sm"),
                    ),
                    Ul(*[Li(Span(t["query"], cls="font-medium text-sm"), Br(), Span(f"pos {t['recent_position']:.1f} · Δ{t['position_change']:+.1f}", cls="text-xs text-base-content/50")) for t in declining],
                       cls="space-y-1.5") if declining else P("No declining queries", cls="text-sm text-base-content/50 italic"),
                ),
                Div(cls="p-4 rounded-lg border border-accent/20 bg-accent/5")(
                    Div(cls="flex items-center justify-between mb-2")(
                        Span(icn("circle", "w-4 h-4"), " Green Keywords", cls="font-semibold text-sm text-accent"),
                        Span(f"{len(green)}", cls="badge badge-soft-info badge-sm"),
                    ),
                    Ul(*[Li(Span(t["query"], cls="font-medium text-sm"), Br(), Span(f"{t['recent_impressions']} impr · pos {t['recent_position']:.1f}", cls="text-xs text-base-content/50")) for t in green],
                       cls="space-y-1.5") if green else P("No green keywords yet", cls="text-sm text-base-content/50 italic"),
                ),
                Div(cls="p-4 rounded-lg border border-info/20 bg-info/5")(
                    Div(cls="flex items-center justify-between mb-2")(
                        Span(icn("trophy", "w-4 h-4"), " Wins (low rank)", cls="font-semibold text-sm text-info"),
                        Span(f"{len(wins_page)}", cls="badge badge-soft-info badge-sm"),
                    ),
                    Ul(*[Li(Span(w["query"], cls="font-medium text-sm"), Br(), Span(f"{w['total_impressions']} impr · pos {w['avg_position']:.1f}", cls="text-xs text-base-content/50")) for w in wins_page],
                       cls="space-y-1.5") if wins_page else P("No high-impression / low-rank queries", cls="text-sm text-base-content/50 italic"),
                ),
            ),
        ),
        Div(cls="section")(
            Div(cls="flex items-center justify-between mb-3")(
                H2(icn("help-circle", "w-5 h-5 inline"), " FAQ Opportunities", cls="section-title mb-0"),
                Span(f"{len(faq_queries)}", cls="badge badge-soft-info badge-sm"),
            ),
            P("Question queries that could become FAQ schema on this page", cls="section-subtitle mb-3"),
            Div(cls="flex flex-wrap gap-2")(
                *[Span(q, cls="badge badge-soft badge-sm cursor-default", title=q) for q in faq_queries[:15]]
            ) if faq_queries else P("No question queries found", cls="text-sm text-base-content/50 italic"),
        ),
        Div(cls="section")(
            Div(cls="flex items-center justify-between mb-3")(
                H2(icn("key", "w-5 h-5 inline"), f" Top Queries ({len(queries)})", cls="section-title mb-0"),
            ),
            P("All search queries driving traffic to this page", cls="section-subtitle mb-3"),
            Div(cls="overflow-x-auto")(
                Table(cls="table table-zebra table-hover table-sm")(
                    Thead(Tr(
                        Th("#", cls="w-8"),
                        Th("Query"),
                        Th("Clicks", cls="text-right"),
                        Th("Impr", cls="text-right"),
                        Th("Pos", cls="text-right"),
                        Th("CTR", cls="text-right"),
                    )),
                    Tbody(*[
                        Tr(
                            Td(Span(str(i + 1), cls="text-base-content/40 text-xs font-mono")),
                            Td(A(q["query"], href=f"https://www.google.com/search?q={q['query']}", target="_blank", cls="link link-hover text-sm")),
                            Td(f"{q['total_clicks']:,}", cls="text-right font-medium"),
                            Td(f"{q['total_impressions']:,}", cls="text-right text-base-content/70"),
                            Td(Span(f"{q['avg_position']:.1f}", cls="badge badge-ghost badge-sm"), cls="text-right"),
                            Td(Span(f"{q['avg_ctr']*100:.1f}%", cls=("text-success" if q['avg_ctr'] * 100 >= 5 else "text-base-content/70")), cls="text-right"),
                        ) for i, q in enumerate(queries)
                    ]) if queries else Tr(Td(P("No queries found for this page in the last 30 days.", cls="text-sm text-base-content/50 italic text-center py-4"), colspan="6")),
                ),
            ),
        ),
    )


@rt("/wuILT/{store_pk:int}/product-gsc/{pid:int}")
def wuilt_product_gsc(store_pk: int, pid: int):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            product = session.get(WuiltProduct, pid)
            if not store or not product or product.wuilt_store_id != store_pk:
                return Title("Not found"), Main(cls="container")(empty_state(icn("search"), "Product not found", "This product doesn't exist or has been deleted.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            _, site_url, base_url = _resolve_store_site(store, session)
            if not site_url:
                return Title("No GSC"), Main(cls="container")(empty_state(icn("bar-chart-3"), "No GSC connection", "Set the store domain or link a Website to enable Google Search Console data.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            product_url = f"{base_url}/{store.locale}/product/all/{product.handle}"
            analysis = _render_gsc_analysis_modal(session, site_url, product_url, product.title, "product")
    except Exception as e:
        return Title("Error"), Main(cls="container")(empty_state(icn("x-circle"), "Something went wrong", f"Error: {e}", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
    return Title(f"{product.title} - GSC - {store.name}"), Main(cls="container")(
        page_header(
            [icn("bar-chart-3", "w-6 h-6 inline"), f" {product.title}"],
            f"Google Search Console analysis · {store.name}",
            back=f"/wuILT/{store_pk}",
            actions=[
                A(icn("sparkles", "w-4 h-4"), " Optimize with DSPy", href="#", cls="btn btn-primary btn-sm",
                  hx_get=f"/wuILT/{store_pk}/product-optimize/{pid}",
                  hx_target="#wuilt-modal-content",
                  hx_swap="innerHTML"),
                A(icn("globe", "w-4 h-4"), " Open page", href=product_url, target="_blank", cls="btn btn-ghost btn-sm"),
            ],
        ),
        analysis,
    )


@rt("/wuILT/{store_pk:int}/page-gsc/{pid:int}")
def wuilt_page_gsc(store_pk: int, pid: int):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            page = session.get(WuiltPage, pid)
            if not store or not page or page.wuilt_store_id != store_pk:
                return Title("Not found"), Main(cls="container")(empty_state(icn("search"), "Page not found", "This page doesn't exist or has been deleted.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            _, site_url, base_url = _resolve_store_site(store, session)
            if not site_url:
                return Title("No GSC"), Main(cls="container")(empty_state(icn("bar-chart-3"), "No GSC connection", "Set the store domain or link a Website to enable Google Search Console data.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            page_url = f"{base_url}/{store.locale}/{page.handle}"
            analysis = _render_gsc_analysis_modal(session, site_url, page_url, page.name, "page")
    except Exception as e:
        return Title("Error"), Main(cls="container")(empty_state(icn("x-circle"), "Something went wrong", f"Error: {e}", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
    return Title(f"{page.name} - GSC - {store.name}"), Main(cls="container")(
        page_header(
            [icn("file-text", "w-6 h-6 inline"), f" {page.name}"],
            f"Google Search Console analysis · {store.name}",
            back=f"/wuILT/{store_pk}",
            actions=[A(icn("globe", "w-4 h-4"), " Open page", href=page_url, target="_blank", cls="btn btn-ghost btn-sm")],
        ),
        analysis,
    )


@rt("/wuILT/{store_pk:int}/homepage-gsc")
def wuilt_homepage_gsc(store_pk: int):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            if not store:
                return Title("Not found"), Main(cls="container")(empty_state(icn("search"), "Store not found", "This store doesn't exist or has been deleted.", cta_text="← All Stores", cta_href="/wuILT"))
            _, site_url, base_url = _resolve_store_site(store, session)
            if not site_url:
                return Title("No GSC"), Main(cls="container")(empty_state(icn("bar-chart-3"), "No GSC connection", "Set the store domain or link a Website to enable Google Search Console data.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            homepage_url = f"{base_url}/{store.locale}"
            analysis = _render_gsc_analysis_modal(session, site_url, homepage_url, f"{store.name} — Homepage", "homepage")
    except Exception as e:
        return Title("Error"), Main(cls="container")(empty_state(icn("x-circle"), "Something went wrong", f"Error: {e}", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
    return Title(f"Homepage GSC - {store.name}"), Main(cls="container")(
        page_header(
            [icn("home", "w-6 h-6 inline"), " Homepage"],
            f"Google Search Console analysis · {store.name}",
            back=f"/wuILT/{store_pk}",
            actions=[A(icn("globe", "w-4 h-4"), " Open homepage", href=homepage_url, target="_blank", cls="btn btn-ghost btn-sm")],
        ),
        analysis,
    )


@rt("/wuILT/{store_pk:int}/collection-gsc/{handle}")
def wuilt_collection_gsc(store_pk: int, handle: str):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            if not store:
                return Title("Not found"), Main(cls="container")(empty_state(icn("search"), "Store not found", "This store doesn't exist or has been deleted.", cta_text="← All Stores", cta_href="/wuILT"))
            _, site_url, base_url = _resolve_store_site(store, session)
            if not site_url:
                return Title("No GSC"), Main(cls="container")(empty_state(icn("bar-chart-3"), "No GSC connection", "Set the store domain or link a Website to enable Google Search Console data.", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
            collection_url = f"{base_url}/{store.locale}/collection/{handle}"
            analysis = _render_gsc_analysis_modal(session, site_url, collection_url, f"Collection: {handle}", "collection")
    except Exception as e:
        return Title("Error"), Main(cls="container")(empty_state(icn("x-circle"), "Something went wrong", f"Error: {e}", cta_text="← Back to Store", cta_href=f"/wuILT/{store_pk}"))
    return Title(f"Collection GSC - {store.name}"), Main(cls="container")(
        page_header(
            [icn("book-open", "w-6 h-6 inline"), f" {handle}"],
            f"Collection · {store.name}",
            back=f"/wuILT/{store_pk}",
            actions=[A(icn("globe", "w-4 h-4"), " Open collection", href=collection_url, target="_blank", cls="btn btn-ghost btn-sm")],
        ),
        analysis,
    )


@rt("/wuILT/{store_pk:int}/product-schema/{pid:int}")
def wuilt_product_schema(store_pk: int, pid: int):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            product = session.get(WuiltProduct, pid)
            if not store or not product or product.wuilt_store_id != store_pk:
                return Div(cls="alert alert-error")(Span("Product not found"))
            website = session.get(Website, store.website_id) if store.website_id else None
            if not website and store.store_domain:
                raw = store.store_domain.replace("https://", "").replace("http://", "").rstrip("/")
                for loc in ("/ar", "/en"):
                    if raw.endswith(loc):
                        raw = raw[: -len(loc)]
                        break
                website = session.exec(select(Website).where(Website.url.contains(raw))).first()
            if not website and not store.store_domain:
                return Div(cls="alert alert-warning")(Span("Set store_domain or link a Website."))
        product_url = f"{_store_base_url(store)}/{store.locale}/product/all/{product.handle}"
        validation = validate_page(product_url)
        text_content = re.sub(r"<[^>]+>", "", product.description_html or "") if product.description_html else ""
        content = f"{product.title}\n{text_content[:2000]}"
        predictions = predict_schemas(content) if content.strip() else {"suggestions": [], "reasoning": "No content"}
    except Exception as e:
        return Div(cls="alert alert-error")(Span(f"Schema check failed: {e}"))
    return Div(cls="card bg-base-100 shadow-sm mb-4 rounded-xl")(
        Div(cls="card-body")(
            Div(cls="flex items-start justify-between")(
                H3(icn("search", "w-5 h-5"), " Schema Analysis", cls="card-title text-base"),
                Span(product.title, cls="text-sm text-base-content/60"),
            ),
            H4("Validation", cls="text-sm font-semibold mt-2 mb-1"),
            Div(cls="stats shadow-sm")(
                Div(cls="stat py-2")(
                    Div("Status", cls="stat-title text-xs"),
                    Div(Span(icn("check-circle", "w-4 h-4") if validation.get("fetch_status") == 200 else Span(icn("x-circle", "w-4 h-4"), f" HTTP {validation.get('fetch_status', 'error')}"), cls="text-sm")),
                ),
                Div(cls="stat py-2")(
                    Div("Schemas", cls="stat-title text-xs"),
                    Div(str(validation["summary"]["total_schemas"]), cls="stat-value text-lg"),
                ),
                Div(cls="stat py-2")(
                    Div("Valid", cls="stat-title text-xs"),
                    Div(f"{validation['summary']['valid_count']}/{validation['summary']['total_schemas']}", cls="stat-value text-sm " + ("text-success" if validation['summary']['valid_count'] == validation['summary']['total_schemas'] else "text-warning")),
                ),
            ),
            Div(cls="mt-2 space-y-1")(
                *[Div(cls="flex items-center gap-2 text-xs")(
                    icn("check-circle", "w-4 h-4") if s["google_supported"] else icn("alert-triangle", "w-4 h-4"),
                    Span(s["type"], cls="font-medium"),
                    Span("Google Supported" if s["google_supported"] else "Unknown type", cls="text-base-content/60"),
                    Span("✓ Valid" if s["is_valid"] else "✗ Issues", cls=("text-success" if s["is_valid"] else "text-error")),
                ) for s in validation.get("schemas_found", [])],
            ) if validation.get("schemas_found") else P("No structured data found.", cls="text-xs text-warning mt-1"),
            H4(icn("brain", "w-4 h-4"), " Schema Predictions", cls="text-sm font-semibold mt-3 mb-1"),
            Div(cls="flex flex-wrap gap-2")(
                *[Span(f"{s['type']}: {s['score']}%", cls="badge badge-sm " + ("badge-primary" if s['score'] >= 70 else "badge-soft")) for s in predictions.get("suggestions", [])],
            ) if predictions.get("suggestions") else P("No predictions available.", cls="text-xs text-base-content/60"),
            P(predictions.get("reasoning", ""), cls="text-xs text-base-content/50 mt-1 italic"),
            Div(cls="mt-2")(
                A("View Live Page", href=product_url, target="_blank", cls="link link-primary text-xs"),
            ),
        ),
    ) + Script("document.getElementById('wuilt-modal').showModal()")


@rt("/wuILT/{store_pk:int}/product-optimize/{pid:int}")
def wuilt_product_optimize(store_pk: int, pid: int):
    try:
        with get_session() as session:
            store = session.get(WuiltStore, store_pk)
            product = session.get(WuiltProduct, pid)
            if not store or not product or product.wuilt_store_id != store_pk:
                return Div(cls="alert alert-error")(Span("Product not found"))
            website, site_url, base_url = _resolve_store_site(store, session)
        gsc_data = {}
        if site_url:
            start, end = get_date_range("last_days", days=30)
            try:
                with get_session() as gsc_session:
                    analytics = get_page_analytics(gsc_session, site_url, product.handle, start, end)
                gsc_data = dict(
                    top_queries=analytics.get("top_queries") or [],
                    total_impressions=analytics.get("total_impressions", 0),
                    avg_position=analytics.get("avg_position", 0.0),
                    avg_ctr=analytics.get("avg_ctr", 0.0),
                )
            except Exception:
                pass
        optimized = optimize_product(
            product_title=product.title,
            description_html=product.description_html or "",
            short_description=product.short_description or "",
            language=store.locale,
            **gsc_data,
        )
    except Exception as e:
        return Div(cls="alert alert-error")(Span(f"DSPy generation failed: {e}"))
    before = [
        ("SEO Title", product.seo_title or "—"),
        ("SEO Description", product.seo_description or "—"),
        ("Description", (product.description_html or "")[:200] or "—"),
        ("Short Description", product.short_description or "—"),
    ]
    after_fields = ["seo_title", "seo_description", "optimized_description_html", "optimized_short_description"]
    return Div(
        H3(icn("sparkles", "w-5 h-5"), f" Optimize — {product.title}", cls="text-lg font-bold mb-1"),
        P(f"GSC: {gsc_data.get('total_impressions', 0):,} impressions · pos {gsc_data.get('avg_position', 0):.1f} · {len(gsc_data.get('top_queries', []))} queries" if gsc_data else "No GSC data available", cls="text-xs text-base-content/50 mb-4"),
        Div(cls="mb-4 border border-base-200 rounded-xl overflow-hidden")(
            Div(cls="grid grid-cols-3 text-xs font-medium bg-base-200 px-3 py-1.5")(
                Span("Field", cls="text-base-content/60"), Span("Before", cls="text-base-content/60"), Span("After", cls="text-base-content/60"),
            ),
            *[Div(cls="grid grid-cols-3 gap-2 px-3 py-2 border-t border-base-200 even:bg-base-200/30")(
                Span(label, cls="text-[11px] font-medium text-base-content/70"),
                Span(val[:200], cls="text-[11px] text-base-content/40 line-clamp-2") if isinstance(val, str) else Span(str(val), cls="text-[11px] text-base-content/40 line-clamp-2"),
                Span((optimized.get(after_label) or "")[:200], cls="text-[11px] text-primary line-clamp-2"),
            ) for (label, val), after_label in zip(before, after_fields)],
        ),
        Form(
            Fieldset(FieldsetLegend("SEO Title"),
                Input(name="seo_title", value=optimized["seo_title"], cls="input w-full")),
            Fieldset(FieldsetLegend("SEO Description"),
                Textarea(optimized["seo_description"], name="seo_description", cls="textarea w-full", rows=3)),
            Fieldset(FieldsetLegend("Description HTML"),
                Textarea(optimized.get("optimized_description_html", ""), name="description_html", cls="textarea w-full font-mono text-xs", rows=6)),
            Fieldset(FieldsetLegend("Short Description"),
                Textarea(optimized.get("optimized_short_description", ""), name="short_description", cls="textarea w-full", rows=2)),
            Input(type="hidden", name="pid", value=str(pid)),
            Div(cls="modal-action")(
                Form(method="dialog")(Button("Cancel", cls="btn btn-ghost")),
                Button(icn("sparkles", "w-4 h-4"), " Save & Push to Wuilt", cls="btn btn-primary", type="submit",
                       hx_post=f"/wuILT/{store_pk}/product-save-seo",
                       hx_target="#wuilt-modal-content",
                       hx_swap="innerHTML"),
            ),
            action="#", method="post",
        ),
    ) + Script("document.getElementById('wuilt-modal').showModal()")


@rt("/wuILT/{store_pk:int}/product-save-seo")
def wuilt_product_save_seo(store_pk: int, seo_title: str, seo_description: str, description_html: str, short_description: str, pid: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        product = session.get(WuiltProduct, pid)
        if not store or not product or product.wuilt_store_id != store_pk:
            return Div(cls="alert alert-error")(Span("Product not found"))
    client = WuiltClient(api_key=store.api_key, store_id=store.store_id, locale=store.locale)
    try:
        result = client.update_product_seo(
            product_id=product.wuilt_product_id,
            seo_title=seo_title,
            seo_description=seo_description,
            description_html=description_html,
            short_description=short_description,
        )
        pushed = True
        push_err = ""
    except Exception as e:
        pushed = False
        push_err = str(e)
    with get_session() as session:
        p = session.get(WuiltProduct, pid)
        if p:
            p.optimized_seo_title = seo_title
            p.optimized_seo_description = seo_description
            p.optimized_description_html = description_html
            p.optimized_short_description = short_description
            p.last_optimized_at = datetime.now()
            session.commit()
    return Div(cls="card bg-base-100 shadow-sm rounded-xl")(
        Div(cls="card-body")(
            Div(cls="flex items-center gap-2")(
                icn("sparkles", "w-5 h-5") if pushed else icn("x-circle", "w-5 h-5"),
                H3(product.title, cls="card-title text-base"),
            ),
            P(icn("check-circle", "w-4 h-4 text-success"), " Saved locally. SEO pushed to Wuilt." if pushed else f" Saved locally. Push failed: {push_err}", cls="text-sm mt-1"),
            Div(cls="mt-3 flex gap-2")(
                A(icn("arrow-left", "w-4 h-4"), " Back", href=f"/wuILT/{store_pk}", cls="btn btn-ghost btn-sm"),
            ),
        ),
    )


@rt("/wuILT/{store_pk:int}/sync")
def wuilt_sync_products(store_pk: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
    result = sync_wuilt_products(store.api_key, store.store_id, store.name, store.locale)
    return Title(f"Sync Complete - {store.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Store", href=f"/wuILT/{store_pk}", cls="link link-primary mb-4"),
        H1("Product Sync Complete", cls="text-2xl font-bold mb-4"),
        Div(cls="stats shadow")(
            Div(cls="stat")(
                Div("Total", cls="stat-title"),
                Div(str(result["total"]), cls="stat-value"),
            ),
            Div(cls="stat")(
                Div("Created", cls="stat-title"),
                Div(str(result["created"]), cls="stat-value text-success"),
            ),
            Div(cls="stat")(
                Div("Updated", cls="stat-title"),
                Div(str(result["updated"]), cls="stat-value text-info"),
            ),
        ),
        Div(cls="mt-4")(
            A("View Store", href=f"/wuILT/{store_pk}", cls="btn btn-primary"),
        ),
    )


@rt("/wuILT/{store_pk:int}/sync-pages")
def wuilt_sync_pages(store_pk: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
    result = sync_wuilt_pages(store.api_key, store.store_id, store.name, store.locale)
    return Title(f"Pages Sync Complete - {store.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Store", href=f"/wuILT/{store_pk}", cls="link link-primary mb-4"),
        H1("Pages Sync Complete", cls="text-2xl font-bold mb-4"),
        Div(cls="stats shadow")(
            Div(cls="stat")(
                Div("Total", cls="stat-title"),
                Div(str(result["total"]), cls="stat-value"),
            ),
            Div(cls="stat")(
                Div("Created", cls="stat-title"),
                Div(str(result["created"]), cls="stat-value text-success"),
            ),
            Div(cls="stat")(
                Div("Updated", cls="stat-title"),
                Div(str(result["updated"]), cls="stat-value text-info"),
            ),
        ),
        Div(cls="mt-4")(
            A("View Store", href=f"/wuILT/{store_pk}", cls="btn btn-primary"),
        ),
    )


@rt("/wuILT/{store_pk:int}/optimize")
def wuilt_optimize_products(store_pk: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
        website, site_url, base_url = _resolve_store_site(store, session)

    if not site_url:
        return Title("No GSC Connection"), Main(cls="container")(
            page_header("Cannot Optimize", "Set store_domain or link a Website for GSC enrichment.", back=f"/wuILT/{store_pk}"),
            empty_state(icn("bar-chart-3"), "No GSC data source", "Set the store domain or link a Website to enable GSC-enriched optimization.", cta_text="Edit Store", cta_href=f"/wuILT/{store_pk}/edit"),
        )

    start, end = get_date_range("last_days", days=30)
    db_url = None

    results = batch_optimize_products(
        store.api_key, store.store_id,
        site_url=site_url,
        start_date=start,
        end_date=end,
        locale=store.locale,
        db_url=db_url,
    )

    with get_session() as session:
        updated = 0
        for r in results:
            if "error" in r:
                continue
            pid = r["product_id"]
            product = session.exec(
                select(WuiltProduct).where(
                    WuiltProduct.wuilt_store_id == store_pk,
                    WuiltProduct.wuilt_product_id == pid
                )
            ).first()
            if product:
                product.optimized_seo_title = r["optimized"]["seo_title"]
                product.optimized_seo_description = r["optimized"]["seo_description"]
                product.optimized_description_html = r["optimized"]["optimized_description_html"]
                product.optimized_short_description = r["optimized"]["optimized_short_description"]
                product.last_optimized_at = datetime.now()
                updated += 1
        session.commit()

    errors = [r for r in results if "error" in r]
    push_errors = [r for r in results if "push_error" in r]
    return Title(f"Optimization Complete - {store.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Store", href=f"/wuILT/{store_pk}", cls="link link-primary mb-4"),
        H1("SEO Optimization Complete", cls="text-2xl font-bold mb-4"),
        P(f"Products processed via DSPy and pushed to Wuilt.", cls="text-base-content/60 mb-4"),
        Div(cls="stats shadow mb-6")(
            Div(cls="stat")(
                Div("Total", cls="stat-title"),
                Div(str(len(results)), cls="stat-value"),
            ),
            Div(cls="stat")(
                Div("Updated Locally", cls="stat-title"),
                Div(str(updated), cls="stat-value text-success"),
            ),
            Div(cls="stat")(
                Div("Wuilt Push Failed", cls="stat-title"),
                Div(str(len(push_errors)), cls="stat-value text-warning"),
            ),
            Div(cls="stat")(
                Div("Errors", cls="stat-title"),
                Div(str(len(errors)), cls="stat-value text-error"),
            ),
        ),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra")(
                Thead(Tr(Th("Product"), Th("Status"), Th("New SEO Title"), Th("New SEO Desc"))),
                Tbody(*[
                    Tr(
                        Td(r.get("title", "?")),
                        Td(
                            icn("check-circle", "w-4 h-4 text-success") if "error" not in r and "push_error" not in r
                            else Span(icn("alert-triangle", "w-4 h-4 text-warning"), f" Push: {r['push_error']}") if "push_error" in r
                            else Span(icn("x-circle", "w-4 h-4 text-error"), f" {r['error']}"),
                        ),
                        Td(r["optimized"]["seo_title"][:60] if "error" not in r else "—", cls="text-sm"),
                        Td(r["optimized"]["seo_description"][:80] if "error" not in r else "—", cls="text-sm text-base-content/60"),
                    ) for r in results
                ]),
            ),
        ),
        Div(cls="mt-4")(
            A("View Store", href=f"/wuILT/{store_pk}", cls="btn btn-primary"),
        ),
    )


@rt("/wuILT/{store_pk:int}/edit")
def wuilt_edit_form(store_pk: int):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
    return Title(f"Edit {store.name}"), Main(cls="container")(
        A(icn("arrow-left", "w-4 h-4"), " Back to Store", href=f"/wuILT/{store_pk}", cls="link link-primary mb-4"),
        H1(f"Edit: {store.name}", cls="text-2xl font-bold mb-4"),
        Form(method="post", action=f"/wuILT/{store_pk}/edit/save", cls="max-w-lg")(
            Fieldset(FieldsetLegend("Store Name"),
                Input(name="name", value=store.name, required=True, cls="input w-full")),
            Fieldset(FieldsetLegend("Store ID"),
                Input(name="store_id", value=store.store_id, required=True, cls="input w-full")),
            Fieldset(FieldsetLegend("Store API Key"),
                Input(name="api_key", type="password", placeholder="Leave blank to keep current", cls="input w-full"),
                P("Used to authenticate with Wuilt GraphQL API.", cls="text-xs text-base-content/60 mt-1")),
            Fieldset(FieldsetLegend("Locale"),
                Select(
                    Option("Arabic", value="ar", selected=(store.locale == "ar")),
                    Option("English", value="en", selected=(store.locale == "en")),
                    name="locale", cls="select w-full")),
            Fieldset(FieldsetLegend("Store Domain"),
                Input(name="store_domain", value=store.store_domain, placeholder="mystore.com", cls="input w-full"),
                P("Used for GSC correlation.", cls="text-xs text-base-content/60 mt-1")),
            P(icn("info", "w-3 h-3"), " LLM model is configured globally in ", A("System Settings", href="/settings", cls="link link-primary"), ".", cls="text-xs text-base-content/50 mt-4"),
            Div(cls="mt-6 flex gap-2")(
                A("Cancel", href=f"/wuILT/{store_pk}", cls="btn btn-ghost"),
                Btn("Save Changes", cls="-primary", type="submit"),
            ),
        ),
    )


@rt("/wuILT/{store_pk:int}/edit/save")
def wuilt_edit_store(store_pk: int, name: str, store_id: str, api_key: str = "", locale: str = "ar", store_domain: str = ""):
    with get_session() as session:
        store = session.get(WuiltStore, store_pk)
        if not store:
            return Titled("Store not found", P("Store not found"))
        new_key = api_key if api_key else store.api_key
        add_or_update_wuilt_store(session, store_id=store_id, name=name, api_key=new_key, locale=locale, store_domain=store_domain, store_pk=store_pk)
    return RedirectResponse(f"/wuILT/{store_pk}", status_code=303)


@rt("/wuILT/{store_pk:int}/delete")
def wuilt_delete_store(store_pk: int):
    with get_session() as session:
        delete_wuilt_store(session, store_pk)
    return RedirectResponse("/wuILT", status_code=303)


# ── Ignored Keywords Routes ──────────────────────────────────────

@rt
def ignore_keyword(website_id: int, keyword: str, url: str = "", reason: str = "manual"):
    """Mark a single keyword as ignored for a website."""
    with get_session() as session:
        session.add(IgnoredKeyword(website_id=website_id, keyword=keyword, url=url or None, reason=reason))
        session.commit()
        # Re-fetch to get the ID for the unignore button
        kw_stmt = select(IgnoredKeyword).where(
            IgnoredKeyword.website_id == website_id, IgnoredKeyword.keyword == keyword
        )
        if url:
            kw_stmt = kw_stmt.where((IgnoredKeyword.url == url) | (IgnoredKeyword.url.is_(None)))
        else:
            kw_stmt = kw_stmt.where(IgnoredKeyword.url.is_(None))
        kw = session.exec(kw_stmt).first()
        kw_id = kw.id if kw else 0
    return Button(icn("eye-off", "w-4 h-4"), cls="btn btn-xs btn-ghost text-error",
                  title="Unignore",
                  hx_post=unignore_keyword.to(id=kw_id),
                  hx_target="this", hx_swap="outerHTML")


@rt
def unignore_keyword(id: int):
    """Remove a keyword from the ignored list. Returns ignore button for the row."""
    keyword = ""
    website_id = 0
    with get_session() as session:
        kw = session.get(IgnoredKeyword, id)
        if kw:
            website_id = kw.website_id
            keyword = kw.keyword
            session.delete(kw)
            session.commit()
    if keyword:
        return Button(icn("eye", "w-4 h-4"), cls="btn btn-xs btn-ghost text-base-content/40 hover:text-error",
                      title="Ignore this keyword",
                      hx_post=ignore_keyword.to(website_id=website_id, keyword=keyword),
                      hx_target="this", hx_swap="outerHTML")
    return ""


@rt
def _ignored_list_initial(id: int, page_url: str = ""):
    """HTMX fragment: return the initial collapsed state of the ignored keywords section."""
    return Div(cls="flex items-center gap-2")(
        Button(icn("list", "w-4 h-4"), " Show ignored keywords",
               id="show-ignored-btn",
               hx_get=ignored_keywords_list.to(id=id, page_url=page_url),
               hx_target="#ignored-list-area",
               hx_swap="innerHTML",
               cls="btn btn-outline btn-xs"),
         Div(id="detect-btn-area")(
             Button(icn("sparkles", "w-4 h-4"), " Detect unrelated (select a page first)",
                    cls="btn btn-outline btn-xs", disabled=True)
             if not page_url else
             Button(icn("sparkles", "w-4 h-4"), " Detect unrelated",
                    cls="btn btn-outline btn-xs",
                    hx_get=detect_ignored.to(website_id=id, page_url=page_url),
                    hx_target="#ignore-modal-content",
                    hx_swap="innerHTML",
                    hx_indicator="#detect-spinner"),
        ),
    )


@rt
def ignored_keywords_list(id: int, page_url: str = ""):
    """HTMX fragment: show ignored keywords for a website, optionally filtered by page."""
    with get_session() as session:
        stmt = select(IgnoredKeyword).where(IgnoredKeyword.website_id == id)
        if page_url:
            stmt = stmt.where((IgnoredKeyword.url == page_url) | (IgnoredKeyword.url.is_(None)))
        stmt = stmt.order_by(IgnoredKeyword.created_at.desc())
        ignored = session.exec(stmt).all()
    if not ignored:
        return P("No ignored keywords yet.", cls="text-sm text-base-content/60")
    return Div(
        Div(cls="flex items-center gap-2 mb-2")(
            Button(icn("eye-off", "w-4 h-4"), " Hide ignored keywords",
                   hx_get=_ignored_list_initial.to(id=id, page_url=page_url),
                   hx_target="#ignored-list-area",
                   hx_swap="innerHTML",
                   cls="btn btn-outline btn-xs"),
        ),
        Div(cls="overflow-x-auto")(
            Table(cls="table table-zebra")(
                Thead(Tr(Th("Keyword"), Th("URL"), Th("Reason"), Th("Added"), Th(""))),
                Tbody(*[
                    Tr(
                        Td(I(kw.keyword, cls="font-medium")),
                        Td(kw.url or "All pages", cls="text-sm text-base-content/60"),
                        Td(Span(kw.reason or "manual", cls="badge badge-soft badge-sm")),
                        Td(kw.created_at.strftime("%Y-%m-%d"), cls="text-sm text-base-content/50"),
                        Td(Button(icn("trash-2", "w-4 h-4"), cls="btn btn-xs btn-ghost text-error",
                                  hx_post=unignore_keyword.to(id=kw.id), hx_target="#ignored-list-area", hx_swap="innerHTML")),
                    ) for kw in ignored
                ]),
            ),
        ),
    )


@rt
def detect_ignored(website_id: int, article_id: int = 0, page_url: str = ""):
    """DSPy: detect unrelated GSC queries for a page/article. Returns confirmation modal content."""
    with get_session() as session:
        website = session.get(Website, website_id)
        if not website:
            return P("Website not found")
        domain = website.url.replace("https://", "").replace("http://", "").rstrip("/")
        site_url = f"sc-domain:{domain}"
        start, end = get_date_range("last_days", days=90)

        page_title = page_url
        focus_kw = ""
        secondary_kws = ""
        target_goal = ""

        article = session.get(Article, article_id) if article_id else session.exec(
            select(Article).where(Article.url == page_url).limit(1)
        ).first()
        content = ""
        if article:
            page_title = article.focus_keyword or page_url
            focus_kw = article.focus_keyword or ""
            secondary_kws = ", ".join(article.secondary_keywords or [])
            target_goal = article.target_goal or ""
            content = get_article_content(article)

        url = article.url if article else page_url
        if not url:
            return P("No page URL available.", cls="text-sm text-warning")

        dp = urlparse(url).path or url
        try:
            analytics = get_page_analytics(session, site_url, dp, start, end)
            queries = analytics.get("top_queries", [])
        except Exception:
            queries = []
        if not queries:
            return P("No GSC queries found for this page.", cls="text-sm text-base-content/60")

        try:
            ignored = detect_unrelated_queries(
                page_title=page_title,
                page_url=url,
                queries=queries,
                focus_keyword=focus_kw,
                secondary_keywords=secondary_kws,
                target_goal=target_goal,
                content=content,
            )
        except Exception as e:
            return Div(cls="alert alert-error")(Span(f"DSPy detection failed: {e}"))

    if not ignored:
        return Div(cls="text-center py-6")(
            icn("check-circle", "w-10 h-10 text-success mx-auto mb-2"),
            P("No unrelated queries detected.", cls="text-sm text-base-content/60"),
        )

    n = len(ignored)
    return Div(
        Div(cls="flex items-center justify-between mb-3")(
            Div(cls="flex items-center gap-2")(
                icn("sparkles", "w-5 h-5 text-warning"),
                H3(f"Unrelated Queries Detected", cls="text-lg font-semibold"),
            ),
            Span(f"{n} found", cls="badge badge-warning badge-sm"),
        ),
        P("Click Ignore to add a keyword to your ignore list.",
          cls="text-sm text-base-content/60 mb-3"),
        Div(cls="space-y-1 mb-4 max-h-80 overflow-y-auto")(
            *[Div(cls="flex items-center justify-between gap-3 p-2.5 rounded-lg border border-base-200 hover:border-primary/30 transition-colors")(
                Span(kw, cls="text-sm font-medium"),
                Button(icn("eye", "w-3 h-3"), " Ignore",
                       cls="btn btn-outline btn-xs shrink-0",
                       hx_post=ignore_keyword.to(website_id=website_id, keyword=kw, url=url),
                       hx_target="closest div", hx_swap="delete"),
            ) for kw in ignored]
        ),
        Div(cls="flex gap-2 justify-end")(
            Form(method="dialog")(Button("Cancel", cls="btn btn-ghost btn-sm")),
        ),
    )
serve(port=5003)
