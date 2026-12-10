"""Pydantic domain models for seootter v2."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Website(BaseModel):
    id: int
    name: str
    url: str
    lang: str = "en"
    site_type: str = "web"
    desc: str | None = None

    @property
    def domain(self) -> str:
        clean = self.url.removeprefix("https://").removeprefix("http://").rstrip("/")
        return clean.split("/")[0]

    @property
    def gsc_property(self) -> str:
        host = self.domain.removeprefix("www.")
        return f"sc-domain:{host}"


class PropertyTotal(BaseModel):
    clicks: int = 0
    impressions: int = 0
    ctr: float = 0.0
    position: float = 0.0
    source: str = "local_db"


class QueryMetric(BaseModel):
    query: str
    clicks: int
    impressions: int
    ctr: float
    position: float
    page: str | None = None


class PageMetric(BaseModel):
    page: str
    clicks: int
    impressions: int
    ctr: float
    position: float


class AioDrop(BaseModel):
    """Query or page showing classic 2026 AI Overview / SERP squeeze: impressions steady/up, CTR down."""

    target: str
    target_type: Literal["query", "page"]
    prev_impressions: int
    curr_impressions: int
    impression_change_pct: float
    prev_clicks: int
    curr_clicks: int
    click_change_pct: float
    prev_ctr: float
    curr_ctr: float
    ctr_drop_pct: float
    prev_position: float
    curr_position: float
    position_delta: float


class CannibalizedPage(BaseModel):
    page: str
    clicks: int
    impressions: int
    ctr: float
    position: float


class CannibalizedQuery(BaseModel):
    query: str
    total_impressions: int
    total_clicks: int
    page_count: int
    pages: list[CannibalizedPage]


class ContentGap(BaseModel):
    """Real GSC query a page ranks for that is missing or under-covered in the page's visible text."""

    query: str
    impressions: int
    clicks: int
    position: float
    ctr: float
    missing_terms: list[str]
    coverage_ratio: float
    is_question: bool = False


class PageDocument(BaseModel):
    """Normalized page representation returned by any SiteSource adapter."""

    url: str
    status_code: int = 200
    final_url: str | None = None
    title: str = ""
    meta_description: str = ""
    canonical: str | None = None
    meta_robots: str | None = None
    h1: list[str] = Field(default_factory=list)
    h2: list[str] = Field(default_factory=list)
    hreflang: list[dict[str, str]] = Field(default_factory=list)
    og_tags: dict[str, str] = Field(default_factory=dict)
    internal_links: int = 0
    external_links: int = 0
    images_total: int = 0
    images_missing_alt: int = 0
    images_filename_alt: int = 0
    word_count: int = 0
    text: str = ""
    jsonld: list[dict[str, Any]] = Field(default_factory=list)
    source: str = "web"


class SchemaFinding(BaseModel):
    schema_type: str
    valid: bool
    missing_required: list[str] = Field(default_factory=list)
    missing_recommended: list[str] = Field(default_factory=list)


class AuditIssue(BaseModel):
    severity: Literal["error", "warning", "info"]
    code: str
    message: str


class PageAudit(BaseModel):
    url: str
    status_code: int
    is_ecommerce_page: bool = False
    title: str
    title_length: int
    meta_description_length: int
    canonical: str | None
    meta_robots: str | None
    h1_count: int
    word_count: int
    internal_links: int
    images_missing_alt: int
    schema_types: list[str] = Field(default_factory=list)
    schema_findings: list[SchemaFinding] = Field(default_factory=list)
    issues: list[AuditIssue] = Field(default_factory=list)


class SyncResult(BaseModel):
    site_url: str
    start_date: str
    end_date: str
    synced_days: list[str] = Field(default_factory=list)
    failed_days: list[dict[str, str]] = Field(default_factory=list)
    skipped_days: int = 0
    total_records: int = 0


class VisibilityReport(BaseModel):
    site_url: str
    start_date: str
    end_date: str
    prev_start_date: str
    prev_end_date: str
    current: PropertyTotal
    previous: PropertyTotal
    top_queries: list[QueryMetric] = Field(default_factory=list)
    top_pages: list[PageMetric] = Field(default_factory=list)


class BingQueryStat(BaseModel):
    date: str
    query: str
    clicks: int
    impressions: int
    avg_click_position: float | None = None
    avg_impression_position: float | None = None


class BingPageStat(BaseModel):
    date: str
    page: str
    clicks: int
    impressions: int
    avg_click_position: float | None = None
    avg_impression_position: float | None = None


class BingSyncResult(BaseModel):
    site_url: str
    query_rows: int = 0
    page_rows: int = 0
    min_date: str | None = None
    max_date: str | None = None


class BingOverview(BaseModel):
    site_url: str
    start_date: str | None = None
    end_date: str | None = None
    total_clicks: int = 0
    total_impressions: int = 0
    top_queries: list[QueryMetric] = Field(default_factory=list)
    top_pages: list[PageMetric] = Field(default_factory=list)


class IndexNowResult(BaseModel):
    host: str
    key_location: str
    endpoint: str
    submitted_count: int
    dry_run: bool = False
    key_verified: bool | None = None
    status_code: int | None = None
    ok: bool = True
    message: str = ""
    urls: list[str] = Field(default_factory=list)

