"""2026 search intelligence queries on local SQLite history (honest math, AIO CTR drops, wins, cannibalization)."""

from __future__ import annotations

from datetime import date, timedelta

from ..db import Database
from ..models import (
    AioDrop,
    CannibalizedPage,
    CannibalizedQuery,
    EngineComparison,
    EngineQueryRow,
    PageMetric,
    PropertyTotal,
    QueryMetric,
    RisingQuery,
    TrackedKeywordStatus,
    YoYComparison,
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
    exclude_ignored: bool = True,
    limit: int = 20,
) -> list[QueryMetric]:
    """Striking-distance queries (high impressions, positions 5–25) with their primary ranking page."""
    ignored = db.get_ignored_keyword_set(site_url) if exclude_ignored else set()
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
    fetch_limit = limit + len(ignored) + 10
    params.extend([min_impressions, min_position, max_position, fetch_limit])

    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        results: list[QueryMetric] = []
        for r in rows:
            if ignored and str(r["query"]).strip().lower() in ignored:
                continue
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
            if len(results) >= limit:
                break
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


def compare_google_vs_bing(
    db: Database,
    gsc_site_url: str,
    bing_site_url: str,
    *,
    days: int = 90,
    limit: int = 15,
) -> EngineComparison:
    """Compare Google Search Console vs Bing Webmaster (ChatGPT Search) queries side by side."""
    g_start, g_end = resolve_analysis_window(db, gsc_site_url, days=days)
    g_totals = get_stored_totals(db, gsc_site_url, g_start, g_end)
    g_queries = get_top_queries(db, gsc_site_url, g_start, g_end, sort_by="impressions", limit=500)

    b_min, b_max = db.get_bing_date_bounds(bing_site_url)
    if b_max:
        b_anchor = date.fromisoformat(b_max)
        b_start = max(
            date.fromisoformat(b_min) if b_min else b_anchor,
            b_anchor - timedelta(days=days - 1),
        ).isoformat()
        b_end = b_max
    else:
        b_start, b_end = g_start, g_end

    b_overview = db.get_bing_overview(bing_site_url, start_date=b_start, end_date=b_end, limit=500)

    merged: dict[str, EngineQueryRow] = {}
    for q in g_queries:
        key = q.query.strip().lower()
        merged[key] = EngineQueryRow(
            query=q.query,
            google_impressions=q.impressions,
            google_clicks=q.clicks,
            google_position=q.position,
        )

    for q in b_overview.top_queries:
        key = q.query.strip().lower()
        row = merged.get(key)
        if row is None:
            merged[key] = EngineQueryRow(
                query=q.query,
                bing_impressions=q.impressions,
                bing_clicks=q.clicks,
                bing_position=q.position,
            )
        else:
            row.bing_impressions = q.impressions
            row.bing_clicks = q.clicks
            row.bing_position = q.position

    all_rows = list(merged.values())

    bing_strong = [
        r
        for r in all_rows
        if r.bing_impressions > 0 and (r.google_impressions == 0 or (r.google_position or 99) > 25)
    ]
    bing_strong.sort(key=lambda r: (r.bing_impressions, r.bing_clicks), reverse=True)

    google_strong = [
        r
        for r in all_rows
        if r.google_impressions > 0 and (r.bing_impressions == 0 or (r.bing_position or 99) > 25)
    ]
    google_strong.sort(key=lambda r: (r.google_impressions, r.google_clicks), reverse=True)

    shared = [r for r in all_rows if r.google_impressions > 0 and r.bing_impressions > 0]
    shared.sort(key=lambda r: r.google_impressions + r.bing_impressions, reverse=True)

    return EngineComparison(
        gsc_site_url=gsc_site_url,
        bing_site_url=bing_site_url,
        google_window=[g_start, g_end],
        bing_window=[b_start, b_end],
        google_clicks=g_totals.clicks,
        google_impressions=g_totals.impressions,
        bing_clicks=b_overview.total_clicks,
        bing_impressions=b_overview.total_impressions,
        bing_strong_google_weak=bing_strong[:limit],
        google_strong_bing_weak=google_strong[:limit],
        shared_queries=shared[:limit],
    )


GROUP_BY_EXPRESSIONS: dict[str, str] = {
    "query": '"query"',
    "page": "page",
    "country": "country",
    "device": "device",
    "date": "date",
    "week": "strftime('%Y-W%W', date)",
    "month": "substr(date, 1, 7)",
}

SORT_BY_EXPRESSIONS: dict[str, str] = {
    "impressions": "impressions",
    "clicks": "clicks",
    "ctr": "ctr",
    "position": "position",
    "key": "grp_key",
}


def query_search(
    db: Database,
    site_url: str,
    *,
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
) -> dict[str, object]:
    """Flexible, token-efficient composable GSC query returning compact columns + rows."""
    if group_by not in GROUP_BY_EXPRESSIONS:
        allowed = ", ".join(GROUP_BY_EXPRESSIONS)
        raise ValueError(f"Invalid group_by {group_by!r}. Choose from: {allowed}")
    if sort_by not in SORT_BY_EXPRESSIONS:
        allowed = ", ".join(SORT_BY_EXPRESSIONS)
        raise ValueError(f"Invalid sort_by {sort_by!r}. Choose from: {allowed}")

    s_date, e_date = resolve_analysis_window(
        db, site_url, days=days, start_date=start_date, end_date=end_date
    )
    grp_expr = GROUP_BY_EXPRESSIONS[group_by]
    clauses = ["site_url = ?", "date BETWEEN ? AND ?", f"{grp_expr} IS NOT NULL"]
    params: list[object] = [site_url, s_date, e_date]

    if query_contains:
        clauses.append('LOWER("query") LIKE ?')
        params.append(f"%{query_contains.lower()}%")
    if page_contains:
        clauses.append("LOWER(page) LIKE ?")
        params.append(f"%{page_contains.lower()}%")
    if country:
        clauses.append("LOWER(country) = ?")
        params.append(country.lower())
    if device:
        clauses.append("LOWER(device) = ?")
        params.append(device.lower())

    having: list[str] = []
    if min_impressions > 0:
        having.append("SUM(impressions) >= ?")
        params.append(min_impressions)
    if min_clicks > 0:
        having.append("SUM(clicks) >= ?")
        params.append(min_clicks)
    if min_pos is not None:
        having.append("(SUM(position * impressions) / NULLIF(SUM(impressions), 0)) >= ?")
        params.append(min_pos)
    if max_pos is not None:
        having.append("(SUM(position * impressions) / NULLIF(SUM(impressions), 0)) <= ?")
        params.append(max_pos)

    having_sql = f"HAVING {' AND '.join(having)}" if having else ""
    order_col = SORT_BY_EXPRESSIONS[sort_by]
    direction = "DESC" if descending else "ASC"
    cap = max(1, min(int(limit), 200))
    params.append(cap)

    sql = (
        f"SELECT {grp_expr} AS grp_key, "
        "SUM(clicks) AS clicks, "
        "SUM(impressions) AS impressions, "
        "ROUND((1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0), 4) AS ctr, "
        "ROUND(SUM(position * impressions) / NULLIF(SUM(impressions), 0), 2) AS position "
        f"FROM gscanalytics WHERE {' AND '.join(clauses)} "
        "GROUP BY grp_key "
        f"{having_sql} "
        f"ORDER BY {order_col} {direction} LIMIT ?"
    )

    with db.connect() as conn:
        fetched = conn.execute(sql, params).fetchall()

    rows = [
        [r["grp_key"], int(r["impressions"]), int(r["clicks"]), float(r["ctr"] or 0.0), float(r["position"] or 0.0)]
        for r in fetched
    ]
    return {
        "site_url": site_url,
        "window": [s_date, e_date],
        "group_by": group_by,
        "columns": [group_by, "impr", "clicks", "ctr", "pos"],
        "rows": rows,
        "row_count": len(rows),
    }


def get_tracked_keyword_ranks(
    db: Database, site: str, *, days: int = 28
) -> tuple[str, list[str], list[TrackedKeywordStatus]]:
    """Compute current vs previous period rank & traffic for every tracked keyword on a site."""
    website = db.resolve_website(site)
    if not website:
        raise ValueError(f"Website {site!r} not found in database.")
    prop = db.resolve_site_url(str(website.id))
    s_date, e_date = resolve_analysis_window(db, prop, days=days)
    p_start, p_end = previous_window(s_date, e_date)
    tracked = db.list_tracked_keywords(website.id)

    results: list[TrackedKeywordStatus] = []
    with db.connect() as conn:
        for item in tracked:
            kw = str(item["keyword"])
            curr = conn.execute(
                'SELECT COALESCE(SUM(clicks), 0) AS cl, COALESCE(SUM(impressions), 0) AS im, '
                "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS pos "
                'FROM gscanalytics WHERE site_url = ? AND date BETWEEN ? AND ? AND LOWER("query") = LOWER(?)',
                (prop, s_date, e_date, kw),
            ).fetchone()
            prev = conn.execute(
                'SELECT COALESCE(SUM(clicks), 0) AS cl, COALESCE(SUM(impressions), 0) AS im, '
                "SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS pos "
                'FROM gscanalytics WHERE site_url = ? AND date BETWEEN ? AND ? AND LOWER("query") = LOWER(?)',
                (prop, p_start, p_end, kw),
            ).fetchone()
            p_row = conn.execute(
                'SELECT page FROM gscanalytics WHERE site_url = ? AND date BETWEEN ? AND ? '
                'AND LOWER("query") = LOWER(?) AND page IS NOT NULL '
                "GROUP BY page ORDER BY SUM(impressions) DESC LIMIT 1",
                (prop, s_date, e_date, kw),
            ).fetchone()

            c_pos = round(float(curr["pos"]), 2) if curr["pos"] is not None else None
            p_pos = round(float(prev["pos"]), 2) if prev["pos"] is not None else None
            # Negative delta means improved rank (e.g. 12 -> 7 = -5.0)
            delta = round(c_pos - p_pos, 2) if (c_pos is not None and p_pos is not None) else None

            results.append(
                TrackedKeywordStatus(
                    id=int(item["id"]),
                    keyword=kw,
                    curr_impressions=int(curr["im"] or 0),
                    curr_clicks=int(curr["cl"] or 0),
                    curr_position=c_pos,
                    prev_impressions=int(prev["im"] or 0),
                    prev_clicks=int(prev["cl"] or 0),
                    prev_position=p_pos,
                    position_change=delta,
                    top_page=p_row["page"] if p_row else None,
                )
            )
    return prop, [s_date, e_date], results


def get_rising_queries(
    db: Database,
    site_url: str,
    *,
    days: int = 28,
    min_impressions: int = 30,
    min_gain: int = 20,
    limit: int = 20,
) -> tuple[list[str], list[RisingQuery]]:
    """Surface breakout new and fast-rising queries compared to the preceding equal window."""
    s_date, e_date = resolve_analysis_window(db, site_url, days=days)
    p_start, p_end = previous_window(s_date, e_date)
    ignored = db.get_ignored_keyword_set(site_url)

    sql = """
    WITH curr AS (
        SELECT "query",
               SUM(clicks) AS clicks,
               SUM(impressions) AS impressions,
               SUM(position * impressions) / NULLIF(SUM(impressions), 0) AS position
        FROM gscanalytics
        WHERE site_url = ? AND date BETWEEN ? AND ? AND "query" IS NOT NULL
        GROUP BY "query"
        HAVING SUM(impressions) >= ?
    ),
    prev AS (
        SELECT "query", SUM(impressions) AS impressions
        FROM gscanalytics
        WHERE site_url = ? AND date BETWEEN ? AND ? AND "query" IS NOT NULL
        GROUP BY "query"
    )
    SELECT curr."query",
           COALESCE(prev.impressions, 0) AS prev_imp,
           curr.impressions AS curr_imp,
           (curr.impressions - COALESCE(prev.impressions, 0)) AS gain,
           curr.clicks AS curr_clicks,
           curr.position AS curr_pos
    FROM curr
    LEFT JOIN prev ON curr."query" = prev."query"
    WHERE (curr.impressions - COALESCE(prev.impressions, 0)) >= ?
    ORDER BY gain DESC
    LIMIT ?
    """
    with db.connect() as conn:
        rows = conn.execute(
            sql,
            (site_url, s_date, e_date, min_impressions, site_url, p_start, p_end, min_gain, limit + len(ignored) + 10),
        ).fetchall()

    rising: list[RisingQuery] = []
    for r in rows:
        if ignored and str(r["query"]).strip().lower() in ignored:
            continue
        prev_imp = int(r["prev_imp"])
        curr_imp = int(r["curr_imp"])
        gain = int(r["gain"])
        growth_pct = round(((curr_imp - prev_imp) / prev_imp) * 100.0, 1) if prev_imp > 0 else None
        rising.append(
            RisingQuery(
                query=r["query"],
                prev_impressions=prev_imp,
                curr_impressions=curr_imp,
                impression_gain=gain,
                growth_pct=growth_pct,
                curr_clicks=int(r["curr_clicks"]),
                curr_position=round(float(r["curr_pos"] or 0.0), 2),
                is_new=(prev_imp == 0),
            )
        )
        if len(rising) >= limit:
            break
    return [s_date, e_date], rising


def get_yoy_comparison(
    db: Database, site_url: str, *, days: int = 28
) -> YoYComparison:
    """Compare current window against the exact same dates 1 year earlier (using local history)."""
    s_date, e_date = resolve_analysis_window(db, site_url, days=days)
    s_d = date.fromisoformat(s_date)
    e_d = date.fromisoformat(e_date)
    ly_start = (s_d - timedelta(days=365)).isoformat()
    ly_end = (e_d - timedelta(days=365)).isoformat()

    curr = get_stored_totals(db, site_url, s_date, e_date)
    ly = get_stored_totals(db, site_url, ly_start, ly_end)
    has_ly = ly.impressions > 0 or ly.clicks > 0

    imp_pct = round(((curr.impressions - ly.impressions) / ly.impressions) * 100.0, 1) if ly.impressions > 0 else None
    cl_pct = round(((curr.clicks - ly.clicks) / ly.clicks) * 100.0, 1) if ly.clicks > 0 else None

    return YoYComparison(
        site_url=site_url,
        current_window=[s_date, e_date],
        last_year_window=[ly_start, ly_end],
        has_last_year_data=has_ly,
        current=curr,
        last_year=ly,
        impression_change_pct=imp_pct,
        click_change_pct=cl_pct,
    )
