"""2026 search intelligence queries on local SQLite history (honest math, AIO CTR drops, wins, cannibalization)."""

from __future__ import annotations

from datetime import date, timedelta

from ..db import Database
from ..models import (
    AioDrop,
    CannibalizedPage,
    CannibalizedQuery,
    PageMetric,
    PropertyTotal,
    QueryMetric,
)
from ..providers.gsc import date_window, iter_dates, previous_window


def resolve_analysis_window(
    db: Database,
    site_url: str,
    *,
    days: int = 28,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[str, str]:
    """Resolve date window; if offline DB lags behind today-3d, anchor to latest stored date."""
    if start_date and end_date:
        return start_date, end_date
    _, max_d, _ = db.get_data_date_bounds(site_url)
    if max_d:
        anchor = date.fromisoformat(max_d)
        start = anchor - timedelta(days=days - 1)
        return start.isoformat(), anchor.isoformat()
    return date_window(days=days)


def get_stored_totals(
    db: Database, site_url: str, start_date: str, end_date: str
) -> PropertyTotal:
    """Return ungrouped property totals when every day in window is stored; else honest cohort sum."""
    expected_days = len(iter_dates(start_date, end_date))
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS day_count, "
            "COALESCE(SUM(clicks), 0) AS clicks, "
            "COALESCE(SUM(impressions), 0) AS impressions, "
            "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position "
            "FROM gscpropertytotal WHERE site_url = ? AND date BETWEEN ? AND ?",
            (site_url, start_date, end_date),
        ).fetchone()

        if row["day_count"] == expected_days and row["day_count"] > 0:
            clicks = int(row["clicks"])
            impressions = int(row["impressions"])
            return PropertyTotal(
                clicks=clicks,
                impressions=impressions,
                ctr=(clicks / impressions) if impressions else 0.0,
                position=round(float(row["position"] or 0.0), 2),
                source="local_ungrouped_totals",
            )

        cohort = conn.execute(
            "SELECT COALESCE(SUM(clicks), 0) AS clicks, "
            "COALESCE(SUM(impressions), 0) AS impressions, "
            "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position "
            "FROM gscanalytics WHERE site_url = ? AND date BETWEEN ? AND ?",
            (site_url, start_date, end_date),
        ).fetchone()

    clicks = int(cohort["clicks"])
    impressions = int(cohort["impressions"])
    return PropertyTotal(
        clicks=clicks,
        impressions=impressions,
        ctr=(clicks / impressions) if impressions else 0.0,
        position=round(float(cohort["position"] or 0.0), 2),
        source="local_query_detail_cohort",
    )


def get_top_queries(
    db: Database,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    page_url: str | None = None,
    country: str | None = None,
    sort_by: str = "clicks",
    limit: int = 20,
) -> list[QueryMetric]:
    """Top queries by clicks or impressions using impression-weighted position."""
    clauses = ["site_url = ?", "date BETWEEN ? AND ?", '"query" IS NOT NULL']
    params: list[object] = [site_url, start_date, end_date]
    if page_url:
        clauses.append("page = ?")
        params.append(page_url)
    if country:
        clauses.append("country = ?")
        params.append(country)

    order_col = "impressions" if sort_by == "impressions" else "clicks"
    sql = (
        'SELECT "query", SUM(clicks) AS clicks, SUM(impressions) AS impressions, '
        "(1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr, "
        "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position "
        f"FROM gscanalytics WHERE {' AND '.join(clauses)} "
        'GROUP BY "query" '
        f"ORDER BY {order_col} DESC LIMIT ?"
    )
    params.append(limit)

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [
        QueryMetric(
            query=r["query"],
            clicks=int(r["clicks"]),
            impressions=int(r["impressions"]),
            ctr=round(float(r["ctr"] or 0.0), 4),
            position=round(float(r["position"] or 0.0), 2),
            page=page_url,
        )
        for r in rows
    ]


def get_top_pages(
    db: Database,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    country: str | None = None,
    sort_by: str = "clicks",
    limit: int = 20,
) -> list[PageMetric]:
    """Top pages by clicks or impressions using impression-weighted position."""
    clauses = ["site_url = ?", "date BETWEEN ? AND ?", "page IS NOT NULL"]
    params: list[object] = [site_url, start_date, end_date]
    if country:
        clauses.append("country = ?")
        params.append(country)

    order_col = "impressions" if sort_by == "impressions" else "clicks"
    sql = (
        "SELECT page, SUM(clicks) AS clicks, SUM(impressions) AS impressions, "
        "(1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr, "
        "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position "
        f"FROM gscanalytics WHERE {' AND '.join(clauses)} "
        "GROUP BY page "
        f"ORDER BY {order_col} DESC LIMIT ?"
    )
    params.append(limit)

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [
        PageMetric(
            page=r["page"],
            clicks=int(r["clicks"]),
            impressions=int(r["impressions"]),
            ctr=round(float(r["ctr"] or 0.0), 4),
            position=round(float(r["position"] or 0.0), 2),
        )
        for r in rows
    ]


def get_quick_wins(
    db: Database,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    min_impressions: int = 100,
    min_position: float = 5.0,
    max_position: float = 25.0,
    country: str | None = None,
    page_url: str | None = None,
    limit: int = 20,
) -> list[QueryMetric]:
    """Striking-distance queries (high impressions, positions 5–25) with their primary ranking page."""
    clauses = ["site_url = ?", "date BETWEEN ? AND ?", '"query" IS NOT NULL']
    params: list[object] = [site_url, start_date, end_date]
    if country:
        clauses.append("country = ?")
        params.append(country)
    if page_url:
        clauses.append("page = ?")
        params.append(page_url)

    sql = (
        'SELECT "query", SUM(clicks) AS clicks, SUM(impressions) AS impressions, '
        "(1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr, "
        "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position "
        f"FROM gscanalytics WHERE {' AND '.join(clauses)} "
        'GROUP BY "query" '
        "HAVING SUM(impressions) >= ? "
        "AND (SUM(position * impressions) / NULLIF(SUM(impressions), 0)) BETWEEN ? AND ? "
        "ORDER BY impressions DESC LIMIT ?"
    )
    params.extend([min_impressions, min_position, max_position, limit])

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        results: list[QueryMetric] = []
        for r in rows:
            top_page = page_url
            if not top_page:
                p_row = conn.execute(
                    'SELECT page FROM gscanalytics WHERE site_url = ? AND date BETWEEN ? AND ? '
                    'AND "query" = ? AND page IS NOT NULL '
                    "GROUP BY page ORDER BY SUM(impressions) DESC LIMIT 1",
                    (site_url, start_date, end_date, r["query"]),
                ).fetchone()
                top_page = p_row["page"] if p_row else None
            results.append(
                QueryMetric(
                    query=r["query"],
                    clicks=int(r["clicks"]),
                    impressions=int(r["impressions"]),
                    ctr=round(float(r["ctr"] or 0.0), 4),
                    position=round(float(r["position"] or 0.0), 2),
                    page=top_page,
                )
            )
    return results


def get_aio_drops(
    db: Database,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    by: str = "query",
    min_impressions: int = 200,
    min_ctr_drop_pct: float = 20.0,
    max_position_slip: float = 2.0,
    min_impression_change_pct: float = -10.0,
    limit: int = 20,
) -> list[AioDrop]:
    """Detect 2026 AI Overview / zero-click SERP squeeze: impressions steady/up, position stable, CTR down."""
    col = "page" if by == "page" else '"query"'
    target_type = "page" if by == "page" else "query"
    prev_start, prev_end = previous_window(start_date, end_date)

    sql = f"""
    WITH curr AS (
        SELECT {col} AS target,
               SUM(clicks) AS clicks,
               SUM(impressions) AS impressions,
               (1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr,
               SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position
        FROM gscanalytics
        WHERE site_url = ? AND date BETWEEN ? AND ? AND {col} IS NOT NULL
        GROUP BY {col}
        HAVING SUM(impressions) >= ?
    ),
    prev AS (
        SELECT {col} AS target,
               SUM(clicks) AS clicks,
               SUM(impressions) AS impressions,
               (1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr,
               SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position
        FROM gscanalytics
        WHERE site_url = ? AND date BETWEEN ? AND ? AND {col} IS NOT NULL
        GROUP BY {col}
        HAVING SUM(impressions) >= ? AND SUM(clicks) > 0
    )
    SELECT curr.target,
           prev.impressions AS prev_imp, curr.impressions AS curr_imp,
           prev.clicks AS prev_clicks, curr.clicks AS curr_clicks,
           prev.ctr AS prev_ctr, curr.ctr AS curr_ctr,
           prev.position AS prev_pos, curr.position AS curr_pos
    FROM curr
    JOIN prev ON curr.target = prev.target
    """

    with db.connect() as conn:
        rows = conn.execute(
            sql,
            (
                site_url,
                start_date,
                end_date,
                min_impressions,
                site_url,
                prev_start,
                prev_end,
                min_impressions,
            ),
        ).fetchall()

    drops: list[AioDrop] = []
    for r in rows:
        prev_imp = int(r["prev_imp"])
        curr_imp = int(r["curr_imp"])
        prev_ctr = float(r["prev_ctr"] or 0.0)
        curr_ctr = float(r["curr_ctr"] or 0.0)
        prev_pos = float(r["prev_pos"] or 0.0)
        curr_pos = float(r["curr_pos"] or 0.0)
        prev_clicks = int(r["prev_clicks"])
        curr_clicks = int(r["curr_clicks"])

        if prev_imp <= 0 or prev_ctr <= 0:
            continue

        imp_change_pct = ((curr_imp - prev_imp) / prev_imp) * 100.0
        ctr_drop_pct = ((prev_ctr - curr_ctr) / prev_ctr) * 100.0
        pos_delta = curr_pos - prev_pos  # positive means rank slipped lower
        click_change_pct = ((curr_clicks - prev_clicks) / prev_clicks) * 100.0 if prev_clicks else 0.0

        if (
            imp_change_pct >= min_impression_change_pct
            and pos_delta <= max_position_slip
            and ctr_drop_pct >= min_ctr_drop_pct
        ):
            drops.append(
                AioDrop(
                    target=r["target"],
                    target_type=target_type,
                    prev_impressions=prev_imp,
                    curr_impressions=curr_imp,
                    impression_change_pct=round(imp_change_pct, 1),
                    prev_clicks=prev_clicks,
                    curr_clicks=curr_clicks,
                    click_change_pct=round(click_change_pct, 1),
                    prev_ctr=round(prev_ctr, 4),
                    curr_ctr=round(curr_ctr, 4),
                    ctr_drop_pct=round(ctr_drop_pct, 1),
                    prev_position=round(prev_pos, 2),
                    curr_position=round(curr_pos, 2),
                    position_delta=round(pos_delta, 2),
                )
            )

    # Sort by estimated lost clicks impact (impressions * CTR drop)
    drops.sort(key=lambda d: d.curr_impressions * (d.prev_ctr - d.curr_ctr), reverse=True)
    return drops[:limit]


def get_cannibalization(
    db: Database,
    site_url: str,
    start_date: str,
    end_date: str,
    *,
    min_impressions: int = 100,
    min_page_impressions: int = 20,
    limit: int = 20,
) -> list[CannibalizedQuery]:
    """Find queries where 2+ distinct pages compete for impressions."""
    sql = """
    SELECT "query", page,
           SUM(clicks) AS clicks,
           SUM(impressions) AS impressions,
           (1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr,
           SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position
    FROM gscanalytics
    WHERE site_url = ? AND date BETWEEN ? AND ? AND "query" IS NOT NULL AND page IS NOT NULL
    GROUP BY "query", page
    HAVING SUM(impressions) >= ?
    """
    with db.connect() as conn:
        rows = conn.execute(sql, (site_url, start_date, end_date, min_page_impressions)).fetchall()

    grouped: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        # Strip #anchor fragments so Google jump-links to the same page don't look like cannibalization
        base_page = str(r["page"]).split("#", 1)[0]
        bucket = grouped.setdefault(r["query"], {}).setdefault(
            base_page, {"clicks": 0, "impressions": 0, "pos_weighted": 0.0}
        )
        imp = int(r["impressions"])
        bucket["clicks"] += int(r["clicks"])
        bucket["impressions"] += imp
        bucket["pos_weighted"] += float(r["position"] or 0.0) * imp

    results: list[CannibalizedQuery] = []
    for query, page_map in grouped.items():
        pages = [
            CannibalizedPage(
                page=page,
                clicks=int(agg["clicks"]),
                impressions=int(agg["impressions"]),
                ctr=round((agg["clicks"] / agg["impressions"]) if agg["impressions"] else 0.0, 4),
                position=round(
                    (agg["pos_weighted"] / agg["impressions"]) if agg["impressions"] else 0.0, 2
                ),
            )
            for page, agg in page_map.items()
            if agg["impressions"] >= min_page_impressions
        ]
        if len(pages) < 2:
            continue
        pages.sort(key=lambda p: p.impressions, reverse=True)
        total_imp = sum(p.impressions for p in pages)
        if total_imp < min_impressions:
            continue
        results.append(
            CannibalizedQuery(
                query=query,
                total_impressions=total_imp,
                total_clicks=sum(p.clicks for p in pages),
                page_count=len(pages),
                pages=pages,
            )
        )

    results.sort(key=lambda c: c.total_impressions, reverse=True)
    return results[:limit]
