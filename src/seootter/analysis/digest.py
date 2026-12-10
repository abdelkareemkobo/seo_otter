"""Portfolio-wide anomaly digest detector (traffic cliffs, rank drops, AIO CTR erosion, stale syncs)."""

from __future__ import annotations

from datetime import date

from ..db import Database
from ..models import AnomalyAlert, DigestReport
from ..providers.gsc import latest_finalized_date, previous_window
from .search import get_aio_drops, get_stored_totals, resolve_analysis_window


def build_anomaly_digest(
    db: Database,
    *,
    site: str | None = None,
    days: int = 14,
    cliff_drop_pct: float = 35.0,
    rank_slip_threshold: float = 5.0,
    stale_days_threshold: int = 7,
    min_baseline_impressions: int = 300,
    today: date | None = None,
) -> DigestReport:
    """Scan one or all registered websites in seo.db and surface only actionable SEO anomalies."""
    if site:
        targets = [db.resolve_site_url(site)]
    else:
        seen: set[str] = set()
        targets = []
        for w in db.list_websites():
            prop = db.resolve_site_url(str(w.id))
            if prop not in seen:
                seen.add(prop)
                targets.append(prop)

    latest_expected = latest_finalized_date(today)
    alerts: list[AnomalyAlert] = []

    for prop in targets:
        _, max_d, row_count = db.get_data_date_bounds(prop)
        if not max_d or row_count == 0:
            alerts.append(
                AnomalyAlert(
                    site_url=prop,
                    severity="info",
                    code="no_gsc_data",
                    message="No local GSC rows stored yet. Run `seootter sync`.",
                )
            )
            continue

        # 1. Stale sync check
        lag_days = (latest_expected - date.fromisoformat(max_d)).days
        if lag_days > stale_days_threshold:
            alerts.append(
                AnomalyAlert(
                    site_url=prop,
                    severity="warning",
                    code="stale_gsc_sync",
                    message=f"Local GSC data is {lag_days} days behind finalized date ({max_d} vs {latest_expected}).",
                    metrics={"latest_stored": max_d, "lag_days": lag_days},
                )
            )

        # 2. Traffic cliff & rank collapse checks
        s_date, e_date = resolve_analysis_window(db, prop, days=days)
        p_start, p_end = previous_window(s_date, e_date)
        curr = get_stored_totals(db, prop, s_date, e_date)
        prev = get_stored_totals(db, prop, p_start, p_end)

        if prev.impressions >= min_baseline_impressions:
            imp_change_pct = ((curr.impressions - prev.impressions) / prev.impressions) * 100.0
            if imp_change_pct <= -cliff_drop_pct:
                alerts.append(
                    AnomalyAlert(
                        site_url=prop,
                        severity="critical",
                        code="impression_cliff",
                        message=(
                            f"Impressions dropped {imp_change_pct:.1f}% "
                            f"({prev.impressions:,} → {curr.impressions:,}) over last {days}d."
                        ),
                        metrics={
                            "prev_impressions": prev.impressions,
                            "curr_impressions": curr.impressions,
                            "change_pct": round(imp_change_pct, 1),
                        },
                    )
                )

            pos_delta = curr.position - prev.position
            if prev.position > 0 and curr.position > 0 and pos_delta >= rank_slip_threshold:
                alerts.append(
                    AnomalyAlert(
                        site_url=prop,
                        severity="warning",
                        code="rank_collapse",
                        message=(
                            f"Average position slipped +{pos_delta:.1f} spots "
                            f"({prev.position:.1f} → {curr.position:.1f})."
                        ),
                        metrics={
                            "prev_position": prev.position,
                            "curr_position": curr.position,
                            "delta": round(pos_delta, 1),
                        },
                    )
                )

        if prev.clicks >= 20:
            click_change_pct = ((curr.clicks - prev.clicks) / prev.clicks) * 100.0
            if click_change_pct <= -cliff_drop_pct:
                alerts.append(
                    AnomalyAlert(
                        site_url=prop,
                        severity="critical",
                        code="click_cliff",
                        message=(
                            f"Clicks dropped {click_change_pct:.1f}% "
                            f"({prev.clicks:,} → {curr.clicks:,}) over last {days}d."
                        ),
                        metrics={
                            "prev_clicks": prev.clicks,
                            "curr_clicks": curr.clicks,
                            "change_pct": round(click_change_pct, 1),
                        },
                    )
                )

        # 3. Top AI Overview CTR squeeze alert
        drops = get_aio_drops(
            db, prop, s_date, e_date, by="query", min_impressions=150, min_ctr_drop_pct=25.0, limit=3
        )
        if drops:
            top = drops[0]
            alerts.append(
                AnomalyAlert(
                    site_url=prop,
                    severity="warning",
                    code="aio_ctr_squeeze",
                    message=(
                        f"{len(drops)} query(s) hit by CTR squeeze — top: '{top.target}' "
                        f"(impr {top.prev_impressions:,}→{top.curr_impressions:,}, CTR -{top.ctr_drop_pct:.0f}%)."
                    ),
                    metrics={
                        "top_query": top.target,
                        "ctr_drop_pct": top.ctr_drop_pct,
                        "affected_count": len(drops),
                    },
                )
            )

    sev_rank = {"critical": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: (sev_rank[a.severity], a.site_url))
    return DigestReport(window_days=days, sites_scanned=len(targets), alerts=alerts)
