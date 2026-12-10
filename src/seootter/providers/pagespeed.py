"""Google PageSpeed Insights / Core Web Vitals provider (zero extra deps via httpx)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

import httpx

from ..models import PageSpeedMetrics

PAGESPEED_API_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def parse_pagespeed_response(
    url: str, payload: dict, *, strategy: Literal["mobile", "desktop"] = "mobile"
) -> PageSpeedMetrics:
    """Parse raw Google PageSpeed Insights v5 JSON into compact Core Web Vitals metrics."""
    lh = payload.get("lighthouseResult") or {}
    cats = lh.get("categories") or {}
    audits = lh.get("audits") or {}

    def _score(name: str) -> int | None:
        raw = (cats.get(name) or {}).get("score")
        return round(float(raw) * 100) if raw is not None else None

    def _ms(audit_id: str) -> int | None:
        raw = (audits.get(audit_id) or {}).get("numericValue")
        return round(float(raw)) if raw is not None else None

    cls_raw = (audits.get("cumulative-layout-shift") or {}).get("numericValue")
    cls_val = round(float(cls_raw), 3) if cls_raw is not None else None

    # Extract 2026 Chrome UX Report (CrUX) real-user field data (URL-level or origin fallback)
    exp = payload.get("loadingExperience") or {}
    field_source = "url_crux"
    if not exp.get("metrics"):
        exp = payload.get("originLoadingExperience") or {}
        field_source = "origin_crux" if exp.get("metrics") else ""
    metrics_map = exp.get("metrics") or {}

    def _crux_p75(metric_key: str) -> int | None:
        raw = (metrics_map.get(metric_key) or {}).get("percentile")
        return int(raw) if raw is not None else None

    field_inp = _crux_p75("INTERACTION_TO_NEXT_PAINT")
    field_lcp = _crux_p75("LARGEST_CONTENTFUL_PAINT_MS")
    field_cls_raw = _crux_p75("CUMULATIVE_LAYOUT_SHIFT_SCORE")
    field_cls = round(field_cls_raw / 100.0, 2) if field_cls_raw is not None else None
    cwv_status = exp.get("overall_category")

    return PageSpeedMetrics(
        url=url,
        strategy=strategy,
        performance_score=_score("performance"),
        accessibility_score=_score("accessibility"),
        best_practices_score=_score("best-practices"),
        seo_score=_score("seo"),
        fcp_ms=_ms("first-contentful-paint"),
        lcp_ms=_ms("largest-contentful-paint"),
        tbt_ms=_ms("total-blocking-time"),
        cls=cls_val,
        si_ms=_ms("speed-index"),
        field_inp_ms=field_inp,
        field_lcp_ms=field_lcp,
        field_cls=field_cls,
        field_cwv_status=str(cwv_status) if cwv_status else None,
        field_source=field_source or None,
        checked_at=datetime.now(UTC).isoformat(sep=" "),
    )


def fetch_pagespeed(
    url: str,
    *,
    strategy: Literal["mobile", "desktop"] = "mobile",
    api_key: str | None = None,
    timeout: float = 60.0,
) -> PageSpeedMetrics:
    """Run live Google PageSpeed Insights check (mobile or desktop) for any URL."""
    target = url if "://" in url else f"https://{url}"
    params: list[tuple[str, str]] = [
        ("url", target),
        ("strategy", strategy),
        ("category", "performance"),
        ("category", "accessibility"),
        ("category", "best-practices"),
        ("category", "seo"),
    ]
    if api_key:
        params.append(("key", api_key))

    with httpx.Client(timeout=timeout) as client:
        resp = client.get(PAGESPEED_API_URL, params=params)
        if resp.is_error:
            raise RuntimeError(
                f"PageSpeed Insights API failed with HTTP {resp.status_code} for {target}"
                + (" (set PS_API_KEY to raise quota)" if resp.status_code == 429 and not api_key else "")
            )
        payload = resp.json()

    return parse_pagespeed_response(target, payload, strategy=strategy)
