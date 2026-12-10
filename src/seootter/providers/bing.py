"""Bing Webmaster Tools API provider (weekly query/page stats) and IndexNow URL submission client."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from ..db import Database
from ..models import BingPageStat, BingQueryStat, BingSyncResult, IndexNowResult

BING_API_BASE = "https://ssl.bing.com/webmaster/api.svc/json"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
MS_DATE_RE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/")

INDEXNOW_STATUS_MESSAGES = {
    200: "OK — URLs accepted by IndexNow.",
    202: "Accepted — URLs queued; key validation pending.",
    400: "Bad Request — invalid JSON payload or URL format.",
    403: "Forbidden — key verification failed (missing or mismatched key file).",
    422: "Unprocessable Entity — one or more URLs do not match the host or key schema.",
    429: "Too Many Requests — rate limited; slow down submissions.",
}


def parse_ms_date(raw: str) -> str:
    """Convert Microsoft JSON date (`/Date(1700000000000-0700)/`) or ISO date to YYYY-MM-DD."""
    if not raw:
        raise ValueError("Empty Bing date value")
    match = MS_DATE_RE.search(raw)
    if match:
        ms = int(match.group(1))
        return datetime.fromtimestamp(ms / 1000.0, tz=UTC).date().isoformat()
    # Fallback for plain ISO strings (e.g. 2026-10-01 or 2026-10-01T00:00:00)
    return raw[:10]


def clean_bing_position(val: float | None) -> float | None:
    """Bing uses -1 as a sentinel when no click/impression position exists."""
    if val is None:
        return None
    fval = float(val)
    return None if fval < 0 else round(fval, 2)


def normalize_bing_site_url(site_url: str) -> str:
    """Bing Webmaster expects an https:// URL with trailing slash, not sc-domain:."""
    clean = site_url.strip()
    if clean.startswith("sc-domain:"):
        clean = "https://" + clean.removeprefix("sc-domain:")
    elif "://" not in clean:
        clean = "https://" + clean
    return clean.rstrip("/") + "/"


def generate_indexnow_key() -> str:
    """Generate a valid 32-character hexadecimal IndexNow key."""
    return secrets.token_hex(16)


class BingWebmasterProvider:
    """Read-only Bing Webmaster Tools JSON API client (QueryStats & PageStats)."""

    name = "bing"

    def __init__(self, api_key: str, *, timeout: float = 20.0, base_url: str = BING_API_BASE):
        if not api_key:
            raise ValueError(
                "Missing Bing Webmaster API key. Set BING_WEBMASTER_API_KEY or pass --api-key."
            )
        self.api_key = api_key
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")

    def _get(self, method: str, site_url: str) -> list[dict]:
        url = f"{self.base_url}/{method}"
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url, params={"siteUrl": site_url, "apikey": self.api_key})
            if resp.is_error:
                raise RuntimeError(
                    f"Bing Webmaster API {method} failed with HTTP {resp.status_code} for {site_url}"
                )
            payload = resp.json()
        return list(payload.get("d", []))

    def fetch_query_stats(self, site_url: str) -> list[BingQueryStat]:
        target = normalize_bing_site_url(site_url)
        rows = self._get("GetQueryStats", target)
        stats: list[BingQueryStat] = []
        for row in rows:
            query = str(row.get("Query") or "").strip()
            if not query:
                continue
            stats.append(
                BingQueryStat(
                    date=parse_ms_date(str(row.get("Date") or "")),
                    query=query,
                    clicks=int(row.get("Clicks", 0)),
                    impressions=int(row.get("Impressions", 0)),
                    avg_click_position=clean_bing_position(row.get("AvgClickPosition")),
                    avg_impression_position=clean_bing_position(row.get("AvgImpressionPosition")),
                )
            )
        return stats

    def fetch_page_stats(self, site_url: str) -> list[BingPageStat]:
        target = normalize_bing_site_url(site_url)
        rows = self._get("GetPageStats", target)
        stats: list[BingPageStat] = []
        for row in rows:
            # Note: Bing's GetPageStats still names the URL field "Query" in its JSON payload
            page = str(row.get("Query") or row.get("Page") or "").strip()
            if not page:
                continue
            stats.append(
                BingPageStat(
                    date=parse_ms_date(str(row.get("Date") or "")),
                    page=page,
                    clicks=int(row.get("Clicks", 0)),
                    impressions=int(row.get("Impressions", 0)),
                    avg_click_position=clean_bing_position(row.get("AvgClickPosition")),
                    avg_impression_position=clean_bing_position(row.get("AvgImpressionPosition")),
                )
            )
        return stats

    def sync(self, db: Database, site_url: str) -> BingSyncResult:
        """Fetch weekly Bing query and page stats and store them in separate SQLite tables."""
        target = normalize_bing_site_url(site_url)
        queries = self.fetch_query_stats(target)
        pages = self.fetch_page_stats(target)
        q_count = db.store_bing_query_stats(target, queries)
        p_count = db.store_bing_page_stats(target, pages)
        min_d, max_d = db.get_bing_date_bounds(target)
        return BingSyncResult(
            site_url=target,
            query_rows=q_count,
            page_rows=p_count,
            min_date=min_d,
            max_date=max_d,
        )


class IndexNowClient:
    """IndexNow batch URL submission client (CLI-only, with dry-run & key verification)."""

    def __init__(self, *, endpoint: str = INDEXNOW_ENDPOINT, timeout: float = 20.0):
        self.endpoint = endpoint
        self.timeout = timeout

    def verify_key_file(self, key: str, key_location: str) -> bool:
        """Verify that key_location is publicly reachable and matches the exact IndexNow key."""
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                resp = client.get(key_location)
                return resp.status_code == 200 and resp.text.strip() == key.strip()
        except httpx.HTTPError:
            return False

    def submit(
        self,
        urls: list[str],
        key: str,
        *,
        key_location: str | None = None,
        dry_run: bool = False,
        verify_key: bool = True,
    ) -> IndexNowResult:
        clean_urls = [u.strip() for u in dict.fromkeys(urls) if u.strip()]
        if not clean_urls:
            raise ValueError("Provide at least one URL to submit to IndexNow.")
        if len(clean_urls) > 10000:
            raise ValueError("IndexNow allows at most 10,000 URLs per batch request.")
        if not re.fullmatch(r"[A-Za-z0-9-]{8,128}", key):
            raise ValueError("IndexNow key must be 8–128 chars of [A-Za-z0-9-].")

        parsed_first = urlparse(clean_urls[0])
        if not parsed_first.scheme or not parsed_first.netloc:
            raise ValueError(f"Invalid URL (missing scheme/host): {clean_urls[0]}")
        host = parsed_first.netloc
        for u in clean_urls[1:]:
            if urlparse(u).netloc != host:
                raise ValueError(
                    f"All IndexNow URLs in a batch must share host {host!r}; got {u!r}."
                )

        resolved_key_loc = key_location or f"{parsed_first.scheme}://{host}/{key}.txt"

        if dry_run:
            return IndexNowResult(
                host=host,
                key_location=resolved_key_loc,
                endpoint=self.endpoint,
                submitted_count=len(clean_urls),
                dry_run=True,
                key_verified=None,
                status_code=None,
                ok=True,
                message=f"Dry run — would submit {len(clean_urls)} URL(s) to {self.endpoint}.",
                urls=clean_urls,
            )

        verified: bool | None = None
        if verify_key:
            verified = self.verify_key_file(key, resolved_key_loc)
            if not verified:
                return IndexNowResult(
                    host=host,
                    key_location=resolved_key_loc,
                    endpoint=self.endpoint,
                    submitted_count=0,
                    dry_run=False,
                    key_verified=False,
                    status_code=None,
                    ok=False,
                    message=(
                        f"Preflight failed: {resolved_key_loc} did not return your exact key. "
                        "Host the key file first or pass --no-verify."
                    ),
                    urls=clean_urls,
                )

        payload = {
            "host": host,
            "key": key,
            "keyLocation": resolved_key_loc,
            "urlList": clean_urls,
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                self.endpoint,
                json=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )

        ok = resp.status_code in (200, 202)
        msg = INDEXNOW_STATUS_MESSAGES.get(resp.status_code, f"HTTP {resp.status_code}: {resp.text[:200]}")
        return IndexNowResult(
            host=host,
            key_location=resolved_key_loc,
            endpoint=self.endpoint,
            submitted_count=len(clean_urls) if ok else 0,
            dry_run=False,
            key_verified=verified,
            status_code=resp.status_code,
            ok=ok,
            message=msg,
            urls=clean_urls,
        )
