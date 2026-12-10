"""Stdlib sqlite3 repository compatible with existing seootter v1/v2 seo.db schemas."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .models import (
    BingOverview,
    BingPageStat,
    BingQueryStat,
    IndexReport,
    IndexStatusRecord,
    PageMetric,
    PageSpeedMetrics,
    QueryMetric,
    Website,
)

CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS website (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url VARCHAR NOT NULL UNIQUE,
    name VARCHAR NOT NULL,
    "desc" VARCHAR,
    lang VARCHAR NOT NULL DEFAULT 'en',
    created_at DATETIME NOT NULL,
    site_type TEXT DEFAULT 'web',
    content_dir TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gscanalytics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_url VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    "query" VARCHAR,
    page VARCHAR,
    country VARCHAR,
    device VARCHAR,
    clicks INTEGER NOT NULL,
    impressions INTEGER NOT NULL,
    ctr FLOAT NOT NULL,
    position FLOAT NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE (site_url, date, "query", page, country, device)
);

CREATE TABLE IF NOT EXISTS gscpropertytotal (
    site_url VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    clicks INTEGER NOT NULL,
    impressions INTEGER NOT NULL,
    ctr FLOAT NOT NULL,
    position FLOAT NOT NULL,
    PRIMARY KEY (site_url, date)
);

CREATE TABLE IF NOT EXISTS gscsyncday (
    site_url VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    detail_rows INTEGER NOT NULL,
    completed_at DATETIME NOT NULL,
    PRIMARY KEY (site_url, date)
);

CREATE TABLE IF NOT EXISTS trackedkeyword (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    website_id INTEGER NOT NULL,
    keyword VARCHAR NOT NULL,
    added_at DATETIME NOT NULL,
    FOREIGN KEY (website_id) REFERENCES website (id)
);

CREATE TABLE IF NOT EXISTS ignoredkeyword (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    website_id INTEGER NOT NULL,
    url VARCHAR,
    keyword VARCHAR NOT NULL,
    reason VARCHAR,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (website_id) REFERENCES website (id)
);

CREATE TABLE IF NOT EXISTS indexstatus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_url VARCHAR NOT NULL,
    page_url VARCHAR NOT NULL,
    verdict VARCHAR NOT NULL,
    coverage_state VARCHAR,
    last_crawl_time VARCHAR,
    indexing_state VARCHAR,
    robots_txt_state VARCHAR,
    checked_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gsc_site_date ON gscanalytics (site_url, date);
CREATE INDEX IF NOT EXISTS idx_gsc_site_page_date ON gscanalytics (site_url, page, date);

CREATE TABLE IF NOT EXISTS bing_query_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_url VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    "query" VARCHAR NOT NULL,
    clicks INTEGER NOT NULL,
    impressions INTEGER NOT NULL,
    avg_click_position FLOAT,
    avg_impression_position FLOAT,
    synced_at DATETIME NOT NULL,
    UNIQUE (site_url, date, "query")
);

CREATE TABLE IF NOT EXISTS bing_page_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_url VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    page VARCHAR NOT NULL,
    clicks INTEGER NOT NULL,
    impressions INTEGER NOT NULL,
    avg_click_position FLOAT,
    avg_impression_position FLOAT,
    synced_at DATETIME NOT NULL,
    UNIQUE (site_url, date, page)
);

CREATE INDEX IF NOT EXISTS idx_bing_query_site_date ON bing_query_stats (site_url, date);
CREATE INDEX IF NOT EXISTS idx_bing_page_site_date ON bing_page_stats (site_url, date);

CREATE TABLE IF NOT EXISTS pagespeedresult (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    website_id INTEGER NOT NULL,
    url VARCHAR NOT NULL,
    strategy VARCHAR NOT NULL,
    performance_score INTEGER,
    accessibility_score INTEGER,
    best_practices_score INTEGER,
    seo_score INTEGER,
    fcp_ms INTEGER,
    lcp_ms INTEGER,
    tbt_ms INTEGER,
    cumulative_layout_shift FLOAT,
    si_ms INTEGER,
    raw_data JSON,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (website_id) REFERENCES website (id)
);
"""


class Database:
    """Thin, zero-ORM SQLite repository preserving full compatibility with existing seo.db files."""

    def __init__(self, path: Path | str):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(CORE_SCHEMA_SQL)
            conn.commit()

    # ── Websites ─────────────────────────────────────────────────────────────

    def list_websites(self) -> list[Website]:
        with self.connect() as conn:
            rows = conn.execute(
                'SELECT id, name, url, lang, COALESCE(site_type, "web") AS site_type, "desc" '
                "FROM website ORDER BY id"
            ).fetchall()
        return [Website(**dict(r)) for r in rows]

    def add_website(
        self, url: str, name: str, lang: str = "en", site_type: str = "web", desc: str | None = None
    ) -> Website:
        now = datetime.now(UTC).isoformat(sep=" ")
        with self.connect() as conn:
            conn.execute(
                'INSERT INTO website (url, name, "desc", lang, created_at, site_type) '
                "VALUES (?, ?, ?, ?, ?, ?) "
                'ON CONFLICT(url) DO UPDATE SET name=excluded.name, "desc"=excluded."desc", '
                "lang=excluded.lang, site_type=excluded.site_type",
                (url, name, desc, lang, now, site_type),
            )
            conn.commit()
            row = conn.execute(
                'SELECT id, name, url, lang, COALESCE(site_type, "web") AS site_type, "desc" '
                "FROM website WHERE url = ?",
                (url,),
            ).fetchone()
        return Website(**dict(row))

    def resolve_site_url(self, site: str) -> str:
        """Accept a GSC property (`sc-domain:x.com`), URL, domain, site name, or numeric ID."""
        if site.startswith(("sc-domain:", "http://", "https://")):
            return self._match_stored_site_url(site)

        websites = self.list_websites()
        if site.isdigit():
            site_id = int(site)
            for w in websites:
                if w.id == site_id:
                    return self._match_stored_site_url(w.gsc_property)
            raise ValueError(f"Website ID {site_id} not found.")

        needle = site.lower().strip().rstrip("/")
        for w in websites:
            if needle in (w.name.lower(), w.domain.lower(), w.domain.lower().removeprefix("www.")):
                return self._match_stored_site_url(w.gsc_property)

        # Bare domain fallback (e.g. "example.com" -> "sc-domain:example.com")
        return self._match_stored_site_url(f"sc-domain:{needle.removeprefix('www.')}")

    def _match_stored_site_url(self, candidate: str) -> str:
        """Prefer exact stored GSC property key in gscanalytics if available."""
        host = (
            candidate.removeprefix("sc-domain:")
            .removeprefix("https://")
            .removeprefix("http://")
            .rstrip("/")
            .removeprefix("www.")
        )
        with self.connect() as conn:
            stored = [
                r[0]
                for r in conn.execute("SELECT DISTINCT site_url FROM gscanalytics").fetchall()
            ]
        for s in stored:
            if s == candidate:
                return s
        for s in stored:
            s_host = (
                s.removeprefix("sc-domain:")
                .removeprefix("https://")
                .removeprefix("http://")
                .rstrip("/")
                .removeprefix("www.")
            )
            if s_host == host:
                return s
        return candidate

    # ── Sync ledger & atomic day writes ──────────────────────────────────────

    def get_synced_days(self, site_url: str, start_date: str, end_date: str) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT date FROM gscsyncday WHERE site_url = ? AND date BETWEEN ? AND ?",
                (site_url, start_date, end_date),
            ).fetchall()
        return {r["date"] for r in rows}

    def get_data_date_bounds(self, site_url: str) -> tuple[str | None, str | None, int]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MIN(date) AS min_d, MAX(date) AS max_d, COUNT(*) AS cnt "
                "FROM gscanalytics WHERE site_url = ?",
                (site_url,),
            ).fetchone()
        return row["min_d"], row["max_d"], int(row["cnt"])

    def store_gsc_day(
        self,
        site_url: str,
        date: str,
        rows: list[dict],
        totals: dict,
    ) -> int:
        """Atomically replace a finalized day's detail rows, ungrouped property total, and sync ledger."""
        now = datetime.now(UTC).isoformat(sep=" ")
        records = []
        for row in rows:
            keys = row.get("keys", [])
            dims = dict(zip(("query", "page", "country", "device"), keys, strict=False))
            records.append(
                (
                    site_url,
                    date,
                    dims.get("query"),
                    dims.get("page"),
                    dims.get("country"),
                    dims.get("device"),
                    int(row["clicks"]),
                    int(row["impressions"]),
                    float(row["ctr"]),
                    float(row["position"]),
                    now,
                )
            )

        with self.connect() as conn:
            try:
                conn.execute(
                    "DELETE FROM gscanalytics WHERE site_url = ? AND date = ?",
                    (site_url, date),
                )
                if records:
                    conn.executemany(
                        'INSERT INTO gscanalytics '
                        '(site_url, date, "query", page, country, device, clicks, impressions, ctr, position, created_at) '
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        'ON CONFLICT(site_url, date, "query", page, country, device) DO UPDATE SET '
                        "clicks=excluded.clicks, impressions=excluded.impressions, "
                        "ctr=excluded.ctr, position=excluded.position",
                        records,
                    )
                conn.execute(
                    "INSERT INTO gscpropertytotal (site_url, date, clicks, impressions, ctr, position) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(site_url, date) DO UPDATE SET "
                    "clicks=excluded.clicks, impressions=excluded.impressions, "
                    "ctr=excluded.ctr, position=excluded.position",
                    (
                        site_url,
                        date,
                        int(totals.get("clicks", 0)),
                        int(totals.get("impressions", 0)),
                        float(totals.get("ctr", totals.get("avg_ctr", 0.0))),
                        float(totals.get("position", totals.get("avg_position", 0.0))),
                    ),
                )
                conn.execute(
                    "INSERT INTO gscsyncday (site_url, date, detail_rows, completed_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(site_url, date) DO UPDATE SET "
                    "detail_rows=excluded.detail_rows, completed_at=excluded.completed_at",
                    (site_url, date, len(records), now),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return len(records)

    # ── Bing Webmaster Tools (separate weekly tables) ────────────────────────

    def resolve_bing_site_url(self, site: str) -> str:
        """Resolve a site ID, name, domain, or URL to Bing's https://domain/ format, preferring stored host."""
        if site.startswith(("http://", "https://")):
            candidate = site.rstrip("/") + "/"
        elif site.startswith("sc-domain:"):
            candidate = f"https://{site.removeprefix('sc-domain:').rstrip('/')}/"
        else:
            websites = self.list_websites()
            candidate = ""
            if site.isdigit():
                site_id = int(site)
                for w in websites:
                    if w.id == site_id:
                        candidate = w.url.rstrip("/") + "/"
                        break
                if not candidate:
                    raise ValueError(f"Website ID {site_id} not found.")
            else:
                needle = site.lower().strip().rstrip("/")
                for w in websites:
                    if needle in (w.name.lower(), w.domain.lower(), w.domain.lower().removeprefix("www.")):
                        candidate = w.url.rstrip("/") + "/"
                        break
                if not candidate:
                    candidate = f"https://{needle}/"

        target_host = (
            candidate.removeprefix("https://").removeprefix("http://").rstrip("/").removeprefix("www.")
        )
        with self.connect() as conn:
            stored = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT site_url FROM bing_page_stats "
                    "UNION SELECT DISTINCT site_url FROM bing_query_stats"
                ).fetchall()
            ]
        for s in stored:
            if s == candidate:
                return s
        for s in stored:
            s_host = s.removeprefix("https://").removeprefix("http://").rstrip("/").removeprefix("www.")
            if s_host == target_host:
                return s
        return candidate

    def store_bing_query_stats(self, site_url: str, stats: list[BingQueryStat]) -> int:
        now = datetime.now(UTC).isoformat(sep=" ")
        records = [
            (
                site_url,
                s.date,
                s.query,
                s.clicks,
                s.impressions,
                s.avg_click_position,
                s.avg_impression_position,
                now,
            )
            for s in stats
        ]
        with self.connect() as conn:
            if records:
                conn.executemany(
                    'INSERT INTO bing_query_stats '
                    '(site_url, date, "query", clicks, impressions, avg_click_position, avg_impression_position, synced_at) '
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    'ON CONFLICT(site_url, date, "query") DO UPDATE SET '
                    "clicks=excluded.clicks, impressions=excluded.impressions, "
                    "avg_click_position=excluded.avg_click_position, "
                    "avg_impression_position=excluded.avg_impression_position, "
                    "synced_at=excluded.synced_at",
                    records,
                )
            conn.commit()
        return len(records)

    def store_bing_page_stats(self, site_url: str, stats: list[BingPageStat]) -> int:
        now = datetime.now(UTC).isoformat(sep=" ")
        records = [
            (
                site_url,
                s.date,
                s.page,
                s.clicks,
                s.impressions,
                s.avg_click_position,
                s.avg_impression_position,
                now,
            )
            for s in stats
        ]
        with self.connect() as conn:
            if records:
                conn.executemany(
                    "INSERT INTO bing_page_stats "
                    "(site_url, date, page, clicks, impressions, avg_click_position, avg_impression_position, synced_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(site_url, date, page) DO UPDATE SET "
                    "clicks=excluded.clicks, impressions=excluded.impressions, "
                    "avg_click_position=excluded.avg_click_position, "
                    "avg_impression_position=excluded.avg_impression_position, "
                    "synced_at=excluded.synced_at",
                    records,
                )
            conn.commit()
        return len(records)

    def get_bing_date_bounds(self, site_url: str) -> tuple[str | None, str | None]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MIN(d) AS min_d, MAX(d) AS max_d FROM ("
                "SELECT date AS d FROM bing_query_stats WHERE site_url = ? "
                "UNION ALL "
                "SELECT date AS d FROM bing_page_stats WHERE site_url = ?"
                ")",
                (site_url, site_url),
            ).fetchone()
        return row["min_d"], row["max_d"]

    def get_bing_overview(
        self,
        site_url: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 20,
    ) -> BingOverview:
        min_d, max_d = self.get_bing_date_bounds(site_url)
        s_date = start_date or min_d
        e_date = end_date or max_d
        if not s_date or not e_date:
            return BingOverview(site_url=site_url)

        with self.connect() as conn:
            q_rows = conn.execute(
                'SELECT "query", SUM(clicks) AS clicks, SUM(impressions) AS impressions, '
                "(1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr, "
                "SUM(COALESCE(avg_impression_position, 0) * impressions) / NULLIF(SUM(CASE WHEN avg_impression_position IS NOT NULL THEN impressions ELSE 0 END), 0) AS position "
                "FROM bing_query_stats WHERE site_url = ? AND date BETWEEN ? AND ? "
                'GROUP BY "query" ORDER BY impressions DESC LIMIT ?',
                (site_url, s_date, e_date, limit),
            ).fetchall()

            p_rows = conn.execute(
                "SELECT page, SUM(clicks) AS clicks, SUM(impressions) AS impressions, "
                "(1.0 * SUM(clicks)) / NULLIF(SUM(impressions), 0) AS ctr, "
                "SUM(COALESCE(avg_impression_position, 0) * impressions) / NULLIF(SUM(CASE WHEN avg_impression_position IS NOT NULL THEN impressions ELSE 0 END), 0) AS position "
                "FROM bing_page_stats WHERE site_url = ? AND date BETWEEN ? AND ? "
                "GROUP BY page ORDER BY impressions DESC LIMIT ?",
                (site_url, s_date, e_date, limit),
            ).fetchall()

            totals = conn.execute(
                "SELECT COALESCE(SUM(clicks), 0) AS clicks, COALESCE(SUM(impressions), 0) AS impressions "
                "FROM bing_page_stats WHERE site_url = ? AND date BETWEEN ? AND ?",
                (site_url, s_date, e_date),
            ).fetchone()

        top_queries = [
            QueryMetric(
                query=r["query"],
                clicks=int(r["clicks"]),
                impressions=int(r["impressions"]),
                ctr=round(float(r["ctr"] or 0.0), 4),
                position=round(float(r["position"] or 0.0), 2),
            )
            for r in q_rows
        ]
        top_pages = [
            PageMetric(
                page=r["page"],
                clicks=int(r["clicks"]),
                impressions=int(r["impressions"]),
                ctr=round(float(r["ctr"] or 0.0), 4),
                position=round(float(r["position"] or 0.0), 2),
            )
            for r in p_rows
        ]
        total_clicks = int(totals["clicks"]) if totals["impressions"] else sum(q.clicks for q in top_queries)
        total_impressions = int(totals["impressions"]) if totals["impressions"] else sum(q.impressions for q in top_queries)

        return BingOverview(
            site_url=site_url,
            start_date=s_date,
            end_date=e_date,
            total_clicks=total_clicks,
            total_impressions=total_impressions,
            top_queries=top_queries,
            top_pages=top_pages,
        )

    # ── URL Index Status tracking ────────────────────────────────────────────

    def store_index_status(self, record: IndexStatusRecord) -> None:
        now = record.checked_at or datetime.now(UTC).isoformat(sep=" ")
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO indexstatus "
                "(site_url, page_url, verdict, coverage_state, last_crawl_time, indexing_state, robots_txt_state, checked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.site_url,
                    record.page_url,
                    record.verdict,
                    record.coverage_state,
                    record.last_crawl_time,
                    record.indexing_state,
                    record.robots_txt_state,
                    now,
                ),
            )
            conn.commit()

    def get_index_report(self, site_url: str, *, sample_limit: int = 20) -> IndexReport:
        """Summarize latest stored GSC URL inspection verdict per page for a site."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT i.site_url, i.page_url, i.verdict, i.coverage_state,
                       i.last_crawl_time, i.indexing_state, i.robots_txt_state, i.checked_at
                FROM indexstatus i
                JOIN (
                    SELECT page_url, MAX(checked_at) AS max_checked
                    FROM indexstatus
                    WHERE site_url = ?
                    GROUP BY page_url
                ) latest
                ON i.page_url = latest.page_url AND i.checked_at = latest.max_checked
                WHERE i.site_url = ?
                ORDER BY i.checked_at DESC
                """,
                (site_url, site_url),
            ).fetchall()

        by_state: dict[str, int] = {}
        indexed = 0
        not_indexed: list[IndexStatusRecord] = []
        seen_urls: set[str] = set()

        for r in rows:
            if r["page_url"] in seen_urls:
                continue
            seen_urls.add(r["page_url"])
            state = r["coverage_state"] or r["verdict"] or "UNKNOWN"
            by_state[state] = by_state.get(state, 0) + 1
            if r["verdict"] == "PASS":
                indexed += 1
            else:
                not_indexed.append(IndexStatusRecord(**dict(r)))

        return IndexReport(
            site_url=site_url,
            total_urls=len(seen_urls),
            indexed_count=indexed,
            not_indexed_count=len(not_indexed),
            by_coverage_state=dict(sorted(by_state.items(), key=lambda kv: kv[1], reverse=True)),
            not_indexed_samples=not_indexed[:sample_limit],
        )

    def get_table_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            return {
                "websites": int(conn.execute("SELECT COUNT(*) FROM website").fetchone()[0]),
                "gsc_rows": int(conn.execute("SELECT COUNT(*) FROM gscanalytics").fetchone()[0]),
                "bing_query_rows": int(
                    conn.execute("SELECT COUNT(*) FROM bing_query_stats").fetchone()[0]
                ),
                "index_rows": int(conn.execute("SELECT COUNT(*) FROM indexstatus").fetchone()[0]),
            }

    def get_schema_summary(self) -> dict[str, list[str]]:
        """Compact table -> columns map so AI agents write accurate read-only SQL in 1 shot."""
        tables = (
            "website",
            "gscanalytics",
            "gscpropertytotal",
            "gscsyncday",
            "bing_query_stats",
            "bing_page_stats",
            "indexstatus",
            "trackedkeyword",
        )
        schema: dict[str, list[str]] = {}
        with self.connect() as conn:
            for t in tables:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")').fetchall()]
                if cols:
                    schema[t] = cols
        return schema

    def run_readonly_sql(
        self, sql: str, *, max_rows: int = 100, timeout_seconds: float = 3.0, max_cell_chars: int = 500
    ) -> dict[str, object]:
        """Execute a strictly read-only SELECT/WITH SQL query with row, cell, and time guards."""
        import time

        cleaned = sql.strip().rstrip(";").strip()
        if not cleaned:
            raise ValueError("SQL query must not be empty.")
        if ";" in cleaned:
            raise ValueError("Multiple SQL statements are not allowed.")

        first_token = cleaned.split(None, 1)[0].upper()
        if first_token not in ("SELECT", "WITH", "EXPLAIN"):
            raise ValueError("Only read-only SELECT / WITH queries are permitted.")

        cap = max(1, min(int(max_rows), 500))
        path_str = str(self.path)
        if path_str == ":memory:":
            conn = sqlite3.connect(path_str)
        else:
            conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)

        deadline = time.monotonic() + max(0.2, timeout_seconds)

        def _check_timeout() -> int:
            return 1 if time.monotonic() > deadline else 0

        try:
            conn.execute("PRAGMA query_only = ON")
            conn.set_progress_handler(_check_timeout, 10000)
            try:
                cur = conn.execute(cleaned)
                columns = [desc[0] for desc in (cur.description or [])]
                fetched = cur.fetchmany(cap + 1)
            except sqlite3.OperationalError as exc:
                if "interrupted" in str(exc).lower():
                    raise TimeoutError(f"SQL query exceeded {timeout_seconds:.1f}s timeout.") from exc
                raise
            truncated = len(fetched) > cap
            rows = [
                [
                    (v[:max_cell_chars] + "…") if isinstance(v, str) and len(v) > max_cell_chars else v
                    for v in r
                ]
                for r in fetched[:cap]
            ]
            return {
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "truncated": truncated,
            }
        finally:
            conn.close()

    # ── Website ID lookup, Tracked & Ignored Keywords, PageSpeed ─────────────

    def resolve_website(self, site: str) -> Website | None:
        """Resolve site ID, name, domain, or sc-domain property to a registered Website row."""
        websites = self.list_websites()
        if site.isdigit():
            site_id = int(site)
            for w in websites:
                if w.id == site_id:
                    return w
            return None
        needle = (
            site.lower()
            .strip()
            .removeprefix("sc-domain:")
            .removeprefix("https://")
            .removeprefix("http://")
            .rstrip("/")
            .removeprefix("www.")
        )
        for w in websites:
            if needle in (w.name.lower(), w.domain.lower(), w.domain.lower().removeprefix("www.")):
                return w
        return None

    def add_tracked_keyword(self, website_id: int, keyword: str) -> int:
        now = datetime.now(UTC).isoformat(sep=" ")
        clean = keyword.strip()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM trackedkeyword WHERE website_id = ? AND LOWER(keyword) = LOWER(?)",
                (website_id, clean),
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO trackedkeyword (website_id, keyword, added_at) VALUES (?, ?, ?)",
                (website_id, clean, now),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_tracked_keywords(self, website_id: int) -> list[dict[str, object]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, keyword, added_at FROM trackedkeyword WHERE website_id = ? ORDER BY id",
                (website_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_tracked_keyword(self, keyword_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM trackedkeyword WHERE id = ?", (keyword_id,))
            conn.commit()
            return cur.rowcount > 0

    def add_ignored_keyword(
        self, website_id: int, keyword: str, *, reason: str | None = None, url: str | None = None
    ) -> int:
        now = datetime.now(UTC).isoformat(sep=" ")
        clean = keyword.strip()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM ignoredkeyword WHERE website_id = ? AND LOWER(keyword) = LOWER(?)",
                (website_id, clean),
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO ignoredkeyword (website_id, url, keyword, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (website_id, url, clean, reason, now),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_ignored_keywords(self, website_id: int) -> list[dict[str, object]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, keyword, reason, url, created_at FROM ignoredkeyword WHERE website_id = ? ORDER BY id",
                (website_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_ignored_keyword(self, ignored_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM ignoredkeyword WHERE id = ?", (ignored_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_ignored_keyword_set(self, site_url: str) -> set[str]:
        site = self.resolve_website(site_url)
        if not site:
            return set()
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT keyword FROM ignoredkeyword WHERE website_id = ?", (site.id,)
            ).fetchall()
        return {str(r["keyword"]).strip().lower() for r in rows if r["keyword"]}

    def store_pagespeed_result(self, website_id: int, metrics: PageSpeedMetrics) -> int:
        now = metrics.checked_at or datetime.now(UTC).isoformat(sep=" ")
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO pagespeedresult "
                "(website_id, url, strategy, performance_score, accessibility_score, best_practices_score, "
                "seo_score, fcp_ms, lcp_ms, tbt_ms, cumulative_layout_shift, si_ms, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    website_id,
                    metrics.url,
                    metrics.strategy,
                    metrics.performance_score,
                    metrics.accessibility_score,
                    metrics.best_practices_score,
                    metrics.seo_score,
                    metrics.fcp_ms,
                    metrics.lcp_ms,
                    metrics.tbt_ms,
                    metrics.cls,
                    metrics.si_ms,
                    now,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def get_latest_pagespeed(
        self, website_id: int, *, limit: int = 10
    ) -> list[PageSpeedMetrics]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT url, strategy, performance_score, accessibility_score, best_practices_score, "
                "seo_score, fcp_ms, lcp_ms, tbt_ms, cumulative_layout_shift AS cls, si_ms, created_at AS checked_at "
                "FROM pagespeedresult WHERE website_id = ? ORDER BY created_at DESC LIMIT ?",
                (website_id, limit),
            ).fetchall()
        return [PageSpeedMetrics(**dict(r)) for r in rows]
