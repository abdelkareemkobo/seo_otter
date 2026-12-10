"""Google Search Console provider: OAuth, finalized date windows, pagination, and atomic sync."""

from __future__ import annotations

import json
import pickle
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from ..config import CONFIG_DIR
from ..db import Database
from ..models import IndexStatusRecord, PropertyTotal, SyncResult

GSC_READONLY_SCOPE = ["https://www.googleapis.com/auth/webmasters.readonly"]
GSC_TIMEZONE = ZoneInfo("America/Los_Angeles")


def latest_finalized_date(today: date | None = None) -> date:
    """GSC data finalizes ~3 days behind Google Search Console's Pacific timezone day."""
    ref = today or datetime.now(GSC_TIMEZONE).date()
    return ref - timedelta(days=3)


def date_window(
    days: int = 28,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    anchor: date | None = None,
) -> tuple[str, str]:
    """Return inclusive finalized (start_date, end_date) ISO strings."""
    latest = anchor or latest_finalized_date()
    if start_date and end_date:
        start = date.fromisoformat(start_date)
        end = min(date.fromisoformat(end_date), latest)
    else:
        if days < 1:
            raise ValueError("days must be >= 1")
        end = latest
        start = latest - timedelta(days=days - 1)
    if start > end:
        raise ValueError(f"start_date ({start}) must not exceed finalized end_date ({end})")
    return start.isoformat(), end.isoformat()


def previous_window(start_date: str, end_date: str) -> tuple[str, str]:
    """Return equal-length immediately preceding inclusive window."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    span = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    return prev_start.isoformat(), prev_end.isoformat()


def iter_dates(start_date: str, end_date: str) -> list[str]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start > end:
        raise ValueError("start_date must not exceed end_date")
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


class GSCProvider:
    """Read-only Google Search Console API client supporting Service Account (headless/CI) or OAuth."""

    name = "gsc"

    def __init__(
        self,
        secrets_path: Path,
        token_path: Path,
        *,
        service_account_path: Path | None = None,
    ):
        self.secrets_path = Path(secrets_path)
        self.token_path = Path(token_path)
        self.service_account_path = Path(service_account_path) if service_account_path else None
        self._credentials: Any = None
        self._service: Any = None

    def _load_token(self) -> Credentials | None:
        """Load OAuth credentials from JSON (safe); one-time migrate user's ~/.config/seootter/token.pickle."""
        if self.token_path.exists():
            if self.token_path.suffix == ".json":
                info = json.loads(self.token_path.read_text(encoding="utf-8"))
                return Credentials.from_authorized_user_info(info, scopes=GSC_READONLY_SCOPE)
            # Only permit legacy pickle migration if explicitly located inside user CONFIG_DIR
            if self.token_path.resolve().parent == CONFIG_DIR.resolve():
                with open(self.token_path, "rb") as f:
                    creds = pickle.load(f)
                return creds
            raise ValueError(
                f"Refusing to unpickle untrusted token file {self.token_path}. "
                "Use JSON token storage at ~/.config/seootter/token.json."
            )

        # Safe one-time auto-migration from legacy ~/.config/seootter/token.pickle -> token.json
        legacy_pickle = CONFIG_DIR / "token.pickle"
        if self.token_path.suffix == ".json" and legacy_pickle.exists():
            with open(legacy_pickle, "rb") as f:
                creds = pickle.load(f)
            self._save_token(creds)
            return creds
        return None

    def _save_token(self, creds: Credentials) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        target = self.token_path.with_suffix(".json") if self.token_path.suffix == ".pickle" else self.token_path
        target.write_text(creds.to_json(), encoding="utf-8")
        target.chmod(0o600)

    def get_credentials(self, *, interactive: bool = True) -> Any:
        if self._credentials is not None:
            if getattr(self._credentials, "expired", False) and getattr(
                self._credentials, "refresh_token", None
            ):
                self._credentials.refresh(GoogleRequest())
                self._save_token(self._credentials)
            return self._credentials

        # Headless Service Account takes precedence when explicitly configured and present
        if self.service_account_path and self.service_account_path.exists():
            self._credentials = service_account.Credentials.from_service_account_file(
                str(self.service_account_path), scopes=GSC_READONLY_SCOPE
            )
            return self._credentials

        self._credentials = self._load_token()
        if self._credentials is None:
            if not interactive:
                raise RuntimeError(
                    f"No Google OAuth token at {self.token_path} or service account JSON. "
                    "Set SEOOTTER_SERVICE_ACCOUNT for headless CI or run `seootter sync` interactively."
                )
            if not self.secrets_path.exists():
                raise FileNotFoundError(
                    f"Missing OAuth client secrets at {self.secrets_path} (and no service account JSON). "
                    "Run `seootter init` or download credentials from Google Cloud Console."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.secrets_path), scopes=GSC_READONLY_SCOPE
            )
            self._credentials = flow.run_local_server(port=0)
            self._save_token(self._credentials)

        if self._credentials.expired and self._credentials.refresh_token:
            self._credentials.refresh(GoogleRequest())
            self._save_token(self._credentials)
        return self._credentials

    def _get_service(self, *, interactive: bool = True) -> Any:
        if self._service is None:
            self._service = build(
                "searchconsole", "v1", credentials=self.get_credentials(interactive=interactive)
            )
        return self._service

    def fetch_rows(
        self,
        site_url: str,
        start_date: str,
        end_date: str,
        *,
        dimensions: list[str] | None = None,
        row_limit: int = 25000,
        page_url: str | None = None,
        search_type: str | None = None,
        scope: str | None = None,
        interactive: bool = True,
    ) -> list[dict]:
        """Paginate all API-exposed rows (supports 2026 scope='generativeAi' & type='webMultimodal')."""
        if dimensions is None:
            dimensions = ["query", "page", "country", "device"]
        service = self._get_service(interactive=interactive)
        body: dict[str, Any] = {
            "startDate": start_date,
            "endDate": end_date,
            "dimensions": dimensions,
            "rowLimit": row_limit,
            "dataState": "final",
        }
        if search_type:
            body["type"] = search_type
        if scope:
            body["scope"] = scope
        if page_url:
            body["dimensionFilterGroups"] = [
                {"filters": [{"dimension": "page", "operator": "equals", "expression": page_url}]}
            ]

        rows: list[dict] = []
        while True:
            body["startRow"] = len(rows)
            resp = service.searchanalytics().query(siteUrl=site_url, body=dict(body)).execute()
            batch = resp.get("rows", [])
            rows.extend(batch)
            if len(batch) < row_limit:
                return rows

    def fetch_totals(
        self,
        site_url: str,
        start_date: str,
        end_date: str,
        *,
        page_url: str | None = None,
    ) -> PropertyTotal:
        """Fetch true ungrouped property totals (includes anonymized queries excluded from detail rows)."""
        rows = self.fetch_rows(
            site_url, start_date, end_date, dimensions=[], page_url=page_url
        )
        row = rows[0] if rows else {}
        return PropertyTotal(
            clicks=int(row.get("clicks", 0)),
            impressions=int(row.get("impressions", 0)),
            ctr=float(row.get("ctr", 0.0)),
            position=float(row.get("position", 0.0)),
            source="live_gsc_ungrouped",
        )

    def sync_missing_days(
        self,
        db: Database,
        site_url: str,
        *,
        days: int = 30,
        start_date: str | None = None,
        end_date: str | None = None,
        delay_seconds: float = 0.5,
        force: bool = False,
    ) -> SyncResult:
        """Fetch unsynced (or all when force=True) finalized days and commit each day atomically."""
        s_date, e_date = date_window(days=days, start_date=start_date, end_date=end_date)
        all_days = iter_dates(s_date, e_date)
        already_synced = set() if force else db.get_synced_days(site_url, s_date, e_date)
        missing = [d for d in all_days if d not in already_synced]

        result = SyncResult(
            site_url=site_url,
            start_date=s_date,
            end_date=e_date,
            skipped_days=len(all_days) - len(missing),
        )

        for idx, day in enumerate(missing):
            try:
                rows = self.fetch_rows(site_url, day, day)
                totals = self.fetch_totals(site_url, day, day)
                count = db.store_gsc_day(site_url, day, rows, totals.model_dump())
                result.synced_days.append(day)
                result.total_records += count
            except Exception as exc:  # noqa: BLE001
                result.failed_days.append({"date": day, "error": str(exc)})
            if idx + 1 < len(missing) and delay_seconds > 0:
                time.sleep(delay_seconds)

        return result

    def inspect_url(self, site_url: str, page_url: str) -> IndexStatusRecord:
        """Inspect a single URL's indexing & crawl status via GSC URL Inspection API (read-only)."""
        service = self._get_service()
        resp = (
            service.urlInspection()
            .index()
            .inspect(body={"inspectionUrl": page_url, "siteUrl": site_url, "languageCode": "en-US"})
            .execute()
        )
        res = resp.get("inspectionResult", {}).get("indexStatusResult", {})
        return IndexStatusRecord(
            site_url=site_url,
            page_url=page_url,
            verdict=str(res.get("verdict", "UNKNOWN")),
            coverage_state=res.get("coverageState"),
            last_crawl_time=res.get("lastCrawlTime"),
            indexing_state=res.get("indexingState"),
            robots_txt_state=res.get("robotsTxtState"),
        )

    def fetch_ai_search_report(
        self,
        site_url: str,
        *,
        mode: str = "generative-ai",
        dimension: str = "page",
        days: int = 28,
        limit: int = 25,
        interactive: bool = True,
    ) -> dict[str, Any]:
        """Query 2026 GSC Generative AI (scope='generativeAi') or Multimodal (type='webMultimodal')."""
        s_date, e_date = date_window(days=days)
        scope = "generativeAi" if mode == "generative-ai" else None
        search_type = "webMultimodal" if mode == "multimodal" else None
        dims = [dimension] if dimension else []
        rows = self.fetch_rows(
            site_url,
            s_date,
            e_date,
            dimensions=dims,
            row_limit=min(max(limit, 1), 1000),
            search_type=search_type,
            scope=scope,
            interactive=interactive,
        )
        parsed = [
            [
                r["keys"][0] if r.get("keys") else "total",
                int(r.get("impressions", 0)),
                int(r.get("clicks", 0)),
                round(float(r.get("ctr", 0.0)), 4),
                round(float(r.get("position", 0.0)), 2),
            ]
            for r in rows[:limit]
        ]
        return {
            "site_url": site_url,
            "mode": mode,
            "window": [s_date, e_date],
            "columns": [dimension or "total", "impr", "clicks", "ctr", "pos"],
            "rows": parsed,
            "row_count": len(parsed),
        }
