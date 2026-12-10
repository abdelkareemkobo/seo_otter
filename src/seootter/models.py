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
    internal_link_targets: list[str] = Field(default_factory=list)
    external_link_targets: list[str] = Field(default_factory=list)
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


class DuplicateGroup(BaseModel):
    value: str
    urls: list[str]


class BrokenLink(BaseModel):
    source_url: str
    target_url: str
    status_code: int
    is_internal: bool = True


class SiteAuditSummary(BaseModel):
    site_url: str
    pages_audited: int
    http_errors: list[dict[str, Any]] = Field(default_factory=list)
    noindex_in_sitemap: list[str] = Field(default_factory=list)
    orphan_pages: list[str] = Field(default_factory=list)
    broken_links: list[BrokenLink] = Field(default_factory=list)
    inbound_link_counts: dict[str, int] = Field(default_factory=dict)
    duplicate_titles: list[DuplicateGroup] = Field(default_factory=list)
    duplicate_descriptions: list[DuplicateGroup] = Field(default_factory=list)
    issue_counts: dict[str, int] = Field(default_factory=dict)
    pages: list[PageAudit] = Field(default_factory=list)


class PageBrief(BaseModel):
    """Single-call, token-efficient dossier combining HTML audit, Google+Bing data, gaps, and priorities."""

    site_url: str
    page_url: str
    window: list[str]
    audit: PageAudit
    google_clicks: int = 0
    google_impressions: int = 0
    google_ctr: float = 0.0
    google_position: float = 0.0
    prev_google_clicks: int = 0
    prev_google_impressions: int = 0
    bing_clicks: int = 0
    bing_impressions: int = 0
    top_queries: list[QueryMetric] = Field(default_factory=list)
    content_gaps: list[ContentGap] = Field(default_factory=list)
    aio_drops: list[AioDrop] = Field(default_factory=list)
    priorities: list[str] = Field(default_factory=list)


class IndexStatusRecord(BaseModel):
    site_url: str
    page_url: str
    verdict: str
    coverage_state: str | None = None
    last_crawl_time: str | None = None
    indexing_state: str | None = None
    robots_txt_state: str | None = None
    checked_at: str | None = None


class IndexReport(BaseModel):
    site_url: str
    total_urls: int = 0
    indexed_count: int = 0
    not_indexed_count: int = 0
    by_coverage_state: dict[str, int] = Field(default_factory=dict)
    not_indexed_samples: list[IndexStatusRecord] = Field(default_factory=list)


class EngineQueryRow(BaseModel):
    query: str
    google_impressions: int = 0
    google_clicks: int = 0
    google_position: float | None = None
    bing_impressions: int = 0
    bing_clicks: int = 0
    bing_position: float | None = None


class EngineComparison(BaseModel):
    gsc_site_url: str
    bing_site_url: str
    google_window: list[str]
    bing_window: list[str]
    google_clicks: int = 0
    google_impressions: int = 0
    bing_clicks: int = 0
    bing_impressions: int = 0
    bing_strong_google_weak: list[EngineQueryRow] = Field(default_factory=list)
    google_strong_bing_weak: list[EngineQueryRow] = Field(default_factory=list)
    shared_queries: list[EngineQueryRow] = Field(default_factory=list)


class DoctorReport(BaseModel):
    version: str
    db_path: str
    db_exists: bool
    websites_count: int = 0
    gsc_rows: int = 0
    bing_query_rows: int = 0
    google_secrets_exists: bool = False
    google_token_exists: bool = False
    google_service_account_exists: bool = False
    bing_api_key_set: bool = False
    indexnow_key_set: bool = False
    adapters: dict[str, str] = Field(default_factory=dict)
    mcp_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)


class BotAccessRule(BaseModel):
    bot: str
    purpose: str
    status: Literal["allowed", "blocked", "partial"]
    matched_rule: str | None = None


class GeoReadinessReport(BaseModel):
    url: str
    origin: str
    robots_txt_found: bool
    bot_access: list[BotAccessRule] = Field(default_factory=list)
    llms_txt_found: bool = False
    llms_txt_bytes: int = 0
    llms_full_txt_found: bool = False
    has_organization_same_as: bool = False
    has_faq_or_qa_schema: bool = False
    has_article_or_product_schema: bool = False
    snippet_restricted: bool = False
    h2_count: int = 0
    word_count: int = 0
    findings: list[AuditIssue] = Field(default_factory=list)


class AnomalyAlert(BaseModel):
    site_url: str
    severity: Literal["critical", "warning", "info"]
    code: str
    message: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class DigestReport(BaseModel):
    window_days: int
    sites_scanned: int
    alerts: list[AnomalyAlert] = Field(default_factory=list)


class PageSpeedMetrics(BaseModel):
    url: str
    strategy: Literal["mobile", "desktop"] = "mobile"
    performance_score: int | None = None
    accessibility_score: int | None = None
    best_practices_score: int | None = None
    seo_score: int | None = None
    fcp_ms: int | None = None
    lcp_ms: int | None = None
    tbt_ms: int | None = None
    cls: float | None = None
    si_ms: int | None = None
    # 2026 Real-User CrUX Field Metrics (75th percentile over 28d; INP <= 200ms is the CWV gate)
    field_inp_ms: int | None = None
    field_lcp_ms: int | None = None
    field_cls: float | None = None
    field_cwv_status: str | None = None
    field_source: str | None = None
    checked_at: str | None = None


class TrackedKeywordStatus(BaseModel):
    id: int
    keyword: str
    curr_impressions: int = 0
    curr_clicks: int = 0
    curr_position: float | None = None
    prev_impressions: int = 0
    prev_clicks: int = 0
    prev_position: float | None = None
    position_change: float | None = None
    top_page: str | None = None


class RisingQuery(BaseModel):
    query: str
    prev_impressions: int
    curr_impressions: int
    impression_gain: int
    growth_pct: float | None = None
    curr_clicks: int
    curr_position: float
    is_new: bool = False


class YoYComparison(BaseModel):
    site_url: str
    current_window: list[str]
    last_year_window: list[str]
    has_last_year_data: bool = False
    current: PropertyTotal
    last_year: PropertyTotal
    impression_change_pct: float | None = None
    click_change_pct: float | None = None


class InternalLinkSuggestion(BaseModel):
    source_url: str
    target_url: str
    anchor_query: str
    target_impressions: int
    target_position: float
    reason: str




