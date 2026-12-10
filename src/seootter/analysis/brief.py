"""Single-call Page Optimization Brief combining HTML audit, Google+Bing metrics, gaps, and priorities."""

from __future__ import annotations

from ..adapters import get_source
from ..db import Database
from ..models import PageBrief
from ..providers.gsc import previous_window
from .audit import audit_page
from .gaps import find_content_gaps
from .search import get_aio_drops, get_top_queries, resolve_analysis_window


def _page_totals(db: Database, site_url: str, page_url: str, start: str, end: str) -> tuple[int, int, float, float]:
    """Return exact (clicks, impressions, ctr, weighted_position) for a page (ignoring #fragments)."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(clicks), 0) AS cl, COALESCE(SUM(impressions), 0) AS im, "
            "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS pos "
            "FROM gscanalytics "
            "WHERE site_url = ? AND date BETWEEN ? AND ? "
            "AND (page = ? OR page LIKE ?)",
            (site_url, start, end, page_url, f"{page_url}#%"),
        ).fetchone()
    cl = int(row["cl"] or 0)
    im = int(row["im"] or 0)
    ctr = round((cl / im) if im else 0.0, 4)
    pos = round(float(row["pos"] or 0.0), 2)
    return cl, im, ctr, pos


def _bing_page_totals(db: Database, bing_site_url: str, page_url: str) -> tuple[int, int]:
    norm = page_url.rstrip("/")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(clicks), 0) AS cl, COALESCE(SUM(impressions), 0) AS im "
            "FROM bing_page_stats "
            "WHERE site_url = ? AND (page = ? OR page = ?)",
            (bing_site_url, norm, f"{norm}/"),
        ).fetchone()
    return int(row["cl"] or 0), int(row["im"] or 0)


def build_page_brief(
    db: Database,
    site: str,
    page_url: str,
    *,
    days: int = 28,
    adapter: str = "web",
    query_limit: int = 10,
    gap_limit: int = 10,
) -> PageBrief:
    """Build a single token-efficient optimization brief for any URL on a tracked site."""
    gsc_prop = db.resolve_site_url(site)
    bing_url = db.resolve_bing_site_url(site)
    s_date, e_date = resolve_analysis_window(db, gsc_prop, days=days)
    p_start, p_end = previous_window(s_date, e_date)

    doc = get_source(adapter).fetch_page(page_url)
    audit = audit_page(doc)

    g_cl, g_im, g_ctr, g_pos = _page_totals(db, gsc_prop, page_url, s_date, e_date)
    prev_cl, prev_im, _, _ = _page_totals(db, gsc_prop, page_url, p_start, p_end)
    b_cl, b_im = _bing_page_totals(db, bing_url, page_url)

    all_queries = get_top_queries(
        db, gsc_prop, s_date, e_date, page_url=page_url, sort_by="impressions", limit=150
    )
    gaps = find_content_gaps(doc, all_queries, min_impressions=15, limit=gap_limit)

    # Check if this specific page or its top queries are suffering AIO CTR drops
    page_drops = [
        d
        for d in get_aio_drops(
            db, gsc_prop, s_date, e_date, by="page", min_impressions=50, min_ctr_drop_pct=20.0, limit=50
        )
        if d.target.split("#", 1)[0].rstrip("/") == page_url.rstrip("/")
    ]

    priorities: list[str] = []
    for issue in audit.issues:
        if issue.severity == "error":
            priorities.append(f"[FIX ERROR] {issue.code}: {issue.message}")
    if page_drops:
        d = page_drops[0]
        priorities.append(
            f"[CTR SQUEEZE] Impressions {d.prev_impressions}→{d.curr_impressions} while CTR dropped -{d.ctr_drop_pct:.0f}% — tighten title/value hook for human clicks."
        )
    if g_im >= 100 and 5.0 <= g_pos <= 20.0 and g_ctr < 0.02:
        priorities.append(
            f"[STRIKING DISTANCE] Page averages pos {g_pos:.1f} with {g_im:,} impressions and {g_ctr * 100:.2f}% CTR — high ROI for title/intro & internal link boost."
        )
    question_gaps = [g for g in gaps if g.is_question]
    if question_gaps:
        sample_qs = ", ".join(f"'{g.query}'" for g in question_gaps[:3])
        priorities.append(f"[ANSWER QUESTIONS] Add concise answers for real user queries: {sample_qs}.")
    elif gaps:
        sample_terms = ", ".join(f"'{g.query}'" for g in gaps[:3])
        priorities.append(f"[CONTENT GAPS] Address missing search subtopics naturally: {sample_terms}.")
    for issue in audit.issues:
        if issue.severity == "warning":
            priorities.append(f"[POLISH] {issue.code}: {issue.message}")

    return PageBrief(
        site_url=gsc_prop,
        page_url=page_url,
        window=[s_date, e_date],
        audit=audit,
        google_clicks=g_cl,
        google_impressions=g_im,
        google_ctr=g_ctr,
        google_position=g_pos,
        prev_google_clicks=prev_cl,
        prev_google_impressions=prev_im,
        bing_clicks=b_cl,
        bing_impressions=b_im,
        top_queries=all_queries[:query_limit],
        content_gaps=gaps,
        aio_drops=page_drops,
        priorities=priorities[:8],
    )
