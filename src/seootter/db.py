"""Stdlib sqlite3 repository compatible with existing seootter v1/v2 seo.db schemas."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .models import BingOverview, BingPageStat, BingQueryStat, PageMetric, QueryMetric, Website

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
        """Resolve a site ID, name, domain, or URL to Bing's https://domain/ format."""
        if site.startswith(("http://", "https://")):
            return site.rstrip("/") + "/"
        if site.startswith("sc-domain:"):
            return f"https://{site.removeprefix('sc-domain:').rstrip('/')}/"

        websites = self.list_websites()
        if site.isdigit():
            site_id = int(site)
            for w in websites:
                if w.id == site_id:
                    return w.url.rstrip("/") + "/"
            raise ValueError(f"Website ID {site_id} not found.")

        needle = site.lower().strip().rstrip("/")
        for w in websites:
            if needle in (w.name.lower(), w.domain.lower(), w.domain.lower().removeprefix("www.")):
                return w.url.rstrip("/") + "/"
        return f"https://{needle}/"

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
